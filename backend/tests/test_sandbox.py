"""测试 V2 CodeSandbox — 图表归档到任务目录。"""

import pytest

from app.infrastructure import sandbox as sandbox_module
from app.infrastructure.sandbox import CodeSandbox


@pytest.mark.asyncio
async def test_generated_figure_copied_to_task_root(monkeypatch, tmp_path):
    monkeypatch.setattr(
        sandbox_module, "project_dir", lambda *parts: str(tmp_path.joinpath(*parts))
    )
    sb = CodeSandbox(timeout=20, task_id="task_sb")
    code = (
        "import os\n"
        "os.makedirs('figures', exist_ok=True)\n"
        "with open('figures/chart.png', 'wb') as f:\n"
        "    f.write(b'fake-png-bytes')\n"
        "print('figure generated')\n"
    )

    result = await sb.run(code)

    assert result.success is True
    assert result.figures == ["chart.png"]
    assert (tmp_path / "task_sb" / "figures" / "chart.png").exists()
    assert (tmp_path / "task_sb" / "chart.png").exists()


@pytest.mark.asyncio
async def test_no_figure_returns_empty_list(monkeypatch, tmp_path):
    monkeypatch.setattr(
        sandbox_module, "project_dir", lambda *parts: str(tmp_path.joinpath(*parts))
    )
    sb = CodeSandbox(timeout=20, task_id="task_sb2")
    result = await sb.run("print('hello')")
    assert result.success is True
    assert result.figures == []
