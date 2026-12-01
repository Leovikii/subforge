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


def rename_plan(videos, subtitles, chosen: dict[str, str | None]) -> list[dict]:
    """Pair each video with at most one subtitle, preserving video order."""
    pairs = {video: chosen[video] for video in videos if video in chosen}
    available = set(subtitles) - set(pairs.values())

    def groups(names, key):
        result = defaultdict(list)
        for name in names:
            if value := key(name):
                result[value].append(name)
        return result

    for key in (lambda name: Path(name).stem.casefold(), paired_stem, episode_code):
        video_groups = groups((video for video in videos if video not in pairs), key)
        subtitle_groups = groups(available, key)
        for value, candidates in video_groups.items():
            matches = subtitle_groups.get(value, ())
            if len(candidates) == len(matches) == 1:
                pairs[candidates[0]] = matches[0]
                available.remove(matches[0])

    rows = []
    for video in videos:
        subtitle = pairs.get(video)
        output = Path(video).stem + Path(subtitle).suffix if subtitle else None
        rows.append({"video": video, "subtitle": subtitle, "output": output, "problem": "" if output else "待配对"})
    duplicates = Counter(row["output"].casefold() for row in rows if row["output"])
    for row in rows:
        if row["output"] and duplicates[row["output"].casefold()] > 1:
            row.update(output=None, problem="目标文件名重复，请分批处理")
    return rows


def change_rename_pair(rows, video: str, subtitle: str | None) -> dict[str, str | None]:
    previous = next(row["subtitle"] for row in rows if row["video"] == video)
    assigned = next((row["video"] for row in rows if subtitle and row["subtitle"] == subtitle), None)
    updates = {video: subtitle}
    if assigned and assigned != video:
        updates[assigned] = previous
    return updates
