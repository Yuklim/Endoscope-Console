"""本地原子写盘与文件完整性检查（PRD FR-09 / FR-10）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from endoscope_console.config import DEFAULT_DICOM_DIR


class LocalStorage:
    """按 `{root}/{patient_id}/{exam_id}/{sop_instance_uid}.dcm` 组织并原子落盘。"""

    def __init__(self, root_dir: str | Path = DEFAULT_DICOM_DIR) -> None:
        self.root_dir = Path(root_dir)

    def build_dicom_path(
        self, patient_id: str, exam_id: str, sop_instance_uid: str
    ) -> Path:
        return self.root_dir / patient_id / exam_id / f"{sop_instance_uid}.dcm"

    def write_atomic(
        self,
        target_path: str | Path,
        writer: Callable[[Path], None],
        *,
        validator: Callable[[Path], None] | None = None,
    ) -> Path:
        """先写临时文件、校验后再原子改名；任一步失败清理临时文件并抛出异常。"""
        final_path = Path(target_path)
        final_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = final_path.with_suffix(final_path.suffix + ".tmp")

        try:
            writer(tmp_path)
            if not tmp_path.exists() or tmp_path.stat().st_size == 0:
                raise IOError("写入的临时文件不存在或为空")
            # 必须以可写方式打开：Windows 上 fsync（FlushFileBuffers）要求句柄有写权限，
            # 只读打开会报 [Errno 9] Bad file descriptor，导致每次保存都失败
            with tmp_path.open("r+b") as f:
                os.fsync(f.fileno())
            if validator is not None:
                validator(tmp_path)
            os.replace(tmp_path, final_path)
            return final_path
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

    @staticmethod
    def verify_readable(file_path: str | Path) -> bool:
        path = Path(file_path)
        return path.is_file() and path.stat().st_size > 0 and os.access(path, os.R_OK)

    def find_orphan_files(self, known_file_paths: set[str]) -> list[Path]:
        """扫描存储目录下未登记在数据库中的孤儿 .dcm 文件。"""
        if not self.root_dir.exists():
            return []
        known_resolved = {str(Path(p).resolve()) for p in known_file_paths}
        orphans: list[Path] = []
        for dcm in self.root_dir.rglob("*.dcm"):
            if str(dcm.resolve()) not in known_resolved:
                orphans.append(dcm)
        return sorted(orphans)
