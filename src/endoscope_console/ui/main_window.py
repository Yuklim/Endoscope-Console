"""内窥镜采集 Console 主窗口：顶部常驻上下文栏 + 三阶段任务标签页。"""

from __future__ import annotations

from PyQt5.QtGui import QCloseEvent
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStatusBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from endoscope_console.models.domain import EndoscopicExam
from endoscope_console.services.image_index_service import (
    ConsistencyReport,
    ImageIndexService,
)
from endoscope_console.services.patient_exam_service import PatientExamService
from endoscope_console.state.session import ExamSession
from endoscope_console.ui.image_browser_panel import ImageBrowserPanel
from endoscope_console.ui.patient_exam_tab import PatientExamTab
from endoscope_console.ui.styles import (
    APP_STYLESHEET,
    polish_combo_boxes,
    CONTEXT_BANNER_CONFIRMED,
    CONTEXT_BANNER_EMPTY,
    CONTEXT_BANNER_PENDING,
)


class CapturePlaceholderTab(QWidget):
    """任务二采集面板衔接占位页：验证内存 EndoscopicExam 跨标签页共享与确认门禁。"""

    def __init__(
        self,
        session: ExamSession,
        on_back_to_task1,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._session = session

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        title = QLabel("任务二：内窥镜设备连接、实时预览与 DICOM 存图（下一步实现）")
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #102A43;")
        layout.addWidget(title)

        self.gate_banner = QLabel()
        self.gate_banner.setWordWrap(True)
        layout.addWidget(self.gate_banner)

        self.active_exam_detail = QLabel()
        self.active_exam_detail.setWordWrap(True)
        self.active_exam_detail.setStyleSheet(
            "background-color: #FFFFFF; border: 1px solid #D9E2EC; "
            "border-radius: 6px; padding: 12px;"
        )
        layout.addWidget(self.active_exam_detail)

        row = QHBoxLayout()
        self.capture_demo_btn = QPushButton("开始采集（需先确认上下文）")
        self.capture_demo_btn.setProperty("role", "primary")
        self.back_btn = QPushButton("← 返回任务一录入/确认上下文")
        self.back_btn.clicked.connect(on_back_to_task1)
        row.addWidget(self.capture_demo_btn)
        row.addWidget(self.back_btn)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addStretch(1)

        self._session.subscribe(self.refresh_state)
        self.refresh_state(self._session.current_exam)

    def refresh_state(self, endo_exam: EndoscopicExam | None) -> None:
        if endo_exam is None:
            self.gate_banner.setText("采集已锁定：请先在任务一中创建或选择检查。")
            self.gate_banner.setStyleSheet(CONTEXT_BANNER_EMPTY)
            self.active_exam_detail.setText("当前内存对象：None")
            self.capture_demo_btn.setEnabled(False)
            self.capture_demo_btn.setText("开始采集（未选择检查）")
            return

        if not endo_exam.confirmed:
            self.gate_banner.setText(
                "采集已锁定：检测到内存中有 EndoscopicExam，但尚未经技师确认。"
            )
            self.gate_banner.setStyleSheet(CONTEXT_BANNER_PENDING)
            self.capture_demo_btn.setEnabled(False)
            self.capture_demo_btn.setText("开始采集（等待确认上下文）")
        else:
            self.gate_banner.setText(
                "采集上下文已确认！任务二已读取到内存中的 EndoscopicExam，可直接进入采集与编码。"
            )
            self.gate_banner.setStyleSheet(CONTEXT_BANNER_CONFIRMED)
            self.capture_demo_btn.setEnabled(True)
            self.capture_demo_btn.setText("采集上下文已就绪（待接入任务二设备流）")

        self.active_exam_detail.setText(
            f"读取到的内存对象：EndoscopicExam @ {hex(id(endo_exam))}\n"
            f"患者：{endo_exam.patient_name}（{endo_exam.patient_id}）\n"
            f"检查 ID：{endo_exam.exam_id} | 时间：{endo_exam.exam_datetime}\n"
            f"Study Instance UID：{endo_exam.study_instance_uid}\n"
            f"检查类型：{endo_exam.exam_type or '-'} | 部位：{endo_exam.body_part or '-'} | 技师：{endo_exam.operator_name or '-'}"
        )


class TransferPlaceholderTab(QWidget):
    """任务三发送到 PACS 衔接占位页。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("任务三：DICOM 图像清单与 PACS 发送（C-STORE，后续实现）")
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #102A43;")
        desc = QLabel(
            "本页面将从 SQLite images 表读取已保存图像，提供接收端配置、C-ECHO 连通测试、"
            "逐张 C-STORE 发送、协议层状态展示与失败重试（仅成功时置 sent=1）。"
        )
        desc.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(desc)
        layout.addStretch(1)


class MainWindow(QMainWindow):
    """内窥镜采集 Console 桌面主窗口（成员 B 负责总装集成）。"""

    def __init__(
        self,
        patient_exam_service: PatientExamService,
        *,
        image_index_service: ImageIndexService | None = None,
        startup_report: ConsistencyReport | None = None,
    ) -> None:
        super().__init__()
        self._service = patient_exam_service
        self._session = patient_exam_service.session
        self._image_index_service = image_index_service

        self.setWindowTitle("内窥镜采集 Console（课程项目 A）")
        self.resize(1320, 800)
        self.setStyleSheet(APP_STYLESHEET)

        central = QWidget(self)
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(12, 10, 12, 10)
        main_layout.setSpacing(10)

        # 顶部常驻采集上下文栏（PRD FR-03）
        self.top_context_bar = QLabel()
        self.top_context_bar.setWordWrap(True)
        main_layout.addWidget(self.top_context_bar)

        # 主工作区标签页
        self.tabs = QTabWidget()
        self.patient_exam_tab = PatientExamTab(self._service, self)
        self.capture_tab: QWidget = CapturePlaceholderTab(
            self._session, lambda: self.tabs.setCurrentIndex(0), self
        )
        self.image_browser_panel: ImageBrowserPanel | None = (
            ImageBrowserPanel(self._image_index_service, self._session, self)
            if self._image_index_service is not None
            else None
        )
        self.transfer_tab: QWidget = TransferPlaceholderTab(self)

        self.tabs.addTab(self.patient_exam_tab, "任务一：患者与检查录入")
        self.tabs.addTab(self.capture_tab, "任务二：采集与存图")
        if self.image_browser_panel is not None:
            self.tabs.addTab(self.image_browser_panel, "数据库与影像索引")
        self.tabs.addTab(self.transfer_tab, "任务三：发送到 PACS")
        main_layout.addWidget(self.tabs, stretch=1)

        self.patient_exam_tab.proceed_to_capture_requested.connect(
            lambda: self.tabs.setCurrentIndex(1)
        )
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # 底部教学原型边界声明（PRD 第 8 章）
        status_bar = QStatusBar(self)
        status_bar.showMessage(
            "课程教学原型（非临床诊断软件，不宣称医疗器械注册；演示请使用虚构患者资料）"
        )
        self.setStatusBar(status_bar)

        self._session.subscribe(self._on_session_changed)
        self._on_session_changed(self._session.current_exam)
        polish_combo_boxes(self)

        # 启动自检发现问题时，在索引页提示，并在标签名上加标记，避免技师错过
        if (
            startup_report is not None
            and startup_report.has_issues
            and self.image_browser_panel is not None
        ):
            self.image_browser_panel.show_consistency_report(startup_report, "启动自检")
            idx = self.tabs.indexOf(self.image_browser_panel)
            self.tabs.setTabText(idx, "数据库与影像索引 ⚠")

    def _retire_placeholder(self, placeholder: QWidget) -> None:
        """删除被替换的占位页前，先取消它对当前检查的监听。

        否则占位页的控件销毁后，下一次创建/确认检查时会回调到已删除的 QLabel 而报错，
        排在它后面的监听者（顶部上下文栏、采集页）也收不到通知。
        """
        refresh = getattr(placeholder, "refresh_state", None)
        if callable(refresh):
            self._session.unsubscribe(refresh)
        placeholder.deleteLater()

    def attach_capture_tab(self, capture_tab: QWidget) -> None:
        """总装入口：成员 A 的 CaptureTab 合入后，一行替换占位页并联动索引刷新。"""
        idx = self.tabs.indexOf(self.capture_tab)
        if idx >= 0:
            self.tabs.removeTab(idx)
            self._retire_placeholder(self.capture_tab)
            self.capture_tab = capture_tab
            self.tabs.insertTab(idx, self.capture_tab, "任务二：采集与存图")
            polish_combo_boxes(capture_tab)
        if hasattr(capture_tab, "image_saved"):
            capture_tab.image_saved.connect(self._on_external_data_changed)

    def attach_transfer_tab(self, transfer_tab: QWidget) -> None:
        """总装入口：成员 C 的 TransferTab 合入后，一行替换占位页并联动索引刷新。"""
        idx = self.tabs.indexOf(self.transfer_tab)
        if idx >= 0:
            self.tabs.removeTab(idx)
            self._retire_placeholder(self.transfer_tab)
            self.transfer_tab = transfer_tab
            self.tabs.insertTab(idx, self.transfer_tab, "任务三：发送到 PACS")
            polish_combo_boxes(transfer_tab)
        if hasattr(transfer_tab, "transfer_completed"):
            transfer_tab.transfer_completed.connect(self._on_external_data_changed)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt 命名)
        # 发送线程还在跑时关闭窗口会中断 C-STORE，结果变成"待确认"，所以先拦下
        if getattr(self.transfer_tab, "is_busy", False):
            QMessageBox.warning(
                self,
                "正在发送",
                "图像正在发送到 PACS，请等待完成，或先点「停止」并等当前这张发完后再关闭。",
            )
            event.ignore()
            return
        # 子页面的 closeEvent 不会随主窗口关闭触发，这里显式停掉预览线程并释放摄像头
        shutdown = getattr(self.capture_tab, "shutdown", None)
        if callable(shutdown):
            shutdown()
        super().closeEvent(event)

    def _on_external_data_changed(self, *_: object) -> None:
        if self.image_browser_panel is not None:
            self.image_browser_panel.refresh_all()
        if hasattr(self.transfer_tab, "refresh_images"):
            self.transfer_tab.refresh_images()

    def _on_tab_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is self.image_browser_panel and self.image_browser_panel is not None:
            self.tabs.setTabText(index, "数据库与影像索引")
            self.image_browser_panel.refresh_all()
        elif widget is self.transfer_tab and hasattr(self.transfer_tab, "refresh_images"):
            self.transfer_tab.refresh_images()

    def _on_session_changed(self, endo_exam: EndoscopicExam | None) -> None:
        if endo_exam is None:
            self.top_context_bar.setText(
                "当前采集上下文：未选择患者与检查 —— 请先在「任务一」建档并创建检查"
            )
            self.top_context_bar.setStyleSheet(CONTEXT_BANNER_EMPTY)
        elif not endo_exam.confirmed:
            self.top_context_bar.setText(
                f"当前采集上下文：{endo_exam.summary_text()} —— 尚未确认，禁止采集"
            )
            self.top_context_bar.setStyleSheet(CONTEXT_BANNER_PENDING)
        else:
            self.top_context_bar.setText(
                f"当前采集上下文：{endo_exam.summary_text()} —— 已锁定归属，可进行采集"
            )
            self.top_context_bar.setStyleSheet(CONTEXT_BANNER_CONFIRMED)
