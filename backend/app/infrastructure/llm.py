"""统一 LLM 适配器 — 基于 litellm，实例级线程安全"""

import asyncio
import os
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace

from loguru import logger

from app.config import AgentConfig
from app.errors import LLMError

DEFAULT_TIMEOUT_SECONDS = 120.0
LLM_MAX_RETRIES_ENV = "MATHMODEL_LLM_MAX_RETRIES"
LLM_RETRY_DELAY_ENV = "MATHMODEL_LLM_RETRY_BASE_DELAY"
LLM_FALLBACK_MODELS_ENV = "MATHMODEL_LLM_FALLBACK_MODELS"

_NON_RETRYABLE_STATUS = {400, 401, 403, 404, 422}
_NON_RETRYABLE_MARKERS = (
    "401",
    "403",
    "invalid api key",
    "incorrect api key",
    "authentication",
    "unauthorized",
    "badrequest",
    "invalid_request",
    "model not found",
    "context_length_exceeded",
    "context length",
)


def is_retryable_llm_error(exc: Exception) -> bool:
    """判断 LLM 调用异常是否值得重试（瞬时网络/限流/服务端错误）。"""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        if status in _NON_RETRYABLE_STATUS:
            return False
        return status in (408, 409, 429) or status >= 500
    text = f"{type(exc).__name__} {exc}".lower()
    return not any(marker in text for marker in _NON_RETRYABLE_MARKERS)

# ── 类型 ──────────────────────────────────────────────


@dataclass
class LLMResponse:
    content: str
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    finish_reason: str = ""

    def __getitem__(self, key: str):
        """兼容旧代码字典式访问 resp['content']"""
        return getattr(self, key)

    def get(self, key: str, default=None):
        return getattr(self, key, default)


# ── 适配器 ────────────────────────────────────────────


class LLMAdapter:
    """LLM 统一适配器。

    特点：
    - 每次请求独立传递 api_key/api_base，不修改 litellm 全局状态
    - 支持流式和非流式
    - litellm 延迟导入（首次 import 较慢）
    """

    def __init__(self, config: AgentConfig):
        self.config = config
        self.model = config.to_litellm_model()

    @staticmethod
    def _get_litellm():
        import litellm

        return litellm

    async def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 4096,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        **kwargs,
    ) -> LLMResponse:
        """非流式聊天补全。

        Raises:
            LLMError: 响应缺少 choices
            Exception: 透传 litellm 调用异常（已记录日志）
        """
        litellm = self._get_litellm()
        try:
            resp = await litellm.acompletion(
                model=self.model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                api_key=self.config.api_key,
                api_base=self.config.base_url,
                timeout=timeout,
                **kwargs,
            )
            choices = getattr(resp, "choices", None) or []
            if not choices:
                raise LLMError(f"LLM 返回空 choices [{self.model}]", provider=self.model)
            choice = choices[0]
            message = getattr(choice, "message", None)
            # DeepSeek V4 等推理模型输出在 reasoning_content，需回退
            raw_content = getattr(message, "content", None) or ""
            reasoning = getattr(message, "reasoning_content", None)
            content = raw_content if raw_content else (reasoning or "")
            usage = getattr(resp, "usage", None)
            return LLMResponse(
                content=content,
                model=getattr(resp, "model", ""),
                usage={
                    "prompt_tokens": getattr(usage, "prompt_tokens", 0) if usage else 0,
                    "completion_tokens": getattr(usage, "completion_tokens", 0) if usage else 0,
                    "total_tokens": getattr(usage, "total_tokens", 0) if usage else 0,
                },
                finish_reason=str(getattr(choice, "finish_reason", "") or ""),
            )
        except Exception as e:
            logger.error(f"LLM 调用失败 [{self.model}]: {e}")
            raise

    async def chat_stream(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 4096,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        **kwargs,
    ) -> AsyncIterator[str]:
        """流式聊天补全；跳过不含 choices 的心跳块。"""
        litellm = self._get_litellm()
        try:
            resp = await litellm.acompletion(
                model=self.model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=True,
                api_key=self.config.api_key,
                api_base=self.config.base_url,
                timeout=timeout,
                **kwargs,
            )
            async for chunk in resp:
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue
                # DeepSeek V4 推理模型：content 为空时回退到 reasoning_content
                text = getattr(delta, "content", None) or ""
                if not text:
                    reasoning = getattr(delta, "reasoning_content", None)
                    text = reasoning or ""
                if text:
                    yield text
        except Exception as e:
            logger.error(f"LLM 流式调用失败 [{self.model}]: {e}")
            raise


# ── 用量追踪包装器 ─────────────────────────────────────


