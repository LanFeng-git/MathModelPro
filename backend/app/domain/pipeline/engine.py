"""流水线引擎 — 轻量级 Agent 编排器（含阶段质量门禁）"""

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from app.config import AppConfig, get_config
from app.core.engine.evaluator import EvalResult
from app.core.engine.hil import DecisionAction, HILAbortedError, hil_manager
from app.core.engine.quality_gate import QualityGate, create_quality_gate
from app.domain import DomainEvent, EventType, Task, TaskStatus
from app.domain.agent.coder import CoderAgent
from app.domain.agent.coordinator import CoordinatorAgent
from app.domain.agent.modeler import ModelerAgent
from app.domain.agent.writer import WriterAgent
from app.infrastructure.events import get_event_bus
from app.infrastructure.llm import (
    ResilientLLM,
    UsageTrackingLLM,
    build_llm_adapters,
    create_llm,
    get_llm_retry_settings,
)
from app.infrastructure.sandbox import CodeSandbox

STAGE_ORDER = ("analysis", "modeling", "coding", "paper")
_STAGE_ORDER = STAGE_ORDER
_AGENT_NAMES = ("coordinator", "modeler", "coder", "writer")
_HIL_STAGES_ENV = "MATHMODEL_HIL_STAGES"
_HIL_TIMEOUT_ENV = "MATHMODEL_HIL_TIMEOUT"
_AUTO_LITERATURE_ENV = "MATHMODEL_AUTO_LITERATURE"
_LITERATURE_LIMIT_ENV = "MATHMODEL_LITERATURE_LIMIT"
_LITERATURE_TIMEOUT_ENV = "MATHMODEL_LITERATURE_TIMEOUT"
_CONSISTENCY_AUDIT_ENV = "MATHMODEL_CONSISTENCY_AUDIT"
_CONSISTENCY_MAX_RETRIES_ENV = "MATHMODEL_CONSISTENCY_MAX_RETRIES"
_TOKEN_BUDGET_ENV = "MATHMODEL_TOKEN_BUDGET"
_PHASE_NAMES = {
    "analysis": "问题分析",
    "modeling": "数学模型",
    "coding": "求解代码",
    "paper": "论文",
}
_PROBLEM_TYPE_KEYWORDS = {
    "优化": "optimization",
    "规划": "mathematical programming",
    "预测": "prediction forecasting",
    "评价": "evaluation multi-criteria decision making",
    "分类": "classification",
    "聚类": "clustering",
    "回归": "regression",
    "仿真": "simulation",
    "统计": "statistical analysis",
    "微分方程": "differential equations",
    "图论": "graph theory",
    "时间序列": "time series",
    "概率": "probability",
}


class TokenBudgetExceededError(RuntimeError):
    """任务累计 token 用量超过预算。"""


