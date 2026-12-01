from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path
from uuid import uuid4

from nicegui import ui

from ..adapters.media import audio_reference, mounted_file, probe, stream_options, subtitle_reference, sync
from ..core.naming import VIDEO, basename, rename_plan
from ..core.subtitles import FORMATS, read_track
from ..services.exports import bundle
from ..storage.project import publish
from .common import action, nas_dialog, shell


async def tools_page(workbench):
    shell("批量重命名")
    subtitles = []
    video_paths = {}
    overrides = {}
    target_names = {}
    candidates = {}
    references = {}
    rows = []
    with ui.card().classes("w-full"):
        with ui.row().classes("w-full items-center"):
            ui.button("浏览 NAS", icon="folder_open", on_click=lambda: open_nas()).props("outline")
            scale_field = ui.checkbox("允许估计帧率比例", value=False, on_change=lambda _: candidates.clear())
            sync_field = ui.switch("同时对轴", value=workbench.options["default_sync"])
        with ui.row().classes("w-full gap-5"):
            videos = ui.textarea("视频文件名列表，每行一个").classes("grow min-w-56")
            with ui.column().classes("grow"):
                ui.upload(multiple=True, auto_upload=True, label="上传待处理字幕",
                          on_upload=lambda event: add(event.file, False), max_file_size=32 * 1024 ** 2).classes("w-full")
                ui.upload(multiple=True, auto_upload=True, label="上传对轴参考字幕",
                          on_upload=lambda event: add(event.file, True), max_file_size=32 * 1024 ** 2).classes("w-full")
                ui.upload(multiple=True, auto_upload=True, label="上传对轴视频或文件名列表 TXT",
                          on_upload=lambda event: add_video(event.file), max_file_size=12 * 1024 ** 3).classes("w-full")
        with ui.row():
            ui.button("生成配对预览", on_click=lambda: refresh_preview())
            ui.button("估计对轴", icon="sync", on_click=lambda: sync_all()).props("outline")
            ui.button("预览导出", icon="download", on_click=lambda: export_dialog()).props("outline")
        messages = ui.label().classes("muted whitespace-pre-wrap")
    grid = ui.aggrid({"columnDefs": [
        {"field": "video", "headerName": "视频", "flex": 1}, {"field": "subtitle", "headerName": "字幕", "flex": 1},
        {"field": "name", "headerName": "目标文件名", "flex": 1}, {"field": "timing", "headerName": "对轴", "flex": 1},
        {"field": "reason", "headerName": "匹配依据", "flex": 1}], "rowData": []}).classes("w-full h-[28rem]")

    @action
    async def add(file, reference):
        name = basename(file.name)
        data = await file.read()
        await asyncio.to_thread(read_track, Path(name).suffix, data)
        if reference:
            references[name] = data
            candidates.clear()
            messages.set_text(f"已有 {len(references)} 份参考字幕，可点击配对行指定")
        else:
            subtitles.append((name, data))
        make_preview()

    @action
    async def add_video(file):
        name = basename(file.name)
        suffix = Path(name).suffix.lower()
        if suffix == ".txt":
            if file.size() > 1024 * 1024:
                raise ValueError("文件名列表最多 1 MiB")
            names = (await file.read()).decode("utf-8-sig")
            videos.set_value("\n".join(filter(None, (videos.value, names.strip()))))
        elif suffix in VIDEO:
            if name in video_paths:
                raise ValueError("已有同名视频，请先区分文件名")
            path = workbench.tmp / "tool-videos" / (uuid4().hex + suffix)
            await file.save(path)
            try:
                async with workbench.media_workers:
                    information = await asyncio.to_thread(probe, path)
                if not any(row.get("codec_type") == "video" for row in information.get("streams", [])):
                    raise ValueError("上传文件不含视频轨")
                video_paths[name] = path
            except BaseException:
                path.unlink(missing_ok=True)
                raise
        else:
            raise ValueError("请选择视频或 UTF-8 文件名列表")
        candidates.clear()
        make_preview()

    @action
    async def selected(paths):
        for relative in paths:
            try:
                path = await asyncio.to_thread(mounted_file, workbench.media, relative, VIDEO | FORMATS)
                if path.suffix.lower() in VIDEO:
                    if path.name in video_paths and video_paths[path.name] != path:
                        raise ValueError(f"{path.name} 已选自其他 NAS 目录，请区分同名视频")
                    video_paths[path.name] = path
                else:
                    if path.stat().st_size > 32 * 1024 * 1024:
                        raise ValueError("字幕超过单文件 32 MiB")
                    data = await asyncio.to_thread(path.read_bytes)
                    await asyncio.to_thread(read_track, path.suffix, data)
                    subtitles.append((path.name, data))
                    references.setdefault(path.name, data)
            except (ValueError, OSError) as error:
                ui.notify(f"{relative} · {error}", type="warning")
        make_preview()

    open_nas = nas_dialog(workbench, selected)

    def video_names():
        return list(dict.fromkeys([*video_paths, *[basename(name) for name in (videos.value or "").splitlines() if name.strip()]]))

    def make_preview():
        nonlocal rows
        rows = rename_plan([name for name, _ in subtitles], video_names(), overrides)
        groups = {}
        for row in rows:
            if row["video"]:
                groups.setdefault(row["video"], []).append(row)
        for overlapping in groups.values():
            if len(overlapping) <= 1:
                continue
            manual = [row for row in overlapping if row["id"] in overrides]
            for row in overlapping:
                if len(manual) == 1 and row is manual[0]:
                    row["name"] = Path(row["video"]).stem + Path(row["subtitle"]).suffix.lower()
                else:
                    row.update(video=None, name=None, reason="一部视频只配对一份字幕，请手动指定")
        for row in rows:
            identifier = row["id"]
            candidate = candidates.get(identifier, {})
            if candidate and candidate.get("video") != row["video"]:
                candidates.pop(identifier, None)
                candidate = {}
            row["name"] = target_names.get(identifier, row["name"]) if row["video"] else None
            if candidate.get("error"):
                row["timing"] = candidate["error"]
            elif candidate:
                row["timing"] = f"{candidate['offset']:+d} ms · {candidate['scale']:.5f}"
            else:
                row["timing"] = "待计算"
        counts = Counter(row["name"].casefold() for row in rows if row["name"])
        for row in rows:
            if row["name"] and counts[row["name"].casefold()] > 1:
                row.update(name=None, reason="目标文件名重复，请指定不同名称")
        grid.options["rowData"] = rows
        grid.update()

    @action
    async def refresh_preview():
        if sync_field.value:
            await sync_all()
        else:
            make_preview()

    reference_for = {}

    @action
    async def choose(row):
        identifier = row["id"]
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-lg"):
            ui.label(row["subtitle"]).classes("text-lg font-semibold")
            video = ui.select({"": "自动匹配", **{name: name for name in video_names()}},
                              value=overrides.get(identifier) if overrides.get(identifier) in video_names() else "",
                              label="视频配对").classes("w-full")
            reference = ui.select({"": "匹配视频 · 内封优先", **{name: name for name in references}},
                                  value=reference_for.get(identifier, ""), label="另选参考字幕").classes("w-full")
            target = ui.input("自定义输出文件名", value=target_names.get(identifier, "")).classes("w-full")
            candidate = candidates.get(identifier, {})
            if candidate:
                if candidate.get("error"):
                    ui.label(candidate["error"]).classes("problem")
                else:
                    for cue_id, old, new in candidate["samples"]:
                        ui.label(f"{cue_id} · {old} → {new} ms")
                    for warning in candidate["warnings"][:12]:
                        ui.label(warning).classes("problem")

            @action
            async def apply():
                if video.value:
                    if any(value == video.value and key != identifier for key, value in overrides.items()):
                        raise ValueError("该视频已有手动配对，请先解除原配对")
                    overrides[identifier] = video.value
                else:
                    overrides.pop(identifier, None)
                if target.value:
                    output = basename(target.value)
                    if Path(output).suffix.lower() != Path(row["subtitle"]).suffix.lower():
                        raise ValueError("请保留字幕扩展名")
                    target_names[identifier] = output
                else:
                    target_names.pop(identifier, None)
                if reference.value:
                    reference_for[identifier] = reference.value
                else:
                    reference_for.pop(identifier, None)
                if reference_for.get(identifier) != candidate.get("reference"):
                    candidates.pop(identifier, None)
                dialog.close()
                make_preview()

            ui.button("保存", on_click=apply)
            ui.button("关闭", on_click=dialog.close).props("flat")
        dialog.open()

    def calculate(row, selection, supplied_reference, video, allow_scale):
        identifier = row["id"]
        name, data = subtitles[identifier]
        track = read_track(Path(name).suffix, data)
        audio_index = None
        duration_ms = None
        if selection:
            reference = read_track(Path(selection).suffix, supplied_reference, "r")
        else:
            if not video:
                raise ValueError("请选择 NAS 视频、上传视频或指定参考字幕")
            info = probe(video)
            duration = info.get("format", {}).get("duration")
            if duration and duration != "N/A":
                duration_ms = round(float(duration) * 1000)
            selected = subtitle_reference(video, stream_options(info, "subtitle"), duration_ms)
            if selected:
                reference = selected[1]
            else:
                audio = audio_reference(stream_options(info, "audio"))
                if audio is None:
                    raise ValueError("没有合适的参考音轨")
                audio_index = audio["relative_index"]
                reference = video
        return {**sync(track, reference, audio_index=audio_index, allow_scale=allow_scale, duration_ms=duration_ms),
                "reference": selection, "video": row["video"]}

    @action
    async def sync_all():
        make_preview()
        for row in list(rows):
            identifier = row["id"]
            selection = reference_for.get(identifier)
            supplied_reference = references.get(selection)
            video = video_paths.get(row["video"])
            allow_scale = scale_field.value
            try:
                async with workbench.media_workers:
                    candidate = await asyncio.to_thread(calculate, row, selection, supplied_reference, video, allow_scale)
            except (ValueError, OSError) as error:
                candidate = {"error": str(error), "video": row["video"], "reference": selection}
            if (reference_for.get(identifier) == selection and references.get(selection) is supplied_reference
                    and video_paths.get(row["video"]) == video and scale_field.value == allow_scale):
                candidates[identifier] = candidate
            make_preview()
        messages.set_text(f"已生成 {sum('times' in value for value in candidates.values())} 个时间候选。点击表格行查看样本和警告。")

    @action
    async def export_dialog():
        make_preview()
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-3xl"):
            mode = ui.select({"rename": "仅重命名", "sync": "仅对轴", "both": "重命名并对轴"},
                             value="both" if sync_field.value else "rename", label="导出方式").classes("w-full")
            area = ui.column().classes("w-full max-h-96 overflow-auto")
            available = []

            def update():
                area.clear()
                available.clear()
                with area:
                    for row in rows:
                        candidate = candidates.get(row["id"], {})
                        name = row["name"] if mode.value != "sync" else Path(row["subtitle"]).stem + ".synced" + Path(row["subtitle"]).suffix
                        if not name or (mode.value != "rename" and "times" not in candidate):
                            ui.label(row["subtitle"] + " · 缺少配对或对轴候选").classes("muted")
                            continue
                        warnings = bool(candidate.get("warnings")) and mode.value != "rename"
                        uncertain = bool(row["video"]) and not row["confirmed"] and (
                            mode.value != "sync" or candidate.get("reference") is None)
                        notes = (" · 有对轴警告" if warnings else "") + (" · 请确认匹配版本" if uncertain else "")
                        choice = ui.checkbox(f"{row['subtitle']} → {name}{notes}", value=not (warnings or uncertain))
                        available.append((row["id"], name, candidate, choice))

            @action
            async def commit():
                paths = []
                from tempfile import TemporaryDirectory
                with TemporaryDirectory(dir=workbench.tmp, prefix="tool-export-") as folder:
                    for identifier, name, candidate, choice in available:
                        if not choice.value:
                            continue
                        original, content = subtitles[identifier]
                        if mode.value != "rename":
                            if candidates.get(identifier) is not candidate:
                                raise ValueError("部分对轴结果已变化，请重新生成导出预览")
                            track = read_track(Path(original).suffix, content)
                            content = track.render(times=candidate["times"])
                        paths.append(await asyncio.to_thread(publish, Path(folder) / name, content))
                    if not paths:
                        raise ValueError("请确认至少一个文件")
                    archive = await asyncio.to_thread(bundle, workbench.tmp, paths)
                ui.download(str(archive), filename="SubForge-批量工具.zip")
                dialog.close()

            mode.on_value_change(lambda _: update())
            update()
            with ui.row():
                ui.button("确认并下载副本", on_click=commit)
                ui.button("取消", on_click=dialog.close).props("flat")
        dialog.open()

    grid.on("cellClicked", lambda event: choose(event.args["data"]), args=["data"])
