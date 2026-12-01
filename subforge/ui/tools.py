from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from nicegui import ui

from ..adapters.media import UnreliableTiming, sync_to_video
from ..core.naming import VIDEO, basename, change_rename_pair, rename_plan
from ..core.subtitles import FORMATS, read_track
from ..services.exports import named_bundle
from .common import action, page_heading


async def tools_page(workbench):
    page_heading("批量重命名")
    videos: dict[str, Path] = {}
    subtitles: dict[str, bytes] = {}
    chosen: dict[str, str | None] = {}
    busy = False
    uploads = 0

    with ui.element("div").classes("sf-assets w-full"):
        video_input = ui.upload(label="上传源视频", multiple=True, auto_upload=True, max_file_size=12 * 1024 ** 3,
                                on_multi_upload=lambda event: upload_videos(event.files)).props(
            f'accept="{",".join(sorted(VIDEO))}" flat bordered').classes("w-full")
        subtitle_input = ui.upload(label="上传待更名字幕", multiple=True, auto_upload=True, max_file_size=32 * 1024 ** 2,
                                   on_multi_upload=lambda event: upload_subtitles(event.files)).props(
            f'accept="{",".join(sorted(FORMATS))}" flat bordered').classes("w-full")
    with ui.row().classes("w-full justify-between items-center"):
        count = ui.label().classes("muted")
        by_order = ui.button("按上传顺序配对", on_click=lambda: pair_in_order()).props("flat")
    with ui.card().classes("w-full overflow-auto"):
        area = ui.element("div").classes("w-full")
    with ui.row().classes("w-full justify-between items-center"):
        timing = ui.switch("同时对轴", value=workbench.options["default_sync"])
        confirm = ui.button("确认并下载", icon="download", on_click=lambda: run_batch()).props("unelevated")
    feedback = ui.label().classes("muted whitespace-pre-wrap")

    @action
    async def upload_videos(files):
        nonlocal uploads
        if busy:
            raise ValueError("请等待本批完成")
        uploads += 1
        confirm.disable()
        errors = []
        try:
            for file in files:
                if area.is_deleted:
                    return
                path = None
                try:
                    name = basename(file.name)
                    suffix = Path(name).suffix.lower()
                    if suffix not in VIDEO or name in videos:
                        raise ValueError("请选择文件名不同的源视频")
                    if not file.size():
                        raise ValueError("源视频文件为空")
                    path = workbench.tmp / "tool-videos" / (uuid4().hex + suffix)
                    await file.save(path)
                    if area.is_deleted:
                        return
                    if name in videos:
                        raise ValueError("请选择文件名不同的源视频")
                    videos[name] = path
                    path = None
                except (ValueError, OSError) as error:
                    errors.append(f"{file.name} · {error}")
                finally:
                    if path is not None:
                        path.unlink(missing_ok=True)
        finally:
            uploads -= 1
            if not area.is_deleted:
                video_input.reset()
                feedback.set_text("\n".join(errors))
                render()

    @action
    async def upload_subtitles(files):
        nonlocal uploads
        if busy:
            raise ValueError("请等待本批完成")
        uploads += 1
        confirm.disable()
        errors = []
        try:
            for file in files:
                if area.is_deleted:
                    return
                try:
                    name = basename(file.name)
                    if Path(name).suffix.lower() not in FORMATS or name in subtitles:
                        raise ValueError("请选择文件名不同的 ASS 或 SRT 字幕")
                    if not 0 < file.size() <= 32 * 1024 ** 2:
                        raise ValueError("字幕须大于 0 字节且不超过 32 MiB")
                    content = await file.read()
                    if name in subtitles:
                        raise ValueError("请选择文件名不同的 ASS 或 SRT 字幕")
                    subtitles[name] = content
                except (ValueError, OSError) as error:
                    errors.append(f"{file.name} · {error}")
        finally:
            uploads -= 1
            if not area.is_deleted:
                subtitle_input.reset()
                feedback.set_text("\n".join(errors))
                render()

    def assign(video, subtitle):
        if not busy and video in videos and (subtitle is None or subtitle in subtitles):
            chosen.update(change_rename_pair(rename_plan(videos, subtitles, chosen), video, subtitle))
            render()

    def remove_video(video):
        if not busy and video in videos:
            videos[video].unlink(missing_ok=True)
            del videos[video]
            chosen.pop(video, None)
            render()

    def remove_subtitle(subtitle):
        if not busy:
            subtitles.pop(subtitle, None)
            for video, selected in tuple(chosen.items()):
                if selected == subtitle:
                    chosen.pop(video)
            render()

    def pair_in_order():
        if not busy:
            chosen.clear()
            ordered = iter(subtitles)
            chosen.update((video, next(ordered, None)) for video in videos)
            render()

    def render():
        if area.is_deleted:
            return
        rows = rename_plan(videos, subtitles, chosen)
        used = {row["subtitle"] for row in rows}
        unpaired = [name for name in subtitles if name not in used]
        ready = sum(bool(row["output"]) for row in rows)
        count.set_text(f"{ready} 对可更名 · {sum(not row['output'] for row in rows)} 个视频未就绪 · {len(unpaired)} 份字幕待配对")
        confirm.set_enabled(bool(ready) and not (busy or uploads))
        by_order.set_enabled(bool(videos and subtitles) and not (busy or uploads))
        area.clear()
        with area:
            if not rows and not unpaired:
                ui.label("上传视频和字幕后查看配对。").classes("muted")
                return
            with ui.element("table").props('aria-label="视频与字幕配对"').classes("sf-rename-table w-full"):
                with ui.element("thead"), ui.element("tr"):
                    for title in ("源视频", "待更名字幕"):
                        with ui.element("th").props("scope=col"):
                            ui.label(title).classes("muted")
                with ui.element("tbody"):
                    for row in rows:
                        video = row["video"]
                        with ui.element("tr"):
                            with ui.element("td"):
                                ui.label(video).classes("break-all")
                                ui.button(icon="close", on_click=lambda name=video: remove_video(name)).props(
                                    f'flat dense aria-label="移除视频 {video}"').set_enabled(not busy)
                            with ui.element("td"):
                                with ui.row().classes("w-full items-center no-wrap"):
                                    ui.select(list(subtitles), value=row["subtitle"], label="匹配字幕", clearable=True, with_input=True,
                                              on_change=lambda event, name=video: assign(name, event.value)).props("dense outlined").classes(
                                        "w-full min-w-0").set_enabled(not busy)
                                    if name := row["subtitle"]:
                                        ui.button(icon="close", on_click=lambda item=name: remove_subtitle(item)).props(
                                            f'flat dense aria-label="移除字幕 {name}"').set_enabled(not busy)
                                ui.label(row["output"] or row["problem"]).classes("muted break-all")
                    for name in unpaired:
                        with ui.element("tr"):
                            with ui.element("td"):
                                ui.label("待配对视频").classes("muted")
                            with ui.element("td"):
                                ui.label(name).classes("break-all")
                                ui.button(icon="close", on_click=lambda item=name: remove_subtitle(item)).props(
                                    f'flat dense aria-label="移除字幕 {name}"').set_enabled(not busy)

    @action
    async def run_batch():
        nonlocal busy
        if busy or uploads or area.is_deleted:
            return
        rows = [row for row in rename_plan(videos, subtitles, chosen) if row["output"]]
        if not rows:
            raise ValueError("请先配对视频和字幕")
        synchronize = timing.value
        busy = True
        for item in (video_input, subtitle_input, timing):
            item.disable()
        render()
        feedback.set_text("正在对轴并更名…" if synchronize else "正在生成更名副本…")
        results, notes = [], []
        try:
            for row in rows:
                name, content = row["subtitle"], subtitles[row["subtitle"]]
                try:
                    if synchronize:
                        track = read_track(Path(name).suffix, content)
                        async with workbench.media_workers:
                            aligned = await asyncio.to_thread(sync_to_video, track, videos[row["video"]])
                        content = track.render(times=aligned["times"])
                        if aligned["warnings"]:
                            notes.append(f"{name} · {'；'.join(aligned['warnings'][:2])}")
                except UnreliableTiming as error:
                    notes.append(f"{name} · 已保留原时间码：{error}")
                except (ValueError, OSError) as error:
                    notes.append(f"{name} · 对轴失败：{error}")
                    continue
                results.append((row["output"], content))
            if area.is_deleted:
                return
            if len(results) == 1:
                filename, content = results[0]
                ui.download(content, filename=filename)
            elif results:
                def make_zip():
                    with TemporaryDirectory(dir=workbench.tmp, prefix="rename-") as folder:
                        files = []
                        for index, (filename, content) in enumerate(results):
                            path = Path(folder) / str(index)
                            path.write_bytes(content)
                            files.append((filename, path))
                        return named_bundle(workbench.tmp, files)

                archive = await asyncio.to_thread(make_zip)
                if not area.is_deleted:
                    ui.download(archive, filename="SubForge-批量重命名.zip")
            if not area.is_deleted:
                feedback.set_text("\n".join([f"已生成 {len(results)} 份字幕副本", *notes]))
        finally:
            busy = False
            if not area.is_deleted:
                for item in (video_input, subtitle_input, timing):
                    item.enable()
                render()

    render()
