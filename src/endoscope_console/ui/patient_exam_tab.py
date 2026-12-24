"""任务一界面：患者与检查录入 + 采集前核对。"""

from __future__ import annotations

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from endoscope_console.models.domain import EndoscopicExam, Exam, Patient
from endoscope_console.services.patient_exam_service import PatientExamService
from endoscope_console.ui.styles import (
    CONTEXT_BANNER_CONFIRMED,
    CONTEXT_BANNER_EMPTY,
    CONTEXT_BANNER_PENDING,
    FEEDBACK_ERROR,
    FEEDBACK_INFO,
    FEEDBACK_SUCCESS,
)

_SEX_ITEMS: list[tuple[str, str]] = [
    ("未填", ""),
    ("男", "M"),
    ("女", "F"),
    ("其他", "O"),
]

_EXAM_TYPE_PRESETS = ["", "电子胃镜", "电子肠镜", "支气管镜", "膀胱镜", "喉镜"]
_SEX_LABELS = {code: label for label, code in _SEX_ITEMS}
_BODY_PARTS = {
    "STOMACH": "胃", "ESOPHAGUS": "食管", "DUODENUM": "十二指肠",
    "COLON": "结肠", "BRONCHUS": "支气管", "BLADDER": "膀胱",
}
_BODY_CODES = {label: code for code, label in _BODY_PARTS.items()}


def _birth_date(value: str) -> str:
    return f"{value[:4]}-{value[4:6]}-{value[6:]}" if value else ""


