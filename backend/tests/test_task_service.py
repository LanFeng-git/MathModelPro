"""测试 TaskService — 任务生命周期、状态落库与事件订阅清理。"""

import asyncio
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.application.task import TaskService
from app.application.task_runtime import TaskExecutionRegistry
from app.core.engine.hil import HILAbortedError
from app.domain import DomainEvent, EventType, Task, TaskStatus
from app.errors import TaskInvalidStateError, TaskPrerequisiteError, TaskVersionNotFoundError
from app.infrastructure.events import EventBus
from app.infrastructure.repository import TaskRepository
from app.models.database import Base


class RecordingPipeline:
    """可控流水线：可阻塞在 gate 上，便于测试暂停/取消/恢复。"""

    def __init__(
        self,
        gate: asyncio.Event | None = None,
        result: dict[str, Any] | None = None,
        error: Exception | None = None,
    ):
        self.gate = gate
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.result = result or {
            "paper_content": "# 论文",
            "code": "print(1)",
            "figures": ["fig.png"],
            "quality_report": {
                "status": "passed",
                "mode": "full",
                "overall_score": 95.0,
                "retries": 0,
                "stages": [],
            },
        }
        self.tasks: list[Task] = []
        self.error = error

    async def run(self, task: Task) -> dict[str, Any]:
        self.tasks.append(task)
        self.started.set()
        if self.gate is not None:
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def bus():
    return EventBus()


@pytest.fixture
def runtime():
    return TaskExecutionRegistry()


@pytest.fixture
def pipelines():
    return []


@pytest.fixture
def service(db_session, bus, runtime, pipelines):
    def factory():
        return pipelines.pop(0)

    return TaskService(
        TaskRepository(db=db_session),
        events=bus,
        runtime=runtime,
        pipeline_factory=factory,
    )


