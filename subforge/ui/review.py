from __future__ import annotations

import asyncio
import re
from uuid import uuid4

from nicegui import ui

from ..adapters.media import preview_clip
from ..core.assembly import pair_parts, statuses, visible
from ..core.subtitles import CREDIT, timestamp
from ..services import exports, review
from .common import action


async def review_panel(workbench, project, episode: int, updated):
    state, token, (entries, blocked) = await asyncio.to_thread(review.choices_snapshot, workbench, project, episode)
    run, plan, tracks, cues, batches, ai, decisions, usage = state
    base, working = tracks[plan["target"]]
    selected = plan["groups"][0]["id"] if plan["groups"] else None
    lock = asyncio.Lock()
    with ui.row().classes("w-full items-center justify-between"):
        summary = ui.label().classes("muted")
        confirm = ui.button("确认本集", on_click=lambda: approve()).props("unelevated")
    with ui.row().classes("items-center gap-3"):
        filter_ = ui.select({"all": "全部", "todo": "待确认", "blocked": "需处理", "done": "已确认"},
                            value="all", label="状态筛选").props("outlined dense").classes("w-32")
        page = ui.number(label="页码", value=1, min=1, step=1).classes("w-24")
        rows_label = ui.label().classes("muted")
    with ui.element("div").classes("sf-review w-full"):
        grid = ui.aggrid({"columnDefs": [
            {"field": "time", "headerName": "时间码", "width": 125},
            {"field": "source", "headerName": "原文", "flex": 1, "minWidth": 120, "wrapText": True, "autoHeight": True},
            {"field": "current", "headerName": "现有中文", "flex": 1, "minWidth": 120, "wrapText": True, "autoHeight": True},
            {"field": "suggestion", "headerName": "建议", "flex": 1, "minWidth": 120, "wrapText": True, "autoHeight": True},
            {"field": "status", "headerName": "状态", "width": 100},
        ], "rowData": [], "rowSelection": {"mode": "singleRow", "checkboxes": False, "enableClickSelection": True}},
            theme="quartz").classes("sf-grid w-full h-96 min-w-0")
        detail = ui.column().classes("w-full min-w-0")
    mapped = {}
    deliver_message = ui.label().classes("muted whitespace-pre-wrap")

    def render_grid():
        mapped.clear()
        rows = []
        todo = sum(not item.confirmed and not item.blocked for items in entries.values() for item in items)
        complete = sum(item.confirmed and not item.blocked for items in entries.values() for item in items)
        attention = set(blocked)
        for record in statuses(plan, cues, ai, decisions):
            group, model, _, proposals, _, _, _ = record
            key = group["id"]
            mapped[key] = record
            items = entries[key]
            if any(item.blocked for item in items):
                attention.add(key)
            state = "blocked" if key in attention else "todo" if any(not item.confirmed for item in items) else "done"
            if filter_.value not in ("all", state):
                continue
            source = group["source"] or (group["target"] if plan["mode"].startswith("translate") else [])
            start = min(cues[c].start for c in group["target"] + source)
            rows.append({"id": key, "time": timestamp(start), "source": " / ".join(cues[i].visible for i in source),
                         "current": " / ".join(visible(item.current) for item in items if item.current),
                         "suggestion": " / ".join(value["text"] for value in proposals.values()) or
                         ("建议保留" if model["status"] == "keep" else model.get("reason", "")),
                         "status": {"blocked": "需处理", "todo": "待确认", "done": "已确认"}[state]})
        offset = max(0, int(page.value or 1) - 1) * 40
        if grid.options["rowData"] != rows[offset:offset + 40]:
            grid.options["rowData"] = rows[offset:offset + 40]
            grid.update()
        rows_label.set_text(f"{len(rows)} 项 · 每页 40 项")
        confirm.set_text(f"确认本集（{todo} 条）")
        confirm.set_enabled(todo > 0)
        problems = [batch["error"] for batch in batches if batch["status"] == "failed"]
        summary.set_text(f"已确认 {complete} / {sum(map(len, entries.values()))} 条 · {len(attention)} 组需处理 · "
                         f"已验证 {sum(batch['status'] == 'done' for batch in batches)}/{len(batches)} 批"
                         + (f" · {problems[0]}" if problems else ""))
        return todo, attention

    async def load_state(*, show_detail=False):
        nonlocal token, entries, blocked, batches, ai, decisions, usage
        fresh, revision, (new_entries, new_blocked) = await asyncio.to_thread(review.choices_snapshot, workbench, project, episode)
        if fresh[0]["id"] != run["id"]:
            raise ValueError("当前片集已更换任务，请重新打开审阅")
        token, entries, blocked = revision, new_entries, new_blocked
        batches, ai, decisions, usage = fresh[4:]
        render_grid()
        if show_detail and selected in mapped:
            show(selected)

    async def prepare(mode):
        path = await asyncio.to_thread(exports.prepare, workbench, project, episode, mode)
        deliver_message.set_text("该集成品已通过检查，可前往「导出」。")
        await updated()
        return path

    @action
    async def approve():
        async with lock:
            number = await asyncio.to_thread(review.confirm_episode, project, episode, run["id"], token, entries)
            await load_state(show_detail=True)
            if number:
                ui.notify(f"已确认本集 {number} 条")
            todo, attention = render_grid()
            if not todo and not attention and "s" in tracks:
                try:
                    await prepare("bilingual")
                except (ValueError, OSError) as error:
                    deliver_message.set_text(str(error))
            await updated()

    def show(group_id):
        nonlocal selected
        if not group_id or group_id not in mapped:
            return
        selected = group_id
        detail.clear()
        group, model, general, proposals, _, _, _ = mapped[group_id]
        source = group["source"]
        joined = " ".join(cues[cue_id].visible for cue_id in source)
        with detail, ui.card().classes("w-full"):
            ui.label("当前字幕").classes("text-lg font-semibold")
            if joined:
                ui.label(joined).classes("muted whitespace-pre-wrap")
            if model.get("reason"):
                ui.label(model["reason"]).classes("muted")
            for entry in entries[group_id]:
                editor(entry, group_id, joined or (cues[entry.cue].visible if plan["mode"] == "translate" else ""), proposals.get(entry.cue, {}))
            if group_id in blocked or group["status"] == "bypass" or (plan["mode"] == "audit" and len(group["target"]) > 1):
                controls(group, model, general, joined)
            if project.episode(episode)["video"]:
                @action
                async def play():
                    video = await asyncio.to_thread(workbench.video_path, project, project.episode(episode))
                    mark = min(cues[cue_id].start for cue_id in group["target"] + source)
                    changes = {item.cue: item.text for item in entries[group_id] if item.text and not item.blocked}
                    content = base.render(changes, working, utf8=True)
                    filename = uuid4().hex + ".mp4"
                    async with workbench.media_workers:
                        await asyncio.to_thread(preview_clip, video, base.format, content, mark, workbench.tmp / "preview" / filename)
                    with ui.dialog() as dialog, ui.card().classes("w-full max-w-3xl"):
                        ui.video("/preview/" + filename).classes("w-full")
                        ui.button("关闭", on_click=dialog.close).props("flat")
                    dialog.open()

                ui.button("视频片段预览", on_click=play).props("flat")

    def editor(entry, group_id, original, suggestion):
        choices = {key: label for key, label in review.CHOICES.items() if key != "keep" or entry.current is not None}
        with ui.column().classes("w-full gap-2"):
            if suggestion.get("reason"):
                ui.label(suggestion["reason"]).classes("muted")
            choice = ui.select(choices, value=entry.choice, label="处理方式").props("outlined dense").classes("w-full")
            field = ui.textarea("最终字幕", value=(entry.manual if entry.manual is not None else entry.text)).props("outlined dense autogrow").classes("w-full")
            field.set_visibility(entry.choice == "manual")
            issue = ui.label(entry.blocked).classes("problem")
            with ui.column().classes("sf-subtitle w-full items-center"):
                text = ui.label(visible(entry.text) or "待确认中文").classes("font-semibold whitespace-pre-wrap")
                if original:
                    ui.label(original).classes("muted whitespace-pre-wrap")

        @action
        async def edit(event):
            async with lock:
                current = next(item for item in entries[group_id] if item.cue == entry.cue)
                if event.sender is field and choice.value != "manual":
                    return
                if event.sender is choice and choice.value == "manual" and current.manual is None and field.value != current.text:
                    field.set_value(current.text)
                field.set_visibility(choice.value == "manual")
                await asyncio.to_thread(review.save_choice, project, episode, run["id"], current, choice.value, field.value or "")
                await load_state()
                saved = next(item for item in entries[group_id] if item.cue == entry.cue)
                text.set_text(visible(saved.text) or "待确认中文")
                issue.set_text(saved.blocked)
                deliver_message.set_text("")
                await updated()

        choice.on_value_change(edit)
        field.on_value_change(edit)

    def controls(group, model, general, joined):
        cuts = ui.input("原文切分位置（逗号分隔）", value=",".join(map(str, general.get("cuts", [])))).classes("w-full") \
            if plan["mode"] == "audit" and joined and len(group["target"]) > 1 else None
        insertion = ui.textarea("补译中文", value=general.get("text", "")).classes("w-full") if not group["target"] and joined else None

        @action
        async def group_decision(value):
            async with lock:
                indices = []
                if value == "resolve" and joined and group["target"] and plan["mode"] == "audit":
                    indices = [int(part) for part in re.split(r"[，,\s]+", (cuts.value or "").strip()) if part] if cuts else []
                    pair_parts(joined, len(group["target"]), indices)
                if value == "insert" and not (insertion.value or "").strip():
                    raise ValueError("请填写补译文字")
                await asyncio.to_thread(project.review, episode, run["id"], group["key"], "_", general.get("version", 0),
                                        {"state": value, "cuts": indices, "text": insertion.value if insertion else ""})
                await load_state(show_detail=True)
                await updated()

        with ui.row():
            if model["status"] != "bypass":
                if group["source"] and group["target"]:
                    ui.button("确认对应关系", on_click=lambda: group_decision("resolve")).props("outline")
                if not group["source"] or not group["target"]:
                    ui.button("确认旁路", on_click=lambda: group_decision("exclude")).props("outline")
                if insertion:
                    ui.button("确认补译", on_click=lambda: group_decision("insert"))
            elif group["target"] and all(CREDIT.fullmatch(cues[c].visible) for c in group["target"]):
                ui.button("署名移入成品元数据", on_click=lambda: group_decision("remove_credit")).props("outline")

    @action
    async def remap_dialog():
        eligible = {group["id"]: f"{group['id']} · {' '.join(group['target']) or '空'} / {' '.join(group['source']) or '空'}"
                    for group in plan["groups"] if group["status"] != "bypass"}
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-2xl"):
            groups = ui.select(eligible, multiple=True, label="选择要调整的组").classes("w-full")
            definition = ui.textarea("每行填写一组中文 ID | 原文 ID（例如 c2 c3 | s2）").classes("w-full")

            def populate(event):
                chosen = set(event.value)
                definition.set_value("\n".join(" ".join(group["target"]) + " | " + " ".join(group["source"])
                                               for group in plan["groups"] if group["id"] in chosen))

            @action
            async def commit():
                mapping = []
                for line in (definition.value or "").splitlines():
                    if not line.strip():
                        continue
                    ours, bar, source = line.partition("|")
                    if not bar:
                        raise ValueError("每行以 | 分隔两侧字幕 ID")
                    mapping.append({"target": ours.split(), "source": source.split()})
                await asyncio.to_thread(workbench.remap, project, episode, run["id"], groups.value or [], mapping)
                workbench.wake.set()
                dialog.close()
                ui.notify("已更新对齐，受影响的组已重新排队")
                ui.navigate.to(f"/project/{project.id}?stage=review&episode={episode}")

            groups.on_value_change(populate)
            ui.button("应用对齐并重新排队", on_click=commit)
            ui.button("关闭", on_click=dialog.close).props("flat")
        dialog.open()

    @action
    async def check_format(mode):
        await prepare(mode)

    def change_filter(_):
        page.set_value(1)
        render_grid()

    filter_.on_value_change(change_filter)
    page.on_value_change(lambda _: render_grid())
    grid.on("cellClicked", lambda event: show((event.args.get("data") or {}).get("id")), args=["data"])
    with ui.row():
        ui.button("刷新审阅结果", on_click=action(lambda: load_state(show_detail=True))).props("flat")
        if plan["mode"] == "audit":
            ui.button("调整对齐组", on_click=remap_dialog).props("outline")
        if "s" in tracks:
            ui.button("生成双语 ASS", on_click=lambda: check_format("bilingual")).props("outline")
        else:
            ui.button("仅导出中文", on_click=lambda: check_format("translation" if plan["mode"].startswith("translate") else "copy")).props("outline")
        if "s" in tracks and not plan["mode"].startswith("translate"):
            with ui.button("中文副本").props("flat"):
                with ui.menu():
                    ui.menu_item("保留原时间", lambda: check_format("copy"))
                    ui.menu_item("校对并对轴", lambda: check_format("synced"))

    render_grid()
    if selected:
        show(selected)

    async def poll():
        if not lock.locked() and any(batch["status"] in ("queued", "running") for batch in batches):
            async with lock:
                try:
                    waiting = selected in blocked and blocked[selected] == "等待模型结果"
                    await load_state()
                    if waiting and selected not in blocked:
                        show(selected)
                except (ValueError, OSError):
                    return

    ui.timer(2, poll)
