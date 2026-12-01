import asyncio
import codecs
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import httpx

from subforge.adapters.media import (UnreliableTiming, audio_reference, extract, mounted_file, moviehash, preview_clip,
                                     probe, run_tool, stream_options, sync, sync_to_video)
from subforge.adapters.remote import OpenSubtitles, Provider
from subforge.core import engine
from subforge.core.assembly import pair_parts
from subforge.core.naming import change_rename_pair, rename_plan, subtitle_search_title, suggested_role
from subforge.core.subtitles import read_track, srt_bytes
from subforge.services import exports
from subforge.services.workbench import Workbench
from subforge.storage.backup import export_backup, restore_backup


def samples(*lines):
    return srt_bytes((1000 + 1450 * i, 2200 + 1450 * i, text) for i, text in enumerate(lines))


class SubtitleTests(unittest.TestCase):
    def test_ass_byte_preservation_and_local_changes(self):
        original = codecs.BOM_UTF8 + ("[Script Info]\r\nTitle: 保持原样\r\n[Events]\r\n"
                                      "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n"
                                      "Dialogue: 0,0:00:01.00,0:00:03.00,Default,演员,0,0,0,,{\\i1}我,到了{\\i0}\r\n"
                                      "Dialogue: 1,0:00:02.00,0:00:03.00,Signs,,0,0,0,,{\\pos(1,2)}招牌\r\n"
                                      "Comment: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,内部\r\n").encode()
        track = read_track(".ass", original)
        self.assertTrue(track.cues[1].special)
        self.assertEqual(track.render(), original)
        result = track.render({"c1": r"{\i1}我到了{\i0}"}, {"c1": (1200, 3200)})
        self.assertEqual(result, original.replace(b"0:00:01.00,0:00:03.00,Default", b"0:00:01.20,0:00:03.20,Default")
                         .replace("我,到了".encode(), "我到了".encode()))
        with self.assertRaisesRegex(ValueError, "标签"):
            track.render({"c1": "我到了"})

    def test_srt_bom_and_legacy_translation(self):
        source = samples("こんにちは").decode().encode("cp932")
        track = read_track(".srt", source, "s", "cp932")
        self.assertEqual(track.render(), source)
        with self.assertRaisesRegex(ValueError, "编码"):
            track.render({"s1": "这里有问题"})
        self.assertIn("这里有问题".encode(), track.render({"s1": "这里有问题"}, utf8=True))
        bom = codecs.BOM_UTF16_LE + samples("你好").decode().encode("utf-16-le")
        self.assertEqual(read_track(".srt", bom).render(), bom)

    def test_rename_pairs_and_swap(self):
        videos = ["Demo.S01E02.1080p.mkv", "Demo.S01E01.mkv"]
        subtitles = ["Demo.S01E01.srt", "Demo.S01E01.zh.srt", "Other.S01E02.ASS"]
        rows = rename_plan(videos, subtitles, {})
        self.assertEqual([row["subtitle"] for row in rows], [subtitles[2], subtitles[0]])
        self.assertEqual([row["output"] for row in rows], ["Demo.S01E02.1080p.ASS", "Demo.S01E01.srt"])
        chosen = change_rename_pair(rows, videos[0], subtitles[0])
        rows = rename_plan(videos, subtitles, chosen)
        self.assertEqual([row["subtitle"] for row in rows], [subtitles[0], subtitles[2]])
        chosen.update(change_rename_pair(rows, videos[0], None))
        self.assertIsNone(rename_plan(videos, subtitles, chosen)[0]["subtitle"])

    def test_rename_leaves_ambiguous_and_conflicting_pairs_unready(self):
        videos = ["Demo.S01E01.mkv", "demo.S01E01.mp4"]
        subtitles = ["Release.S01E01.zh.srt", "Release.S01E01.ja.SRT"]
        self.assertEqual([row["subtitle"] for row in rename_plan(videos[:1], subtitles, {})], [None])
        self.assertEqual([row["subtitle"] for row in rename_plan(videos, subtitles[:1], {})], [None, None])
        rows = rename_plan(videos, subtitles, dict(zip(videos, subtitles)))
        self.assertEqual([row["output"] for row in rows], [None, None])
        self.assertTrue(all("重复" in row["problem"] for row in rows))

    def test_filename_hints_and_root_boundary(self):
        self.assertEqual(suggested_role("Demo.S01E01.reference.srt", "en"), "r")
        self.assertEqual(subtitle_search_title("The.Matrix.1999.1080p.BluRay.mkv"), ("The Matrix", 1999))
        self.assertEqual(subtitle_search_title("Example_Show.S02.E03.WEB-DL.mkv"), ("Example Show", None))
        self.assertEqual(subtitle_search_title("Blade.Runner.2049.1080p.mkv"), ("Blade Runner 2049", None))
        self.assertEqual(subtitle_search_title("1917.mkv"), ("1917", None))
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            media = parent / "nas"
            media.mkdir()
            inside = media / "work.mkv"
            inside.write_bytes(b"video")
            (parent / "other.mkv").write_bytes(b"other")
            self.assertEqual(mounted_file(media, "work.mkv", {".mkv"}), inside)
            with self.assertRaises(ValueError):
                mounted_file(media, "../other.mkv", {".mkv"})

    def test_grouping_and_budget(self):
        self.assertNotIn(engine.AUXILIARY_RULE, engine.system_rules("audit"))
        self.assertIn(engine.AUXILIARY_RULE, engine.system_rules("audit", auxiliary=True))
        chinese = read_track(".srt", samples("阿莉丝来了", "你好。", "问候。"), "c")
        source = read_track(".srt", srt_bytes([(1000, 3600, "Alice said hi"), (3900, 5000, "Bye")]), "s")
        cues = engine.timeline({"c": (chinese, {}), "s": (source, {})})
        groups = engine.make_groups("audit", "c", cues, {"c": (".srt", "utf-8"), "s": (".srt", "utf-8")})
        self.assertEqual((groups[0]["target"], groups[0]["source"]), (["c1", "c2"], ["s1"]))
        terms = [{"name": "Alice", "aliases": "阿莉丝", "translation": "爱丽丝"}]
        packets = engine.batch_specs(groups, cues, terms, 1, 600)
        self.assertEqual(len(packets), 2)
        self.assertEqual(packets[0]["terms"], {"Alice": "爱丽丝"})
        self.assertLessEqual(len(engine.compact(engine.packet(groups, packets[0], cues)).encode()), 600)
        with self.assertRaisesRegex(ValueError, "遗漏"):
            engine.validate("audit", groups, packets[0], cues, chinese, {"groups": []})
        self.assertFalse(engine.mechanical("你可以去吗？", "你不可以去吗？"))
        self.assertEqual(pair_parts("I found it. Keep quiet.", 2, [11]), ["I found it.", "Keep quiet."])

    def test_audio_reference_prefers_complete_original_language(self):
        audio = stream_options({"streams": [
            {"index": 1, "codec_type": "audio", "tags": {"language": "eng"}, "disposition": {"default": 1}},
            {"index": 2, "codec_type": "audio", "tags": {"language": "jpn", "title": "Commentary"}},
            {"index": 3, "codec_type": "audio", "tags": {"language": "jpn"}},
        ]}, "audio")
        self.assertEqual(audio_reference(audio, "ja")["index"], 3)
        self.assertEqual(audio_reference(audio, "ja")["relative_index"], 2)
        self.assertEqual(audio_reference(audio)["index"], 1)
        bitmap = {"streams": [{"index": 4, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"}]}
        self.assertEqual(stream_options(bitmap, "subtitle"), [])
        self.assertEqual(stream_options(bitmap, "subtitle", text_only=False)[0]["index"], 4)


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_original_timing_allows_text_processing_when_video_is_unbound(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Workbench(Path(directory), None, Provider("https://model.example/v1", "fake", "test"))
            project = app.create("外部视频待重绑", "en")
            episode, _ = project.import_subtitle("Show.S01E01.zh.srt", samples("中文"))
            project.set_video("Show.S01E01.mkv", {"kind": "nas", "path": "Show.S01E01.mkv", "name": "Show.S01E01.mkv", "size": 4}, episode)
            with self.assertRaisesRegex(ValueError, "确认工作时间轴"):
                app.prepare(project, episode)
            proposed = app.timing_preview(project, episode, "original")
            self.assertFalse(proposed["verified"])
            app.confirm_selected_timing(project, episode)
            app.prepare(project, episode)
            self.assertEqual(len(project.jobs()), 1)

    async def test_replacing_one_cue_reuses_unaffected_batches(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Workbench(Path(directory), None, Provider("https://model.example/v1", "fake", "test"), batch_size=2)
            project = app.create("素材版本", "en")
            raw = [f"对白 {index}" for index in range(12)]
            name = "Show.S01E01.zh.srt"
            episode, _ = project.import_subtitle(name, samples(*raw))
            original = app.prepare(project, episode)
            for batch in project.jobs():
                plan = json.loads(batch["plan"])
                groups = json.loads(batch["spec"])["groups"]
                project.claim(batch)
                project.finish(batch, result={plan["groups"][i]["id"]: {"status": "keep"} for i in groups})
            raw[0] = "一条已修改的对白"
            project.import_subtitle(name, samples(*raw), episode=episode, role="c")
            updated = app.prepare(project, episode)
            self.assertNotEqual(original, updated)
            self.assertEqual(len(project.jobs()), 2)
            self.assertEqual(project.episodes()[0]["done"], 4)

    async def test_truncated_batch_splits_and_scheduler_reuses_slots(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Workbench(Path(directory), None, Provider("https://model.example/v1", "fake", "test"), concurrency=1, batch_size=4)
            project = app.create("分批", "en")
            for number in range(1, 5):
                episode, _ = project.import_subtitle(f"Show.S01E{number:02}.zh.srt", samples("一", "二", "三", "四"))
                app.prepare(project, episode)

            async def fake(request):
                question = json.loads(json.loads(request.content)["messages"][1]["content"])
                entries = question["groups"]
                valid = len(entries) <= 2
                result = {"groups": [{"group_id": row["group_id"], "status": "keep"} for row in entries]}
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop" if valid else "length",
                                                               "message": {"content": json.dumps(result)}}],
                                                "usage": {"prompt_tokens": 1}})

            async def done():
                while sum(row["done"] for row in project.episodes()) < 8:
                    await asyncio.sleep(.025)

            from unittest.mock import patch
            async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as mock:
                with patch("subforge.services.workbench.httpx.AsyncClient", return_value=mock):
                    await app.start()
                try:
                    await asyncio.wait_for(done(), timeout=5)
                finally:
                    await app.stop()
            self.assertEqual(sum(row["batches"] for row in project.episodes()), 8)
            self.assertEqual(app.state(project, episode)[-1]["prompt_tokens"], 3)

    async def test_service_restart_automatically_resumes_inflight_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            provider = Provider("https://model.example/v1", "fake", "test")
            first = Workbench(root, None, provider, concurrency=2)
            await first.start()
            project = first.create("续跑测试", "en")
            slow, _ = project.import_subtitle("Show.S01E01.zh.srt", samples("等待"))
            fast, _ = project.import_subtitle("Show.S01E02.zh.srt", samples("继续"))
            reached = asyncio.Event()
            attempts = []

            async def accept(request, *, pause=False):
                data = json.loads(request.content)
                question = json.loads(data["messages"][1]["content"])
                target = question["groups"][0]["target"][0][1]
                attempts.append(target)
                if pause and target == "等待":
                    reached.set()
                    await asyncio.Future()
                response = {"groups": [{"group_id": row["group_id"], "status": "keep"} for row in question["groups"]]}
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(response)}}]})

            async def slow_provider(request):
                return await accept(request, pause=True)

            async def wait_done(bench, number):
                while bench.state(project, number)[4][0]["status"] != "done":
                    await asyncio.sleep(.025)

            try:
                await first.client.aclose()
                first.client = httpx.AsyncClient(transport=httpx.MockTransport(slow_provider))
                first.prepare(project, slow)
                first.prepare(project, fast)
                first.wake.set()
                await asyncio.wait_for(reached.wait(), timeout=5)
                await asyncio.wait_for(wait_done(first, fast), timeout=5)
            finally:
                await first.stop()
            self.assertEqual(project.active(slow)[1][0]["status"], "running")
            interrupted_file = project.directory / "sources" / ".subforge-qastaged"
            interrupted_file.write_bytes(b"incomplete")
            second = Workbench(root, None, provider, concurrency=2)
            async with httpx.AsyncClient(transport=httpx.MockTransport(accept)) as good:
                from unittest.mock import patch
                with patch("subforge.services.workbench.httpx.AsyncClient", return_value=good):
                    await second.start()
                try:
                    self.assertFalse(interrupted_file.exists())
                    await asyncio.wait_for(wait_done(second, slow), timeout=5)
                finally:
                    await second.stop()
            self.assertEqual(attempts.count("等待"), 2)
            self.assertEqual(attempts.count("继续"), 1)

    async def test_multiple_modes_retry_review_export_and_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = Workbench(root, None, Provider("https://model.example/v1", "fake", "test"), batch_size=1)
            app.tmp.mkdir()
            project = app.create("比对测试", "ja")
            audit, _ = project.import_subtitle("Show.S01E01.zh.srt", samples("你应該去", "下一条"))
            project.import_subtitle("Show.S01E01.ja.srt", samples("行ったほうがいい", "次の台詞"))
            mono, _ = project.import_subtitle("Show.S01E02.zh.srt", samples("你好,朋友!"))
            direct, _ = project.import_subtitle("Show.S01E03.ja.srt", samples("こんにちは"))
            aux, _ = project.import_subtitle("Show.S01E04.aux.srt", samples("Hello"))
            for episode in (audit, mono, direct, aux):
                app.prepare(project, episode)
            calls = []
            first = True

            async def fake(request):
                nonlocal first
                data = json.loads(request.content)
                self.assertEqual([row["role"] for row in data["messages"]], ["system", "user"])
                group, = json.loads(data["messages"][1]["content"])["groups"]
                target = group["target"][0]
                calls.append(target[1])
                if first:
                    first = False
                    return httpx.Response(429, headers={"retry-after": "2"})
                replacements = {"你应該去": "你应该去", "你好,朋友!": "你好，朋友！", "こんにちは": "你好", "Hello": "你好"}
                row = {"group_id": group["group_id"], "status": "keep"}
                if target[1] in replacements:
                    row.update(status="edit", changes=[{"cue_id": target[0], "text": replacements[target[1]],
                                                       "category": "language", "reason": "校对"}])
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"groups": [row]})}}],
                                                "usage": {"prompt_tokens": 5, "completion_tokens": 2}})

            async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
                app.client = client
                picked = project.jobs()
                self.assertEqual(len(picked), 5)
                for batch in picked:
                    self.assertTrue(project.claim(batch))
                    await app.run_batch(project, batch)
                self.assertEqual(sum(row["done"] for row in project.episodes()), 4)
                with project.connect() as db:
                    db.execute("UPDATE batch SET after=0 WHERE status='queued'")
                for batch in project.jobs():
                    project.claim(batch)
                    await app.run_batch(project, batch)
            self.assertEqual(len(calls), 6)
            run, plan, *_ = app.state(project, audit)
            group = plan["groups"][0]
            project.review(audit, run["id"], group["key"], "c1", 0, {"state": "edit", "text": "你得去", "comment": "人工确认"})
            with self.assertRaisesRegex(ValueError, "其他页面"):
                project.review(audit, run["id"], group["key"], "c1", 0, {"state": "keep"})
            item = exports.preview(app, project, audit, "copy")
            self.assertIn("你得去".encode(), item[2])
            self.assertEqual(project.output(audit, item[0], "copy", item[1], item[2], item[3]).read_bytes(), item[2])
            project.review(audit, run["id"], group["key"], "c1", 1, {"state": "edit", "text": "你得去", "comment": "新批注"})
            with self.assertRaisesRegex(ValueError, "审阅已更新"):
                project.output(audit, item[0], "copy", item[1], item[2], item[3])
            self.assertIn(b"[Events]", exports.preview(app, project, audit, "bilingual")[2])
            with self.assertRaisesRegex(ValueError, "未确认"):
                exports.preview(app, project, direct, "translation")
            run, plan, *_ = app.state(project, direct)
            project.review(direct, run["id"], plan["groups"][0]["key"], "s1", 0, {"state": "edit", "text": "你好"})
            self.assertIn("你好".encode(), exports.preview(app, project, direct, "translation")[2])
            with project.connect() as db:
                db.execute("UPDATE batch SET status='running' WHERE run=(SELECT active_run FROM episode WHERE id=?)", (mono,))
            archive = export_backup(project, app.tmp)
            restored = restore_backup(app.root, archive)
            self.assertNotEqual(restored.id, project.id)
            self.assertEqual(len(restored.episodes()), 4)
            self.assertEqual(restored.jobs()[0]["episode"], mono)
            self.assertIn("你得去".encode(), exports.preview(app, restored, audit, "copy")[2])

    async def test_online_subtitles_search_and_download_without_credentials_in_files(self):
        async def remote(request):
            if request.url.path.endswith("/subtitles"):
                self.assertEqual(request.headers["api-key"], "app-key")
                self.assertEqual(dict(request.url.params), {"episode_number": "2", "languages": "en", "moviehash": "hash",
                                                            "query": "sample", "season_number": "1", "year": "2024"})
                return httpx.Response(200, json={"data": [{"attributes": {"moviehash_match": True, "language": "en",
                                                                         "files": [{"file_id": 9, "file_name": "sample.srt"}]}}]})
            if request.url.path.endswith("/download"):
                return httpx.Response(200, json={"link": "https://dl.opensubtitles.com/9", "file_name": "sample.srt", "remaining": 2})
            self.assertNotIn("api-key", request.headers)
            return httpx.Response(200, content=samples("Hello"))

        async with httpx.AsyncClient(transport=httpx.MockTransport(remote)) as client:
            provider = OpenSubtitles(client, "app-key")
            rows = await provider.search("Sample", "en", "hash", 1, 2, year=2024)
            self.assertTrue(rows[0]["exact"])
            self.assertEqual(await provider.download(9), ("sample.srt", samples("Hello"), 2))


