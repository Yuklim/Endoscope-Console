"""应用启动引导与依赖组装。"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from endoscope_console.config import DEFAULT_DB_PATH, DEFAULT_DICOM_DIR
from endoscope_console.dicom.encoder import DicomEncoder
from endoscope_console.services.capture_service import CaptureService
from endoscope_console.services.image_index_service import (
    ConsistencyReport,
    ImageIndexService,
)
from endoscope_console.services.patient_exam_service import PatientExamService
from endoscope_console.services.transfer_service import TransferService
from endoscope_console.state.session import ExamSession
from endoscope_console.storage.database import Database
from endoscope_console.storage.local_storage import LocalStorage
from endoscope_console.storage.repositories import (
    AuditRepository,
    ExamRepository,
    ImageRepository,
    PatientRepository,
    TransferAttemptRepository,
    TransferConfigRepository,
)
from endoscope_console.transfer.comm_log import DicomCommLog
from endoscope_console.transfer.scu import PynetdicomScu


@dataclass
class AppContext:
    """应用运行期核心依赖容器（便于桌面启动与自动化测试复用）。"""

    db: Database
    local_storage: LocalStorage
    session: ExamSession
    patients: PatientRepository
    exams: ExamRepository
    images: ImageRepository
    transfer_configs: TransferConfigRepository
    transfer_attempts: TransferAttemptRepository
    audits: AuditRepository
    patient_exam_service: PatientExamService
    capture_service: CaptureService
    image_index_service: ImageIndexService
    transfer_service: TransferService
    # 启动自检结果；关闭自检时为 None。主窗口据此提示技师（PRD FR-09：启动时检查孤儿文件并报告）
    startup_report: ConsistencyReport | None = None


def create_app_context(
    *,
    db_path: str | Path = DEFAULT_DB_PATH,
    dicom_dir: str | Path = DEFAULT_DICOM_DIR,
    run_startup_consistency_check: bool = True,
) -> AppContext:
    db = Database(db_path)
    db.initialize()
    local_storage = LocalStorage(dicom_dir)
    session = ExamSession()

    patients = PatientRepository(db)
    exams = ExamRepository(db)
    images = ImageRepository(db)
    transfer_configs = TransferConfigRepository(db)
    transfer_attempts = TransferAttemptRepository(db)
    audits = AuditRepository(db)

    patient_exam_service = PatientExamService(
        patients=patients,
        exams=exams,
        audits=audits,
        session=session,
    )
    image_index_service = ImageIndexService(
        images=images,
        transfer_attempts=transfer_attempts,
        audits=audits,
        local_storage=local_storage,
    )
    capture_service = CaptureService(
        session=session,
        images=images,
        storage=local_storage,
        audits=audits,
        encoder=DicomEncoder(),
        # 处理后原图（PNG）供 Secondary Capture 降级重编码，放在 DICOM 主目录旁边
        raw_dir=Path(dicom_dir).parent / "raw_cache",
    )
    # DICOM 通信日志按天写在 data/logs/ 下（不进数据库，不改冻结的 schema）
    comm_log = DicomCommLog(Path(dicom_dir).parent / "logs")
    transfer_service = TransferService(
        scu=PynetdicomScu(comm_log=comm_log),
        comm_log=comm_log,
        images=images,
        attempts=transfer_attempts,
        configs=transfer_configs,
        exams=exams,
        audits=audits,
        encoder=DicomEncoder(),
        # 降级生成的 Secondary Capture 放在 DICOM 主目录旁边，避免被一致性体检当成孤儿文件
        fallback_storage=LocalStorage(Path(dicom_dir).parent / "fallback_sc"),
    )
    startup_report: ConsistencyReport | None = None
    if run_startup_consistency_check:
        startup_report = image_index_service.run_startup_self_check()

    return AppContext(
        db=db,
        local_storage=local_storage,
        session=session,
        patients=patients,
        exams=exams,
        images=images,
        transfer_configs=transfer_configs,
        transfer_attempts=transfer_attempts,
        audits=audits,
        patient_exam_service=patient_exam_service,
        capture_service=capture_service,
        image_index_service=image_index_service,
        transfer_service=transfer_service,
        startup_report=startup_report,
    )


def configure_qt_plugin_path() -> None:
    """修复项目位于中文路径时 Qt5 找不到 bundled plugins/platforms 的问题。"""
    try:
        import PyQt5
    except ImportError:
        return
    plugins_dir = Path(PyQt5.__file__).resolve().parent / "Qt5" / "plugins"
    platforms_dir = plugins_dir / "platforms"
    if plugins_dir.is_dir() and not os.environ.get("QT_PLUGIN_PATH"):
        os.environ["QT_PLUGIN_PATH"] = str(plugins_dir)
    if platforms_dir.is_dir() and not os.environ.get("QT_QPA_PLATFORM_PLUGIN_PATH"):
        os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(platforms_dir)


def main() -> int:
    configure_qt_plugin_path()
    from PyQt5.QtWidgets import QApplication

    from endoscope_console.ui.capture_tab import CaptureTab
    from endoscope_console.ui.main_window import MainWindow
    from endoscope_console.ui.transfer_tab import TransferTab

    app = QApplication(sys.argv)
    # 统一用 Fusion 外观：macOS 原生外观会忽略部分样式（下拉箭头、复选框），导致 Mac/Windows 显示不一致
    app.setStyle("Fusion")
    ctx = create_app_context()
    window = MainWindow(
        ctx.patient_exam_service,
        image_index_service=ctx.image_index_service,
        startup_report=ctx.startup_report,
    )
    window.attach_capture_tab(CaptureTab(ctx.capture_service, ctx.session))
    window.attach_transfer_tab(TransferTab(ctx.transfer_service, ctx.session))
    window.show()
    smoke_seconds = os.environ.get("ENDOSCOPE_SMOKE_TEST_SECONDS")
    if smoke_seconds:
        # 打包冒烟测试：主窗口能完整建出来、事件循环能跑起来，就按时自动退出（返回 0）。
        # 这几个库在业务代码里是用到时才导入的，窗口打开不代表它们被打进了包，这里显式导入一遍
        import importlib

        from PyQt5.QtCore import QTimer

        for name in ("cv2", "numpy", "pydicom", "pynetdicom"):
            importlib.import_module(name)
        QTimer.singleShot(int(float(smoke_seconds) * 1000), app.quit)
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
