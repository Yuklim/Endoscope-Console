"""传输后台线程：C-ECHO 与 C-STORE 都可能等到超时（默认 30 秒），必须放在 QThread 里，不能卡住界面。"""

from __future__ import annotations

from typing import Callable

from PyQt5.QtCore import QThread, pyqtSignal

# job(report_progress, should_stop) -> 任意结果
TransferJob = Callable[[Callable[[int, int, object], None], Callable[[], bool]], object]


class TransferWorker(QThread):
    """在后台线程执行一个传输任务，通过信号把进度和结果送回界面线程。"""

    progress = pyqtSignal(int, int, object)  # 已完成数, 总数, 单张结果
    job_finished = pyqtSignal(object)        # 任务返回值
    job_failed = pyqtSignal(str)             # 未预料的异常

    def __init__(self, job: TransferJob, parent=None) -> None:
        super().__init__(parent)
        self._job = job
        self._stop_requested = False

    def request_stop(self) -> None:
        """请求在当前这张发完后停止（不会打断正在进行的 C-STORE，避免产生更多"待确认"）。"""
        self._stop_requested = True

    def run(self) -> None:
        try:
            result = self._job(self.progress.emit, lambda: self._stop_requested)
        except Exception as exc:  # 线程里的异常不会自动传回界面，这里显式转成信号
            self.job_failed.emit(str(exc))
            return
        self.job_finished.emit(result)
