"""FastAPI 应用入口（lifespan 装配运行时容器，挂载 API 与静态前端）。"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from aftercare.api.deps import AppContainer
from aftercare.api.routes import router
from aftercare.infra.settings import PROJECT_ROOT


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.container = AppContainer()
    try:
        yield
    finally:
        app.state.container.close()


class ClientDisconnectMiddleware:
    """记录 ASGI 断连消息，供同步 SSE 生成器在节点之间检查，无需跨事件循环调用异步方法。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        disconnected = False

        async def tracked_receive():
            nonlocal disconnected
            message = await receive()
            if message["type"] == "http.disconnect":
                disconnected = True
            return message

        scope.setdefault("state", {})["is_client_disconnected"] = lambda: disconnected
        await self.app(scope, tracked_receive, send)


app = FastAPI(title="Aftercare Agent API", version="0.1.0", lifespan=lifespan)
app.add_middleware(ClientDisconnectMiddleware)

# 精确 CORS 白名单（不混配 * 与 credentials）
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:8080", "http://127.0.0.1:8080",
        "http://localhost:8000", "http://127.0.0.1:8000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)

# 若前端已构建出 dist 静态产物，挂载到根路径供一键访问（API 路由优先匹配）
dist_dir = PROJECT_ROOT / "web" / "dist"
if dist_dir.exists() and (dist_dir / "index.html").exists():
    app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="web_static")
