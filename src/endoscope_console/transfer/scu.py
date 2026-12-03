"""DICOM SCU 网络客户端（C-ECHO / C-STORE，PRD FR-12 / FR-15 / UML 2.3）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from endoscope_console.config import TRANSFER_TIMEOUT_SECONDS
from endoscope_console.dicom.contract import (
    REQUIRED_TRANSFER_SYNTAXES,
    VERIFICATION_SOP_CLASS,
    interpret_c_store_status,
)
from endoscope_console.models.domain import TransferConfig
from endoscope_console.models.enums import TransferResult


@dataclass(frozen=True)
class EchoOutcome:
    """C-ECHO 连通性测试结果（仅代表 Verification 服务可达，不代表支持某 SOP Class）。"""

    success: bool
    dicom_status: str
    message: str


@dataclass(frozen=True)
class TransferOutcome:
    """单次 C-STORE 发送的结构化返回结果。"""

    result: TransferResult
    dicom_status: str = ""
    failure_stage: str = ""
    negotiated_transfer_syntax: str = ""
    message: str = ""
    can_fallback_secondary_capture: bool = False

    @property
    def is_protocol_accepted(self) -> bool:
        return self.result in (TransferResult.SUCCESS, TransferResult.WARNING)


class DicomScu(ABC):
    """DICOM 网络发送抽象接口（便于单测 mock 与后续替换实现）。"""

    @abstractmethod
    def c_echo(
        self, config: TransferConfig, *, timeout: float = TRANSFER_TIMEOUT_SECONDS
    ) -> EchoOutcome:
        ...

    @abstractmethod
    def c_store(
        self,
        config: TransferConfig,
        dicom_file_path: str | Path,
        *,
        timeout: float = TRANSFER_TIMEOUT_SECONDS,
    ) -> TransferOutcome:
        ...


class PynetdicomScu(DicomScu):
    """基于 pynetdicom 的标准 DICOM Storage / Verification SCU 实现。"""

    def c_echo(
        self, config: TransferConfig, *, timeout: float = TRANSFER_TIMEOUT_SECONDS
    ) -> EchoOutcome:
        config.validate()
        AE, _ = self._import_deps()

        ae = AE(ae_title=config.calling_ae_title)
        ae.network_timeout = timeout
        ae.acse_timeout = timeout
        ae.dimse_timeout = timeout
        ae.add_requested_context(VERIFICATION_SOP_CLASS, list(REQUIRED_TRANSFER_SYNTAXES))

        assoc = ae.associate(config.host, config.port, ae_title=config.called_ae_title)
        if not assoc.is_established:
            return EchoOutcome(
                success=False,
                dicom_status="",
                message=f"无法与 {config.target_summary} 建立 DICOM Association",
            )
        try:
            status = assoc.send_c_echo()
            if status is None or not hasattr(status, "Status"):
                return EchoOutcome(
                    success=False,
                    dicom_status="",
                    message="C-ECHO 超时或未收到对端响应",
                )
            code = int(status.Status)
            hex_code = f"0x{code:04X}"
            if code == 0x0000:
                return EchoOutcome(
                    success=True,
                    dicom_status=hex_code,
                    message=(
                        f"C-ECHO 成功（{config.target_summary}）。"
                        "注意：仅说明连通性与 Verification 可用，不代表该 SOP Class 已被接受"
                    ),
                )
            return EchoOutcome(
                success=False,
                dicom_status=hex_code,
                message=f"C-ECHO 返回非成功状态 {hex_code}",
            )
        finally:
            assoc.release()

    def c_store(
        self,
        config: TransferConfig,
        dicom_file_path: str | Path,
        *,
        timeout: float = TRANSFER_TIMEOUT_SECONDS,
    ) -> TransferOutcome:
        config.validate()
        path = Path(dicom_file_path)
        if not path.is_file() or path.stat().st_size == 0:
            return TransferOutcome(
                result=TransferResult.FAILED,
                failure_stage="file_check",
                message=f"本地 DICOM 文件不存在或为空，已中止发送: {path}",
            )

        AE, pydicom = self._import_deps()
        try:
            ds = pydicom.dcmread(str(path))
        except Exception as exc:
            return TransferOutcome(
                result=TransferResult.FAILED,
                failure_stage="file_check",
                message=f"本地 DICOM 文件无法解析: {exc}",
            )

        sop_class_uid = str(ds.SOPClassUID)
        file_ts = (
            str(ds.file_meta.TransferSyntaxUID)
            if getattr(ds, "file_meta", None)
            and getattr(ds.file_meta, "TransferSyntaxUID", None)
            else ""
        )
        candidate_ts: list[str] = []
        for ts in (file_ts, *REQUIRED_TRANSFER_SYNTAXES):
            if ts and ts not in candidate_ts:
                candidate_ts.append(ts)

        ae = AE(ae_title=config.calling_ae_title)
        ae.network_timeout = timeout
        ae.acse_timeout = timeout
        ae.dimse_timeout = timeout
        ae.add_requested_context(sop_class_uid, candidate_ts)

        try:
            assoc = ae.associate(config.host, config.port, ae_title=config.called_ae_title)
        except Exception as exc:
            return TransferOutcome(
                result=TransferResult.FAILED,
                failure_stage="connect",
                message=f"连接对端 {config.target_summary} 异常: {exc}",
            )

        if not assoc.is_established:
            rejected_matching = [
                ctx
                for ctx in getattr(assoc, "rejected_contexts", [])
                if str(ctx.abstract_syntax) == sop_class_uid
            ]
            if rejected_matching:
                return TransferOutcome(
                    result=TransferResult.FAILED,
                    failure_stage="presentation_context",
                    message=(
                        f"对端不接受 SOP Class ({sop_class_uid}) 或请求的 Transfer Syntax，"
                        "可在技师确认后用原图重新编码为 Secondary Capture 降级发送"
                    ),
                    can_fallback_secondary_capture=True,
                )
            return TransferOutcome(
                result=TransferResult.FAILED,
                failure_stage="association",
                message=f"与 {config.target_summary} 建立 Association 失败（请检查主机、端口与 AE Title）",
            )

        try:
            accepted = [
                ctx
                for ctx in assoc.accepted_contexts
                if str(ctx.abstract_syntax) == sop_class_uid
            ]
            if not accepted:
                return TransferOutcome(
                    result=TransferResult.FAILED,
                    failure_stage="presentation_context",
                    message=(
                        f"对端不接受 SOP Class ({sop_class_uid}) 或请求的 Transfer Syntax，"
                        "可在技师确认后用原图重新编码为 Secondary Capture 降级发送"
                    ),
                    can_fallback_secondary_capture=True,
                )

            negotiated_ts = str(accepted[0].transfer_syntax[0])
            status = assoc.send_c_store(ds)
            status_code = int(status.Status) if (status is not None and hasattr(status, "Status")) else None
            result, hex_code, message = interpret_c_store_status(status_code)
            failure_stage = "" if result in (TransferResult.SUCCESS, TransferResult.WARNING) else "response"
            return TransferOutcome(
                result=result,
                dicom_status=hex_code,
                failure_stage=failure_stage,
                negotiated_transfer_syntax=negotiated_ts,
                message=message,
            )
        except Exception as exc:
            return TransferOutcome(
                result=TransferResult.UNKNOWN,
                failure_stage="c_store",
                message=f"C-STORE 发送过程中中断，状态待确认: {exc}",
            )
        finally:
            if assoc.is_established:
                assoc.release()

    @staticmethod
    def _import_deps():
        try:
            import pydicom
            from pynetdicom import AE
        except ImportError as exc:
            raise RuntimeError(
                "尚未安装 pydicom / pynetdicom，请先执行 `pip install -r requirements.txt`"
            ) from exc
        return AE, pydicom
