"""测试 V2 PipelineEngine — 质量门禁接线、反馈重生成与完成状态归属。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.application.task import TaskService
from app.application.task_runtime import TaskExecutionRegistry
from app.core.engine.hil import HILAbortedError, hil_manager
from app.core.engine.quality_gate import QualityGate
from app.domain import EventType, Task, TaskStatus
from app.domain.pipeline import engine as engine_module
from app.domain.pipeline.engine import PipelineEngine
from app.infrastructure.events import EventBus
from app.infrastructure.llm import LLMResponse
from app.infrastructure.repository import TaskRepository
from app.models.database import Base

GOOD_ANALYSIS = {
    "problem_summary": "资源约束下最大化利润",
    "problem_type": "优化",
    "key_variables": ["x_A", "x_B"],
    "constraints": ["产能约束"],
    "objectives": ["利润最大"],
    "modeling_plan": ["定义变量", "建立目标", "求解"],
    "literature_keywords": ["production planning", "linear programming"],
}
BROKEN_ANALYSIS = {
    "problem_summary": "资源约束下最大化利润",
    "problem_type": "优化",
    "key_variables": [],
    "constraints": [],
    "objectives": [],
    "modeling_plan": [],
    "literature_keywords": ["production planning", "linear programming"],
}
GOOD_MODEL = {
    "model_name": "线性规划模型",
    "model_type": "优化",
    "assumptions": ["机器稳定"],
    "variables": {"x_A": "A 产量"},
    "objective_function": "$$\\max 4x_A + 3x_B$$",
    "solution_method": "单纯形法",
}
BAD_CODE = "print('oops')"
GOOD_CODE = (
    "import numpy as np\n"
    "import matplotlib.pyplot as plt\n"
    "x = np.array([1, 2, 3])\n"
    "print(x.mean())\n"
    "plt.plot(x)\n"
    "plt.savefig('figures/fig.png')\n"
)
GOOD_PAPER = (
    "# 摘要\n"
    + "本文建立线性规划模型，在资源约束下最大化总利润。" * 40
    + "\n## 模型假设\n机器运行稳定。"
    + "\n## 模型建立与求解\n$\\max 4x_A + 3x_B$，$$x_A + x_B \\le 8$$。"
    + "\n## 结果分析\n如图1和表1所示。"
    + "\n## 参考文献\n[1] 姜启源. 数学模型."
)


class FakeSandbox:
    def __init__(self, timeout=120, task_id=None):
        self.timeout = timeout
        self.task_id = task_id

    async def run(self, code, language="python"):
        ok = "import numpy" in code
        return SimpleNamespace(
            success=ok,
            stdout="42" if ok else "",
            stderr="" if ok else "NameError: x is not defined",
            figures=["fig.png"] if ok else [],
        )


@pytest.fixture
def pipeline_env(monkeypatch):
    """用假 Agent/沙箱替换外部依赖，记录每个 Agent 的调用与收到的反馈。"""
    monkeypatch.setenv("MATHMODEL_AUTO_LITERATURE", "off")
    monkeypatch.setenv("MATHMODEL_CONSISTENCY_AUDIT", "off")
    created = {}
    state = {
        "writer_gate": None,
        "writer_started": None,
        "writer_cancelled": None,
        "writer_force_good": False,
        "writer_total_calls": 0,
    }

    class FakeLLM:
        def __init__(self):
            self.config = SimpleNamespace()
            self.model = "fake-model"

        async def chat(self, messages, **kwargs):
            return LLMResponse(
                content='{"problem_summary": "x"}',
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            )

        async def chat_stream(self, messages, **kwargs):
            yield "x"

    class FakeCoordinator:
        def __init__(self, llm):
            created["coordinator"] = self
            self.llm = llm
            self.calls = 0
            self.feedbacks = []

        def set_notes(self, notes):
            pass

        async def execute(self, **context):
            self.calls += 1
            self.feedbacks.append(context.get("feedback", ""))
            await self.llm.chat([{"role": "user", "content": "x"}])
            return BROKEN_ANALYSIS if self.calls == 1 else GOOD_ANALYSIS

        async def chat(self, message):
            return SimpleNamespace(content="这是针对追问的回答")

    class FakeModeler:
        def __init__(self, llm):
            created["modeler"] = self
            self.calls = 0
            self.feedbacks = []
            self.references = []

        def set_notes(self, notes):
            pass

        async def execute(self, **context):
            self.calls += 1
            self.feedbacks.append(context.get("feedback", ""))
            self.references.append(context.get("references", ""))
            return GOOD_MODEL

    class FakeCoder:
        def __init__(self, llm):
            created["coder"] = self
            self.calls = 0
            self.feedbacks = []

        def set_notes(self, notes):
            pass

        async def execute(self, **context):
            self.calls += 1
            self.feedbacks.append(context.get("feedback", ""))
            code = BAD_CODE if self.calls == 1 else GOOD_CODE
            result = await context["sandbox"].run(code, context.get("language", "python"))
            return {"code": code, "language": "python", "execution_result": result}

    class FakeWriter:
        def __init__(self, llm):
            created["writer"] = self
            self.calls = 0
            self.feedbacks = []
            self.references = []

        def set_notes(self, notes):
            pass

        async def execute(self, **context):
            self.calls += 1
            state["writer_total_calls"] += 1
            self.feedbacks.append(context.get("feedback", ""))
            self.references.append(context.get("references", ""))
            gate = state["writer_gate"]
            if gate is not None and self.calls == 1:
                state["writer_started"].set()
                try:
                    await gate.wait()
                except asyncio.CancelledError:
                    state["writer_cancelled"].set()
                    raise
            if state["writer_force_good"]:
                text = GOOD_PAPER
            else:
                text = "太短" if self.calls == 1 else GOOD_PAPER
            return {"paper_content": text, "format": "markdown"}

    bus = EventBus()
    monkeypatch.setattr(engine_module, "CoordinatorAgent", FakeCoordinator)
    monkeypatch.setattr(engine_module, "ModelerAgent", FakeModeler)
    monkeypatch.setattr(engine_module, "CoderAgent", FakeCoder)
    monkeypatch.setattr(engine_module, "WriterAgent", FakeWriter)
    monkeypatch.setattr(engine_module, "CodeSandbox", FakeSandbox)
    monkeypatch.setattr(engine_module, "create_llm", lambda config: FakeLLM())
    monkeypatch.setattr(engine_module, "get_event_bus", lambda: bus)
    monkeypatch.setattr(
        PipelineEngine, "_retrieve_rag_context", AsyncMock(return_value="")
    )
    return {"created": created, "bus": bus, "state": state}


@pytest.mark.asyncio
async def test_pipeline_quality_gate_end_to_end(pipeline_env):
    created = pipeline_env["created"]
    bus = pipeline_env["bus"]
    published = []

    async def handler(event):
        published.append(event)

    await bus.subscribe("task:t1:messages", handler)
    engine = PipelineEngine(quality_gate=QualityGate(mode="full", max_retries=1))
    task = Task(id="t1", name="质量门禁", problem_text="生产计划问题", language="python")

    result = await engine.run(task)

    report = result["quality_report"]
    assert report["status"] == "passed"
    by_phase = {stage["phase"]: stage for stage in report["stages"]}
    assert set(by_phase) == {"analysis", "modeling", "coding", "paper"}
    assert by_phase["analysis"]["attempts"] == 1
    assert by_phase["modeling"]["attempts"] == 0
    assert by_phase["coding"]["attempts"] == 1
    assert by_phase["paper"]["attempts"] == 1
    assert report["retries"] == 3

    assert result["analysis"] == GOOD_ANALYSIS
    assert result["model"] == GOOD_MODEL
    assert result["code"] == GOOD_CODE
    assert result["paper_content"] == GOOD_PAPER
    assert result["figures"] == ["fig.png"]
    assert result["token_usage"] == {
        "coordinator": 30,
        "modeler": 0,
        "coder": 0,
        "writer": 0,
        "total": 30,
    }

    # 反馈确实注入了重新生成请求
    assert len(created["coordinator"].feedbacks) == 2
    assert "建模计划" in created["coordinator"].feedbacks[1]
    assert "质量评审" in created["coordinator"].feedbacks[1]
    assert "执行" in created["coder"].feedbacks[1]
    assert len(created["writer"].feedbacks) == 2
    assert created["writer"].feedbacks[1] != ""
    assert created["modeler"].calls == 1

    # 完成状态必须由 TaskService 在结果落库后写入，引擎不能提前发布 completed
    statuses = [
        event.data.get("status")
        for event in published
        if event.type == EventType.STATUS_CHANGE
    ]
    assert "running" in statuses
    assert "completed" not in statuses


@pytest.mark.asyncio
async def test_pipeline_shadow_mode_keeps_first_output(pipeline_env):
    created = pipeline_env["created"]
    engine = PipelineEngine(quality_gate=QualityGate(mode="shadow", max_retries=2))
    task = Task(id="t2", name="影子模式", problem_text="问题", language="python")

    result = await engine.run(task)

    report = result["quality_report"]
    assert report["mode"] == "shadow"
    assert report["status"] == "needs_attention"
    assert report["retries"] == 0
    assert all(stage["attempts"] == 0 for stage in report["stages"])
    assert created["coordinator"].calls == 1
    assert created["coder"].calls == 1
    assert created["writer"].calls == 1
    assert result["paper_content"] == "太短"
    assert result["token_usage"]["total"] == 15


@pytest.mark.asyncio
async def test_pipeline_emits_checkpoint_after_each_stage(pipeline_env):
    bus = pipeline_env["bus"]
    checkpoints = []

    async def handler(event):
        if event.type == EventType.CHECKPOINT:
            checkpoints.append(event.data["checkpoint"])

    await bus.subscribe("task:t3:messages", handler)
    engine = PipelineEngine(quality_gate=QualityGate(mode="full", max_retries=1))
    task = Task(id="t3", name="断点保存", problem_text="问题", language="python")

    result = await engine.run(task)

    assert [item["completed_stages"] for item in checkpoints] == [
        ["analysis"],
        ["analysis", "modeling"],
        ["analysis", "modeling", "coding"],
        ["analysis", "modeling", "coding", "paper"],
    ]
    last = checkpoints[-1]
    assert set(last["artifacts"]) == {"analysis", "modeling", "coding", "paper"}
    assert last["artifacts"]["coding"]["execution_result"]["success"] is True
    assert last["artifacts"]["paper"]["paper_content"] == GOOD_PAPER
    assert len(last["quality_records"]) == 4
    assert last["token_usage"]["coordinator"] == 30
    assert last["token_usage"]["total"] == 30
    assert result["quality_report"]["status"] == "passed"


@pytest.mark.asyncio
async def test_pipeline_resumes_from_checkpoint(pipeline_env):
    created = pipeline_env["created"]
    bus = pipeline_env["bus"]
    checkpoints = []

    async def handler(event):
        if event.type == EventType.CHECKPOINT:
            checkpoints.append(event.data["checkpoint"])

    await bus.subscribe("task:t4:messages", handler)
    engine = PipelineEngine(quality_gate=QualityGate(mode="full", max_retries=1))
    task = Task(id="t4", name="断点续跑", problem_text="问题", language="python")
    await engine.run(task)

    # 模拟在建模阶段之后暂停：此时断点仅含前两阶段
    checkpoint = checkpoints[1]
    assert checkpoint["completed_stages"] == ["analysis", "modeling"]
    before = len(checkpoints)
    created.clear()

    resumed_task = Task(
        id="t4", name="断点续跑", problem_text="问题", language="python",
        checkpoint=checkpoint,
    )
    resumed_engine = PipelineEngine(quality_gate=QualityGate(mode="full", max_retries=1))
    result = await resumed_engine.run(resumed_task)

    # 已完成的阶段不再调用 Agent
    assert "coordinator" not in created
    assert "modeler" not in created
    assert created["coder"].calls == 2  # 首轮代码质量不通过 + 自动修复
    assert created["writer"].calls == 2

    # 后续阶段继续写入断点，最终阶段完整
    new_checkpoints = checkpoints[before:]
    assert [item["completed_stages"] for item in new_checkpoints] == [
        ["analysis", "modeling", "coding"],
        ["analysis", "modeling", "coding", "paper"],
    ]
    assert result["analysis"] == GOOD_ANALYSIS
    assert result["model"] == GOOD_MODEL
    assert result["paper_content"] == GOOD_PAPER

    stages = {stage["phase"]: stage for stage in result["quality_report"]["stages"]}
    assert set(stages) == {"analysis", "modeling", "coding", "paper"}
    assert stages["analysis"]["attempts"] == 1  # 来自断点中的质量记录
    assert result["quality_report"]["status"] == "passed"
    # 断点中的用量被恢复，已跳过的阶段不重复计费
    assert result["token_usage"] == {
        "coordinator": 30,
        "modeler": 0,
        "coder": 0,
        "writer": 0,
        "total": 30,
    }


def test_read_checkpoint_sanitizes_unknown_stages():
    task = Task(
        id="t5",
        name="非法断点",
        checkpoint={
            "completed_stages": ["paper", "bogus", "analysis"],
            "artifacts": {"analysis": GOOD_ANALYSIS},
            "quality_records": [{"phase": "analysis"}],
        },
    )
    parsed = PipelineEngine._read_checkpoint(task)
    assert parsed["completed_stages"] == ["analysis", "paper"]
    assert parsed["artifacts"]["analysis"] == GOOD_ANALYSIS
    assert parsed["quality_records"] == [{"phase": "analysis"}]

    assert PipelineEngine._read_checkpoint(Task(id="t6", name="无断点")) == {
        "completed_stages": [],
        "artifacts": {},
        "quality_records": [],
        "token_usage": {},
        "feedback": {},
    }


@pytest.mark.asyncio
async def test_pause_then_resume_skips_completed_stages(pipeline_env):
    """前端暂停 → 继续的端到端流程：只重跑被中断的阶段"""
    created = pipeline_env["created"]
    bus = pipeline_env["bus"]
    state = pipeline_env["state"]
    engine_db = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine_db)
    session = sessionmaker(bind=engine_db)()
    service = TaskService(
        TaskRepository(db=session),
        events=bus,
        runtime=TaskExecutionRegistry(),
        pipeline_factory=lambda: PipelineEngine(quality_gate=QualityGate(mode="off")),
    )
    try:
        state["writer_gate"] = asyncio.Event()
        state["writer_started"] = asyncio.Event()
        state["writer_cancelled"] = asyncio.Event()
        task = service.create(name="断点端到端", problem_text="生产计划问题")
        await service.start(task.id)

        # 等待前三个阶段的断点落库，且 Writer 已进入等待
        await asyncio.wait_for(state["writer_started"].wait(), 3)
        await service.pause(task.id)
        await asyncio.wait_for(state["writer_cancelled"].wait(), 1)
        async with asyncio.timeout(3):
            while service.runtime.get(task.id) is not None:
                await asyncio.sleep(0.005)

        paused = service.repo.get(task.id)
        assert paused.status == TaskStatus.PAUSED
        assert paused.checkpoint["completed_stages"] == ["analysis", "modeling", "coding"]
        assert "paper" not in paused.checkpoint["artifacts"]

        state["writer_gate"].set()
        state["writer_force_good"] = True
        await service.resume(task.id)
        async with asyncio.timeout(3):
            while (
                service.repo.get(task.id).status != TaskStatus.COMPLETED
                or service.runtime.get(task.id) is not None
            ):
                await asyncio.sleep(0.005)

        saved = service.repo.get(task.id)
        assert saved.paper_content == GOOD_PAPER
        assert saved.checkpoint["completed_stages"] == [
            "analysis",
            "modeling",
            "coding",
            "paper",
        ]
        assert created["coordinator"].calls == 1
        assert created["modeler"].calls == 1
        assert created["coder"].calls == 1
        assert state["writer_total_calls"] == 2  # 被暂停中断一次 + 续跑成功一次
        assert created["writer"].calls == 1  # 续跑使用新的 Writer 实例
        assert saved.quality_report["status"] == "not_evaluated"
        assert saved.token_usage == {
            "coordinator": 15,
            "modeler": 0,
            "coder": 0,
            "writer": 0,
            "total": 15,
        }
    finally:
        session.close()
        engine_db.dispose()


async def _wait_hil_pending(task_id, timeout=3.0, exclude=None):
    async with asyncio.timeout(timeout):
        while True:
            found = [
                cp
                for cp in hil_manager.get_pending()
                if cp.get("task_id") == task_id and cp["id"] != exclude
            ]
            if found:
                return found[0]
            await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_hil_confirm_flow(pipeline_env, monkeypatch):
    monkeypatch.setenv("MATHMODEL_HIL_STAGES", "modeling")
    created = pipeline_env["created"]
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    task = Task(id="hil-confirm", name="HIL确认", problem_text="问题", hil_enabled=True)

    run_task = asyncio.create_task(engine.run(task))
    cp = await _wait_hil_pending("hil-confirm")
    assert cp["phase"] == "modeling"
    assert cp["options"] == ["confirm", "regenerate", "ask", "abort"]
    assert "model_name" in cp["preview"]
    assert hil_manager.resolve(cp["id"], "confirm") is True

    result = await asyncio.wait_for(run_task, 3)
    assert result["analysis"]
    assert result["model"]
    assert created["writer"].calls == 1


@pytest.mark.asyncio
async def test_hil_ask_and_regenerate_loop(pipeline_env, monkeypatch):
    monkeypatch.setenv("MATHMODEL_HIL_STAGES", "analysis")
    created = pipeline_env["created"]
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    task = Task(id="hil-ask", name="HIL追问", problem_text="问题", hil_enabled=True)

    run_task = asyncio.create_task(engine.run(task))
    cp1 = await _wait_hil_pending("hil-ask")
    assert cp1["phase"] == "analysis"
    hil_manager.resolve(cp1["id"], "ask", "为什么这样建模？")

    cp2 = await _wait_hil_pending("hil-ask", exclude=cp1["id"])
    assert "这是针对追问的回答" in cp2["question"]
    hil_manager.resolve(cp2["id"], "regenerate", "请给出更详细的假设")

    cp3 = await _wait_hil_pending("hil-ask", exclude=cp2["id"])
    assert created["coordinator"].calls == 2
    assert "请给出更详细的假设" in created["coordinator"].feedbacks[-1]
    hil_manager.resolve(cp3["id"], "confirm")

    result = await asyncio.wait_for(run_task, 3)
    assert result["analysis"] == GOOD_ANALYSIS


@pytest.mark.asyncio
async def test_hil_paper_edit_flow(pipeline_env, monkeypatch):
    monkeypatch.setenv("MATHMODEL_HIL_STAGES", "paper")
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    task = Task(id="hil-edit", name="HIL编辑", problem_text="问题", hil_enabled=True)

    run_task = asyncio.create_task(engine.run(task))
    cp = await _wait_hil_pending("hil-edit")
    assert cp["phase"] == "paper"
    assert cp["options"] == ["confirm", "edit", "regenerate", "ask", "abort"]
    hil_manager.resolve(cp["id"], "edit", "用户修改后的论文正文")

    result = await asyncio.wait_for(run_task, 3)
    assert result["paper_content"] == "用户修改后的论文正文"


@pytest.mark.asyncio
async def test_hil_abort_raises(pipeline_env, monkeypatch):
    monkeypatch.setenv("MATHMODEL_HIL_STAGES", "modeling")
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    task = Task(id="hil-abort", name="HIL中止", problem_text="问题", hil_enabled=True)

    run_task = asyncio.create_task(engine.run(task))
    cp = await _wait_hil_pending("hil-abort")
    assert hil_manager.resolve(cp["id"], "abort") is True

    with pytest.raises(HILAbortedError):
        await asyncio.wait_for(run_task, 3)


@pytest.mark.asyncio
async def test_auto_literature_injected_and_emitted(pipeline_env, monkeypatch):
    from app.core.engine import literature as literature_module
    from app.core.engine.literature import Paper

    monkeypatch.setenv("MATHMODEL_AUTO_LITERATURE", "1")
    created = pipeline_env["created"]
    bus = pipeline_env["bus"]
    pipeline_env["state"]["writer_force_good"] = True
    calls = {}

    class FakeLiteratureSearch:
        def __init__(self, email=None):
            calls["email"] = email

        async def search(self, query, limit=10, source="openalex"):
            calls["query"] = query
            calls["limit"] = limit
            calls["source"] = source
            paper = Paper(
                title="Linear Programming in Practice",
                authors=["Alice Smith", "Bob Lee"],
                year=2024,
                journal="JORS",
                doi="10.1234/xyz",
                citation_count=7,
            )
            return [
                paper,
                paper,
            ]

    monkeypatch.setattr(literature_module, "LiteratureSearch", FakeLiteratureSearch)
    events = []

    async def handler(event):
        if event.type == EventType.LITERATURE:
            events.append(event)

    await bus.subscribe("task:tlit:messages", handler)
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    task = Task(id="tlit", name="文献注入", problem_text="生产计划")
    result = await engine.run(task)

    assert len(events) == 1
    papers = events[0].data["papers"]
    assert len(papers) == 1  # 重复标题去重
    assert papers[0]["title"] == "Linear Programming in Practice"
    assert papers[0]["citations"] == 7
    assert papers[0]["doi"] == "10.1234/xyz"
    assert calls["source"] == "openalex"
    assert calls["query"] == "production planning linear programming"
    assert "Linear Programming in Practice" in created["modeler"].references[0]
    assert "[1]" in created["writer"].references[0]
    assert result["paper_content"] == GOOD_PAPER


@pytest.mark.asyncio
async def test_auto_literature_failure_degrades(pipeline_env, monkeypatch):
    from app.core.engine import literature as literature_module

    monkeypatch.setenv("MATHMODEL_AUTO_LITERATURE", "1")
    created = pipeline_env["created"]
    pipeline_env["state"]["writer_force_good"] = True

    class BrokenLiteratureSearch:
        def __init__(self, email=None):
            pass

        async def search(self, query, limit=10, source="openalex"):
            raise TimeoutError("openalex down")

    monkeypatch.setattr(literature_module, "LiteratureSearch", BrokenLiteratureSearch)
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    task = Task(id="tlit2", name="文献降级", problem_text="生产计划")
    result = await engine.run(task)

    assert result["paper_content"] == GOOD_PAPER
    assert created["modeler"].references[0] == ""
    assert created["writer"].references[0] == ""


@pytest.mark.asyncio
async def test_stored_literature_used_without_network(pipeline_env, monkeypatch):
    from app.core.engine import literature as literature_module

    monkeypatch.setenv("MATHMODEL_AUTO_LITERATURE", "1")
    created = pipeline_env["created"]

    class NoNetworkSearch:
        def __init__(self, email=None):
            pass

        async def search(self, query, limit=10, source="openalex"):
            raise AssertionError("已有文献时不应再次联网检索")

    monkeypatch.setattr(literature_module, "LiteratureSearch", NoNetworkSearch)
    task = Task(
        id="tlit3",
        name="复用文献",
        problem_text="生产计划",
        literature=[
            {
                "title": "Stored Evidence Paper",
                "authors": ["Carol"],
                "year": 2023,
                "journal": "OR",
                "doi": "10.1/stored",
            }
        ],
    )
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    await engine.run(task)

    assert "Stored Evidence Paper" in created["writer"].references[0]


def test_literature_query_prefers_english_keywords():
    query = PipelineEngine._literature_query(
        {"problem_type": "优化", "literature_keywords": ["production planning"]}
    )
    assert query == "production planning"


def test_literature_query_fallback_maps_chinese_type():
    assert PipelineEngine._literature_query({"problem_type": "优化"}) == "optimization"
    assert (
        PipelineEngine._literature_query({"problem_type": "时间序列预测"})
        == "prediction forecasting"
    )


def test_literature_query_skips_untranslatable_chinese_summary():
    assert (
        PipelineEngine._literature_query(
            {"problem_type": "未知", "problem_summary": "只有中文摘要"}
        )
        == ""
    )


@pytest.mark.asyncio
async def test_consistency_audit_records_results(pipeline_env, monkeypatch):
    from app.core.engine.evaluator import EvalResult, PhaseEvaluator

    monkeypatch.setenv("MATHMODEL_CONSISTENCY_AUDIT", "1")
    pipeline_env["state"]["writer_force_good"] = True

    async def fake_code_eval(self, code, code_output, paper_content, llm_chat):
        return EvalResult(
            phase="code_paper_consistency", score=60, passed=True, summary="代码与论文一致"
        )

    async def fake_formula_eval(self, model_content, llm_chat):
        return EvalResult(
            phase="formula_consistency",
            score=50,
            passed=False,
            issues=[
                {
                    "severity": "error",
                    "category": "公式自洽-量纲",
                    "message": "目标函数两边量纲不一致",
                }
            ],
            summary="公式存在量纲问题",
        )

    monkeypatch.setattr(PhaseEvaluator, "evaluate_code_paper_consistency", fake_code_eval)
    monkeypatch.setattr(PhaseEvaluator, "evaluate_formula_consistency", fake_formula_eval)
    engine = PipelineEngine(quality_gate=QualityGate(mode="full", max_retries=1))
    task = Task(id="taudit", name="一致性审校", problem_text="生产计划")
    result = await engine.run(task)

    report = result["quality_report"]
    phases = {stage["phase"]: stage for stage in report["stages"]}
    assert phases["code_paper_consistency"]["passed"] is True
    assert phases["formula_consistency"]["passed"] is False
    assert any("量纲" in issue["message"] for issue in phases["formula_consistency"]["issues"])
    assert report["status"] == "needs_attention"


@pytest.mark.asyncio
async def test_consistency_audit_auto_repairs_paper(pipeline_env, monkeypatch):
    from app.core.engine.evaluator import EvalResult, PhaseEvaluator

    monkeypatch.setenv("MATHMODEL_CONSISTENCY_AUDIT", "1")
    monkeypatch.delenv("MATHMODEL_CONSISTENCY_MAX_RETRIES", raising=False)
    created = pipeline_env["created"]
    pipeline_env["state"]["writer_force_good"] = True
    calls = {"formula": 0}

    async def fake_code_eval(self, code, code_output, paper_content, llm_chat):
        return EvalResult(
            phase="code_paper_consistency", score=100, passed=True, summary="代码与论文一致"
        )

    async def fake_formula_eval(self, model_content, llm_chat):
        calls["formula"] += 1
        if calls["formula"] == 1:
            return EvalResult(
                phase="formula_consistency",
                score=50,
                passed=False,
                issues=[
                    {
                        "severity": "error",
                        "category": "公式自洽-约束",
                        "message": "目标函数遗漏产量上限约束",
                    }
                ],
                summary="公式约束不一致",
            )
        return EvalResult(
            phase="formula_consistency", score=100, passed=True, summary="公式一致"
        )

    monkeypatch.setattr(PhaseEvaluator, "evaluate_code_paper_consistency", fake_code_eval)
    monkeypatch.setattr(PhaseEvaluator, "evaluate_formula_consistency", fake_formula_eval)
    engine = PipelineEngine(quality_gate=QualityGate(mode="full", max_retries=1))
    task = Task(id="taudit2", name="审校自动修复", problem_text="生产计划")
    result = await engine.run(task)

    assert calls["formula"] == 2
    assert created["writer"].calls == 2
    report = result["quality_report"]
    stages = {stage["phase"]: stage for stage in report["stages"]}
    assert stages["formula_consistency"]["passed"] is True
    assert report["status"] == "passed"
    paper_stage = stages["paper"]
    assert paper_stage["attempts"] == 1
    assert [entry["attempt"] for entry in paper_stage["history"]] == [0, 1]


@pytest.mark.asyncio
async def test_token_budget_exceeded_preserves_checkpoint(pipeline_env, monkeypatch):
    from app.domain.pipeline.engine import TokenBudgetExceededError

    monkeypatch.setenv("MATHMODEL_TOKEN_BUDGET", "10")
    monkeypatch.setenv("MATHMODEL_CONSISTENCY_AUDIT", "off")
    bus = pipeline_env["bus"]
    checkpoints = []

    async def handler(event):
        if event.type == EventType.CHECKPOINT:
            checkpoints.append(event.data["checkpoint"])

    await bus.subscribe("task:tbudget:messages", handler)
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    task = Task(id="tbudget", name="预算超限", problem_text="生产计划")

    with pytest.raises(TokenBudgetExceededError, match="超过预算"):
        await engine.run(task)

    assert checkpoints[-1]["completed_stages"] == ["analysis"]
    assert checkpoints[-1]["token_usage"]["total"] == 15


@pytest.mark.asyncio
async def test_stage_regeneration_feedback_applied(pipeline_env):
    created = pipeline_env["created"]
    checkpoint = {
        "completed_stages": ["analysis", "modeling", "coding"],
        "artifacts": {
            "analysis": GOOD_ANALYSIS,
            "modeling": GOOD_MODEL,
            "coding": {
                "code": GOOD_CODE,
                "language": "python",
                "execution_result": {"success": True, "stdout": "42", "figures": ["fig.png"]},
            },
        },
        "quality_records": [],
        "token_usage": {},
        "feedback": {"paper": "请重点分析影子价格"},
    }
    task = Task(id="tregen", name="重跑论文", problem_text="生产计划", checkpoint=checkpoint)
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    result = await engine.run(task)

    assert "coordinator" not in created
    assert "modeler" not in created
    assert "coder" not in created
    assert created["writer"].feedbacks[0] == "请重点分析影子价格"
    assert "请重点分析影子价格" in created["writer"].feedbacks[0]
    assert result["analysis"] == GOOD_ANALYSIS
    assert result["figures"] == ["fig.png"]


@pytest.mark.asyncio
async def test_task_hil_stages_override_env(pipeline_env, monkeypatch):
    monkeypatch.setenv("MATHMODEL_HIL_STAGES", "modeling")
    engine = PipelineEngine(quality_gate=QualityGate(mode="off"))
    task = Task(
        id="hil-custom",
        name="任务级 HIL 阶段",
        problem_text="问题",
        hil_enabled=True,
        hil_stages=["paper"],
    )
    run_task = asyncio.create_task(engine.run(task))

    cp = await _wait_hil_pending("hil-custom")
    assert cp["phase"] == "paper"
    assert "edit" in cp["options"]
    hil_manager.resolve(cp["id"], "confirm")

    result = await asyncio.wait_for(run_task, 3)
    assert result["paper_content"]
