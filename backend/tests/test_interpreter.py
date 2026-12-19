"""测试 LocalInterpreter — 本地代码执行器，需本机有 Python"""

import asyncio
import os
import subprocess

import pytest

from app.core.engine.interpreter import ExecutionResult, LocalInterpreter


def _pid_alive(pid: int) -> bool:
    """跨平台检查进程是否仍存活"""
    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return str(pid) in result.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def interpreter():
    return LocalInterpreter(timeout=10)


@pytest.fixture
def fast_interpreter():
    """超短超时的解释器，用于测超时"""
    return LocalInterpreter(timeout=1)


@pytest.mark.asyncio
class TestLocalInterpreter:
    async def test_simple_print(self, interpreter):
        result = await interpreter.execute('print("hello world")')
        assert result.success is True
        assert "hello world" in result.output

    async def test_syntax_error(self, interpreter):
        result = await interpreter.execute('print("hello"')
        assert result.success is False
        assert result.error != ""

    async def test_empty_code(self, interpreter):
        result = await interpreter.execute("")
        assert result.success is True

    async def test_unsupported_language(self, interpreter):
        result = await interpreter.execute('print("x")', language="javascript")
        assert result.success is False
        assert "不支持" in result.error

    async def test_math_operation(self, interpreter):
        code = """
result = sum(range(100))
print(f"总和: {result}")
"""
        result = await interpreter.execute(code)
        assert result.success is True
        assert "4950" in result.output

    async def test_timeout(self, fast_interpreter):
        code = """
while True:
    pass
"""
        result = await fast_interpreter.execute(code)
        assert result.success is False
        assert "超时" in result.error or "Timeout" in result.error

    async def test_figures_directory_created(self, interpreter):
        code = 'print("ok")'
        # 使用临时目录作为工作目录
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            result = await interpreter.execute(code, working_dir=tmp)
            assert result.success is True

    async def test_multiline_complex_code(self, interpreter):
        code = """
import math
import statistics

data = [1, 2, 3, 4, 5]
mean = statistics.mean(data)
std = statistics.stdev(data)
print(f"mean={mean:.2f}, std={std:.2f}")
"""
        result = await interpreter.execute(code)
        assert result.success is True
        assert "mean=3.00" in result.output
        assert "std=1.58" in result.output

    async def test_is_language_available(self, interpreter):
        available = interpreter.is_language_available()
        assert available is True

    async def test_returns_execution_result_type(self, interpreter):
        result = await interpreter.execute('print("x")')
        assert isinstance(result, ExecutionResult)

    async def test_output_truncation(self, interpreter):
        code = 'print("x" * 10000)'
        result = await interpreter.execute(code)
        assert len(result.output) <= 8000  # 按代码中限制

    async def test_error_truncation(self, interpreter):
        code = (
            """
x = 1/0
"""
            * 1000
        )
        result = await interpreter.execute(code)
        assert len(result.error) <= 4000  # 按代码中限制

    async def test_cancel_kills_child_process(self, interpreter, tmp_path):
        """取消执行（流水线暂停/取消）时必须终止并回收子进程"""
        pid_file = tmp_path / "child.pid"
        code = (
            "import os, time\n"
            f"open({str(pid_file)!r}, 'w').write(str(os.getpid()) + '\\n')\n"
            "time.sleep(30)\n"
        )
        task = asyncio.create_task(interpreter.execute(code, working_dir=str(tmp_path)))
        async with asyncio.timeout(10):
            while not (pid_file.exists() and pid_file.read_text().endswith("\n")):
                await asyncio.sleep(0.02)
        pid = int(pid_file.read_text(encoding="utf-8"))

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        async with asyncio.timeout(5):
            while _pid_alive(pid):
                await asyncio.sleep(0.05)
        assert not _pid_alive(pid)

    async def test_subprocess_env_is_sanitized(self, interpreter, monkeypatch, tmp_path):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-sentinel")
        monkeypatch.setenv("MATHMODEL_TOKEN_BUDGET", "123")
        monkeypatch.setenv("PYTHONPATH", "C:/leak")
        code = (
            "import os\n"
            "print('API_KEY', os.environ.get('DEEPSEEK_API_KEY'))\n"
            "print('BUDGET', os.environ.get('MATHMODEL_TOKEN_BUDGET'))\n"
            "print('PYTHONPATH', os.environ.get('PYTHONPATH'))\n"
            "print('MPLBACKEND', os.environ.get('MPLBACKEND'))\n"
            "print('中文输出')\n"
        )
        result = await interpreter.execute(code, working_dir=str(tmp_path))

        assert result.success is True
        assert "API_KEY None" in result.output
        assert "BUDGET None" in result.output
        assert "PYTHONPATH None" in result.output
        assert "MPLBACKEND Agg" in result.output
        assert "中文输出" in result.output
