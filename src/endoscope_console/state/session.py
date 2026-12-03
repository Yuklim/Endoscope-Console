"""内存常驻检查会话管理（任务一核心检验载体）。"""

from __future__ import annotations

from typing import Callable, Optional

from endoscope_console.config import now_iso
from endoscope_console.models.domain import EndoscopicExam

SessionListener = Callable[[Optional[EndoscopicExam]], None]


class ExamSession:
    """维护当前活跃的 EndoscopicExam 内存对象。

    设计契约：
    - 程序启动后单实例常驻内存；
    - 切换患者或检查时自动重置为未确认状态（PRD FR-03）；
    - 任务二开始采集前必须通过 require_confirmed_exam() 拿到已确认的 EndoscopicExam。
    """

    def __init__(self) -> None:
        self._current_exam: EndoscopicExam | None = None
        self._listeners: list[SessionListener] = []

    @property
    def current_exam(self) -> EndoscopicExam | None:
        return self._current_exam

    @property
    def is_confirmed(self) -> bool:
        return self._current_exam is not None and self._current_exam.confirmed

    def subscribe(self, listener: SessionListener) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def unsubscribe(self, listener: SessionListener) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener(self._current_exam)

    def set_active_exam(
        self, endoscopic_exam: EndoscopicExam, *, auto_confirm: bool = False
    ) -> EndoscopicExam:
        """设置当前内存检查对象。默认重置为未确认，需技师核对确认。"""
        endoscopic_exam.validate()
        if auto_confirm:
            endoscopic_exam.confirmed = True
            endoscopic_exam.confirmed_at = now_iso()
        else:
            endoscopic_exam.confirmed = False
            endoscopic_exam.confirmed_at = None
        self._current_exam = endoscopic_exam
        self._notify()
        return self._current_exam

    def confirm_active_exam(self) -> EndoscopicExam:
        """技师核对界面上的患者与检查信息后确认采集上下文。"""
        if self._current_exam is None:
            raise ValueError("尚未选择或创建检查，无法确认采集上下文")
        self._current_exam.validate()
        self._current_exam.confirmed = True
        self._current_exam.confirmed_at = now_iso()
        self._notify()
        return self._current_exam

    def clear(self) -> None:
        """清空当前内存上下文。"""
        self._current_exam = None
        self._notify()

    def require_confirmed_exam(self) -> EndoscopicExam:
        """任务二采集入口前置校验：未选择或未确认上下文则阻止采集。"""
        if self._current_exam is None:
            raise RuntimeError("请先选择或创建检查")
        if not self._current_exam.confirmed:
            raise RuntimeError("请先核对并确认当前患者与检查上下文后再开始采集")
        self._current_exam.validate()
        return self._current_exam
