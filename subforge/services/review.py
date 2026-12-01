from __future__ import annotations

from dataclasses import dataclass

from ..core.assembly import statuses


CHOICES = {"suggestion": "采用建议", "keep": "保留现译", "manual": "手动修改"}


@dataclass
class Entry:
    group: str
    cue: str
    version: int
    choice: str
    text: str
    current: str | None
    suggestion: str | None
    manual: str | None
    confirmed: bool
    blocked: str

    def decision(self, choice: str, text: str, *, confirmed: bool) -> dict:
        state = "draft" if not confirmed else "keep" if text == self.current else "edit"
        return {"state": state, "choice": choice, "text": text, "manual": text if choice == "manual" else self.manual}


def group_block(plan, group, model, general) -> str:
    if model["status"] == "unprocessed":
        return "等待模型结果"
    if general.get("state") in ("resolve", "exclude", "insert") or group["status"] == "bypass":
        return ""
    if plan["mode"] == "audit" and (len(group["target"]) != 1 or len(group["source"]) != 1):
        return group["reason"] or "请先确认原文对应关系"
    if model["status"] == "pending" and not group["target"]:
        return model.get("reason") or "请先确认补译或旁路"
    return ""


def entries(plan, tracks, cues, rows, decisions) -> tuple[dict[str, list[Entry]], dict[str, str]]:
    result, blocked_groups = {}, {}
    base = tracks[plan["target"]][0]
    translating = plan["mode"].startswith("translate")
    for group, model, general, proposals, items, _, _ in statuses(plan, cues, rows, decisions):
        group_id = group["id"]
        result[group_id] = items_out = []
        if group["status"] == "bypass" or general.get("state") == "exclude":
            continue
        structural = group_block(plan, group, model, general)
        if structural:
            blocked_groups[group_id] = structural
        for cue_id, item in items.items():
            current = None if translating else cues[cue_id].text
            suggestion = proposals.get(cue_id, {}).get("text")
            if suggestion is None and not translating and model["status"] in ("edit", "keep"):
                suggestion = current
            choice = item.get("choice") or {"keep": "keep", "edit": "manual", "draft": "manual"}.get(item.get("state"), "suggestion")
            manual = item.get("manual", item.get("text") if choice == "manual" else None)
            text = {"keep": current, "manual": manual, "suggestion": suggestion}.get(choice) or ""
            confirmed = item.get("state") in ("edit", "keep") and item.get("text", current) == text
            problem = structural
            if not problem and not text.strip():
                problem = "请填写最终字幕" if choice == "manual" else "暂无可用建议，请选择其他处理方式"
            if not problem and text != cues[cue_id].text:
                try:
                    base.replacement(cues[cue_id], text, preserve_encoding=not translating)
                except ValueError as error:
                    problem = str(error)
            items_out.append(Entry(group["key"], cue_id, item.get("version", 0), choice, text, current,
                                   suggestion, manual, confirmed, problem))
    return result, blocked_groups


def choices_snapshot(workbench, project, episode):
    run, _ = project.active(episode)
    token = project.export_token(episode, run["id"])
    state = workbench.state(project, episode)
    if run["id"] != state[0]["id"] or token != project.export_token(episode, run["id"]):
        raise ValueError("审阅结果刚更新，请重试")
    _, plan, tracks, cues, _, rows, decisions, _ = state
    return state, token, entries(plan, tracks, cues, rows, decisions)


def save_choice(project, episode, run, entry, choice, text):
    if choice not in CHOICES or (choice == "keep" and entry.current is None):
        raise ValueError("无效的审阅方式")
    if choice == "keep":
        text = entry.current
    elif choice == "suggestion":
        text = entry.suggestion or ""
    candidate = entry.decision(choice, text, confirmed=entry.confirmed and text == entry.text)
    project.review(episode, run, entry.group, entry.cue, entry.version, candidate)


def confirm_episode(project, episode, run, token, groups):
    changes = [(entry.group, entry.cue, entry.version, entry.decision(entry.choice, entry.text, confirmed=True))
               for group in groups.values() for entry in group if not entry.confirmed and not entry.blocked]
    if changes:
        project.review_many(episode, run, changes, revision=token)
    return len(changes)
