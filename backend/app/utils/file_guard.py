"""任务文件访问的安全校验 —— 阻止路径遍历并限制上传大小。

纯工具层：不依赖 FastAPI，异常由 API 层转换为 HTTP 状态码。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from app._paths import PROJECT_ROOT

if TYPE_CHECKING:
    from fastapi import UploadFile

MAX_UPLOAD_SIZE = 50 * 1024 * 1024
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_INVALID_FILENAME_CHARS = frozenset('<>:"/\\|?*')


class UnsafePathError(ValueError):
    """任务 ID 或文件名不合法，可能导致越权访问。"""


class UploadTooLargeError(ValueError):
    """上传文件超过大小限制。"""

    def __init__(self, max_bytes: int):
        self.max_bytes = max_bytes
        super().__init__(f"文件大小超过限制（最大 {max_bytes // (1024 * 1024)}MB）")


def validate_task_id(task_id: str) -> str:
    """校验任务 ID 只含字母、数字、下划线、连字符。

    Raises:
        UnsafePathError: ID 为空、过长或含非法字符
    """
    if not isinstance(task_id, str) or not _TASK_ID_RE.fullmatch(task_id):
        raise UnsafePathError(f"非法的任务 ID: {task_id!r}")
    return task_id


def safe_upload_filename(filename: str) -> str:
    """把上传文件名规范为安全的单级文件名。

    会丢弃客户端附带的目录部分（如 ``C:\\fakepath\\a.pdf``），并拒绝空名、
    控制字符与 Windows 非法字符。

    Raises:
        UnsafePathError: 文件名不合法
    """
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or name in {".", ".."}:
        raise UnsafePathError("上传文件名为空")
    if len(name) > 200 or name.endswith((".", " ")):
        raise UnsafePathError(f"非法的上传文件名: {filename!r}")
    if any(ch in _INVALID_FILENAME_CHARS or ord(ch) < 32 for ch in name):
        raise UnsafePathError(f"上传文件名包含非法字符: {filename!r}")
    return name


def safe_task_dir(task_id: str) -> Path:
    """返回 ``backend/project/<task_id>`` 的绝对路径（目录可能尚未创建）。

    Raises:
        UnsafePathError: 任务 ID 非法或解析后逃逸出 project 根目录
    """
    validate_task_id(task_id)
    project_root = (PROJECT_ROOT / "project").resolve()
    candidate = (project_root / task_id).resolve()
    if not candidate.is_relative_to(project_root) or candidate == project_root:
        raise UnsafePathError(f"非法的任务目录: {task_id!r}")
    return candidate


def safe_task_file(task_id: str, filename: str) -> Path:
    """返回任务目录下某个文件的绝对路径（文件可能不存在）。

    文件名必须是单级名称，且解析符号链接后仍位于任务目录内。

    Raises:
        UnsafePathError: 任务 ID 或文件名非法，或路径逃逸出任务目录
    """
    base = safe_task_dir(task_id)
    if (
        not filename
        or filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
        or "\x00" in filename
        or any(ch in _INVALID_FILENAME_CHARS or ord(ch) < 32 for ch in filename)
    ):
        raise UnsafePathError(f"非法的文件名: {filename!r}")
    candidate = (base / filename).resolve()
    if candidate.parent != base:
        raise UnsafePathError(f"文件路径越界: {filename!r}")
    return candidate


async def read_upload_limited(upload: UploadFile, max_bytes: int = MAX_UPLOAD_SIZE) -> bytes:
    """分块读取上传文件，超过 ``max_bytes`` 立即中止。

    Raises:
        UploadTooLargeError: 文件超过大小限制
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise UploadTooLargeError(max_bytes)
        chunks.append(chunk)
    return b"".join(chunks)
