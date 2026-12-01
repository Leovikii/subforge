from __future__ import annotations

import functools
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median

from ..core.subtitles import Track, read_track, srt_bytes

TEXT_CODEC = {"ass", "ssa", "subrip", "srt", "mov_text", "webvtt", "text"}
INCOMPLETE = re.compile(r"signs?|songs?|commentary|forced|歌词|招牌|评论", re.I)
AUDIO_LANGUAGES = {"ja": {"ja", "jpn"}, "en": {"en", "eng"}, "ko": {"ko", "kor"},
                   "zh": {"zh", "zho", "chi", "cmn"}}


class UnreliableTiming(ValueError):
    pass


def mounted_file(root: Path, relative: str, allowed: set[str]) -> Path:
    base = root.resolve(strict=True)
    path = (base / relative).resolve(strict=True)
    if not path.is_relative_to(base) or not path.is_file() or path.suffix.lower() not in allowed:
        raise ValueError("文件必须位于已配置的媒体目录，且属于支持的类型")
    return path


def run_tool(command: list[str], timeout: int, *, cwd: Path | None = None) -> bytes:
    if shutil.which(command[0]) is None:
        raise ValueError(f"找不到 {command[0]}，请检查运行环境")
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False, cwd=cwd)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{command[0]} 执行超时") from error
    if result.returncode:
        snippet = result.stderr.decode("utf-8", errors="replace").strip().splitlines()[-3:]
        raise ValueError(f"{command[0]} 执行失败（{' '.join(snippet)[:260]}）")
    return result.stdout


def probe(video: Path) -> dict:
    return json.loads(run_tool(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)], 45))


def stream_options(information: dict, kind: str, *, text_only: bool = True) -> list[dict]:
    tracks = []
    matching_streams = (stream for stream in information.get("streams", []) if stream.get("codec_type") == kind)
    for relative_index, stream in enumerate(matching_streams):
        tags, flags = stream.get("tags", {}), stream.get("disposition", {})
        if kind == "subtitle" and text_only and stream.get("codec_name") not in TEXT_CODEC:
            continue
        tracks.append({"index": stream["index"], "relative_index": relative_index, "title": tags.get("title", ""),
                       "language": tags.get("language", "und"), "codec": stream.get("codec_name"),
                       "default": bool(flags.get("default")),
                       "incomplete": bool(flags.get("forced") or flags.get("comment") or INCOMPLETE.search(tags.get("title", "")))})
    return sorted(tracks, key=lambda item: (item["incomplete"], not item["default"], item["index"]))


def audio_reference(options: list[dict], language: str = "") -> dict | None:
    candidates = [item for item in options if not item["incomplete"]]
    language = language.casefold()
    preferred = AUDIO_LANGUAGES.get(language, {language} if language else set())
    return next((item for item in candidates if item["language"].casefold() in preferred),
                candidates[0] if candidates else None)


def extract(video: Path, stream: dict) -> tuple[str, bytes]:
    is_ass = stream["codec"] in ("ass", "ssa")
    format_, codec = ("ass", "ass") if is_ass else ("srt", "srt")
    content = run_tool(["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-map", f"0:{stream['index']}",
                        "-c:s", codec, "-f", format_, "pipe:1"], 180)
    read_track("." + format_, content)
    return "." + format_, content


@functools.lru_cache(maxsize=12)
def prepared_embedded(video: Path, modified: int, stream_index: int, codec: str) -> tuple[str, bytes]:
    return extract(video, {"index": stream_index, "codec": codec})


def subtitle_reference(video: Path, options: list[dict], duration_ms: int | None, *, known_track: bool = False):
    modified = video.stat().st_mtime_ns
    for stream in options:
        if stream["incomplete"] and not known_track:
            continue
        try:
            suffix, content = prepared_embedded(video, modified, stream["index"], stream["codec"])
            reference = read_track(suffix, content, "r")
        except ValueError:
            if known_track:
                raise
            continue
        dialogue = [cue for cue in reference.cues if not cue.special]
        if len(dialogue) < 2:
            continue
        coverage = max(cue.end for cue in dialogue) - min(cue.start for cue in dialogue)
        if known_track or not duration_ms or coverage >= duration_ms * .45:
            return stream, reference
    return None


