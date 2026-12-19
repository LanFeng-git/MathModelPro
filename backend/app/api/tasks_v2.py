"""任务 API（V2）— 薄路由，委托给 TaskService"""

import io
import json
import uuid
import zipfile
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from app.api.deps import get_task_repo, get_task_service
from app.api.file_safety import (
    read_upload_or_error,
    task_dir_or_400,
    task_file_or_400,
)
from app.application.task import TaskService
from app.errors import (
    TaskInvalidStateError,
    TaskNotFoundError,
    TaskPrerequisiteError,
    TaskVersionNotFoundError,
)
from app.infrastructure.repository import TaskRepository
from app.schemas import CreateTaskRequest, TaskListResponse, TaskResponse, UpdateTaskRequest
from app.utils.docx_exporter import markdown_to_docx

router = APIRouter()


class RegenerateStageRequest(BaseModel):
    feedback: str = ""


@router.post("/tasks", response_model=TaskResponse)
async def create_task(
    request: CreateTaskRequest,
    svc: TaskService = Depends(get_task_service),
):
    """创建数学建模任务"""
    task = svc.create(
        name=request.name,
        problem_text=request.problem_text,
        description=request.description,
        language=request.language,
        template_id=request.template_id,
        notes=request.notes,
        hil_enabled=request.hil_enabled,
        hil_stages=request.hil_stages,
    )
    return _to_response(task)


@router.post("/tasks/upload", response_model=TaskResponse)
async def create_task_with_files(
    name: str = Form(...),
    description: str = Form(default=""),
    problem_text: str = Form(default=""),
    language: str = Form(default="python"),
    template_id: str = Form(default="cumcm"),
    notes: str = Form(default=""),
    hil_enabled: bool = Form(default=False),
    hil_stages: str = Form(default=""),
    files: list[UploadFile] = File(default=[]),
    svc: TaskService = Depends(get_task_service),
):
    """创建任务（multipart，含文件上传）"""
    from app.utils.doc_parser import (
        DATA_FILE_EXTENSIONS,
        TEXT_EXTRACT_EXTENSIONS,
        merge_extracted_texts,
        parse_uploaded_file,
    )

    task_id = uuid.uuid4().hex[:12]
    file_names: list[str] = []
    extracted_texts: list[dict] = []

    if files:
        work_dir = task_dir_or_400(task_id)
        work_dir.mkdir(parents=True, exist_ok=True)

        for f in files:
            if f.filename:
                filename, content = await read_upload_or_error(f)
                file_path = work_dir / filename
                file_path.write_bytes(content)
                file_names.append(filename)

                ext = file_path.suffix.lower()
                if ext in TEXT_EXTRACT_EXTENSIONS or ext in DATA_FILE_EXTENSIONS:
                    parsed = parse_uploaded_file(str(file_path))
                    if parsed.get("extracted_text"):
                        extracted_texts.append(parsed)

    # 合并提取的文本
    if extracted_texts:
        file_text = merge_extracted_texts(extracted_texts)
        if not problem_text:
            problem_text = file_text

    # 创建任务
    task = svc.create(
        name=name,
        problem_text=problem_text,
        description=description,
        language=language,
        template_id=template_id,
        notes=notes,
        hil_enabled=hil_enabled,
        hil_stages=[item.strip() for item in hil_stages.split(",") if item.strip()],
    )
    return _to_response(task)


@router.get("/tasks", response_model=TaskListResponse)
async def list_tasks(
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
    svc: TaskService = Depends(get_task_service),
    repo: TaskRepository = Depends(get_task_repo),
):
    """获取任务列表"""
    tasks = svc.list(status=status, limit=limit, offset=offset)
    total = repo.count(status=status)
    return TaskListResponse(
        tasks=[_to_response(t) for t in tasks],
        total=total,
    )


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """获取任务详情"""
    try:
        task = svc.get(task_id)
        return _to_response(task)
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e


@router.post("/tasks/{task_id}/start")
async def start_task(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """启动建模工作流"""
    try:
        await svc.start(task_id)
        return {"status": "running", "task_id": task_id}
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e
    except TaskInvalidStateError as e:
        raise HTTPException(status_code=409, detail=e.message) from e


@router.post("/tasks/{task_id}/export")
async def export_task(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
    export_type: str = "paper",
):
    """导出任务结果（ZIP）"""
    try:
        task = svc.get(task_id)
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e

    task_dir = task_dir_or_400(task_id)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        if task_dir.exists():
            for filepath in task_dir.iterdir():
                if filepath.is_file():
                    zf.write(filepath, filepath.name)
        if task.paper_content:
            zf.writestr("paper.md", task.paper_content)
        if task.code:
            ext = ".m" if task.language == "matlab" else ".py"
            zf.writestr(f"code{ext}", task.code)
        if task.quality_report:
            zf.writestr(
                "quality_report.json",
                json.dumps(task.quality_report, ensure_ascii=False, indent=2),
            )

    buffer.seek(0)
    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="task_{task_id}.zip"'},
    )


@router.post("/tasks/{task_id}/export/docx")
async def export_task_docx(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """导出论文为 Word 文档"""
    try:
        task = svc.get(task_id)
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e

    if not task.paper_content:
        raise HTTPException(status_code=400, detail="论文尚未生成，无法导出")

    task_dir = task_dir_or_400(task_id)
    docx_bytes = markdown_to_docx(
        markdown_text=task.paper_content,
        title=task.name or "数学建模论文",
        project_dir=str(task_dir),
    )
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename=task_{task_id}.docx"},
    )


