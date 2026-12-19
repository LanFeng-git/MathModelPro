"""V2 API 路由聚合 — 基于新架构的薄路由"""

from fastapi import APIRouter

from app.api.preview_v2 import router as preview_router
from app.api.progress_v2 import router as progress_router
from app.api.settings_v2 import router as settings_router
from app.api.tasks_v2 import router as tasks_router

v2_router = APIRouter(prefix="/api/v2")
v2_router.include_router(tasks_router, tags=["tasks"])
v2_router.include_router(settings_router, tags=["settings"])
v2_router.include_router(preview_router, tags=["preview"])
v2_router.include_router(progress_router, tags=["progress"])
