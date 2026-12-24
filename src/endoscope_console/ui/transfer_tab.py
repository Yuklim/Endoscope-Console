"""任务三界面：接收端配置、C-ECHO、图像清单勾选发送、失败重试、Secondary Capture 降级与发送历史。"""

from __future__ import annotations

import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import Callable

from PyQt5.QtCore import QCoreApplication, QTimer, Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from endoscope_console.config import DEFAULT_CALLING_AE_TITLE, DEFAULT_PACS_PORT
from endoscope_console.dicom.contract import SECONDARY_CAPTURE_IMAGE_STORAGE
from endoscope_console.models.domain import EndoscopicExam
from endoscope_console.models.enums import ImageStatus, TransferResult
from endoscope_console.services.transfer_service import (
    NOT_CONFIGURED_MESSAGE,
    BatchSummary,
    SendResult,
    TransferService,
)
from endoscope_console.state.session import ExamSession
from endoscope_console.storage.repositories import ImageIndexRow
from endoscope_console.transfer.comm_log import parse_day
from endoscope_console.transfer.scu import EchoOutcome
from endoscope_console.transfer.worker import TransferJob, TransferWorker
from endoscope_console.ui.styles import FEEDBACK_ERROR, FEEDBACK_INFO, FEEDBACK_SUCCESS

_STATUS_TEXT: dict[ImageStatus, str] = {
    ImageStatus.SAVED: "已本地保存",
    ImageStatus.SENDING: "发送中",
    ImageStatus.SENT: "发送成功",
    ImageStatus.SEND_FAILED: "发送失败",
    ImageStatus.UNKNOWN: "状态待确认",
    ImageStatus.FILE_MISSING: "文件缺失",
}

_RESULT_TEXT: dict[TransferResult, str] = {
    TransferResult.SENDING: "发送中",
    TransferResult.SUCCESS: "成功",
    TransferResult.WARNING: "成功（带警告）",
    TransferResult.FAILED: "失败",
    TransferResult.UNKNOWN: "待确认",
}

_RETRYABLE = (ImageStatus.SEND_FAILED, ImageStatus.UNKNOWN)
# 通信日志页最多显示的行数（更多的用导出查看，避免界面卡顿）
COMM_LOG_VIEW_MAX_LINES = 2000
COMM_LOG_TAB_INDEX = 1


