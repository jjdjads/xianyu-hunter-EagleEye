"""
新架构的主应用入口
整合所有路由和服务
"""
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from src.api.routes import (
    dashboard,
    tasks,
    logs,
    settings,
    prompts,
    results,
    login_state,
    websocket,
    accounts,
)
from src.api.dependencies import (
    set_process_service,
    set_scheduler_service,
    set_task_generation_service,
)
from src.services.task_service import TaskService
from src.services.process_service import ProcessService
from src.services.scheduler_service import SchedulerService
from src.services.task_log_cleanup_service import cleanup_task_logs
from src.services.task_generation_service import TaskGenerationService
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_task_repository import SqliteTaskRepository
from src.infrastructure.config.settings import settings as app_settings


# 全局服务实例
process_service = ProcessService()
scheduler_service = SchedulerService(process_service)
task_generation_service = TaskGenerationService()


async def _sync_task_runtime_status(task_id: int, is_running: bool) -> None:
    task_service = TaskService(SqliteTaskRepository())
    task = await task_service.get_task(task_id)
    if not task or task.is_running == is_running:
        return
    await task_service.update_task_status(task_id, is_running)
    await websocket.broadcast_message(
        "task_status_changed",
        {"id": task_id, "is_running": is_running},
    )


process_service.set_lifecycle_hooks(
    on_started=lambda task_id: _sync_task_runtime_status(task_id, True),
    on_stopped=lambda task_id: _sync_task_runtime_status(task_id, False),
)

# 设置全局 ProcessService 实例供依赖注入使用
set_process_service(process_service)
set_scheduler_service(scheduler_service)
set_task_generation_service(task_generation_service)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    # 启动时
    print("正在启动应用...")
    bootstrap_sqlite_storage()
    cleanup_task_logs(keep_days=app_settings.task_log_retention_days)

    # 重置所有任务状态为停止
    task_repo = SqliteTaskRepository()
    task_service = TaskService(task_repo)
    tasks_list = await task_service.get_all_tasks()

    for task in tasks_list:
        if task.is_running:
            await task_service.update_task_status(task.id, False)

    # 加载定时任务
    await scheduler_service.reload_jobs(tasks_list)
    scheduler_service.start()

    print("应用启动完成")

    yield

    # 关闭时
    print("正在关闭应用...")
    scheduler_service.stop()
    await process_service.stop_all()
    print("应用已关闭")


# 创建 FastAPI 应用
app = FastAPI(
    title="闲鱼智能监控机器人",
    description="基于AI的闲鱼商品监控系统",
    version="2.0.0",
    lifespan=lifespan
)

# 注册路由
app.include_router(tasks.router)
app.include_router(dashboard.router)
app.include_router(logs.router)
app.include_router(settings.router)
app.include_router(prompts.router)
app.include_router(results.router)
app.include_router(login_state.router)
app.include_router(websocket.router)
app.include_router(accounts.router)

# 挂载静态文件
# 旧的静态文件目录（用于截图等）
app.mount("/static", StaticFiles(directory="static"), name="static")

# 挂载 Vue 3 前端构建产物
# 注意：需要在所有 API 路由之后挂载，以避免覆盖 API 路由
import os

# === Auto-start Xvfb for non-headless Playwright ===
import shutil as _shutil, subprocess as _subprocess
if _shutil.which("Xvfb") and not os.environ.get("DISPLAY"):
    os.environ["DISPLAY"] = ":99"
    try:
        os.remove("/tmp/.X99-lock")
    except FileNotFoundError:
        pass
    _subprocess.Popen(
        ["Xvfb", ":99", "-screen", "0", "1920x1080x24", "-nolisten", "tcp"],
        stdout=_subprocess.DEVNULL,
        stderr=_subprocess.DEVNULL,
    )
if os.path.exists("dist"):
    app.mount("/assets", StaticFiles(directory="dist/assets"), name="assets")


# 健康检查端点
@app.get("/health")
async def health_check():
    """健康检查（无需认证）"""
    return {"status": "healthy", "message": "服务正常运行"}


# 认证状态检查端点
from fastapi import Request, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/auth/status")
async def auth_status(payload: LoginRequest):
    """检查认证状态"""
    if payload.username == app_settings.web_username and payload.password == app_settings.web_password:
        return {"authenticated": True, "username": payload.username}
    raise HTTPException(status_code=401, detail="认证失败")


# 主页路由 - 服务 Vue 3 SPA
from fastapi.responses import JSONResponse


# ==================== EagleEye 在线调价与价格库热更新 ====================
import json as _ee_json
import secrets as _ee_secrets
import tempfile as _ee_tempfile
from pathlib import Path as _EePath
from fastapi import Depends as _EeDepends
from fastapi.security import HTTPBasic as _EeHTTPBasic, HTTPBasicCredentials as _EeCreds

_eagleeye_security = _EeHTTPBasic(auto_error=False)
_EAGLEEYE_PRICES_PATH = _EePath("prompts/prices.json")
_EAGLEEYE_HTML_CANDIDATES = (
    _EePath("prompts/price_manager.html"),
    _EePath("data/price_manager.html"),
    _EePath("static/price_manager.html"),
    _EePath("price_manager.html"),
)

