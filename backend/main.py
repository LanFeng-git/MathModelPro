"""MathModelPro 主入口"""

import logging
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import chat, knowledge, preview, progress, settings, skills, tasks
from app.api.router import v2_router
from app.errors import AppError
from app.models.database import SessionLocal, TaskDB, init_db
from app.services.redis_manager import redis_manager

logger = logging.getLogger("MathModelPro")

app = FastAPI(
    title="MathModelPro",
    description="AI 驱动的数学建模助手",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)


@app.on_event("startup")
async def startup():
    """应用启动"""
    print("MathModelPro starting...")

    # 数据库迁移（Alembic + init_db 兜底）
    try:
        from alembic.config import Config

        from alembic import command

        alembic_cfg = Config("alembic.ini")
        command.upgrade(alembic_cfg, "head")
        print("Database migrated (Alembic)")
    except Exception as e:
        print(f"[WARN] Database migration failed: {e}")
    # 始终执行 init_db：创建 Alembic 未覆盖的新表，添加缺失列（幂等安全）
    try:
        init_db()
        print("Database schema checked (init_db)")
    except Exception as e2:
        print(f"[WARN] Database init check failed: {e2}")

    # 上一个进程遗留的 running 任务已无后台协程，转为 paused 保留断点等待继续
    try:
        from app.application.task_recovery import recover_interrupted_tasks

        recovered = recover_interrupted_tasks()
        if recovered:
            print(f"[INFO] Recovered {len(recovered)} interrupted tasks to paused: {recovered}")
    except Exception as e:
        print(f"[WARN] Interrupted task recovery failed: {e}")

    # 连接 Redis（失败降级到内存模式）
    try:
        await redis_manager.connect()
        print("Redis connected")
    except Exception as e:
        print(f"[WARN] Redis connection failed (will use in-memory): {e}")

    # 初始化 RAG 引擎
    try:
        await knowledge.init_rag_engine()
        print("RAG engine initialized")
    except Exception as e:
        print(f"[WARN] RAG init failed: {e}")

    # ── 数据库空状态检查 + 种子数据 ──────────────────
    try:
        _check_and_seed_database()
    except Exception as e:
        print(f"[WARN] Database seed check failed: {e}")

    print("MathModelPro started")


@app.on_event("shutdown")
async def shutdown():
    """应用关闭"""
    try:
        await redis_manager.disconnect()
    except Exception as e:
        print(f"[WARN] Redis disconnect error: {e}")
    print("MathModelPro stopped")


# CORS 配置
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── V1 API（旧架构，稳定运行）─────────────────────────
app.include_router(tasks.router, prefix="/api/v1", tags=["tasks"])
app.include_router(chat.router, prefix="/api/v1", tags=["chat"])
app.include_router(progress.router, prefix="/api/v1", tags=["progress"])
app.include_router(preview.router, prefix="/api/v1", tags=["preview"])
app.include_router(skills.router, prefix="/api/v1", tags=["skills"])
app.include_router(settings.router, prefix="/api/v1", tags=["settings"])
app.include_router(knowledge.router)

# ── V2 API（新架构，渐进迁移）─────────────────────────
app.include_router(v2_router)

# ── 全局异常处理 ─────────────────────────────────────
@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    """已知业务异常 → 400 + 结构化 JSON"""
    return JSONResponse(
        status_code=400,
        content={"error": exc.code, "message": exc.message, "detail": exc.detail},
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """统一 FastAPI HTTPException → 结构化 JSON（覆盖 V1 散落格式）"""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": "HTTP_ERROR",
            "message": str(exc.detail) if exc.detail else "请求错误",
            "status_code": exc.status_code,
        },
    )


@app.exception_handler(404)
async def not_found_handler(request: Request, exc):
    """404 兜底"""
    return JSONResponse(
        status_code=404,
        content={
            "error": "NOT_FOUND",
            "message": "资源不存在",
            "hint": "请检查 ID 是否正确，或数据库是否为空",
        },
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """全局兜底 — 捕获所有未处理异常，返回 500 JSON（而非 HTML）"""
    request_id = getattr(request.state, "request_id", "unknown")
    logger.error(
        f"[{request_id}] 未捕获异常 | {request.method} {request.url.path} | "
        f"{type(exc).__name__}: {exc}",
        exc_info=True,
    )
    return JSONResponse(
        status_code=500,
        content={
            "error": "INTERNAL_ERROR",
            "message": "服务器内部错误，请稍后重试",
            "request_id": request_id,
        },
    )


# ── HTTP 中间件：X-Request-ID + 第二道异常防线 ────────────


@app.middleware("http")
async def request_middleware(request: Request, call_next):
    request_id = str(uuid.uuid4())[:8]
    request.state.request_id = request_id
    start = time.time()

    try:
        response = await call_next(request)
    except Exception as exc:
        # 极端情况：exception_handler 也失败了，中间件兜底
        logger.critical(
            f"[{request_id}] 中间件捕获异常: {type(exc).__name__}: {exc}", exc_info=True
        )
        response = JSONResponse(
            status_code=500,
            content={
                "error": "INTERNAL_ERROR",
                "message": "服务器内部错误",
                "request_id": request_id,
            },
        )

    elapsed_ms = (time.time() - start) * 1000
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Response-Time"] = f"{elapsed_ms:.1f}ms"

    # 4xx/5xx 日志
    if response.status_code >= 400:
        logger.warning(
            f"[{request_id}] {request.method} {request.url.path} → "
            f"{response.status_code} ({elapsed_ms:.1f}ms)"
        )
    return response


# 健康检查
@app.get("/health")
async def health():
    """健康检查"""
    return {"status": "ok", "service": "MathModelPro", "version": "2.0"}


# ── 数据库空状态检查 ─────────────────────────────────


def _check_and_seed_database():
    """启动时确保 tasks 表至少有一条演示记录（幂等安全）。"""
    from sqlalchemy import text

    db = SessionLocal()
    try:
        task_count = db.query(TaskDB).count()
        if task_count == 0:
            logger.warning("数据库 Tasks 表为空 — 正在创建演示任务…")
            # 用原生 INSERT OR IGNORE 绕过 ORM 竞态
            db.execute(
                text("""
                INSERT OR IGNORE INTO tasks (
                    id, name, description, problem_text, language, template_id,
                    status, progress, agent_status, notes, created_at, updated_at
                ) VALUES (
                    'demo-start-001',
                    '【演示】数学建模示例任务',
                    '这是一个系统自动创建的演示任务，展示完整建模流程。你可以删除它并创建自己的任务。',
                    "某城市有 100 万人口，现需要建立传染病传播模型，预测疫情发展趋势。"
                    "请建立数学模型分析：1）不同防控措施下感染人数变化；"
                    "2）医疗资源需求峰值；3）最优防控策略。",
                    'python',
                    'cumcm',
                    'pending',
                    '{"analysis":0,"modeling":0,"coding":0,"paper":0,"overall":0}',
                    '{"coordinator":"idle","modeler":"idle","coder":"idle","writer":"idle"}',
                    '演示任务 — 可随时删除',
                    datetime.now().isoformat(),
                    datetime.now().isoformat()
                )
            """)
            )
            db.commit()
            logger.info("演示任务已创建 (id=demo-start-001)")
        else:
            logger.info(f"数据库状态正常: {task_count} 个任务")
    except Exception as e:
        logger.warning("Seed 数据写入失败（非致命）: %s", e)
    finally:
        db.close()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8001, log_level="warning")
