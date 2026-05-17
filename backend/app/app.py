"""FastAPI application factory."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import register_routes
from app.db.session import init_db, reset_db
from app.runtime.processes import recover_interrupted_workflows
from app.streaming.pubsub import StreamPubSub
from app.workflow.runner import WorkflowRunner


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.getenv("KANBAN_RESET_DB") == "1":
        await reset_db()
    else:
        await init_db()
    await recover_interrupted_workflows()
    pubsub = StreamPubSub()
    runner = WorkflowRunner(pubsub)
    app.state.pubsub = pubsub
    app.state.runner = runner
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Agentic Project Board", version="0.2.0", lifespan=lifespan)
    cors_origins = [
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
        if origin.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_routes(app)
    return app


app = create_app()