def _verify_eagleeye_auth(credentials: _EeCreds | None = _EeDepends(_eagleeye_security)) -> str:
    expected_user = getattr(app_settings, "web_username", "") or ""
    expected_pass = getattr(app_settings, "web_password", "") or ""
    if not expected_user and not expected_pass:
        return "anonymous"
    if (
        credentials is not None
        and _ee_secrets.compare_digest(credentials.username, expected_user)
        and _ee_secrets.compare_digest(credentials.password, expected_pass)
    ):
        return credentials.username
    raise HTTPException(
        status_code=401,
        detail="请使用闲鱼监控后台的账号密码登录",
        headers={"WWW-Authenticate": 'Basic realm="EagleEye Price Manager"'},
    )

@app.get("/eagleeye")
@app.get("/eagleeye/")
async def serve_eagleeye_manager(_user: str = _EeDepends(_verify_eagleeye_auth)):
    for html_path in _EAGLEEYE_HTML_CANDIDATES:
        if html_path.exists():
            return FileResponse(str(html_path), media_type="text/html; charset=utf-8")
    return JSONResponse(status_code=404, content={"error": "未找到 price_manager.html"})

@app.get("/api/eagleeye/prices")
async def get_eagleeye_prices(_user: str = _EeDepends(_verify_eagleeye_auth)):
    if not _EAGLEEYE_PRICES_PATH.exists():
        return {"exists": False, "path": str(_EAGLEEYE_PRICES_PATH), "data": None}
    with _EAGLEEYE_PRICES_PATH.open("r", encoding="utf-8") as f:
        data = _ee_json.load(f)
    return {"exists": True, "path": str(_EAGLEEYE_PRICES_PATH), "mtime": _EAGLEEYE_PRICES_PATH.stat().st_mtime, "data": data}

def _atomic_write_eagleeye_prices(data: dict) -> float:
    _EAGLEEYE_PRICES_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = _ee_tempfile.mkstemp(
        prefix=".prices_",
        suffix=".json.tmp",
        dir=str(_EAGLEEYE_PRICES_PATH.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            _ee_json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, _EAGLEEYE_PRICES_PATH)
    except Exception:
        try:
            os.remove(tmp_name)
        except OSError:
            pass
        raise
    return _EAGLEEYE_PRICES_PATH.stat().st_mtime

def _validate_eagleeye_prices_payload(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="价格库配置必须是 JSON 对象")
    required_dict_keys = ("params",)
    required_list_keys = ("cpus", "gpus", "storage", "memory")
    for key in required_dict_keys:
        if not isinstance(payload.get(key), dict):
            raise HTTPException(status_code=422, detail=f"价格库配置缺少有效对象字段: {key}")
    for key in required_list_keys:
        if not isinstance(payload.get(key), list):
            raise HTTPException(status_code=422, detail=f"价格库配置缺少有效列表字段: {key}")
    return payload

@app.put("/api/eagleeye/prices")
async def save_eagleeye_prices(request: Request, _user: str = _EeDepends(_verify_eagleeye_auth)):
    payload = _validate_eagleeye_prices_payload(await request.json())
    mtime = _atomic_write_eagleeye_prices(payload)
    return {"saved": True, "path": str(_EAGLEEYE_PRICES_PATH), "mtime": mtime}


@app.patch("/api/eagleeye/enabled")
async def toggle_eagleeye_enabled(request: Request, _user: str = _EeDepends(_verify_eagleeye_auth)):
    body = await request.json()
    if not isinstance(body, dict) or "enabled" not in body:
        raise HTTPException(status_code=422, detail="请求体缺少 enabled 布尔字段")
    enabled = bool(body["enabled"])
    if not _EAGLEEYE_PRICES_PATH.exists():
        raise HTTPException(status_code=404, detail="未找到 prompts/prices.json，请先保存一次价格库")
    with _EAGLEEYE_PRICES_PATH.open("r", encoding="utf-8") as f:
        data = _ee_json.load(f)
    if not isinstance(data, dict):
        data = {}
    params = data.get("params")
    if not isinstance(params, dict):
        params = {}
        data["params"] = params
    params["eagleeyeEnabled"] = enabled
    mtime = _atomic_write_eagleeye_prices(data)
    return {
        "saved": True,
        "enabled": enabled,
        "path": str(_EAGLEEYE_PRICES_PATH),
        "mtime": mtime,
    }


@app.get("/")
async def read_root(request: Request):
    """提供 Vue 3 SPA 的主页面"""
    if os.path.exists("dist/index.html"):
        return FileResponse("dist/index.html")
    else:
        return JSONResponse(
            status_code=500,
            content={"error": "前端构建产物不存在，请先运行 cd web-ui && npm run build"}
        )


# Catch-all 路由 - 处理所有前端路由（必须放在最后）
@app.get("/{full_path:path}")
async def serve_spa(request: Request, full_path: str):
    """
    Catch-all 路由，将所有非 API 请求重定向到 index.html
    这样可以支持 Vue Router 的 HTML5 History 模式
    """
    # 如果请求的是静态资源（如 favicon.ico），返回 404
    if full_path.endswith(('.ico', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.css', '.js', '.json')):
        return JSONResponse(status_code=404, content={"error": "资源未找到"})

    # 其他所有路径都返回 index.html，让前端路由处理
    if os.path.exists("dist/index.html"):
        return FileResponse("dist/index.html")
    else:
        return JSONResponse(
            status_code=500,
            content={"error": "前端构建产物不存在，请先运行 cd web-ui && npm run build"}
        )


if __name__ == "__main__":
    import uvicorn
    from src.infrastructure.config.settings import settings

    print(f"启动新架构应用，端口: {app_settings.server_port}")
    uvicorn.run(app, host="0.0.0.0", port=app_settings.server_port)
