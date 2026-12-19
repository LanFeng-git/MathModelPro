"""预览 API（V2）— 基于 TaskService"""

import contextlib
import os
import subprocess
import sys
import tempfile
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.api.deps import get_task_service
from app.api.file_safety import task_dir_or_400, task_file_or_400
from app.application.task import TaskService
from app.errors import TaskNotFoundError

router = APIRouter()


class UpdatePaperRequest(BaseModel):
    content: str


class UpdateCodeRequest(BaseModel):
    content: str
    language: str = "python"


@router.get("/preview/{task_id}/paper")
async def preview_paper(task_id: str):
    """预览论文 PDF"""
    paper_path = task_file_or_400(task_id, "paper.pdf")
    if paper_path.exists():
        return FileResponse(paper_path, media_type="application/pdf")
    raise HTTPException(status_code=404, detail="论文 PDF 不存在")


@router.get("/preview/{task_id}/paper/content")
async def get_paper_content(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """获取论文内容"""
    try:
        task = svc.get(task_id)
    except TaskNotFoundError:
        return {"task_id": task_id, "content": "# 暂无论文内容", "format": "markdown"}
    content = task.paper_content
    if not content:
        return {"task_id": task_id, "content": "# 暂无论文内容", "format": "markdown"}
    return {"task_id": task_id, "content": content, "format": "markdown"}


@router.put("/preview/{task_id}/paper/content")
async def update_paper_content(
    task_id: str,
    request: UpdatePaperRequest,
):
    """更新论文内容"""
    from app.models.database import SessionLocal, TaskDB
    db = SessionLocal()
    try:
        task = db.query(TaskDB).filter(TaskDB.id == task_id).first()
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        task.paper_content = request.content
        task.updated_at = datetime.now()
        db.commit()
        return {"message": "论文内容已更新"}
    finally:
        db.close()


@router.get("/preview/{task_id}/code")
async def get_code(
    task_id: str,
    language: str = "python",
    svc: TaskService = Depends(get_task_service),
):
    """获取代码"""
    try:
        task = svc.get(task_id)
    except TaskNotFoundError:
        return {"task_id": task_id, "language": language, "content": "# 暂无代码"}
    code = task.code or ""
    if not code:
        return {"task_id": task_id, "language": language, "content": "# 暂无代码"}
    return {"task_id": task_id, "language": task.language or language, "content": code}


@router.put("/preview/{task_id}/code")
async def update_code(
    task_id: str,
    request: UpdateCodeRequest,
):
    """更新代码"""
    from app.models.database import SessionLocal, TaskDB
    db = SessionLocal()
    try:
        task = db.query(TaskDB).filter(TaskDB.id == task_id).first()
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        task.code = request.content
        if request.language:
            task.language = request.language
        task.updated_at = datetime.now()
        db.commit()
        return {"message": "代码已更新"}
    finally:
        db.close()


@router.get("/preview/{task_id}/figures")
async def list_figures(
    task_id: str,
    svc: TaskService = Depends(get_task_service),
):
    """获取图表列表"""
    try:
        task = svc.get(task_id)
    except TaskNotFoundError:
        return {"task_id": task_id, "figures": []}
    raw_figures = task.figures or []
    figures = []
    for fig in raw_figures:
        if isinstance(fig, str):
            figures.append(
                {
                    "name": fig,
                    "url": f"/api/v2/preview/{task_id}/figures/{fig}",
                    "type": "image",
                }
            )
        elif isinstance(fig, dict):
            entry = dict(fig)
            if "url" not in entry:
                entry["url"] = f"/api/v2/preview/{task_id}/figures/{entry.get('name', '')}"
            figures.append(entry)
    project_dir = task_dir_or_400(task_id)
    if project_dir.exists():
        for f in os.listdir(project_dir):
            if f.endswith((".png", ".jpg", ".jpeg", ".svg", ".pdf")):
                names = [fig.get("name", "") for fig in figures]
                if f not in names:
                    figures.append(
                        {
                            "name": f,
                            "url": f"/api/v2/preview/{task_id}/figures/{f}",
                            "type": "image",
                        }
                    )
    return {"task_id": task_id, "figures": figures}


@router.get("/preview/{task_id}/figures/{filename}")
async def get_figure_file(task_id: str, filename: str):
    """获取图表文件"""
    file_path = task_file_or_400(task_id, filename)
    if file_path.exists():
        media_type = "image/png"
        if filename.endswith((".jpg", ".jpeg")):
            media_type = "image/jpeg"
        elif filename.endswith(".svg"):
            media_type = "image/svg+xml"
        elif filename.endswith(".pdf"):
            media_type = "application/pdf"
        return FileResponse(file_path, media_type=media_type)
    raise HTTPException(status_code=404, detail="图表文件不存在")


@router.post("/preview/{task_id}/code/run")
async def run_code(
    task_id: str,
    request: dict | None = None,
    svc: TaskService = Depends(get_task_service),
):
    """执行代码"""
    if request is None:
        request = {}
    language = request.get("language", "python")
    try:
        task = svc.get(task_id)
        code = task.code or ""
    except TaskNotFoundError:
        code = ""
    if not code.strip():
        return {"task_id": task_id, "output": "# 暂无代码可执行", "error": ""}
    try:
        if language == "python":
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".py", delete=False, encoding="utf-8"
            ) as f:
                f.write(code)
                tmp_path = f.name
            try:
                result = subprocess.run(
                    [sys.executable, tmp_path],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)
            return {"task_id": task_id, "output": result.stdout, "error": result.stderr}
        else:
            return {"task_id": task_id, "output": f"暂不支持 {language} 语言", "error": ""}
    except subprocess.TimeoutExpired:
        return {"task_id": task_id, "output": "", "error": "代码执行超时 (30s)"}
    except Exception as e:
        return {"task_id": task_id, "output": "", "error": str(e)}


@router.post("/preview/{task_id}/figures/{filename}/export")
async def export_figure(task_id: str, filename: str, format: str = "png"):
    """导出图表文件"""
    file_path = task_file_or_400(task_id, filename)
    if file_path.exists():
        media_type = "image/png" if format == "png" else "image/svg+xml"
        return FileResponse(
            file_path,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    raise HTTPException(status_code=404, detail="图表文件不存在")
