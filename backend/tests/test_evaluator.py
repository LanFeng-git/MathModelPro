# ruff: noqa: E501 — 测试用论文样例文本较长
"""测试 PhaseEvaluator — 纯函数评估逻辑，无需 Mock"""

import pytest

from app.core.engine.evaluator import EvalResult, PhaseEvaluator


@pytest.fixture
def evaluator():
    return PhaseEvaluator()


# ============================================================
# evaluate_analysis
# ============================================================


class TestEvaluateAnalysis:
    GOOD_ANALYSIS = """## 问题类型
本题属于多目标优化问题，需要在成本和效率之间求平衡。

## 关键信息
已知 3 个工厂的产能数据，需求侧有 5 个客户点的需求量。

## 建模思路
1. 建立决策变量矩阵
2. 构建目标函数
3. 添加约束条件
"""

    SHORT_ANALYSIS = "好"

    @pytest.mark.parametrize(
        "content,problem_text,min_score",
        [
            (GOOD_ANALYSIS, "生产调度", 60),
        ],
    )
    def test_good_analysis_passes(self, evaluator, content, problem_text, min_score):
        result = evaluator.evaluate_analysis(content, problem_text)
        assert result.score >= min_score
        assert result.passed is True

    def test_short_analysis_fails(self, evaluator):
        result = evaluator.evaluate_analysis(self.SHORT_ANALYSIS)
        assert result.score < 60
        assert result.passed is False

    def test_empty_analysis(self, evaluator):
        result = evaluator.evaluate_analysis("")
        # 基础分70 - 3个缺失元素(30) - 过短(20) - 无标题(5) = 15
        assert result.score <= 20
        assert result.passed is False

    def test_returns_correct_phase(self, evaluator):
        result = evaluator.evaluate_analysis("## 问题类型\n测试")
        assert result.phase == "analysis"

    @pytest.mark.parametrize(
        "content,expected_type",
        [
            ("## 问题类型\n分类", EvalResult),
            ("", EvalResult),
        ],
    )
    def test_return_type(self, evaluator, content, expected_type):
        result = evaluator.evaluate_analysis(content)
        assert isinstance(result, expected_type)
        assert hasattr(result, "score")
        assert hasattr(result, "passed")
        assert hasattr(result, "issues")
        assert hasattr(result, "suggestions")

    def test_issues_are_list_of_dicts(self, evaluator):
        result = evaluator.evaluate_analysis("## 问题类型\n分类", "测试")
        for issue in result.issues:
            assert "severity" in issue
            assert "category" in issue
            assert "message" in issue


# ============================================================
# evaluate_modeling
# ============================================================


class TestEvaluateModeling:
    GOOD_MODEL = """## 模型类型
这是一个线性规划模型。

## 决策变量
设 $x_{ij}$ 为工厂 i 到客户 j 的运量。

## 目标函数
$$\\min Z = \\sum_i \\sum_j c_{ij} x_{ij}$$

## 约束条件
$$\\sum_j x_{ij} \\leq a_i, \forall i$$
$$\\sum_i x_{ij} \\geq b_j, \forall j$$
$$x_{ij} \\geq 0, \forall i,j$$

## 模型假设
1. 运输成本与运量成正比
2. 各工厂产能固定
"""

    def test_good_modeling_passes(self, evaluator):
        result = evaluator.evaluate_modeling(self.GOOD_MODEL)
        assert result.score >= evaluator.PHASE_PASS_THRESHOLD["modeling"]
        assert result.passed is True

    def test_empty_modeling(self, evaluator):
        result = evaluator.evaluate_modeling("")
        # 基础分70 - 4个缺失元素(40) - 无公式(10) = 20
        assert result.score <= 25
        assert result.passed is False

    def test_no_latex_penalty(self, evaluator):
        result = evaluator.evaluate_modeling(
            "## 模型类型\n线性规划\n## 决策变量\nx\n## 目标函数\n最小化\n## 约束条件\n限制"
        )
        # 没公式但有关键词，应该能 pass
        assert result.score <= 60  # 扣了公式分

    def test_modeling_required_elements(self, evaluator):
        result = evaluator.evaluate_modeling("随便写点内容")
        assert len(result.issues) > 0


# ============================================================
# evaluate_coding
# ============================================================


class TestEvaluateCoding:
    GOOD_CODE = """```python
import numpy as np
import matplotlib.pyplot as plt

# 生成数据
x = np.linspace(0, 10, 100)
y = np.sin(x)

# 绘制结果
plt.plot(x, y)
plt.savefig("output.png")
print("计算完成")
```"""

    def test_good_code_passes(self, evaluator):
        result = evaluator.evaluate_coding(self.GOOD_CODE)
        assert result.passed is True

    def test_no_code_block_fails(self, evaluator):
        result = evaluator.evaluate_coding("没有代码块")
        assert result.score < 60
        assert result.passed is False
        has_missing_block = any("缺少代码块" in i["message"] for i in result.issues)
        assert has_missing_block

    def test_code_no_imports(self, evaluator):
        content = "```python\nprint('hello')\n```"
        result = evaluator.evaluate_coding(content)
        assert result.score < 70

    def test_exec_result_success_boosts(self, evaluator):
        class MockExecResult:
            success = True

        result = evaluator.evaluate_coding(self.GOOD_CODE, MockExecResult())
        # 有执行成功应该加分
        assert result.score > 60

    def test_exec_result_failure_penalty(self, evaluator):
        class MockExecResult:
            success = False
            error = "NameError: name 'x' is not defined"

        result = evaluator.evaluate_coding(self.GOOD_CODE, MockExecResult())
        assert result.score < 60


