"""测试 TaskRepository — 使用内存 SQLite，无需 Mock"""

from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.domain import PhaseProgress, Task, TaskStatus
from app.infrastructure.repository import TaskRepository
from app.models.database import Base


@pytest.fixture
def repo():
    """内存 SQLite 的 TaskRepository"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)
    db = session_factory()
    return TaskRepository(db=db), db


class TestTaskRepository:
    def test_create_and_get(self, repo):
        r, db = repo
        task = Task(
            id="test-1",
            name="测试任务",
            status=TaskStatus.PENDING,
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        created = r.create(task)
        assert created.id == "test-1"

        fetched = r.get("test-1")
        assert fetched.id == "test-1"
        assert fetched.name == "测试任务"
        assert fetched.status == TaskStatus.PENDING

    def test_get_not_found(self, repo):
        r, db = repo
        from app.errors import TaskNotFoundError

        with pytest.raises(TaskNotFoundError):
            r.get("nonexistent")

    def test_list_empty(self, repo):
        r, db = repo
        tasks = r.list()
        assert tasks == []

    def test_list_with_tasks(self, repo):
        r, db = repo
        r.create(
            Task(
                id="a",
                name="A",
                status=TaskStatus.PENDING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        r.create(
            Task(
                id="b",
                name="B",
                status=TaskStatus.PENDING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        tasks = r.list()
        assert len(tasks) == 2

    def test_count(self, repo):
        r, db = repo
        r.create(
            Task(
                id="c",
                name="C",
                status=TaskStatus.PENDING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        assert r.count() == 1

    def test_update_status(self, repo):
        r, db = repo
        r.create(
            Task(
                id="d",
                name="D",
                status=TaskStatus.PENDING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        r.update_status("d", TaskStatus.RUNNING)
        task = r.get("d")
        assert task.status == TaskStatus.RUNNING

    def test_update_progress(self, repo):
        r, db = repo
        r.create(
            Task(
                id="e",
                name="E",
                status=TaskStatus.PENDING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        r.update_progress("e", PhaseProgress(analysis=50, modeling=0, coding=0, paper=0))
        task = r.get("e")
        assert task.progress.analysis == 50

    def test_save_result(self, repo):
        r, db = repo
        r.create(
            Task(
                id="f",
                name="F",
                status=TaskStatus.RUNNING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        r.save_result("f", paper_content="# 论文", code="print('ok')", figures=["fig1.png"])
        task = r.get("f")
        assert task.paper_content == "# 论文"
        assert task.code == "print('ok')"
        assert "fig1.png" in task.figures

    def test_delete(self, repo):
        r, db = repo
        r.create(
            Task(
                id="g",
                name="G",
                status=TaskStatus.PENDING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        r.delete("g")
        from app.errors import TaskNotFoundError

        with pytest.raises(TaskNotFoundError):
            r.get("g")

    def test_save_quality_report(self, repo):
        r, db = repo
        r.create(
            Task(
                id="q",
                name="Q",
                status=TaskStatus.RUNNING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        report = {"status": "passed", "overall_score": 92.5, "stages": []}
        r.save_quality_report("q", report)
        assert r.get("q").quality_report == report

        r.save_quality_report("q", None)
        assert r.get("q").quality_report == {}

    def test_save_checkpoint(self, repo):
        r, db = repo
        r.create(
            Task(
                id="cp",
                name="CP",
                status=TaskStatus.RUNNING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        checkpoint = {
            "completed_stages": ["analysis"],
            "artifacts": {"analysis": {"problem_summary": "摘要"}},
            "quality_records": [],
        }
        r.save_checkpoint("cp", checkpoint)
        assert r.get("cp").checkpoint == checkpoint

        r.save_checkpoint("cp", None)
        assert r.get("cp").checkpoint == {}

        r.save_token_usage("cp", {"coordinator": 10, "total": 10})
        assert r.get("cp").token_usage == {"coordinator": 10, "total": 10}
        r.save_token_usage("cp", None)
        assert r.get("cp").token_usage == {}

        papers = [{"title": "Paper A", "authors": ["A"], "year": 2024}]
        r.save_literature("cp", papers)
        assert r.get("cp").literature == papers
        r.save_literature("cp", None)
        assert r.get("cp").literature == []

        versions = r.append_version(
            "cp",
            {"id": "v1", "paper_content": "论文一", "code": "print(1)", "figures": ["a.png"]},
        )
        assert len(versions) == 1
        assert r.get("cp").versions[0]["id"] == "v1"
        r.apply_version("cp", versions[0])
        applied = r.get("cp")
        assert applied.paper_content == "论文一"
        assert applied.figures == ["a.png"]
        assert applied.status == TaskStatus.COMPLETED

        for index in range(12):
            r.append_version("cp", {"id": f"v{index + 2}"}, max_versions=5)
        kept = r.get("cp").versions
        assert len(kept) == 5
        assert kept[-1]["id"] == "v13"

    def test_agent_status(self, repo):
        r, db = repo
        r.create(
            Task(
                id="h",
                name="H",
                status=TaskStatus.RUNNING,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
        )
        r.update_agent_status("h", "coder", "running")
        task = r.get("h")
        assert task.agent_status.get("coder") == "running"

    def test_recover_interrupted_running_tasks(self, repo):
        r, db = repo
        now = datetime.now()
        r.create(
            Task(id="r1", name="运行中", status=TaskStatus.RUNNING, created_at=now, updated_at=now)
        )
        r.create(
            Task(
                id="r2", name="已完成", status=TaskStatus.COMPLETED, created_at=now, updated_at=now
            )
        )
        r.create(
            Task(id="r3", name="待启动", status=TaskStatus.PENDING, created_at=now, updated_at=now)
        )
        r.create(
            Task(
                id="r4",
                name="等待审批",
                status=TaskStatus.WAITING,
                created_at=now,
                updated_at=now,
            )
        )

        recovered = r.recover_interrupted_running_tasks()
        assert set(recovered) == {"r1", "r4"}
        assert r.get("r1").status == TaskStatus.PAUSED
        assert r.get("r4").status == TaskStatus.PAUSED
        assert r.get("r2").status == TaskStatus.COMPLETED
        assert r.get("r3").status == TaskStatus.PENDING
        assert r.recover_interrupted_running_tasks() == []
