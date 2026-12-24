"""业务数据仓储层：患者、检查、图像、传输配置、发送历史与日志。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from endoscope_console.config import (
    format_exam_id,
    format_patient_id,
    generate_dicom_uid,
    now_iso,
)
from endoscope_console.models.domain import (
    AuditLog,
    EndoscopicExam,
    Exam,
    ImageInstance,
    Patient,
    TransferAttempt,
    TransferConfig,
)
from endoscope_console.models.enums import ImageStatus, TransferResult
from endoscope_console.storage.database import Database


def _like_contains(keyword: str) -> str:
    """把用户输入转成 LIKE 子串模式，转义 % 和 _，避免它们被当成通配符。"""
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@dataclass(frozen=True)
class ImageIndexRow:
    """联表查询的影像索引记录（聚合患者、检查、图像与最近发送状态）。"""

    image: ImageInstance
    patient_name: str
    patient_sex: str
    patient_birth_date: str
    study_instance_uid: str
    exam_datetime: str
    exam_type: str
    body_part: str
    operator_name: str
    attempt_count: int = 0
    last_transfer_result: str = ""
    last_transfer_time: str = ""
    retry_pending: bool = False


@dataclass(frozen=True)
class DatabaseStats:
    """数据库核心实体与发送状态统计摘要。"""

    total_patients: int
    total_exams: int
    total_images: int
    sent_images: int
    unsent_images: int
    failed_images: int
    missing_files: int


@dataclass(frozen=True)
class TransferExportRow:
    """用于 CSV 导出的联表传输尝试记录（PRD FR-17）。"""

    attempt_id: int
    sop_instance_uid: str
    patient_id: str
    patient_name: str
    exam_id: str
    study_instance_uid: str
    target_host: str
    target_port: int
    calling_ae_title: str
    called_ae_title: str
    sop_class_uid: str
    transfer_syntax_uid: str
    started_at: str
    finished_at: str
    result: str
    dicom_status: str
    failure_stage: str
    message: str


class PatientRepository:
    """患者档案仓储（自动生成唯一患者 ID，冲突重试且永不覆盖）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def _next_sequence(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT patient_id FROM patients WHERE patient_id LIKE 'P%' ORDER BY patient_id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return 1
        raw = str(row["patient_id"])[1:]
        return int(raw) + 1 if raw.isdigit() else 1

    def create(
        self,
        *,
        name: str,
        sex: str = "",
        birth_date: str = "",
        patient_id: str | None = None,
    ) -> Patient:
        ts = now_iso()
        with self._db.connect() as conn:
            if patient_id is not None:
                patient = Patient(
                    patient_id=patient_id,
                    name=name,
                    sex=sex,
                    birth_date=birth_date,
                    created_at=ts,
                    updated_at=ts,
                )
                patient.validate()
                try:
                    conn.execute(
                        """
                        INSERT INTO patients (patient_id, name, sex, birth_date, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            patient.patient_id,
                            patient.name,
                            patient.sex,
                            patient.birth_date,
                            patient.created_at,
                            patient.updated_at,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"患者 ID 已存在，禁止覆盖: {patient.patient_id}") from exc
                return patient

            seq = self._next_sequence(conn)
            for _ in range(100):
                candidate_id = format_patient_id(seq)
                patient = Patient(
                    patient_id=candidate_id,
                    name=name,
                    sex=sex,
                    birth_date=birth_date,
                    created_at=ts,
                    updated_at=ts,
                )
                patient.validate()
                try:
                    conn.execute(
                        """
                        INSERT INTO patients (patient_id, name, sex, birth_date, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            patient.patient_id,
                            patient.name,
                            patient.sex,
                            patient.birth_date,
                            patient.created_at,
                            patient.updated_at,
                        ),
                    )
                    return patient
                except sqlite3.IntegrityError:
                    seq += 1
            raise RuntimeError("自动生成患者 ID 连续冲突，创建失败")

    def get(self, patient_id: str) -> Patient | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM patients WHERE patient_id = ?", (patient_id,)
            ).fetchone()
        return self._row_to_model(row) if row else None

    def update(self, patient: Patient) -> Patient:
        patient.validate()
        patient.updated_at = now_iso()
        with self._db.connect() as conn:
            cur = conn.execute(
                """
                UPDATE patients
                SET name = ?, sex = ?, birth_date = ?, updated_at = ?
                WHERE patient_id = ?
                """,
                (
                    patient.name,
                    patient.sex,
                    patient.birth_date,
                    patient.updated_at,
                    patient.patient_id,
                ),
            )
            if cur.rowcount == 0:
                raise ValueError(f"患者不存在: {patient.patient_id}")
        return patient

    def search(self, keyword: str = "") -> list[Patient]:
        kw = keyword.strip()
        with self._db.connect() as conn:
            if not kw:
                rows = conn.execute(
                    "SELECT * FROM patients ORDER BY created_at DESC, patient_id DESC"
                ).fetchall()
            else:
                pattern = f"%{kw}%"
                rows = conn.execute(
                    """
                    SELECT * FROM patients
                    WHERE patient_id LIKE ? OR name LIKE ?
                    ORDER BY created_at DESC, patient_id DESC
                    """,
                    (pattern, pattern),
                ).fetchall()
        return [self._row_to_model(r) for r in rows]

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> Patient:
        return Patient(
            patient_id=row["patient_id"],
            name=row["name"],
            sex=row["sex"],
            birth_date=row["birth_date"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


class ExamRepository:
    """检查记录仓储（校验患者存在、自动生成检查 ID 与 Study/Series UID）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def _next_daily_sequence(self, conn: sqlite3.Connection, date_str: str) -> int:
        prefix = f"E{date_str}-"
        row = conn.execute(
            "SELECT exam_id FROM exams WHERE exam_id LIKE ? ORDER BY exam_id DESC LIMIT 1",
            (f"{prefix}%",),
        ).fetchone()
        if not row:
            return 1
        suffix = str(row["exam_id"])[len(prefix) :]
        return int(suffix) + 1 if suffix.isdigit() else 1

    def create(
        self,
        *,
        patient_id: str,
        exam_type: str = "",
        body_part: str = "",
        operator_name: str = "",
        exam_dt: datetime | None = None,
    ) -> Exam:
        dt = exam_dt or datetime.now()
        date_str = dt.strftime("%Y%m%d")
        exam_datetime = dt.isoformat(timespec="seconds")
        with self._db.connect() as conn:
            patient_row = conn.execute(
                "SELECT patient_id FROM patients WHERE patient_id = ?", (patient_id,)
            ).fetchone()
            if not patient_row:
                raise ValueError(f"患者不存在或已失效，请先核实患者资料: {patient_id}")

            seq = self._next_daily_sequence(conn, date_str)
            for _ in range(100):
                exam = Exam(
                    exam_id=format_exam_id(seq, dt),
                    patient_id=patient_id,
                    study_instance_uid=generate_dicom_uid(),
                    series_instance_uid=generate_dicom_uid(),
                    exam_datetime=exam_datetime,
                    exam_type=exam_type.strip(),
                    body_part=body_part.strip(),
                    operator_name=operator_name.strip(),
                )
                exam.validate()
                try:
                    conn.execute(
                        """
                        INSERT INTO exams (
                            exam_id, patient_id, study_instance_uid, series_instance_uid,
                            exam_datetime, exam_type, body_part, operator_name
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            exam.exam_id,
                            exam.patient_id,
                            exam.study_instance_uid,
                            exam.series_instance_uid,
                            exam.exam_datetime,
                            exam.exam_type,
                            exam.body_part,
                            exam.operator_name,
                        ),
                    )
                    return exam
                except sqlite3.IntegrityError:
                    seq += 1
            raise RuntimeError("自动生成检查 ID 连续冲突，创建失败")

    def get(self, exam_id: str) -> Exam | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM exams WHERE exam_id = ?", (exam_id,)
            ).fetchone()
        return self._row_to_model(row) if row else None

    def get_endoscopic_exam(self, exam_id: str) -> EndoscopicExam | None:
        """按 exam_id 联表加载完整 EndoscopicExam 聚合对象。"""
        with self._db.connect() as conn:
            row = conn.execute(
                """
                SELECT
                    e.exam_id, e.patient_id, e.study_instance_uid, e.series_instance_uid,
                    e.exam_datetime, e.exam_type, e.body_part, e.operator_name,
                    p.name AS p_name, p.sex AS p_sex, p.birth_date AS p_birth_date,
                    p.created_at AS p_created_at, p.updated_at AS p_updated_at
                FROM exams e
                JOIN patients p ON p.patient_id = e.patient_id
                WHERE e.exam_id = ?
                """,
                (exam_id,),
            ).fetchone()
        if not row:
            return None
        patient = Patient(
            patient_id=row["patient_id"],
            name=row["p_name"],
            sex=row["p_sex"],
            birth_date=row["p_birth_date"],
            created_at=row["p_created_at"],
            updated_at=row["p_updated_at"],
        )
        exam = self._row_to_model(row)
        return EndoscopicExam(patient=patient, exam=exam, confirmed=False)

    def list_by_patient(self, patient_id: str) -> list[Exam]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM exams WHERE patient_id = ? ORDER BY exam_datetime DESC",
                (patient_id,),
            ).fetchall()
        return [self._row_to_model(r) for r in rows]

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> Exam:
        return Exam(
            exam_id=row["exam_id"],
            patient_id=row["patient_id"],
            study_instance_uid=row["study_instance_uid"],
            series_instance_uid=row["series_instance_uid"],
            exam_datetime=row["exam_datetime"],
            exam_type=row["exam_type"],
            body_part=row["body_part"],
            operator_name=row["operator_name"],
        )


