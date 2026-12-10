"""任务二采集界面（PRD FR-04 ~ FR-09）。

对外契约（供成员 B 总装进 main_window.py）：
- 类名 ``CaptureTab(QWidget)``，构造参数 ``(capture_service, session, parent=None)``；
- 信号 ``image_saved = pyqtSignal(str)``：确认落盘入库成功后发射 ``sop_instance_uid``。
"""

from __future__ import annotations

import time

from PyQt5.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QImage, QPixmap
from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from endoscope_console.capture.device_adapter import CapturedFrame, DeviceAdapter, MockDeviceAdapter
from endoscope_console.capture.image_processing import adjust_brightness_contrast_bytes
from endoscope_console.capture.uvc_adapter import UvcDeviceAdapter
from endoscope_console.config import (
    BRIGHTNESS_DEFAULT,
    BRIGHTNESS_MAX,
    BRIGHTNESS_MIN,
    BRIGHTNESS_STEP,
    CONTRAST_DEFAULT,
    CONTRAST_MAX,
    CONTRAST_MIN,
    CONTRAST_STEP,
    PREVIEW_TIMEOUT_SECONDS,
)
from endoscope_console.models.domain import EndoscopicExam
from endoscope_console.services.capture_service import CaptureService, PendingCapture
from endoscope_console.state.session import ExamSession
from endoscope_console.ui.styles import (
    FEEDBACK_ERROR,
    FEEDBACK_INFO,
    FEEDBACK_SUCCESS,
)


# 亮度/对比度滑块：加粗轨道、加大把手，便于在操作台上拖动
_SLIDER_STYLE = """
QSlider::groove:horizontal {
    height: 8px; border-radius: 4px; background: #D9E2EC;
}
QSlider::sub-page:horizontal {
    height: 8px; border-radius: 4px; background: #2F80ED;
}
QSlider::handle:horizontal {
    width: 22px; height: 22px; margin: -8px 0; border-radius: 11px;
    background: #FFFFFF; border: 2px solid #2F80ED;
}
QSlider::handle:horizontal:hover { background: #EAF2FD; }
QSlider::sub-page:horizontal:disabled { background: #BCCCDC; }
QSlider::handle:horizontal:disabled { border-color: #BCCCDC; background: #F0F4F8; }
"""


