from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.main import app


def mount_workspace(backend: FastAPI) -> None:
    @backend.get("/", include_in_schema=False)
    def workspace_home():
        return RedirectResponse("/workspace/")

    backend.mount("/workspace", StaticFiles(directory=Path(__file__).with_name("frontend"), html=True), name="workspace")


mount_workspace(app)
