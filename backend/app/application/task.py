"""TaskService — 任务生命周期管理"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import logging
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from app.application.task_runtime import TaskExecutionRegistry, get_task_runtime
from app.core.engine.hil import HILAbortedError, hil_manager
from app.domain import DomainEvent, EventType, PhaseProgress, Task, TaskStatus
from app.domain.pipeline.engine import STAGE_ORDER, PipelineEngine
from app.errors import (
    TaskInvalidStateError,
    TaskNotFoundError,
    TaskPrerequisiteError,
    TaskVersionNotFoundError,
)
from app.infrastructure.events import EventBus, EventHandler, get_event_bus
from app.infrastructure.repository import TaskRepository

logger = logging.getLogger("TaskService")

Subscription = tuple[str, EventHandler]
_PROGRESS_PHASES = ("analysis", "modeling", "coding", "paper")


class TaskService:
    """任务应用服务。组合 Repository + Pipeline + EventBus。"""

    def __init__(
        self,
        repo: TaskRepository,
        *,
        events: EventBus | None = None,
        runtime: TaskExecutionRegistry | None = None,
        pipeline_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.repo = repo
        self.events = events if events is not None else get_event_bus()
        self.runtime = runtime if runtime is not None else get_task_runtime()
        self._pipeline_factory = pipeline_factory or PipelineEngine

    # ── CRUD ───────────────────────────────────────────

    def create(
        self,
        name: str,
        problem_text: str = "",
        description: str = "",
        language: str = "python",
        template_id: str = "cumcm",
        notes: str = "",
        hil_enabled: bool = False,
        hil_stages: list[str] | None = None,
    ) -> Task:
        now = datetime.now()
        requested_stages = set(hil_stages or [])
        normalized_stages = [name for name in STAGE_ORDER if name in requested_stages]
        task = Task(
            id=uuid.uuid4().hex[:12],
            name=name,
            description=description,
            problem_text=problem_text,
            language=language,
            template_id=template_id,
            notes=notes,
            hil_enabled=hil_enabled,
            hil_stages=normalized_stages,
            status=TaskStatus.PENDING,
            created_at=now,
            updated_at=now,
        )
        return self.repo.create(task)

    def get(self, task_id: str) -> Task:
        return self.repo.get(task_id)

    def list(self, status: str | None = None, limit: int = 20, offset: int = 0) -> list[Task]:
        return self.repo.list(status=status, limit=limit, offset=offset)

    def update(
        self,
        task_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> Task:
        self.repo.get(task_id)  # 确保任务存在
        return self.repo.update(task_id, name=name, description=description)

    def delete(self, task_id: str) -> None:
        hil_manager.cancel_pending(task_id)
        self.runtime.cancel(task_id)
        self.repo.delete(task_id)

    # ── 工作流 ─────────────────────────────────────────

    async def start(self, task_id: str, trigger: str = "start") -> None:
        """启动建模流水线（后台运行）。

        Raises:
            TaskNotFoundError: 任务不存在
            TaskInvalidStateError: 任务不是 pending 状态或已有后台协程在跑
        """
        task = self.repo.get(task_id)
        if task.status != TaskStatus.PENDING or self.runtime.is_active(task_id):
            raise TaskInvalidStateError(task_id, task.status.value, TaskStatus.PENDING.value)

        self.repo.update_status(task_id, TaskStatus.RUNNING)
        checkpoint = task.checkpoint or {}
        if not checkpoint.get("completed_stages"):
            # 全新运行才清空旧质量报告；断点续跑结束后会用合并报告覆盖
            self.repo.save_quality_report(task_id, {})
            self.repo.save_token_usage(task_id, {})
            self.repo.save_literature(task_id, [])
            # 内存中的 task 也要清空，避免引擎复用上一次运行的文献/用量
            task.quality_report = {}
            task.token_usage = {}
            task.literature = []
        handlers = await self._subscribe(task_id)
        background: asyncio.Task[None] | None = None
        try:
            engine = self._pipeline_factory()
            background = asyncio.create_task(
                self._run_pipeline(task_id, engine, task, trigger),
                name=f"pipeline:{task_id}",
            )
            self.runtime.register(task_id, background)
            background.add_done_callback(
                lambda finished, tid=task_id, hs=handlers: self._schedule_cleanup(
                    tid, finished, hs
                )
            )
        except Exception:
            if background is not None:
                background.cancel()
            await self._unsubscribe(handlers)
            with contextlib.suppress(TaskNotFoundError):
                self.repo.update_status(task_id, TaskStatus.FAILED)
            await self.events.emit_status(task_id, TaskStatus.FAILED.value)
            raise

    async def _run_pipeline(
        self,
        task_id: str,
        engine: Any,
        task: Task,
        trigger: str = "start",
    ) -> None:
        """后台执行流水线并落库结果；自身不向外抛出异常。"""
        try:
            result = await engine.run(task)
            self.repo.save_quality_report(task_id, result.get("quality_report") or {})
            self.repo.save_token_usage(task_id, result.get("token_usage") or {})
            self.repo.save_result(
                task_id,
                paper_content=result.get("paper_content"),
                code=result.get("code"),
                figures=result.get("figures"),
            )
            self._snapshot_version(task_id, trigger)
            self._finish_agent_statuses(task_id, "completed")
            await self.events.emit_status(task_id, TaskStatus.COMPLETED.value)
        except asyncio.CancelledError:
            # 暂停/取消由调用方写入目标状态，这里只负责清理，不覆盖状态
            logger.info("任务 %s 的后台执行已被取消", task_id)
        except HILAbortedError as exc:
            logger.info("任务 %s 被用户中止: %s", task_id, exc)
            with contextlib.suppress(TaskNotFoundError):
                self.repo.update_status(task_id, TaskStatus.CANCELLED)
            self._finish_agent_statuses(task_id, "error")
            await self.events.emit_status(task_id, TaskStatus.CANCELLED.value)
        except Exception as exc:
            logger.exception("任务 %s 执行失败: %s", task_id, exc)
            with contextlib.suppress(TaskNotFoundError):
                self.repo.update_status(task_id, TaskStatus.FAILED)
            self._finish_agent_statuses(task_id, "error")
            await self.events.emit_status(task_id, TaskStatus.FAILED.value)

    def _finish_agent_statuses(self, task_id: str, final_status: str) -> None:
        """任务进入终态后收尾 Agent 状态，避免界面永久显示 running。"""
        try:
            current = self.repo.get(task_id).agent_status or {}
        except TaskNotFoundError:
            return
        for name in ("coordinator", "modeler", "coder", "writer"):
            if final_status != "completed" and current.get(name) != "running":
                continue
            try:
                self.repo.update_agent_status(task_id, name, final_status)
            except TaskNotFoundError:
                return
        with contextlib.suppress(TaskNotFoundError):
            self.repo.update_agent_status(task_id, "system", final_status)

    def _schedule_cleanup(
        self,
        task_id: str,
        finished: asyncio.Task[None],
        handlers: list[Subscription],
    ) -> None:
        """后台协程结束（含启动前即被取消）后，统一退订并移除句柄。"""
        cleanup = asyncio.create_task(
            self._finalize_background(task_id, finished, handlers),
            name=f"pipeline-cleanup:{task_id}",
        )
        self.runtime.track_cleanup(cleanup)

    async def _finalize_background(
        self,
        task_id: str,
        finished: asyncio.Task[None],
        handlers: list[Subscription],
    ) -> None:
        try:
            await self._unsubscribe(handlers)
        except Exception as exc:
            logger.exception("任务 %s 退订事件失败: %s", task_id, exc)
        finally:
            self.runtime.discard(task_id, finished)

    async def cancel(self, task_id: str) -> None:
        """取消任务：终止后台协程并把状态置为 cancelled。"""
        task = self.repo.get(task_id)
        if task.status not in (TaskStatus.RUNNING, TaskStatus.PENDING, TaskStatus.WAITING):
            raise TaskInvalidStateError(task_id, task.status.value, "running/pending/waiting")
        hil_manager.cancel_pending(task_id)
        self.runtime.cancel(task_id)
        self.repo.update_status(task_id, TaskStatus.CANCELLED)
        await self.events.emit_status(task_id, TaskStatus.CANCELLED.value)

    async def pause(self, task_id: str) -> None:
        """暂停任务：终止后台协程并保留 paused 状态。"""
        task = self.repo.get(task_id)
        if task.status not in (TaskStatus.RUNNING, TaskStatus.WAITING):
            raise TaskInvalidStateError(task_id, task.status.value, "running/waiting")
        hil_manager.cancel_pending(task_id)
        self.runtime.cancel(task_id)
        self.repo.update_status(task_id, TaskStatus.PAUSED)
        await self.events.emit_status(task_id, TaskStatus.PAUSED.value)

    async def resume(self, task_id: str) -> None:
        """恢复暂停/失败但已有断点的任务：重置为 pending 后继续流水线。"""
        task = self.repo.get(task_id)
        has_checkpoint = bool((task.checkpoint or {}).get("completed_stages"))
        can_resume = task.status == TaskStatus.PAUSED or (
            task.status == TaskStatus.FAILED and has_checkpoint
        )
        if not can_resume:
            raise TaskInvalidStateError(task_id, task.status.value, TaskStatus.PAUSED.value)
        self.repo.update_status(task_id, TaskStatus.PENDING)
        await self.start(task_id, trigger="resume")

    async def retry(self, task_id: str) -> None:
        """重试终态任务：清空进度后重新启动流水线。"""
        task = self.repo.get(task_id)
        if task.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.COMPLETED):
            raise TaskInvalidStateError(task_id, task.status.value, "failed/cancelled/completed")
        if self.runtime.is_active(task_id):
            raise TaskInvalidStateError(
                task_id, TaskStatus.RUNNING.value, "failed/cancelled/completed"
            )
        self.repo.update_status(task_id, TaskStatus.PENDING)
        self.repo.update_progress(task_id, PhaseProgress())
        self.repo.save_checkpoint(task_id, {})
        self.repo.save_token_usage(task_id, {})
        await self.start(task_id, trigger="retry")

    async def regenerate_from(
        self, task_id: str, stage: str, feedback: str = ""
    ) -> None:
        """保留前置阶段产物，从指定阶段开始重跑（含其后的所有阶段）。

        Args:
            task_id: 任务 ID
            stage: analysis / modeling / coding / paper
            feedback: 可选的修改意见，仅作用于该阶段首次生成

        Raises:
            TaskNotFoundError: 任务不存在
            TaskPrerequisiteError: 阶段名非法或缺少前置阶段产物
            TaskInvalidStateError: 任务仍在运行/等待中
        """
        if stage not in STAGE_ORDER:
            raise TaskPrerequisiteError(task_id, f"未知阶段: {stage!r}")
        task = self.repo.get(task_id)
        if task.status in (TaskStatus.RUNNING, TaskStatus.WAITING, TaskStatus.PENDING):
            raise TaskInvalidStateError(
                task_id, task.status.value, "completed/failed/cancelled/paused"
            )
        if self.runtime.is_active(task_id):
            raise TaskInvalidStateError(
                task_id, TaskStatus.RUNNING.value, "completed/failed/cancelled/paused"
            )

        checkpoint = task.checkpoint or {}
        completed = list(checkpoint.get("completed_stages") or [])
        artifacts = dict(checkpoint.get("artifacts") or {})
        prereq = list(STAGE_ORDER[: STAGE_ORDER.index(stage)])
        missing = [
            name
            for name in prereq
            if name not in completed or not isinstance(artifacts.get(name), dict)
        ]
        if missing:
            raise TaskPrerequisiteError(
                task_id,
                f"重跑阶段 {stage} 需要先完成: {', '.join(missing)}",
            )

        new_checkpoint: dict[str, Any] = {
            "completed_stages": prereq,
            "artifacts": {name: artifacts[name] for name in prereq},
            "quality_records": [
                record
                for record in (checkpoint.get("quality_records") or [])
                if isinstance(record, dict) and record.get("phase") in prereq
            ],
            "token_usage": dict(checkpoint.get("token_usage") or {}) if prereq else {},
        }
        cleaned_feedback = (feedback or "").strip()
        if cleaned_feedback:
            new_checkpoint["feedback"] = {stage: cleaned_feedback[:2000]}

        self.repo.save_checkpoint(task_id, new_checkpoint)
        self.repo.save_quality_report(task_id, {})
        self.repo.update_status(task_id, TaskStatus.PENDING)
        await self.start(task_id, trigger=f"regenerate:{stage}")

    @staticmethod
    def _build_snapshot(task: Task, trigger: str) -> dict[str, Any]:
        return {
            "id": uuid.uuid4().hex[:8],
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "trigger": trigger,
            "paper_content": task.paper_content,
            "code": task.code,
            "figures": list(task.figures or []),
            "quality_report": copy.deepcopy(task.quality_report or {}),
            "token_usage": dict(task.token_usage or {}),
            "checkpoint": copy.deepcopy(task.checkpoint or {}),
            "literature": copy.deepcopy(task.literature or []),
        }

    def _snapshot_version(self, task_id: str, trigger: str) -> None:
        """任务成功落库后保存一份版本快照；失败只记录日志，不影响任务完成。"""
        try:
            current = self.repo.get(task_id)
            self.repo.append_version(task_id, self._build_snapshot(current, trigger))
        except Exception as exc:
            logger.warning("保存任务版本快照失败 [%s]: %s", task_id, exc)

    async def restore_version(self, task_id: str, version_id: str) -> None:
        """将任务结果还原到指定历史版本，并追加一条 restore 快照。"""
        task = self.repo.get(task_id)
        if task.status in (TaskStatus.RUNNING, TaskStatus.WAITING, TaskStatus.PENDING):
            raise TaskInvalidStateError(
                task_id, task.status.value, "completed/failed/cancelled/paused"
            )
        if self.runtime.is_active(task_id):
            raise TaskInvalidStateError(
                task_id, TaskStatus.RUNNING.value, "completed/failed/cancelled/paused"
            )
        snapshot = next(
            (item for item in (task.versions or []) if item.get("id") == version_id),
            None,
        )
        if snapshot is None:
            raise TaskVersionNotFoundError(task_id, version_id)

        self.repo.apply_version(task_id, snapshot)
        restored = self.repo.get(task_id)
        self.repo.append_version(
            task_id, self._build_snapshot(restored, f"restore:{version_id}")
        )
        await self.events.emit_status(task_id, TaskStatus.COMPLETED.value)

    # ── EventBus 订阅 ──────────────────────────────────

    async def _subscribe(self, task_id: str) -> list[Subscription]:
        """订阅任务进度/消息事件，返回用于退订的句柄列表。"""
        progress_channel = f"task:{task_id}:progress"
        messages_channel = f"task:{task_id}:messages"

        async def on_progress(event: DomainEvent) -> None:
            data = event.data
            phase = data.get("phase", "")
            if phase not in _PROGRESS_PHASES:
                return
            try:
                current = self.repo.get(task_id).progress
                values = {name: getattr(current, name) for name in _PROGRESS_PHASES}
                values[phase] = data.get("value", 0)
                self.repo.update_progress(task_id, PhaseProgress(**values))
            except TaskNotFoundError:
                logger.warning("任务 %s 不存在，忽略进度事件", task_id)

        async def on_message(event: DomainEvent) -> None:
            if event.type == EventType.STATUS_CHANGE:
                await self._persist_status_event(task_id, event)
                return
            if event.type == EventType.CHECKPOINT:
                await self._persist_checkpoint_event(task_id, event)
                return
            if event.type == EventType.LITERATURE:
                await self._persist_literature_event(task_id, event)
                return
            agent = event.data.get("agent", "")
            if not agent:
                return
            try:
                self.repo.update_agent_status(task_id, agent, "running")
            except TaskNotFoundError:
                logger.warning("任务 %s 不存在，忽略消息事件", task_id)

        await self.events.subscribe(progress_channel, on_progress)
        await self.events.subscribe(messages_channel, on_message)
        return [(progress_channel, on_progress), (messages_channel, on_message)]

    async def _persist_status_event(self, task_id: str, event: DomainEvent) -> None:
        raw_status = event.data.get("status")
        try:
            status = TaskStatus(raw_status)
        except (ValueError, TypeError):
            logger.warning("任务 %s 收到无效状态事件: %r", task_id, raw_status)
            return
        try:
            self.repo.update_status(task_id, status)
        except TaskNotFoundError:
            logger.warning("任务 %s 不存在，忽略状态事件", task_id)

    async def _persist_checkpoint_event(self, task_id: str, event: DomainEvent) -> None:
        checkpoint = event.data.get("checkpoint")
        if not isinstance(checkpoint, dict):
            logger.warning("任务 %s 收到无效 checkpoint 事件", task_id)
            return
        try:
            self.repo.save_checkpoint(task_id, checkpoint)
        except TaskNotFoundError:
            logger.warning("任务 %s 不存在，忽略 checkpoint 事件", task_id)

    async def _persist_literature_event(self, task_id: str, event: DomainEvent) -> None:
        papers = event.data.get("papers")
        if not isinstance(papers, list):
            logger.warning("任务 %s 收到无效的文献事件", task_id)
            return
        try:
            self.repo.save_literature(task_id, papers)
        except TaskNotFoundError:
            logger.warning("任务 %s 不存在，忽略文献事件", task_id)

    async def _unsubscribe(self, handlers: list[Subscription]) -> None:
        for channel, handler in handlers:
            await self.events.unsubscribe(channel, handler)
