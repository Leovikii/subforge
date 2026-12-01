from __future__ import annotations

import asyncio
import functools
import sqlite3
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import httpx
from nicegui import ui

from ..core.naming import VIDEO
from ..core.subtitles import FORMATS

THEME = """
body.body--dark { background: #1e1e2e; color: #cdd6f4; font-family: Inter, 'Noto Sans CJK SC', system-ui, sans-serif; }
.q-card, .sf-material { background: #181825; box-shadow: none !important; border: 1px solid #313244; border-radius: 13px; }
.q-header { background: #181825 !important; border-bottom: 1px solid #313244; }
.sf-sidebar { background: #181825 !important; }
.sf-nav-link { display: flex; align-items: center; gap: 10px; padding: 10px 12px; border-radius: 8px; color: #a6adc8; text-decoration: none; }
.sf-nav-link:hover, .sf-nav-link[aria-current] { background: #30263a; color: #f5c2e7; }
.nicegui-sub-pages { display: flex; flex-direction: column; gap: 16px; width: 100%; }
.nicegui-content { width: min(1280px, 100%); margin-inline: auto; padding: 32px 24px 54px; }
.problem { color: #fab387; }
.muted { color: #a6adc8; }
.q-btn.bg-primary, .q-btn.bg-primary .q-btn__content { color: #11111b !important; }
.sf-assets, .sf-review { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; align-items: start; }
.sf-rename-table { table-layout: fixed; min-width: 420px; }
.sf-rename-table th, .sf-rename-table td { padding: 8px; text-align: left; vertical-align: top; }
.sf-rename-table td { border-top: 1px solid #313244; }
.sf-rename-table th:first-child { width: 42%; }
.sf-review { grid-template-columns: minmax(0, 2.4fr) minmax(240px, 1fr); }
.sf-subtitle { background:#11111b; border:1px solid #313244; padding:16px 10px; border-radius:8px; text-align:center; }
.sf-grid { --ag-background-color:#181825; --ag-header-background-color:#252538; --ag-border-color:#313244; --ag-foreground-color:#cdd6f4; --ag-row-hover-color:#30263a; --ag-selected-row-background-color:#3a2c40; }
.sf-list { max-width: 1080px; margin-inline: auto; }
.sf-project-row { display:grid; align-items:center; grid-template-columns:minmax(140px,2fr) minmax(95px,1fr) minmax(70px,.65fr) minmax(95px,1fr); gap:14px; }
.sf-project-row:hover { background: #29273a; }
.sf-project-row .q-linear-progress { height:4px; }
@media (max-width: 720px) {
  .nicegui-content { padding: 24px 14px 40px; }
  .sf-assets, .sf-review { grid-template-columns: minmax(0, 1fr); }
  .sf-project-row { grid-template-columns: minmax(0, 1fr) minmax(70px, .6fr); }
}
"""


def navigation():
    ui.dark_mode(True)
    ui.colors(primary="#f5c2e7", secondary="#a6e3a1", accent="#fab387", dark="#181825", dark_page="#1e1e2e")
    ui.add_css(THEME)
    with ui.header().classes("items-center gap-2 px-4 py-2"):
        toggle = ui.button(icon="menu", on_click=lambda: drawer.toggle()).props('flat round aria-label="切换导航菜单"')
        with ui.link(target="/").classes("flex items-center gap-2 text-lg font-semibold text-white no-underline"):
            ui.icon("subtitles").classes("text-primary")
            ui.label("字幕工坊")
    drawer = ui.left_drawer(bordered=True).props("width=208 breakpoint=900").classes("sf-sidebar")
    toggle.props(f"aria-controls={drawer.html_id}")
    links = {}
    with drawer, ui.element("nav").props('aria-label="全局导航"').classes("flex flex-col gap-1 p-3"):
        for path, label, icon in (("/", "字幕工程", "folder_open"), ("/tools", "批量重命名", "drive_file_rename_outline"),
                                  ("/settings", "设置", "settings")):
            with ui.link(target=path).classes("sf-nav-link") as link:
                ui.icon(icon).props('aria-hidden="true"')
                ui.label(label)
            links[path] = link

    router = ui.context.client.sub_pages_router

    def highlight(location):
        path = urlsplit(location).path.rstrip("/") or "/"
        current = "/" if path.startswith("/project/") else path
        for destination, link in links.items():
            if current == destination:
                link.props("aria-current=page")
            else:
                link.props(remove="aria-current")

    def on_path_changed(location):
        highlight(location)
        drawer.client.run_javascript(f'if (matchMedia("(max-width: 900px)").matches) getElement({drawer.id})?.hide()')

    def on_drawer_changed(event):
        toggle.props(f'aria-expanded={str(bool(event.value)).lower()}')

    drawer.on_value_change(on_drawer_changed)
    highlight(router.current_path)
    router.on_path_changed(on_path_changed)