# ============================================================
# evaluate_paper
# ============================================================


class TestEvaluatePaper:
    GOOD_PAPER = r"""# 摘要
本文针对生产调度问题建立了优化模型。通过分析各工厂的产能数据和各客户点的需求量，提出了基于混合整数规划的生产调度优化方案，有效降低了企业的物流运输成本。本文的研究背景是某制造企业面临的多工厂多客户运输调度难题，现有方案成本偏高且效率较低。

# 模型假设
1. 所有数据准确无误
2. 运输成本与运输距离成正比关系
3. 各工厂产能固定不变
4. 各客户点需求量已知且稳定
5. 运输过程中无损耗
6. 各条运输路线相互独立

# 模型建立
建立了混合整数规划模型。设 $x_{ij}$ 为工厂 i 到客户 j 的运输量，目标为最小化总运输成本。

$$\min Z = \sum_i \sum_j c_{ij} x_{ij}$$

约束条件包括产能约束和需求约束：
$$\sum_j x_{ij} \leq a_i, \forall i$$
$$\sum_i x_{ij} \geq b_j, \forall j$$
$$x_{ij} \geq 0, \forall i,j$$

模型共包含 12 个决策变量、6 个约束条件，属于中等规模的线性规划问题。该问题的求解采用了标准的单纯形法，通过 LINGO 编程实现。求解过程分为两步：首先求解线性松弛问题得到下界，然后通过分支定界法搜索整数最优解。

# 结果分析
计算结果表明模型有效。经过求解得到最优解总成本 32850 元，相比现有方案节省 12.5%。敏感性分析表明，当产能变化在 ±10% 范围内时，总成本变化不超过 5%，说明模型具有良好的鲁棒性。当运输成本系数波动时，最优解结构保持稳定。

# 参考文献
[1] 张三, 数学建模方法与应用, 2024
[2] 李四, 运筹学基础, 2023
[3] 王五, 生产调度优化研究, 2022

本文针对生产调度这一经典运筹学问题，建立了基于混合整数规划的数学模型。该模型充分考虑了实际生产中的产能约束和需求约束，能够有效降低运输成本。通过 LINGO 软件求解得到了全局最优解，与现有方案相比可节省成本 12.5%，且经过敏感性分析验证了模型的稳定性和可靠性。

本模型的创新点在于将传统运输问题与生产调度相结合，同时考虑了多工厂多客户的实际场景，具有较强的实用价值和推广前景。该研究成果可应用于物流配送、供应链优化等实际领域，为企业降低运营成本提供科学依据，具有显著的经济效益和社会效益。
"""

    def test_good_paper_passes(self, evaluator):
        result = evaluator.evaluate_paper(self.GOOD_PAPER)
        assert result.passed is True

    def test_short_paper_fails(self, evaluator):
        result = evaluator.evaluate_paper("短")
        assert result.passed is False
        assert result.score < 70

    def test_empty_paper(self, evaluator):
        result = evaluator.evaluate_paper("")
        # 基础分70 - 5个缺失元素(35) - 过短(20) - 少公式(5) = 10
        assert result.score <= 15
        assert result.passed is False

    def test_placeholder_detection(self, evaluator):
        content = self.GOOD_PAPER + "此处待补充"
        result = evaluator.evaluate_paper(content)
        assert result.score < 70
        has_placeholder = any("占位符" in i["message"] for i in result.issues)
        assert has_placeholder

    def test_no_reference_detected(self, evaluator):
        content = "# 摘要\n内容\n# 模型建立\n模型\n# 结果分析\n结果\n" + "a" * 1000
        result = evaluator.evaluate_paper(content)
        has_ref_issue = any("参考文献" in i["message"] for i in result.issues)
        assert has_ref_issue


# ============================================================
# 边界情况测试
# ============================================================


class TestBoundaryCases:
    def test_very_long_content(self, evaluator):
        content = "## 问题类型\n" + "测试内容。" * 1000 + "\n## 关键信息\n关键\n## 建模思路\n思路"
        result = evaluator.evaluate_analysis(content)
        assert result.score >= 0

    def test_special_characters(self, evaluator):
        content = "## 问题类型\n数学建模！@#￥%……&*（）——+【】{}|；‘：“”《》？"
        result = evaluator.evaluate_analysis(content)
        assert isinstance(result, EvalResult)

    def test_code_with_matlab_block(self, evaluator):
        content = """```matlab
disp('hello');
```"""
        result = evaluator.evaluate_coding(content)
        # 有代码块但没有 import，分数应该在中间
        assert 0 <= result.score <= 80

    def test_all_phases_have_thresholds(self, evaluator):
        for phase in ["analysis", "modeling", "coding", "paper"]:
            assert phase in evaluator.PHASE_PASS_THRESHOLD
            assert 0 <= evaluator.PHASE_PASS_THRESHOLD[phase] <= 100
