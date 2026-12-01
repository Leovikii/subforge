from __future__ import annotations

from nicegui import ui

from ..adapters.remote import Provider
from .common import action, page_heading


def settings_page(workbench):
    page_heading("设置")
    with ui.element("div").classes("sf-assets w-full"):
        with ui.card().classes("w-full"):
            ui.label("模型 API").classes("text-lg font-semibold")
            base = ui.input("API 地址", value=workbench.provider.base).classes("w-full")
            model = ui.input("模型", value=workbench.provider.model).classes("w-full")
            key = ui.input("API 密钥", password=True, placeholder="已配置，留空保留" if workbench.provider.key else "").classes("w-full")
            clear_model = ui.checkbox("清除已保存的模型密钥")
            with ui.row().classes("w-full"):
                concurrency = ui.number("并发数", value=workbench.concurrency, min=1, max=16, step=1)
                rpm = ui.number("每分钟请求数", value=workbench.rpm, min=1, max=10000, step=1)
            json_mode = ui.switch("JSON 响应模式", value=workbench.provider.json_mode)
            temperature = ui.switch("单语校对使用低温", value=workbench.provider.temperature)
        with ui.card().classes("w-full"):
            ui.label("字幕与媒体检索").classes("text-lg font-semibold")
            opensubtitles = ui.input("OpenSubtitles API 密钥", password=True,
                                     placeholder="已配置，留空保留" if workbench.options["opensubtitles"] else "").classes("w-full")
            token = ui.input("OpenSubtitles 登录令牌", password=True,
                             placeholder="已配置，留空保留" if workbench.options["subtitle_token"] else "").classes("w-full")
            omdb = ui.input("OMDb API 密钥（IMDb 片名搜索）", password=True,
                            placeholder="已配置，留空保留" if workbench.options["omdb"] else "").classes("w-full")
            clear_catalog = ui.checkbox("清除已保存的检索凭据")
            media_match = ui.switch("自动尝试关联作品", value=workbench.options["match_media"])
        with ui.card().classes("w-full"):
            ui.label("媒体目录").classes("text-lg font-semibold")
            ui.label(f"已挂载媒体：{workbench.media or '未配置'}").classes("muted break-all")
            ui.label(f"字幕写入范围：{workbench.delivery or '未配置'}").classes("muted break-all")
            ui.label("SMB、NFS 或 WebDAV 共享由 Debian 挂载后从素材页浏览。").classes("muted")
        with ui.card().classes("w-full"):
            ui.label("批量重命名").classes("text-lg font-semibold")
            sync = ui.switch("默认同时对轴", value=workbench.options["default_sync"])

    @action
    async def save():
        previous = workbench.options
        if not concurrency.value or not rpm.value:
            raise ValueError("请填写并发数和每分钟请求数")
        provider = Provider((base.value or "").strip(), (model.value or "").strip(),
                            "" if clear_model.value else (key.value or "").strip() or workbench.provider.key,
                            json_mode.value, temperature.value)
        options = {key: "" if clear_catalog.value else (field.value or "").strip() or previous[key]
                   for key, field in (("opensubtitles", opensubtitles), ("subtitle_token", token), ("omdb", omdb))}
        options.update(match_media=media_match.value, default_sync=sync.value)
        await workbench.configure(provider, options, int(concurrency.value), int(rpm.value))
        for field, saved in ((key, provider.key), (opensubtitles, options["opensubtitles"]),
                             (token, options["subtitle_token"]), (omdb, options["omdb"])):
            field.set_value("")
            field.props('placeholder="已配置，留空保留"' if saved else 'placeholder=""')
        clear_model.set_value(False)
        clear_catalog.set_value(False)
        ui.notify("已保存设置")

    ui.button("保存设置", on_click=save)
