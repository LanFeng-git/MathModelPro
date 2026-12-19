"""本地代码解释器 — Python（matplotlib/seaborn/plotly 可视化）"""

import asyncio
import contextlib
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, field

_SENSITIVE_ENV_MARKERS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "COOKIE",
    "AUTH",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "PYTHONHOME",
)


def build_sandbox_env() -> dict[str, str]:
    """构建给代码执行子进程的最小环境：过滤敏感变量并强制无头/UTF-8 模式。"""
    env = {
        key: value
        for key, value in os.environ.items()
        if not any(marker in key.upper() for marker in _SENSITIVE_ENV_MARKERS)
        and not key.upper().startswith("MATHMODEL_")
    }
    env.update(
        {
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "MPLBACKEND": "Agg",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return env


@dataclass
class ExecutionResult:
    """执行结果"""

    success: bool
    output: str
    error: str = ""
    figures: list[str] = field(default_factory=list)


class LocalInterpreter:
    """本地 Python 代码解释器

    在临时目录中执行 Python 代码，自动发现生成的图表文件（png/jpg/svg/pdf）。
    """

    def __init__(self, timeout: int = 120):
        self.timeout = timeout

    @staticmethod
    def is_language_available(language: str = "python") -> bool:
        """检查 Python 是否可用"""
        return bool(shutil.which("python") or shutil.which("python3"))

    async def execute(
        self,
        code: str,
        language: str = "python",
        working_dir: str | None = None,
    ) -> ExecutionResult:
        """执行 Python 代码

        Args:
            code: 代码内容
            language: 语言（固定为 python）
            working_dir: 工作目录

        Returns:
            执行结果（含自动发现的图表文件列表）
        """
        lang = language.lower()

        if lang not in ("python", "py"):
            return ExecutionResult(
                success=False,
                output="",
                error=(
                    f"不支持的语言: {language}。"
                    "MathModelPro 仅使用 Python（matplotlib/seaborn）进行可视化。"
                ),
            )

        if not self.is_language_available():
            return ExecutionResult(
                success=False,
                output="",
                error="Python 未安装。请安装 Python 3.8+。",
            )

        return await self._execute_script(code, working_dir)

    async def _execute_script(
        self,
        code: str,
        working_dir: str | None = None,
    ) -> ExecutionResult:
        """执行 Python 脚本（异步非阻塞）"""
        # 创建临时文件
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".py",
            delete=False,
            encoding="utf-8",
        ) as f:
            f.write(code)
            tmp_path = f.name

        # 确定工作目录
        cwd = working_dir or os.path.dirname(tmp_path)

        # 确保 figures/ 子目录存在（图表代码可能保存到此）
        figures_dir = os.path.join(cwd, "figures")
        os.makedirs(figures_dir, exist_ok=True)

        # 记录执行前已有的文件（递归扫描子目录）
        before_files = set()
        for root, _dirs, files in os.walk(cwd):
            for fn in files:
                before_files.add(os.path.join(root, fn))

        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                tmp_path,
                cwd=cwd,
                env=build_sandbox_env(),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(),
                timeout=self.timeout,
            )

            output = stdout.decode("utf-8", errors="replace")
            error = stderr.decode("utf-8", errors="replace")

            figures = self._collect_new_figures(cwd, before_files)

            return ExecutionResult(
                success=proc.returncode == 0,
                output=output[-8000:],
                error=error[-4000:],
                figures=figures,
            )
        except TimeoutError:
            return ExecutionResult(
                success=False,
                output="",
                error=f"代码执行超时（{self.timeout}s）",
            )
        except FileNotFoundError:
            return ExecutionResult(
                success=False,
                output="",
                error="Python 未安装。请安装 Python 3.8+。",
            )
        except asyncio.CancelledError:
            # 流水线暂停/取消时向上传播，由 finally 负责终止子进程
            raise
        except Exception as e:
            return ExecutionResult(
                success=False,
                output="",
                error=f"执行异常: {str(e)}",
            )
        finally:
            await self._cleanup_process(proc)
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)

    @staticmethod
    async def _cleanup_process(proc: asyncio.subprocess.Process | None) -> None:
        """终止仍在运行的子进程并回收，防止超时/取消后遗留僵尸进程。"""
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        with contextlib.suppress(ProcessLookupError, OSError):
            await proc.wait()

    @staticmethod
    def _collect_new_figures(cwd: str, before_files: set[str]) -> list[str]:
        """递归扫描 cwd，返回本次执行新生成的图表文件"""
        figures = []
        suffix = (".png", ".jpg", ".jpeg", ".svg", ".pdf")
        for root, _dirs, files in os.walk(cwd):
            for fn in files:
                fpath = os.path.join(root, fn)
                if (
                    fpath not in before_files
                    and os.path.isfile(fpath)
                    and fn.lower().endswith(suffix)
                ):
                    figures.append(fpath)
        return figures