def page_heading(title: str, *, back=False):
    if back:
        ui.link("← 返回项目", "/").classes("muted no-underline")
    with ui.element("h1").classes("m-0 text-3xl sm:text-4xl font-bold"):
        return ui.label(title)


def action(function):
    @functools.wraps(function)
    async def guarded(*args, **kwargs):
        try:
            return await function(*args, **kwargs)
        except (ValueError, OSError, sqlite3.Error, httpx.HTTPError) as error:
            ui.notify(str(error), type="negative", timeout=6500)
    return guarded


def nas_dialog(workbench, selected, *, suffixes=VIDEO | FORMATS):
    current = ""
    page = 0
    picks = set()
    with ui.dialog() as dialog, ui.card().classes("w-[min(880px,95vw)] max-w-full gap-3"):
        ui.label("NAS 媒体目录").classes("text-lg font-semibold")
        address = ui.label().classes("muted break-all")
        area = ui.column().classes("w-full max-h-96 overflow-auto gap-1")
        with ui.row().classes("w-full justify-between"):
            selection = ui.label("已选 0 项").classes("muted")
            with ui.row():
                ui.button("取消", on_click=dialog.close).props("flat")

                @action
                async def accept():
                    if not picks:
                        raise ValueError("请选取文件")
                    dialog.close()
                    await selected(sorted(picks))

                ui.button("导入选中项", on_click=accept)

    def mark(path, value):
        if value:
            picks.add(path)
        else:
            picks.discard(path)
        selection.set_text(f"已选 {len(picks)} 项")

    @action
    async def show(relative="", index=0):
        nonlocal current, page
        rows = await asyncio.to_thread(workbench.browse, relative)
        rows = [row for row in rows if row["directory"] or PurePosixPath(row["path"]).suffix.lower() in suffixes]
        current, page = relative, index
        address.set_text("/" + current)
        area.clear()
        with area:
            with ui.row().classes("w-full items-center"):
                if current:
                    parent = str(PurePosixPath(current).parent)
                    ui.button("上一级", icon="arrow_upward", on_click=lambda: show("" if parent == "." else parent)).props("flat")
                if page:
                    ui.button("上一页", on_click=lambda: show(current, page - 1)).props("flat")
                if (page + 1) * 80 < len(rows):
                    ui.button("下一页", on_click=lambda: show(current, page + 1)).props("flat")
                async def select_page():
                    for row in rows[page * 80:(page + 1) * 80]:
                        if not row["directory"]:
                            mark(row["path"], True)
                    await show(current, page)

                ui.button("选中本页文件", on_click=select_page).props("flat")
            for row in rows[page * 80:(page + 1) * 80]:
                if row["directory"]:
                    ui.button(row["label"], icon="folder_open", on_click=lambda path=row["path"]: show(path)).props("flat no-caps")
                else:
                    ui.checkbox(row["label"], value=row["path"] in picks,
                                on_change=lambda event, path=row["path"]: mark(path, event.value))
            if not rows:
                ui.label("此目录没有受支持的文件").classes("muted")

    @action
    async def open_dialog():
        dialog.open()
        await show(current)

    return open_dialog
