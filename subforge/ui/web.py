from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import os
import re
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from nicegui import app, ui

from ..services.workbench import Workbench
from ..services import exports, review
from ..storage.backup import restore_backup
from .common import action, navigation, page_heading
from .materials import LANGUAGES, new_project
from .project import project_page
from .settings import settings_page
from .tools import tools_page


class WorkbenchAuth:
    def __init__(self, app, password: str):
        self.app = app
        self.expected = ("subforge:" + password).encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or scope.get("path") == "/healthz":
            await self.app(scope, receive, send)
            return
        try:
            header = dict(scope["headers"]).get(b"authorization", b"")
            method, _, value = header.partition(b" ")
            valid = method.lower() == b"basic" and hmac.compare_digest(base64.b64decode(value, validate=True), self.expected)
        except (binascii.Error, ValueError):
            valid = False
        if valid:
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            await PlainTextResponse("SubForge authentication required", 401,
                                    headers={"WWW-Authenticate": 'Basic realm="SubForge"'})(scope, receive, send)


def install(workbench: Workbench):
    password = os.getenv("SUBFORGE_WEB_PASSWORD", "")
    if password:
        app.add_middleware(WorkbenchAuth, password=password)

    async def start():
        await workbench.start()
        (workbench.tmp / "preview").mkdir(exist_ok=True)
        (workbench.tmp / "tool-videos").mkdir(exist_ok=True)

    async def expire_downloads():
        def expire():
            since = time.time() - 24 * 3600
            for path in [*workbench.tmp.glob("*.zip"), *(workbench.tmp / "preview").glob("*.mp4"),
                         *(workbench.tmp / "tool-videos").glob("*")]:
                try:
                    if path.stat().st_mtime < since:
                        path.unlink(missing_ok=True)
                except OSError:
                    continue
        await asyncio.to_thread(expire)

    app.on_startup(start)
    app.on_shutdown(workbench.stop)
    app.timer(1800, expire_downloads)

    @app.get("/healthz")
    async def health():
        running = bool(workbench.worker and not workbench.worker.done())
        return JSONResponse({"ready": running}, status_code=200 if running else 503)

    @app.get("/preview/{name}")
    async def preview(name: str):
        path = workbench.tmp / "preview" / name
        if not re.fullmatch(r"[0-9a-f]{32}\.mp4", name) or not path.is_file():
            return PlainTextResponse("Preview not found", 404)
        return FileResponse(path, media_type="video/mp4")

    async def home():
        page_heading("字幕工程")
        with ui.column().classes("sf-list w-full gap-3"):
            @action
            async def restore(event):
                with tempfile.TemporaryDirectory(dir=workbench.tmp, prefix="incoming-") as scratch:
                    archive = Path(scratch) / "project.zip"
                    await event.file.save(archive)
                    try:
                        project = await asyncio.to_thread(restore_backup, workbench.root, archive)
                    except zipfile.BadZipFile as error:
                        raise ValueError("无法读取备份 ZIP") from error
                ui.navigate.to("/project/" + project.id)

            with ui.dialog() as restore_dialog, ui.card().classes("w-full max-w-lg"):
                ui.upload(label="选择 SubForge 工程备份", auto_upload=True, on_upload=restore,
                          max_file_size=4 * 1024 ** 3).props('accept=".zip" flat bordered').classes("w-full")
                ui.button("取消", on_click=restore_dialog.close).props("flat")
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("打开已有工程继续审阅，或导入素材开始新的校对。").classes("muted")
                ui.button("新建校对", icon="add", on_click=lambda: ui.navigate.to("/project/new")).props("unelevated")
            with ui.row().classes("w-full items-center justify-between"):
                search = ui.input("搜索工程").props("outlined dense clearable").classes("w-64")
                ui.button("恢复备份", icon="restore", on_click=restore_dialog.open).props("flat")
            listing = ui.column().classes("w-full gap-2")

        def summaries():
            results = []
            for project in workbench.projects():
                try:
                    title = project.settings()
                    episodes = project.episodes()
                    ready = {row["episode"] for row in exports.ready(project)}
                    complete = set(ready)
                    for item in episodes:
                        if item["id"] in ready or not item["active_run"] or item["batches"] != item["done"]:
                            continue
                        try:
                            _, _, (items, blocked) = review.choices_snapshot(workbench, project, item["id"])
                            if not blocked and all(entry.confirmed and not entry.blocked for group in items.values() for entry in group):
                                complete.add(item["id"])
                        except (ValueError, OSError):
                            continue
                    running = any(row["running"] or row["batches"] > row["done"] + row["failed"] for row in episodes)
                    status = "处理中" if running else "可导出" if ready else "审阅中" if any(row["active_run"] for row in episodes) else "草稿"
                    results.append((project.id, title, len(episodes), len(complete), status, project.database.stat().st_mtime))
                except (ValueError, OSError, IndexError):
                    continue
            return sorted(results, key=lambda row: row[-1], reverse=True)

        projects = []
        displayed = None

        def render():
            nonlocal displayed
            query = (search.value or "").strip().casefold()
            shown = [row for row in projects if query in row[1]["title"].casefold()]
            snapshot = shown, bool(projects)
            if snapshot == displayed:
                return
            displayed = snapshot
            listing.clear()
            with listing:
                if not shown:
                    ui.label("没有匹配的工程" if projects else "还没有字幕工程").classes("muted")
                for identifier, title, total, done, status, updated in shown:
                    with ui.link(target="/project/" + identifier).classes("sf-project-row q-card p-4 w-full no-underline text-inherit"):
                        with ui.column().classes("gap-1 min-w-0"):
                            ui.label(title["title"]).classes("font-semibold break-all")
                            ui.label(LANGUAGES.get(title["language"], title["language"])).classes("muted text-sm")
                        with ui.column().classes("gap-1 w-full"):
                            ui.label(f"{done} / {total} 集").classes("text-sm")
                            ui.linear_progress(done / total if total else 0).props("rounded")
                        ui.badge(status, color="secondary" if status == "可导出" else "grey-9").props("rounded")
                        ui.label(datetime.fromtimestamp(updated).strftime("%m-%d %H:%M")).classes("muted text-sm")

        async def refresh():
            nonlocal projects
            projects = await asyncio.to_thread(summaries)
            if not listing.is_deleted:
                render()

        search.on_value_change(lambda _: render())
        await refresh()
        ui.timer(7, refresh)

    async def create():
        await new_project(workbench)

    async def project(identifier: str, stage: str = "", episode: str = ""):
        number = int(episode) if episode.isascii() and episode.isdecimal() and len(episode) <= 18 else None
        await project_page(workbench, identifier, stage=stage, episode=number)

    async def tools():
        await tools_page(workbench)

    @ui.page("/")
    @ui.page("/project/new")
    @ui.page("/project/{identifier}")
    @ui.page("/tools")
    @ui.page("/settings")
    def workspace():
        navigation()
        ui.sub_pages({"/": home, "/project/new": create, "/project/{identifier}": project,
                      "/tools": tools, "/settings": lambda: settings_page(workbench)}).classes("w-full")


def main():
    workbench = Workbench.from_environment()
    workbench.tmp.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(workbench.tmp)
    install(workbench)
    ui.run(host=os.getenv("SUBFORGE_HOST", "127.0.0.1"), port=int(os.getenv("SUBFORGE_PORT", "8080")),
           title="字幕工坊 · SubForge", favicon="🎬", show=False, reload=False)


if __name__ in ("__main__", "__mp_main__"):
    main()
