"""测试 BaseAgent — 历史修剪 + LLM 调用"""

import pytest

from app.infrastructure.llm import LLMResponse


@pytest.mark.asyncio
async def test_history_trimming(coordinator):
    """测试超过 MAX_HISTORY 后历史被修剪"""
    # 模拟 LLM 返回内容
    coordinator.llm.chat.return_value = LLMResponse(content="test response")

    # 发送 15 轮对话（超过 MAX_HISTORY=10）
    for i in range(15):
        await coordinator.chat(f"msg {i}")

    # 历史不应超过 10 轮 = 20 条消息
    assert len(coordinator.history) <= 20
    # 最早的应该被裁剪掉了
    assert coordinator.history[0]["content"] != "msg 0"


@pytest.mark.asyncio
async def test_clear_history(coordinator):
    coordinator.history = [{"role": "user", "content": "test"}]
    coordinator.clear()
    assert len(coordinator.history) == 0


@pytest.mark.asyncio
async def test_coordinator_execute_returns_dict(coordinator):
    """测试 CoordinatorAgent 返回结构化 JSON"""
    coordinator.llm.chat.return_value = LLMResponse(
        content='{"problem_summary":"test","problem_type":"optimization","key_variables":["x"],"constraints":[],"objectives":[],"modeling_plan":["step1"],"data_requirements":"none","expected_output":"result"}'
    )
    result = await coordinator.execute(problem="测试问题")
    assert isinstance(result, dict)
    assert "problem_summary" in result
    assert result["problem_type"] == "optimization"


@pytest.mark.asyncio
async def test_coder_extract_code(coder):
    """测试 CoderAgent 代码提取"""
    coder.llm.chat.return_value = LLMResponse(
        content='这是代码说明\n```python\nprint("hello")\n```\n结束'
    )
    result = await coder.execute(model={}, analysis={}, language="python")
    assert 'print("hello")' in result["code"]


@pytest.mark.asyncio
async def test_writer_returns_markdown(writer):
    """测试 WriterAgent 返回 Markdown 论文"""
    writer.llm.chat.return_value = LLMResponse(
        content="# 摘要\n\n这是测试论文内容。\n\n## 模型建立\n\n数学公式..."
    )
    result = await writer.execute(analysis={}, model={}, problem="test")
    assert result["format"] == "markdown"
    assert "# 摘要" in result["paper_content"]


@pytest.mark.asyncio
async def test_writer_feedback_injected(writer):
    """质量门禁反馈必须出现在重新生成的用户消息中"""
    writer.llm.chat.return_value = LLMResponse(content="# 摘要\n论文")
    await writer.execute(analysis={}, model={}, problem="test", feedback="缺少摘要与参考文献")

    sent_message = writer.llm.chat.await_args.args[0][-1]["content"]
    assert "上一轮质量评审反馈" in sent_message
    assert "缺少摘要与参考文献" in sent_message


@pytest.mark.asyncio
async def test_coordinator_feedback_injected(coordinator):
    coordinator.llm.chat.return_value = LLMResponse(content='{"problem_summary":"x"}')
    await coordinator.execute(problem="test", feedback="缺少关键变量")

    sent_message = coordinator.llm.chat.await_args.args[0][-1]["content"]
    assert "缺少关键变量" in sent_message


@pytest.mark.asyncio
async def test_writer_passes_larger_output_budget(writer):
    writer.llm.chat.return_value = LLMResponse(content="# 摘要\n论文")
    await writer.execute(analysis={}, model={}, problem="test")
    assert writer.llm.chat.await_args.kwargs["max_tokens"] == 8192


@pytest.mark.asyncio
async def test_writer_prompt_lists_real_figures(writer):
    writer.llm.chat.return_value = LLMResponse(content="# 摘要\n论文")
    await writer.execute(analysis={}, model={}, problem="test", figures=["chart.png"])
    sent_message = writer.llm.chat.await_args.args[0][-1]["content"]
    assert "figures/chart.png" in sent_message


@pytest.mark.asyncio
async def test_writer_prompt_forbids_invented_figures(writer):
    writer.llm.chat.return_value = LLMResponse(content="# 摘要\n论文")
    await writer.execute(analysis={}, model={}, problem="test")
    sent_message = writer.llm.chat.await_args.args[0][-1]["content"]
    assert "请勿在论文中插入图片链接" in sent_message
