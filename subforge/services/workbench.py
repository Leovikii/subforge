from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import httpx

from ..adapters.media import audio_reference, extract, mounted_file, probe, stream_options, subtitle_reference, sync
from ..adapters.remote import Provider, RemoteError, chat
from ..core import engine
from ..core.naming import VIDEO, basename
from ..core.subtitles import FORMATS, read_track
from ..storage.project import Project, encode

LOG = logging.getLogger(__name__)


class Workbench:
    def __init__(self, data: Path, media: Path | None, provider: Provider, *, concurrency: int = 3,
                 rpm: int = 30, batch_size: int = 16, batch_bytes: int = 14_000, delivery: Path | None = None):
        self.data = data.resolve()
        self.media = media.resolve() if media else None
        self.delivery = delivery.resolve() if delivery else None
        self.root = self.data / "projects"
        self.tmp = self.data / "tmp"
        self.provider = provider
        self.concurrency = max(1, min(concurrency, 16))
        self.rpm = max(1, rpm)
        self.batch_size = max(1, min(batch_size, 48))
        self.batch_bytes = max(2000, min(batch_bytes, 80_000))
        self.client: httpx.AsyncClient | None = None
        self.worker: asyncio.Task | None = None
        self.inflight: set[asyncio.Task] = set()
        self.media_workers = asyncio.Semaphore(2)
        self.requests: deque[float] = deque()
        self.cooldown = 0.0
        self.wake = asyncio.Event()
        self.options = {"opensubtitles": os.getenv("SUBFORGE_OPENSUBTITLES_KEY", ""),
                        "subtitle_token": os.getenv("SUBFORGE_OPENSUBTITLES_TOKEN", ""),
                        "omdb": os.getenv("SUBFORGE_OMDB_API_KEY", ""),
                        "match_media": os.getenv("SUBFORGE_MATCH_MEDIA", "1") != "0", "default_sync": False}
        self.settings_lock = asyncio.Lock()

    @classmethod
    def from_environment(cls):
        mount = os.getenv("SUBFORGE_MEDIA_DIR")
        destination = os.getenv("SUBFORGE_DELIVERY_DIR")
        instance = cls(Path(os.getenv("SUBFORGE_DATA_DIR", "data")), Path(mount) if mount else None,
                       Provider.from_environment(), concurrency=int(os.getenv("SUBFORGE_WORKERS", "3")),
                       rpm=int(os.getenv("SUBFORGE_REQUESTS_PER_MINUTE", "30")), delivery=Path(destination) if destination else None)
        if (source := instance.data / "settings.json").is_file():
            settings = json.loads(source.read_text())
            instance.provider = Provider(**settings["provider"])
            instance.options.update(settings["options"])
            instance.concurrency, instance.rpm = settings["concurrency"], settings["rpm"]
        return instance

    async def configure(self, provider, options, concurrency, rpm):
        Provider(provider.base, "validate", "validate").endpoint()
        if not 1 <= concurrency <= 16 or not 1 <= rpm <= 10000:
            raise ValueError("并发数须为 1–16，每分钟请求数须为 1–10000")
        payload = encode({"provider": asdict(provider), "options": options, "concurrency": concurrency, "rpm": rpm})

        def save():
            with tempfile.NamedTemporaryFile(dir=self.data, prefix=".settings-", mode="w", encoding="utf-8", delete=False) as output:
                staged = Path(output.name)
                try:
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                    output.close()
                    staged.replace(self.data / "settings.json")
                finally:
                    staged.unlink(missing_ok=True)

        async with self.settings_lock:
            await asyncio.to_thread(save)
            self.provider, self.options, self.concurrency, self.rpm = provider, options, concurrency, rpm
        self.wake.set()

    def projects(self) -> list[Project]:
        return [Project(path) for path in sorted(self.root.glob("*")) if (path / "project.sqlite").is_file()]

    def open(self, identifier: str) -> Project:
        if not re.fullmatch(r"[0-9a-f]{32}", identifier):
            raise ValueError("无效工程 ID")
        project = Project(self.root / identifier)
        if not project.database.is_file():
            raise ValueError("找不到工程")
        return project

    def create(self, title: str, language: str) -> Project:
        return Project.create(self.root, title, language)

    @contextmanager
    def draft(self, title: str, language: str):
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.root, prefix=".draft-") as temporary:
            project = Project.create(Path(temporary), title, language)
            yield project
            if project.episodes():
                destination = self.root / project.id
                project.directory.rename(destination)

    def browse(self, relative: str) -> list[dict]:
        if self.media is None:
            raise ValueError("请在部署配置 SUBFORGE_MEDIA_DIR 指定 NAS 只读目录")
        path = (self.media / relative).resolve(strict=True)
        if not path.is_relative_to(self.media) or not path.is_dir():
            raise ValueError("只能浏览已配置的媒体目录")
        rows = []
        for entry in path.iterdir():
            try:
                resolved = entry.resolve(strict=True)
                if not resolved.is_relative_to(self.media):
                    continue
                folder = resolved.is_dir()
                if folder or (resolved.is_file() and resolved.suffix.lower() in VIDEO | FORMATS):
                    rows.append({"label": entry.name, "path": resolved.relative_to(self.media).as_posix(), "directory": folder})
            except OSError:
                continue
        return sorted(rows, key=lambda row: (not row["directory"], row["label"].casefold()))

    def imported_nas(self, project: Project, relative: str, episode: int | None = None, *, role: str = "",
                     encoding: str | None = None) -> int:
        if self.media is None:
            raise ValueError("尚未配置媒体目录")
        path = mounted_file(self.media, relative, VIDEO | FORMATS)
        if path.suffix.lower() in FORMATS:
            if path.stat().st_size > 32 * 1024 * 1024:
                raise ValueError("字幕文件超过 32 MiB")
            return project.import_subtitle(path.name, path.read_bytes(), episode=episode, role=role, encoding=encoding,
                                           origin="NAS:" + path.relative_to(self.media).as_posix())[0]
        stat = path.stat()
        return project.set_video(path.name, {"kind": "nas", "path": path.relative_to(self.media).as_posix(),
                                             "name": path.name, "size": stat.st_size, "modified": stat.st_mtime_ns}, episode)

    def video_path(self, project: Project, episode: dict) -> Path:
        if not episode["video"]:
            raise ValueError("该集没有视频")
        info = json.loads(episode["video"])
        root = project.directory / "media" if info["kind"] == "upload" else self.media
        if root is None:
            raise ValueError("请重新挂载该工程使用的 NAS 媒体目录")
        path = mounted_file(root, info["path"], VIDEO)
        stat = path.stat()
        if stat.st_size != info["size"] or ("modified" in info and stat.st_mtime_ns != info["modified"]):
            raise ValueError("视频版本可能变动，请重新导入或绑定该集视频")
        return path

    async def uploaded(self, project: Project, file, *, episode=None, role="", encoding=None):
        name = basename(file.name)
        suffix = Path(name).suffix.lower()
        if suffix not in VIDEO | FORMATS:
            raise ValueError("支持 ASS、SRT 和常见视频文件")
        if suffix in FORMATS:
            if file.size() > 32 * 1024 * 1024:
                raise ValueError("字幕文件超过 32 MiB")
            return (await asyncio.to_thread(project.import_subtitle, name, await file.read(),
                                            episode=episode, role=role, encoding=encoding))[0]
        with tempfile.TemporaryDirectory(dir=self.tmp, prefix="upload-") as scratch:
            path = Path(scratch) / name
            async with self.media_workers:
                signature = hashlib.sha256()
                with path.open("wb") as output:
                    async for chunk in file.iterate(chunk_size=4 * 1024 * 1024):
                        signature.update(chunk)
                        await asyncio.to_thread(output.write, chunk)
                information = await asyncio.to_thread(probe, path)
                if not any(row.get("codec_type") == "video" for row in information.get("streams", [])):
                    raise ValueError("上传文件不含有效视频轨")
                return await asyncio.to_thread(project.store_uploaded_video, name, path, episode, signature=signature.hexdigest())

    def take_embedded(self, project: Project, episode: int, stream_index: int, role: str) -> tuple[int, int]:
        video = self.video_path(project, project.episode(episode))
        streams = stream_options(probe(video), "subtitle")
        chosen = next((item for item in streams if item["index"] == stream_index), None)
        if chosen is None:
            raise ValueError("该内封轨无法作为文本素材")
        suffix, content = extract(video, chosen)
        return project.import_subtitle(f"{video.stem}.track-{stream_index}{suffix}", content, episode=episode, role=role,
                                       origin=f"内封轨 {stream_index} · {video.name}")

    def timing_preview(self, project: Project, number: int, choice: str = "auto", allow_scale=False) -> dict:
        episode = project.episode(number)
        assets = project.bound(number)
        mode, target = engine.route(assets)
        required = ["c", "s"] if mode == "audit" else [target]
        version = episode["revision"]
        if choice == "original":
            result = {"reference": "沿用原时间，未与视频验证", "roles": {}, "verified": False, "choice": "original"}
            project.save_timing_draft(number, version, result)
            return result
        try:
            video = self.video_path(project, episode) if episode["video"] else None
        except (OSError, ValueError):
            if not choice.startswith("asset:"):
                raise
            video = None
        info = probe(video) if video else {}
        duration = info.get("format", {}).get("duration")
        duration_ms = round(float(duration) * 1000) if duration and re.fullmatch(r"\d+(?:\.\d+)?", duration) else None
        reference = None
        reference_role = None
        audio_index = None
        description = "沿用原时间，未与视频验证"
        subtitles = stream_options(info, "subtitle")
        audios = stream_options(info, "audio")
        if choice == "auto" or choice.startswith("sub:"):
            candidates = subtitles if choice == "auto" else [
                item for item in subtitles if str(item["index"]) == choice.partition(":")[2]]
            found = subtitle_reference(video, candidates, duration_ms, known_track=choice != "auto") if video else None
            if found:
                candidate, reference = found
                description = f"目标视频内封轨 {candidate['index']} · {candidate['language']}"
        if reference is None and (choice == "auto" or choice.startswith("asset:")):
            reference_role = ("r" if "r" in assets else None) if choice == "auto" else choice.partition(":")[2]
            if reference_role in assets:
                reference = project.track(assets[reference_role], "r")
                description = "外部参照 · " + assets[reference_role]["name"]
        if reference is None and video and (choice == "auto" or choice.startswith("audio:")):
            audio = (audio_reference(audios, project.settings()["language"]) if choice == "auto" else
                     next((item for item in audios if str(item["index"]) == choice.partition(":")[2]), None))
            if audio:
                audio_index = audio["relative_index"]
                reference = video
                description = f"目标视频音轨 {audio['index']} · {audio['language']}"
        if reference is None and (choice != "auto" or video):
            raise ValueError("没有可用时间参照，请手动指定或选择沿用原时间")
        adjustments = {}
        if reference is not None:
            for role in required:
                if role == reference_role:
                    continue
                track = project.track(assets[role], role)
                if isinstance(reference, type(track)) and track.raw == reference.raw:
                    continue
                adjustments[role] = sync(track, reference, audio_index=audio_index, allow_scale=allow_scale,
                                         duration_ms=duration_ms)
        result = {"reference": description, "roles": adjustments, "verified": reference is not None, "choice": choice}
        project.save_timing_draft(number, version, result)
        return result

    def confirm_selected_timing(self, project: Project, number: int, expected_revision: int | None = None,
                                expected_draft: str | None = None):
        episode = project.episode(number)
        if (expected_revision is not None and episode["revision"] != expected_revision) or (
                expected_draft is not None and episode["timing_draft"] != expected_draft):
            raise ValueError("对轴预览已更新，请重新检查")
        if not episode["timing_draft"]:
            raise ValueError("请先生成对轴预览")
        project.confirm_timing(number, episode["revision"], json.loads(episode["timing_draft"]))

    def prepare(self, project: Project, episode_id: int) -> int:
        episode = project.episode(episode_id)
        candidates = project.assets(episode_id)
        assets = {row["role"]: row for row in candidates if row["role"]}
        mode, target = engine.route(assets)
        for role, asset in assets.items():
            if not asset["confirmed"] and len({item["digest"] for item in candidates if item["hint"] == role}) > 1:
                raise ValueError(f"{role} 有多个素材候选，请手动确认角色")
        if (episode["video"] or "r" in assets) and not episode["timing"]:
            raise ValueError("请先确认工作时间轴")
        timing = json.loads(episode["timing"] or "{}")
        choice = timing.get("choice", "auto")
        if episode["video"] and choice != "original" and not choice.startswith("asset:"):
            self.video_path(project, episode)
        roles = {key: asset for key, asset in assets.items() if key in {"s", "c", "a"}}
        tracks = {role: (project.track(asset, role), timing.get("roles", {}).get(role, {}).get("times", {}))
                  for role, asset in roles.items()}
        cues = engine.timeline(tracks)
        groups = engine.make_groups(mode, target, cues, {role: (asset["format"], asset["encoding"]) for role, asset in roles.items()},
                                    json.loads(episode["alignment"] or "[]"))
        terms = [term for term in project.terms() if not term["scope"] or episode["code"] in re.split(r"[,，\s]+", term["scope"])]
        specs = engine.batch_specs(groups, cues, terms, self.batch_size, self.batch_bytes)
        if specs:
            self.provider.endpoint()
        profile = self.provider.profile()
        inputs = [(engine.fingerprint(mode, groups, spec, cues, profile), spec) for spec in specs]
        plan = {"mode": mode, "target": target, "groups": groups, "provider": profile, "assets": roles,
                "timing": timing, "title": episode["title"], "language": project.settings()["language"]}
        return project.plan(episode_id, episode["revision"], plan, inputs)

    @functools.lru_cache(maxsize=6)
    def context(self, project_id: str, run: int, plan_json: str):
        project = self.open(project_id)
        plan = json.loads(plan_json)
        timing = plan["timing"].get("roles", {})
        tracks = {role: (project.track(asset, role), timing.get(role, {}).get("times", {})) for role, asset in plan["assets"].items()}
        return plan, tracks, engine.timeline(tracks)

    def state(self, project: Project, episode: int):
        run, batches = project.active(episode)
        plan, tracks, cues = self.context(project.id, run["id"], run["plan"])
        rows = {}
        usage = Counter()
        for batch in batches:
            if batch["status"] == "done":
                rows.update(json.loads(batch["result"]))
            for name, value in json.loads(batch["usage"] or "{}").items():
                usage[name] += value
        return run, plan, tracks, cues, [batch for batch in batches if batch["status"] != "split"], rows, project.decisions(episode), usage

    def candidates(self, project: Project):
        def sources():
            for episode in project.episodes():
                roles = project.bound(episode["id"])
                asset = roles.get("s") or roles.get("a")
                if asset:
                    yield project.track(asset, "s")
        return engine.term_candidates(sources(), 45)

    def examples(self, project: Project, term: str):
        def conversation():
            for summary in project.episodes():
                assets = project.bound(summary["id"])
                if "c" not in assets or "s" not in assets:
                    continue
                episode = project.episode(summary["id"])
                timing = json.loads(episode["timing"] or "{}").get("roles", {})
                if episode["video"] and not episode["timing"]:
                    continue
                ours, original = (engine.working(project.track(assets[role], role), timing.get(role, {}).get("times", {}))
                                  for role in ("c", "s"))
                for left, right in engine.align([cue for cue in ours if not cue.special],
                                                [cue for cue in original if not cue.special]):
                    if left and right and len(left) + len(right) <= 8:
                        yield (summary["code"], " / ".join(cue.visible for cue in right), " / ".join(cue.visible for cue in left))
        return engine.term_examples(term, conversation())

    def remap(self, project: Project, episode: int, run_id: int, group_ids: list[str], mapping: list[dict]):
        run, plan, _, cues, _, _, _, _ = self.state(project, episode)
        if run["id"] != run_id or plan["mode"] != "audit":
            raise ValueError("该审阅任务已变动，或不属于双语校对")
        selected = [group for group in plan["groups"] if group["id"] in group_ids]
        if len(selected) != len(set(group_ids)) or not selected or any(g["status"] == "bypass" for g in selected):
            raise ValueError("须选择可重分组的普通对白组")
        for role in ("target", "source"):
            original = [cue_id for group in selected for cue_id in group[role]]
            replacement = [cue_id for group in mapping for cue_id in group[role]]
            if Counter(original) != Counter(replacement):
                raise ValueError("重分组必须涵盖所选原语和中文条目，每条恰好出现一次")
            ordered = [(cues[cue_id].start, cues[cue_id].end) for cue_id in replacement]
            if ordered != sorted(ordered):
                raise ValueError("重分组须保持每轨的时间顺序")
        if not mapping or any(not (group["target"] or group["source"]) for group in mapping):
            raise ValueError("重分组不能包含空组")
        kept = [{"target": group["target"], "source": group["source"]} for group in plan["groups"]
                if group["id"] not in group_ids and group["status"] != "bypass"]
        project.save_alignment(episode, run_id, kept + mapping)
        self.prepare(project, episode)

    def refine(self, project: Project, episode: int, group_id: str):
        run, plan, _, cues, _, _, _, _ = self.state(project, episode)
        index = next((index for index, group in enumerate(plan["groups"]) if group["id"] == group_id), None)
        if index is None or plan["groups"][index]["status"] or plan["mode"] != "audit":
            raise ValueError("该组需要先处理对齐或特殊事件，才能让模型复核")
        group = plan["groups"][index]
        start, end = min(cues[c].start for c in group["target"]), max(cues[c].end for c in group["target"])
        aux = [cue.id for cue in cues.values() if cue.id.startswith("a") and not cue.special
               and cue.start < end + 1000 and cue.end > start - 1000][:6]
        context = [i for i in range(max(0, index - 5), min(len(plan["groups"]), index + 6))
                   if i != index and plan["groups"][i]["status"] != "bypass"]
        terms = [term for term in project.terms() if not term["scope"] or project.episode(episode)["code"] in re.split(r"[,，\s]+", term["scope"])]
        hits = engine.relevant_terms(terms, (cues[c].visible for i in [index, *context]
                                            for c in plan["groups"][i]["target"] + plan["groups"][i]["source"]))
        spec = {"groups": [index], "context": context, "terms": hits, "aux": aux}
        while len(engine.compact(engine.packet(plan["groups"], spec, cues)).encode()) > self.batch_bytes:
            if spec["context"]:
                spec["context"].pop()
            elif spec["aux"]:
                spec["aux"].pop()
            else:
                raise ValueError("该组复核输入超出批次预算")
        project.enqueue_review(episode, run["id"], engine.fingerprint(plan["mode"], plan["groups"], spec, cues, plan["provider"]), spec)

    async def start(self):
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.root.mkdir(parents=True, exist_ok=True)
        for project in await asyncio.to_thread(self.projects):
            await asyncio.to_thread(project.recover)
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(95, connect=12), follow_redirects=False)
        self.worker = asyncio.create_task(self.dispatch())

    async def stop(self):
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        for task in self.inflight:
            task.cancel()
        await asyncio.gather(*self.inflight, return_exceptions=True)
        if self.client:
            await self.client.aclose()

    async def dispatch(self):
        cursor = 0
        while True:
            self.wake.clear()
            try:
                now = time.monotonic()
                while self.requests and now - self.requests[0] >= 60:
                    self.requests.popleft()
                slots = min(self.concurrency - len(self.inflight), self.rpm - len(self.requests))
                projects = await asyncio.to_thread(self.projects) if slots > 0 and now >= self.cooldown else []
                if projects:
                    cursor %= len(projects)
                    for project in projects[cursor:] + projects[:cursor]:
                        for batch in await asyncio.to_thread(project.jobs, limit=slots):
                            if await asyncio.to_thread(project.claim, batch):
                                self.requests.append(time.monotonic())
                                task = asyncio.create_task(self.run_batch(project, batch))
                                self.inflight.add(task)
                                task.add_done_callback(self.batch_completed)
                                slots -= 1
                                if not slots:
                                    break
                        if not slots:
                            break
                    cursor += 1
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                LOG.exception("队列轮询失败")
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=1.5)
            except TimeoutError:
                pass

    def batch_completed(self, task: asyncio.Task):
        self.inflight.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            LOG.error("处理批次时发生未预期错误", exc_info=error)
        self.wake.set()

    async def run_batch(self, project: Project, batch: dict):
        usage = {}
        spec = None
        try:
            plan, tracks, cues = await asyncio.to_thread(self.context, project.id, batch["run"], batch["plan"])
            if plan["provider"] != self.provider.profile():
                raise ValueError("模型配置已改变，请重新运行该集")
            spec = json.loads(batch["spec"])
            question = engine.packet(plan["groups"], spec, cues)
            result, usage = await chat(self.client, self.provider, plan["mode"], question)
            try:
                rows = await asyncio.to_thread(engine.validate, plan["mode"], plan["groups"], spec, cues, tracks[plan["target"]][0], result)
            except ValueError as error:
                raise RemoteError(str(error), delay=1, usage=usage) from error
            await asyncio.to_thread(project.finish, batch, result=rows, usage=usage)
        except RemoteError as error:
            if error.truncated and spec and len(spec["groups"]) > 1:
                middle = len(spec["groups"]) // 2
                pieces = [{**spec, "groups": selected, "context": []}
                          for selected in (spec["groups"][:middle], spec["groups"][middle:])]
                children = [(engine.fingerprint(plan["mode"], plan["groups"], piece, cues, plan["provider"]), piece) for piece in pieces]
                await asyncio.to_thread(project.split_batch, batch, children, error.usage)
                return
            delay = error.delay if batch["attempts"] < 2 else None
            if "429" in str(error) and error.delay:
                self.cooldown = time.monotonic() + error.delay
            await asyncio.to_thread(project.finish, batch, usage=error.usage, error=str(error), delay=delay)
        except (ValueError, OSError) as error:
            await asyncio.to_thread(project.finish, batch, usage=usage, error=str(error))
