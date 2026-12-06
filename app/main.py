"""FastAPI 应用入口。"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .api.routes import router
from .db import dispose_engine
from .errors import SAIError
from .queue import close_pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await close_pool()
    await dispose_engine()


app = FastAPI(title="会员空间平台 · 招商 AI 任务执行器", version="1.0.0", lifespan=lifespan)
app.include_router(router)


@app.exception_handler(SAIError)
async def sai_error_handler(request: Request, exc: SAIError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message})


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
