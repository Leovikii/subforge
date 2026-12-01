from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import zipfile
from pathlib import Path

from ..core.naming import basename
from ..core.assembly import build
from ..storage.project import file_digest
from .review import choices_snapshot

LABELS = {"copy": "保留原时间", "synced": "校对并对轴", "translation": "新译中文", "bilingual": "双语 ASS"}


def preview(workbench, project, episode, mode):
    active = project.episode(episode)["active_run"]
    if active is None:
        raise ValueError("请先运行该片集")
    token = project.export_token(episode, active)
    run, plan, tracks, cues, _, rows, decisions, _ = workbench.state(project, episode)
    format_, content, summary = build(plan, tracks, cues, rows, decisions, mode)
    if active != run["id"] or token != project.export_token(episode, active):
        raise ValueError("片集任务或审阅结果已变动，请更新导出预览")
    summary["revision"] = token
    target = plan["assets"][plan["target"]]["name"]
    stem = Path(target).stem
    ending = {"copy": "reviewed", "synced": "reviewed-synced", "translation": "zh-Hans", "bilingual": "bilingual"}[mode]
    return run["id"], basename(f"{stem}.{ending}{format_}"), content, summary


def bundle(temp: Path, paths: list[Path]) -> Path:
    return named_bundle(temp, [(path.name, path) for path in paths])


def named_bundle(temp: Path, files: list[tuple[str, Path]]) -> Path:
    if len({name.casefold() for name, _ in files}) != len(files):
        raise ValueError("有同名成品，请分别下载")
    with tempfile.NamedTemporaryFile(dir=temp, suffix=".zip", prefix="download-", delete=False) as file:
        archive = Path(file.name)
    try:
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
            for name, path in files:
                output.write(path, arcname=name)
        return archive
    except BaseException:
        archive.unlink(missing_ok=True)
        raise


def prepare(workbench, project, episode: int, mode: str = "bilingual"):
    state, token, (groups, blocked) = choices_snapshot(workbench, project, episode)
    run, plan, tracks, cues, _, rows, decisions, _ = state
    if mode == "bilingual" and "s" not in tracks:
        raise ValueError("缺少原文字幕，可选择仅导出中文")
    if any(not entry.confirmed or entry.blocked for entries in groups.values() for entry in entries) or blocked:
        raise ValueError("请完成该集审阅并处理未决条目")
    format_, content, summary = build(plan, tracks, cues, rows, decisions, mode)
    ep = project.episode(episode)
    video = json.loads(ep["video"] or "{}")
    stem = Path(video.get("name") or ep["lookup_name"]).stem if video.get("name") or ep["lookup_name"] else (
        project.settings()["title"] + (f".{ep['code']}" if ep["code"].startswith("S") and "E" in ep["code"] else ""))
    stem = "".join("_" if char in '<>:"/\\|?*' or ord(char) < 32 else char for char in stem).strip(" .") or "字幕"
    marker = {"bilingual": "zh-Hans", "copy": "zh-Hans.reviewed" if "s" in tracks else "zh-Hans",
              "synced": "zh-Hans.synced", "translation": "zh-Hans"}[mode]
    name = basename(f"{stem}.{marker}{format_}")
    summary.update(prepared=True, revision=token, filename=name)
    return project.output(episode, run["id"], mode, name, content, summary)


def current(project, record):
    path = project.directory / "exports" / basename(record["path"])
    if (record["active_run"] != record["run"] or record["info"].get("revision") != project.export_token(record["episode"], record["run"])
            or not path.is_file() or file_digest(path) != record["digest"]):
        raise ValueError("该成品已失效，请重新生成")
    return path


def ready(project) -> list[dict]:
    records = project.rows("SELECT x.*,e.title,e.active_run FROM export x JOIN episode e ON e.id=x.episode "
                           "WHERE e.active_run=x.run AND json_extract(x.summary,'$.prepared')=1 ORDER BY e.code,x.id DESC")
    seen, results = set(), []
    for row in records:
        key = row["episode"], row["mode"]
        if key in seen:
            continue
        row["info"] = json.loads(row["summary"])
        try:
            current(project, row)
        except (ValueError, OSError):
            continue
        seen.add(key)
        results.append(row)
    return results


def target_path(workbench, project, row):
    episode = project.episode(row["episode"])
    if not workbench.delivery or json.loads(episode["video"] or "{}").get("kind") != "nas":
        return None
    try:
        directory = workbench.video_path(project, episode).parent
    except (ValueError, OSError):
        return None
    if not directory.is_relative_to(workbench.delivery) or not os.access(directory, os.W_OK | os.X_OK):
        return None
    return directory / basename(row["info"]["filename"])


def existing(target):
    try:
        descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("同名目标不是普通文件，请通过浏览器下载")
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, checksum


def deliver_video(workbench, project, row, *, replacement=None):
    target = target_path(workbench, project, row)
    label = str(target) if target else "源视频目录"
    try:
        source = current(project, row)
        if not target:
            raise ValueError("源视频目录不可写，请通过浏览器下载")
        found = existing(target)
        if found and found[-1] == row["digest"]:
            result, detail = "success", "同名内容一致，已保存"
        elif found and found != replacement:
            result, detail = "conflict", "同名字幕内容不同"
        else:
            staged = None
            try:
                with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".subforge-", delete=False) as output:
                    staged = Path(output.name)
                    output.write(source.read_bytes())
                    output.flush()
                    os.fsync(output.fileno())
                current(project, row)
                if found:
                    if existing(target) != found:
                        raise ValueError("目标在确认后已变动，请重新检查")
                    os.replace(staged, target)
                else:
                    try:
                        os.link(staged, target)
                    except FileExistsError:
                        found = existing(target)
                        project.record_delivery(row["id"], "video", label, "conflict", "保存期间出现同名文件")
                        return "conflict", "保存期间出现同名文件", found
                result, detail = "success", "已保存到视频目录"
            finally:
                if staged:
                    staged.unlink(missing_ok=True)
    except (ValueError, OSError) as error:
        result, detail, found = "failed", str(error), None
    project.record_delivery(row["id"], "video", label, result, detail)
    return result, detail, found
