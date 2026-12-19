"""测试 LLMAdapter — Mock litellm，无需真实 API 调用"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.config import AgentConfig
from app.errors import LLMError
from app.infrastructure.llm import (
    LLM_FALLBACK_MODELS_ENV,
    LLM_MAX_RETRIES_ENV,
    LLM_RETRY_DELAY_ENV,
    LLMAdapter,
    LLMResponse,
    ResilientLLM,
    UsageTrackingLLM,
    build_llm_adapters,
    get_llm_retry_settings,
    is_retryable_llm_error,
)


def make_mock_litellm_response(
    content="Hello!", model="test-model", prompt_tokens=10, completion_tokens=5
):
    """创建一个模拟的 litellm ModelResponse 对象"""

    class MockMessage:
        def __init__(self, content):
            self.content = content

    class MockChoice:
        def __init__(self, content):
            self.message = MockMessage(content)

    class MockUsage:
        def __init__(self, pt, ct):
            self.prompt_tokens = pt
            self.completion_tokens = ct
            self.total_tokens = pt + ct

    class MockResponse:
        def __init__(self, content, model, pt, ct):
            self.choices = [MockChoice(content)]
            self.model = model
            self.usage = MockUsage(pt, ct)

    return MockResponse(content, model, prompt_tokens, completion_tokens)


@pytest.fixture
def config():
    return AgentConfig(
        api_key="sk-test",
        base_url="https://api.test.com",
        model_id="test-model",
    )


@pytest.fixture
def adapter(config):
    return LLMAdapter(config)


class TestLLMAdapter:
    @pytest.mark.asyncio
    async def test_chat_returns_llm_response(self, adapter):
        """验证 chat 返回 LLMResponse 类型"""
        mock_resp = make_mock_litellm_response(content="Hello!")
        with patch.object(adapter, "_get_litellm") as mock_get:
            mock_litellm = MagicMock()
            mock_litellm.acompletion = AsyncMock(return_value=mock_resp)
            mock_get.return_value = mock_litellm

            result = await adapter.chat(messages=[{"role": "user", "content": "Hi"}])
            assert isinstance(result, LLMResponse)
            assert result.content == "Hello!"
            assert result.model == "test-model"

    @pytest.mark.asyncio
    async def test_chat_dict_access_compat(self, adapter):
        """验证 LLMResponse 兼容字典式访问"""
        mock_resp = make_mock_litellm_response(content="test")
        with patch.object(adapter, "_get_litellm") as mock_get:
            mock_litellm = MagicMock()
            mock_litellm.acompletion = AsyncMock(return_value=mock_resp)
            mock_get.return_value = mock_litellm

            result = await adapter.chat(messages=[{"role": "user", "content": "x"}])
            assert result["content"] == "test"
            assert result.get("content") == "test"
            assert result.get("nonexistent", "default") == "default"

    @pytest.mark.asyncio
    async def test_chat_empty_content(self, adapter):
        """验证空响应处理"""
        mock_resp = make_mock_litellm_response(content="")
        with patch.object(adapter, "_get_litellm") as mock_get:
            mock_litellm = MagicMock()
            mock_litellm.acompletion = AsyncMock(return_value=mock_resp)
            mock_get.return_value = mock_litellm

            result = await adapter.chat(messages=[{"role": "user", "content": "x"}])
            assert result.content == ""

    @pytest.mark.asyncio
    async def test_chat_passes_config(self, adapter):
        """验证 adapter 传递 api_key 和 api_base 给 litellm"""
        mock_resp = make_mock_litellm_response(content="ok")
        with patch.object(adapter, "_get_litellm") as mock_get:
            mock_litellm = MagicMock()
            mock_litellm.acompletion = AsyncMock(return_value=mock_resp)
            mock_get.return_value = mock_litellm

            await adapter.chat(messages=[{"role": "user", "content": "x"}])

            call_kwargs = mock_litellm.acompletion.call_args.kwargs
            assert call_kwargs["api_key"] == "sk-test"
            assert call_kwargs["api_base"] == "https://api.test.com"
            assert "model" in call_kwargs

    @pytest.mark.asyncio
    async def test_chat_passes_default_timeout(self, adapter):
        """验证 chat 默认向 litellm 传递 120s 超时"""
        mock_resp = make_mock_litellm_response(content="ok")
        with patch.object(adapter, "_get_litellm") as mock_get:
            mock_litellm = MagicMock()
            mock_litellm.acompletion = AsyncMock(return_value=mock_resp)
            mock_get.return_value = mock_litellm

            await adapter.chat(messages=[{"role": "user", "content": "x"}])

            assert mock_litellm.acompletion.call_args.kwargs["timeout"] == 120.0

    @pytest.mark.asyncio
    async def test_chat_custom_timeout(self, adapter):
        """验证调用方可以覆盖超时时间"""
        mock_resp = make_mock_litellm_response(content="ok")
        with patch.object(adapter, "_get_litellm") as mock_get:
            mock_litellm = MagicMock()
            mock_litellm.acompletion = AsyncMock(return_value=mock_resp)
            mock_get.return_value = mock_litellm

            await adapter.chat(
                messages=[{"role": "user", "content": "x"}],
                timeout=5.0,
            )

            assert mock_litellm.acompletion.call_args.kwargs["timeout"] == 5.0

    @pytest.mark.asyncio
    async def test_chat_empty_choices_raises_llm_error(self, adapter):
        """验证 choices 为空时抛出受控异常而不是 IndexError"""
        empty_resp = SimpleNamespace(choices=[], model="test-model", usage=None)
        with patch.object(adapter, "_get_litellm") as mock_get:
            mock_litellm = MagicMock()
            mock_litellm.acompletion = AsyncMock(return_value=empty_resp)
            mock_get.return_value = mock_litellm

            with pytest.raises(LLMError, match="空 choices"):
                await adapter.chat(messages=[{"role": "user", "content": "x"}])

    @pytest.mark.asyncio
    async def test_chat_stream_skips_empty_choices(self, adapter):
        """验证流式响应中心跳空块被跳过，不影响后续文本"""
        first = SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="你"))]
        )
        heartbeat = SimpleNamespace(choices=[])
        second = SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="好"))]
        )

        async def fake_stream():
            for chunk in (first, heartbeat, second):
                yield chunk

        with patch.object(adapter, "_get_litellm") as mock_get:
            mock_litellm = MagicMock()
            mock_litellm.acompletion = AsyncMock(return_value=fake_stream())
            mock_get.return_value = mock_litellm

            texts = [text async for text in adapter.chat_stream(messages=[])]

            assert texts == ["你", "好"]
            call_kwargs = mock_litellm.acompletion.call_args.kwargs
            assert call_kwargs["stream"] is True
            assert call_kwargs["timeout"] == 120.0

    @pytest.mark.asyncio
    async def test_chat_captures_finish_reason(self, adapter):
        resp = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="partial", reasoning_content=None),
                    finish_reason="length",
                )
            ],
            model="test-model",
            usage=None,
        )
        with patch.object(adapter, "_get_litellm") as mock_get:
            mock_litellm = MagicMock()
            mock_litellm.acompletion = AsyncMock(return_value=resp)
            mock_get.return_value = mock_litellm

            result = await adapter.chat(messages=[{"role": "user", "content": "x"}])
            assert result.finish_reason == "length"


class TestUsageTrackingLLM:
    @pytest.mark.asyncio
    async def test_chat_reports_usage_and_forwards_timeout(self):
        inner = MagicMock()
        inner.config = AgentConfig(api_key="sk-test")
        inner.model = "fake-model"
        inner.chat = AsyncMock(
            return_value=LLMResponse(
                content="ok",
                usage={"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10},
            )
        )
        seen = []
        wrapper = UsageTrackingLLM(inner, on_usage=seen.append)

        result = await wrapper.chat([{"role": "user", "content": "hi"}], timeout=5.0)

        assert result.content == "ok"
        assert seen == [{"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10}]
        assert inner.chat.await_args.kwargs["timeout"] == 5.0

    @pytest.mark.asyncio
    async def test_stream_passthrough(self):
        inner = MagicMock()
        inner.config = AgentConfig(api_key="sk-test")
        inner.model = "fake-model"

        async def fake_stream():
            yield "a"
            yield "b"

        inner.chat_stream = MagicMock(return_value=fake_stream())
        wrapper = UsageTrackingLLM(inner, on_usage=lambda usage: pytest.fail("不应统计流式用量"))
        chunks = [
            chunk
            async for chunk in wrapper.chat_stream([{"role": "user", "content": "x"}])
        ]
        assert chunks == ["a", "b"]

    @pytest.mark.asyncio
    async def test_usage_callback_error_does_not_break_chat(self):
        inner = MagicMock()
        inner.config = AgentConfig(api_key="sk-test")
        inner.model = "fake-model"
        inner.chat = AsyncMock(
            return_value=LLMResponse(content="ok", usage={"total_tokens": 1})
        )

        def broken_callback(usage):
            raise RuntimeError("stat failed")

        wrapper = UsageTrackingLLM(inner, on_usage=broken_callback)
        result = await wrapper.chat([{"role": "user", "content": "x"}])
        assert result.content == "ok"


class _FailingAdapter:
    def __init__(self, exc, model="flaky"):
        self.config = AgentConfig(api_key="sk-test", model_id=model)
        self.model = model
        self.calls = 0
        self.exc = exc

    async def chat(self, messages, **kwargs):
        self.calls += 1
        raise self.exc

    async def chat_stream(self, messages, **kwargs):
        self.calls += 1
        raise self.exc
        yield "unreachable"


class _FlakyAdapter:
    def __init__(self, failures, model="flaky"):
        self.config = AgentConfig(api_key="sk-test", model_id=model)
        self.model = model
        self.calls = 0
        self.failures = failures

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.calls <= self.failures:
            raise TimeoutError("temporary timeout")
        return LLMResponse(content="ok", model=self.model, usage={"total_tokens": 5})


class TestResilientLLM:
    @pytest.mark.asyncio
    async def test_retries_retryable_error_then_succeeds(self):
        adapter = _FlakyAdapter(failures=2)
        sleeps = []

        async def fake_sleep(delay):
            sleeps.append(delay)

        wrapper = ResilientLLM([adapter], retries=2, base_delay=1.0, sleep_fn=fake_sleep)
        resp = await wrapper.chat([{"role": "user", "content": "x"}])

        assert resp.content == "ok"
        assert adapter.calls == 3
        assert len(sleeps) == 2

    @pytest.mark.asyncio
    async def test_non_retryable_error_fails_fast(self):
        class AuthError(Exception):
            status_code = 401

        adapter = _FailingAdapter(AuthError("invalid api key"))
        sleeps = []

        async def fake_sleep(delay):
            sleeps.append(delay)

        wrapper = ResilientLLM([adapter], retries=3, base_delay=1.0, sleep_fn=fake_sleep)
        with pytest.raises(AuthError):
            await wrapper.chat([{"role": "user", "content": "x"}])
        assert adapter.calls == 1
        assert sleeps == []

    @pytest.mark.asyncio
    async def test_falls_back_to_next_model(self):
        primary = _FailingAdapter(TimeoutError("primary timeout"), model="primary")
        fallback = _FlakyAdapter(failures=0, model="fallback")

        async def fake_sleep(delay):
            pass

        wrapper = ResilientLLM(
            [primary, fallback], retries=1, base_delay=0.0, sleep_fn=fake_sleep
        )
        resp = await wrapper.chat([{"role": "user", "content": "x"}])

        assert resp.model == "fallback"
        assert primary.calls == 2  # 主模型 1 次 + 1 次重试
        assert fallback.calls == 1

    @pytest.mark.asyncio
    async def test_all_attempts_fail_raises_last_error(self):
        adapter = _FailingAdapter(TimeoutError("still down"))

        async def fake_sleep(delay):
            pass

        wrapper = ResilientLLM([adapter], retries=2, base_delay=0.0, sleep_fn=fake_sleep)
        with pytest.raises(TimeoutError, match="still down"):
            await wrapper.chat([{"role": "user", "content": "x"}])
        assert adapter.calls == 3

    @pytest.mark.asyncio
    async def test_stream_falls_back_before_first_chunk(self):
        primary = _FailingAdapter(TimeoutError("stream timeout"), model="primary")

        class GoodStreamAdapter:
            config = AgentConfig(api_key="sk-test", model_id="fallback")
            model = "fallback"

            async def chat_stream(self, messages, **kwargs):
                yield "a"
                yield "b"

        async def fake_sleep(delay):
            pass

        wrapper = ResilientLLM(
            [primary, GoodStreamAdapter()], retries=0, base_delay=0.0, sleep_fn=fake_sleep
        )
        chunks = [c async for c in wrapper.chat_stream([{"role": "user", "content": "x"}])]
        assert chunks == ["a", "b"]
        assert primary.calls == 1


class TestLLMRetrySettings:
    def test_defaults(self, monkeypatch):
        monkeypatch.delenv(LLM_MAX_RETRIES_ENV, raising=False)
        monkeypatch.delenv(LLM_RETRY_DELAY_ENV, raising=False)
        assert get_llm_retry_settings() == (1, 1.0)

    def test_invalid_env_falls_back(self, monkeypatch):
        monkeypatch.setenv(LLM_MAX_RETRIES_ENV, "bad")
        monkeypatch.setenv(LLM_RETRY_DELAY_ENV, "bad")
        assert get_llm_retry_settings() == (1, 1.0)

    def test_clamps_extreme_values(self, monkeypatch):
        monkeypatch.setenv(LLM_MAX_RETRIES_ENV, "99")
        monkeypatch.setenv(LLM_RETRY_DELAY_ENV, "999")
        assert get_llm_retry_settings() == (5, 30.0)

    def test_fallback_models_deduplicated(self, monkeypatch):
        monkeypatch.setenv(
            LLM_FALLBACK_MODELS_ENV, "fallback-a, primary, fallback-a, fallback-b"
        )
        config = AgentConfig(api_key="sk-test", model_id="primary")
        seen = []

        def factory(cfg):
            seen.append(cfg.model_id)
            return cfg

        adapters = build_llm_adapters(config, factory)
        assert [a.model_id for a in adapters] == ["primary", "fallback-a", "fallback-b"]
        assert seen == ["primary", "fallback-a", "fallback-b"]
        assert config.model_id == "primary"

    def test_classification(self):
        class StatusError(Exception):
            def __init__(self, code):
                self.status_code = code
                super().__init__(f"status {code}")

        assert is_retryable_llm_error(TimeoutError("x")) is True
        assert is_retryable_llm_error(StatusError(429)) is True
        assert is_retryable_llm_error(StatusError(503)) is True
        assert is_retryable_llm_error(StatusError(401)) is False
        assert is_retryable_llm_error(StatusError(400)) is False
