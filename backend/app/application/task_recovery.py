"""启动恢复 — 处理上一个进程遗留的运行中任务。

服务重启后内存中的后台协程已经消失，但数据库状态可能仍是 running，
前端会一直显示“运行中”且无法恢复。启动时把这些任务转为 paused，
用户可在任务详情点击“继续”从最近保存的 checkpoint 续跑。
"""

from loguru import logger

from app.infrastructure.repository import TaskRepository


def recover_interrupted_tasks(repo: TaskRepository | None = None) -> list[str]:
    """将数据库中遗留的 running 任务转为 paused。

    Args:
        repo: 可注入的 TaskRepository（测试使用）；默认创建新实例

    Returns:
        被恢复的任务 ID 列表；异常时记录日志并返回空列表
    """
    repository = repo or TaskRepository()
    try:
        recovered = repository.recover_interrupted_running_tasks()
    except Exception as exc:
        logger.warning("启动恢复中断任务失败: {}", exc)
        return []
    if recovered:
        logger.info(
            "启动恢复: {} 个运行中任务已转为 paused，等待用户继续: {}",
            len(recovered),
            recovered,
        )
    return recovered
