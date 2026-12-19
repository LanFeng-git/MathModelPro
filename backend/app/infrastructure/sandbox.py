"""代码沙箱 — 安全隔离执行，并把生成的图表归档到任务目录"""

import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from app._paths import project_dir
from app.core.engine.interpreter import LocalInterpreter

_FIGURE_SUFFIXES = {".png", ".jpg", ".jpeg", ".svg", ".pdf"}


@dataclass
class SandboxResult:
    success: bool
    stdout: str = ""
    stderr: str = ""
    figures: list[str] = field(default_factory=list)
    duration_ms: int = 0


class CodeSandbox:
    """代码沙箱执行器。

    给定 task_id 时在 ``backend/project/<task_id>/`` 中执行代码，
    并把新生成的图表复制到任务目录根部（文件名），与前端预览端点对齐。
    """

    def __init__(self, timeout: int = 120, task_id: str | None = None):
        self.timeout = timeout
        self.task_id = task_id
        self._work_dir = Path(project_dir(task_id)) if task_id else None
        self._interpreter = LocalInterpreter(timeout=timeout)

    async def run(self, code: str, language: str = "python") -> SandboxResult:
        if not code.strip():
            return SandboxResult(success=False, stderr="空代码")

        work_dir = self._work_dir
        if work_dir is not None:
            work_dir.mkdir(parents=True, exist_ok=True)

        t0 = time.time()
        try:
            result = await self._interpreter.execute(
                code=code,
                language=language,
                working_dir=str(work_dir) if work_dir is not None else None,
            )
        except Exception as e:
            logger.error(f"Sandbox 执行异常: {e}")
            return SandboxResult(
                success=False,
                stderr=str(e),
                duration_ms=int((time.time() - t0) * 1000),
            )

        duration_ms = int((time.time() - t0) * 1000)
        figures = self._collect_and_copy_figures(result.figures, work_dir, t0)

        return SandboxResult(
            success=result.success,
            stdout=result.output or "",
            stderr=result.error or "",
            figures=figures,
            duration_ms=duration_ms,
        )

    @staticmethod
    def _collect_and_copy_figures(
        detected: list[str] | None,
        work_dir: Path | None,
        started_at: float,
    ) -> list[str]:
        """汇总新生成的图表并复制到任务目录根部，返回去重后的文件名列表。"""
        names: list[str] = []
        if work_dir is None:
            for path_str in detected or []:
                path = Path(path_str)
                if path.is_file() and path.suffix.lower() in _FIGURE_SUFFIXES:
                    names.append(path.name)
            return list(dict.fromkeys(names))

        candidates = [Path(path_str) for path_str in (detected or [])]
        figures_dir = work_dir / "figures"
        if figures_dir.exists():
            # 重试时文件路径可能与上次相同，LocalInterpreter 不会视为“新增”，用 mtime 兜底
            for path in figures_dir.rglob("*"):
                try:
                    if (
                        path.is_file()
                        and path.suffix.lower() in _FIGURE_SUFFIXES
                        and path.stat().st_mtime >= started_at - 1
                    ):
                        candidates.append(path)
                except OSError:
                    continue

        for path in candidates:
            if not path.is_file() or path.suffix.lower() not in _FIGURE_SUFFIXES:
                continue
            try:
                dest = work_dir / path.name
                if path.resolve() != dest.resolve():
                    shutil.copy2(path, dest)
                names.append(path.name)
            except OSError as exc:
                logger.warning(f"图表归档失败 {path}: {exc}")
        return list(dict.fromkeys(names))
