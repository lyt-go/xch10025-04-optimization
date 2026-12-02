"""野生动物追踪与研究系统 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import ROUTERS
from app.store import store

app = FastAPI(title="野生动物追踪与研究系统", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪。"""
    return {"ok": True, "app": settings.app_name, "modules": len(store.module_names())}


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


@app.post("/api/testing/reset")
def reset_seed_data() -> dict[str, object]:
    """测试夹具：仅本地环境可用，恢复全部模块的种子数据，供端到端场景隔离使用。"""
    if settings.env != "local":
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="仅本地环境允许重置数据")
    import json
    from contextlib import closing
    from app.seed import SEED_ROWS
    with closing(store.connect()) as db, db:
        db.execute("DELETE FROM modules")
        db.executemany(
            "INSERT INTO modules VALUES (?,?)",
            [(name, json.dumps(rows, ensure_ascii=False))
             for name, rows in SEED_ROWS.items()],
        )
    return {"ok": True, "modules": len(SEED_ROWS)}


# 资源路由含 /api/{module}，必须放在 health / overview 之后注册，
# 否则固定路径会被动态路径抢先匹配。
for module in ROUTERS:
    app.include_router(module.router)
