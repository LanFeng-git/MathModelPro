"""API 层文件安全辅助：把安全校验异常转换为 HTTPException。"""

from pathlib import Path

from fastapi import HTTPException, UploadFile

from app.utils.file_guard import (
    UnsafePathError,
    UploadTooLargeError,
    read_upload_limited,
    safe_task_dir,
    safe_task_file,
    safe_upload_filename,
)


def task_dir_or_400(task_id: str) -> Path:
    """安全解析任务目录；非法 ID 返回 400"""
    try:
        return safe_task_dir(task_id)
    except UnsafePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def task_file_or_400(task_id: str, filename: str) -> Path:
    """安全解析任务文件路径；非法 ID/文件名返回 400"""
    try:
        return safe_task_file(task_id, filename)
    except UnsafePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def read_upload_or_error(upload: UploadFile) -> tuple[str, bytes]:
    """读取上传文件：返回（安全文件名, 内容）。

    Raises:
        HTTPException: 文件名为空/非法返回 400，超过大小限制返回 413
    """
    try:
        filename = safe_upload_filename(upload.filename or "")
        content = await read_upload_limited(upload)
    except UnsafePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    return filename, content