class UsageTrackingLLM:
    """包装 LLMAdapter，在每次非流式调用后回报 token 用量。

    Args:
        inner: 被包装的 LLMAdapter
        on_usage: 用量回调，接收 litellm usage 字典
    """

    def __init__(
        self,
        inner: LLMAdapter,
        on_usage: Callable[[dict[str, int]], None] | None = None,
    ) -> None:
        self._inner = inner
        self._on_usage = on_usage
        self.config = inner.config
        self.model = inner.model

    async def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 4096,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        **kwargs,
    ) -> LLMResponse:
        """调用底层 chat，并在返回后上报 usage。"""
        resp = await self._inner.chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            **kwargs,
        )
        if self._on_usage is not None:
            try:
                self._on_usage(resp.usage or {})
            except Exception as exc:
                logger.warning("Token 用量统计回调失败: %s", exc)
        return resp

    async def chat_stream(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 4096,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        **kwargs,
    ) -> AsyncIterator[str]:
        """流式透传（当前仅统计非流式调用的 token 用量）。"""
        async for chunk in self._inner.chat_stream(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            **kwargs,
        ):
            yield chunk


class ResilientLLM:
    """带重试与多模型降级的 LLM 包装器。

    Args:
        adapters: 按尝试顺序排列的底层适配器（主模型在前，降级模型在后）
        retries: 每个模型失败后的额外重试次数（0 表示每个模型只试一次）
        base_delay: 指数退避基础秒数（带随机抖动）
        sleep_fn: 可注入的 sleep（测试用）
    """

    def __init__(
        self,
        adapters: list[LLMAdapter],
        *,
        retries: int = 1,
        base_delay: float = 1.0,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        if not adapters:
            raise ValueError("ResilientLLM 至少需要一个底层适配器")
        self._adapters = adapters
        self._retries = max(0, int(retries))
        self._base_delay = max(0.0, float(base_delay))
        self._sleep = sleep_fn or asyncio.sleep
        self.config = adapters[0].config
        self.model = adapters[0].model

    def _delay(self, attempt: int) -> float:
        if self._base_delay <= 0:
            return 0.0
        return self._base_delay * (2**attempt) * (0.5 + random.random())

    async def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 4096,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        **kwargs,
    ) -> LLMResponse:
        """按“主模型多次重试 → 降级模型多次重试”的顺序调用。"""
        last_exc: Exception | None = None
        for adapter in self._adapters:
            for attempt in range(self._retries + 1):
                try:
                    return await adapter.chat(
                        messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        timeout=timeout,
                        **kwargs,
                    )
                except Exception as exc:
                    last_exc = exc
                    if not is_retryable_llm_error(exc):
                        raise
                    if attempt < self._retries:
                        delay = self._delay(attempt)
                        logger.warning(
                            "LLM 调用失败 [%s]，%.1fs 后重试 (%d/%d): %s",
                            adapter.model or self.model,
                            delay,
                            attempt + 1,
                            self._retries,
                            exc,
                        )
                        await self._sleep(delay)
                    else:
                        logger.warning("LLM 模型失败 [%s]: %s", adapter.model or self.model, exc)
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("ResilientLLM 没有可用的底层适配器")

    async def chat_stream(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 4096,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        **kwargs,
    ) -> AsyncIterator[str]:
        """流式调用：仅在尚未产出任何内容时允许降级到下一个模型。"""
        last_exc: Exception | None = None
        for index, adapter in enumerate(self._adapters):
            yielded = False
            try:
                async for chunk in adapter.chat_stream(
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=timeout,
                    **kwargs,
                ):
                    yielded = True
                    yield chunk
                return
            except Exception as exc:
                last_exc = exc
                if yielded or not is_retryable_llm_error(exc):
                    raise
                logger.warning(
                    "LLM 流式调用失败 [%s]，尝试降级模型: %s",
                    adapter.model or self.model,
                    exc,
                )
                if index < len(self._adapters) - 1:
                    await self._sleep(self._delay(0))
        if last_exc is not None:
            raise last_exc


def get_llm_retry_settings() -> tuple[int, float]:
    """读取重试配置环境变量，返回 (每个模型的额外重试次数, 退避基础秒数)。"""
    raw_retries = os.getenv(LLM_MAX_RETRIES_ENV, "1").strip()
    try:
        retries = max(0, min(int(raw_retries), 5))
    except ValueError:
        logger.warning("%s=%r 不是整数，回退为 1", LLM_MAX_RETRIES_ENV, raw_retries)
        retries = 1
    raw_delay = os.getenv(LLM_RETRY_DELAY_ENV, "1.0").strip()
    try:
        delay = max(0.0, min(float(raw_delay), 30.0))
    except ValueError:
        logger.warning("%s=%r 不是数字，回退为 1.0", LLM_RETRY_DELAY_ENV, raw_delay)
        delay = 1.0
    return retries, delay


def build_llm_adapters(
    config: AgentConfig,
    factory: Callable[[AgentConfig], LLMAdapter],
) -> list[LLMAdapter]:
    """按主模型 + MATHMODEL_LLM_FALLBACK_MODELS 构建适配器列表（去重）。"""
    adapters = [factory(config)]
    seen = {config.model_id}
    raw_models = os.getenv(LLM_FALLBACK_MODELS_ENV, "")
    for item in raw_models.split(","):
        model_id = item.strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        adapters.append(factory(replace(config, model_id=model_id)))
    return adapters


# ── 工厂 ──────────────────────────────────────────────


def create_llm(config: AgentConfig) -> LLMAdapter:
    """从 AgentConfig 创建 LLM 适配器"""
    return LLMAdapter(config)
