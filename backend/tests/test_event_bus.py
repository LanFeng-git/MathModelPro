"""测试 EventBus — 发布/订阅正确性"""

import pytest

from app.infrastructure.events import DomainEvent, EventBus, EventType


@pytest.mark.asyncio
async def test_memory_pub_sub():
    bus = EventBus()
    received = []

    async def handler(event):
        received.append(event)

    await bus.subscribe("test:channel", handler)
    await bus.publish(
        "test:channel",
        DomainEvent(
            type=EventType.PROGRESS,
            task_id="task-1",
            data={"phase": "coding"},
        ),
    )

    assert len(received) == 1
    assert received[0].task_id == "task-1"
    assert received[0].data["phase"] == "coding"


@pytest.mark.asyncio
async def test_multiple_handlers():
    bus = EventBus()
    results = []

    async def h1(event):
        results.append(("h1", event.task_id))

    async def h2(event):
        results.append(("h2", event.task_id))

    await bus.subscribe("ch", h1)
    await bus.subscribe("ch", h2)
    await bus.publish("ch", DomainEvent(type=EventType.LOG, task_id="t"))

    assert len(results) == 2


@pytest.mark.asyncio
async def test_emit_progress():
    bus = EventBus()
    events = []

    async def handler(e):
        events.append(e)

    await bus.subscribe("task:t1:progress", handler)
    await bus.emit_progress("t1", "coding", 50, "compiling")

    assert len(events) == 1
    assert events[0].data["phase"] == "coding"
    assert events[0].data["value"] == 50


@pytest.mark.asyncio
async def test_unsubscribe_removes_only_target_handler():
    bus = EventBus()
    received = []

    async def h1(event):
        received.append("h1")

    async def h2(event):
        received.append("h2")

    await bus.subscribe("ch", h1)
    await bus.subscribe("ch", h2)
    assert await bus.subscriber_count("ch") == 2

    assert await bus.unsubscribe("ch", h1) is True
    assert await bus.unsubscribe("ch", h1) is False
    assert await bus.subscriber_count("ch") == 1

    await bus.publish("ch", DomainEvent(type=EventType.LOG, task_id="t"))
    assert received == ["h2"]

    assert await bus.unsubscribe("ch", h2) is True
    assert await bus.subscriber_count("ch") == 0


@pytest.mark.asyncio
async def test_failing_handler_does_not_block_others(caplog):
    bus = EventBus()
    received = []

    async def broken(event):
        raise RuntimeError("handler boom")

    async def healthy(event):
        received.append(event.task_id)

    await bus.subscribe("ch", broken)
    await bus.subscribe("ch", healthy)

    with caplog.at_level("ERROR", logger="EventBus"):
        await bus.publish("ch", DomainEvent(type=EventType.LOG, task_id="t1"))

    assert received == ["t1"]
    assert "事件处理器执行失败" in caplog.text


@pytest.mark.asyncio
async def test_emit_status_publishes_memory_and_redis():
    class FakeRedis:
        def __init__(self):
            self.published = []

        async def publish(self, channel, payload):
            self.published.append((channel, payload))

    redis = FakeRedis()
    bus = EventBus(redis_manager=redis)
    received = []

    async def handler(event):
        received.append(event)

    await bus.subscribe("task:t1:messages", handler)
    await bus.emit_status("t1", "completed")

    assert len(received) == 1
    assert received[0].type == EventType.STATUS_CHANGE
    assert received[0].data == {"status": "completed"}
    assert redis.published == [
        ("task:t1:messages", {"type": "status", "data": {"status": "completed"}})
    ]
