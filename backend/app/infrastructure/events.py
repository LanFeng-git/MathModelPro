"""事件总线 — 发布/订阅，桥接 redis_manager 实现跨进程通知"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from app.domain import DomainEvent, EventType

if TYPE_CHECKING:
    from app.services.redis_manager import RedisManager

logger = logging.getLogger("EventBus")

# 回调类型
EventHandler = Callable[[DomainEvent], Awaitable[None]]


class EventBus:
    """事件总线。

    - 内存模式：始终可用的 in-memory pub/sub
    - 桥接模式：注入 redis_manager 后，同时发布到 Redis（供 WebSocket 等跨进程订阅）
    """

    def __init__(self, redis_manager: "RedisManager | None" = None):
        self._redis_manager = redis_manager
        self._handlers: dict[str, list[EventHandler]] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, channel: str, handler: EventHandler) -> None:
        """订阅频道"""
        async with self._lock:
            if channel not in self._handlers:
                self._handlers[channel] = []
            self._handlers[channel].append(handler)

    async def unsubscribe(self, channel: str, handler: EventHandler) -> bool:
        """取消订阅。

        Args:
            channel: 频道名
            handler: 订阅时传入的回调

        Returns:
            是否成功移除该回调
        """
        async with self._lock:
            handlers = self._handlers.get(channel)
            if not handlers or handler not in handlers:
                return False
            handlers.remove(handler)
            if not handlers:
                del self._handlers[channel]
            return True

    async def subscriber_count(self, channel: str) -> int:
        """返回频道当前的订阅者数量（用于诊断和测试）"""
        async with self._lock:
            return len(self._handlers.get(channel, ()))

    async def publish(self, channel: str, event: DomainEvent) -> None:
        """发布事件到频道（仅内存订阅者；跨进程桥接在 emit_* 中处理）"""
        handlers = list(self._handlers.get(channel, ()))
        if not handlers:
            return
        results = await asyncio.gather(*(h(event) for h in handlers), return_exceptions=True)
        for handler, result in zip(handlers, results, strict=True):
            if isinstance(result, BaseException):
                logger.error(
                    "事件处理器执行失败 (channel=%s, handler=%r): %s",
                    channel,
                    handler,
                    result,
                    exc_info=result,
                )

    async def emit_progress(
        self, task_id: str, phase: str, value: float, message: str = ""
    ) -> None:
        """快捷方法：发送进度事件（同时桥接到 redis_manager）"""
        await self.publish(
            f"task:{task_id}:progress",
            DomainEvent(
                type=EventType.PROGRESS,
                task_id=task_id,
                data={"phase": phase, "value": value, "message": message},
            ),
        )
        # 桥接到 redis_manager，供 WebSocket 订阅者接收
        if self._redis_manager:
            phase_weights = {"analysis": 0, "modeling": 25, "coding": 50, "paper": 75}
            base = phase_weights.get(phase, 0)
            overall = base + value * 0.25
            try:
                await self._redis_manager.publish(
                    f"task:{task_id}:progress",
                    {
                        "type": "progress",
                        "data": {
                            "overall_progress": round(overall, 1),
                            "phases": {phase: value},
                            "agents": {},
                        },
                    },
                )
            except Exception as e:
                logger.warning("redis_manager 桥接失败 (progress): %s", e)

    async def emit_status(self, task_id: str, status: str) -> None:
        """发布状态变更事件：内存订阅者负责落库，Redis 桥接供前端实时更新。"""
        await self.publish(
            f"task:{task_id}:messages",
            DomainEvent(
                type=EventType.STATUS_CHANGE,
                task_id=task_id,
                data={"status": status},
            ),
        )
        if self._redis_manager:
            try:
                await self._redis_manager.publish(
                    f"task:{task_id}:messages",
                    {"type": "status", "data": {"status": status}},
                )
            except Exception as e:
                logger.warning("redis_manager 桥接失败 (status): %s", e)

    async def emit_log(
        self, task_id: str, agent: str, content: str, level: str = "info"
    ) -> None:
        """快捷方法：发送日志事件（同时桥接到 redis_manager）"""
        await self.publish(
            f"task:{task_id}:messages",
            DomainEvent(
                type=EventType.LOG,
                task_id=task_id,
                data={"agent": agent, "content": content, "level": level},
            ),
        )
        # 桥接到 redis_manager，供 WebSocket 订阅者接收
        if self._redis_manager:
            try:
                await self._redis_manager.publish(
                    f"task:{task_id}:messages",
                    {"content": content, "agent": agent, "type": level},
                )
            except Exception as e:
                logger.warning("redis_manager 桥接失败 (log): %s", e)


# ── 全局实例 ──────────────────────────────────────────

_event_bus: EventBus | None = None


def get_event_bus() -> EventBus:
    """获取全局 EventBus 单例（自动注入 redis_manager）"""
    global _event_bus
    if _event_bus is None:
        from app.services.redis_manager import redis_manager

        _event_bus = EventBus(redis_manager=redis_manager)
    return _event_bus
