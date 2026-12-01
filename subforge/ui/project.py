from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import httpx
from nicegui import ui

from ..adapters import catalog
from ..adapters.media import TEXT_CODEC, audio_reference, moviehash, probe, stream_options
from ..adapters.remote import OpenSubtitles
from ..core.engine import route
from ..core.naming import VIDEO, episode_code, subtitle_search_title
from ..core.subtitles import FORMATS
from ..storage.project import ROLES
from ..services import exports
from .common import action, nas_dialog, page_heading
from .delivery import delivery_panel
from .materials import ENCODINGS, LANGUAGES, infer, material_inputs
from .review import review_panel

MODES = {"audit": "双语校对", "proofread": "校对中文", "translate": "生成中文译文", "translate_aux": "从辅助译本转译"}


async def project_page(workbench, identifier: str, *, stage: str, episode: int | None):
    try:
        project = await asyncio.to_thread(workbench.open, identifier)
        settings = await asyncio.to_thread(project.settings)
        workspace = await asyncio.to_thread(project.workspace)
    except (ValueError, OSError) as error:
        page_heading("字幕工程")
        ui.label(str(error)).classes("problem")
        return
    heading = page_heading(settings["title"], back=True)
    with ui.row().classes("w-full justify-end"):
        ui.button("下载工程备份", icon="inventory_2", on_click=lambda: backup()).props("flat")
    notices = ui.label().classes("muted whitespace-pre-wrap")
    imported = ui.label().classes("muted whitespace-pre-wrap")

    with ui.tabs().props("align=left active-color=primary indicator-color=primary").classes("w-full") as tabs:
        overview = ui.tab("materials", label="素材")
        review_tab = ui.tab("review", label="审阅")
        delivery_tab = ui.tab("export", label="导出")
        delivery_tab.set_visibility(False)

    with ui.tab_panels(tabs, value=overview).classes("w-full bg-transparent"):
        with ui.tab_panel(overview):
            with ui.card().classes("w-full"):
                with ui.row().classes("w-full items-center"):
                    title = ui.input("工程名称", value=settings["title"]).classes("grow min-w-48")
                    language = ui.select({key: label for key, label in LANGUAGES.items() if key}, value=settings["language"], label="原语").classes("w-32")
                    ui.button("保存识别结果", on_click=lambda: update_identity()).props("flat")
                with ui.row().classes("w-full items-center"):
                    ui.label("关联作品").classes("muted")
                    association_area = ui.row().classes("items-center")
                    ui.button("编辑关联", on_click=lambda: edit_association()).props("flat")
            material_inputs(workbench, lambda files, role: upload_files(files, role), lambda paths, role: selected_nas(paths, role))
            with ui.expansion("更多导入选项").classes("w-full"):
                with ui.row().classes("w-full items-center gap-4"):
                    encoding = ui.select(ENCODINGS, value="utf-8", label="字幕编码").classes("min-w-40")
                    role = ui.select({"": "自动建议", **ROLES}, value="", label="字幕角色").classes("min-w-40")
                    import_episode = ui.select({0: "按文件名自动配对"}, value=0, label="导入位置").classes("min-w-52")
                    ui.button("浏览 NAS", icon="folder_open", on_click=lambda: open_nas()).props("outline")
                ui.upload(multiple=True, auto_upload=True, on_upload=lambda event: upload(event.file),
                          label="上传字幕或视频", max_file_size=12 * 1024 ** 3).classes("w-full")
                with ui.row().classes("w-full items-center"):
                    with ui.input("无视频文件时的名称") as filename:
                        filename.props('placeholder="作品.S01E01.mkv"')
                    ui.button("按文件名添加片集", on_click=lambda: add_filename()).props("outline")
            with ui.row().classes("w-full items-center"):
                ui.button("批量开始", icon="play_arrow", on_click=lambda: batch_start())
                ui.button("批量生成对轴候选", on_click=lambda: batch_timing()).props("outline")
                ui.button("确认整批对轴候选", on_click=lambda: confirm_bulk()).props("outline")
            info = ui.label().classes("muted")
            with ui.row().classes("items-center"):
                index = ui.number("片集页码", value=1, min=1, step=1).classes("w-24")
                chosen = ui.select({}, label="打开片集").classes("min-w-56")
            listing = ui.aggrid({"columnDefs": [
                {"field": "title", "headerName": "片集", "flex": 1}, {"field": "mode", "headerName": "操作", "flex": 1},
                {"field": "video", "headerName": "视频", "flex": 1}, {"field": "timing", "headerName": "时间", "flex": 1},
                {"field": "work", "headerName": "批次", "width": 110}], "rowData": []}).classes("w-full h-64")
            episode_panel = ui.column().classes("w-full")
            with ui.expansion("工程术语表", icon="translate").classes("w-full"):
                with ui.row().classes("w-full"):
                    term_name = ui.input("原词")
                    term_value = ui.input("确认译名")
                    term_alias = ui.input("别名，逗号分隔")
                    term_scope = ui.input("限定集号，可留空")
                with ui.row():
                    ui.button("保存并启用", on_click=lambda: save_term())
                    ui.button("扫描本地候选", on_click=lambda: scan_terms()).props("outline")
                terms_panel = ui.column().classes("w-full")
                candidate_panel = ui.column().classes("w-full")
        with ui.tab_panel(review_tab):
            review_picker = ui.select({}, label="片集").classes("w-44")
            reviewing = ui.column().classes("w-full")
            with reviewing:
                ui.label("开始处理后可打开片集审阅。").classes("muted")
        with ui.tab_panel(delivery_tab):
            delivery_area = ui.column().classes("w-full")

    log = []
    cached_rows = []
    active_episode = None
    active_review = None
    ready_rows = []
    media_lock = asyncio.Lock()

    def note(message):
        log.append(message)
        imported.set_text("\n".join(log[-8:]))

    @action
    async def upload(file):
        try:
            number = await workbench.uploaded(project, file, episode=import_episode.value or None,
                                              role=role.value, encoding=encoding.value)
        except (ValueError, OSError) as error:
            note(f"{file.name} · {error}")
            raise
        note(f"{file.name} · 已导入")
        await infer_language(file.name, number, role.value)
        await refresh()
        if active_episode == number:
            await show_episode(number)

    @action
    async def upload_files(files, selected_role):
        first = None
        for file in files:
            try:
                allowed = VIDEO if selected_role == "video" else FORMATS
                if Path(file.name).suffix.lower() not in allowed:
                    raise ValueError("文件类型与素材角色不符")
                number = await workbench.uploaded(project, file, episode=import_episode.value or None,
                                                  role="" if selected_role == "video" else selected_role, encoding=encoding.value)
                first = first or number
                note(f"{file.name} · 已导入")
                await infer_language(file.name, number, selected_role)
            except (ValueError, OSError) as error:
                note(f"{file.name} · {error}")
        await refresh()
        if first:
            await show_episode(active_episode or first)

    @action
    async def selected_nas(paths, selected_role=None):
        first = None
        for relative in paths:
            try:
                imported_role = role.value if selected_role is None else "" if selected_role == "video" else selected_role
                number = await asyncio.to_thread(workbench.imported_nas, project, relative, import_episode.value or None,
                                                 role=imported_role, encoding=encoding.value)
                first = first or number
                note(f"{relative} · 已导入")
                await infer_language(relative, number, selected_role or imported_role)
            except (OSError, ValueError) as error:
                note(f"{relative} · {error}")
        await refresh()
        if active_episode or first:
            await show_episode(active_episode or first)

    open_nas = nas_dialog(workbench, selected_nas)

    async def infer_language(name, number, role_name):
        if settings["language"] not in ("", "other") or role_name in ("c", "a", "r"):
            return
        _, hint, _ = infer(name)
        if not hint and Path(name).suffix.lower() in VIDEO:
            try:
                video = await asyncio.to_thread(workbench.video_path, project, project.episode(number))
                async with workbench.media_workers:
                    result = await asyncio.to_thread(probe, video)
                plausible = {stream["language"].casefold() for stream in stream_options(result, "audio") if stream["language"] != "und"}
                if len(plausible) == 1 and (audio := audio_reference(stream_options(result, "audio"))):
                    code = audio["language"].casefold()
                    hint = {"jpn": "ja", "eng": "en", "kor": "ko", "zho": "zh", "fra": "fr"}.get(code, code)
            except (ValueError, OSError):
                pass
        if hint in LANGUAGES and hint and settings["language"] in ("", "other"):
            await asyncio.to_thread(project.update_settings, settings["title"], hint)
            settings["language"] = hint
            language.set_value(hint)
            await auto_associate()

    @action
    async def update_identity():
        previous = settings["title"], settings["language"]
        await asyncio.to_thread(project.update_settings, title.value or "", language.value or "other")
        settings.update(await asyncio.to_thread(project.settings))
        heading.set_text(settings["title"])
        if previous != (settings["title"], settings["language"]) and (workspace.get("association") or {}).get("origin") == "auto":
            workspace["association"] = None
            await asyncio.to_thread(project.save_workspace, association=None)
            show_association()
        await refresh()
        await auto_associate()
        ui.notify("已保存工程识别结果")

    def show_association():
        association_area.clear()
        with association_area:
            if candidate := workspace.get("association"):
                ui.link(f"{candidate['provider']} {candidate['id']}", candidate["url"], new_tab=True)
            else:
                ui.label("未匹配").classes("muted")

    async def auto_associate():
        if not workbench.options["match_media"] or settings["language"] in ("", "other"):
            return
        async with media_lock:
            provider = "Bangumi" if settings["language"] == "ja" else "IMDb"
            query = settings["title"]
            key = [provider, query, workspace.get("release_year")]
            if workspace.get("association") or workspace.get("catalog_query") == key:
                return
            try:
                results = await catalog.search(workbench.client, provider, query, workbench.options["omdb"])
                candidate = catalog.exact(results, query, workspace.get("release_year"))
                workspace["catalog_query"] = key
                if candidate and not workspace.get("association"):
                    workspace["association"] = {**candidate, "origin": "auto"}
                await asyncio.to_thread(project.save_workspace, catalog_query=workspace["catalog_query"], association=workspace.get("association"))
                show_association()
            except (ValueError, httpx.HTTPError, KeyError, TypeError):
                return

    @action
    async def edit_association():
        current = workspace.get("association") or {}
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-xl"):
            provider = ui.select(["Bangumi", "IMDb"], value=current.get("provider", "Bangumi" if settings["language"] == "ja" else "IMDb"), label="来源").classes("w-full")
            query = ui.input("作品名称或编号", value=current.get("id", settings["title"])).classes("w-full")
            result_area = ui.column().classes("w-full")

            @action
            async def search():
                results = await catalog.search(workbench.client, provider.value, query.value or "", workbench.options["omdb"])
                result_area.clear()
                with result_area:
                    if not results:
                        ui.label("无匹配结果，可直接输入编号").classes("muted")
                    for entry in results:
                        with ui.row().classes("items-center w-full justify-between"):
                            ui.label(f"{entry['title'] or provider.value} · {entry['id']}")
                            if (current.get("provider"), current.get("id")) == (entry["provider"], entry["id"]):
                                ui.label("当前关联").classes("muted")
                                continue

                            @action
                            async def choose(candidate=entry):
                                async with media_lock:
                                    workspace["association"] = {**candidate, "origin": "manual"}
                                    await asyncio.to_thread(project.save_workspace, association=workspace["association"])
                                show_association()
                                dialog.close()
                                ui.notify("已保存关联")

                            ui.button("保存关联", on_click=choose)

            with ui.row():
                ui.button("搜索", on_click=search)
                ui.button("取消", on_click=dialog.close).props("flat")
        dialog.open()

    @action
    async def add_filename():
        if not (filename.value or "").strip():
            raise ValueError("请输入视频文件名")
        number = await asyncio.to_thread(project.set_lookup_name, filename.value)
        filename.set_value("")
        await refresh()
        await show_episode(number)

    def overview_rows():
        rows = project.episodes()
        for row in rows:
            roles = (row["roles"] or "").split(",")
            row["has_ref"] = "r" in roles
            try:
                row["mode"] = MODES[route(roles)[0]]
            except ValueError:
                row["mode"] = "待分配字幕"
        return rows

    @action
    async def refresh():
        nonlocal cached_rows
        rows = await asyncio.to_thread(overview_rows)
        info.set_text(f"{len(rows)} 集 · {sum(row['active_run'] is not None and row['done'] == row['batches'] for row in rows)} 集扫描完成"
                      f" · {sum(row['done'] for row in rows)}/{sum(row['batches'] for row in rows)} 批已验证")
        candidates = {row["id"]: row["title"] for row in rows}
        available_reviews = {row["id"]: row["title"] for row in rows if row["active_run"] is not None}
        if review_picker.options != available_reviews:
            review_picker.set_options(available_reviews, value=active_review if active_review in available_reviews else None)
        review_tab.set_enabled(bool(available_reviews))
        if list(chosen.options) != list(candidates):
            chosen.set_options(candidates, value=chosen.value if chosen.value in candidates else None)
            import_episode.set_options({0: "按文件名自动配对", **candidates}, value=import_episode.value if import_episode.value in candidates else 0)
        offset = max(0, int(index.value or 1) - 1) * 30
        data = [{"id": row["id"], "title": row["title"], "mode": row["mode"],
                 "video": json.loads(row["video"])["name"] if row["video"] else "",
                 "timing": "已确认" if row["timing"] else "候选待确认" if row["has_draft"] else "待准备",
                 "work": f"{row['done']}/{row['batches']}" + (f" · {row['failed']} 失败" if row["failed"] else "")}
                for row in rows[offset:offset + 30]]
        if data != cached_rows:
            cached_rows = data
            listing.options["rowData"] = data
            listing.update()
        await refresh_delivery()

    @action
    async def show_episode(number):
        nonlocal active_episode
        if not number:
            return
        number = int(number)
        active_episode = number
        episode, assets = await asyncio.gather(asyncio.to_thread(project.episode, number),
                                              asyncio.to_thread(project.assets, number))
        if active_episode != number:
            return
        if tabs.value == "materials" and workspace.get("episode") != number:
            await save_position("materials", number)
        present = {asset["role"]: asset["id"] for asset in assets if asset["role"]}
        try:
            operation = MODES[route(present)[0]]
        except ValueError:
            operation = None
        episode_panel.clear()
        with episode_panel, ui.card().classes("w-full"):
            with ui.row().classes("items-center justify-between w-full"):
                ui.label(episode["title"]).classes("text-lg font-semibold")
                if episode["active_run"] is not None:
                    ui.button("打开审阅", on_click=lambda: open_review(number)).props("outline")
            options = {0: "未指定", **{asset["id"]: asset["name"] for asset in assets}}
            for key, label in ROLES.items():
                control = ui.select(options, value=present.get(key, 0), label=label).classes("w-full")

                @action
                async def save_binding(event, selected_role=key):
                    await asyncio.to_thread(project.bind, number, selected_role, event.value or None)
                    await refresh()
                    await show_episode(number)

                control.on_value_change(save_binding)
                if key in present and any(asset["id"] == present[key] and not asset["confirmed"] for asset in assets):
                    if len({asset["digest"] for asset in assets if asset["hint"] == key}) > 1:
                        ui.button("确认当前" + label, on_click=lambda current=control, action=save_binding: action(current)).props("outline")
            with ui.row().classes("items-center"):
                ui.button("搜索在线字幕", on_click=lambda: search_dialog(number)).props("outline")
                if episode["video"]:
                    ui.button("查看内封轨与音轨", on_click=lambda: streams_dialog(number)).props("outline")
                if assets and len(chosen.options) > 1:
                    ui.button("移动误配字幕", on_click=lambda: move_dialog(number, assets)).props("outline")
            current = json.loads(episode["timing"] or "{}")
            draft = json.loads(episode["timing_draft"] or "{}")
            if current:
                ui.label("已确认时间 · " + current["reference"]).classes("muted")
            with ui.row().classes("w-full items-center"):
                ref_options = {"auto": "自动 · 内封优先", "original": "保留原时间"}
                ref_options.update({"asset:" + key: "外部参照 · " + ROLES[key] for key in present})
                selected = ui.select(ref_options, value="auto", label="时间参照").classes("min-w-56")
                stream = ui.input("手动轨号，可留空").props('placeholder="sub:2 或 audio:1"')
                scale = ui.checkbox("试算帧率比例")

                @action
                async def timing():
                    async with workbench.media_workers:
                        await asyncio.to_thread(workbench.timing_preview, project, number, (stream.value or "").strip() or selected.value,
                                                scale.value)
                    await refresh()
                    await show_episode(number)

                ui.button("生成对轴预览", on_click=timing).props("outline")
            if draft:
                display_timing(draft)

                @action
                async def confirm():
                    await asyncio.to_thread(workbench.confirm_selected_timing, project, number, episode["revision"], episode["timing_draft"])
                    await refresh()
                    await show_episode(number)

                ui.button("采用候选工作时间", on_click=confirm)

            @action
            async def start_one():
                await asyncio.to_thread(workbench.prepare, project, number)
                workbench.wake.set()
                await refresh()
                await show_episode(number)
                ui.notify("已排队")

            @action
            async def retry():
                await asyncio.to_thread(project.retry, number)
                workbench.wake.set()
                await refresh()

            with ui.row():
                if operation:
                    ui.button(operation, on_click=start_one)
                if episode["active_run"] is not None:
                    ui.button("重跑失败批次", on_click=retry).props("flat")

    @action
    async def move_dialog(number, assets):
        with ui.dialog() as dialog, ui.card().classes("w-96"):
            asset = ui.select({a["id"]: a["name"] for a in assets}, label="字幕").classes("w-full")
            target = ui.select({key: value for key, value in chosen.options.items() if key != number}, label="目标片集").classes("w-full")

            @action
            async def move():
                if not asset.value or not target.value:
                    raise ValueError("请选择字幕和目标片集")
                await asyncio.to_thread(project.relocate_asset, asset.value, target.value)
                dialog.close()
                await refresh()
                await show_episode(number)

            ui.button("移动", on_click=move)
        dialog.open()

    @action
    async def streams_dialog(number):
        video = await asyncio.to_thread(workbench.video_path, project, project.episode(number))
        async with workbench.media_workers:
            info_ = await asyncio.to_thread(probe, video)
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-2xl"):
            ui.label(video.name).classes("text-lg font-semibold")
            for kind in ("subtitle", "audio"):
                for item in stream_options(info_, kind, text_only=False):
                    label = "sub" if kind == "subtitle" else "audio"
                    with ui.row().classes("items-center w-full"):
                        ui.label(f"{label}:{item['index']} · {item['language']} · {item['title'] or item['codec']}")
                        if item["incomplete"]:
                            ui.label("特殊或不完整轨").classes("muted")
                        if kind == "subtitle":
                            if item["codec"] not in TEXT_CODEC:
                                ui.label("请另行导入文本字幕").classes("muted")
                                continue
                            destination = ui.select(ROLES, value="r", label="作为素材").classes("min-w-36")

                            @action
                            async def take(track=item, field=destination):
                                async with workbench.media_workers:
                                    await asyncio.to_thread(workbench.take_embedded, project, number, track["index"], field.value)
                                dialog.close()
                                await show_episode(number)
                                await refresh()

                            ui.button("提取", on_click=take).props("outline")
            ui.button("关闭", on_click=dialog.close).props("flat")
        dialog.open()

    @action
    async def search_dialog(number):
        episode = await asyncio.to_thread(project.episode, number)
        video = json.loads(episode["video"] or "{}")
        lookup = video.get("name") or episode["lookup_name"] or episode["title"]
        code = episode_code(lookup) or episode_code(episode["code"])
        parsed = re.fullmatch(r"S(\d+)E(\d+)", code or "")
        query, release_year = subtitle_search_title(lookup)
        remote = OpenSubtitles(workbench.client, workbench.options["opensubtitles"], workbench.options["subtitle_token"])
        with ui.dialog() as dialog, ui.card().classes("w-[min(950px,95vw)] max-w-full"):
            ui.label("OpenSubtitles").classes("text-lg font-semibold")
            with ui.row().classes("w-full"):
                title = ui.input("片名", value=query or settings["title"]).classes("grow")
                language = ui.input("语言代码", value=settings["language"]).classes("w-28")
                year = ui.number("年份", value=release_year, min=1888, step=1).classes("w-24")
                season = ui.number("季", value=int(parsed[1]) if parsed else None, min=0).classes("w-20")
                installment = ui.number("集", value=int(parsed[2]) if parsed else None, min=0).classes("w-20")
                destination = ui.select(ROLES, value="s", label="导入角色").classes("min-w-32")
            area = ui.column().classes("w-full max-h-96 overflow-auto")

            @action
            async def search():
                signature = ""
                if video:
                    try:
                        path = await asyncio.to_thread(workbench.video_path, project, episode)
                        signature = await asyncio.to_thread(moviehash, path)
                    except (ValueError, OSError):
                        ui.notify("视频指纹无法使用，改按名称查询", type="warning")
                matches = await remote.search(title.value or "", language.value or "", signature,
                                              int(season.value) if season.value is not None else None,
                                              int(installment.value) if installment.value is not None else None,
                                              year=int(year.value) if year.value is not None else None)
                area.clear()
                with area:
                    if not matches:
                        ui.label("没有找到字幕")
                    for match in matches[:60]:
                        with ui.row().classes("w-full items-center justify-between"):
                            ui.label(f"{'指纹' if match['exact'] else '名称'} · {match['language']} · {match['title'] or ''} "
                                     f"{match['season'] or ''}x{match['episode'] or ''} · {match['release'] or match['name']}").classes("grow")

                            @action
                            async def download(candidate=match):
                                name, content, remaining = await remote.download(candidate["id"])
                                await asyncio.to_thread(project.import_subtitle, name, content, episode=number, role=destination.value,
                                                        origin=f"OpenSubtitles:{candidate['id']} · {candidate['release']}")
                                dialog.close()
                                await show_episode(number)
                                await refresh()
                                ui.notify(f"已导入 · 剩余额度 {remaining if remaining is not None else '未知'}")

                            ui.button("选择并下载", on_click=download).props("outline")

            with ui.row():
                ui.button("搜索", on_click=search)
                ui.button("关闭", on_click=dialog.close).props("flat")
        dialog.open()

    async def all_operations(method, picked, message):
        details = []
        count = 0
        for row in picked:
            try:
                await asyncio.to_thread(method, row)
                count += 1
            except (ValueError, OSError) as error:
                details.append(f"{row['title']} · {error}")
        notices.set_text(f"{message} {count} 集" + ("\n" + "\n".join(details[:12]) if details else ""))
        await refresh()
        if active_episode:
            await show_episode(active_episode)
        return count

    @action
    async def batch_start():
        try:
            rows = await asyncio.to_thread(overview_rows)
            waiting = [row for row in rows if (row["video"] or row["has_ref"]) and not row["timing"]]
            waiting_ids = {row["id"] for row in waiting}
            added = await all_operations(lambda row: workbench.prepare(project, row["id"]),
                                         [row for row in rows if row["id"] not in waiting_ids], "已入队")
            if waiting:
                ready = notices.text
                async with workbench.media_workers:
                    await all_operations(lambda row: workbench.timing_preview(project, row["id"]),
                                         [row for row in waiting if not row["has_draft"]], "已生成对轴候选")
                notices.set_text(ready + "\n" + notices.text + "\n有视频的片集确认工作时间后可入队。")
            if added and not waiting:
                await open_review(active_episode if active_episode in review_picker.options else next(iter(review_picker.options)))
        finally:
            workbench.wake.set()

    @action
    async def batch_timing():
        async with workbench.media_workers:
            await all_operations(lambda row: workbench.timing_preview(project, row["id"]),
                                 [row for row in await asyncio.to_thread(overview_rows) if (row["video"] or row["has_ref"]) and not row["timing"]],
                                 "已生成候选")

    @action
    async def confirm_bulk():
        drafts = await asyncio.to_thread(project.rows, "SELECT * FROM episode WHERE timing_draft IS NOT NULL ORDER BY code")
        if not drafts:
            raise ValueError("没有对轴候选")
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-3xl"):
            picks = []
            with ui.column().classes("w-full max-h-96 overflow-auto"):
                for row in drafts:
                    draft = json.loads(row["timing_draft"])
                    flagged = any(result["warnings"] for result in draft["roles"].values())
                    control = ui.checkbox(row["title"], value=not flagged)
                    picks.append((row, control))
                    display_timing(draft)

            @action
            async def apply():
                selected = [row for row, control in picks if control.value]
                if not selected:
                    raise ValueError("请选择核对过的候选")
                dialog.close()
                await all_operations(lambda row: workbench.confirm_selected_timing(project, row["id"], row["revision"], row["timing_draft"]),
                                     selected, "已确认工作时间")

            ui.button("确认选中的候选", on_click=apply)
            ui.button("取消", on_click=dialog.close).props("flat")
        dialog.open()

    @action
    async def open_review(number):
        nonlocal active_review
        if not number:
            return
        await asyncio.to_thread(project.active, number)
        active_review = number
        if review_picker.value != number:
            review_picker.set_value(number)
        tabs.set_value(review_tab)
        await save_position("review", number)
        reviewing.clear()
        with reviewing:
            await review_panel(workbench, project, number, refresh_delivery)

    async def save_position(target, number):
        if (workspace.get("stage"), workspace.get("episode")) == (target, number):
            return
        workspace.update(stage=target, episode=number)
        await asyncio.to_thread(project.save_workspace, stage=target, episode=number)

    async def refresh_delivery():
        nonlocal ready_rows
        rows = await asyncio.to_thread(exports.ready, project)
        changed = [item["id"] for item in rows] != [item["id"] for item in ready_rows]
        ready_rows = rows
        delivery_tab.set_visibility(bool(rows))
        if tabs.value == "export":
            if not rows:
                tabs.set_value(review_tab if review_picker.options else overview)
            elif changed:
                show_delivery()

    def show_delivery():
        delivery_area.clear()
        with delivery_area:
            delivery_panel(workbench, project, ready_rows)

    @action
    async def on_stage(event):
        if event.value == "export":
            if not ready_rows:
                tabs.set_value(review_tab if review_picker.options else overview)
                return
            show_delivery()
            await save_position("export", active_review or active_episode)
        elif event.value == "review":
            if not active_review and review_picker.options:
                await open_review(active_episode if active_episode in review_picker.options else next(iter(review_picker.options)))
            else:
                await save_position("review", active_review)
        elif event.value == "materials":
            await save_position("materials", active_review or active_episode)

    @action
    async def backup():
        from ..storage.backup import export_backup
        path = await asyncio.to_thread(export_backup, project, workbench.tmp)
        ui.download(str(path), filename=f"{project.id}.subforge.zip")

    @action
    async def save_term():
        await asyncio.to_thread(project.save_term, term_name.value or "", term_value.value or "", term_alias.value or "", term_scope.value or "")
        await fill_terms()
        ui.notify("已保存，重新开始相关片集以应用变更")

    async def fill_terms():
        terms = await asyncio.to_thread(project.terms)
        terms_panel.clear()
        with terms_panel:
            for term in terms:
                ui.label(f"{term['name']} → {term['translation']} · {term['scope'] or '全工程'}")

    @action
    async def scan_terms():
        candidates = await asyncio.to_thread(workbench.candidates, project)
        candidate_panel.clear()
        with candidate_panel:
            if not candidates:
                ui.label("暂无重复术语候选，可手动添加").classes("muted")
            with ui.row().classes("gap-2"):
                for word, count in candidates:
                    ui.button(f"{word} · {count}", on_click=lambda value=word: pick_term(value)).props("outline no-caps")

    @action
    async def pick_term(word):
        term_name.set_value(word)
        matches = await asyncio.to_thread(workbench.examples, project, word)
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-xl"):
            ui.label(word).classes("text-lg font-semibold")
            for episode, original, chinese in matches:
                ui.label(episode).classes("muted")
                ui.label(original)
                ui.label(chinese)
            if not matches:
                ui.label("暂时没有双语候选例句").classes("muted")
            ui.button("关闭", on_click=dialog.close).props("flat")
        dialog.open()

    listing.on("cellClicked", lambda event: show_episode((event.args.get("data") or {}).get("id")), args=["data"])
    chosen.on_value_change(lambda event: show_episode(event.value))
    index.on_value_change(lambda _: refresh())
    tabs.on_value_change(on_stage)
    review_picker.on_value_change(lambda event: open_review(event.value) if active_review != event.value else None)
    requested_stage = stage or workspace.get("stage", "materials")
    requested_episode = episode or workspace.get("episode")
    await refresh()
    await fill_terms()
    show_association()
    if requested_stage in ("review", "export") and review_picker.options:
        await open_review(requested_episode if requested_episode in review_picker.options else next(iter(review_picker.options)))
        if requested_stage == "export" and ready_rows:
            tabs.set_value(delivery_tab)
    elif chosen.options:
        await show_episode(requested_episode if requested_episode in chosen.options else next(iter(chosen.options)))
    if settings["language"] in ("", "other") and chosen.options:
        async def initial_source():
            number = next(iter(chosen.options))
            info = project.episode(number)
            if info["video"]:
                await infer_language(json.loads(info["video"])["name"], number, "video")

        ui.timer(.15, action(initial_source), once=True)
    else:
        ui.timer(.15, action(auto_associate), once=True)
    ui.timer(3, refresh)


def display_timing(draft):
    ui.label(draft["reference"]).classes("muted")
    for role, result in draft["roles"].items():
        ui.label(f"{ROLES[role]} · {result['offset']:+d} ms · 比例 {result['scale']} · {len(result['times'])} 条")
        ui.label(" / ".join(f"{item[0]} {item[1]} → {item[2]} ms" for item in result["samples"])).classes("muted")
        if result["warnings"]:
            ui.label("；".join(result["warnings"][:6])).classes("problem")
