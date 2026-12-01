from __future__ import annotations

import asyncio
import re
from pathlib import Path, PurePosixPath

from nicegui import ui

from ..core.naming import LANG, VIDEO, basename, subtitle_search_title
from ..core.subtitles import FORMATS
from .common import action, nas_dialog, page_heading


LANGUAGES = {"": "待识别", "ja": "日语", "en": "英语", "ko": "韩语", "zh": "中文", "fr": "法语", "other": "其他"}
ENCODINGS = {"utf-8": "UTF-8／自动 BOM", "gb18030": "GB18030", "big5": "Big5", "cp932": "日文 CP932", "cp1252": "西欧 CP1252"}


def infer(name):
    name = basename(name)
    tag = LANG.search(Path(name).stem)
    lang = {"ja": "ja", "jpn": "ja", "en": "en", "eng": "en", "ko": "ko", "kor": "ko"}.get(tag[1].casefold(), "") if tag else ""
    stem = Path(name).stem
    title, year = subtitle_search_title(stem + ".mkv")
    title = re.sub(r"\s+(?:ja|jpn|eng|en|ko|kor|zh(?:[- ](?:hans|hant))?|chs|cht|source|original|chinese|aux)$", "", title, flags=re.I)
    return (title or stem or "未命名工程")[:200], lang, year


def material_inputs(workbench, uploads, mounted):
    with ui.element("div").classes("sf-assets w-full"):
        for kind, label, icon in (("video", "视频", "movie"), ("s", "原文字幕", "subtitles"),
                                  ("a", "辅助译本", "translate"), ("c", "中文译本", "closed_caption")):
            formats = VIDEO if kind == "video" else FORMATS
            chooser = nas_dialog(workbench, lambda paths, role=kind: mounted(paths, role), suffixes=formats)
            with ui.expansion(label, icon=icon).classes("sf-material w-full"):
                ui.upload(label=f"上传{label}", multiple=True, auto_upload=True,
                          on_multi_upload=lambda event, role=kind: uploads(event.files, role),
                          max_file_size=(12 * 1024 ** 3 if kind == "video" else 32 * 1024 ** 2)).props(
                    f'accept="{",".join(sorted(formats))}" flat bordered').classes("w-full")
                with ui.row().classes("items-center"):
                    ui.button("远程", icon="dns", on_click=chooser).props("flat")
                    ui.button("本机路径", icon="folder_open", on_click=lambda role=kind, accepted=formats: path_dialog(role, accepted)).props("flat")
                    if kind == "c":
                        ui.label("简繁均可").classes("muted")

    def path_dialog(role, accepted):
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-lg"):
            ui.label("本机媒体路径").classes("text-lg font-semibold")
            field = ui.input("已配置媒体目录内的相对路径").classes("w-full")

            @action
            async def accept():
                path = PurePosixPath((field.value or "").strip().replace("\\", "/"))
                if path.is_absolute() or ".." in path.parts or path.suffix.lower() not in accepted:
                    raise ValueError("请填写媒体目录内对应素材的相对路径")
                await mounted([path.as_posix()], role)
                dialog.close()

            with ui.row():
                ui.button("导入", on_click=accept)
                ui.button("取消", on_click=dialog.close).props("flat")
        dialog.open()


async def new_project(workbench):
    page_heading("新建校对", back=True)
    ui.label("素材").classes("text-lg font-semibold")
    message = ui.label("首次成功导入后保存工程草稿。可从任意素材开始。").classes("muted whitespace-pre-wrap")
    project = None
    lock = asyncio.Lock()

    async def import_group(items, name, transfer):
        nonlocal project
        async with lock:
            problems, success = [], []

            async def collect(target):
                for item in items:
                    try:
                        success.append(await transfer(target, item))
                    except (ValueError, OSError) as error:
                        problems.append(f"{name(item)} · {error}")

            if project is None:
                title, language, year = infer(name(items[0]))
                with workbench.draft(title, language or "other") as draft:
                    await collect(draft)
                    if success:
                        draft.save_workspace(stage="materials", episode=success[0], release_year=year)
                if success:
                    project = workbench.open(draft.id)
            else:
                await collect(project)
            if problems:
                message.set_text("\n".join(problems))
            if project and success:
                await asyncio.to_thread(project.save_workspace, stage="materials", episode=success[0])
                ui.notify(f"已导入 {len(success)} 项并保存工程" + (f"，{len(problems)} 项失败" if problems else ""))
                if problems:
                    ui.link("打开已保存工程", f"/project/{project.id}")
                else:
                    ui.navigate.to(f"/project/{project.id}")

    @action
    async def uploaded(files, role):
        async def transfer(target, file):
            allowed = VIDEO if role == "video" else FORMATS
            if Path(file.name).suffix.lower() not in allowed:
                raise ValueError("文件类型与素材角色不符")
            return await workbench.uploaded(target, file, role="" if role == "video" else role, encoding=encoding.value)
        if files:
            await import_group(files, lambda file: file.name, transfer)

    @action
    async def mounted(paths, role):
        async def transfer(target, name):
            return await asyncio.to_thread(workbench.imported_nas, target, name, role="" if role == "video" else role,
                                           encoding=encoding.value)
        await import_group(paths, basename, transfer)

    @action
    async def filename_only():
        name = (filename.value or "").strip()
        if not name or Path(name).suffix.lower() not in VIDEO:
            raise ValueError("请输入带扩展名的视频文件名")

        async def transfer(target, value):
            return await asyncio.to_thread(target.set_lookup_name, value)
        await import_group([name], basename, transfer)

    material_inputs(workbench, uploaded, mounted)
    with ui.expansion("导入选项").classes("w-full"):
        encoding = ui.select(ENCODINGS, value="utf-8", label="字幕编码").classes("min-w-44")
        with ui.row().classes("w-full items-center"):
            filename = ui.input("无视频文件时的名称").classes("grow")
            ui.button("按文件名添加片集", on_click=filename_only).props("outline")
