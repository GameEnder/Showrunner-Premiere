"""FastAPI routes and HTML injection middleware integrating Premiere export into WanGP Showrunner."""
from __future__ import annotations

import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from .premiere_exporter import PremiereExportOptions, export_premiere_package

WEB_DIR = Path(__file__).resolve().parent / "web"
_INJECT_TAG = '<script type="module" src="premiere/premiere.js"></script>'
_TOKEN_RE = re.compile(r"^[0-9a-f]{24}$")
_TTL_SECONDS = 3600.0


class PremiereExportRequest(BaseModel):
    mode: str = Field(default="prproj", pattern="^(prproj|prproj_bundle|bundle|xml)$")
    version_id: str | None = None
    fps: float | None = Field(default=None, gt=0.0, le=240.0)
    include_unused_takes: bool = True
    include_markers: bool = True
    include_subtitles: bool = True
    include_overlays: bool = True
    include_image_motion: bool = True
    local_root: str = Field(default="", max_length=1000)
    path_replace_from: str = Field(default="", max_length=1000)
    path_replace_to: str = Field(default="", max_length=1000)


class _ShowrunnerHtmlInjectMiddleware:
    """ASGI middleware injecting the Premiere export script into Showrunner's index.html."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        root_path = scope.get("root_path", "").rstrip("/")
        # Starlette-mounted apps can retain the external path in scope['path'].
        # Strip the mount prefix before checking for the Showrunner index route.
        route_path = path[len(root_path):] if root_path and path.startswith(root_path) else path
        if scope.get("type") != "http" or scope.get("method") != "GET" or route_path not in ("", "/"):
            return await self.app(scope, receive, send)

        script_path = f"{root_path}/premiere/premiere.js" if root_path else "premiere/premiere.js"
        inject_tag = f'<script type="module" src="{script_path}"></script>'

        rewritten = {
            **scope,
            "headers": [(k, v) for k, v in scope.get("headers", []) if k.lower() != b"accept-encoding"],
        }
        start_msg = None
        chunks: list[bytes] = []

        async def intercept(message):
            nonlocal start_msg
            if message["type"] == "http.response.start":
                start_msg = message
                return
            if message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if message.get("more_body", False):
                    return
                body = b"".join(chunks)
                headers = dict(start_msg["headers"])
                content_type = headers.get(b"content-type", b"")
                resp_headers = list(start_msg["headers"])
                if start_msg["status"] == 200 and b"text/html" in content_type and body:
                    html = body.decode("utf-8", errors="replace")
                    if "premiere/premiere.js" not in html:
                        if "</body>" in html:
                            html = html.replace("</body>", f"  {inject_tag}\n</body>", 1)
                        else:
                            html += f"\n{inject_tag}\n"
                        body = html.encode("utf-8")
                        resp_headers = [
                            (k, v)
                            for k, v in resp_headers
                            if k.lower() not in (b"content-length", b"etag", b"cache-control")
                        ]
                        resp_headers.append((b"content-length", str(len(body)).encode("ascii")))
                        resp_headers.append((b"cache-control", b"no-cache"))
                await send({**start_msg, "headers": resp_headers})
                await send({"type": "http.response.body", "body": body})
                return
            await send(message)

        return await self.app(rewritten, receive, intercept)


def install_premiere_extension(app: FastAPI, showrunner: Any) -> FastAPI:
    """Attach Premiere export API routes, static UI assets, and HTML injection onto Showrunner's FastAPI app."""
    if getattr(app.state, "_premiere_export_installed", False):
        return app
    app.state._premiere_export_installed = True
    if getattr(app, "middleware_stack", None) is not None:
        app.middleware_stack = None
    app.add_middleware(_ShowrunnerHtmlInjectMiddleware)

    store = showrunner.store
    pending_lock = threading.Lock()
    pending_downloads: dict[str, dict[str, Any]] = {}

    def _prune_expired() -> None:
        cutoff = time.time() - _TTL_SECONDS
        with pending_lock:
            expired = [tok for tok, info in pending_downloads.items() if info["created"] < cutoff]
            for tok in expired:
                info = pending_downloads.pop(tok, None)
                if info and isinstance(info.get("path"), Path):
                    info["path"].unlink(missing_ok=True)

    def _cleanup_export(token: str, path: Path) -> None:
        with pending_lock:
            pending_downloads.pop(token, None)
        path.unlink(missing_ok=True)

    @app.get("/premiere/premiere.js")
    def premiere_js():
        asset = WEB_DIR / "premiere_export.js"
        if not asset.is_file():
            raise HTTPException(404, "Premiere UI script not found.")
        return FileResponse(asset, media_type="application/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/premiere/premiere.css")
    def premiere_css():
        asset = WEB_DIR / "premiere_export.css"
        if not asset.is_file():
            raise HTTPException(404, "Premiere UI stylesheet not found.")
        return FileResponse(asset, media_type="text/css", headers={"Cache-Control": "no-cache"})

    @app.post("/api/productions/{production_id}/premiere-export")
    async def create_premiere_export(production_id: str, request: PremiereExportRequest):
        try:
            target = store.get(production_id)
        except KeyError as error:
            raise HTTPException(404, str(error.args[0]))

        doc = target.version(request.version_id) if request.version_id else target.snapshot()
        exports_dir = store.root / ".exports"
        options = PremiereExportOptions(
            mode=request.mode,
            fps=request.fps,
            include_unused_takes=request.include_unused_takes,
            include_markers=request.include_markers,
            include_subtitles=request.include_subtitles,
            include_overlays=request.include_overlays,
            include_image_motion=request.include_image_motion,
            local_root=request.local_root,
            path_replace_from=request.path_replace_from,
            path_replace_to=request.path_replace_to,
        )

        _prune_expired()
        out_path, filename, summary = await run_in_threadpool(
            export_premiere_package,
            doc,
            target.resolve,
            exports_dir,
            options,
        )

        token = uuid.uuid4().hex[:24]
        with pending_lock:
            pending_downloads[token] = {
                "path": out_path,
                "filename": filename,
                "production_id": production_id,
                "created": time.time(),
            }

        return {
            "token": token,
            "filename": filename,
            "download_url": f"api/productions/{production_id}/premiere-download?token={token}",
            "summary": summary,
        }

    @app.get("/api/productions/{production_id}/premiere-download")
    def download_premiere_export(production_id: str, token: str):
        if not _TOKEN_RE.fullmatch(token or ""):
            raise HTTPException(400, "Invalid export token.")
        with pending_lock:
            entry = pending_downloads.get(token)
        if entry is None or entry["production_id"] != production_id:
            raise HTTPException(404, "Premiere export package not found or already downloaded.")
        file_path: Path = entry["path"]
        if not file_path.is_file():
            with pending_lock:
                pending_downloads.pop(token, None)
            raise HTTPException(404, "Premiere export file is no longer on disk.")
        return FileResponse(
            file_path,
            filename=entry["filename"],
            background=BackgroundTask(_cleanup_export, token, file_path),
        )

    return app
