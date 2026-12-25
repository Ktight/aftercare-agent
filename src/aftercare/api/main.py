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
    yield


app = FastAPI(title="Aftercare Agent API", version="0.1.0", lifespan=lifespan)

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