async def wait_until(predicate, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


async def wait_status(service, task_id, expected):
    await wait_until(lambda: service.repo.get(task_id).status == expected)


async def wait_no_runtime_handle(service, task_id):
    await wait_until(lambda: service.runtime.get(task_id) is None)


@pytest.mark.asyncio
async def test_start_runs_pipeline_and_persists_result(service, pipelines, bus):
    pipelines.append(RecordingPipeline())
    task = service.create(name="测试任务")

    await service.start(task.id)
    await wait_status(service, task.id, TaskStatus.COMPLETED)
    await wait_no_runtime_handle(service, task.id)

    saved = service.repo.get(task.id)
    assert saved.paper_content == "# 论文"
    assert saved.code == "print(1)"
    assert saved.figures == ["fig.png"]
    assert saved.quality_report["status"] == "passed"
    assert saved.agent_status["coordinator"] == "completed"
    assert saved.agent_status["modeler"] == "completed"
    assert saved.agent_status["coder"] == "completed"
    assert saved.agent_status["writer"] == "completed"
    assert len(saved.versions) == 1
    assert saved.versions[0]["trigger"] == "start"
    assert saved.versions[0]["paper_content"] == "# 论文"
    assert saved.versions[0]["quality_report"]["status"] == "passed"
    assert saved.started_at is not None
    assert saved.completed_at is not None
    assert await bus.subscriber_count(f"task:{task.id}:progress") == 0
    assert await bus.subscriber_count(f"task:{task.id}:messages") == 0


@pytest.mark.asyncio
async def test_start_rejects_non_pending_task(service):
    task = service.create(name="已完成任务")
    service.repo.update_status(task.id, TaskStatus.COMPLETED)

    with pytest.raises(TaskInvalidStateError):
        await service.start(task.id)


@pytest.mark.asyncio
async def test_start_rejects_active_runtime(service, pipelines):
    gate = asyncio.Event()
    pipelines.append(RecordingPipeline(gate=gate))
    task = service.create(name="运行中")
    await service.start(task.id)
    await wait_until(lambda: service.runtime.is_active(task.id))

    with pytest.raises(TaskInvalidStateError):
        await service.start(task.id)

    await service.cancel(task.id)
    await wait_no_runtime_handle(service, task.id)


@pytest.mark.asyncio
async def test_start_clears_previous_quality_report(service, pipelines):
    gate = asyncio.Event()
    pipelines.append(RecordingPipeline(gate=gate))
    task = service.create(name="清空旧报告")
    service.repo.save_quality_report(task.id, {"status": "stale", "overall_score": 1})
    service.repo.save_token_usage(task.id, {"total": 123})
    service.repo.save_literature(task.id, [{"title": "旧文献"}])

    await service.start(task.id)
    await wait_until(lambda: service.runtime.is_active(task.id))

    assert service.repo.get(task.id).quality_report == {}
    assert service.repo.get(task.id).token_usage == {}
    assert service.repo.get(task.id).literature == []
    await service.cancel(task.id)
    await wait_no_runtime_handle(service, task.id)


@pytest.mark.asyncio
async def test_checkpoint_event_is_persisted(service, bus):
    task = service.create(name="断点事件")
    handlers = await service._subscribe(task.id)
    checkpoint = {
        "completed_stages": ["analysis"],
        "artifacts": {"analysis": {"problem_summary": "摘要"}},
        "quality_records": [],
    }
    try:
        await bus.publish(
            f"task:{task.id}:messages",
            DomainEvent(
                type=EventType.CHECKPOINT,
                task_id=task.id,
                data={"checkpoint": checkpoint},
            ),
        )
    finally:
        await service._unsubscribe(handlers)
    assert service.repo.get(task.id).checkpoint == checkpoint


@pytest.mark.asyncio
async def test_literature_event_is_persisted(service, bus):
    task = service.create(name="文献事件")
    handlers = await service._subscribe(task.id)
    papers = [{"title": "Evidence Paper", "authors": ["Alice"], "year": 2024}]
    try:
        await bus.publish(
            f"task:{task.id}:messages",
            DomainEvent(
                type=EventType.LITERATURE,
                task_id=task.id,
                data={"papers": papers},
            ),
        )
    finally:
        await service._unsubscribe(handlers)
    assert service.repo.get(task.id).literature == papers


@pytest.mark.asyncio
async def test_resume_preserves_checkpoint_and_quality_report(service, pipelines):
    task = service.create(name="断点恢复")
    checkpoint = {
        "completed_stages": ["analysis"],
        "artifacts": {"analysis": {"problem_summary": "摘要"}},
        "quality_records": [],
    }
    service.repo.save_checkpoint(task.id, checkpoint)
    service.repo.save_quality_report(task.id, {"status": "passed", "overall_score": 100})
    service.repo.update_status(task.id, TaskStatus.PAUSED)
    pipelines.append(RecordingPipeline(gate=asyncio.Event()))

    await service.resume(task.id)
    await wait_until(lambda: service.runtime.is_active(task.id))

    current = service.repo.get(task.id)
    assert current.checkpoint == checkpoint
    assert current.quality_report["overall_score"] == 100
    await service.cancel(task.id)
    await wait_no_runtime_handle(service, task.id)


@pytest.mark.asyncio
async def test_retry_clears_checkpoint(service, pipelines):
    task = service.create(name="重试清空断点")
    service.repo.save_checkpoint(
        task.id, {"completed_stages": ["analysis"], "artifacts": {}, "quality_records": []}
    )
    service.repo.save_quality_report(task.id, {"status": "stale", "overall_score": 1})
    service.repo.save_token_usage(task.id, {"total": 99})
    service.repo.update_status(task.id, TaskStatus.COMPLETED)
    pipelines.append(
        RecordingPipeline(result={"paper_content": "新论文", "code": "", "figures": []})
    )

    await service.retry(task.id)
    await wait_status(service, task.id, TaskStatus.COMPLETED)
    await wait_no_runtime_handle(service, task.id)

    saved = service.repo.get(task.id)
    assert saved.checkpoint == {}
    assert saved.quality_report == {}
    assert saved.token_usage == {}
    assert saved.paper_content == "新论文"


def _completed_checkpoint() -> dict:
    return {
        "completed_stages": ["analysis", "modeling", "coding", "paper"],
        "artifacts": {
            "analysis": {"problem_summary": "摘要"},
            "modeling": {"model_name": "模型"},
            "coding": {"code": "print(1)", "execution_result": {"success": True}},
            "paper": {"paper_content": "旧论文"},
        },
        "quality_records": [
            {"phase": "analysis", "score": 100, "passed": True},
            {"phase": "modeling", "score": 100, "passed": True},
            {"phase": "coding", "score": 100, "passed": True},
            {"phase": "paper", "score": 70, "passed": True},
            {"phase": "formula_consistency", "score": 80, "passed": True},
        ],
        "token_usage": {"coordinator": 10, "total": 10},
    }


@pytest.mark.asyncio
async def test_regenerate_from_paper_keeps_prefix(service, pipelines):
    task = service.create(name="只重跑论文")
    service.repo.save_checkpoint(task.id, _completed_checkpoint())
    service.repo.update_status(task.id, TaskStatus.COMPLETED)
    pipe = RecordingPipeline(
        result={"paper_content": "重跑后的论文", "code": "print(1)", "figures": []}
    )
    pipelines.append(pipe)

    await service.regenerate_from(task.id, "paper", "请加强灵敏度分析")
    await wait_status(service, task.id, TaskStatus.COMPLETED)
    await wait_no_runtime_handle(service, task.id)

    sent = pipe.tasks[0].checkpoint
    assert sent["completed_stages"] == ["analysis", "modeling", "coding"]
    assert set(sent["artifacts"]) == {"analysis", "modeling", "coding"}
    assert "paper" not in sent["artifacts"]
    assert sent["feedback"] == {"paper": "请加强灵敏度分析"}
    assert sent["token_usage"] == {"coordinator": 10, "total": 10}
    assert [r["phase"] for r in sent["quality_records"]] == [
        "analysis",
        "modeling",
        "coding",
    ]
    assert service.repo.get(task.id).paper_content == "重跑后的论文"


@pytest.mark.asyncio
async def test_restore_version_snapshot(service, pipelines):
    task = service.create(name="版本回滚")
    pipelines.append(
        RecordingPipeline(result={"paper_content": "版本一", "code": "code1", "figures": []})
    )
    await service.start(task.id)
    await wait_status(service, task.id, TaskStatus.COMPLETED)
    await wait_no_runtime_handle(service, task.id)

    pipelines.append(
        RecordingPipeline(
            result={
                "paper_content": "版本二",
                "code": "code2",
                "figures": ["fig.png"],
                "quality_report": {"status": "passed", "overall_score": 88},
            }
        )
    )
    await service.retry(task.id)
    await wait_status(service, task.id, TaskStatus.COMPLETED)
    await wait_no_runtime_handle(service, task.id)

    saved = service.repo.get(task.id)
    assert [item["paper_content"] for item in saved.versions] == ["版本一", "版本二"]
    assert [item["trigger"] for item in saved.versions] == ["start", "retry"]
    first_id = saved.versions[0]["id"]

    await service.restore_version(task.id, first_id)
    restored = service.repo.get(task.id)
    assert restored.paper_content == "版本一"
    assert restored.code == "code1"
    assert restored.figures == []
    assert restored.quality_report == {}
    assert len(restored.versions) == 3
    assert restored.versions[-1]["trigger"] == f"restore:{first_id}"

    with pytest.raises(TaskVersionNotFoundError):
        await service.restore_version(task.id, "missing")


@pytest.mark.asyncio
async def test_regenerate_requires_prerequisites(service):
    task = service.create(name="缺少前置产物")
    service.repo.save_checkpoint(
        task.id,
        {
            "completed_stages": ["analysis"],
            "artifacts": {"analysis": {"problem_summary": "摘要"}},
            "quality_records": [],
        },
    )
    service.repo.update_status(task.id, TaskStatus.COMPLETED)

    with pytest.raises(TaskPrerequisiteError):
        await service.regenerate_from(task.id, "paper")
    with pytest.raises(TaskPrerequisiteError):
        await service.regenerate_from(task.id, "unknown")


@pytest.mark.asyncio
async def test_regenerate_rejected_while_running(service, pipelines):
    pipelines.append(RecordingPipeline(gate=asyncio.Event()))
    task = service.create(name="运行中不可重跑")
    await service.start(task.id)
    await wait_until(lambda: service.runtime.is_active(task.id))

    with pytest.raises(TaskInvalidStateError):
        await service.regenerate_from(task.id, "paper")

    await service.cancel(task.id)
    await wait_no_runtime_handle(service, task.id)


@pytest.mark.asyncio
async def test_resume_failed_task_with_checkpoint(service, pipelines):
    task = service.create(name="失败续跑")
    service.repo.save_checkpoint(
        task.id,
        {
            "completed_stages": ["analysis", "modeling"],
            "artifacts": {"analysis": {"problem_summary": "摘要"}},
            "quality_records": [],
        },
    )
    service.repo.update_status(task.id, TaskStatus.FAILED)
    pipelines.append(
        RecordingPipeline(result={"paper_content": "从断点恢复", "code": "", "figures": []})
    )

    await service.resume(task.id)
    await wait_status(service, task.id, TaskStatus.COMPLETED)
    await wait_no_runtime_handle(service, task.id)

    assert service.repo.get(task.id).paper_content == "从断点恢复"


@pytest.mark.asyncio
async def test_resume_failed_without_checkpoint_rejected(service):
    task = service.create(name="失败无断点")
    service.repo.update_status(task.id, TaskStatus.FAILED)

    with pytest.raises(TaskInvalidStateError):
        await service.resume(task.id)


@pytest.mark.asyncio
async def test_event_handlers_persist_status_progress_and_agent(service, bus):
    task = service.create(name="事件")
    service.repo.update_status(task.id, TaskStatus.RUNNING)
    handlers = await service._subscribe(task.id)
    try:
        await bus.emit_progress(task.id, "analysis", 50)
        await bus.emit_progress(task.id, "coding", 25)
        await bus.emit_log(task.id, "coordinator", "分析完成")
        await bus.publish(
            f"task:{task.id}:messages",
            DomainEvent(
                type=EventType.STATUS_CHANGE,
                task_id=task.id,
                data={"status": TaskStatus.PAUSED.value},
            ),
        )
        await bus.publish(
            f"task:{task.id}:messages",
            DomainEvent(
                type=EventType.STATUS_CHANGE,
                task_id=task.id,
                data={"status": "not-a-status"},
            ),
        )

        current = service.repo.get(task.id)
        assert current.progress.analysis == 50
        assert current.progress.coding == 25
        assert current.status == TaskStatus.PAUSED
        assert current.agent_status["coordinator"] == "running"
        assert "" not in current.agent_status
    finally:
        await service._unsubscribe(handlers)

    assert await bus.subscriber_count(f"task:{task.id}:progress") == 0
    assert await bus.subscriber_count(f"task:{task.id}:messages") == 0


def test_create_normalizes_hil_stages(service):
    task = service.create(
        name="HIL 阶段",
        hil_enabled=True,
        hil_stages=["paper", "analysis", "bogus"],
    )
    assert task.hil_stages == ["analysis", "paper"]
    assert service.repo.get(task.id).hil_stages == ["analysis", "paper"]


@pytest.mark.asyncio
async def test_pause_cancels_background_task_and_unsubscribes(service, pipelines, bus):
    gate = asyncio.Event()
    pipe = RecordingPipeline(gate=gate)
    pipelines.append(pipe)
    task = service.create(name="暂停测试")
    await service.start(task.id)
    await pipe.started.wait()

    await service.pause(task.id)
    await asyncio.wait_for(pipe.cancelled.wait(), 1)
    await wait_no_runtime_handle(service, task.id)

    assert service.repo.get(task.id).status == TaskStatus.PAUSED
    assert await bus.subscriber_count(f"task:{task.id}:progress") == 0
    assert await bus.subscriber_count(f"task:{task.id}:messages") == 0


@pytest.mark.asyncio
async def test_resume_restarts_pipeline(service, pipelines):
    gate = asyncio.Event()
    first = RecordingPipeline(gate=gate)
    pipelines.append(first)
    task = service.create(name="恢复测试")
    await service.start(task.id)
    await first.started.wait()
    await service.pause(task.id)
    await asyncio.wait_for(first.cancelled.wait(), 1)
    await wait_no_runtime_handle(service, task.id)

    second = RecordingPipeline(result={"paper_content": "# 重新生成", "code": "", "figures": []})
    pipelines.append(second)
    await service.resume(task.id)
    await wait_status(service, task.id, TaskStatus.COMPLETED)
    await wait_no_runtime_handle(service, task.id)

    assert second.started.is_set()
    assert service.repo.get(task.id).paper_content == "# 重新生成"


@pytest.mark.asyncio
async def test_cancel_running_and_pending_tasks(service, pipelines, bus):
    gate = asyncio.Event()
    pipe = RecordingPipeline(gate=gate)
    pipelines.append(pipe)
    running = service.create(name="取消运行中")
    await service.start(running.id)
    await pipe.started.wait()
    await service.cancel(running.id)
    await asyncio.wait_for(pipe.cancelled.wait(), 1)
    await wait_no_runtime_handle(service, running.id)
    assert service.repo.get(running.id).status == TaskStatus.CANCELLED
    assert await bus.subscriber_count(f"task:{running.id}:progress") == 0

    pending = service.create(name="取消待启动")
    await service.cancel(pending.id)
    assert service.repo.get(pending.id).status == TaskStatus.CANCELLED

    with pytest.raises(TaskInvalidStateError):
        await service.start(pending.id)


@pytest.mark.asyncio
async def test_cancel_immediately_after_start_cleans_up(service, pipelines, bus):
    """协程在首次调度前被取消时，也必须退订事件并移除运行时句柄"""
    pipelines.append(RecordingPipeline(gate=asyncio.Event()))
    task = service.create(name="启动即取消")
    await service.start(task.id)
    await service.cancel(task.id)

    await wait_no_runtime_handle(service, task.id)
    assert service.repo.get(task.id).status == TaskStatus.CANCELLED
    assert await bus.subscriber_count(f"task:{task.id}:progress") == 0
    assert await bus.subscriber_count(f"task:{task.id}:messages") == 0


@pytest.mark.asyncio
async def test_retry_restarts_failed_task_and_cleans_subscriptions(service, pipelines, bus):
    pipelines.append(RecordingPipeline(error=RuntimeError("boom")))
    task = service.create(name="重试测试")
    await service.start(task.id)
    await wait_status(service, task.id, TaskStatus.FAILED)
    await wait_no_runtime_handle(service, task.id)
    assert await bus.subscriber_count(f"task:{task.id}:progress") == 0
    assert await bus.subscriber_count(f"task:{task.id}:messages") == 0

    second = RecordingPipeline(result={"paper_content": "# 重试成功", "code": "", "figures": []})
    pipelines.append(second)
    await service.retry(task.id)
    await wait_status(service, task.id, TaskStatus.COMPLETED)
    await wait_no_runtime_handle(service, task.id)

    saved = service.repo.get(task.id)
    assert saved.paper_content == "# 重试成功"
    assert saved.started_at is not None
    assert saved.completed_at is not None
    assert await bus.subscriber_count(f"task:{task.id}:progress") == 0


@pytest.mark.asyncio
async def test_retry_rejects_running_task(service, pipelines):
    gate = asyncio.Event()
    pipelines.append(RecordingPipeline(gate=gate))
    task = service.create(name="重试运行中")
    await service.start(task.id)
    await wait_until(lambda: service.runtime.is_active(task.id))

    with pytest.raises(TaskInvalidStateError):
        await service.retry(task.id)

    await service.cancel(task.id)
    await wait_no_runtime_handle(service, task.id)


@pytest.mark.asyncio
async def test_start_factory_failure_marks_failed_and_unsubscribes(service, bus):
    task = service.create(name="工厂失败")  # pipelines 为空，pop(0) 抛 IndexError
    with pytest.raises(IndexError):
        await service.start(task.id)

    assert service.repo.get(task.id).status == TaskStatus.FAILED
    assert await bus.subscriber_count(f"task:{task.id}:progress") == 0
    assert await bus.subscriber_count(f"task:{task.id}:messages") == 0


@pytest.mark.asyncio
async def test_failed_task_marks_running_agents_error(service, pipelines):
    pipelines.append(RecordingPipeline(error=RuntimeError("boom")))
    task = service.create(name="状态收尾失败")
    service.repo.update_agent_status(task.id, "modeler", "running")

    await service.start(task.id)
    await wait_status(service, task.id, TaskStatus.FAILED)
    await wait_no_runtime_handle(service, task.id)

    saved = service.repo.get(task.id)
    assert saved.agent_status["modeler"] == "error"
    assert saved.agent_status["system"] == "error"
    assert saved.agent_status["coordinator"] == "idle"


@pytest.mark.asyncio
async def test_hil_abort_marks_task_cancelled(service, pipelines, bus):
    pipelines.append(RecordingPipeline(error=HILAbortedError("paper")))
    task = service.create(name="用户中止", hil_enabled=True)

    await service.start(task.id)
    await wait_status(service, task.id, TaskStatus.CANCELLED)
    await wait_no_runtime_handle(service, task.id)

    assert service.repo.get(task.id).status == TaskStatus.CANCELLED
    assert await bus.subscriber_count(f"task:{task.id}:progress") == 0
    assert await bus.subscriber_count(f"task:{task.id}:messages") == 0


@pytest.mark.asyncio
async def test_delete_cancels_running_pipeline(service, pipelines):
    gate = asyncio.Event()
    pipe = RecordingPipeline(gate=gate)
    pipelines.append(pipe)
    task = service.create(name="删除运行中")
    await service.start(task.id)
    await pipe.started.wait()

    service.delete(task.id)
    await asyncio.wait_for(pipe.cancelled.wait(), 1)
    await wait_no_runtime_handle(service, task.id)

    from app.errors import TaskNotFoundError

    with pytest.raises(TaskNotFoundError):
        service.repo.get(task.id)
