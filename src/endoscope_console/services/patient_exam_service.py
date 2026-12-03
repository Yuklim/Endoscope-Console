"""任务一应用服务：编排患者建档、检查创建、内存 EndoscopicExam 维护与脱敏日志。"""

from __future__ import annotations

from endoscope_console.models.domain import EndoscopicExam, Exam, Patient
from endoscope_console.state.session import ExamSession
from endoscope_console.storage.repositories import (
    AuditRepository,
    ExamRepository,
    PatientRepository,
)


class PatientExamService:
    """患者与检查业务服务（UI 唯一入口，负责数据库与内存会话一致）。"""

    def __init__(
        self,
        *,
        patients: PatientRepository,
        exams: ExamRepository,
        audits: AuditRepository,
        session: ExamSession,
    ) -> None:
        self._patients = patients
        self._exams = exams
        self._audits = audits
        self._session = session

    @property
    def session(self) -> ExamSession:
        return self._session

    # ---------- 患者管理（FR-01） ----------

    def create_patient(
        self, *, name: str, sex: str = "", birth_date: str = ""
    ) -> Patient:
        try:
            patient = self._patients.create(name=name, sex=sex, birth_date=birth_date)
        except Exception as exc:
            self._audits.record(
                action="PATIENT_CREATE",
                target_type="Patient",
                target_id="-",
                result="FAIL",
                summary=str(exc),
            )
            raise
        self._audits.record(
            action="PATIENT_CREATE",
            target_type="Patient",
            target_id=patient.patient_id,
            result="SUCCESS",
            summary=f"新建患者档案 {patient.patient_id}",
        )
        return patient

    def update_patient(
        self, *, patient_id: str, name: str, sex: str = "", birth_date: str = ""
    ) -> Patient:
        existing = self._patients.get(patient_id)
        if existing is None:
            raise ValueError(f"患者不存在: {patient_id}")

        updated = Patient(
            patient_id=existing.patient_id,
            name=name,
            sex=sex,
            birth_date=birth_date,
            created_at=existing.created_at,
            updated_at=existing.updated_at,
        )
        try:
            saved = self._patients.update(updated)
        except Exception as exc:
            self._audits.record(
                action="PATIENT_UPDATE",
                target_type="Patient",
                target_id=patient_id,
                result="FAIL",
                summary=str(exc),
            )
            raise

        self._audits.record(
            action="PATIENT_UPDATE",
            target_type="Patient",
            target_id=saved.patient_id,
            result="SUCCESS",
            summary=f"更新患者档案 {saved.patient_id}",
        )

        # 若内存中当前活跃检查属于该患者，同步刷新内存对象并重置确认态（需重新核对）
        current = self._session.current_exam
        if current is not None and current.patient_id == saved.patient_id:
            refreshed = EndoscopicExam(patient=saved, exam=current.exam, confirmed=False)
            self._session.set_active_exam(refreshed, auto_confirm=False)
        return saved

    def get_patient(self, patient_id: str) -> Patient | None:
        return self._patients.get(patient_id)

    def search_patients(self, keyword: str = "") -> list[Patient]:
        return self._patients.search(keyword)

    # ---------- 检查管理与内存上下文（FR-02 / FR-03） ----------

    def create_exam_and_activate(
        self,
        *,
        patient_id: str,
        exam_type: str = "",
        body_part: str = "",
        operator_name: str = "",
        auto_confirm: bool = False,
    ) -> EndoscopicExam:
        try:
            exam = self._exams.create(
                patient_id=patient_id,
                exam_type=exam_type,
                body_part=body_part,
                operator_name=operator_name,
            )
        except Exception as exc:
            self._audits.record(
                action="EXAM_CREATE",
                target_type="Exam",
                target_id="-",
                result="FAIL",
                summary=f"patient={patient_id}: {exc}",
            )
            raise

        endo_exam = self._exams.get_endoscopic_exam(exam.exam_id)
        if endo_exam is None:
            raise RuntimeError(f"检查已创建但无法加载上下文: {exam.exam_id}")

        active = self._session.set_active_exam(endo_exam, auto_confirm=auto_confirm)
        self._audits.record(
            action="EXAM_CREATE",
            target_type="Exam",
            target_id=exam.exam_id,
            result="SUCCESS",
            summary=f"创建检查 {exam.exam_id}（患者 {patient_id}）",
        )
        return active

    def select_existing_exam(self, exam_id: str) -> EndoscopicExam:
        endo_exam = self._exams.get_endoscopic_exam(exam_id)
        if endo_exam is None:
            raise ValueError(f"检查记录不存在: {exam_id}")
        # 切换检查必须重新确认采集上下文（PRD FR-03）
        active = self._session.set_active_exam(endo_exam, auto_confirm=False)
        self._audits.record(
            action="EXAM_SELECT",
            target_type="Exam",
            target_id=exam_id,
            result="SUCCESS",
            summary=f"载入历史检查 {exam_id}（待确认上下文）",
        )
        return active

    def list_patient_exams(self, patient_id: str) -> list[Exam]:
        return self._exams.list_by_patient(patient_id)

    def confirm_current_context(self) -> EndoscopicExam:
        active = self._session.confirm_active_exam()
        self._audits.record(
            action="CONTEXT_CONFIRM",
            target_type="Exam",
            target_id=active.exam_id,
            result="SUCCESS",
            summary=f"已确认采集上下文：患者 {active.patient_id} / 检查 {active.exam_id}",
        )
        return active