class PatientExamTab(QWidget):
    """任务一主工作区：患者建档/查询 → 创建/选择检查 → 采集前核对。"""

    proceed_to_capture_requested = pyqtSignal()

    def __init__(
        self, service: PatientExamService, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._patients_cache: list[Patient] = []
        self._exams_cache: list[Exam] = []
        self._selected_patient_id: str | None = None

        self._build_ui()
        self._connect_signals()
        self._service.session.subscribe(self._on_session_changed)

        self.refresh_patients()
        self._on_session_changed(self._service.session.current_exam)

    # ---------- UI 构建 ----------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # 顶部内联提示条（清晰展示校验错误与操作结果，不弹阻塞框）
        self.feedback_label = QLabel()
        self.feedback_label.hide()
        self.feedback_label.setStyleSheet(FEEDBACK_INFO)
        self.feedback_label.setWordWrap(True)
        root.addWidget(self.feedback_label)

        columns = QHBoxLayout()
        columns.setSpacing(12)
        columns.addWidget(self._build_patient_column(), stretch=4)
        columns.addWidget(self._build_exam_column(), stretch=4)
        columns.addWidget(self._build_review_column(), stretch=4)
        root.addLayout(columns, stretch=1)

    def _build_patient_column(self) -> QGroupBox:
        box = QGroupBox("1　患者档案")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        # 查询栏
        search_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("按患者 ID 或姓名搜索...")
        self.search_btn = QPushButton("查询")
        search_row.addWidget(self.search_input, stretch=1)
        search_row.addWidget(self.search_btn)
        layout.addLayout(search_row)

        # 患者列表
        self.patient_table = QTableWidget(0, 4)
        self.patient_table.setHorizontalHeaderLabels(["患者 ID", "姓名", "性别", "出生日期"])
        self.patient_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.patient_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.patient_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.patient_table.verticalHeader().setVisible(False)
        self.patient_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.patient_table, stretch=1)

        # 患者录入/编辑表单
        form = QFormLayout()
        form.setSpacing(6)

        self.patient_id_display = QLineEdit()
        self.patient_id_display.setReadOnly(True)
        self.patient_id_display.setPlaceholderText("新建时由系统自动生成（如 P000001）")

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("必填，演示请使用虚构姓名")

        self.sex_combo = QComboBox()
        for label, value in _SEX_ITEMS:
            self.sex_combo.addItem(label, value)

        self.birth_date_input = QLineEdit()
        self.birth_date_input.setPlaceholderText("选填，格式 YYYY-MM-DD 或 YYYYMMDD")

        form.addRow("患者 ID：", self.patient_id_display)
        form.addRow("姓名 *：", self.name_input)
        form.addRow("性别：", self.sex_combo)
        form.addRow("出生日期：", self.birth_date_input)
        layout.addLayout(form)

        # 操作按钮
        btn_row = QHBoxLayout()
        self.create_patient_btn = QPushButton("新建患者")
        self.create_patient_btn.setProperty("role", "primary")
        self.update_patient_btn = QPushButton("保存修改")
        self.update_patient_btn.setEnabled(False)
        self.clear_patient_btn = QPushButton("清空表单")
        btn_row.addWidget(self.create_patient_btn)
        btn_row.addWidget(self.update_patient_btn)
        btn_row.addWidget(self.clear_patient_btn)
        layout.addLayout(btn_row)

        return box

    def _build_exam_column(self) -> QGroupBox:
        box = QGroupBox("2　检查记录")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        self.selected_patient_label = QLabel("请先选择患者")
        self.selected_patient_label.setStyleSheet(
            "background-color: #F0F4F8; padding: 6px 8px; border-radius: 5px; font-weight: 600;"
        )
        self.selected_patient_label.setWordWrap(True)
        layout.addWidget(self.selected_patient_label)

        form = QFormLayout()
        form.setSpacing(6)

        self.exam_type_combo = QComboBox()
        self.exam_type_combo.setEditable(True)
        self.exam_type_combo.addItems(_EXAM_TYPE_PRESETS)

        self.body_part_combo = QComboBox()
        self.body_part_combo.setEditable(True)
        self.body_part_combo.addItems(["", *_BODY_PARTS.values()])

        self.operator_input = QLineEdit()
        self.operator_input.setPlaceholderText("选填，如：张技师")

        form.addRow("检查类型：", self.exam_type_combo)
        form.addRow("检查部位：", self.body_part_combo)
        form.addRow("操作技师：", self.operator_input)
        layout.addLayout(form)

        self.create_exam_btn = QPushButton("新建检查")
        self.create_exam_btn.setProperty("role", "primary")
        self.create_exam_btn.setEnabled(False)
        layout.addWidget(self.create_exam_btn)

        hist_label = QLabel("该患者历史检查记录：")
        hist_label.setStyleSheet("font-weight: 600; margin-top: 4px;")
        layout.addWidget(hist_label)

        self.exam_table = QTableWidget(0, 4)
        self.exam_table.setHorizontalHeaderLabels(["检查 ID", "检查时间", "类型", "部位"])
        self.exam_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.exam_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.exam_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.exam_table.verticalHeader().setVisible(False)
        self.exam_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)

        layout.addWidget(self.exam_table, stretch=1)

        self.load_exam_btn = QPushButton("打开所选检查")
        self.load_exam_btn.setEnabled(False)
        layout.addWidget(self.load_exam_btn)

        return box

    def _build_review_column(self) -> QGroupBox:
        box = QGroupBox("3　采集前核对")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        self.context_badge = QLabel("未选择检查")
        self.context_badge.setStyleSheet(CONTEXT_BANNER_EMPTY)
        self.context_badge.setWordWrap(True)
        layout.addWidget(self.context_badge)

        self.review_fields = {}
        for group in (("姓名", "患者 ID", "性别", "出生日期"),
                      ("检查 ID", "检查时间", "检查类型", "检查部位", "操作技师")):
            form = QFormLayout()
            form.setHorizontalSpacing(20)
            form.setVerticalSpacing(12)
            for key in group:
                value = QLabel("—")
                value.setTextFormat(Qt.PlainText)
                value.setWordWrap(True)
                value.setStyleSheet("font-weight: 600; color: #102A43;")
                form.addRow(key, value)
                self.review_fields[key] = value
            layout.addSpacing(12)
            layout.addLayout(form)
        layout.addStretch()

        action_row = QHBoxLayout()
        self.confirm_context_btn = QPushButton("确认信息无误")
        self.confirm_context_btn.setProperty("role", "success")
        self.confirm_context_btn.setEnabled(False)

        self.goto_capture_btn = QPushButton("进入采集 →")
        self.goto_capture_btn.setEnabled(False)

        action_row.addWidget(self.confirm_context_btn, stretch=2)
        action_row.addWidget(self.goto_capture_btn, stretch=1)
        layout.addLayout(action_row)

        return box

    # ---------- 信号连接 ----------

    def _connect_signals(self) -> None:
        self.search_btn.clicked.connect(self.refresh_patients)
        self.search_input.returnPressed.connect(self.refresh_patients)
        self.patient_table.itemSelectionChanged.connect(self._on_patient_selected)

        self.create_patient_btn.clicked.connect(self._on_create_patient)
        self.update_patient_btn.clicked.connect(self._on_update_patient)
        self.clear_patient_btn.clicked.connect(self._on_clear_patient_form)

        self.create_exam_btn.clicked.connect(self._on_create_exam)
        self.exam_table.itemSelectionChanged.connect(self._on_exam_row_selected)
        self.load_exam_btn.clicked.connect(self._on_load_selected_exam)

        self.confirm_context_btn.clicked.connect(self._on_confirm_context)
        self.goto_capture_btn.clicked.connect(self.proceed_to_capture_requested.emit)

    # ---------- 反馈展示 ----------

    def _show_feedback(self, message: str, level: str = "info") -> None:
        self.feedback_label.setText(message)
        self.feedback_label.show()
        if level == "success":
            self.feedback_label.setStyleSheet(FEEDBACK_SUCCESS)
        elif level == "error":
            self.feedback_label.setStyleSheet(FEEDBACK_ERROR)
        else:
            self.feedback_label.setStyleSheet(FEEDBACK_INFO)

    # ---------- 患者相关交互 ----------

    def refresh_patients(self, select_patient_id: str | None = None) -> None:
        keyword = self.search_input.text().strip()
        self._patients_cache = self._service.search_patients(keyword)
        self.patient_table.blockSignals(True)
        self.patient_table.setRowCount(len(self._patients_cache))
        target_row = -1
        for row, p in enumerate(self._patients_cache):
            self.patient_table.setItem(row, 0, QTableWidgetItem(p.patient_id))
            self.patient_table.setItem(row, 1, QTableWidgetItem(p.name))
            self.patient_table.setItem(row, 2, QTableWidgetItem(_SEX_LABELS.get(p.sex, "-")))
            self.patient_table.setItem(row, 3, QTableWidgetItem(_birth_date(p.birth_date) or "-"))
            if select_patient_id and p.patient_id == select_patient_id:
                target_row = row
        self.patient_table.blockSignals(False)

        if target_row >= 0:
            self.patient_table.selectRow(target_row)
            self._on_patient_selected()

    def _on_patient_selected(self) -> None:
        rows = self.patient_table.selectionModel().selectedRows()
        if not rows:
            self._selected_patient_id = None
            self.update_patient_btn.setEnabled(False)
            self.create_exam_btn.setEnabled(False)
            self.selected_patient_label.setText(
                "请先选择患者"
            )
            self._refresh_exams_for_patient(None)
            return

        row = rows[0].row()
        patient = self._patients_cache[row]
        active = self._service.session.current_exam
        if active and active.patient_id != patient.patient_id:
            self._service.session.clear()
            self._show_feedback("已切换患者，请新建或打开检查。")
        self._selected_patient_id = patient.patient_id
        self.patient_id_display.setText(patient.patient_id)
        self.name_input.setText(patient.name)
        sex_idx = self.sex_combo.findData(patient.sex)
        self.sex_combo.setCurrentIndex(sex_idx if sex_idx >= 0 else 0)
        self.birth_date_input.setText(_birth_date(patient.birth_date))

        self.update_patient_btn.setEnabled(True)
        self.create_exam_btn.setEnabled(True)
        self.selected_patient_label.setText(
            f"患者：{patient.name}（{patient.patient_id}）"
        )
        self._refresh_exams_for_patient(patient.patient_id)

    def _on_clear_patient_form(self) -> None:
        self._service.session.clear()
        self.patient_table.clearSelection()
        self._selected_patient_id = None
        self.patient_id_display.clear()
        self.name_input.clear()
        self.sex_combo.setCurrentIndex(0)
        self.birth_date_input.clear()
        self.update_patient_btn.setEnabled(False)
        self.create_exam_btn.setEnabled(False)
        self.selected_patient_label.setText(
            "请先选择患者"
        )
        self._refresh_exams_for_patient(None)
        self._show_feedback("已清空患者表单，可录入新患者。", "info")

    def _on_create_patient(self) -> None:
        try:
            patient = self._service.create_patient(
                name=self.name_input.text(),
                sex=str(self.sex_combo.currentData() or ""),
                birth_date=self.birth_date_input.text(),
            )
        except Exception as exc:
            self._show_feedback(f"新建患者失败：{exc}", "error")
            return

        self.search_input.clear()
        self.refresh_patients(select_patient_id=patient.patient_id)
        self._show_feedback(
            f"已创建患者 {patient.name}，系统自动分配患者 ID：{patient.patient_id}。请在中间栏创建本次检查。",
            "success",
        )

    def _on_update_patient(self) -> None:
        if not self._selected_patient_id:
            self._show_feedback("请先选择要修改的患者。", "error")
            return
        try:
            patient = self._service.update_patient(
                patient_id=self._selected_patient_id,
                name=self.name_input.text(),
                sex=str(self.sex_combo.currentData() or ""),
                birth_date=self.birth_date_input.text(),
            )
        except Exception as exc:
            self._show_feedback(f"保存患者修改失败：{exc}", "error")
            return

        self.refresh_patients(select_patient_id=patient.patient_id)
        self._show_feedback(
            f"已更新患者 {patient.patient_id} 资料，采集前请重新核对。",
            "success",
        )

    # ---------- 检查相关交互 ----------

    def _refresh_exams_for_patient(self, patient_id: str | None) -> None:
        self._exams_cache = (
            self._service.list_patient_exams(patient_id) if patient_id else []
        )
        self.exam_table.setRowCount(len(self._exams_cache))
        for row, exam in enumerate(self._exams_cache):
            self.exam_table.setItem(row, 0, QTableWidgetItem(exam.exam_id))
            self.exam_table.setItem(row, 1, QTableWidgetItem(exam.exam_datetime.replace("T", " ")))
            self.exam_table.setItem(row, 2, QTableWidgetItem(exam.exam_type or "-"))
            self.exam_table.setItem(row, 3, QTableWidgetItem(_BODY_PARTS.get(exam.body_part, exam.body_part or "-")))
        self.load_exam_btn.setEnabled(False)

    def _on_exam_row_selected(self) -> None:
        rows = self.exam_table.selectionModel().selectedRows()
        self.load_exam_btn.setEnabled(bool(rows))

    def _on_create_exam(self) -> None:
        if not self._selected_patient_id:
            self._show_feedback("请先选择或创建一名患者。", "error")
            return
        try:
            self._service.create_exam_and_activate(
                patient_id=self._selected_patient_id,
                exam_type=self.exam_type_combo.currentText(),
                body_part=_BODY_CODES.get(self.body_part_combo.currentText(), self.body_part_combo.currentText()),
                operator_name=self.operator_input.text(),
                auto_confirm=False,
            )
        except Exception as exc:
            self._show_feedback(f"创建检查失败：{exc}", "error")
            return

        self._refresh_exams_for_patient(self._selected_patient_id)
        self.feedback_label.hide()

    def _on_load_selected_exam(self) -> None:
        rows = self.exam_table.selectionModel().selectedRows()
        if not rows:
            return
        exam = self._exams_cache[rows[0].row()]
        try:
            endo_exam = self._service.select_existing_exam(exam.exam_id)
        except Exception as exc:
            self._show_feedback(f"载入历史检查失败：{exc}", "error")
            return
        self._show_feedback(
            f"已打开历史检查 {endo_exam.exam_id}，请确认是否继续此次检查。",
            "info",
        )

    # ---------- 采集前核对 ----------

    def _on_confirm_context(self) -> None:
        try:
            self._service.confirm_current_context()
        except Exception as exc:
            self._show_feedback(f"核对失败：{exc}", "error")
            return
        self.feedback_label.hide()

    def _on_session_changed(self, endo_exam: EndoscopicExam | None) -> None:
        confirmed = bool(endo_exam and endo_exam.confirmed)
        self.confirm_context_btn.setEnabled(endo_exam is not None and not confirmed)
        self.goto_capture_btn.setEnabled(confirmed)
        if endo_exam is None:
            self.context_badge.setText("未选择检查")
            self.context_badge.setStyleSheet(CONTEXT_BANNER_EMPTY)
            for label in self.review_fields.values():
                label.setText("—")
            return

        self.context_badge.setText("已核对，可进入采集" if confirmed else "请核对患者身份、检查类型和部位")
        self.context_badge.setStyleSheet(
            CONTEXT_BANNER_CONFIRMED if confirmed else CONTEXT_BANNER_PENDING
        )
        birth = endo_exam.patient_birth_date
        values = {
            "姓名": endo_exam.patient_name,
            "患者 ID": endo_exam.patient_id,
            "性别": _SEX_LABELS.get(endo_exam.patient_sex),
            "出生日期": _birth_date(birth),
            "检查 ID": endo_exam.exam_id,
            "检查时间": endo_exam.exam_datetime.replace("T", " "),
            "检查类型": endo_exam.exam_type,
            "检查部位": _BODY_PARTS.get(endo_exam.body_part, endo_exam.body_part),
            "操作技师": endo_exam.operator_name,
        }
        for key, value in values.items():
            self.review_fields[key].setText(value or "未填")
