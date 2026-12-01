from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

VIDEO = {".mkv", ".mp4", ".mov", ".avi", ".m4v", ".webm", ".ts"}
EPISODE = re.compile(r"(?<![a-z0-9])s(\d{1,3})[ ._-]*e(\d{1,4})(?![a-z0-9])", re.I)
LANG = re.compile(r"[._ -](zh(?:[-_](?:hans|hant|cn|tw))?|chs|cht|jpn|ja|eng|en|kor|ko)(?=$|[._ -])", re.I)
ROLE_SUFFIX = re.compile(r"[._ -](source|original|chinese|auxiliary|aux|reference|ref)$", re.I)
RELEASE_SUFFIX = re.compile(r"\s+(?:\d{3,4}p|Blu-?Ray|WEB(?:[ -]?DL|Rip)|HDTV|DVD(?:Rip)?)(?:\b|$)", re.I)
RELEASE_YEAR = re.compile(r"\s+(?:\((\d{4})\)|(\d{4}))$")


def basename(value: str) -> str:
    name = value.strip().replace("\\", "/").rsplit("/", 1)[-1]
    if not name or name in {".", ".."} or re.search(r'[<>:"|?*\x00-\x1f]', name):
        raise ValueError("无效或不兼容的文件名")
    return name


def episode_code(name: str) -> str | None:
    match = EPISODE.search(Path(basename(name)).stem)
    return f"S{int(match[1]):02d}E{int(match[2]):02d}" if match else None


def subtitle_search_title(name: str) -> tuple[str, int | None]:
    path = Path(basename(name))
    text = path.stem if path.suffix.lower() in VIDEO else path.name
    episode = EPISODE.search(text)
    if episode:
        text = text[:episode.start()]
    title = re.sub(r"[._]+", " ", text).strip(" -")
    title = " ".join(title.split())
    title = RELEASE_SUFFIX.split(title, maxsplit=1)[0].rstrip(" -")
    if not episode and (match := RELEASE_YEAR.search(title)):
        year = int(match[1] or match[2])
        if 1888 <= year <= date.today().year + 1:
            return title[:match.start()].rstrip(" -"), year
    return title, None


def paired_stem(name: str) -> str:
    stem = Path(basename(name)).stem
    stem = ROLE_SUFFIX.sub("", stem)
    stem = LANG.sub("", stem).strip(" ._-")
    return re.sub(r"[ ._-]+", "-", stem).casefold()


def suggested_role(name: str, original_language: str) -> str:
    explicit = ROLE_SUFFIX.search(Path(basename(name)).stem)
    if explicit:
        if explicit[1].casefold() in {"source", "original"}:
            return "s"
        if explicit[1].casefold() == "chinese":
            return "c"
        if explicit[1].casefold() in {"reference", "ref"}:
            return "r"
        return "a"
    language = LANG.search(Path(basename(name)).stem)
    tag = language[1].casefold().replace("_", "-") if language else ""
    if tag.startswith("zh") or tag in {"chs", "cht"}:
        return "c"
    aliases = {"ja": ("ja", "jpn"), "en": ("eng", "en"), "ko": ("ko", "kor")}
    if tag and tag in aliases.get(original_language.lower(), (original_language.lower(),)):
        return "s"
    return ""


def match_video(subtitle: str, stems: dict, episodes: dict) -> tuple[str | None, str, bool]:
    same_stem = stems.get(paired_stem(subtitle), ())
    if same_stem:
        return (same_stem[0], "同名", True) if len(same_stem) == 1 else (None, "同名视频有多个候选", False)
    matches = episodes.get(episode_code(subtitle), ())
    if len(matches) == 1:
        return matches[0], "唯一季集号，需确认版本", False
    return None, "季集号有多个候选" if matches else "未找到候选视频", False


def rename_plan(subtitles: list[str], videos: list[str], chosen: dict[int, str] | None = None) -> list[dict]:
    videos = list(dict.fromkeys(basename(name) for name in videos if Path(name).suffix.lower() in VIDEO))
    stems, episodes = defaultdict(list), defaultdict(list)
    for name in videos:
        stems[paired_stem(name)].append(name)
        if code := episode_code(name):
            episodes[code].append(name)
    valid = set(videos)
    rows = []
    for index, name in enumerate(subtitles):
        name = basename(name)
        video, reason, confirmed = match_video(name, stems, episodes)
        if chosen and index in chosen:
            video = basename(chosen[index])
            if video in valid:
                reason, confirmed = "手动指定", True
            else:
                video, reason, confirmed = None, "先前指定的视频已移出列表", False
        rows.append({"id": index, "subtitle": name, "video": video, "name": None,
                     "reason": reason, "confirmed": confirmed})
    counts = Counter(row["video"] for row in rows if row["video"])
    for row in rows:
        if not row["video"]:
            continue
        path = Path(row["subtitle"])
        suffix = ""
        if counts[row["video"]] > 1:
            match = LANG.search(path.stem)
            suffix = f".{match[1].lower().replace('_', '-')}" if match else ""
        row["name"] = Path(row["video"]).stem + suffix + path.suffix.lower()
    duplicates = Counter(row["name"].casefold() for row in rows if row["name"])
    for row in rows:
        if row["name"] and (duplicates[row["name"].casefold()] > 1 or
                            (counts[row["video"]] > 1 and not LANG.search(Path(row["subtitle"]).stem))):
            row.update(name=None, reason="请为同集字幕指定不同目标文件名")
    return rows
