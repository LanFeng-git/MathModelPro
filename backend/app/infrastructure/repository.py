"""任务数据仓储 — 封装所有 SQLAlchemy 操作"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.domain import PhaseProgress, Task, TaskStatus
from app.errors import TaskNotFoundError

# 临时直接从旧 models 导入，后续 Phase 3 迁移到 infrastructure 内部
from app.models.database import SessionLocal, TaskDB


class TaskRepository:
    """任务数据访问层。封装所有 SessionLocal 操作。"""

    def __init__(self, db: Session | None = None):
        self._db = db
        self._owns_session = db is None

    def _session(self) -> Session:
        if self._db is not None:
            return self._db
        return SessionLocal()

    def _close(self, db: Session):
        if self._owns_session:
            db.close()

    # ── CRUD ───────────────────────────────────────────

    def create(self, task: Task) -> Task:
        db = self._session()
        try:
            record = TaskDB(
                id=task.id,
                name=task.name,
                description=task.description,
                problem_text=task.problem_text,
                language=task.language,
                template_id=task.template_id,
                notes=task.notes,
                status=task.status.value,
                hil_enabled=bool(task.hil_enabled),
                hil_stages=list(task.hil_stages or []),
                created_at=task.created_at or datetime.now(),
                updated_at=task.updated_at or datetime.now(),
            )
            db.add(record)
            db.commit()
            db.refresh(record)
            return self._to_domain(record)
        finally:
            self._close(db)

    def get(self, task_id: str) -> Task:
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            return self._to_domain(record)
        finally:
            self._close(db)

    def list(
        self,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[Task]:
        db = self._session()
        try:
            q = db.query(TaskDB).order_by(TaskDB.created_at.desc())
            if status:
                q = q.filter(TaskDB.status == status)
            records = q.offset(offset).limit(limit).all()
            return [self._to_domain(r) for r in records]
        finally:
            self._close(db)

    def count(self, status: str | None = None) -> int:
        db = self._session()
        try:
            q = db.query(TaskDB)
            if status:
                q = q.filter(TaskDB.status == status)
            return q.count()
        finally:
            self._close(db)

    def update(
        self,
        task_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> Task:
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            if name is not None:
                record.name = name
            if description is not None:
                record.description = description
            record.updated_at = datetime.now()
            db.commit()
            return self._to_domain(record)
        finally:
            self._close(db)

    # ── 更新 ───────────────────────────────────────────

    def update_status(self, task_id: str, status: TaskStatus) -> None:
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            now = datetime.now()
            record.status = status.value
            if status == TaskStatus.RUNNING:
                record.started_at = now
                record.completed_at = None
            elif status == TaskStatus.PENDING:
                record.started_at = None
                record.completed_at = None
            record.updated_at = now
            db.commit()
        finally:
            self._close(db)

    def update_progress(self, task_id: str, progress: PhaseProgress) -> None:
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            record.progress = {
                "analysis": progress.analysis,
                "modeling": progress.modeling,
                "coding": progress.coding,
                "paper": progress.paper,
                "overall": progress.overall,
            }
            record.updated_at = datetime.now()
            db.commit()
        finally:
            self._close(db)

    def update_agent_status(self, task_id: str, agent: str, status: str) -> None:
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            agent_status = dict(record.agent_status) if record.agent_status else {}
            agent_status[agent] = status
            record.agent_status = agent_status
            record.updated_at = datetime.now()
            db.commit()
        finally:
            self._close(db)

    def save_result(
        self,
        task_id: str,
        *,
        paper_content: str | None = None,
        code: str | None = None,
        figures: list[str] | None = None,
    ) -> None:
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            if paper_content is not None:
                record.paper_content = paper_content
            if code is not None:
                record.code = code
            if figures is not None:
                record.figures = figures
            record.updated_at = datetime.now()
            record.completed_at = datetime.now()
            record.status = TaskStatus.COMPLETED.value
            db.commit()
        finally:
            self._close(db)

    def _update_json_column(
        self,
        task_id: str,
        column: str,
        value: Any,
        *,
        empty: Any = None,
    ) -> None:
        """更新任务表上的 JSON 字段（值为空时写入指定的空值，默认空字典）。"""
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            setattr(record, column, value if value else empty)
            record.updated_at = datetime.now()
            db.commit()
        finally:
            self._close(db)

    def save_quality_report(self, task_id: str, report: dict[str, Any] | None) -> None:
        """保存（或清空）任务的质量门禁报告。"""
        self._update_json_column(task_id, "quality_report", report, empty={})

    def save_checkpoint(self, task_id: str, checkpoint: dict[str, Any] | None) -> None:
        """保存（或清空）任务的分阶段 checkpoint。"""
        self._update_json_column(task_id, "checkpoint", checkpoint, empty={})

    def save_token_usage(self, task_id: str, usage: dict[str, Any] | None) -> None:
        """保存（或清空）任务各 Agent 的累计 token 用量。"""
        self._update_json_column(task_id, "token_usage", usage, empty={})

    def save_literature(self, task_id: str, papers: list[dict[str, Any]] | None) -> None:
        """保存（或清空）任务自动检索到的参考文献列表。"""
        self._update_json_column(task_id, "literature", list(papers) if papers else [], empty=[])

    def append_version(
        self,
        task_id: str,
        snapshot: dict[str, Any],
        max_versions: int = 10,
    ) -> list[dict[str, Any]]:
        """追加一条运行版本快照，只保留最近 max_versions 条。"""
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            versions = list(record.versions or [])
            versions.append(dict(snapshot))
            versions = versions[-max(1, max_versions) :]
            record.versions = versions
            record.updated_at = datetime.now()
            db.commit()
            return [dict(item) for item in versions]
        finally:
            self._close(db)

    def apply_version(self, task_id: str, snapshot: dict[str, Any]) -> None:
        """把任务当前展示的产物与状态恢复为某个历史快照。"""
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            now = datetime.now()
            record.paper_content = snapshot.get("paper_content")
            record.code = snapshot.get("code")
            record.figures = list(snapshot.get("figures") or [])
            record.quality_report = dict(snapshot.get("quality_report") or {})
            record.token_usage = dict(snapshot.get("token_usage") or {})
            record.checkpoint = dict(snapshot.get("checkpoint") or {})
            record.literature = list(snapshot.get("literature") or [])
            record.status = TaskStatus.COMPLETED.value
            record.updated_at = now
            record.completed_at = now
            db.commit()
        finally:
            self._close(db)

    def recover_interrupted_running_tasks(self) -> list[str]:
        """把遗留的 running / waiting 任务转为 paused，保留断点等待用户继续。

        仅在单实例后端启动时调用；返回被恢复的任务 ID 列表。
        """
        db = self._session()
        try:
            active_statuses = [TaskStatus.RUNNING.value, TaskStatus.WAITING.value]
            records = db.query(TaskDB).filter(TaskDB.status.in_(active_statuses)).all()
            now = datetime.now()
            recovered: list[str] = []
            for record in records:
                record.status = TaskStatus.PAUSED.value
                record.updated_at = now
                recovered.append(record.id)
            if recovered:
                db.commit()
            return recovered
        finally:
            self._close(db)

    def delete(self, task_id: str) -> None:
        db = self._session()
        try:
            record = db.query(TaskDB).filter(TaskDB.id == task_id).first()
            if not record:
                raise TaskNotFoundError(task_id)
            db.delete(record)
            db.commit()
        finally:
            self._close(db)

    # ── 转换 ───────────────────────────────────────────

    @staticmethod
    def _to_domain(record: TaskDB) -> Task:
        prog = record.progress or {}
        return Task(
            id=record.id,
            name=record.name,
            description=record.description or "",
            problem_text=record.problem_text or "",
            language=record.language or "python",
            template_id=record.template_id or "cumcm",
            status=TaskStatus(record.status),
            progress=PhaseProgress(
                analysis=prog.get("analysis", 0),
                modeling=prog.get("modeling", 0),
                coding=prog.get("coding", 0),
                paper=prog.get("paper", 0),
            ),
            agent_status=dict(record.agent_status) if record.agent_status else {},
            paper_content=record.paper_content,
            code=record.code,
            notes=record.notes or "",
            figures=list(record.figures) if record.figures else [],
            token_usage=dict(record.token_usage) if record.token_usage else {},
            literature=list(record.literature) if record.literature else [],
            quality_report=dict(record.quality_report) if record.quality_report else {},
            checkpoint=dict(record.checkpoint) if record.checkpoint else {},
            hil_enabled=bool(record.hil_enabled),
            hil_stages=list(record.hil_stages) if record.hil_stages else [],
            versions=list(record.versions) if record.versions else [],
            created_at=record.created_at,
            updated_at=record.updated_at,
            started_at=record.started_at,
            completed_at=record.completed_at,
        )
