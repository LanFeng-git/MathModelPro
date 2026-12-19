"""V2 质量门禁 — 结构化阶段评估 + 自动反馈修复。

竞品（MathModelAgent 等）的 Evaluator 提供 shadow / full 两种模式与反馈重跑。
V2 的结构化产出（analysis/modeling 为 dict、coding 为裸代码）无法直接交给
V1 的 PhaseEvaluator；这里补充字段级检查，论文评估复用 PhaseEvaluator。

环境变量：
- MATHMODEL_QUALITY_MODE: full（默认，未通过时自动重试）/ shadow（只记录）/
  off（关闭）
- MATHMODEL_QUALITY_MAX_RETRIES: 单阶段最多自动修复次数，默认 1，范围 0-3
"""

from __future__ import annotations

import copy
import os
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from loguru import logger

from app.core.engine.evaluator import EvalResult, PhaseEvaluator

QUALITY_MODE_ENV = "MATHMODEL_QUALITY_MODE"
QUALITY_RETRIES_ENV = "MATHMODEL_QUALITY_MAX_RETRIES"
VALID_MODES = ("full", "shadow", "off")

Regenerator = Callable[[str], Awaitable[Any]]
ContentEvaluator = Callable[[Any], EvalResult]

# 字段 -> (中文标签, 缺失扣分)；扣分 >= 15 记为 error，否则为 warning
_ANALYSIS_FIELDS: dict[str, tuple[str, int]] = {
    "problem_summary": ("问题摘要", 15),
    "problem_type": ("问题类型", 15),
    "key_variables": ("关键变量", 15),
    "constraints": ("约束条件", 10),
    "objectives": ("建模目标", 10),
    "modeling_plan": ("建模计划", 15),
}
_MODELING_FIELDS: dict[str, tuple[str, int]] = {
    "model_name": ("模型名称", 10),
    "model_type": ("模型类型", 15),
    "assumptions": ("模型假设", 10),
    "variables": ("变量定义", 15),
    "objective_function": ("目标函数", 15),
    "solution_method": ("求解方法", 20),
}


