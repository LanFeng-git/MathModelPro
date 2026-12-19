"""进度 WebSocket API（V2）"""

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services.redis_manager import redis_manager

router = APIRouter()

connections: dict[str, list[WebSocket]] = {}
_conn_lock = asyncio.Lock()


async def _safe_send_and_prune(task_id: str, message: str):
    if task_id not in connections:
        return
    dead: list[WebSocket] = []
    for ws in connections[task_id]:
        try:
            await ws.send_text(message)
        except Exception:
            dead.append(ws)
    if dead:
        async with _conn_lock:
            if task_id in connections:
                connections[task_id] = [ws for ws in connections[task_id] if ws not in dead]
                if not connections[task_id]:
                    del connections[task_id]


@router.websocket("/ws/progress/{task_id}")
async def websocket_progress(websocket: WebSocket, task_id: str):
    """WebSocket 进度推送（V2）"""
    await websocket.accept()
    async with _conn_lock:
        if task_id not in connections:
            connections[task_id] = []
        connections[task_id].append(websocket)

    # 订阅 Redis 消息
    message_handler = None
    progress_handler = None

    async def on_message(data):
        await _safe_send_and_prune(task_id, json.dumps(data, ensure_ascii=False))

    async def on_progress(data):
        await _safe_send_and_prune(task_id, json.dumps(data, ensure_ascii=False))

    try:
        redis_manager.subscribe(f"task:{task_id}:messages", on_message)
        redis_manager.subscribe(f"task:{task_id}:progress", on_progress)
        message_handler = on_message
        progress_handler = on_progress

        while True:
            try:
                data = await websocket.receive_text()
                msg = json.loads(data)
                if msg.get("type") == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
            except (json.JSONDecodeError, KeyError):
                pass
    except WebSocketDisconnect:
        pass
    finally:
        async with _conn_lock:
            if task_id in connections:
                connections[task_id] = [ws for ws in connections[task_id] if ws != websocket]
                if not connections[task_id]:
                    del connections[task_id]
        if message_handler:
            redis_manager.unsubscribe(f"task:{task_id}:messages", message_handler)
        if progress_handler:
            redis_manager.unsubscribe(f"task:{task_id}:progress", progress_handler)