class MediaTests(unittest.TestCase):
    def test_moviehash_little_endian_and_wraparound(self):
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "hash-reference.mkv"
            video.write_bytes(b"\xff" * 8 + b"\x00" * (65536 - 8)
                              + bytes.fromhex("0807060504030201") + b"\x00" * (65536 - 8))
            self.assertEqual(moviehash(video), "0102030405080707")

    @unittest.skipUnless(shutil.which("ffsubsync"), "ffsubsync 未安装")
    def test_real_ffsubsync_preserves_event_ids(self):
        starts = [1400, 3100, 6300, 9400, 10200, 14100, 15700, 19250]
        original = read_track(".srt", srt_bytes((left, left + 500 + i * 30, "一条对白") for i, left in enumerate(starts)))
        reference = read_track(".srt", srt_bytes((left + 1200, left + 1700 + i * 30, "Dialogue") for i, left in enumerate(starts)), "r")
        result = sync(original, reference)
        self.assertLessEqual(abs(result["offset"] - 1200), 35)
        self.assertEqual(len(result["times"]), len(starts))
        self.assertEqual([cue.text for cue in read_track(".srt", original.render(times=result["times"])).cues],
                         [cue.text for cue in original.cues])
        if shutil.which("ffmpeg") and shutil.which("ffprobe"):
            with tempfile.TemporaryDirectory() as directory:
                video = Path(directory) / "reference.mkv"
                subtitle = video.with_suffix(".srt")
                subtitle.write_bytes(reference.render())
                run_tool(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=120x80:d=23:r=2",
                          "-i", str(subtitle), "-c:v", "mpeg4", "-c:s", "srt", str(video)], 30)
                aligned = sync_to_video(original, video)
                self.assertEqual(aligned["times"], result["times"])
                self.assertEqual(aligned["scale"], 1.0)

    @unittest.skipUnless(shutil.which("ffsubsync"), "ffsubsync 未安装")
    def test_rename_rejects_large_offset(self):
        starts = [1400, 3100, 6300, 9400, 10200, 14100, 36100, 48100]
        original = read_track(".srt", srt_bytes((start, start + 700, "对白") for start in starts))
        reference = read_track(".srt", srt_bytes((start + 35000, start + 35700, "Dialogue") for start in starts))
        self.assertEqual(sync(original, reference)["offset"], 35000)
        with self.assertRaisesRegex(UnreliableTiming, "30 秒"):
            sync(original, reference, require_confidence=True)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg 未安装")
    def test_real_embedded_track_from_nas_video(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference = root / "ref.srt"
            reference.write_bytes(samples("Alpha", "Beta"))
            video = root / "Demo.S01E01.mkv"
            run_tool(["ffmpeg", "-f", "lavfi", "-i", "color=c=black:s=120x80:d=5", "-i", str(reference),
                      "-c:v", "mpeg4", "-c:s", "srt", "-metadata:s:s:0", "language=eng", str(video)], 30)
            rendered = stream_options(probe(video), "subtitle")
            self.assertEqual(rendered[0]["language"], "eng")
            suffix, content = extract(video, rendered[0])
            self.assertEqual([cue.text for cue in read_track(suffix, content).cues], ["Alpha", "Beta"])
            app = Workbench(root / "state", root, Provider())
            project = app.create("NAS 样本", "en")
            episode = app.imported_nas(project, video.name)
            self.assertEqual(app.video_path(project, project.episode(episode)), video)
            app.take_embedded(project, episode, rendered[0]["index"], "s")
            preview = app.timing_preview(project, episode)
            self.assertIn("内封轨", preview["reference"])
            self.assertEqual(preview["roles"], {})
            clip = root / "preview.mp4"
            preview_clip(video, ".srt", samples("字体测试", "时轴验证"), 1500, clip)
            self.assertTrue(probe(clip)["streams"])

            class Upload:
                name = "Demo.S01E02.mkv"

                async def iterate(self, chunk_size):
                    with video.open("rb") as incoming:
                        while chunk := incoming.read(chunk_size):
                            yield chunk

            app.tmp.mkdir(parents=True)
            uploaded = asyncio.run(app.uploaded(project, Upload()))
            local = app.video_path(project, project.episode(uploaded))
            self.assertEqual(local.parent, project.directory / "media")
            self.assertEqual(local.read_bytes(), video.read_bytes())

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "ffsubsync")), "媒体工具未安装")
    def test_native_video_fallback_uses_selected_dialogue_audio(self):
        filters = run_tool(["ffmpeg", "-hide_banner", "-filters"], 15)
        if b" flite " not in filters:
            self.skipTest("FFmpeg 未启用本地合成语音滤镜")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "Audio.S01E01.mkv"
            phrases = ["This is a test.", "Welcome to the studio.", "Try one more time.", "Read the subtitles.",
                       "Today we check the dialogue.", "Pay attention to the last line."]
            starts = [1100, 5100, 10900, 15100, 21300, 26900]
            inputs = []
            for phrase in phrases:
                inputs.extend(["-f", "lavfi", "-i", f"flite=text='{phrase}'"])
            delayed = [f"[{index + 2}:a]adelay={start}[v{index}]" for index, start in enumerate(starts)]
            mixed = "".join(f"[v{index}]" for index in range(len(starts)))
            mixer = ";".join([*delayed, f"{mixed}amix=inputs={len(starts)}:normalize=0[out]"])
            run_tool(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=120x80:d=33:r=2",
                      "-f", "lavfi", "-i", "anullsrc=d=33", *inputs, "-filter_complex", mixer,
                      "-map", "0:v", "-map", "1:a", "-map", "[out]", "-c:v", "mpeg4", "-c:a", "pcm_s16le",
                      "-metadata:s:a:0", "language=jpn", "-metadata:s:a:1", "language=eng", str(video)], 60)
            app = Workbench(root / "state", root, Provider("https://model.example/v1", "fake", "test"))
            project = app.create("音轨选择", "en")
            episode = app.imported_nas(project, video.name)
            data = srt_bytes((start - 850, start + 500, "对白") for start in starts)
            project.import_subtitle("Audio.S01E01.zh.srt", data, episode=episode)
            with self.assertRaisesRegex(ValueError, "确认工作时间轴"):
                app.prepare(project, episode)
            result = app.timing_preview(project, episode)
            self.assertEqual(result["reference"], "目标视频音轨 2 · eng")
            self.assertLess(abs(result["roles"]["c"]["offset"] - 850), 450)
            app.confirm_selected_timing(project, episode)
            app.prepare(project, episode)
            _, plan, _, cues, *_ = app.state(project, episode)
            self.assertEqual(plan["timing"], result)
            self.assertEqual(cues["c1"].start, result["roles"]["c"]["times"]["c1"][0])

            unrelated = root / "unrelated.srt"
            unrelated.write_bytes(srt_bytes((start, start + 1100, "Unrelated")
                                            for start in [500, 3300, 7800, 12300, 18800, 30100]))
            with self.assertRaises(UnreliableTiming):
                sync(read_track(".srt", data), read_track(".srt", unrelated.read_bytes()), require_confidence=True)
            mismatched = root / "WrongEmbedded.mkv"
            run_tool(["ffmpeg", "-v", "error", "-i", str(video), "-i", str(unrelated), "-map", "0:v", "-map", "0:a:1",
                      "-map", "1:s", "-c", "copy", str(mismatched)], 30)
            aligned = sync_to_video(read_track(".srt", data), mismatched)
            self.assertIn("已改用视频音轨", aligned["warnings"][0])
            self.assertEqual(aligned["offset"], result["roles"]["c"]["offset"])

            silent = root / "Silent.mkv"
            run_tool(["ffmpeg", "-v", "error", "-i", str(video), "-map", "0:v", "-map", "0:a:0", "-c", "copy", str(silent)], 30)
            with self.assertRaisesRegex(UnreliableTiming, "缺少可匹配对白"):
                sync_to_video(read_track(".srt", data), silent)


if __name__ == "__main__":
    unittest.main()