@router.put("/tasks/{task_id}", response_model=TaskResponse)
async def update_task(
    task_id: str,
    request: UpdateTaskRequest,
    svc: TaskService = Depends(get_task_service),
):
    """更新任务信息"""
    try:
        task = svc.update(task_id, name=request.name, description=request.description)
        return _to_response(task)
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """取消任务"""
    try:
        await svc.cancel(task_id)
        return {"status": "cancelled", "task_id": task_id}
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e
    except TaskInvalidStateError as e:
        raise HTTPException(status_code=409, detail=e.message) from e


@router.post("/tasks/{task_id}/pause")
async def pause_task(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """暂停任务"""
    try:
        await svc.pause(task_id)
        return {"status": "paused", "task_id": task_id}
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e
    except TaskInvalidStateError as e:
        raise HTTPException(status_code=409, detail=e.message) from e


@router.post("/tasks/{task_id}/resume")
async def resume_task(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """恢复任务"""
    try:
        await svc.resume(task_id)
        return {"status": "pending", "task_id": task_id}
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e
    except TaskInvalidStateError as e:
        raise HTTPException(status_code=409, detail=e.message) from e


@router.post("/tasks/{task_id}/retry")
async def retry_task(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """重试任务"""
    try:
        await svc.retry(task_id)
        return {"status": "pending", "task_id": task_id}
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e
    except TaskInvalidStateError as e:
        raise HTTPException(status_code=409, detail=e.message) from e


@router.post("/tasks/{task_id}/stages/{stage}/regenerate")
async def regenerate_stage(
    task_id: str,
    stage: str,
    request: RegenerateStageRequest | None = None,
    svc: TaskService = Depends(get_task_service),
):
    """保留前置产物，从指定阶段开始重新生成并继续后续阶段"""
    feedback = request.feedback if request else ""
    try:
        await svc.regenerate_from(task_id, stage, feedback)
        return {"status": "pending", "task_id": task_id, "stage": stage}
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e
    except (TaskInvalidStateError, TaskPrerequisiteError) as e:
        raise HTTPException(status_code=409, detail=e.message) from e


@router.get("/tasks/{task_id}/versions")
async def list_task_versions(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """获取任务运行版本摘要列表（不含完整正文，最新在后）"""
    try:
        task = svc.get(task_id)
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e
    versions = []
    for item in task.versions or []:
        quality = item.get("quality_report") or {}
        usage = item.get("token_usage") or {}
        versions.append(
            {
                "id": item.get("id"),
                "created_at": item.get("created_at"),
                "trigger": item.get("trigger", ""),
                "paper_chars": len(item.get("paper_content") or ""),
                "code_chars": len(item.get("code") or ""),
                "figures": len(item.get("figures") or []),
                "quality_status": quality.get("status", "not_evaluated"),
                "quality_score": quality.get("overall_score", 0),
                "total_tokens": usage.get("total", 0),
                "literature_count": len(item.get("literature") or []),
            }
        )
    return {"task_id": task_id, "versions": versions}


@router.post("/tasks/{task_id}/versions/{version_id}/restore")
async def restore_task_version(
    task_id: str,
    version_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """将任务结果还原到指定历史版本（会追加一条 restore 快照）"""
    try:
        await svc.restore_version(task_id, version_id)
        return {"status": "completed", "task_id": task_id, "version_id": version_id}
    except (TaskNotFoundError, TaskVersionNotFoundError) as e:
        raise HTTPException(status_code=404, detail=e.message) from e
    except TaskInvalidStateError as e:
        raise HTTPException(status_code=409, detail=e.message) from e


@router.delete("/tasks/{task_id}")
async def delete_task(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """删除任务"""
    try:
        svc.delete(task_id)
        return {"status": "deleted"}
    except TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from e


# ── 文件管理 ─────────────────────────────────────────


@router.get("/files")
async def get_task_files(task_id: str = Query(...)):
    """获取任务工作区文件列表"""
    work_dir = task_dir_or_400(task_id)
    files = []
    if work_dir.exists():
        for file_path in work_dir.iterdir():
            if file_path.is_file():
                ext = file_path.suffix.lstrip(".")
                files.append({"filename": file_path.name, "file_type": ext})
    return {"files": files}


@router.get("/download_url")
async def get_download_url(task_id: str = Query(...), filename: str = Query(...)):
    """获取文件下载链接"""
    task_file_or_400(task_id, filename)
    return {"download_url": f"/api/v2/files/{task_id}/{quote(filename)}"}


@router.get("/download_all_url")
async def get_download_all_url(task_id: str = Query(...)):
    """获取全部文件下载链接"""
    task_dir_or_400(task_id)
    return {"download_url": f"/api/v2/files/{task_id}/archive"}


# ── 辅助 ──────────────────────────────────────────────


def _to_response(task) -> TaskResponse:
    return TaskResponse(
        id=task.id,
        name=task.name,
        description=task.description or "",
        problem_text=task.problem_text or "",
        language=task.language or "python",
        template_id=task.template_id or "cumcm",
        status=task.status.value if hasattr(task.status, "value") else str(task.status),
        progress={
            "analysis": task.progress.analysis,
            "modeling": task.progress.modeling,
            "coding": task.progress.coding,
            "paper": task.progress.paper,
            "overall": task.progress.overall,
        },
        agent_status=task.agent_status or {},
        paper_content=task.paper_content,
        code=task.code,
        notes=getattr(task, "notes", "") or "",
        figures=task.figures or [],
        token_usage=task.token_usage or {},
        literature=task.literature or [],
        quality_report=task.quality_report or {},
        checkpoint=task.checkpoint or {},
        hil_enabled=bool(task.hil_enabled),
        hil_stages=task.hil_stages or [],
        created_at=task.created_at.isoformat() if task.created_at else None,
        updated_at=task.updated_at.isoformat() if task.updated_at else None,
        started_at=task.started_at.isoformat() if task.started_at else None,
        completed_at=task.completed_at.isoformat() if task.completed_at else None,
    )
