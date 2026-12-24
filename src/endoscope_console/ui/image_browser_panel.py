"""任务二（数据库与索引）界面：影像索引检索、缩略图预览、一致性体检、日志与 CSV 导出。"""

from __future__ import annotations

from PyQt5.QtCore import QSize, Qt
from PyQt5.QtGui import QColor, QIcon, QImage, QPixmap
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from endoscope_console.models.domain import EndoscopicExam
from endoscope_console.models.enums import ImageStatus
from endoscope_console.services.image_index_service import (
    ConsistencyReport,
    ImageDetail,
    ImageIndexService,
    ThumbnailFrame,
)
from endoscope_console.state.session import ExamSession
from endoscope_console.storage.repositories import ImageIndexRow
from endoscope_console.ui.styles import (
    FEEDBACK_ERROR,
    FEEDBACK_INFO,
    FEEDBACK_SUCCESS,
)

_STATUS_FILTER_OPTIONS: list[tuple[str, str]] = [
    ("全部状态", "ALL"),
    ("未发送", "UNSENT"),
    ("已本地保存", ImageStatus.SAVED.value),
    ("发送成功", ImageStatus.SENT.value),
    ("发送失败", ImageStatus.SEND_FAILED.value),
    ("文件缺失", ImageStatus.FILE_MISSING.value),
    ("状态待确认", ImageStatus.UNKNOWN.value),
]

_STATUS_LABELS: dict[ImageStatus, str] = {
    ImageStatus.PENDING_CONFIRM: "待确认",
    ImageStatus.DISCARDED: "已放弃",
    ImageStatus.ENCODING: "编码中",
    ImageStatus.SAVE_FAILED: "保存失败",
    ImageStatus.SAVED: "已本地保存",
    ImageStatus.SENDING: "发送中",
    ImageStatus.SENT: "发送成功",
    ImageStatus.SEND_FAILED: "发送失败",
    ImageStatus.UNKNOWN: "状态待确认",
    ImageStatus.FILE_MISSING: "文件缺失",
}


def _thumbnail_to_pixmap(frame: ThumbnailFrame, size: int) -> QPixmap:
    qimg = QImage(
        frame.rgb_bytes,
        frame.width,
        frame.height,
        frame.width * 3,
        QImage.Format_RGB888,
    ).copy()
    return QPixmap.fromImage(qimg).scaled(
        size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation
    )


