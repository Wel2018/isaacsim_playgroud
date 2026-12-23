"""isaacsim_playgroud_service：独立 FastAPI 服务，REST 控制 + WS/SSE 实时 + 内建网页端。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
import logging
import threading

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .config import logs_dir, service_host, service_port, sessions_dir, web_dir
from .api.routes import router as rest_router
from .api.scenes import router as scenes_router
from .api.integrations import router as integrations_router
from .api.runtime_settings import router as runtime_settings_router
from .api.sse import router as sse_router
from .api.ws import router as ws_router
from .domain.commands import command_service
from .domain.integrations.service import integration_service
from .domain.runtime_settings import runtime_settings_store
from .domain.scenes.service import init_scene_db
from .domain.webrtc import mediamtx

#: 命令作业超时/派发租约的推进间隔。
_TICK_INTERVAL_S = 0.25


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # 先应用设置页持久化的环境变量（启动环境变量优先，setdefault 不覆盖），
    # 确保后续数据库/配置目录/MediaMTX 初始化读到网页保存的路径。
    runtime_settings_store.apply_persisted()
    sessions_dir().mkdir(parents=True, exist_ok=True)
    logs_dir().mkdir(parents=True, exist_ok=True)
    init_scene_db()
    # 集成中心：建表、补列、迁移旧 kind，并把包内出厂种子幂等导入数据库。
    seed_stats = integration_service.ensure()
    if seed_stats.get("kinds_migrated"):
        logging.getLogger(__name__).info(
            "原子命令 kind 已迁移：%s", seed_stats["kinds_migrated"]
        )
    # configs/ 全部是数据库的生成物：启动时全量导出一次（失败不阻断启动）。
    try:
        integration_service.export_all_to_configs()
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("启动导出 configs 失败", exc_info=True)
    # MediaMTX 托管失败不阻止服务启动，网页端会自动回退为 JPEG 帧预览。
    mediamtx.start()
    stop_event = threading.Event()

    def _tick_loop() -> None:
        while not stop_event.wait(_TICK_INTERVAL_S):
            try:
                command_service.tick()
            except Exception:  # noqa: BLE001 - 后台推进失败不能拖垮服务
                pass

    ticker = threading.Thread(target=_tick_loop, name="command-service-tick", daemon=True)
    ticker.start()
    try:
        yield
    finally:
        stop_event.set()
        ticker.join(timeout=1.0)
        mediamtx.stop()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Isaac Sim Playgroud Service",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.include_router(rest_router, prefix="/api/v1")
    app.include_router(scenes_router, prefix="/api/v1")
    app.include_router(integrations_router, prefix="/api/v1")
    app.include_router(runtime_settings_router, prefix="/api/v1")
    app.include_router(ws_router)
    app.include_router(sse_router)

    @app.get("/health", include_in_schema=False)
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "isaacsim_playgroud_service"}

    directory = web_dir()
    if directory.is_dir():
        app.mount("/", StaticFiles(directory=str(directory), html=True), name="web")
    return app


app = create_app()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="isaacsim_playgroud_service")
    parser.add_argument("--host", default=service_host())
    parser.add_argument("--port", type=int, default=service_port())
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, reload=False, access_log=False)


if __name__ == "__main__":
    main()