def moviehash(video: Path) -> str:
    size = video.stat().st_size
    if size < 131072:
        raise ValueError("文件太小，无法生成 OpenSubtitles 指纹")
    total = size
    with video.open("rb") as file:
        for offset in (0, size - 65536):
            file.seek(offset)
            total += sum(value for value, in struct.iter_unpack("<Q", file.read(65536)))
    return f"{total & ((1 << 64) - 1):016x}"


def preview_clip(video: Path, format_: str, subtitle: bytes, position_ms: int, output: Path):
    start = max(0, position_ms - 2000) / 1000
    with tempfile.TemporaryDirectory(prefix="subforge-preview-") as scratch:
        base = Path(scratch)
        overlay = "subtitle" + format_
        (base / overlay).write_bytes(subtitle)
        run_tool(["ffmpeg", "-nostdin", "-v", "error", "-ss", str(start), "-i", str(video), "-t", "8",
                  "-vf", f"setpts=PTS+{start}/TB,subtitles={overlay},setpts=PTS-STARTPTS,scale=-2:480",
                  "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "aac",
                  "-movflags", "+faststart", str(output)], 120, cwd=base)


def sync(track: Track, reference: Track | Path, *, audio_index: int | None = None,
         allow_scale: bool = False, duration_ms: int | None = None, require_confidence: bool = False) -> dict:
    ordinary = sorted((cue for cue in track.cues if not cue.special), key=lambda cue: (cue.start, cue.end))
    if len(ordinary) < 2:
        raise UnreliableTiming("对轴至少需要两条普通对白")
    scratch = os.getenv("SUBFORGE_TMP")
    with tempfile.TemporaryDirectory(prefix="subforge-sync-", dir=scratch) as folder:
        base = Path(folder)
        input_path, output_path = base / "input.srt", base / "output.srt"
        input_path.write_bytes(srt_bytes((cue.start, cue.end, cue.id) for cue in ordinary))
        options = []
        reference_end = duration_ms or max(cue.end for cue in ordinary)
        if isinstance(reference, Track):
            reference_cues = sorted((cue for cue in reference.cues if not cue.special), key=lambda cue: (cue.start, cue.end))
            if len(reference_cues) < 2:
                raise ValueError("参考字幕缺少普通对白")
            reference_end = max(cue.end for cue in reference_cues)
            ref_path = base / "reference.srt"
            ref_path.write_bytes(srt_bytes((cue.start, cue.end, cue.id) for cue in reference_cues))
        else:
            ref_path = reference
            options += ["--vad", "webrtc"]
            if audio_index is not None:
                options += ["--reference-stream", f"0:a:{audio_index}"]
        # ffsubsync can discard valid offsets when its search window exceeds a short reference.
        options += ["--max-offset-seconds", str(min(60, max(.01, reference_end / 2000)))]
        if not allow_scale:
            options += ["--no-fix-framerate"]
        arguments = [str(ref_path), "-i", str(input_path), "-o", str(output_path), "--encoding", "utf-8", *options]
        if require_confidence:
            status = run_tool([sys.executable, "-m", "subforge.adapters._ffsubsync", *arguments,
                               "--skip-sync-on-low-quality", "--quality-max-offset-seconds", "30"], 360).strip()
            if status == b"rejected":
                raise UnreliableTiming("缺少可匹配对白、匹配度过低或候选偏移超过 30 秒")
            if status != b"accepted":
                raise ValueError("ffsubsync 未返回有效的对轴状态")
        else:
            run_tool(["ffsubsync", *arguments], 360)
        if not output_path.is_file():
            raise ValueError("ffsubsync 没有生成候选")
        matched = read_track(".srt", output_path.read_bytes()).cues
    if [cue.text for cue in matched] != [cue.id for cue in ordinary]:
        raise UnreliableTiming("工具输出改变了条目顺序或覆盖，请更换参照")
    old_span, new_span = ordinary[-1].start - ordinary[0].start, matched[-1].start - matched[0].start
    scale = new_span / old_span if allow_scale and old_span >= 1000 else 1.0
    if not 0.90 <= scale <= 1.10:
        raise UnreliableTiming("计算出的速率变化超出安全预览范围，请核实剪辑")
    offset = median(new.start - old.start * scale for old, new in zip(ordinary, matched))
    if any(abs(new.start - (old.start * scale + offset)) > 35 or abs(new.end - (old.end * scale + offset)) > 40
           for old, new in zip(ordinary, matched)):
        raise UnreliableTiming("对轴结果与全局时间变换不一致，请核实剪辑或使用其他参考轨")
    times = {old.id: [new.start, new.end] for old, new in zip(ordinary, matched)}
    warnings = []
    if isinstance(reference, Track):
        quality = overlap_by_segment(matched, reference_cues)
        if min(quality) < .45 or max(quality) - min(quality) > .40:
            reason = "首、中、尾的对白时间吻合度不一致，请核对剪辑与漂移"
            if require_confidence:
                raise UnreliableTiming(reason)
            warnings.append(reason)
    if abs(offset) > 30_000:
        warnings.append("整体偏移超过 30 秒，请核实参照版本")
    for cue in track.cues:
        if cue.id in times:
            continue
        if cue.timed_effect and abs(scale - 1.0) > 0.0001:
            warnings.append(f"{cue.id} 含相对时间特效，保留原时间")
            continue
        if cue.special and (abs(offset) >= 1 or abs(scale - 1.0) > 0.0001):
            warnings.append(f"{cue.id} 是特殊事件，确认其画面时机")
        times[cue.id] = [round(cue.start * scale + offset), round(cue.end * scale + offset)]
    if any(start < 0 or end <= start or (duration_ms and end > duration_ms + 50) for start, end in times.values()):
        raise UnreliableTiming("候选包含越界或无效时间，请检查参照")
    track.render(times=times)
    samples = [[cue.id, cue.start, times[cue.id][0]] for cue in (ordinary[0], ordinary[len(ordinary)//2], ordinary[-1])]
    return {"offset": round(offset), "scale": round(scale, 7), "times": times, "warnings": warnings, "samples": samples}


def sync_to_video(track: Track, video: Path) -> dict:
    information = probe(video)
    if not stream_options(information, "video"):
        raise ValueError("文件不含有效视频轨")
    duration = information.get("format", {}).get("duration")
    duration_ms = round(float(duration) * 1000) if duration and duration != "N/A" else None
    rejected_reference = False
    if reference := subtitle_reference(video, stream_options(information, "subtitle"), duration_ms):
        try:
            return sync(track, reference[1], duration_ms=duration_ms, require_confidence=True)
        except UnreliableTiming:
            rejected_reference = True
    audio = audio_reference(stream_options(information, "audio"))
    if audio is None:
        raise UnreliableTiming("源视频缺少可用的内封对白字幕或音轨")
    aligned = sync(track, video, audio_index=audio["relative_index"], duration_ms=duration_ms, require_confidence=True)
    if rejected_reference:
        aligned["warnings"].insert(0, "内封对白字幕未通过校验，已改用视频音轨")
    return aligned


def overlap_by_segment(source, reference) -> list[float]:
    merged = []
    for cue in reference:
        if merged and cue.start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], cue.end)
        else:
            merged.append([cue.start, cue.end])
    durations, overlaps = [0, 0, 0], [0, 0, 0]
    left = 0
    for index, cue in enumerate(source):
        segment = min(2, index * 3 // len(source))
        durations[segment] += cue.end - cue.start
        while left < len(merged) and merged[left][1] <= cue.start:
            left += 1
        right = left
        while right < len(merged) and merged[right][0] < cue.end:
            start, end = merged[right]
            overlaps[segment] += min(end, cue.end) - max(start, cue.start)
            right += 1
    return [value / total for value, total in zip(overlaps, durations) if total]
