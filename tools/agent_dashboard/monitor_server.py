"""Explicit MJobs-only observation mode; no controller or persistence objects."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .live_monitor import LiveWorkspaceMonitor


def create_monitor_app(root: Path, *, session_root: Path | None = None) -> FastAPI:
    monitor = LiveWorkspaceMonitor(root, session_root=session_root)
    static = Path(__file__).parent / "static"
    app = FastAPI(title="MJobs read-only observer", docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    app.state.monitor_only = True
    app.state.monitor = monitor
    # Historical in-process clients read this attribute. It is an observer,
    # never an AgentSupervisor, and offers no process-control methods.
    app.state.supervisor = monitor

    @app.middleware("http")
    async def readonly(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            return JSONResponse({"detail": "Read-only observer; controls are unavailable."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    app.mount("/static", StaticFiles(directory=str(static)), name="static")

    @app.get("/")
    def index():
        return FileResponse(static / "monitor.html")

    @app.get("/api/state")
    def state():
        return monitor.snapshot()

    @app.get("/api/monitor")
    def observed():
        return monitor.snapshot()["monitor"]

    @app.get("/api/local/models")
    def local_models():
        return {"available": False, "models": [], "message": "Model runtimes are not queried by this observer."}

    @app.get("/api/lanes/{lane}/log")
    def log(lane: str):
        return {"lane": lane, "text": "", "readonly": True}

    @app.websocket("/ws/{path:path}")
    async def terminal(websocket: WebSocket, path: str):
        await websocket.close(code=4403, reason="Read-only observer")

    return app
