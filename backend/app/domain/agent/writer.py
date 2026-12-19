"""论文手 Agent — 撰写数学建模论文"""

import json
from typing import Any  # noqa: F401 — 在 _get_val 类型标注中使用

from .base import BaseAgent, with_feedback

WRITER_PROMPT = """你是一位数学建模竞赛论文写作专家（Writer）。
根据问题分析、数学模型和代码结果，撰写一篇完整的数学建模论文。

## 论文结构
1. **摘要** — 问题背景、方法概述、主要结果（300字以内）
2. **问题重述** — 对原问题的理解和分析
3. **模型假设** — 列出所有模型假设及理由
4. **符号说明** — 所有变量和参数的定义
5. **模型建立与求解** — 核心内容，详细描述建模过程和求解方法
6. **结果分析** — 数值结果、图表分析、灵敏度分析
7. **模型评价与推广** — 优缺点和改进方向
8. **参考文献** — 列出引用的文献

## 格式要求
- 使用 Markdown 格式
- 数学公式使用 LaTeX 格式（$...$ 或 $$...$$）
- 图表位置用 ![](figures/xxx.png) 标记
- 语言要与用户问题一致

## 输出
直接输出完整的 Markdown 论文，不需要 JSON 包裹。"""


class WriterAgent(BaseAgent):
    max_tokens = 8192  # 论文较长，4096 容易在参考文献中途被截断

    @property
    def system_prompt(self) -> str:
        return WRITER_PROMPT

    async def execute(self, **context) -> dict[str, Any]:
        analysis = context.get("analysis", {})
        model = context.get("model", {})
        code_result = context.get("code_result", {})
        problem = context.get("problem", "")
        template = context.get("template", "cumcm")

        # 构建丰富的上下文
        sections = [
            f"## 原问题\n{problem}",
            f"## 问题分析\n{json.dumps(analysis, ensure_ascii=False, indent=2)}",
            f"## 数学模型\n{json.dumps(model, ensure_ascii=False, indent=2)}",
        ]

        # 兼容 dict 和 SandboxResult dataclass 的属性访问
        def _get_val(obj: Any, key: str) -> str:
            """安全获取字段值，兼容 dict 和 dataclass。"""
            if obj is None:
                return ""
            if isinstance(obj, dict):
                return str(obj.get(key, ""))
            val = getattr(obj, key, None)
            return str(val) if val else ""

        stdout = _get_val(code_result, "stdout")
        stderr = _get_val(code_result, "stderr")
        if stdout:
            sections.append(f"## 计算结果\n```\n{stdout}\n```")
        if stderr:
            sections.append(f"## 运行日志\n```\n{stderr}\n```")

        references = str(context.get("references", "") or "").strip()
        if references:
            sections.append(
                "## 可引用参考文献（正文中必须用 [1]、[2] 形式标注引用，"
                "且只能引用本列表中的文献）\n"
                + references
            )

        figures = [str(name) for name in (context.get("figures") or []) if name]
        if figures:
            rendered_figures = "\n".join(f"- ![](figures/{name})" for name in figures)
            sections.append(
                "## 已生成图表（只能引用以下真实存在的图片，禁止编造其他图片路径）\n"
                + rendered_figures
            )
        else:
            sections.append(
                "## 已生成图表\n本次运行没有生成任何图表；"
                "请勿在论文中插入图片链接、图编号，或声称存在图表。"
            )

        user_msg = f"请根据以下信息撰写数学建模论文（模板：{template}）：\n\n" + "\n\n".join(
            sections
        )
        user_msg = with_feedback(user_msg, context.get("feedback", ""))
        resp = await self.chat(user_msg)

        return {
            "paper_content": resp.content,
            "format": "markdown",
            "finish_reason": resp.finish_reason,
        }
