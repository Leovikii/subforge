from __future__ import annotations

import re
import unicodedata
from collections import Counter

from .subtitles import ASS_TAG, CREDIT, SRT_TAG, Track, read_track


def visible(value: str) -> str:
    return re.sub(r"\\[Nnh]|\n", " ", ASS_TAG.sub("", SRT_TAG.sub("", value))).strip()


def format_chinese(value: str) -> str:
    value = re.sub(r"[ \t\u3000]+", " ", value.strip())
    value = re.sub(r"(?<=[\u3400-\u9fff])[,!?](?=\s|[\u3400-\u9fff]|$)",
                   lambda match: {",": "，", "!": "！", "?": "？"}[match[0]], value)
    return re.sub(r"(?<=[\u3400-\u9fff])[。.]$", "", value)


def pair_parts(source: str, count: int, cuts: list[int]) -> list[str]:
    if not source or len(cuts) != count - 1 or any(type(cut) is not int for cut in cuts):
        raise ValueError("请为每个中文时段确认原语切分点")
    if sorted(set(cuts)) != cuts or not all(0 < cut < len(source) for cut in cuts):
        raise ValueError("原语切分点须按从小到大排列，并位于原语正文内")
    for cut in cuts:
        if (re.fullmatch(r"[a-zA-Z0-9]", source[cut - 1]) and re.fullmatch(r"[a-zA-Z0-9]", source[cut])):
            raise ValueError("原语切分点不能截断单词或数字")
    parts = [source[start:end].strip() for start, end in zip([0, *cuts], [*cuts, len(source)])]
    if not all(parts):
        raise ValueError("切分结果包含空的原语片段")
    return parts


def statuses(plan, cues, model_rows, decisions):
    for group in plan["groups"]:
        model = model_rows.get(group["id"], {"status": group["status"] or "unprocessed", "reason": group["reason"]})
        general = decisions.get((group["key"], "_"), {})
        proposals = {change["cue_id"]: change for change in model.get("changes", [])}
        items = {cue_id: decisions.get((group["key"], cue_id), {}) for cue_id in group["target"]}
        targets = {cue_id: item["text"] for cue_id, item in items.items() if item.get("state") == "edit"}
        unresolved = any(item.get("state") == "draft" for item in items.values())
        state = model["status"]
        if plan["mode"].startswith("translate"):
            unresolved |= state != "bypass" and any(item.get("state") not in ("keep", "edit") for item in items.values())
        else:
            unresolved |= any(items[cue_id].get("state") not in ("keep", "edit") for cue_id in proposals)
            manually_resolved = (state == "pending" and bool(items)
                                 and (plan["mode"] != "audit" or len(group["source"]) == len(items) == 1)
                                 and all(item.get("state") in ("keep", "edit") for item in items.values()))
            unresolved |= (state in ("pending", "unprocessed") and not manually_resolved
                           and general.get("state") not in ("resolve", "exclude", "insert"))
        yield group, model, general, proposals, items, targets, unresolved


def build(plan, tracks, cues, model_rows, decisions, mode: str) -> tuple[str, bytes, dict]:
    if mode not in ("copy", "synced", "translation", "bilingual"):
        raise ValueError("未知导出方式")
    if plan["mode"].startswith("translate") and mode in ("copy", "synced"):
        raise ValueError("直译或转译请选择中文译文，或在有原语时选择双语 ASS")
    if not plan["mode"].startswith("translate") and mode == "translation":
        raise ValueError("现有译文请选择校对副本或双语 ASS")
    target = plan["target"]
    base, timing = tracks[target]
    result = list(statuses(plan, cues, model_rows, decisions))
    edits = {cue_id: text for row in result for cue_id, text in row[5].items()}
    unresolved = [group["id"] for group, _, _, _, _, _, pending in result if pending]
    summary = {"changed": len(edits), "pending": unresolved, "warnings": [], "format_changes": [],
               "timing": plan["timing"].get("reference", "原时间，未与视频验证")}
    if mode in ("copy", "synced", "translation"):
        if mode == "translation" and unresolved:
            raise ValueError(f"还有 {len(unresolved)} 组译文未确认")
        if mode == "synced" and not plan["timing"].get("verified"):
            raise ValueError("请选择已确认的对轴时间")
        if mode == "copy" and timing and any(tuple(times) != (cues_before.start, cues_before.end)
                                               for cues_before in base.cues if (times := timing.get(cues_before.id))):
            summary["warnings"].append("副本保留原时间，与校对使用的工作时间不同")
        if mode == "translation":
            summary["warnings"].extend(f"{cue.id} 的非对白内容保留原文" for cue in base.cues if cue.special)
        if mode != "copy":
            summary["warnings"].extend(plan["timing"].get("roles", {}).get(target, {}).get("warnings", []))
        return base.format, base.render(edits, timing if mode != "copy" else None, utf8=mode == "translation"), summary
    if "s" not in tracks:
        raise ValueError("生成双语成品需已核实的原语字幕")
    if unresolved:
        raise ValueError(f"还有 {len(unresolved)} 组可能影响双语对应关系，请先审阅")
    return ".ass", bilingual(plan, base, cues, result, summary), summary


