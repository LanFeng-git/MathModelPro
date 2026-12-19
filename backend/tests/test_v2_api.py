"""V2 路由集成测试 — 验证暂停/恢复/重试的接口语义与文件安全拦截。"""

import asyncio
import io
import zipfile

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import preview_v2, tasks_v2
from app.api.deps import get_task_repo, get_task_service
from app.application.task import TaskService
from app.application.task_runtime import TaskExecutionRegistry
from app.domain import TaskStatus
from app.infrastructure.events import EventBus
from app.infrastructure.repository import TaskRepository
from app.models.database import Base


class ControlledPipeline:
    def __init__(self, gate: asyncio.Event | None = None, paper: str = "# 论文"):
        self.gate = gate
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.paper = paper

    async def run(self, task):
        self.started.set()
        if self.gate is not None:
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        return {"paper_content": self.paper, "code": "", "figures": []}


async def wait_until(predicate, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


@pytest.fixture
def env(tmp_path):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    pipelines = []
    runtime = TaskExecutionRegistry()
    service = TaskService(
        TaskRepository(db=session),
        events=EventBus(),
        runtime=runtime,
        pipeline_factory=lambda: pipelines.pop(0),
    )
    app = FastAPI()
    app.include_router(tasks_v2.router, prefix="/api/v2")
    app.include_router(preview_v2.router, prefix="/api/v2")
    app.dependency_overrides[get_task_service] = lambda: service
    app.dependency_overrides[get_task_repo] = lambda: service.repo
    try:
        yield app, service, pipelines
    finally:
        session.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_pause_resume_retry_endpoints(env):
    app, service, pipelines = env
    gate = asyncio.Event()
    first = ControlledPipeline(gate=gate, paper="# 第一次")
    pipelines.append(first)
    task = service.create(name="接口生命周期")
    service.repo.update_status(task.id, TaskStatus.PENDING)
    await service.start(task.id)
    await first.started.wait()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        pause_resp = await client.post(f"/api/v2/tasks/{task.id}/pause")
        assert pause_resp.status_code == 200
        assert pause_resp.json()["status"] == "paused"
        await asyncio.wait_for(first.cancelled.wait(), 1)
        await wait_until(lambda: service.runtime.get(task.id) is None)
        assert service.repo.get(task.id).status == TaskStatus.PAUSED

        second = ControlledPipeline(paper="# 恢复后")
        pipelines.append(second)
        resume_resp = await client.post(f"/api/v2/tasks/{task.id}/resume")
        assert resume_resp.status_code == 200
        await wait_until(lambda: service.repo.get(task.id).status == TaskStatus.COMPLETED)
        await wait_until(lambda: service.runtime.get(task.id) is None)
        assert second.started.is_set()
        assert service.repo.get(task.id).paper_content == "# 恢复后"

        third = ControlledPipeline(paper="# 重试后")
        pipelines.append(third)
        retry_resp = await client.post(f"/api/v2/tasks/{task.id}/retry")
        assert retry_resp.status_code == 200
        await wait_until(lambda: service.repo.get(task.id).status == TaskStatus.COMPLETED)
        await wait_until(lambda: service.runtime.get(task.id) is None)
        assert third.started.is_set()
        assert service.repo.get(task.id).paper_content == "# 重试后"


@pytest.mark.asyncio
async def test_file_endpoints_reject_path_traversal(env):
    app, _service, _pipelines = env
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        files_resp = await client.get("/api/v2/files", params={"task_id": "../data"})
        assert files_resp.status_code == 400

        download_resp = await client.get(
            "/api/v2/download_url",
            params={"task_id": "../data", "filename": "config.json"},
        )
        assert download_resp.status_code == 400

        bad_name_resp = await client.get(
            "/api/v2/download_url",
            params={"task_id": "valid_id", "filename": "..\\config.json"},
        )
        assert bad_name_resp.status_code == 400


@pytest.mark.asyncio
async def test_task_response_and_export_include_quality_report(env):
    app, service, _pipelines = env
    task = service.create(name="质量报告接口")
    report = {
        "status": "passed",
        "mode": "full",
        "overall_score": 91.0,
        "retries": 1,
        "stages": [{"phase": "paper", "score": 91.0, "passed": True, "attempts": 0}],
    }
    service.repo.save_quality_report(task.id, report)
    checkpoint = {
        "completed_stages": ["analysis"],
        "artifacts": {"analysis": {"problem_summary": "摘要"}},
        "quality_records": [],
    }
    service.repo.save_checkpoint(task.id, checkpoint)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        detail_resp = await client.get(f"/api/v2/tasks/{task.id}")
        assert detail_resp.status_code == 200
        payload = detail_resp.json()
        assert payload["quality_report"]["overall_score"] == 91.0
        assert payload["quality_report"]["stages"][0]["phase"] == "paper"
        assert payload["checkpoint"] == checkpoint
        assert "token_usage" in payload
        assert "literature" in payload

        export_resp = await client.post(f"/api/v2/tasks/{task.id}/export")
        assert export_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(export_resp.content)) as archive:
            assert "quality_report.json" in archive.namelist()