class ImageBrowserPanel(QWidget):
    """数据库管理、影像索引查询、一致性体检与操作日志查看面板（成员 B）。"""

    def __init__(
        self,
        service: ImageIndexService,
        session: ExamSession,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._session = session
        self._rows_cache: list[ImageIndexRow] = []
        self._selected_file_path: str = ""
        self._last_consistency_report: ConsistencyReport | None = None

        self._build_ui()
        self._connect_signals()
        self._session.subscribe(self._on_session_changed)
        self.refresh_all()

    # ---------- UI 构建 ----------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # 顶部统计与维护操作栏
        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        self.stats_label = QLabel("正在加载影像…")
        self.stats_label.setStyleSheet(
            "background-color: #FFFFFF; border: 1px solid #D9E2EC; "
            "border-radius: 6px; padding: 7px 12px; font-weight: 600; color: #102A43;"
        )
        self.check_consistency_btn = QPushButton("检查文件")
        self.export_csv_btn = QPushButton("导出传输记录 CSV")
        self.refresh_btn = QPushButton("刷新")

        top_bar.addWidget(self.stats_label, stretch=1)
        top_bar.addWidget(self.refresh_btn)
        root.addLayout(top_bar)

        # 提示条
        self.feedback_label = QLabel()
        self.feedback_label.hide()
        self.feedback_label.setStyleSheet(FEEDBACK_INFO)
        self.feedback_label.setWordWrap(True)
        root.addWidget(self.feedback_label)

        # 筛选条件栏
        filter_box = QGroupBox("筛选影像")
        filter_row = QHBoxLayout(filter_box)
        filter_row.setSpacing(8)

        self.patient_filter_input = QLineEdit()
        self.patient_filter_input.setPlaceholderText("患者 ID 或姓名")

        self.exam_filter_input = QLineEdit()
        self.exam_filter_input.setPlaceholderText("检查 ID（如 E2026...）")

        self.only_current_exam_cb = QCheckBox("仅看当前检查")

        self.status_filter_combo = QComboBox()
        for label, value in _STATUS_FILTER_OPTIONS:
            self.status_filter_combo.addItem(label, value)

        self.date_from_input = QLineEdit()
        self.date_from_input.setPlaceholderText("开始 YYYY-MM-DD")
        self.date_from_input.setFixedWidth(165)

        self.date_to_input = QLineEdit()
        self.date_to_input.setPlaceholderText("结束 YYYY-MM-DD")
        self.date_to_input.setFixedWidth(165)

        self.search_btn = QPushButton("查询")
        self.search_btn.setProperty("role", "primary")
        self.reset_filter_btn = QPushButton("重置")

        filter_row.addWidget(self.patient_filter_input, stretch=2)
        filter_row.addWidget(self.exam_filter_input, stretch=2)
        filter_row.addWidget(self.only_current_exam_cb)
        filter_row.addWidget(self.status_filter_combo, stretch=2)
        filter_row.addWidget(self.date_from_input)
        filter_row.addWidget(self.date_to_input)
        filter_row.addWidget(self.search_btn)
        filter_row.addWidget(self.reset_filter_btn)
        root.addWidget(filter_box)

        # 主体左右分栏
        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_left_index_pane())
        splitter.addWidget(self._build_right_detail_pane())
        splitter.setSizes([730, 510])
        root.addWidget(splitter, stretch=1)

    def _build_left_index_pane(self) -> QGroupBox:
        box = QGroupBox("影像列表")
        layout = QVBoxLayout(box)
        layout.setSpacing(6)

        self.empty_state_label = QLabel(
            "暂无匹配的图像记录（可清空筛选条件，或在采集模块确认保存图像后查看）。"
        )
        self.empty_state_label.setAlignment(Qt.AlignCenter)
        self.empty_state_label.setStyleSheet(
            "color: #64748B; padding: 14px; background-color: #F8FAFC; border-radius: 6px;"
        )
        self.empty_state_label.setVisible(False)
        layout.addWidget(self.empty_state_label)

        self.image_table = QTableWidget(0, 8)
        self.image_table.setHorizontalHeaderLabels(
            ["缩略图", "采集时间", "患者", "检查 ID", "SOP Instance UID", "状态", "图号", "尝试"]
        )
        self.image_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.image_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.image_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.image_table.verticalHeader().setVisible(False)
        self.image_table.setIconSize(QSize(56, 56))
        header = self.image_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        self.image_table.setColumnHidden(7, True)
        self.image_table.setColumnHidden(4, True)  # 保留完整 UID 用于选中与刷新
        layout.addWidget(self.image_table, stretch=1)
        return box

    def _build_right_detail_pane(self) -> QTabWidget:
        self.detail_tabs = QTabWidget()
        self.detail_tabs.addTab(self._build_dicom_detail_tab(), "影像预览")
        self.detail_tabs.addTab(self._build_attempts_tab(), "发送记录")
        self.detail_tabs.addTab(self._build_file_tab(), "DICOM 详情")
        self.detail_tabs.addTab(self._build_audit_tab(), "操作日志")
        return self.detail_tabs

    def _build_dicom_detail_tab(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setSpacing(8)

        preview_row = QVBoxLayout()
        self.preview_label = QLabel("未选择图像")
        self.preview_label.setMinimumHeight(180)
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setStyleSheet(
            "background-color: #0F172A; color: #CBD5E1; border-radius: 6px;"
        )

        meta_form = QFormLayout()
        meta_form.setSpacing(4)
        self.detail_file_status_label = QLabel("-")
        self.detail_file_path_label = QLabel("-")
        self.detail_file_path_label.setWordWrap(True)
        self.detail_file_size_label = QLabel("-")
        self.detail_adjust_label = QLabel("-")
        meta_form.addRow("文件状态：", self.detail_file_status_label)
        meta_form.addRow("采图参数：", self.detail_adjust_label)
        self.preview_patient = QLabel()
        self.preview_patient.setTextFormat(Qt.PlainText)
        self.preview_patient.setWordWrap(True)
        meta_form.insertRow(0, "影像归属：", self.preview_patient)

        preview_row.addWidget(self.preview_label, stretch=3)
        preview_row.addLayout(meta_form, stretch=1)
        layout.addLayout(preview_row)

        return panel

    def _build_file_tab(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        form = QFormLayout()
        form.addRow("文件大小：", self.detail_file_size_label)
        form.addRow("本地路径：", self.detail_file_path_label)
        layout.addLayout(form)
        self.locate_file_btn = QPushButton("在文件管理器中定位 DICOM 文件")
        self.locate_file_btn.setEnabled(False)
        layout.addWidget(self.locate_file_btn)
        layout.addWidget(self.check_consistency_btn)

        self.dicom_tag_table = QTableWidget(0, 2)
        self.dicom_tag_table.setHorizontalHeaderLabels(["DICOM 关键属性", "文件读回值"])
        self.dicom_tag_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.dicom_tag_table.verticalHeader().setVisible(False)
        self.dicom_tag_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.dicom_tag_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        layout.addWidget(self.dicom_tag_table, stretch=1)
        return panel

    def _build_attempts_tab(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        self.attempt_table = QTableWidget(0, 6)
        self.attempt_table.setHorizontalHeaderLabels(
            ["ID", "开始时间", "目标", "结果", "状态码", "说明"]
        )
        self.attempt_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.attempt_table.verticalHeader().setVisible(False)
        self.attempt_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.attempt_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        layout.addWidget(self.attempt_table)
        layout.addWidget(self.export_csv_btn)
        return panel

    def _build_audit_tab(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        self.audit_table = QTableWidget(0, 5)
        self.audit_table.setHorizontalHeaderLabels(["时间", "操作", "对象类型", "对象 ID", "结果 / 摘要"])
        self.audit_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.audit_table.verticalHeader().setVisible(False)
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.audit_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        layout.addWidget(self.audit_table)
        return panel

    # ---------- 信号连接 ----------

    def _connect_signals(self) -> None:
        self.search_btn.clicked.connect(self.refresh_images)
        self.patient_filter_input.returnPressed.connect(self.refresh_images)
        self.exam_filter_input.returnPressed.connect(self.refresh_images)
        self.status_filter_combo.currentIndexChanged.connect(self.refresh_images)
        self.only_current_exam_cb.toggled.connect(self._on_only_current_toggled)
        self.reset_filter_btn.clicked.connect(self.reset_filters)
        self.refresh_btn.clicked.connect(self.refresh_all)
        self.check_consistency_btn.clicked.connect(self.run_consistency_check)
        self.export_csv_btn.clicked.connect(self._on_export_csv_clicked)
        self.image_table.itemSelectionChanged.connect(self._on_image_selected)
        self.locate_file_btn.clicked.connect(self._on_locate_file)

    # ---------- 数据刷新 ----------

    def _show_feedback(self, message: str, level: str = "info") -> None:
        self.feedback_label.setText(message)
        self.feedback_label.show()
        if level == "success":
            self.feedback_label.setStyleSheet(FEEDBACK_SUCCESS)
        elif level == "error":
            self.feedback_label.setStyleSheet(FEEDBACK_ERROR)
        else:
            self.feedback_label.setStyleSheet(FEEDBACK_INFO)

    def refresh_all(self) -> None:
        self.refresh_stats()
        self.refresh_images()
        self.refresh_audit_logs()

    def refresh_stats(self) -> None:
        s = self._service.get_database_stats()
        self.stats_label.setText(
            f"已存图像: {s.total_images}  |  已发送: {s.sent_images}  |  "
            f"未发送: {s.unsent_images}  |  发送失败: {s.failed_images}  |  "
            f"文件缺失: {s.missing_files}"
        )

    def _current_filters(self) -> tuple[str, str, ImageStatus | None, bool | None, str, str]:
        patient_kw = self.patient_filter_input.text().strip()
        exam_id = self.exam_filter_input.text().strip()
        if self.only_current_exam_cb.isChecked():
            current = self._session.current_exam
            exam_id = current.exam_id if current is not None else "__NO_ACTIVE_EXAM__"

        filter_val = str(self.status_filter_combo.currentData() or "ALL")
        status: ImageStatus | None = None
        sent: bool | None = None
        if filter_val == "UNSENT":
            sent = False
        elif filter_val != "ALL":
            status = ImageStatus(filter_val)

        return (
            patient_kw,
            exam_id,
            status,
            sent,
            self.date_from_input.text().strip(),
            self.date_to_input.text().strip(),
        )

    def _selected_uid(self) -> str:
        selected = self.image_table.selectionModel().selectedRows()
        if not selected:
            return ""
        row_idx = selected[0].row()
        if 0 <= row_idx < len(self._rows_cache):
            return self._rows_cache[row_idx].image.sop_instance_uid
        return ""

    def refresh_images(self) -> None:
        patient_kw, exam_id, status, sent, date_from, date_to = self._current_filters()
        previous_uid = self._selected_uid()
        if exam_id == "__NO_ACTIVE_EXAM__":
            rows: list[ImageIndexRow] = []
        else:
            try:
                rows = self._service.search_images(
                    patient_keyword=patient_kw,
                    exam_id=exam_id,
                    status=status,
                    sent=sent,
                    date_from=date_from,
                    date_to=date_to,
                )
            except ValueError as exc:
                # 日期填错时保留当前列表，只提示，不当作"没有结果"
                self._show_feedback(f"筛选条件有误：{exc}", "error")
                return
        self._rows_cache = rows

        self.image_table.blockSignals(True)
        self.image_table.setRowCount(len(self._rows_cache))
        for idx, row_data in enumerate(self._rows_cache):
            img = row_data.image
            self.image_table.setRowHeight(idx, 64)

            thumb_item = QTableWidgetItem()
            frame = self._service.get_thumbnail(img.file_path)
            if frame is not None:
                thumb_item.setIcon(QIcon(_thumbnail_to_pixmap(frame, 56)))
            elif not self._service.file_exists_and_readable(img.file_path):
                thumb_item.setText("缺失")
                thumb_item.setForeground(QColor("#B91C1C"))
            else:
                # 文件在，只是像素解不出来（如压缩格式），不能误报成"缺失"
                thumb_item.setText("无预览")
                thumb_item.setForeground(QColor("#64748B"))
            self.image_table.setItem(idx, 0, thumb_item)

            self.image_table.setItem(idx, 1, QTableWidgetItem(img.captured_at.replace("T", " ")))
            self.image_table.setItem(
                idx, 2, QTableWidgetItem(f"{row_data.patient_name} ({img.patient_id})")
            )
            self.image_table.setItem(idx, 3, QTableWidgetItem(img.exam_id))
            self.image_table.setItem(idx, 4, QTableWidgetItem(img.sop_instance_uid))

            status_item = QTableWidgetItem(
                "等待自动重试" if row_data.retry_pending else _STATUS_LABELS.get(img.status, img.status.value)
            )
            if row_data.retry_pending:
                status_item.setForeground(QColor("#B45309"))
            elif img.status in (ImageStatus.FILE_MISSING, ImageStatus.SEND_FAILED):
                status_item.setForeground(QColor("#B91C1C"))
            elif img.status == ImageStatus.UNKNOWN:
                status_item.setForeground(QColor("#B45309"))
            elif img.status == ImageStatus.SENT:
                status_item.setForeground(QColor("#166534"))
            self.image_table.setItem(idx, 5, status_item)

            self.image_table.setItem(idx, 6, QTableWidgetItem(str(img.instance_number)))
            self.image_table.setItem(idx, 7, QTableWidgetItem(str(row_data.attempt_count)))

        self.image_table.blockSignals(False)
        self.empty_state_label.setVisible(len(self._rows_cache) == 0)

        if self._rows_cache:
            target_row = 0
            for i, row_data in enumerate(self._rows_cache):
                if row_data.image.sop_instance_uid == previous_uid:
                    target_row = i
                    break
            self.image_table.selectRow(target_row)
            self._on_image_selected()
        else:
            self._clear_detail_view()

    def refresh_audit_logs(self) -> None:
        logs = self._service.list_audit_logs(limit=200)
        self.audit_table.setRowCount(len(logs))
        for i, entry in enumerate(logs):
            self.audit_table.setItem(i, 0, QTableWidgetItem(entry.created_at))
            self.audit_table.setItem(i, 1, QTableWidgetItem(entry.action))
            self.audit_table.setItem(i, 2, QTableWidgetItem(entry.target_type))
            self.audit_table.setItem(i, 3, QTableWidgetItem(entry.target_id))
            self.audit_table.setItem(
                i, 4, QTableWidgetItem(f"[{entry.result}] {entry.summary}")
            )

    # ---------- 交互处理 ----------

    def reset_filters(self) -> None:
        self.patient_filter_input.clear()
        self.exam_filter_input.clear()
        self.only_current_exam_cb.setChecked(False)
        self.status_filter_combo.setCurrentIndex(0)
        self.date_from_input.clear()
        self.date_to_input.clear()
        self.refresh_images()
        self._show_feedback("已重置筛选条件。", "info")

    def _on_only_current_toggled(self, checked: bool) -> None:
        self.exam_filter_input.setEnabled(not checked)
        self.refresh_images()

    def _on_session_changed(self, _: EndoscopicExam | None) -> None:
        self.refresh_stats()
        if self.only_current_exam_cb.isChecked():
            self.refresh_images()

    def _on_image_selected(self) -> None:
        selected = self.image_table.selectionModel().selectedRows()
        if not selected:
            self._clear_detail_view()
            return
        row_idx = selected[0].row()
        if row_idx < 0 or row_idx >= len(self._rows_cache):
            self._clear_detail_view()
            return
        sop_uid = self._rows_cache[row_idx].image.sop_instance_uid
        detail = self._service.get_image_detail(sop_uid)
        if detail is None:
            self._clear_detail_view()
            return
        self._render_detail(detail)

    def _clear_detail_view(self) -> None:
        self._selected_file_path = ""
        self.preview_label.setPixmap(QPixmap())
        self.preview_patient.clear()
        self.preview_label.setText("未选择图像")
        self.detail_file_status_label.setText("-")
        self.detail_file_size_label.setText("-")
        self.detail_adjust_label.setText("-")
        self.detail_file_path_label.setText("-")
        self.locate_file_btn.setEnabled(False)
        self.dicom_tag_table.setRowCount(0)
        self.attempt_table.setRowCount(0)

    def _render_detail(self, detail: ImageDetail) -> None:
        img = detail.index_row.image
        self.preview_patient.setText(
            f"{detail.index_row.patient_name}（{img.patient_id}）　{img.exam_id}"
        )
        self._selected_file_path = img.file_path

        frame = self._service.get_thumbnail(img.file_path) if detail.file_readable else None
        if frame is not None:
            self.preview_label.setPixmap(_thumbnail_to_pixmap(frame, 180))
        else:
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("文件缺失\n无法预览" if not detail.file_readable else "像素无法解码")

        if detail.file_readable:
            self.detail_file_status_label.setText("可读（正常）")
            self.detail_file_status_label.setStyleSheet("color: #166534; font-weight: 600;")
            self.detail_file_size_label.setText(f"{detail.file_size_bytes / 1024:.1f} KB")
            self.locate_file_btn.setEnabled(True)
        else:
            self.detail_file_status_label.setText("文件缺失或不可读（禁止发送）")
            self.detail_file_status_label.setStyleSheet("color: #B91C1C; font-weight: 600;")
            self.detail_file_size_label.setText("-")
            self.locate_file_btn.setEnabled(False)

        self.detail_adjust_label.setText(
            f"亮度 {img.brightness} / 对比度 {img.contrast}"
        )
        self.detail_file_path_label.setText(img.file_path)

        # 渲染 DICOM 标签读回表
        if detail.dicom_tags:
            items = list(detail.dicom_tags.items())
            self.dicom_tag_table.setRowCount(len(items))
            for i, (k, v) in enumerate(items):
                self.dicom_tag_table.setItem(i, 0, QTableWidgetItem(k))
                value = QTableWidgetItem(v)
                value.setToolTip(v)
                self.dicom_tag_table.setItem(i, 1, value)
        else:
            self.dicom_tag_table.setRowCount(1)
            self.dicom_tag_table.setItem(0, 0, QTableWidgetItem("状态"))
            self.dicom_tag_table.setItem(
                0, 1, QTableWidgetItem(detail.dicom_parse_error or "无可解析标签")
            )

        # 渲染发送记录
        self.attempt_table.setRowCount(len(detail.transfer_attempts))
        for i, a in enumerate(detail.transfer_attempts):
            self.attempt_table.setItem(i, 0, QTableWidgetItem(str(a.attempt_id or "-")))
            self.attempt_table.setItem(i, 1, QTableWidgetItem(a.started_at))
            self.attempt_table.setItem(
                i, 2, QTableWidgetItem(f"{a.target_host}:{a.target_port}/{a.called_ae_title}")
            )
            self.attempt_table.setItem(i, 3, QTableWidgetItem(a.result.value))
            self.attempt_table.setItem(i, 4, QTableWidgetItem(a.dicom_status or "-"))
            self.attempt_table.setItem(i, 5, QTableWidgetItem(a.message or a.failure_stage or "-"))

    def show_consistency_report(self, report: ConsistencyReport, title: str = "体检") -> None:
        """把体检结果显示在提示条上（手动体检和启动自检共用）。"""
        self._last_consistency_report = report
        if not report.has_issues:
            self._show_feedback(f"{title}通过 —— {report.summary_text()}", "success")
            return
        notes: list[str] = []
        if report.missing_reasons:
            uid, reason = next(iter(report.missing_reasons.items()))
            notes.append(f"异常示例：…{uid[-12:]}（{reason}）")
        if report.orphan_files:
            notes.append(f"孤儿文件示例：{report.orphan_files[0].name}")
        if report.temp_files:
            notes.append(f"临时文件示例：{report.temp_files[0].name}")
        note_text = "；" + "；".join(notes) if notes else ""
        self._show_feedback(f"{title}发现异常 —— {report.summary_text()}{note_text}", "error")

    def run_consistency_check(self) -> ConsistencyReport:
        report = self._service.run_consistency_check(record_audit=True)
        self.refresh_all()
        self.show_consistency_report(report)
        return report

    def export_csv_to(self, output_path: str) -> int:
        patient_kw, exam_id, _, _, date_from, date_to = self._current_filters()
        if exam_id == "__NO_ACTIVE_EXAM__":
            exam_id = ""
        count = self._service.export_transfer_records_csv(
            output_path,
            patient_keyword=patient_kw,
            exam_id=exam_id,
            date_from=date_from,
            date_to=date_to,
        )
        self.refresh_audit_logs()
        self._show_feedback(f"已导出 {count} 条传输记录至：{output_path}", "success")
        return count

    def _on_export_csv_clicked(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出传输记录 CSV",
            "transfer_records.csv",
            "CSV 文件 (*.csv)",
        )
        if not path:
            return
        try:
            self.export_csv_to(path)
        except Exception as exc:
            self._show_feedback(f"导出 CSV 失败：{exc}", "error")

    def _on_locate_file(self) -> None:
        if not self._selected_file_path:
            return
        ok = self._service.reveal_in_file_manager(self._selected_file_path)
        if not ok:
            self._show_feedback("文件不存在或无法打开文件管理器。", "error")