def bilingual(plan, base: Track, cues: dict, groups, summary) -> bytes:
    import pysubs2

    source_events = pysubs2.SSAFile.from_string(base.text, format_=base.format[1:])
    originals = list(event for event in source_events.events if not event.is_comment)
    if len(originals) != len(base.cues):
        raise ValueError("字幕工具解析出的事件数量不同，请选择保留版式的副本")
    event_by_id = {cue.id: event for cue, event in zip(base.cues, originals)}
    document = pysubs2.SSAFile()
    if base.format == ".ass":
        document.info.update({key: value for key, value in source_events.info.items()
                              if key in ("PlayResX", "PlayResY", "YCbCr Matrix", "WrapStyle", "ScaledBorderAndShadow")})
        document.styles.update(source_events.styles)
        document.fonts_opaque.update(source_events.fonts_opaque)
        document.graphics_opaque.update(source_events.graphics_opaque)
    document.info.setdefault("PlayResX", "1920")
    document.info.setdefault("PlayResY", "1080")
    height = int(document.info["PlayResY"])
    if not 50 <= height <= 16384:
        raise ValueError("ASS PlayResY 不合法")
    scale = height / 1080
    styles = []
    for key, fontsize, margin, font in (("SF Chinese", 62, 130, "Noto Sans CJK SC"),
                                        ("SF Source", 46, 68, "Noto Sans CJK JP" if plan.get("language", "ja") == "ja" else "Noto Sans CJK SC")):
        name = key
        while name in document.styles:
            name += "_"
        styles.append(name)
        document.styles[name] = pysubs2.SSAStyle(fontname=font, fontsize=fontsize * scale, marginv=round(margin * scale),
                                               outline=max(1, 3 * scale), shadow=0)
    pairs = []
    known_credit_fields = {"original script", "original translation", "original editing", "original timing", "original subtitle credits"}
    credits = [f"{key}: {value}" for key, value in source_events.info.items()
               if key.casefold() in known_credit_fields and str(value).strip()]
    for group, _, decision, _, _, edits, _ in groups:
        target = [cues[cue_id] for cue_id in group["target"]]
        source = [cues[cue_id] for cue_id in group["source"]]
        state = decision.get("state")
        if group["status"] == "bypass" or state == "exclude":
            for cue in target:
                if state == "remove_credit" and CREDIT.fullmatch(cue.visible):
                    credits.append(cue.visible)
                else:
                    event = event_by_id[cue.id].copy()
                    event.start, event.end = cue.start, cue.end
                    document.events.append(event)
                    if CREDIT.fullmatch(cue.visible):
                        credits.append(cue.visible)
            continue
        if plan["mode"] == "translate":
            source = target
        if not target and source and state == "insert":
            pairs.append((source[0].start, source[-1].end, visible(decision["text"]), " ".join(cue.visible for cue in source)))
            continue
        if not target or not source:
            raise ValueError(f"{group['id']} 缺少双语对应，请确认补译或旁路")
        joined = " ".join(cue.visible for cue in source)
        if plan["mode"] == "audit" and (len(target) != 1 or len(source) != 1) and state != "resolve":
            raise ValueError(f"{group['id']} 需要确认拆合")
        parts = pair_parts(joined, len(target), decision.get("cuts", []))
        for cue, original in zip(target, parts):
            pairs.append((cue.start, cue.end, visible(edits.get(cue.id, cue.text)), original))
    previous_end = 0
    for start, end, chinese, original in sorted(pairs):
        start = ((start + 5) // 10) * 10
        end = ((end + 5) // 10) * 10
        if start < previous_end or end <= start or not chinese or not original:
            raise ValueError("双语普通对白存在重叠、无效时间或空文本，请先调整对应关系")
        previous_end = end
        formatted = format_chinese(chinese)
        if formatted != chinese:
            summary["format_changes"].append([start, chinese, formatted])
        for index, value in enumerate((chinese, original)):
            if index == 0:
                value = formatted
            value = value.replace("{", "｛").replace("}", "｝")
            document.events.append(pysubs2.SSAEvent(start=start, end=end, text=value, style=styles[index]))
        width = sum(1 if unicodedata.east_asian_width(char) in ("F", "W", "A") else .5 for char in chinese)
        if width > 18 or len(chinese) * 1000 / (end - start) > 12:
            summary["warnings"].append(f"{start} ms 中文对白较长或阅读速度较快")
    if credits:
        document.info["Original Subtitle Credits"] = " | ".join(dict.fromkeys(credits))
    document.events.sort(key=lambda event: (event.start, event.layer))
    content = document.to_string("ass").encode()
    validated = read_track(".ass", content)
    planned = Counter((event.start, event.end, event.style) for event in document.events if event.style in styles)
    actual = Counter((cue.start, cue.end, cue.style) for cue in validated.cues if cue.style in styles)
    if planned != actual or not pairs:
        raise ValueError("生成的双语事件未通过同轴检查")
    summary["pairs"] = len(pairs)
    return content
