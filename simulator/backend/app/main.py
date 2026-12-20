from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import router
from .auth import user_from_token
from .config import get_settings
from .db import SessionLocal, init_db
from .market_data import seed_if_empty
from .models import SimSession
from .serializers import session_state

settings = get_settings()


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.database_url.startswith("sqlite:///"):
        db_path = Path(settings.database_url.replace("sqlite:///", "", 1))
        db_path.parent.mkdir(parents=True, exist_ok=True)
    if settings.auto_create_tables:
        init_db()
    if settings.auto_seed:
        with SessionLocal() as db:
            seed_if_empty(db)
    yield


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.include_router(router)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.websocket("/ws/sessions/{session_id}")
async def session_stream(websocket: WebSocket, session_id: str):
    raw_token = websocket.cookies.get(settings.session_cookie)
    with SessionLocal() as db:
        user = user_from_token(db, raw_token)
        if user is None:
            await websocket.close(code=1008)
            return
        user_id = user.id
    await websocket.accept()
    try:
        while True:
            with SessionLocal() as db:
                user = user_from_token(db, raw_token)
                session = db.get(SimSession, session_id)
                if user is None or session is None or session.user_id != user_id:
                    await websocket.close(code=1008)
                    return
                payload = session_state(db, session, user)
                db.commit()
            await websocket.send_json({"type": "state", "state": payload})
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        return


frontend_dist = Path(settings.frontend_dist)
if (frontend_dist / "index.html").exists():

    @app.get("/admin", include_in_schema=False)
    @app.get("/admin/", include_in_schema=False)
    def admin_entry():
        return FileResponse(frontend_dist / "index.html")

    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")
else:

    @app.get("/")
    def root():
        return JSONResponse(
            {
                "service": "tradelens-simulator",
                "status": "ok",
                "message": "Frontend build not found. Run `npm run build` in simulator/frontend.",
            }
        )