class TransferTab(QWidget):
    """任务三：发送到 PACS（成员 C）。"""

    schedule_status = pyqtSignal(str)
    scheduled_batch_finished = pyqtSignal()
    transfer_completed = pyqtSignal(str)  # 每张图像一次发送尝试结束后发射 sop_instance_uid

    def __init__(
        self,
        transfer_service: TransferService,
        session: ExamSession,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = transfer_service
        self._session = session
        self._rows: list[ImageIndexRow] = []
        self._worker: TransferWorker | None = None
        # 降级确认可替换（自动化测试里不弹窗）；参数为需要降级的图像张数
        self.confirm_fallback: Callable[[int], bool] = self._ask_fallback
        # 导出路径选择可替换（自动化测试里不弹文件对话框）；参数为建议的文件路径
        self.choose_comm_log_path: Callable[[str], str] = self._choose_comm_log_path

        self.schedule_timer = QTimer(self)
        self.schedule_timer.timeout.connect(self._scheduled_tick)
        self._scheduled_running = False
        self._refresh_pending = False
        self._dialog_open = False
        self._schedule_id = None
        self._build_ui()
        self._connect_signals()
        self._load_config_into_form()
        self._restore_schedule()
        self._session.subscribe(self._on_session_changed)
        self.refresh_images()
        self.refresh_comm_log()

    # ---------- UI 构建 ----------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        config_box = QGroupBox("PACS 连接设置")
        config_layout = QVBoxLayout(config_box)
        form_row = QHBoxLayout()
        form = QFormLayout()
        self.host_input = QLineEdit()
        self.host_input.setPlaceholderText("如 192.168.1.20")
        self.port_input = QLineEdit()
        self.port_input.setPlaceholderText(f"如 {DEFAULT_PACS_PORT}")
        form.addRow("接收端主机：", self.host_input)
        form.addRow("端口：", self.port_input)
        form2 = QFormLayout()
        self.calling_ae_input = QLineEdit(DEFAULT_CALLING_AE_TITLE)
        self.called_ae_input = QLineEdit()
        self.called_ae_input.setPlaceholderText("由接收端提供")
        form2.addRow("本地 Calling AE：", self.calling_ae_input)
        form2.addRow("对端 Called AE：", self.called_ae_input)
        form_row.addLayout(form, stretch=1)
        form_row.addLayout(form2, stretch=1)
        btn_col = QVBoxLayout()
        self.save_config_btn = QPushButton("保存配置")
        self.save_config_btn.setProperty("role", "primary")
        self.echo_btn = QPushButton("测试连通 (C-ECHO)")
        btn_col.addWidget(self.save_config_btn)
        btn_col.addWidget(self.echo_btn)
        form_row.addLayout(btn_col)
        config_layout.addLayout(form_row)

        self.target_label = QLabel()
        self.target_label.setWordWrap(True)
        target_row = QHBoxLayout()
        target_row.addWidget(self.target_label, stretch=1)
        self.settings_btn = QPushButton("连接设置")
        self.settings_btn.setCheckable(True)
        self.settings_btn.toggled.connect(config_box.setVisible)
        config_box.hide()
        self.schedule_btn = QPushButton()
        self.schedule_btn.clicked.connect(self._edit_schedule)
        target_row.addWidget(self.schedule_btn)
        target_row.addWidget(self.settings_btn)
        root.addLayout(target_row)
        root.addWidget(config_box)

        self.feedback_label = QLabel("请核对接收端和患者信息，勾选影像后发送。")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setStyleSheet(FEEDBACK_INFO)
        root.addWidget(self.feedback_label)

        splitter = QSplitter(Qt.Vertical)
        splitter.addWidget(self._build_image_list())
        self.bottom_tabs = QTabWidget()
        self.bottom_tabs.addTab(self._build_history(), "发送历史")
        self.bottom_tabs.addTab(self._build_comm_log(), "DICOM 通信日志")
        self.bottom_tabs.currentChanged.connect(
            lambda index: self.refresh_comm_log() if index == COMM_LOG_TAB_INDEX else None
        )
        splitter.addWidget(self.bottom_tabs)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, stretch=1)

    def _build_image_list(self) -> QGroupBox:
        box = QGroupBox("选择影像")
        layout = QVBoxLayout(box)

        bar = QHBoxLayout()
        self.only_current_exam_cb = QCheckBox("只看当前检查")
        self.only_current_exam_cb.setChecked(True)
        self.only_unsent_cb = QCheckBox("只看未发送")
        self.only_unsent_cb.setChecked(True)
        self.check_all_btn = QPushButton("全选")
        self.send_selected_btn = QPushButton("发送勾选图像")
        self.send_selected_btn.setProperty("role", "primary")
        self.retry_failed_btn = QPushButton("重试失败 / 待确认")
        self.stop_btn = QPushButton("停止本批")
        self.stop_btn.setEnabled(False)
        bar.addWidget(self.only_current_exam_cb)
        bar.addWidget(self.only_unsent_cb)
        bar.addStretch(1)
        bar.addWidget(self.check_all_btn)
        bar.addWidget(self.send_selected_btn)
        bar.addWidget(self.retry_failed_btn)
        bar.addWidget(self.stop_btn)
        layout.addLayout(bar)

        self.progress_label = QLabel("")
        layout.addWidget(self.progress_label)

        self.empty_label = QLabel("没有可显示的图像（可取消上方筛选，或先在采集页保存图像）。")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setStyleSheet("color: #64748B; padding: 10px;")
        self.empty_label.setVisible(False)
        layout.addWidget(self.empty_label)

        self.image_table = QTableWidget(0, 8)
        self.image_table.setHorizontalHeaderLabels(
            ["发送", "采集时间", "患者", "检查 ID", "SOP Instance UID", "状态", "图号", "最近结果"]
        )
        self.image_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.image_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.image_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.image_table.verticalHeader().setVisible(False)
        header = self.image_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        self.image_table.setColumnHidden(4, True)  # 保留完整 UID 用于选中与刷新
        layout.addWidget(self.image_table, stretch=1)
        return box

    def _build_history(self) -> QGroupBox:
        box = QGroupBox("所选影像的发送记录")
        layout = QVBoxLayout(box)
        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        layout.addWidget(self.result_label)
        self.history_table = QTableWidget(0, 8)
        self.history_table.setHorizontalHeaderLabels(
            ["ID", "开始时间", "结束时间", "目标", "对象类型", "结果", "状态码", "说明"]
        )
        self.history_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.history_table.horizontalHeader().setSectionResizeMode(7, QHeaderView.Stretch)
        details_btn = QCheckBox("显示技术详情")
        layout.addWidget(details_btn)
        for column in (0, 4, 6):
            self.history_table.setColumnHidden(column, True)
            details_btn.toggled.connect(
                lambda visible, col=column: self.history_table.setColumnHidden(col, not visible)
            )
        layout.addWidget(self.history_table)
        return box

    def _build_comm_log(self) -> QWidget:
        """DICOM 通信日志：逐步记录关联、协商、请求/响应、状态码和耗时，可导出供联调排查。"""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        row = QHBoxLayout()
        row.addWidget(QLabel("日期："))
        self.comm_date_input = QLineEdit(date.today().isoformat())
        self.comm_date_input.setPlaceholderText("YYYY-MM-DD，留空为全部")
        self.comm_date_input.setFixedWidth(190)
        row.addWidget(self.comm_date_input)
        self.comm_selected_only_cb = QCheckBox("只看选中图像")
        row.addWidget(self.comm_selected_only_cb)
        row.addStretch(1)
        self.comm_count_label = QLabel("")
        self.comm_count_label.setStyleSheet("color: #627D98;")
        row.addWidget(self.comm_count_label)
        self.comm_refresh_btn = QPushButton("刷新")
        self.comm_export_btn = QPushButton("导出通信日志…")
        self.comm_export_btn.setProperty("role", "primary")
        row.addWidget(self.comm_refresh_btn)
        row.addWidget(self.comm_export_btn)
        layout.addLayout(row)

        self.comm_log_view = QPlainTextEdit()
        self.comm_log_view.setReadOnly(True)
        self.comm_log_view.setLineWrapMode(QPlainTextEdit.NoWrap)
        # 等宽字体要写在样式表里：全局样式表的 font-family 会盖过 setFont
        mono = "Consolas" if sys.platform.startswith("win") else ("Menlo" if sys.platform == "darwin" else "monospace")
        self.comm_log_view.setStyleSheet(f'font-family: "{mono}"; font-size: 12px;')
        self.comm_log_view.setMinimumHeight(76)
        self.comm_log_view.setPlaceholderText("还没有通信记录：测试连通或发送图像后，这里会逐步显示每次 DICOM 通信的过程。")
        layout.addWidget(self.comm_log_view, stretch=1)

        hint = QLabel(
            "每行：时间 级别 [操作编号] 内容，同一次通信的编号相同。排查失败时依次看："
            "TCP 是否连上 → 关联是否被拒（原因）→ 上下文是否被接受 → C-STORE-RSP 状态码。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #627D98;")
        layout.addWidget(hint)

        enabled = self._service.has_comm_log
        for widget in (self.comm_date_input, self.comm_selected_only_cb, self.comm_refresh_btn, self.comm_export_btn):
            widget.setEnabled(enabled)
        return page

    def _comm_log_filters(self) -> tuple[date | None, str | None]:
        day = parse_day(self.comm_date_input.text())
        uid = self._selected_uid() if self.comm_selected_only_cb.isChecked() else None
        return day, (uid or None)

    def refresh_comm_log(self) -> None:
        if not self._service.has_comm_log:
            return
        try:
            day, uid = self._comm_log_filters()
        except ValueError as exc:
            self._show_feedback(str(exc), "error")
            return
        if self.comm_selected_only_cb.isChecked() and not uid:
            self.comm_log_view.setPlainText("")
            self.comm_count_label.setText("请先在上方图像清单中选中一张图像")
            return
        lines = self._service.read_comm_log(date_from=day, date_to=day, sop_instance_uid=uid)
        shown = lines[-COMM_LOG_VIEW_MAX_LINES:]
        self.comm_log_view.setPlainText("\n".join(shown))
        # 滚到最新一行，但横向停在行首，让时间和级别始终可见
        self.comm_log_view.verticalScrollBar().setValue(self.comm_log_view.verticalScrollBar().maximum())
        self.comm_log_view.horizontalScrollBar().setValue(0)
        more = f"（仅显示最后 {len(shown)} 行，导出可得全部）" if len(shown) < len(lines) else ""
        self.comm_count_label.setText(f"共 {len(lines)} 行{more}")

    def _choose_comm_log_path(self, suggested: str) -> str:
        path, _ = QFileDialog.getSaveFileName(self, "导出 DICOM 通信日志", suggested, "日志文件 (*.log);;文本文件 (*.txt)")
        return path

    def _on_export_comm_log(self) -> None:
        try:
            day, uid = self._comm_log_filters()
        except ValueError as exc:
            self._show_feedback(str(exc), "error")
            return
        if self.comm_selected_only_cb.isChecked() and not uid:
            self._show_feedback("已勾选「只看选中图像」，请先在图像清单中选中一张图像。", "error")
            return
        name = f"dicom_comm_{day.strftime('%Y%m%d') if day else 'all'}"
        if uid:
            name += f"_{uid[-12:]}"
        path = self.choose_comm_log_path(str(Path.home() / f"{name}.log"))
        if not path:
            return
        try:
            count = self._service.export_comm_log(path, date_from=day, date_to=day, sop_instance_uid=uid)
        except Exception as exc:
            self._show_feedback(f"导出通信日志失败：{exc}", "error")
            return
        self._show_feedback(f"已导出 DICOM 通信日志 {count} 行：{path}", "success")

    def _connect_signals(self) -> None:
        self.comm_refresh_btn.clicked.connect(self.refresh_comm_log)
        self.comm_export_btn.clicked.connect(self._on_export_comm_log)
        self.comm_selected_only_cb.toggled.connect(lambda _: self.refresh_comm_log())
        self.comm_date_input.returnPressed.connect(self.refresh_comm_log)
        self.save_config_btn.clicked.connect(self._on_save_config)
        self.echo_btn.clicked.connect(self._on_echo)
        self.only_current_exam_cb.toggled.connect(lambda _: self.refresh_images())
        self.only_unsent_cb.toggled.connect(lambda _: self.refresh_images())
        self.check_all_btn.clicked.connect(self._on_check_all)
        self.send_selected_btn.clicked.connect(self._on_send_selected)
        self.retry_failed_btn.clicked.connect(self._on_retry_failed)
        self.stop_btn.clicked.connect(self._on_stop)
        self.image_table.itemSelectionChanged.connect(self._refresh_history)

    # ---------- 通用 ----------

    def _show_feedback(self, message: str, level: str = "info") -> None:
        self.feedback_label.setText(message)
        style = {"success": FEEDBACK_SUCCESS, "error": FEEDBACK_ERROR}.get(level, FEEDBACK_INFO)
        self.feedback_label.setStyleSheet(style)

    @property
    def is_busy(self) -> bool:
        return self._worker is not None

    def _set_busy(self, busy: bool) -> None:
        for btn in (
            self.schedule_btn,
            self.save_config_btn,
            self.echo_btn,
            self.send_selected_btn,
            self.retry_failed_btn,
            self.check_all_btn,
        ):
            btn.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)

    def _start(self, job: TransferJob, on_done: Callable[[object], None]) -> None:
        if self.is_busy:
            return
        worker = TransferWorker(job, self)
        worker.progress.connect(self._on_progress)
        worker.job_finished.connect(lambda result: self._finish_worker(worker, on_done, result))
        worker.job_failed.connect(lambda msg: self._fail_worker(worker, msg))
        self._worker = worker
        self._set_busy(True)
        worker.start()

    def _finish_worker(self, worker: TransferWorker, on_done, result: object) -> None:
        worker.wait()
        worker.deleteLater()
        if self._worker is worker:
            self._worker = None
            self._set_busy(False)
        on_done(result)

    def _fail_worker(self, worker: TransferWorker, message: str) -> None:
        worker.wait()
        worker.deleteLater()
        if self._worker is worker:
            self._worker = None
            self._set_busy(False)
        if self._scheduled_running:
            self._scheduled_running = False
            self.schedule_status.emit("PACS 定时发送异常，请检查发送记录")
            self.progress_label.clear()
        self._show_feedback(f"后台任务异常：{message}", "error")
        self.refresh_images()

    def wait_for_idle(self) -> None:
        """等待后台任务（含它触发的后续任务）全部结束并处理完回调。供测试和关闭窗口时使用。"""
        while self._worker is not None:
            self._worker.wait()
            QCoreApplication.processEvents()

    def _restore_schedule(self) -> None:
        self.schedule_timer.stop()
        schedule = self._service.schedule()
        self._schedule_id = None
        if schedule:
            self._schedule_id, seconds = schedule
            self.schedule_timer.start(seconds * 1000)
            self.schedule_btn.setText(f"定时发送 · 每 {seconds} 秒")
            self._show_feedback("新保存的影像将自动发送。下方清单可用于手动补发。")
        else:
            self.schedule_btn.setText("定时发送 · 已关闭")
        self.schedule_status.emit(self.schedule_btn.text() if schedule else "")
        if self.isVisible():
            self.refresh_images()

    def _edit_schedule(self) -> None:
        config = self._service.get_config()
        if not config:
            self.settings_btn.setChecked(True)
            self._show_feedback("请先保存接收端，再启用定时发送。", "error")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("定时发送")
        form = QFormLayout(dialog)
        target = QLabel(config.target_summary)
        target.setTextFormat(Qt.PlainText)
        form.addRow("已保存的接收端", target)
        enabled = QCheckBox("自动发送所有检查中新保存的影像")
        enabled.setChecked(self.schedule_timer.isActive())
        form.addRow(enabled)
        interval = QSpinBox()
        interval.setRange(5, 3600)
        interval.setSuffix(" 秒")
        interval.setValue(self.schedule_timer.interval() // 1000 or 30)
        interval.setEnabled(enabled.isChecked())
        enabled.toggled.connect(interval.setEnabled)
        form.addRow("发送间隔", interval)
        form.addRow(QLabel(
            "仅在软件运行时发送，重启后继续。列表筛选不影响队列。\n"
            "关闭或重新保存接收端会取消排队，影像仍保存在本地。\n"
            "连接失败将在下一轮自动重试。结果不明时请核对接收端。"
        ))
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        self._dialog_open = True
        try:
            if dialog.exec_() == QDialog.Accepted:
                self._service.set_schedule(config.config_id, interval.value() if enabled.isChecked() else 0)
                self._restore_schedule()
                if not enabled.isChecked():
                    self._show_feedback("定时发送已关闭，未发送的影像可手动发送。")
        except (ValueError, sqlite3.Error) as exc:
            self._show_feedback(f"定时设置保存失败：{exc}", "error")
        finally:
            self._dialog_open = False
            dialog.deleteLater()

    def _scheduled_tick(self) -> None:
        if self.is_busy or self._dialog_open or not self.schedule_timer.isActive():
            return
        config_id = self._schedule_id
        self._scheduled_running = True
        self._start(
            lambda report, stop: self._service.send_scheduled(config_id, report, stop),
            self._scheduled_done,
        )

    def _scheduled_done(self, summary: BatchSummary) -> None:
        self._scheduled_running = False
        self.progress_label.clear()
        if not summary.results:
            if self._refresh_pending:
                self.refresh_images()
            return
        retrying = any(r.retry_pending for r in summary.results)
        issues = any(not r.retry_pending and r.result != TransferResult.SUCCESS for r in summary.results)
        message = "PACS 定时发送　" + summary.summary_text()
        if retrying:
            message = f"PACS 连接失败，将在下轮自动重试。本批已成功 {summary.success_count} 张"
        if issues:
            message += "。请核对异常记录。"
        if summary.cancelled:
            message = "本批已停止，剩余影像将在下一周期继续发送。"
        self.schedule_status.emit(message)
        level = "info" if retrying else "success"
        self._show_feedback(message, "error" if issues else level)
        if self.isVisible():
            self.refresh_images()
            if self.bottom_tabs.currentIndex() == COMM_LOG_TAB_INDEX:
                self.refresh_comm_log()
        self.scheduled_batch_finished.emit()

    # ---------- 配置与连通 ----------

    def _load_config_into_form(self) -> None:
        config = self._service.get_config()
        if config is not None:
            self.host_input.setText(config.host)
            self.port_input.setText(str(config.port))
            self.calling_ae_input.setText(config.calling_ae_title)
            self.called_ae_input.setText(config.called_ae_title)
        self._update_target_label()

    def _update_target_label(self) -> None:
        config = self._service.get_config()
        if config is None:
            self.target_label.setText("尚未配置接收端，请打开连接设置。")
            self.target_label.setStyleSheet(FEEDBACK_ERROR)
        else:
            self.target_label.setText(
                f"接收端：{config.called_ae_title}（{config.host}:{config.port}）"
            )
            self.target_label.setStyleSheet(FEEDBACK_INFO)

    def _on_save_config(self) -> None:
        if self.schedule_timer.isActive():
            self._dialog_open = True
            try:
                answer = QMessageBox.question(
                    self, "重新保存接收端",
                    "保存后会关闭定时发送并取消排队，未发送影像仍在本地。继续保存吗？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                )
            finally:
                self._dialog_open = False
            if answer != QMessageBox.Yes:
                return
        try:
            self._service.save_config(
                host=self.host_input.text(),
                port=self.port_input.text(),
                calling_ae_title=self.calling_ae_input.text(),
                called_ae_title=self.called_ae_input.text(),
            )
        except ValueError as exc:
            self._show_feedback(f"配置未保存：{exc}", "error")
            return
        self._update_target_label()
        self._restore_schedule()
        self._show_feedback("接收端已保存。定时发送已关闭，如需自动发送请重新设置。", "success")

    def _on_echo(self) -> None:
        if self._service.get_config() is None:
            self._show_feedback(NOT_CONFIGURED_MESSAGE, "error")
            return
        self._show_feedback("正在测试连通（C-ECHO）……", "info")
        self._start(lambda _p, _s: self._service.test_connection(), self._on_echo_done)

    def _on_echo_done(self, outcome: object) -> None:
        assert isinstance(outcome, EchoOutcome)
        self._show_feedback(outcome.message, "success" if outcome.success else "error")
        self.refresh_comm_log()
        if self._refresh_pending:
            self.refresh_images()

    # ---------- 图像清单 ----------

    def _on_session_changed(self, _: EndoscopicExam | None) -> None:
        if self.only_current_exam_cb.isChecked():
            self.refresh_images()

    def refresh_images(self) -> None:
        """重新读取图像清单（主窗口在采集入库或切换检查时调用）。"""
        if self.is_busy:
            self._refresh_pending = True
            return
        self._refresh_pending = False
        previous_uid = self._selected_uid()
        checked = set(self._checked_uids())
        exam_id = ""
        if self.only_current_exam_cb.isChecked():
            current = self._session.current_exam
            if current is None:
                self._rows = []
                self._render_rows(previous_uid, checked)
                return
            exam_id = current.exam_id
        self._rows = self._service.list_images(
            exam_id=exam_id, only_unsent=self.only_unsent_cb.isChecked()
        )
        self._render_rows(previous_uid, checked)

    def _render_rows(self, previous_uid: str, checked: set[str]) -> None:
        self.image_table.blockSignals(True)
        self.image_table.setRowCount(len(self._rows))
        select_row = 0
        for i, row in enumerate(self._rows):
            img = row.image
            check_item = QTableWidgetItem()
            check_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            check_item.setCheckState(Qt.Checked if img.sop_instance_uid in checked else Qt.Unchecked)
            self.image_table.setItem(i, 0, check_item)
            self.image_table.setItem(i, 1, QTableWidgetItem(img.captured_at.replace("T", " ")))
            self.image_table.setItem(i, 2, QTableWidgetItem(f"{row.patient_name} ({img.patient_id})"))
            self.image_table.setItem(i, 3, QTableWidgetItem(img.exam_id))
            self.image_table.setItem(i, 4, QTableWidgetItem(img.sop_instance_uid))
            status_item = QTableWidgetItem(
                "等待自动重试" if row.retry_pending else _STATUS_TEXT.get(img.status, img.status.value)
            )
            if row.retry_pending:
                status_item.setForeground(QColor("#B45309"))
            elif img.status in (ImageStatus.SEND_FAILED, ImageStatus.FILE_MISSING):
                status_item.setForeground(QColor("#B91C1C"))
            elif img.status == ImageStatus.UNKNOWN:
                status_item.setForeground(QColor("#B45309"))
            elif img.status == ImageStatus.SENT:
                status_item.setForeground(QColor("#166534"))
            self.image_table.setItem(i, 5, status_item)
            self.image_table.setItem(i, 6, QTableWidgetItem(str(img.instance_number)))
            last = row.last_transfer_result
            last_text = _RESULT_TEXT.get(TransferResult(last), last) if last else "-"
            self.image_table.setItem(i, 7, QTableWidgetItem(last_text))
            if img.sop_instance_uid == previous_uid:
                select_row = i
        self.image_table.blockSignals(False)
        self.empty_label.setVisible(not self._rows)
        if self._rows:
            self.image_table.selectRow(select_row)
        self._refresh_history()

    def _selected_uid(self) -> str:
        rows = self.image_table.selectionModel().selectedRows()
        if rows and 0 <= rows[0].row() < len(self._rows):
            return self._rows[rows[0].row()].image.sop_instance_uid
        return ""

    def _checked_uids(self) -> list[str]:
        uids: list[str] = []
        for i in range(min(self.image_table.rowCount(), len(self._rows))):
            item = self.image_table.item(i, 0)
            if item is not None and item.checkState() == Qt.Checked:
                uids.append(self._rows[i].image.sop_instance_uid)
        return uids

    def set_checked(self, uids: list[str]) -> None:
        wanted = set(uids)
        for i, row in enumerate(self._rows):
            item = self.image_table.item(i, 0)
            if item is not None:
                item.setCheckState(
                    Qt.Checked if row.image.sop_instance_uid in wanted else Qt.Unchecked
                )

    def _on_check_all(self) -> None:
        all_checked = bool(self._rows) and len(self._checked_uids()) == len(self._rows)
        self.set_checked([] if all_checked else [r.image.sop_instance_uid for r in self._rows])

    def _refresh_history(self) -> None:
        if self.comm_selected_only_cb.isChecked():
            self.refresh_comm_log()
        uid = self._selected_uid()
        attempts = self._service.list_attempts(uid) if uid else []
        self.history_table.setRowCount(len(attempts))
        for i, a in enumerate(reversed(attempts)):  # 最新的在上面
            sop_kind = "Secondary Capture" if a.sop_class_uid == SECONDARY_CAPTURE_IMAGE_STORAGE else "VL Endoscopic"
            values = [
                str(a.attempt_id or "-"),
                a.started_at,
                a.finished_at or "-",
                f"{a.target_host}:{a.target_port}/{a.called_ae_title}",
                sop_kind,
                _RESULT_TEXT.get(a.result, a.result.value),
                a.dicom_status or "-",
                a.message or a.failure_stage or "-",
            ]
            for col, value in enumerate(values):
                self.history_table.setItem(i, col, QTableWidgetItem(value))

    # ---------- 发送 ----------

    def _on_send_selected(self) -> None:
        self.send_images(self._checked_uids())

    def _on_retry_failed(self) -> None:
        uids = [
            r.image.sop_instance_uid
            for r in self._rows
            if r.image.status in _RETRYABLE and not r.image.sent
        ]
        if not uids:
            self._show_feedback("当前清单里没有发送失败或待确认的图像。", "info")
            return
        self.send_images(uids)

    def send_images(self, uids: list[str]) -> None:
        if self.is_busy:
            return
        if not uids:
            self._show_feedback("请先勾选要发送的图像。", "error")
            return
        if self._service.get_config() is None:
            self._show_feedback(NOT_CONFIGURED_MESSAGE, "error")
            return
        self.progress_label.setText(f"准备发送 {len(uids)} 张……")
        self._start(
            lambda report, should_stop: self._service.send_batch(
                uids, progress=report, should_stop=should_stop
            ),
            self._on_batch_done,
        )

    def _on_progress(self, done: int, total: int, result: object) -> None:
        assert isinstance(result, SendResult)
        self.progress_label.setText(f"已处理 {done}/{total} 张")
        if self._scheduled_running:
            self.schedule_status.emit(f"PACS 后台发送　{done}/{total}")
        elif not result.blocked:
            self.transfer_completed.emit(result.sop_instance_uid)

    def _on_batch_done(self, summary: object) -> None:
        assert isinstance(summary, BatchSummary)
        self.set_checked([])
        self.refresh_images()
        level = "success" if summary.results and summary.success_count == len(summary.results) else "error"
        if len(summary.results) == 1:
            only = summary.results[0]
            self.result_label.setText(only.message)
            self._show_feedback(f"发送结果：{summary.summary_text()} —— {only.message}", level)
        else:
            self.result_label.setText(self._describe_failures(summary))
            self._show_feedback(f"批量发送完成：{summary.summary_text()}", level)
        self.progress_label.setText("")
        self.refresh_comm_log()

        candidates = summary.fallback_candidates
        self._dialog_open = True
        try:
            confirmed = candidates and self.confirm_fallback(len(candidates))
        finally:
            self._dialog_open = False
        if confirmed:
            self.progress_label.setText(f"正在用 Secondary Capture 重新发送 {len(candidates)} 张……")
            self._start(lambda report, should_stop: self._run_fallback(candidates, report, should_stop), self._on_fallback_done)

    @staticmethod
    def _describe_failures(summary: BatchSummary) -> str:
        lines = [
            f"…{r.sop_instance_uid[-12:]}：{r.message}"
            for r in summary.results
            if not r.accepted
        ]
        return "\n".join(lines[:5]) + ("\n……" if len(lines) > 5 else "")

    def _run_fallback(self, uids: list[str], report, should_stop) -> BatchSummary:
        results: list[SendResult] = []
        for index, uid in enumerate(uids, start=1):
            if should_stop():
                return BatchSummary(results=results, cancelled=True)
            result = self._service.send_as_secondary_capture(uid)
            results.append(result)
            report(index, len(uids), result)
        return BatchSummary(results=results)

    def _on_fallback_done(self, summary: object) -> None:
        assert isinstance(summary, BatchSummary)
        self.refresh_images()
        self.refresh_comm_log()
        self.progress_label.setText("")
        level = "success" if summary.success_count == len(summary.results) else "error"
        self._show_feedback(f"Secondary Capture 降级发送完成：{summary.summary_text()}", level)
        if summary.results:
            self.result_label.setText(summary.results[-1].message)

    def _ask_fallback(self, count: int) -> bool:
        answer = QMessageBox.question(
            self,
            "对端不接受内窥镜图像类型",
            f"有 {count} 张图像被对端拒绝：对端不支持 VL Endoscopic Image Storage。\n\n"
            "是否用保留的原图重新编码为 Secondary Capture（通用截图类型）后再发送？\n"
            "原 DICOM 文件不会被修改，降级动作会记入发送历史。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return answer == QMessageBox.Yes

    def _on_stop(self) -> None:
        if self._worker is not None:
            self._worker.request_stop()
            self._show_feedback("已请求停止本批，当前影像将继续发送。", "info")
