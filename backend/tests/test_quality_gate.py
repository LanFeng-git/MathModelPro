"""测试 V2 质量门禁 — 结构化阶段评估、反馈重试与报告汇总。"""

from types import SimpleNamespace

import pytest

from app.core.engine.quality_gate import QualityGate, create_quality_gate

GOOD_ANALYSIS = {
    "problem_summary": "在资源约束下最大化生产利润",
    "problem_type": "优化",
    "key_variables": ["产品 A 产量", "产品 B 产量"],
    "constraints": ["机器每日可用 8 小时", "产量非负"],
    "objectives": ["最大化总利润"],
    "modeling_plan": ["定义决策变量", "建立目标函数", "求解线性规划"],
}
GOOD_MODEL = {
    "model_name": "线性规划利润最大化模型",
    "model_type": "优化",
    "assumptions": ["机器运行稳定", "产品利润固定"],
    "variables": {"x_A": "产品 A 日产量", "x_B": "产品 B 日产量"},
    "objective_function": "$$\\max 4x_A + 3x_B$$",
    "solution_method": "使用 scipy.optimize.linprog 单纯形法求解",
}
GOOD_CODE = (
    "import numpy as np\n"
    "import matplotlib.pyplot as plt\n"
    "x = np.array([1, 2, 3])\n"
    "print('mean=', x.mean())\n"
    "plt.plot(x)\n"
    "plt.savefig('figures/fig1.png')\n"
)
GOOD_PAPER = (
    "# 摘要\n"
    + "本文针对生产计划问题建立线性规划模型，在资源约束下最大化总利润。" * 30
    + "\n## 模型假设\n假设机器运行稳定，产品利润固定。"
    + "\n## 模型建立与求解\n目标函数为 $\\max 4x_A + 3x_B$，约束为 $$x_A + x_B \\le 8$$。"
    + "\n## 结果分析\n如图1与表1所示，最优产量为 4 与 3。"
    + "\n## 参考文献\n[1] 姜启源. 数学模型."
)


def exec_result(success=True, stderr=""):
    return SimpleNamespace(success=success, stdout="42", stderr=stderr, figures=[])


@pytest.fixture
def gate():
    return QualityGate(mode="full", max_retries=1)


class TestStructuredEvaluation:
    def test_good_analysis_passes(self, gate):
        result = gate.evaluate("analysis", GOOD_ANALYSIS)
        assert result.passed is True
        assert result.score == 100

    def test_analysis_missing_fields_fails(self, gate):
        broken = {**GOOD_ANALYSIS, "key_variables": [], "modeling_plan": []}
        result = gate.evaluate("analysis", broken)
        assert result.passed is False
        assert any("建模计划" in issue["message"] for issue in result.issues)
        assert any(issue["severity"] == "error" for issue in result.issues)

    def test_analysis_not_dict_fails(self, gate):
        result = gate.evaluate("analysis", "纯文本分析")
        assert result.passed is False
        assert result.score == 0

    def test_good_modeling_passes(self, gate):
        result = gate.evaluate("modeling", GOOD_MODEL)
        assert result.passed is True

    def test_modeling_missing_objective_fails(self, gate):
        broken = {
            **GOOD_MODEL,
            "objective_function": "",
            "solution_method": "",
            "variables": {},
        }
        result = gate.evaluate("modeling", broken)
        assert result.passed is False
        assert result.score < 60
        assert any("目标函数" in issue["message"] for issue in result.issues)

    def test_good_code_passes(self, gate):
        result = gate.evaluate("coding", GOOD_CODE, exec_result=exec_result(True))
        assert result.passed is True
        assert result.score == 100

    def test_code_execution_failure_fails(self, gate):
        result = gate.evaluate(
            "coding", GOOD_CODE, exec_result=exec_result(False, "NameError: x is not defined")
        )
        assert result.passed is False
        assert any("执行失败" in issue["message"] for issue in result.issues)
        assert any("NameError" in issue["message"] for issue in result.issues)

    def test_code_without_execution_not_passed(self, gate):
        result = gate.evaluate("coding", GOOD_CODE, exec_result=None)
        assert result.passed is False
        assert any("执行验证" in issue["category"] for issue in result.issues)

    def test_code_dict_exec_result_supported(self, gate):
        result = gate.evaluate(
            "coding", GOOD_CODE, exec_result={"success": True, "stderr": "", "stdout": "ok"}
        )
        assert result.passed is True

    def test_paper_reuses_phase_evaluator(self, gate):
        result = gate.evaluate("paper", GOOD_PAPER)
        assert result.passed is True
        assert result.phase == "paper"

    def test_truncated_paper_fails_even_if_content_looks_complete(self, gate):
        result = gate.evaluate("paper", GOOD_PAPER, finish_reason="length")
        assert result.passed is False
        assert result.score <= 50
        assert any(issue["category"] == "输出截断" for issue in result.issues)

    def test_normal_stop_paper_still_passes(self, gate):
        result = gate.evaluate("paper", GOOD_PAPER, finish_reason="stop")
        assert result.passed is True