@pytest.mark.asyncio
async def test_create_task_with_hil_enabled(env):
    app, _service, _pipelines = env
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v2/tasks",
            json={
                "name": "HIL 任务",
                "problem_text": "测试问题",
                "hil_enabled": True,
                "hil_stages": ["modeling", "paper"],
            },
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["hil_enabled"] is True
        assert payload["hil_stages"] == ["modeling", "paper"]

        detail = await client.get(f"/api/v2/tasks/{payload['id']}")
        assert detail.json()["hil_enabled"] is True
        assert detail.json()["hil_stages"] == ["modeling", "paper"]


@pytest.mark.asyncio
async def test_regenerate_stage_endpoint(env):
    app, service, pipelines = env
    task = service.create(name="阶段重跑 API")
    service.repo.save_checkpoint(
        task.id,
        {
            "completed_stages": ["analysis", "modeling", "coding", "paper"],
            "artifacts": {
                "analysis": {"problem_summary": "摘要"},
                "modeling": {"model_name": "模型"},
                "coding": {"code": "print(1)", "execution_result": {"success": True}},
                "paper": {"paper_content": "旧论文"},
            },
            "quality_records": [],
            "token_usage": {"coordinator": 10, "total": 10},
        },
    )
    service.repo.update_status(task.id, TaskStatus.COMPLETED)
    pipelines.append(ControlledPipeline(paper="# 重跑后的论文"))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            f"/api/v2/tasks/{task.id}/stages/paper/regenerate",
            json={"feedback": "加强灵敏度分析"},
        )
        assert resp.status_code == 200
        assert resp.json()["stage"] == "paper"
        await wait_until(lambda: service.repo.get(task.id).status == TaskStatus.COMPLETED)
        await wait_until(lambda: service.runtime.get(task.id) is None)
        assert service.repo.get(task.id).paper_content == "# 重跑后的论文"

        bad = await client.post(
            f"/api/v2/tasks/{task.id}/stages/bogus/regenerate", json={}
        )
        assert bad.status_code == 409


@pytest.mark.asyncio
async def test_versions_list_and_restore_endpoint(env):
    app, service, _pipelines = env
    task = service.create(name="版本 API")
    snapshot = {
        "id": "v1",
        "created_at": "2026-12-19T23:00:00",
        "trigger": "start",
        "paper_content": "旧版论文",
        "code": "print('v1')",
        "figures": ["fig1.png"],
        "quality_report": {"status": "passed", "overall_score": 88},
        "token_usage": {"total": 123},
        "checkpoint": {"completed_stages": ["analysis"]},
        "literature": [{"title": "Ref"}],
    }
    service.repo.append_version(task.id, snapshot)
    service.repo.save_result(task.id, paper_content="当前论文", code="print(2)")
    service.repo.update_status(task.id, TaskStatus.COMPLETED)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        list_resp = await client.get(f"/api/v2/tasks/{task.id}/versions")
        assert list_resp.status_code == 200
        versions = list_resp.json()["versions"]
        assert len(versions) == 1
        assert versions[0]["id"] == "v1"
        assert versions[0]["paper_chars"] == 4
        assert versions[0]["quality_score"] == 88
        assert versions[0]["total_tokens"] == 123

        restore_resp = await client.post(f"/api/v2/tasks/{task.id}/versions/v1/restore")
        assert restore_resp.status_code == 200
        restored = service.repo.get(task.id)
        assert restored.paper_content == "旧版论文"
        assert restored.code == "print('v1')"
        assert len(restored.versions) == 2
        assert restored.versions[-1]["trigger"] == "restore:v1"

        missing_resp = await client.post(f"/api/v2/tasks/{task.id}/versions/nope/restore")
        assert missing_resp.status_code == 404