class _PreviewWorker(QThread):
    """独立预览采集线程：循环取帧并经信号投递回 UI 线程，避免阻塞主线程。"""

    frame_ready = pyqtSignal(object)  # CapturedFrame
    error = pyqtSignal(str)

    def __init__(self, adapter: DeviceAdapter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._adapter = adapter
        # 在创建时就置 True：若在线程真正开始运行前调用 stop()，run() 不会把停止标志改回去
        self._running = True

    def run(self) -> None:
        while self._running:
            try:
                frame = self._adapter.read_frame()
            except Exception as exc:
                self.error.emit(str(exc))
                break
            self.frame_ready.emit(frame)
            self.msleep(16)  # 约 60fps 上限，实际帧率由 UI 侧统计

    def stop(self) -> None:
        self._running = False
        self.wait(2000)


class _CaptureConfirmDialog(QDialog):
    """拍照预览确认弹窗：展示当前调参与预览，由技师确认保存或放弃。"""

    def __init__(
        self,
        frame: CapturedFrame,
        brightness: int,
        contrast: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("拍照预览确认")
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        info = QLabel(f"当前生效参数：亮度 {brightness}，对比度 {contrast}")
        info.setStyleSheet("font-weight: 600;")
        layout.addWidget(info)

        preview = QLabel()
        preview.setAlignment(Qt.AlignCenter)
        image = QImage(
            frame.rgb_bytes, frame.width, frame.height, frame.width * 3, QImage.Format_RGB888
        ).copy()
        preview.setPixmap(
            QPixmap.fromImage(image).scaled(320, 320, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        )
        layout.addWidget(preview)

        buttons = QDialogButtonBox()
        buttons.addButton("确认保存为 DICOM", QDialogButtonBox.AcceptRole)
        buttons.addButton("放弃", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class CaptureTab(QWidget):
    """任务二主工作区：设备连接/预览/调参/采集确认，与 CaptureService 解耦编排。"""

    image_saved = pyqtSignal(str)  # sop_instance_uid

    def __init__(
        self,
        capture_service: CaptureService,
        session: ExamSession,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._capture_service = capture_service
        self._session = session

        self._adapter: DeviceAdapter | None = None
        self._current_device = None
        self._preview_worker: _PreviewWorker | None = None
        self._preview_ok = False
        self._has_valid_frame = False
        self._current_frame: CapturedFrame | None = None
        self._last_frame_at: float | None = None
        self._frame_count = 0
        self._fps_start = time.monotonic()

        self._build_ui()
        self._connect_signals()

        self._timeout_timer = QTimer(self)
        self._timeout_timer.setInterval(int(PREVIEW_TIMEOUT_SECONDS * 1000))
        self._timeout_timer.timeout.connect(self._check_preview_timeout)

        self._session.subscribe(self._on_session_changed)
        self._on_session_changed(self._session.current_exam)
        self._update_button_states()

    # ---------- UI 构建 ----------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        self.feedback_label = QLabel(
            "提示：请先在任务一确认采集上下文，然后选择设备连接并采集。"
        )
        self.feedback_label.setStyleSheet(FEEDBACK_INFO)
        self.feedback_label.setWordWrap(True)
        root.addWidget(self.feedback_label)

        columns = QHBoxLayout()
        columns.setSpacing(12)
        columns.addWidget(self._build_device_column(), stretch=5)
        columns.addWidget(self._build_adjust_column(), stretch=3)
        root.addLayout(columns, stretch=1)

    def _build_device_column(self) -> QGroupBox:
        box = QGroupBox("1. 设备连接、实时预览与状态（FR-04 / FR-05）")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        device_row = QHBoxLayout()
        self.device_combo = QComboBox()
        self.device_combo.addItem("Mock 内窥镜（无硬件调试）", "mock")
        self.device_combo.addItem("HD WebCam（真实 UVC 设备，自动匹配）", "uvc")
        self.connect_btn = QPushButton("连接设备")
        self.connect_btn.setProperty("role", "primary")
        self.disconnect_btn = QPushButton("断开")
        self.disconnect_btn.setEnabled(False)
        device_row.addWidget(self.device_combo, stretch=1)
        device_row.addWidget(self.connect_btn)
        device_row.addWidget(self.disconnect_btn)
        layout.addLayout(device_row)

        self.status_label = QLabel("状态：未连接")
        self.status_label.setStyleSheet(FEEDBACK_INFO)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.fps_label = QLabel("帧率：-- fps")
        self.fps_label.setStyleSheet("font-weight: 600;")
        layout.addWidget(self.fps_label)

        self.preview_label = QLabel("预览画面（未连接）")
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumSize(360, 320)
        self.preview_label.setStyleSheet(
            "background-color: #0B1220; color: #9FB3C8; border: 1px solid #243B53; border-radius: 6px;"
        )
        layout.addWidget(self.preview_label, stretch=1)

        return box

    def _build_adjust_column(self) -> QWidget:
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        adjust_box = QGroupBox("2. 亮度/对比度调参（预览与保存像素一致，FR-06）")
        adjust_layout = QVBoxLayout(adjust_box)
        adjust_layout.setSpacing(6)

        # 每个参数两行：上面是名称和当前值，下面滑块独占整行，尽量拉长便于拖动
        self.brightness_slider = self._make_param_slider()
        self.brightness_value_label = self._make_value_label(BRIGHTNESS_DEFAULT)
        self._add_param_block(adjust_layout, "亮度", self.brightness_slider, self.brightness_value_label)
        adjust_layout.addSpacing(8)

        self.contrast_slider = self._make_param_slider()
        self.contrast_value_label = self._make_value_label(CONTRAST_DEFAULT)
        self._add_param_block(adjust_layout, "对比度", self.contrast_slider, self.contrast_value_label)
        adjust_layout.addSpacing(8)

        self.reset_params_btn = QPushButton("恢复默认")
        adjust_layout.addWidget(self.reset_params_btn)

        layout.addWidget(adjust_box)

        capture_box = QGroupBox("3. 采集与保存（FR-07 / FR-08 / FR-09）")
        capture_layout = QVBoxLayout(capture_box)
        capture_layout.setSpacing(8)

        capture_hint = QLabel("拍照后进入确认弹窗：确认即原子落盘为 DICOM 并入库，放弃则不落盘。")
        capture_hint.setWordWrap(True)
        capture_layout.addWidget(capture_hint)

        self.capture_btn = QPushButton("拍照采集")
        self.capture_btn.setProperty("role", "success")
        self.capture_btn.setMinimumHeight(36)
        self.capture_btn.setEnabled(False)
        capture_layout.addWidget(self.capture_btn)

        layout.addWidget(capture_box)
        layout.addStretch(1)
        return column

    def _make_param_slider(self) -> QSlider:
        slider = QSlider(Qt.Horizontal)
        slider.setRange(BRIGHTNESS_MIN, BRIGHTNESS_MAX)
        slider.setSingleStep(BRIGHTNESS_STEP)
        slider.setPageStep(BRIGHTNESS_STEP * 2)
        slider.setValue(BRIGHTNESS_DEFAULT)
        slider.setMinimumHeight(32)
        slider.setMinimumWidth(200)
        slider.setStyleSheet(_SLIDER_STYLE)
        return slider

    @staticmethod
    def _format_param(value: int) -> str:
        return f"{value:+d}" if value else "0"

    def _make_value_label(self, value: int) -> QLabel:
        # 固定宽度：数值从 "0" 变成 "-100" 时标签不变宽，滑块长度也就不跟着变（否则拖动时会抖）
        label = QLabel(self._format_param(value))
        label.setAlignment(Qt.AlignCenter)
        label.setFixedWidth(label.fontMetrics().horizontalAdvance("-100") + 24)
        label.setStyleSheet(
            "font-weight: 700; color: #102A43; background-color: #F0F4F8; "
            "border: 1px solid #D9E2EC; border-radius: 4px; padding: 3px 0;"
        )
        return label

    @staticmethod
    def _add_param_block(layout: QVBoxLayout, title: str, slider: QSlider, value_label: QLabel) -> None:
        header = QHBoxLayout()
        name = QLabel(title)
        name.setStyleSheet("font-weight: 600;")
        header.addWidget(name)
        header.addStretch(1)
        range_hint = QLabel(f"{BRIGHTNESS_MIN} ~ +{BRIGHTNESS_MAX}")
        range_hint.setStyleSheet("color: #829AB1;")
        header.addWidget(range_hint)
        header.addWidget(value_label)
        layout.addLayout(header)
        layout.addWidget(slider)

    # ---------- 信号连接 ----------

    def _connect_signals(self) -> None:
        self.connect_btn.clicked.connect(self._on_connect_clicked)
        self.disconnect_btn.clicked.connect(self._on_disconnect_clicked)
        self.capture_btn.clicked.connect(self._on_capture_clicked)
        self.reset_params_btn.clicked.connect(self._on_reset_params)

        self.brightness_slider.valueChanged.connect(self._on_brightness_changed)
        self.contrast_slider.valueChanged.connect(self._on_contrast_changed)

    # ---------- 状态展示 ----------

    def _set_status(self, text: str, level: str = "info") -> None:
        self.status_label.setText(f"状态：{text}")
        if level == "ok":
            self.status_label.setStyleSheet(FEEDBACK_SUCCESS)
        elif level == "error":
            self.status_label.setStyleSheet(FEEDBACK_ERROR)
        else:
            self.status_label.setStyleSheet(FEEDBACK_INFO)

    def _show_feedback(self, message: str, level: str = "info") -> None:
        self.feedback_label.setText(message)
        if level == "success":
            self.feedback_label.setStyleSheet(FEEDBACK_SUCCESS)
        elif level == "error":
            self.feedback_label.setStyleSheet(FEEDBACK_ERROR)
        else:
            self.feedback_label.setStyleSheet(FEEDBACK_INFO)

    # ---------- 设备连接/断开 ----------

    def _on_connect_clicked(self) -> None:
        kind = self.device_combo.currentData()
        if kind == "mock":
            adapter: DeviceAdapter = MockDeviceAdapter()
        else:
            adapter = UvcDeviceAdapter()

        try:
            device = adapter.connect()
        except Exception as exc:
            self._adapter = None
            self._set_status("连接失败", "error")
            self._show_feedback(f"连接失败：{exc}", "error")
            self._update_button_states()
            return

        self._adapter = adapter
        self._current_device = device
        self._set_status(f"已连接：{device.name}（{device.width}×{device.height}@{device.fps}fps）", "ok")
        self._show_feedback("设备已连接，开始实时预览。", "success")
        self._start_preview()
        self._update_button_states()

    def _release_device(self) -> None:
        """停止预览并释放摄像头，界面回到未连接状态。"""
        self._stop_preview()
        adapter = self._adapter
        self._adapter = None
        self._current_device = None
        if adapter is not None:
            try:
                adapter.disconnect()
            except Exception:
                pass

    def _on_disconnect_clicked(self) -> None:
        self._release_device()
        self._set_status("已断开", "info")
        self.fps_label.setText("帧率：-- fps")
        self.preview_label.clear()
        self.preview_label.setText("预览画面（未连接）")
        self._show_feedback("设备已断开。", "info")
        self._update_button_states()

    # ---------- 预览线程与超时检测 ----------

    def _start_preview(self) -> None:
        self._stop_worker()
        self._preview_ok = True
        self._has_valid_frame = False
        self._current_frame = None
        self._frame_count = 0
        self._fps_start = time.monotonic()
        self._last_frame_at = time.monotonic()

        worker = _PreviewWorker(self._adapter)
        worker.frame_ready.connect(self._on_frame_ready)
        worker.error.connect(self._on_preview_error)
        self._preview_worker = worker
        worker.start()
        self._timeout_timer.start()

    def _stop_worker(self) -> None:
        self._timeout_timer.stop()
        worker = self._preview_worker
        self._preview_worker = None
        if worker is not None:
            worker.stop()

    def _stop_preview(self) -> None:
        self._stop_worker()
        self._preview_ok = False
        self._has_valid_frame = False
        self._last_frame_at = None
        self._current_frame = None

    def _on_frame_ready(self, frame: CapturedFrame) -> None:
        self._last_frame_at = time.monotonic()
        self._has_valid_frame = True
        self._current_frame = frame
        self._frame_count += 1
        self._update_preview_image(frame)
        self._update_fps()
        self._update_button_states()

    def _on_preview_error(self, message: str) -> None:
        self._mark_preview_stale(f"预览中断：{message}")

    def _check_preview_timeout(self) -> None:
        """2 秒无新帧超时检测：明确标记冻结/断开并禁用采集，绝不把旧画面当实时。"""
        if not self._preview_ok or self._last_frame_at is None:
            return
        if time.monotonic() - self._last_frame_at > PREVIEW_TIMEOUT_SECONDS:
            self._mark_preview_stale(
                "预览超时：超过 2 秒未收到新帧（设备可能冻结或断开）"
            )

    def _mark_preview_stale(self, message: str) -> None:
        # 超时或断开：释放设备回到未连接状态（PRD FR-05），并撤下最后一帧，
        # 避免冻结画面被误认为实时画面
        self._release_device()
        self.preview_label.clear()
        self.preview_label.setText("⚠ 无视频信号，预览已停止\n请检查内窥镜连接后重新点「连接设备」")
        self._set_status(message, "error")
        self.fps_label.setText("帧率：-- fps")
        self._show_feedback(message, "error")
        self._update_button_states()

    def _update_fps(self) -> None:
        elapsed = time.monotonic() - self._fps_start
        if elapsed >= 1.0:
            fps = self._frame_count / elapsed
            self.fps_label.setText(f"帧率：{fps:.1f} fps")
            self._frame_count = 0
            self._fps_start = time.monotonic()

    def _update_preview_image(self, frame: CapturedFrame) -> None:
        # 预览按当前滑块实时套用亮度/对比度（PRD FR-06），与拍照存图用同一个公式
        rgb = adjust_brightness_contrast_bytes(
            frame.rgb_bytes, self.brightness_slider.value(), self.contrast_slider.value()
        )
        image = QImage(
            rgb, frame.width, frame.height, frame.width * 3, QImage.Format_RGB888
        ).copy()
        pixmap = QPixmap.fromImage(image)
        self.preview_label.setText("")
        self.preview_label.setPixmap(
            pixmap.scaled(self.preview_label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        )

    # ---------- 采集 / 确认 / 放弃 ----------

    def _on_capture_clicked(self) -> None:
        if self._adapter is None:
            self._show_feedback("请先连接设备再采集。", "error")
            return

        brightness = self.brightness_slider.value()
        contrast = self.contrast_slider.value()
        try:
            pending = self._capture_service.capture(
                self._adapter, brightness=brightness, contrast=contrast
            )
        except Exception as exc:
            self._show_feedback(f"采集失败：{exc}", "error")
            self._mark_preview_stale(f"采集失败（设备可能断开）：{exc}")
            return

        if self._prompt_confirm(pending, brightness, contrast):
            try:
                image = self._capture_service.confirm_capture(pending)
            except Exception as exc:
                self._show_feedback(f"保存失败：{exc}", "error")
                return
            self._show_feedback(
                f"已保存 DICOM（SOP Instance UID：{image.sop_instance_uid}）", "success"
            )
            self.image_saved.emit(image.sop_instance_uid)
        else:
            self._capture_service.discard_capture(pending)
            self._show_feedback("已放弃本次采集，未落盘未入库。", "info")

    def _prompt_confirm(
        self, pending: PendingCapture, brightness: int, contrast: int
    ) -> bool:
        """弹窗征得技师确认；测试中可打桩替换为 True/False。"""
        dialog = _CaptureConfirmDialog(pending.frame, brightness, contrast, self)
        return dialog.exec_() == QDialog.Accepted

    def _on_reset_params(self) -> None:
        self.brightness_slider.setValue(BRIGHTNESS_DEFAULT)
        self.contrast_slider.setValue(CONTRAST_DEFAULT)
        self._show_feedback("已恢复默认亮度/对比度（0 / 0）。", "info")

    def _on_brightness_changed(self, value: int) -> None:
        self.brightness_value_label.setText(self._format_param(value))

    def _on_contrast_changed(self, value: int) -> None:
        self.contrast_value_label.setText(self._format_param(value))

    # ---------- 会话与按钮状态 ----------

    def _on_session_changed(self, endo_exam: EndoscopicExam | None) -> None:
        self._update_button_states()

    def _update_button_states(self) -> None:
        previewing = self._adapter is not None and self._preview_ok
        has_frame = previewing and self._has_valid_frame
        self.connect_btn.setEnabled(self._adapter is None)
        self.disconnect_btn.setEnabled(self._adapter is not None)
        self.capture_btn.setEnabled(has_frame and self._session.is_confirmed)
        # 无有效帧时禁用调参（PRD FR-06）
        self.brightness_slider.setEnabled(has_frame)
        self.contrast_slider.setEnabled(has_frame)
        self.reset_params_btn.setEnabled(has_frame)

    # ---------- 生命周期 ----------

    def shutdown(self) -> None:
        """停止预览线程、释放设备并退订会话监听。"""
        self._stop_preview()
        if self._adapter is not None:
            try:
                self._adapter.disconnect()
            except Exception:
                pass
            self._adapter = None
        self._session.unsubscribe(self._on_session_changed)

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)
