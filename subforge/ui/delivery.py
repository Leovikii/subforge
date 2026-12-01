from __future__ import annotations

import asyncio
import json

from nicegui import ui

from ..services import exports
from .common import action


def delivery_panel(workbench, project, records):
    picks = []
    conflicts = ui.column().classes("w-full")
    message = ui.label().classes("muted whitespace-pre-wrap")
    with ui.element("div").classes("sf-review w-full"):
        with ui.card().classes("w-full"):
            ui.label("字幕导出").classes("text-lg font-semibold")
            selected_episodes = set()
            for row in records:
                name = row["info"]["filename"]
                selected = row["episode"] not in selected_episodes
                selected_episodes.add(row["episode"])
                control = ui.checkbox(f"{row['title']} · {exports.LABELS[row['mode']]} · {name}", value=selected)
                picks.append((row, control, exports.target_path(workbench, project, row) is not None))

        with ui.card().classes("w-full"):
            ui.label("交付方式").classes("text-lg font-semibold")
            destination = ui.radio({"browser": "浏览器下载"}, value="browser")
            submit = ui.button("下载字幕", on_click=lambda: deliver())

    def current_picks():
        return [(row, writable) for row, control, writable in picks if control.value]

    def sync_options(*, default=False):
        selected = current_picks()
        writable = bool(selected) and all(ok for _, ok in selected)
        choices = {"video": "保存到视频目录", "browser": "浏览器下载"} if writable else {"browser": "浏览器下载"}
        if destination.options != choices or default:
            new = "video" if writable else "browser"
            destination.set_options(choices, value=new)
        label = "保存字幕" if destination.value == "video" else "下载 ZIP" if len(selected) > 1 else "下载字幕"
        submit.set_text(label)
        submit.set_enabled(bool(selected))

    async def download(rows):
        named = []
        for row in rows:
            path = await asyncio.to_thread(exports.current, project, row)
            named.append((row["info"]["filename"], path))
        if len(named) == 1:
            filename, path = named[0]
        else:
            filename, path = "SubForge-字幕.zip", await asyncio.to_thread(exports.named_bundle, workbench.tmp, named)
        for row in rows:
            await asyncio.to_thread(project.record_delivery, row["id"], "browser", row["info"]["filename"], "download")
        ui.download(str(path), filename=filename)
        message.set_text(f"已发起 {len(rows)} 份成品的下载")

    @action
    async def deliver():
        conflicts.clear()
        rows = [row for row, _ in current_picks()]
        if not rows:
            return
        if destination.value == "browser":
            await download(rows)
            return
        results = []
        for row in rows:
            status, detail, found = await asyncio.to_thread(exports.deliver_video, workbench, project, row)
            filename = row["info"]["filename"]
            results.append(f"{filename} · {detail}")
            if status == "conflict" and found:
                with conflicts, ui.card().classes("w-full") as card:
                    ui.label(filename + " · 同名文件冲突").classes("problem")

                    @action
                    async def replace(item=row, fingerprint=found, container=card):
                        status, detail, _ = await asyncio.to_thread(exports.deliver_video, workbench, project, item, replacement=fingerprint)
                        ui.notify(detail, type="positive" if status == "success" else "warning")
                        if status == "success":
                            container.delete()

                    with ui.row():
                        ui.button("替换同名字幕", on_click=replace).props("outline")
                        ui.button("下载这份成品", on_click=action(lambda item=row: download([item]))).props("flat")
        message.set_text("\n".join(results))

    sync_options(default=True)
    for _, control, _ in picks:
        control.on_value_change(lambda _: sync_options())
    destination.on_value_change(lambda _: sync_options())

    with ui.expansion("成品记录", icon="history").classes("w-full"):
        for entry in project.rows("SELECT path,mode,summary FROM export ORDER BY id DESC LIMIT 30"):
            summary = json.loads(entry["summary"])
            ui.label(f"{summary.get('filename', entry['path'])} · {exports.LABELS[entry['mode']]}").classes("muted")
