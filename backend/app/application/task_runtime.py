"""进程内任务执行登记表 — 保存后台协程句柄，供暂停/取消使用。

TaskService 由 FastAPI 依赖工厂按请求创建，因此运行中的协程句柄必须存放在
与请求生命周期无关的登记表中，否则后续请求无法取消先前后台任务。
"""

import asyncio


class TaskExecutionRegistry:
    """任务 ID 到后台 asyncio.Task 的映射。

    所有方法都是同步的、在事件循环线程内执行，不涉及跨线程共享。
    测试可传入独立实例以隔离状态。
    """

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cleanups: set[asyncio.Task[None]] = set()

    def register(self, task_id: str, task: asyncio.Task[None]) -> None:
        """登记后台任务。同一任务 ID 已有活跃协程时抛出 RuntimeError。"""
        existing = self._tasks.get(task_id)
        if existing is not None and not existing.done():
            raise RuntimeError(f"任务 {task_id} 已有运行中的后台协程")
        self._tasks[task_id] = task

    def get(self, task_id: str) -> asyncio.Task[None] | None:
        """返回后台任务句柄（可能已结束，调用方需检查 done()）。"""
        return self._tasks.get(task_id)

    def is_active(self, task_id: str) -> bool:
        """任务是否有尚未结束的后台协程"""
        task = self._tasks.get(task_id)
        if task is None:
            return False
        if task.done():
            self._tasks.pop(task_id, None)
            return False
        return True

    def cancel(self, task_id: str) -> bool:
        """请求取消后台任务，返回是否实际发出了取消请求。"""
        task = self._tasks.get(task_id)
        if task is None or task.done():
            self._tasks.pop(task_id, None)
            return False
        task.cancel()
        return True

    def discard(self, task_id: str, task: asyncio.Task[None]) -> None:
        """仅当登记表中仍是该协程时移除，避免误删后续重跑的新句柄。"""
        if self._tasks.get(task_id) is task:
            del self._tasks[task_id]

    def track_cleanup(self, task: asyncio.Task[None]) -> None:
        """持有收尾协程的强引用，完成后自动释放。"""
        self._cleanups.add(task)
        task.add_done_callback(self._cleanups.discard)

    def clear(self) -> None:
        """清空登记表（仅测试或进程关闭时使用，不负责取消协程）。"""
        self._tasks.clear()
        self._cleanups.clear()


_default_runtime = TaskExecutionRegistry()


def get_task_runtime() -> TaskExecutionRegistry:
    """获取进程级任务登记表单例"""
    return _default_runtime
