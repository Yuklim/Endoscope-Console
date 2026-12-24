-- 内窥镜采集 Console SQLite 表结构（第 0 步冻结契约）
-- 启用外键约束需在每次连接时执行 PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS patients (
    patient_id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    sex TEXT NOT NULL DEFAULT '' CHECK (sex IN ('', 'M', 'F', 'O')),
    birth_date TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_patients_name ON patients (name);

CREATE TABLE IF NOT EXISTS exams (
    exam_id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL,
    study_instance_uid TEXT NOT NULL UNIQUE,
    series_instance_uid TEXT NOT NULL UNIQUE,
    exam_datetime TEXT NOT NULL,
    exam_type TEXT NOT NULL DEFAULT '',
    body_part TEXT NOT NULL DEFAULT '',
    operator_name TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (patient_id) REFERENCES patients (patient_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_exams_patient_id ON exams (patient_id);
CREATE INDEX IF NOT EXISTS idx_exams_datetime ON exams (exam_datetime DESC);

CREATE TABLE IF NOT EXISTS images (
    sop_instance_uid TEXT PRIMARY KEY,
    exam_id TEXT NOT NULL,
    patient_id TEXT NOT NULL,
    series_instance_uid TEXT NOT NULL,
    instance_number INTEGER NOT NULL CHECK (instance_number >= 1),
    sop_class_uid TEXT NOT NULL,
    transfer_syntax_uid TEXT NOT NULL,
    file_path TEXT NOT NULL,
    raw_image_path TEXT,
    brightness INTEGER NOT NULL DEFAULT 0,
    contrast INTEGER NOT NULL DEFAULT 0,
    captured_at TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'SAVED',
    sent INTEGER NOT NULL DEFAULT 0 CHECK (sent IN (0, 1)),
    FOREIGN KEY (exam_id) REFERENCES exams (exam_id) ON DELETE RESTRICT,
    FOREIGN KEY (patient_id) REFERENCES patients (patient_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_images_exam_id ON images (exam_id);
CREATE INDEX IF NOT EXISTS idx_images_sent ON images (sent);

CREATE TABLE IF NOT EXISTS transfer_configs (
    config_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '默认接收端',
    host TEXT NOT NULL,
    port INTEGER NOT NULL CHECK (port BETWEEN 1 AND 65535),
    calling_ae_title TEXT NOT NULL,
    called_ae_title TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transfer_attempts (
    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sop_instance_uid TEXT NOT NULL,
    config_id INTEGER,
    target_host TEXT NOT NULL,
    target_port INTEGER NOT NULL,
    calling_ae_title TEXT NOT NULL,
    called_ae_title TEXT NOT NULL,
    sop_class_uid TEXT NOT NULL,
    transfer_syntax_uid TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    result TEXT NOT NULL,
    dicom_status TEXT NOT NULL DEFAULT '',
    failure_stage TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (sop_instance_uid) REFERENCES images (sop_instance_uid) ON DELETE RESTRICT,
    FOREIGN KEY (config_id) REFERENCES transfer_configs (config_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_transfer_attempts_sop
    ON transfer_attempts (sop_instance_uid, started_at DESC);

CREATE TABLE IF NOT EXISTS audit_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    result TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_created_at
    ON audit_logs (created_at DESC);

-- 仅已启用的接收端有计划。与图像写入同一事务，历史记录不补入队列。
CREATE TABLE IF NOT EXISTS auto_transfer_schedule (
    config_id INTEGER PRIMARY KEY REFERENCES transfer_configs(config_id) ON DELETE CASCADE,
    interval_seconds INTEGER NOT NULL CHECK(interval_seconds BETWEEN 5 AND 3600)
);

CREATE TABLE IF NOT EXISTS auto_transfer_queue (
    sop_instance_uid TEXT PRIMARY KEY REFERENCES images(sop_instance_uid) ON DELETE CASCADE,
    config_id INTEGER NOT NULL REFERENCES auto_transfer_schedule(config_id) ON DELETE CASCADE
);

CREATE TRIGGER IF NOT EXISTS queue_new_image AFTER INSERT ON images
WHEN NEW.status = 'SAVED' AND NEW.sent = 0
BEGIN
    INSERT INTO auto_transfer_queue(sop_instance_uid, config_id)
    SELECT NEW.sop_instance_uid, s.config_id FROM auto_transfer_schedule s
    JOIN transfer_configs c USING(config_id) WHERE c.is_active = 1;
END;

-- 手动发送也会消费同一队列项。仅定时任务在确认连接失败、影像未发出时重新入队。
CREATE TRIGGER IF NOT EXISTS dequeue_attempt AFTER INSERT ON transfer_attempts
BEGIN
    DELETE FROM auto_transfer_queue WHERE sop_instance_uid = NEW.sop_instance_uid;
END;