class PipelineEngine:
    """Agent 编排流水线。

    职责：依次调用 Coordinator → Modeler → Coder → Writer，并在每个阶段后
    执行质量门禁（评估、按需反馈重试）。不直接操作 LLM，所有 LLM 调用委托给 Agent。
    完成状态由 TaskService 在结果落库后统一写入，引擎不提前标记 completed。
    """

    def __init__(
        self,
        config: AppConfig | None = None,
        quality_gate: QualityGate | None = None,
    ) -> None:
        self.config = config or get_config()
        self.events = get_event_bus()
        self.quality = quality_gate if quality_gate is not None else create_quality_gate()
        self._usage: dict[str, int] = {name: 0 for name in _AGENT_NAMES}
        self.quality.set_usage_provider(self._usage_snapshot)
        self._hil_enabled = False
        self._hil_stages: tuple[str, ...] = ()

    async def run(self, task: Task) -> dict[str, Any]:
        """执行建模流水线；task.checkpoint 含已完成阶段时从断点继续。"""
        task_id = task.id
        word = task.problem_text or task.description
        notes = getattr(task, "notes", "") or ""
        checkpoint = self._read_checkpoint(task)
        completed: list[str] = list(checkpoint["completed_stages"])
        artifacts: dict[str, Any] = dict(checkpoint["artifacts"])
        self.quality.load_records(checkpoint["quality_records"])
        self._load_usage(checkpoint["token_usage"])
        self._hil_enabled = bool(getattr(task, "hil_enabled", False))
        if self._hil_enabled:
            custom_stages = {
                name for name in (getattr(task, "hil_stages", None) or []) if name in _STAGE_ORDER
            }
            self._hil_stages = (
                tuple(name for name in _STAGE_ORDER if name in custom_stages)
                if custom_stages
                else self._load_hil_stages()
            )
        else:
            self._hil_stages = ()
        rag_context = (
            "" if "modeling" in completed else await self._retrieve_rag_context(word)
        )

        await self._set_status(task_id, TaskStatus.RUNNING)

        try:
            feedback_map = checkpoint["feedback"]
            if "analysis" in completed and isinstance(artifacts.get("analysis"), dict):
                analysis = artifacts["analysis"]
            else:
                analysis = await self._run_analysis(
                    task_id, task, word, notes, feedback_map.get("analysis", "")
                )
                completed, artifacts = await self._save_stage(
                    task_id, completed, artifacts, "analysis", analysis
                )

            references = await self._prepare_references(task_id, task, analysis, completed)
            self._ensure_token_budget()

            if "modeling" in completed and isinstance(artifacts.get("modeling"), dict):
                model = artifacts["modeling"]
            else:
                model = await self._run_modeling(
                    task_id,
                    word,
                    notes,
                    analysis,
                    rag_context,
                    references,
                    feedback_map.get("modeling", ""),
                )
                completed, artifacts = await self._save_stage(
                    task_id, completed, artifacts, "modeling", model
                )

            self._ensure_token_budget()
            if "coding" in completed and isinstance(artifacts.get("coding"), dict):
                code_result = artifacts["coding"]
            else:
                code_result = await self._run_coding(
                    task_id, task, notes, analysis, model, feedback_map.get("coding", "")
                )
                completed, artifacts = await self._save_stage(
                    task_id,
                    completed,
                    artifacts,
                    "coding",
                    self._serialize_code_result(code_result),
                )

            self._ensure_token_budget()
            if "paper" in completed and isinstance(artifacts.get("paper"), dict):
                paper = artifacts["paper"]
            else:
                paper = await self._run_writing(
                    task_id,
                    task,
                    word,
                    notes,
                    analysis,
                    model,
                    code_result,
                    references,
                    feedback_map.get("paper", ""),
                )
                completed, artifacts = await self._save_stage(
                    task_id, completed, artifacts, "paper", paper
                )

            exec_result = code_result.get("execution_result")
            result = {
                "analysis": analysis,
                "model": model,
                "code": code_result.get("code", ""),
                "execution_result": exec_result,
                "paper_content": paper.get("paper_content", ""),
                "figures": self._extract_figures(exec_result),
                "quality_report": self.quality.build_report(),
                "token_usage": self._usage_snapshot(),
            }
            await self._emit_log(task_id, "system", "🎉 建模任务完成")
            return result
        except HILAbortedError as e:
            logger.info("Pipeline 被用户中止 [%s]: %s", task_id, e)
            await self._emit_log(task_id, "system", f"⛔ 用户中止任务: {e}", "warning")
            await self._set_status(task_id, TaskStatus.CANCELLED)
            raise
        except Exception as e:
            logger.exception("Pipeline 执行失败 [%s]: %s", task_id, e)
            await self._set_status(task_id, TaskStatus.FAILED)
            await self._emit_log(task_id, "system", f"❌ 任务失败: {e}", "error")
            raise

    # ── 阶段实现 ───────────────────────────────────────

    async def _run_analysis(
        self, task_id: str, task: Task, word: str, notes: str, initial_feedback: str = ""
    ) -> dict[str, Any]:
        await self._emit_progress(task_id, "analysis", 0, "开始分析问题...")
        coordinator = CoordinatorAgent(self._create_agent_llm("coordinator"))
        if notes:
            coordinator.set_notes(notes)

        async def regenerate(feedback: str) -> dict[str, Any]:
            return await coordinator.execute(
                problem=word, language=task.language, feedback=feedback
            )

        async def ask(question: str) -> str:
            return (await coordinator.chat(question)).content

        if initial_feedback:
            analysis = await coordinator.execute(
                problem=word, language=task.language, feedback=initial_feedback
            )
        else:
            analysis = await coordinator.execute(problem=word, language=task.language)
        analysis = await self._hil_review(
            task_id,
            "analysis",
            "coordinator",
            analysis,
            regenerate,
            ask,
            preview_fn=self._preview_json,
        )
        analysis, record = await self.quality.enforce(
            "analysis", analysis, regenerate, problem_text=word
        )
        await self._log_quality(task_id, record)
        await self._emit_progress(task_id, "analysis", 100, "问题分析完成")
        await self._emit_log(task_id, "coordinator", str(analysis)[:500])
        return analysis

    async def _run_modeling(
        self,
        task_id: str,
        word: str,
        notes: str,
        analysis: dict[str, Any],
        rag_context: str,
        references: str = "",
        initial_feedback: str = "",
    ) -> dict[str, Any]:
        await self._emit_progress(task_id, "modeling", 0, "开始建立数学模型...")
        modeler = ModelerAgent(self._create_agent_llm("modeler"))
        if notes:
            modeler.set_notes(notes)

        async def regenerate(feedback: str) -> dict[str, Any]:
            return await modeler.execute(
                analysis=analysis,
                problem=word,
                rag_context=rag_context,
                feedback=feedback,
                references=references,
            )

        async def ask(question: str) -> str:
            return (await modeler.chat(question)).content

        model = await modeler.execute(
            analysis=analysis,
            problem=word,
            rag_context=rag_context,
            references=references,
            feedback=initial_feedback,
        )
        model = await self._hil_review(
            task_id,
            "modeling",
            "modeler",
            model,
            regenerate,
            ask,
            preview_fn=self._preview_json,
        )
        model, record = await self.quality.enforce("modeling", model, regenerate)
        await self._log_quality(task_id, record)
        await self._emit_progress(task_id, "modeling", 100, "模型建立完成")
        await self._emit_log(task_id, "modeler", str(model)[:500])
        return model

    async def _run_coding(
        self,
        task_id: str,
        task: Task,
        notes: str,
        analysis: dict[str, Any],
        model: dict[str, Any],
        initial_feedback: str = "",
    ) -> dict[str, Any]:
        await self._emit_progress(task_id, "coding", 0, "开始生成代码...")
        coder = CoderAgent(self._create_agent_llm("coder"))
        if notes:
            coder.set_notes(notes)
        sandbox = CodeSandbox(timeout=120, task_id=task_id)

        async def regenerate(feedback: str) -> str:
            nonlocal code_result
            code_result = await coder.execute(
                analysis=analysis,
                model=model,
                language=task.language,
                sandbox=sandbox,
                feedback=feedback,
            )
            return code_result.get("code", "")

        async def ask(question: str) -> str:
            return (await coder.chat(question)).content

        def evaluate_code(code: str) -> EvalResult:
            # 重试后必须读取最新的执行结果，不能沿用首次的 exec_result
            return self.quality.evaluate(
                "coding", code, exec_result=code_result.get("execution_result")
            )

        code_result = await coder.execute(
            analysis=analysis,
            model=model,
            language=task.language,
            sandbox=sandbox,
            feedback=initial_feedback,
        )
        reviewed_code = await self._hil_review(
            task_id,
            "coding",
            "coder",
            code_result.get("code", ""),
            regenerate,
            ask,
        )
        code_result["code"] = reviewed_code
        final_code, record = await self.quality.enforce(
            "coding",
            reviewed_code,
            regenerate,
            evaluate_fn=evaluate_code,
        )
        code_result["code"] = final_code
        await self._log_quality(task_id, record)
        await self._emit_progress(task_id, "coding", 100, "代码生成完成")
        await self._emit_log(task_id, "coder", final_code[:500])
        return code_result

    async def _run_writing(
        self,
        task_id: str,
        task: Task,
        word: str,
        notes: str,
        analysis: dict[str, Any],
        model: dict[str, Any],
        code_result: dict[str, Any],
        references: str = "",
        initial_feedback: str = "",
    ) -> dict[str, Any]:
        await self._emit_progress(task_id, "paper", 0, "开始撰写论文...")
        writer = WriterAgent(self._create_agent_llm("writer"))
        if notes:
            writer.set_notes(notes)
        figures = self._extract_figures(code_result.get("execution_result"))

        async def regenerate(feedback: str) -> str:
            nonlocal paper
            paper = await writer.execute(
                analysis=analysis,
                model=model,
                code_result=code_result.get("execution_result") or {},
                problem=word,
                template=task.template_id,
                feedback=feedback,
                references=references,
                figures=figures,
            )
            return paper.get("paper_content", "")

        async def ask(question: str) -> str:
            return (await writer.chat(question)).content

        def evaluate_paper(text: str) -> EvalResult:
            finish_reason = (
                str(paper.get("finish_reason", "") or "")
                if text == paper.get("paper_content", "")
                else ""
            )
            return self.quality.evaluate(
                "paper", text, problem_text=word, finish_reason=finish_reason
            )

        paper = await writer.execute(
            analysis=analysis,
            model=model,
            code_result=code_result.get("execution_result") or {},
            problem=word,
            template=task.template_id,
            references=references,
            figures=figures,
            feedback=initial_feedback,
        )
        reviewed_paper = await self._hil_review(
            task_id,
            "paper",
            "writer",
            paper.get("paper_content", ""),
            regenerate,
            ask,
            editable=True,
        )
        final_paper, record = await self.quality.enforce(
            "paper", reviewed_paper, regenerate, evaluate_fn=evaluate_paper
        )
        await self._log_quality(task_id, record)
        audit_records = await self._run_consistency_audit(
            task_id, writer, final_paper, code_result
        )
        audit_retries_left = (
            self._audit_max_retries() if self.quality.mode == "full" else 0
        )
        while (
            audit_retries_left > 0
            and audit_records
            and any(not item["passed"] for item in audit_records)
        ):
            audit_retries_left -= 1
            try:
                final_paper = await regenerate(self._build_audit_feedback(audit_records))
            except Exception as exc:
                logger.warning("一致性审校自动修复失败: %s", exc)
                break
            final_paper, record = await self.quality.enforce(
                "paper",
                final_paper,
                regenerate,
                evaluate_fn=evaluate_paper,
                replace_existing=True,
            )
            await self._log_quality(task_id, record)
            audit_records = await self._run_consistency_audit(
                task_id, writer, final_paper, code_result
            )
        await self._emit_progress(task_id, "paper", 100, "论文完成")
        return {**paper, "paper_content": final_paper}

    # ── 内部辅助 ───────────────────────────────────────

    def _ensure_token_budget(self) -> None:
        """阶段边界检查累计 token 预算；超限抛出异常并保留断点。"""
        raw = os.getenv(_TOKEN_BUDGET_ENV, "0").strip()
        try:
            budget = max(0, min(int(raw), 1_000_000_000))
        except ValueError:
            logger.warning("%s=%r 不是整数，按不限处理", _TOKEN_BUDGET_ENV, raw)
            budget = 0
        if budget <= 0:
            return
        used = int(self._usage_snapshot().get("total", 0))
        if used > budget:
            raise TokenBudgetExceededError(
                f"Token 用量 {used} 已超过预算 {budget}；断点已保留，"
                "提高 MATHMODEL_TOKEN_BUDGET 后可点击“从断点继续”"
            )

    async def _run_consistency_audit(
        self,
        task_id: str,
        writer: Any,
        paper_text: str,
        code_result: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """论文完成后执行 LLM 代码-论文一致性与公式自洽审校，记录到质量报告。"""
        if self.quality.mode == "off":
            return []
        switch = os.getenv(_CONSISTENCY_AUDIT_ENV, "1").strip().lower()
        if switch in ("0", "false", "off", "no"):
            return []
        evaluator = self.quality.evaluator
        llm = getattr(writer, "llm", None)

        async def llm_chat(system_prompt: str, user_prompt: str) -> str:
            if llm is None:
                raise RuntimeError("审校 LLM 不可用")
            resp = await llm.chat(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
                max_tokens=16384,
                timeout=180.0,
            )
            return resp.content

        exec_result = code_result.get("execution_result")
        if isinstance(exec_result, dict):
            code_output = str(exec_result.get("stdout") or "")
        else:
            code_output = str(getattr(exec_result, "stdout", "") or "")
        code = str(code_result.get("code") or "")
        # 审校输入过长会让推理模型把预算耗在思考上、无法输出 JSON；截取核心正文
        audit_paper = paper_text[:3500]
        results = await asyncio.gather(
            evaluator.evaluate_code_paper_consistency(code, code_output, audit_paper, llm_chat),
            evaluator.evaluate_formula_consistency(audit_paper, llm_chat),
            return_exceptions=True,
        )
        records: list[dict[str, Any]] = []
        for result in results:
            if isinstance(result, BaseException):
                logger.warning("一致性审校异常（已跳过）: %s", result)
                continue
            record = self.quality.upsert_record(result)
            records.append(record)
            await self._log_quality(task_id, record)
        return records

    @staticmethod
    def _audit_max_retries() -> int:
        raw = os.getenv(_CONSISTENCY_MAX_RETRIES_ENV, "1").strip()
        try:
            return max(0, min(int(raw), 2))
        except ValueError:
            logger.warning("%s=%r 不是整数，回退为 1", _CONSISTENCY_MAX_RETRIES_ENV, raw)
            return 1

    @staticmethod
    def _build_audit_feedback(records: list[dict[str, Any]]) -> str:
        lines = [
            "论文一致性审校未通过，请根据以下审校问题修改论文，"
            "重新输出完整论文（不要省略参考文献）："
        ]
        for record in records:
            if record.get("passed"):
                continue
            lines.append(f"### {record.get('phase')}：{record.get('summary', '')}")
            for issue in record.get("issues") or []:
                message = issue.get("message", "")
                location = issue.get("location", "")
                prefix = f"[{issue.get('severity', 'warning')}]"
                if location:
                    lines.append(f"- {prefix} {message}（位置：{location}）")
                else:
                    lines.append(f"- {prefix} {message}")
        if len(lines) == 1:
            lines.append("- 请对照代码真实输出修正论文中的数值、公式与结论")
        return "\n".join(lines)

    async def _prepare_references(
        self,
        task_id: str,
        task: Task,
        analysis: Any,
        completed: list[str],
    ) -> str:
        """优先复用任务已保存的文献；全新运行时自动检索一次。"""
        papers = list(getattr(task, "literature", None) or [])
        if not papers and "modeling" not in completed:
            papers = await self._retrieve_literature(task_id, analysis)
        return self._format_references(papers)

    async def _retrieve_literature(
        self, task_id: str, analysis: Any
    ) -> list[dict[str, Any]]:
        """通过 OpenAlex 自动检索参考文献；超时或失败时降级为空列表。"""
        switch = os.getenv(_AUTO_LITERATURE_ENV, "1").strip().lower()
        if switch in ("0", "false", "off", "no"):
            return []
        query = self._literature_query(analysis)
        if not query:
            return []
        try:
            limit = max(1, min(int(os.getenv(_LITERATURE_LIMIT_ENV, "5")), 20))
        except ValueError:
            limit = 5
        try:
            timeout = max(1.0, float(os.getenv(_LITERATURE_TIMEOUT_ENV, "12")))
        except ValueError:
            timeout = 12.0
        try:
            from app.core.engine.literature import LiteratureSearch

            searcher = LiteratureSearch(email=self.config.openalex_email or None)
            papers = await asyncio.wait_for(
                searcher.search(query, limit=limit, source="openalex"),
                timeout=timeout,
            )
        except Exception as exc:
            logger.warning("自动文献检索失败（按空结果降级）: %s", exc)
            return []
        serialized: list[dict[str, Any]] = []
        seen_titles: set[str] = set()
        for paper in papers:
            data = self._paper_to_dict(paper)
            title = str(data.get("title", "") or "").strip()
            if not title or title.lower() in seen_titles:
                continue
            seen_titles.add(title.lower())
            serialized.append(data)
        if serialized:
            await self.events.publish(
                f"task:{task_id}:messages",
                DomainEvent(
                    type=EventType.LITERATURE,
                    task_id=task_id,
                    data={"papers": serialized},
                ),
            )
            await self._emit_log(
                task_id, "system", f"📚 自动检索到 {len(serialized)} 篇参考文献"
            )
        return serialized

    @staticmethod
    def _literature_query(analysis: Any) -> str:
        if not isinstance(analysis, dict):
            return ""
        keywords = analysis.get("literature_keywords")
        if isinstance(keywords, list):
            text = " ".join(str(item) for item in keywords if item).strip()
            if text:
                return text[:200]
        elif isinstance(keywords, str) and keywords.strip():
            return keywords.strip()[:200]

        parts: list[str] = []
        problem_type = str(analysis.get("problem_type", "") or "")
        for cn_type, en_keyword in _PROBLEM_TYPE_KEYWORDS.items():
            if cn_type in problem_type:
                parts.append(en_keyword)
                break
        if parts:
            return " ".join(parts)[:200]
        summary = str(analysis.get("problem_summary", "") or "")
        if summary and summary.isascii():
            return summary[:200]
        return ""

    @staticmethod
    def _paper_to_dict(paper: Any) -> dict[str, Any]:
        if isinstance(paper, dict):
            data = dict(paper)
        else:
            data = {
                "title": str(getattr(paper, "title", "") or ""),
                "authors": list(getattr(paper, "authors", []) or []),
                "year": getattr(paper, "year", 0) or 0,
                "abstract": str(getattr(paper, "abstract", "") or ""),
                "doi": str(getattr(paper, "doi", "") or ""),
                "url": str(getattr(paper, "url", "") or ""),
                "journal": str(getattr(paper, "journal", "") or ""),
                "citation_count": int(getattr(paper, "citation_count", 0) or 0),
                "source": str(getattr(paper, "source", "openalex") or "openalex"),
            }
        if "citations" not in data:
            data["citations"] = data.get("citation_count", 0)
        return data

    @staticmethod
    def _format_references(papers: list[Any]) -> str:
        lines: list[str] = []
        for index, paper in enumerate(papers, 1):
            data = paper if isinstance(paper, dict) else PipelineEngine._paper_to_dict(paper)
            title = str(data.get("title", "") or "").strip()
            if not title:
                continue
            authors = [str(author) for author in (data.get("authors") or []) if author]
            author_text = ", ".join(authors[:3]) if authors else "佚名"
            if len(authors) > 3:
                author_text += " 等"
            line = f"[{index}] {author_text}. {title}"
            journal = str(data.get("journal", "") or "")
            year = data.get("year") or ""
            doi = str(data.get("doi", "") or "")
            if journal:
                line += f"[J]. {journal}"
            if year:
                line += f", {year}"
            if doi:
                line += f". DOI: {doi}"
            lines.append(line)
        return "\n".join(lines)

    @staticmethod
    def _load_hil_stages() -> tuple[str, ...]:
        raw = os.getenv(_HIL_STAGES_ENV, "modeling")
        wanted = {item.strip().lower() for item in raw.split(",") if item.strip()}
        return tuple(stage for stage in _STAGE_ORDER if stage in wanted)

    @staticmethod
    def _hil_timeout() -> int:
        raw = os.getenv(_HIL_TIMEOUT_ENV, "300")
        try:
            return max(5, int(raw))
        except ValueError:
            logger.warning("%s=%r 不是整数，使用 300", _HIL_TIMEOUT_ENV, raw)
            return 300

    @staticmethod
    def _preview_json(value: Any) -> str:
        try:
            return json.dumps(value, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            return str(value)

    async def _hil_review(
        self,
        task_id: str,
        phase: str,
        agent_name: str,
        content: Any,
        regenerate: Callable[[str], Awaitable[Any]],
        ask: Callable[[str], Awaitable[str]],
        *,
        editable: bool = False,
        preview_fn: Callable[[Any], str] | None = None,
    ) -> Any:
        """等待人工审批；支持确认、编辑（仅论文）、重新生成、追问、中止。"""
        if not self._hil_enabled or phase not in self._hil_stages:
            return content

        options = ["confirm", "regenerate", "ask", "abort"]
        if editable:
            options.insert(1, "edit")
        phase_name = _PHASE_NAMES.get(phase, phase)
        question = f"请审阅{phase_name}结果，确认后继续下一步。"
        current = content
        timeout = self._hil_timeout()

        for _round in range(5):
            preview = preview_fn(current) if preview_fn else str(current)
            cp_id = hil_manager.create_checkpoint(
                phase=phase,
                agent=agent_name,
                question=question,
                preview=preview[:3000],
                options=options,
                timeout=timeout,
                task_id=task_id,
            )
            await self._set_status(task_id, TaskStatus.WAITING)
            await self._emit_log(task_id, "system", f"⏸️ 等待人工确认 [{phase}]")
            decision = await hil_manager.wait_for_decision(cp_id, timeout=timeout)
            action = decision.user_action if decision else DecisionAction.CONFIRM.value
            user_input = (decision.user_input or "").strip() if decision else ""
            await self._set_status(task_id, TaskStatus.RUNNING)
            await self._emit_log(task_id, "system", f"人工决策 [{phase}]: {action}")

            if action in (DecisionAction.CONFIRM.value, DecisionAction.SKIP.value):
                return current
            if action == DecisionAction.ABORT.value:
                raise HILAbortedError(phase)
            if action == DecisionAction.EDIT.value and editable:
                if user_input:
                    return user_input
                question = "未收到编辑内容，请重新选择并填写完整的替换文本。"
                continue
            if action == DecisionAction.REGENERATE.value:
                feedback = user_input or "请根据评审意见重新生成更完整、准确的结果。"
                current = await regenerate(feedback)
                question = f"已按反馈重新生成{phase_name}结果，请再次审阅确认。"
                continue
            if action == DecisionAction.ASK.value:
                if not user_input:
                    question = "未收到追问内容，请重新输入问题。"
                    continue
                answer = await ask(user_input)
                question = f"针对“{user_input}”的回答：\n{answer[:1500]}\n\n请继续审阅并决策。"
                continue
            question = f"未识别的决策 {action!r}，请重新选择。"

        logger.warning("HIL 审批超过最大轮次 [%s]，采用当前结果继续", task_id)
        return current

    @staticmethod
    def _read_checkpoint(task: Task) -> dict[str, Any]:
        """读取并校验任务断点，只接受已知阶段且保持固定顺序。"""
        raw = getattr(task, "checkpoint", None)
        if not isinstance(raw, dict):
            return {
                "completed_stages": [],
                "artifacts": {},
                "quality_records": [],
                "token_usage": {},
                "feedback": {},
            }
        raw_completed = raw.get("completed_stages")
        done = set(raw_completed) if isinstance(raw_completed, list) else set()
        raw_artifacts = raw.get("artifacts")
        raw_records = raw.get("quality_records")
        raw_usage = raw.get("token_usage")
        raw_feedback = raw.get("feedback")
        return {
            "completed_stages": [stage for stage in _STAGE_ORDER if stage in done],
            "artifacts": dict(raw_artifacts) if isinstance(raw_artifacts, dict) else {},
            "quality_records": list(raw_records) if isinstance(raw_records, list) else [],
            "token_usage": dict(raw_usage) if isinstance(raw_usage, dict) else {},
            "feedback": dict(raw_feedback) if isinstance(raw_feedback, dict) else {},
        }

    async def _save_stage(
        self,
        task_id: str,
        completed: list[str],
        artifacts: dict[str, Any],
        stage: str,
        value: Any,
    ) -> tuple[list[str], dict[str, Any]]:
        """阶段完成后发布 checkpoint 事件，由 TaskService 落库。"""
        new_completed = [*completed, stage]
        new_artifacts = {**artifacts, stage: value}
        checkpoint = {
            "completed_stages": new_completed,
            "artifacts": new_artifacts,
            "quality_records": self.quality.records_snapshot(),
            "token_usage": self._usage_snapshot(),
        }
        await self.events.publish(
            f"task:{task_id}:messages",
            DomainEvent(
                type=EventType.CHECKPOINT,
                task_id=task_id,
                data={"checkpoint": checkpoint},
            ),
        )
        await self._emit_log(task_id, "system", f"💾 阶段断点已保存: {stage}")
        return new_completed, new_artifacts

    def _create_agent_llm(self, agent_name: str) -> UsageTrackingLLM:
        """创建带重试/降级与 token 用量追踪的 LLM，按 Agent 累计。"""
        agent_config = self.config.agent(agent_name)
        adapters = build_llm_adapters(agent_config, create_llm)
        retries, delay = get_llm_retry_settings()
        if retries > 0 or len(adapters) > 1:
            llm = ResilientLLM(adapters, retries=retries, base_delay=delay)
        else:
            llm = adapters[0]
        return UsageTrackingLLM(
            llm,
            on_usage=lambda usage, name=agent_name: self._record_usage(name, usage),
        )

    def _record_usage(self, agent_name: str, usage: dict[str, int]) -> None:
        total = usage.get("total_tokens")
        if total is None:
            total = int(usage.get("prompt_tokens") or 0) + int(
                usage.get("completion_tokens") or 0
            )
        self._usage[agent_name] = self._usage.get(agent_name, 0) + int(total)

    def _load_usage(self, raw: dict[str, Any] | None) -> None:
        """恢复断点中的累计用量；非法值忽略。"""
        if not isinstance(raw, dict):
            return
        for name in _AGENT_NAMES:
            try:
                self._usage[name] = max(0, int(raw.get(name) or 0))
            except (TypeError, ValueError):
                self._usage[name] = 0

    def _usage_snapshot(self) -> dict[str, int]:
        snapshot = {name: int(self._usage.get(name, 0)) for name in _AGENT_NAMES}
        snapshot["total"] = sum(snapshot.values())
        return snapshot

    @staticmethod
    def _serialize_code_result(code_result: dict[str, Any]) -> dict[str, Any]:
        """把 SandboxResult dataclass 转为可 JSON 序列化的字典。"""
        exec_result = code_result.get("execution_result")
        if exec_result is not None and not isinstance(exec_result, dict):
            exec_result = {
                "success": bool(getattr(exec_result, "success", False)),
                "stdout": str(getattr(exec_result, "stdout", "") or ""),
                "stderr": str(getattr(exec_result, "stderr", "") or ""),
                "figures": list(getattr(exec_result, "figures", []) or []),
            }
        return {
            "code": code_result.get("code", ""),
            "language": code_result.get("language", "python"),
            "execution_result": exec_result,
        }

    async def _retrieve_rag_context(self, word: str) -> str:
        """RAG 建模知识检索；失败时降级为空上下文，不阻塞主线。"""
        try:
            from app.core.engine.rag import rag_engine

            await rag_engine.initialize()
            rag_docs = await rag_engine.search_for_modeling(word, top_k=3)
            if not rag_docs:
                return ""
            context = "\n".join(f"### {d['title']}\n{d['content'][:500]}" for d in rag_docs)
            logger.info("Pipeline RAG 检索完成 (%d 篇)", len(rag_docs))
            return context
        except Exception as e:
            logger.warning("Pipeline RAG 检索失败: %s", e)
            return ""

    async def _log_quality(self, task_id: str, record: dict[str, Any] | None) -> None:
        if record is None:
            return
        verdict = "通过" if record.get("passed") else "待改进"
        message = f"质量评估[{record.get('phase', '')}] {record.get('score', 0)}/100 · {verdict}"
        attempts = int(record.get("attempts") or 0)
        if attempts:
            message += f" · 自动修复 {attempts} 次"
        await self._emit_log(task_id, "system", message)

    @staticmethod
    def _extract_figures(exec_result: Any) -> list[str]:
        if exec_result is None:
            return []
        if hasattr(exec_result, "figures"):
            return list(exec_result.figures or [])
        if isinstance(exec_result, dict):
            return list(exec_result.get("figures") or [])
        return []

    async def _set_status(self, task_id: str, status: TaskStatus) -> None:
        await self.events.emit_status(task_id, status.value)

    async def _emit_progress(
        self, task_id: str, phase: str, value: float, msg: str
    ) -> None:
        await self.events.emit_progress(task_id, phase, value, msg)

    async def _emit_log(
        self, task_id: str, agent: str, content: str, level: str = "info"
    ) -> None:
        await self.events.emit_log(task_id, agent, content, level)