class ImageRepository:
    """采集图像索引仓储（任务二写入、任务三读取与更新 sent 标志）。"""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._data_dir = db.db_path.absolute().parent

    def _stored_path(self, value: str) -> str:
        """库内路径随数据库迁移，外部目录保留绝对路径。"""
        path = Path(value).absolute()
        try:
            return path.relative_to(self._data_dir).as_posix()
        except ValueError:
            return str(path)

    def _local_path(self, value: str) -> str:
        # pathlib 拼接绝对路径时会保留原路径，兼容旧数据库。
        return str(self._data_dir / value)

    def next_instance_number(self, exam_id: str) -> int:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(instance_number), 0) AS max_num FROM images WHERE exam_id = ?",
                (exam_id,),
            ).fetchone()
        return int(row["max_num"]) + 1 if row else 1

    def create(self, image: ImageInstance) -> ImageInstance:
        image.validate()
        with self._db.connect() as conn:
            exam_row = conn.execute(
                "SELECT patient_id FROM exams WHERE exam_id = ?", (image.exam_id,)
            ).fetchone()
            if not exam_row:
                raise ValueError(f"关联检查不存在: {image.exam_id}")
            if exam_row["patient_id"] != image.patient_id:
                raise ValueError(
                    f"图像归属冲突：image.patient_id({image.patient_id}) "
                    f"!= exam.patient_id({exam_row['patient_id']})"
                )
            conn.execute(
                """
                INSERT INTO images (
                    sop_instance_uid, exam_id, patient_id, series_instance_uid,
                    instance_number, sop_class_uid, transfer_syntax_uid,
                    file_path, raw_image_path, brightness, contrast,
                    captured_at, saved_at, status, sent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    image.sop_instance_uid,
                    image.exam_id,
                    image.patient_id,
                    image.series_instance_uid,
                    image.instance_number,
                    image.sop_class_uid,
                    image.transfer_syntax_uid,
                    self._stored_path(image.file_path),
                    self._stored_path(image.raw_image_path) if image.raw_image_path else image.raw_image_path,
                    image.brightness,
                    image.contrast,
                    image.captured_at,
                    image.saved_at,
                    image.status.value,
                    1 if image.sent else 0,
                ),
            )
        return image

    def get(self, sop_instance_uid: str) -> ImageInstance | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM images WHERE sop_instance_uid = ?", (sop_instance_uid,)
            ).fetchone()
        return self._row_to_model(row) if row else None

    def list_by_exam(self, exam_id: str) -> list[ImageInstance]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM images WHERE exam_id = ? ORDER BY instance_number ASC",
                (exam_id,),
            ).fetchall()
        return [self._row_to_model(r) for r in rows]

    def list_unsent(self, exam_id: str | None = None) -> list[ImageInstance]:
        with self._db.connect() as conn:
            if exam_id is None:
                rows = conn.execute(
                    "SELECT * FROM images WHERE sent = 0 ORDER BY saved_at ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM images WHERE exam_id = ? AND sent = 0 ORDER BY instance_number ASC",
                    (exam_id,),
                ).fetchall()
        return [self._row_to_model(r) for r in rows]

    def list_all_file_paths(self) -> set[str]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT file_path FROM images").fetchall()
        return {self._local_path(r["file_path"]) for r in rows}

    def list_all(self) -> list[ImageInstance]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM images ORDER BY saved_at DESC, instance_number DESC"
            ).fetchall()
        return [self._row_to_model(r) for r in rows]

    def search_index(
        self,
        *,
        patient_keyword: str = "",
        exam_id: str = "",
        status: ImageStatus | None = None,
        sent: bool | None = None,
        date_from: str = "",
        date_to: str = "",
    ) -> list[ImageIndexRow]:
        """多条件联表检索影像索引（支持患者、检查、状态、sent 标志与日期范围）。"""
        clauses: list[str] = []
        params: list[object] = []

        kw = patient_keyword.strip()
        if kw:
            like = _like_contains(kw)
            clauses.append("(p.patient_id LIKE ? ESCAPE '\\' OR p.name LIKE ? ESCAPE '\\')")
            params.extend([like, like])

        exam_kw = exam_id.strip()
        if exam_kw:
            clauses.append("i.exam_id LIKE ? ESCAPE '\\'")
            params.append(_like_contains(exam_kw))

        if status is not None:
            clauses.append("i.status = ?")
            params.append(status.value)

        if sent is not None:
            clauses.append("i.sent = ?")
            params.append(1 if sent else 0)

        df = date_from.strip()
        if df:
            clauses.append("substr(i.captured_at, 1, 10) >= ?")
            params.append(df[:10])

        dt = date_to.strip()
        if dt:
            clauses.append("substr(i.captured_at, 1, 10) <= ?")
            params.append(dt[:10])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT
                i.*,
                p.name AS patient_name,
                p.sex AS patient_sex,
                p.birth_date AS patient_birth_date,
                e.study_instance_uid AS study_instance_uid,
                e.exam_datetime AS exam_datetime,
                e.exam_type AS exam_type,
                e.body_part AS body_part,
                e.operator_name AS operator_name,
                (
                    SELECT COUNT(*)
                    FROM transfer_attempts ta
                    WHERE ta.sop_instance_uid = i.sop_instance_uid
                ) AS attempt_count,
                COALESCE((
                    SELECT ta.result
                    FROM transfer_attempts ta
                    WHERE ta.sop_instance_uid = i.sop_instance_uid
                    ORDER BY ta.attempt_id DESC
                    LIMIT 1
                ), '') AS last_transfer_result,
                COALESCE((
                    SELECT COALESCE(ta.finished_at, ta.started_at)
                    FROM transfer_attempts ta
                    WHERE ta.sop_instance_uid = i.sop_instance_uid
                    ORDER BY ta.attempt_id DESC
                    LIMIT 1
                ), '') AS last_transfer_time,
                (i.status='SEND_FAILED' AND EXISTS (
                    SELECT 1 FROM auto_transfer_queue q WHERE q.sop_instance_uid=i.sop_instance_uid
                )) AS retry_pending
            FROM images i
            JOIN exams e ON e.exam_id = i.exam_id
            JOIN patients p ON p.patient_id = i.patient_id
            {where_sql}
            ORDER BY i.captured_at DESC, i.instance_number DESC
        """
        with self._db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_index_row(r) for r in rows]

    def get_index_row(self, sop_instance_uid: str) -> ImageIndexRow | None:
        sql = """
            SELECT
                i.*,
                p.name AS patient_name,
                p.sex AS patient_sex,
                p.birth_date AS patient_birth_date,
                e.study_instance_uid AS study_instance_uid,
                e.exam_datetime AS exam_datetime,
                e.exam_type AS exam_type,
                e.body_part AS body_part,
                e.operator_name AS operator_name,
                (
                    SELECT COUNT(*)
                    FROM transfer_attempts ta
                    WHERE ta.sop_instance_uid = i.sop_instance_uid
                ) AS attempt_count,
                COALESCE((
                    SELECT ta.result
                    FROM transfer_attempts ta
                    WHERE ta.sop_instance_uid = i.sop_instance_uid
                    ORDER BY ta.attempt_id DESC
                    LIMIT 1
                ), '') AS last_transfer_result,
                COALESCE((
                    SELECT COALESCE(ta.finished_at, ta.started_at)
                    FROM transfer_attempts ta
                    WHERE ta.sop_instance_uid = i.sop_instance_uid
                    ORDER BY ta.attempt_id DESC
                    LIMIT 1
                ), '') AS last_transfer_time,
                (i.status='SEND_FAILED' AND EXISTS (
                    SELECT 1 FROM auto_transfer_queue q WHERE q.sop_instance_uid=i.sop_instance_uid
                )) AS retry_pending
            FROM images i
            JOIN exams e ON e.exam_id = i.exam_id
            JOIN patients p ON p.patient_id = i.patient_id
            WHERE i.sop_instance_uid = ?
        """
        with self._db.connect() as conn:
            row = conn.execute(sql, (sop_instance_uid,)).fetchone()
        return self._row_to_index_row(row) if row else None

    def get_stats(self) -> DatabaseStats:
        with self._db.connect() as conn:
            total_patients = int(conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0])
            total_exams = int(conn.execute("SELECT COUNT(*) FROM exams").fetchone()[0])
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_images,
                    COALESCE(SUM(CASE WHEN sent = 1 THEN 1 ELSE 0 END), 0) AS sent_images,
                    COALESCE(SUM(CASE WHEN sent = 0 THEN 1 ELSE 0 END), 0) AS unsent_images,
                    COALESCE(SUM(CASE WHEN status = 'SEND_FAILED' THEN 1 ELSE 0 END), 0) AS failed_images,
                    COALESCE(SUM(CASE WHEN status = 'FILE_MISSING' THEN 1 ELSE 0 END), 0) AS missing_files
                FROM images
                """
            ).fetchone()
        return DatabaseStats(
            total_patients=total_patients,
            total_exams=total_exams,
            total_images=int(row["total_images"]),
            sent_images=int(row["sent_images"]),
            unsent_images=int(row["unsent_images"]),
            failed_images=int(row["failed_images"]),
            missing_files=int(row["missing_files"]),
        )

    def update_status(
        self,
        sop_instance_uid: str,
        status: ImageStatus,
        *,
        sent: bool | None = None,
    ) -> None:
        with self._db.connect() as conn:
            if sent is None:
                cur = conn.execute(
                    "UPDATE images SET status = ? WHERE sop_instance_uid = ?",
                    (status.value, sop_instance_uid),
                )
            else:
                cur = conn.execute(
                    "UPDATE images SET status = ?, sent = ? WHERE sop_instance_uid = ?",
                    (status.value, 1 if sent else 0, sop_instance_uid),
                )
            if cur.rowcount == 0:
                raise ValueError(f"图像记录不存在: {sop_instance_uid}")

    def mark_sent(self, sop_instance_uid: str) -> None:
        """仅在协议层收到 0x0000 或 0xB000 时调用，置 sent=1 且 status=SENT。"""
        self.update_status(sop_instance_uid, ImageStatus.SENT, sent=True)

    def _row_to_model(self, row: sqlite3.Row) -> ImageInstance:
        return ImageInstance(
            sop_instance_uid=row["sop_instance_uid"],
            exam_id=row["exam_id"],
            patient_id=row["patient_id"],
            series_instance_uid=row["series_instance_uid"],
            instance_number=int(row["instance_number"]),
            sop_class_uid=row["sop_class_uid"],
            transfer_syntax_uid=row["transfer_syntax_uid"],
            file_path=self._local_path(row["file_path"]),
            raw_image_path=self._local_path(row["raw_image_path"]) if row["raw_image_path"] else row["raw_image_path"],
            brightness=int(row["brightness"]),
            contrast=int(row["contrast"]),
            captured_at=row["captured_at"],
            saved_at=row["saved_at"],
            status=ImageStatus(row["status"]),
            sent=bool(row["sent"]),
        )

    def _row_to_index_row(self, row: sqlite3.Row) -> ImageIndexRow:
        return ImageIndexRow(
            image=self._row_to_model(row),
            patient_name=row["patient_name"],
            patient_sex=row["patient_sex"],
            patient_birth_date=row["patient_birth_date"],
            study_instance_uid=row["study_instance_uid"],
            exam_datetime=row["exam_datetime"],
            exam_type=row["exam_type"],
            body_part=row["body_part"],
            operator_name=row["operator_name"],
            attempt_count=int(row["attempt_count"]),
            last_transfer_result=str(row["last_transfer_result"]),
            last_transfer_time=str(row["last_transfer_time"]),
            retry_pending=bool(row["retry_pending"]),
        )


class TransferConfigRepository:
    """PACS 接收端配置仓储（PRD FR-11）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def save_active(self, config: TransferConfig) -> TransferConfig:
        config.validate()
        config.is_active = True
        config.updated_at = now_iso()
        with self._db.connect() as conn:
            # 重新保存接收端后需重新启用，不能将旧队列投递到新地址。
            conn.execute("DELETE FROM auto_transfer_schedule")
            conn.execute("UPDATE transfer_configs SET is_active = 0 WHERE is_active = 1")
            cur = conn.execute(
                """
                INSERT INTO transfer_configs (
                    name, host, port, calling_ae_title, called_ae_title, is_active, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    config.name,
                    config.host,
                    config.port,
                    config.calling_ae_title,
                    config.called_ae_title,
                    config.updated_at,
                ),
            )
            config.config_id = int(cur.lastrowid)
        return config

    def schedule(self) -> tuple[int, int] | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT config_id, interval_seconds FROM auto_transfer_schedule "
                "JOIN transfer_configs USING(config_id) WHERE is_active=1"
            ).fetchone()
        return (row[0], row[1]) if row else None

    def set_schedule(self, config_id: int, seconds: int) -> None:
        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute(
                "SELECT 1 FROM transfer_configs WHERE config_id=? AND is_active=1",
                (config_id,),
            ).fetchone():
                raise ValueError("接收端已变更，请重新核对。")
            if seconds:
                conn.execute(
                    "INSERT INTO auto_transfer_schedule VALUES (?, ?) "
                    "ON CONFLICT(config_id) DO UPDATE SET interval_seconds=excluded.interval_seconds",
                    (config_id, seconds),
                )
            else:
                conn.execute("DELETE FROM auto_transfer_schedule WHERE config_id=?", (config_id,))

    def scheduled_uids(self, config_id: int) -> list[str]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT q.sop_instance_uid FROM auto_transfer_queue q "
                "JOIN images i USING(sop_instance_uid) JOIN transfer_configs c USING(config_id) "
                "WHERE q.config_id=? AND c.is_active=1 AND i.sent=0 AND i.status IN ('SAVED','SEND_FAILED') "
                "ORDER BY (i.status='SEND_FAILED') DESC, q.rowid LIMIT 20", (config_id,)
            ).fetchall()
        return [row[0] for row in rows]

    def get_active(self) -> TransferConfig | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM transfer_configs WHERE is_active = 1 ORDER BY config_id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return TransferConfig(
            config_id=int(row["config_id"]),
            name=row["name"],
            host=row["host"],
            port=int(row["port"]),
            calling_ae_title=row["calling_ae_title"],
            called_ae_title=row["called_ae_title"],
            is_active=bool(row["is_active"]),
            updated_at=row["updated_at"],
        )


class TransferAttemptRepository:
    """C-STORE 发送尝试历史仓储（只追加不覆盖，PRD FR-13）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, attempt: TransferAttempt, *, scheduled: bool = False) -> TransferAttempt | None:
        with self._db.connect() as conn:
            if scheduled:
                # 锁只覆盖检查和写入尝试记录，不覆盖网络操作。
                conn.execute("BEGIN IMMEDIATE")
                pending = conn.execute(
                    "SELECT 1 FROM auto_transfer_queue q JOIN images i USING(sop_instance_uid) "
                    "JOIN transfer_configs c USING(config_id) WHERE q.sop_instance_uid=? "
                    "AND q.config_id=? AND c.is_active=1 AND i.sent=0 AND i.status IN ('SAVED','SEND_FAILED')",
                    (attempt.sop_instance_uid, attempt.config_id),
                ).fetchone()
                if not pending:
                    return None
            cur = conn.execute(
                """
                INSERT INTO transfer_attempts (
                    sop_instance_uid, config_id, target_host, target_port,
                    calling_ae_title, called_ae_title, sop_class_uid, transfer_syntax_uid,
                    started_at, finished_at, result, dicom_status, failure_stage, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt.sop_instance_uid,
                    attempt.config_id,
                    attempt.target_host,
                    attempt.target_port,
                    attempt.calling_ae_title,
                    attempt.called_ae_title,
                    attempt.sop_class_uid,
                    attempt.transfer_syntax_uid,
                    attempt.started_at,
                    attempt.finished_at,
                    attempt.result.value,
                    attempt.dicom_status,
                    attempt.failure_stage,
                    attempt.message,
                ),
            )
            attempt.attempt_id = int(cur.lastrowid)
        return attempt

    def finish(
        self,
        attempt_id: int,
        *,
        result: TransferResult,
        dicom_status: str = "",
        failure_stage: str = "",
        transfer_syntax_uid: str = "",
        message: str = "",
        retry_connection: bool = False,
    ) -> bool:
        """记录结果，返回是否已在同一事务内安排下一轮重试。"""
        finished_at = now_iso()
        with self._db.connect() as conn:
            conn.execute(
                """
                UPDATE transfer_attempts
                SET finished_at = ?, result = ?, dicom_status = ?,
                    failure_stage = ?, transfer_syntax_uid = ?, message = ?
                WHERE attempt_id = ?
                """,
                (
                    finished_at,
                    result.value,
                    dicom_status,
                    failure_stage,
                    transfer_syntax_uid,
                    message,
                    attempt_id,
                ),
            )
            if not retry_connection:
                return False
            # 仅恢复本次投递的原目标，不扫描或补发其他历史失败记录。
            conn.execute(
                "UPDATE images SET status='SEND_FAILED' WHERE status='SENDING' AND sent=0 "
                "AND sop_instance_uid=(SELECT sop_instance_uid FROM transfer_attempts WHERE attempt_id=?)",
                (attempt_id,),
            )
            queued = conn.execute(
                """
                INSERT OR IGNORE INTO auto_transfer_queue(sop_instance_uid, config_id)
                SELECT a.sop_instance_uid, a.config_id FROM transfer_attempts a
                JOIN auto_transfer_schedule s ON s.config_id=a.config_id
                JOIN transfer_configs c ON c.config_id=a.config_id
                JOIN images i ON i.sop_instance_uid=a.sop_instance_uid
                WHERE a.attempt_id=? AND c.is_active=1 AND i.sent=0 AND i.status='SEND_FAILED'
                """,
                (attempt_id,),
            )
            return queued.rowcount == 1

    def list_by_image(self, sop_instance_uid: str) -> list[TransferAttempt]:
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM transfer_attempts
                WHERE sop_instance_uid = ?
                ORDER BY attempt_id ASC
                """,
                (sop_instance_uid,),
            ).fetchall()
        return [self._row_to_model(r) for r in rows]

    def list_unfinished(self) -> list[TransferAttempt]:
        """返回结果仍为 SENDING 的尝试记录（程序在发送中途退出时会留下这类记录）。"""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM transfer_attempts WHERE result = ? ORDER BY attempt_id ASC",
                (TransferResult.SENDING.value,),
            ).fetchall()
        return [self._row_to_model(r) for r in rows]

    @staticmethod
    def _row_to_model(r: sqlite3.Row) -> TransferAttempt:
        return TransferAttempt(
            attempt_id=int(r["attempt_id"]),
            sop_instance_uid=r["sop_instance_uid"],
            config_id=r["config_id"],
            target_host=r["target_host"],
            target_port=int(r["target_port"]),
            calling_ae_title=r["calling_ae_title"],
            called_ae_title=r["called_ae_title"],
            sop_class_uid=r["sop_class_uid"],
            transfer_syntax_uid=r["transfer_syntax_uid"],
            started_at=r["started_at"],
            finished_at=r["finished_at"],
            result=TransferResult(r["result"]),
            dicom_status=r["dicom_status"],
            failure_stage=r["failure_stage"],
            message=r["message"],
        )

    def list_for_export(
        self,
        *,
        patient_keyword: str = "",
        exam_id: str = "",
        result: TransferResult | None = None,
        date_from: str = "",
        date_to: str = "",
    ) -> list[TransferExportRow]:
        """联表查询传输尝试记录供 CSV 导出（PRD FR-17）。"""
        clauses: list[str] = []
        params: list[object] = []

        kw = patient_keyword.strip()
        if kw:
            like = _like_contains(kw)
            clauses.append("(p.patient_id LIKE ? ESCAPE '\\' OR p.name LIKE ? ESCAPE '\\')")
            params.extend([like, like])

        exam_kw = exam_id.strip()
        if exam_kw:
            clauses.append("i.exam_id LIKE ? ESCAPE '\\'")
            params.append(_like_contains(exam_kw))

        if result is not None:
            clauses.append("ta.result = ?")
            params.append(result.value)

        df = date_from.strip()
        if df:
            clauses.append("substr(ta.started_at, 1, 10) >= ?")
            params.append(df[:10])

        dt = date_to.strip()
        if dt:
            clauses.append("substr(ta.started_at, 1, 10) <= ?")
            params.append(dt[:10])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT
                ta.attempt_id,
                ta.sop_instance_uid,
                i.patient_id,
                p.name AS patient_name,
                i.exam_id,
                e.study_instance_uid,
                ta.target_host,
                ta.target_port,
                ta.calling_ae_title,
                ta.called_ae_title,
                ta.sop_class_uid,
                ta.transfer_syntax_uid,
                ta.started_at,
                COALESCE(ta.finished_at, '') AS finished_at,
                ta.result,
                ta.dicom_status,
                ta.failure_stage,
                ta.message
            FROM transfer_attempts ta
            JOIN images i ON i.sop_instance_uid = ta.sop_instance_uid
            JOIN exams e ON e.exam_id = i.exam_id
            JOIN patients p ON p.patient_id = i.patient_id
            {where_sql}
            ORDER BY ta.attempt_id DESC
        """
        with self._db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            TransferExportRow(
                attempt_id=int(r["attempt_id"]),
                sop_instance_uid=r["sop_instance_uid"],
                patient_id=r["patient_id"],
                patient_name=r["patient_name"],
                exam_id=r["exam_id"],
                study_instance_uid=r["study_instance_uid"],
                target_host=r["target_host"],
                target_port=int(r["target_port"]),
                calling_ae_title=r["calling_ae_title"],
                called_ae_title=r["called_ae_title"],
                sop_class_uid=r["sop_class_uid"],
                transfer_syntax_uid=r["transfer_syntax_uid"],
                started_at=r["started_at"],
                finished_at=r["finished_at"],
                result=r["result"],
                dicom_status=r["dicom_status"],
                failure_stage=r["failure_stage"],
                message=r["message"],
            )
            for r in rows
        ]


class AuditRepository:
    """脱敏操作日志仓储（PRD FR-14）。"""

    _FORBIDDEN_SUBSTRINGS = (
        "password",
        "passwd",
        "secret",
        "token",
        "private_key",
        "api_key",
        "apikey",
        "credential",
        "密码",
        "口令",
        "密钥",
        "私钥",
    )

    def __init__(self, db: Database) -> None:
        self._db = db

    @classmethod
    def _sanitize_summary(cls, text: str) -> str:
        lower = text.lower()
        for key in cls._FORBIDDEN_SUBSTRINGS:
            if key in lower:
                return "[已脱敏：日志禁止记录认证或密钥类字段]"
        return text

    def record(
        self,
        *,
        action: str,
        target_type: str,
        target_id: str,
        result: str,
        summary: str = "",
    ) -> AuditLog:
        entry = AuditLog(
            action=action,
            target_type=target_type,
            target_id=target_id,
            result=result,
            summary=self._sanitize_summary(summary),
            created_at=now_iso(),
        )
        with self._db.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO audit_logs (action, target_type, target_id, result, summary, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.action,
                    entry.target_type,
                    entry.target_id,
                    entry.result,
                    entry.summary,
                    entry.created_at,
                ),
            )
            entry.log_id = int(cur.lastrowid)
        return entry

    def list_recent(self, limit: int = 100) -> list[AuditLog]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY log_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            AuditLog(
                log_id=int(r["log_id"]),
                action=r["action"],
                target_type=r["target_type"],
                target_id=r["target_id"],
                result=r["result"],
                summary=r["summary"],
                created_at=r["created_at"],
            )
            for r in rows
        ]