class QualityGate:
    """阶段质量门禁：评估内容，不通过时注入反馈并有限次重试。"""

    def __init__(
        self,
        *,
        mode: str = "full",
        max_retries: int = 1,
        evaluator: PhaseEvaluator | None = None,
    ) -> None:
        normalized = (mode or "full").strip().lower()
        if normalized not in VALID_MODES:
            logger.warning("未知质量门禁模式 %r，回退 full", mode)
            normalized = "full"
        self.mode = normalized
        self.max_retries = max(0, min(int(max_retries), 3))
        self.evaluator = evaluator or PhaseEvaluator()
        self._records: list[dict[str, Any]] = []
        self._usage_provider: Callable[[], dict[str, int]] | None = None

    def set_usage_provider(self, provider: Callable[[], dict[str, int]] | None) -> None:
        """注入 token 用量快照函数，用于统计每次自动修复消耗的 tokens。"""
        self._usage_provider = provider

    def _usage_total(self) -> int | None:
        if self._usage_provider is None:
            return None
        try:
            snapshot = self._usage_provider() or {}
            if "total" in snapshot:
                return int(snapshot["total"])
            return sum(int(value) for value in snapshot.values())
        except Exception:
            return None

    @staticmethod
    def _history_entry(attempt: int, result: EvalResult, tokens: int) -> dict[str, Any]:
        return {
            "attempt": attempt,
            "score": round(float(result.score), 1),
            "passed": bool(result.passed),
            "issues": copy.deepcopy(result.issues),
            "tokens": max(0, int(tokens)),
        }

    def upsert_record(self, result: EvalResult, *, attempts: int = 0) -> dict[str, Any]:
        """写入或替换一条阶段记录（用于论文后的深度一致性审校）。"""
        record: dict[str, Any] = {
            "phase": result.phase,
            "score": round(float(result.score), 1),
            "passed": bool(result.passed),
            "attempts": attempts,
            "issues": copy.deepcopy(result.issues),
            "suggestions": list(result.suggestions),
            "summary": result.summary,
            "history": [],
            "retry_tokens": 0,
        }
        for index, existing in enumerate(self._records):
            if existing.get("phase") == record["phase"]:
                self._records[index] = record
                return record
        self._records.append(record)
        return record

    # ── 评估入口 ───────────────────────────────────────

    def evaluate(
        self,
        phase: str,
        content: Any,
        *,
        problem_text: str = "",
        exec_result: Any = None,
        finish_reason: str = "",
    ) -> EvalResult:
        """按阶段评估内容，返回统一的 EvalResult。"""
        if phase == "analysis":
            return self._evaluate_structured("analysis", content, _ANALYSIS_FIELDS)
        if phase == "modeling":
            return self._evaluate_structured("modeling", content, _MODELING_FIELDS)
        if phase == "coding":
            return self._evaluate_coding(content, exec_result)
        if phase == "paper":
            text = content if isinstance(content, str) else str(content or "")
            result = self.evaluator.evaluate_paper(text, problem_text)
            if finish_reason == "length":
                result.passed = False
                result.score = min(result.score, 50)
                result.issues.append(
                    {
                        "severity": "error",
                        "category": "输出截断",
                        "message": "模型输出达到长度上限，论文内容可能被截断",
                        "suggestion": "请重新生成完整论文，确保参考文献列表与结尾完整",
                    }
                )
                result.summary = "论文评估: 输出被截断，不通过"
            return result
        return EvalResult(phase=phase, score=100, passed=True, summary=f"{phase}: 无评估规则")

    @staticmethod
    def _is_empty(value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        if isinstance(value, (list, tuple, set, dict)):
            return len(value) == 0
        return False

    def _evaluate_structured(
        self,
        phase: str,
        content: Any,
        fields: dict[str, tuple[str, int]],
    ) -> EvalResult:
        """检查结构化产出：关键字段缺失按权重扣分，error 项直接判定不通过。"""
        title = "问题分析" if phase == "analysis" else "数学模型"
        if not isinstance(content, dict):
            issue = {
                "severity": "error",
                "category": "格式",
                "message": f"{title}输出不是结构化对象",
                "suggestion": "请按约定的 JSON 结构输出完整字段",
            }
            return EvalResult(
                phase=phase,
                score=0,
                passed=False,
                issues=[issue],
                summary=f"{title}评估: 0/100 不通过",
            )

        score = 100
        issues: list[dict[str, str]] = []
        for key, (label, penalty) in fields.items():
            if not self._is_empty(content.get(key)):
                continue
            severity = "error" if penalty >= 15 else "warning"
            issues.append(
                {
                    "severity": severity,
                    "category": "完整性",
                    "message": f"缺少{label}（{key}）",
                    "suggestion": f"请补充{label}，确保内容具体、可执行",
                }
            )
            score -= penalty

        has_error = any(issue["severity"] == "error" for issue in issues)
        passed = score >= 60 and not has_error
        score = max(0, min(100, score))
        return EvalResult(
            phase=phase,
            score=score,
            passed=passed,
            issues=issues,
            suggestions=[],
            summary=f"{title}评估: {score}/100 {'通过' if passed else '不通过'}",
        )

    @staticmethod
    def _execution_success(exec_result: Any) -> bool | None:
        """兼容 SandboxResult dataclass 与 dict 形态的执行结果。"""
        if exec_result is None:
            return None
        if isinstance(exec_result, dict):
            value = exec_result.get("success")
        else:
            value = getattr(exec_result, "success", None)
        return None if value is None else bool(value)

    @staticmethod
    def _execution_error(exec_result: Any) -> str:
        if isinstance(exec_result, dict):
            detail = exec_result.get("stderr") or exec_result.get("error") or ""
        else:
            detail = getattr(exec_result, "stderr", "") or getattr(exec_result, "error", "") or ""
        return str(detail)[:200]

    def _evaluate_coding(self, content: Any, exec_result: Any = None) -> EvalResult:
        """评估求解代码：可执行性优先于风格检查。"""
        code = content if isinstance(content, str) else str(content or "")
        issues: list[dict[str, str]] = []
        if not code.strip():
            issues.append(
                {
                    "severity": "error",
                    "category": "完整性",
                    "message": "未生成可执行代码",
                    "suggestion": "请输出完整的 Python 求解代码",
                }
            )
            return EvalResult(
                phase="coding",
                score=0,
                passed=False,
                issues=issues,
                summary="代码评估: 0/100 不通过",
            )

        score = 100
        if not re.search(r"(?:^|\n)\s*(?:import|from)\s+\w+", code):
            issues.append(
                {
                    "severity": "warning",
                    "category": "完整性",
                    "message": "缺少必要的 import 语句",
                    "suggestion": "请补充 numpy / matplotlib 等库导入",
                }
            )
            score -= 10
        if not re.search(r"(?:print\s*\(|plt\.|savefig|figure\s*\()", code):
            issues.append(
                {
                    "severity": "warning",
                    "category": "功能性",
                    "message": "缺少结果输出或可视化",
                    "suggestion": "请 print 关键结果或保存图表",
                }
            )
            score -= 5
        if len(code.strip()) < 50:
            issues.append(
                {
                    "severity": "warning",
                    "category": "内容不足",
                    "message": "代码过短，可能不是完整求解程序",
                    "suggestion": "请输出包含数据处理、求解、输出的完整程序",
                }
            )
            score -= 15

        executed = self._execution_success(exec_result)
        if executed is False:
            detail = self._execution_error(exec_result)
            issues.append(
                {
                    "severity": "error",
                    "category": "执行错误",
                    "message": f"代码执行失败: {detail}",
                    "suggestion": "请根据错误日志修复代码并重新执行",
                }
            )
            score -= 35
        elif executed is None:
            issues.append(
                {
                    "severity": "warning",
                    "category": "执行验证",
                    "message": "代码尚未经过执行验证",
                    "suggestion": "请在沙箱中运行并确认结果",
                }
            )
            score -= 15

        has_error = any(issue["severity"] == "error" for issue in issues)
        passed = executed is True and score >= 60 and not has_error
        score = max(0, min(100, score))
        return EvalResult(
            phase="coding",
            score=score,
            passed=passed,
            issues=issues,
            suggestions=[],
            summary=f"代码评估: {score}/100 {'通过' if passed else '不通过'}",
        )

    # ── 反馈重试闭环 ───────────────────────────────────

    async def enforce(
        self,
        phase: str,
        content: Any,
        regenerate: Regenerator,
        *,
        problem_text: str = "",
        exec_result: Any = None,
        evaluate_fn: ContentEvaluator | None = None,
        finish_reason: str = "",
        replace_existing: bool = False,
    ) -> tuple[Any, dict[str, Any] | None]:
        """评估并对不通过的结果执行有限次反馈重试。

        Args:
            phase: 阶段名
            content: 当前阶段产出
            regenerate: 接收反馈文本，返回重新生成的产出的异步函数
            problem_text: 原问题文本（论文评估使用）
            exec_result: 代码执行结果（coding 使用）
            evaluate_fn: 自定义评估函数（coding 重生成后需读取新的执行结果时使用）
            finish_reason: 最近一次 LLM 输出的 finish_reason（检测 length 截断）
            replace_existing: 为 True 时替换同阶段旧记录并合并其修复历史

        Returns:
            (最终内容, 阶段质量记录)；off 模式或评估异常时记录为 None
        """
        if self.mode == "off":
            return content, None

        def run_eval(candidate: Any) -> EvalResult:
            if evaluate_fn is not None:
                return evaluate_fn(candidate)
            return self.evaluate(
                phase,
                candidate,
                problem_text=problem_text,
                exec_result=exec_result,
                finish_reason=finish_reason,
            )

        try:
            result = run_eval(content)
        except Exception as exc:
            logger.warning("质量评估执行失败 [%s]: %s", phase, exc)
            return content, None

        attempts = 0
        current = content
        history: list[dict[str, Any]] = [self._history_entry(0, result, 0)]
        retry_tokens = 0
        while self.mode == "full" and not result.passed and attempts < self.max_retries:
            attempts += 1
            feedback = self._build_feedback(phase, result)
            tokens_before = self._usage_total()
            try:
                current = await regenerate(feedback)
            except Exception as exc:
                logger.warning("质量门禁自动修复失败 [%s]: %s", phase, exc)
                result.issues.append(
                    {
                        "severity": "warning",
                        "category": "重试",
                        "message": f"自动修复调用失败，保留原结果: {str(exc)[:120]}",
                        "suggestion": "",
                    }
                )
                tokens_after = self._usage_total()
                attempt_tokens = (
                    max(0, tokens_after - tokens_before)
                    if tokens_before is not None and tokens_after is not None
                    else 0
                )
                retry_tokens += attempt_tokens
                history.append(self._history_entry(attempts, result, attempt_tokens))
                break
            tokens_after = self._usage_total()
            attempt_tokens = (
                max(0, tokens_after - tokens_before)
                if tokens_before is not None and tokens_after is not None
                else 0
            )
            retry_tokens += attempt_tokens
            try:
                result = run_eval(current)
            except Exception as exc:
                logger.warning("质量复评失败 [%s]: %s", phase, exc)
                return current, None
            history.append(self._history_entry(attempts, result, attempt_tokens))

        if replace_existing:
            previous_history: list[dict[str, Any]] = []
            previous_attempts = 0
            previous_retry_tokens = 0
            for index in range(len(self._records) - 1, -1, -1):
                existing = self._records[index]
                if existing.get("phase") != phase:
                    continue
                previous_history = copy.deepcopy(existing.get("history") or [])
                previous_attempts = int(existing.get("attempts") or 0)
                previous_retry_tokens = int(existing.get("retry_tokens") or 0)
                del self._records[index]
                break
            if previous_history:
                offset = previous_attempts + 1
                for entry in history:
                    entry["attempt"] = int(entry.get("attempt", 0)) + offset
                history = previous_history + history
                attempts = previous_attempts + 1 + attempts
                retry_tokens = previous_retry_tokens + retry_tokens

        record = {
            "phase": phase,
            "score": round(float(result.score), 1),
            "passed": bool(result.passed),
            "attempts": attempts,
            "issues": result.issues,
            "suggestions": result.suggestions,
            "summary": result.summary,
            "history": history,
            "retry_tokens": retry_tokens,
        }
        self._records.append(record)
        return current, record

    @staticmethod
    def _build_feedback(phase: str, result: EvalResult) -> str:
        lines = [
            f"阶段 {phase} 的质量评审未通过（{result.score}/100）。",
            "请逐条修正以下问题，并重新输出完整结果：",
        ]
        for issue in result.issues:
            lines.append(f"- [{issue.get('severity', 'warning')}] {issue.get('message', '')}")
            suggestion = issue.get("suggestion")
            if suggestion:
                lines.append(f"  改进建议: {suggestion}")
        for suggestion in result.suggestions:
            lines.append(f"- {suggestion}")
        if len(lines) == 2:
            lines.append("- 请提升内容的完整性、准确性与可执行性")
        return "\n".join(lines)

    # ── 报告 ───────────────────────────────────────────

    def load_records(self, records: list[dict[str, Any]] | None) -> None:
        """恢复暂停前的阶段质量记录，用于断点续跑后汇总完整报告。"""
        if not records:
            return
        existing = {record.get("phase") for record in self._records}
        for record in records:
            if not isinstance(record, dict):
                continue
            phase = record.get("phase")
            if not isinstance(phase, str) or phase in existing:
                continue
            self._records.append(copy.deepcopy(record))
            existing.add(phase)

    def records_snapshot(self) -> list[dict[str, Any]]:
        """返回当前阶段记录的深拷贝，供 checkpoint 持久化。"""
        return copy.deepcopy(self._records)

    def build_report(self) -> dict[str, Any]:
        """汇总本次运行所有阶段的质量记录。"""
        stages = [dict(record) for record in self._records]
        if not stages:
            return {
                "status": "not_evaluated",
                "mode": self.mode,
                "overall_score": 0,
                "retries": 0,
                "stages": [],
                "checked_at": datetime.now().isoformat(timespec="seconds"),
            }
        overall = sum(stage["score"] for stage in stages) / len(stages)
        all_passed = all(stage["passed"] for stage in stages)
        return {
            "status": "passed" if all_passed else "needs_attention",
            "mode": self.mode,
            "overall_score": round(overall, 1),
            "retries": sum(int(stage["attempts"]) for stage in stages),
            "stages": stages,
            "checked_at": datetime.now().isoformat(timespec="seconds"),
        }


def create_quality_gate() -> QualityGate:
    """按环境变量创建门禁实例（默认 full + 最多自动修复 1 次）。"""
    mode = os.getenv(QUALITY_MODE_ENV, "full").strip() or "full"
    raw_retries = os.getenv(QUALITY_RETRIES_ENV, "1").strip()
    try:
        max_retries = int(raw_retries)
    except ValueError:
        logger.warning("%s=%r 不是整数，回退为 1", QUALITY_RETRIES_ENV, raw_retries)
        max_retries = 1
    return QualityGate(mode=mode, max_retries=max_retries)