class TestFeedbackLoop:
    @pytest.mark.asyncio
    async def test_full_mode_regenerates_and_passes(self):
        gate = QualityGate(mode="full", max_retries=2)
        broken = {**GOOD_ANALYSIS, "key_variables": [], "modeling_plan": []}
        feedbacks = []

        async def regenerate(feedback):
            feedbacks.append(feedback)
            return GOOD_ANALYSIS

        final, record = await gate.enforce("analysis", broken, regenerate, problem_text="test")
        assert final == GOOD_ANALYSIS
        assert record["passed"] is True
        assert record["attempts"] == 1
        assert "建模计划" in feedbacks[0]
        assert "质量评审未通过" in feedbacks[0]
        report = gate.build_report()
        assert report["status"] == "passed"
        assert report["retries"] == 1
        assert report["overall_score"] == 100.0

    @pytest.mark.asyncio
    async def test_retry_limit_respected(self):
        gate = QualityGate(mode="full", max_retries=2)
        broken = {**GOOD_ANALYSIS, "key_variables": []}
        calls = 0

        async def regenerate(feedback):
            nonlocal calls
            calls += 1
            return broken

        final, record = await gate.enforce("analysis", broken, regenerate)
        assert final == broken
        assert calls == 2
        assert record["attempts"] == 2
        assert record["passed"] is False
        report = gate.build_report()
        assert report["status"] == "needs_attention"
        assert report["retries"] == 2

    @pytest.mark.asyncio
    async def test_history_and_retry_tokens_recorded(self):
        gate = QualityGate(mode="full", max_retries=2)
        usage = {"total": 100}
        gate.set_usage_provider(lambda: dict(usage))
        broken = {**GOOD_ANALYSIS, "key_variables": [], "modeling_plan": []}

        async def regenerate(feedback):
            usage["total"] += 25
            return GOOD_ANALYSIS

        final, record = await gate.enforce("analysis", broken, regenerate)
        assert final == GOOD_ANALYSIS
        assert record["retry_tokens"] == 25
        assert len(record["history"]) == 2
        assert record["history"][0]["attempt"] == 0
        assert record["history"][0]["passed"] is False
        assert record["history"][1]["attempt"] == 1
        assert record["history"][1]["passed"] is True
        assert record["history"][1]["score"] == 100.0
        assert record["history"][1]["tokens"] == 25
        assert gate.build_report()["stages"][0]["history"][1]["tokens"] == 25

    @pytest.mark.asyncio
    async def test_shadow_mode_only_records(self):
        gate = QualityGate(mode="shadow", max_retries=2)
        broken = {**GOOD_ANALYSIS, "key_variables": []}
        called = False

        async def regenerate(feedback):
            nonlocal called
            called = True
            return GOOD_ANALYSIS

        final, record = await gate.enforce("analysis", broken, regenerate)
        assert called is False
        assert final == broken
        assert record["attempts"] == 0
        assert record["passed"] is False
        assert gate.build_report()["mode"] == "shadow"

    @pytest.mark.asyncio
    async def test_regenerate_failure_keeps_original(self):
        gate = QualityGate(mode="full", max_retries=1)
        broken = {**GOOD_MODEL, "objective_function": ""}

        async def regenerate(feedback):
            raise RuntimeError("LLM unavailable")

        final, record = await gate.enforce("modeling", broken, regenerate)
        assert final == broken
        assert record["attempts"] == 1
        assert record["passed"] is False
        assert any(issue["category"] == "重试" for issue in record["issues"])
        assert any("LLM unavailable" in issue["message"] for issue in record["issues"])

    @pytest.mark.asyncio
    async def test_off_mode_disables_gate(self):
        gate = QualityGate(mode="off")
        broken = {**GOOD_ANALYSIS, "key_variables": []}
        called = False

        async def regenerate(feedback):
            nonlocal called
            called = True
            return GOOD_ANALYSIS

        final, record = await gate.enforce("analysis", broken, regenerate)
        assert called is False
        assert final == broken
        assert record is None
        assert gate.build_report()["status"] == "not_evaluated"

    @pytest.mark.asyncio
    async def test_custom_evaluate_fn_used_after_retry(self):
        gate = QualityGate(mode="full", max_retries=1)
        state = {"exec_ok": False}

        def evaluate(code):
            fake_exec = exec_result(state["exec_ok"], "boom")
            return gate.evaluate("coding", code, exec_result=fake_exec)

        async def regenerate(feedback):
            state["exec_ok"] = True
            return GOOD_CODE

        final, record = await gate.enforce(
            "coding", "x = 1", regenerate, evaluate_fn=evaluate
        )
        assert final == GOOD_CODE
        assert record["passed"] is True
        assert record["attempts"] == 1


class TestFactory:
    def test_defaults(self, monkeypatch):
        monkeypatch.delenv("MATHMODEL_QUALITY_MODE", raising=False)
        monkeypatch.delenv("MATHMODEL_QUALITY_MAX_RETRIES", raising=False)
        gate = create_quality_gate()
        assert gate.mode == "full"
        assert gate.max_retries == 1

    def test_invalid_env_falls_back(self, monkeypatch):
        monkeypatch.setenv("MATHMODEL_QUALITY_MODE", "unknown")
        monkeypatch.setenv("MATHMODEL_QUALITY_MAX_RETRIES", "not-a-number")
        gate = create_quality_gate()
        assert gate.mode == "full"
        assert gate.max_retries == 1

    def test_env_overrides(self, monkeypatch):
        monkeypatch.setenv("MATHMODEL_QUALITY_MODE", "shadow")
        monkeypatch.setenv("MATHMODEL_QUALITY_MAX_RETRIES", "9")
        gate = create_quality_gate()
        assert gate.mode == "shadow"
        assert gate.max_retries == 3
