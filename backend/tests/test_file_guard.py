"""测试文件安全工具 — 路径遍历防护、上传大小限制与 API 状态码映射。"""

import pytest

from app._paths import PROJECT_ROOT
from app.utils.file_guard import (
    UnsafePathError,
    UploadTooLargeError,
    read_upload_limited,
    safe_task_dir,
    safe_task_file,
    safe_upload_filename,
    validate_task_id,
)


class FakeUpload:
    """最小化的 UploadFile 替身，按字节分块返回内容"""

    def __init__(self, data: bytes):
        self._data = data
        self._offset = 0

    async def read(self, size: int = -1) -> bytes:
        if self._offset >= len(self._data):
            return b""
        end = len(self._data) if size < 0 else self._offset + size
        chunk = self._data[self._offset : end]
        self._offset = end
        return chunk


class TestTaskIdValidation:
    @pytest.mark.parametrize("task_id", ["abc123", "task_1-2", "a" * 128])
    def test_valid_task_ids(self, task_id):
        assert validate_task_id(task_id) == task_id

    @pytest.mark.parametrize(
        "task_id",
        ["", "..", "../data", "a/b", "a\\b", "a b", "a" * 129, "task.1", "任务1"],
    )
    def test_invalid_task_ids(self, task_id):
        with pytest.raises(UnsafePathError):
            validate_task_id(task_id)


class TestSafeTaskPath:
    def test_safe_task_dir_is_under_project(self):
        result = safe_task_dir("abc123")
        assert result == (PROJECT_ROOT / "project" / "abc123").resolve()

    @pytest.mark.parametrize(
        "filename",
        [
            "../config.json",
            "..\\config.json",
            "sub/fig.png",
            "sub\\fig.png",
            "C:\\x.png",
            "a\x00b",
            "",
        ],
    )
    def test_rejects_path_traversal_filenames(self, filename):
        with pytest.raises(UnsafePathError):
            safe_task_file("abc123", filename)

    def test_valid_task_file(self):
        result = safe_task_file("abc123", "figure_1.png")
        assert result == (PROJECT_ROOT / "project" / "abc123" / "figure_1.png").resolve()


class TestUploadFilename:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("report.pdf", "report.pdf"),
            ("C:\\fakepath\\报告.pdf", "报告.pdf"),
            ("../../etc/passwd", "passwd"),
            ("a_b-c(1).csv", "a_b-c(1).csv"),
        ],
    )
    def test_normalizes_to_basename(self, raw, expected):
        assert safe_upload_filename(raw) == expected

    @pytest.mark.parametrize("raw", ["", "   ", ".", "..", "a\x00b", "a:b", "bad?.txt"])
    def test_rejects_invalid_names(self, raw):
        with pytest.raises(UnsafePathError):
            safe_upload_filename(raw)


class TestLimitedUploadRead:
    @pytest.mark.asyncio
    async def test_reads_chunks_within_limit(self):
        content = b"0123456789" * 10
        result = await read_upload_limited(FakeUpload(content), max_bytes=len(content))
        assert result == content

    @pytest.mark.asyncio
    async def test_raises_when_over_limit(self):
        upload = FakeUpload(b"x" * 100)
        with pytest.raises(UploadTooLargeError) as exc_info:
            await read_upload_limited(upload, max_bytes=10)
        assert exc_info.value.max_bytes == 10


class TestApiErrorMapping:
    def test_invalid_path_maps_to_400(self):
        from fastapi import HTTPException

        from app.api.file_safety import task_file_or_400

        with pytest.raises(HTTPException) as exc_info:
            task_file_or_400("../data", "config.json")
        assert exc_info.value.status_code == 400

        with pytest.raises(HTTPException) as exc_info:
            task_file_or_400("abc123", "../config.json")
        assert exc_info.value.status_code == 400

    def test_invalid_filename_maps_to_400(self):
        from fastapi import HTTPException

        from app.api.file_safety import task_file_or_400

        with pytest.raises(HTTPException) as exc_info:
            task_file_or_400("valid_id", "bad:name.csv")
        assert exc_info.value.status_code == 400
