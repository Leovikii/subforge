"""Explicitly selected live checks against the configured Debian/OMV providers."""

import argparse
import asyncio
import os
from pathlib import Path

import httpx

from subforge.adapters.media import mounted_file, moviehash, probe
from subforge.adapters.remote import OpenSubtitles, Provider, chat
from subforge.core import engine
from subforge.core.naming import VIDEO
from subforge.core.subtitles import read_track, srt_bytes


# Each gate accepts alternate wording while checking the expected edit or keep decision.
MODEL_CASES = (
    (
        {"s": ("The bridge is not open.", "Good morning!", "We already arrived."),
         "c": ("这座桥已经开放。", "早上好！", "我们己经到了。")},
        (("semantic", "s1", ("未", "不", "没", "关闭", "封闭")),
         ("keep", None), ("language", None, ("已经",))),
    ),
    ({"c": ("你好,朋友!",)}, (("language", None, ("，",)),)),
    ({"s": ("Please close the red door.",)}, (("language", None, ("关",), ("红",), ("门",)),)),
    ({"a": ("There are exactly three apples in the box.",)},
     (("language", None, ("箱", "盒"), ("三", "3"), ("苹果",)),)),
)


async def check_model(client):
    provider = Provider.from_environment()
    provider.endpoint()
    for fixture, gates in MODEL_CASES:
        mode, target = engine.route(fixture)
        tracks = {
            role: read_track(".srt", srt_bytes((1000 + i * 3000, 2800 + i * 3000, text)
                                              for i, text in enumerate(lines)), role)
            for role, lines in fixture.items()
        }
        cues = engine.timeline({role: (track, {}) for role, track in tracks.items()})
        groups = engine.make_groups(mode, target, cues, {role: (".srt", "utf-8") for role in tracks})
        spec, = engine.batch_specs(groups, cues, [], 16, 14_000)
        started = asyncio.get_running_loop().time()
        result, usage = await chat(client, provider, mode, engine.packet(groups, spec, cues))
        verified = engine.validate(mode, groups, spec, cues, tracks[target], result)
        for group, (category, evidence, *expected) in zip(groups, gates, strict=True):
            row = verified[group["id"]]
            if category == "keep":
                passed = row["status"] == "keep"
            else:
                passed = any(
                    change["category"] == category and (evidence is None or evidence in change.get("evidence", []))
                    and all(any(word in change["text"] for word in alternatives) for alternatives in expected)
                    for change in row.get("changes", [])
                )
            if not passed:
                raise ValueError(f"{mode} 的 {group['id']} 未通过预设语义或最小干预检查")
        elapsed = asyncio.get_running_loop().time() - started
        print(f"真实模型 {mode} 通过 {len(gates)} 组检查，耗时 {elapsed:.2f} 秒，用量 {usage}")


async def check_subtitles(client, query, language, video, download, *, year=None):
    provider = OpenSubtitles(client, os.environ.get("SUBFORGE_OPENSUBTITLES_KEY", ""),
                             os.environ.get("SUBFORGE_OPENSUBTITLES_TOKEN", ""))
    candidates = await provider.search(query, language, year=year)
    if not candidates:
        raise ValueError("真实字幕服务未找到可验证的候选，请更换作品名称或语言")
    print(f"OpenSubtitles 文件名查询返回 {len(candidates)} 个文件候选")
    if video:
        by_hash = await provider.search(query, language, moviehash(video), year=year)
        candidates = [row for row in by_hash if row["exact"]]
        if not candidates:
            raise ValueError("OpenSubtitles 未返回指纹精确匹配，请换用已知收录的同版视频")
        print(f"OpenSubtitles 视频指纹查询返回 {len(candidates)} 个精确匹配")
    if download:
        candidate = next((row for row in candidates if Path(row["name"]).suffix.casefold() in (".ass", ".srt")), None)
        if candidate is None:
            raise ValueError("候选中没有可供下载验收的 ASS 或 SRT")
        filename, content, _ = await provider.download(candidate["id"])
        print(f"下载与解析通过，共 {len(read_track(Path(filename).suffix, content).cues)} 条字幕")


async def run(args):
    video = None
    if args.video:
        root = os.getenv("SUBFORGE_MEDIA_DIR")
        if not root:
            raise ValueError("请先配置 SUBFORGE_MEDIA_DIR 或在 Compose 中设置媒体挂载")
        video = mounted_file(Path(root), args.video, VIDEO)
        info = probe(video)
        if not any(stream.get("codec_type") == "video" for stream in info.get("streams", [])):
            raise ValueError("挂载路径中的样片不含可读视频轨")
        print("媒体挂载可读取，FFprobe 已识别视频轨")
    async with httpx.AsyncClient(timeout=90) as client:
        if args.model:
            await check_model(client)
        if args.subtitles:
            await check_subtitles(client, args.subtitles, args.language, video, args.download, year=args.year)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="store_true", help="用四批合成对白验证四种处理路线")
    parser.add_argument("--subtitles", metavar="QUERY", help="在实际字幕服务检索给定作品")
    parser.add_argument("--video", metavar="RELATIVE_PATH", help="读取挂载目录中的样片，检索时附带视频指纹校验")
    parser.add_argument("--language", default="en")
    parser.add_argument("--year", type=int, help="按影片年份过滤字幕")
    parser.add_argument("--download", action="store_true", help="下载第一条支持的候选，使用一次下载额度")
    args = parser.parse_args()
    if not (args.model or args.subtitles or args.video) or (args.download and not args.subtitles):
        parser.error("请选择 --model、--subtitles 或 --video。--download 需要 --subtitles")
    try:
        asyncio.run(run(args))
    except (ValueError, OSError, httpx.HTTPError) as error:
        parser.exit(1, f"在线验收失败：{error}\n")
