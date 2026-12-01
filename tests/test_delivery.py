import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from subforge.adapters import catalog
from subforge.adapters.remote import Provider
from subforge.services import exports, review
from subforge.services.workbench import Workbench
from subforge.storage.backup import export_backup, restore_backup
from test_subforge import samples


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_episode_confirmation_versions_and_real_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "media"
            media.mkdir()
            video = media / "Studio.S01E01.mkv"
            video.write_bytes(b"sample media reference")
            app = Workbench(root, media, Provider("https://model.example/v1", "fixture", "test"), delivery=media)
            with app.draft("Studio", "en") as empty:
                self.assertEqual(app.projects(), [])
            self.assertFalse((app.root / empty.id).exists())
            with app.draft("Studio", "en") as draft:
                episode = app.imported_nas(draft, video.name)
                draft.import_subtitle("Studio.S01E01.en.srt", samples("First", "Second"), role="s")
                draft.import_subtitle("Studio.S01E01.zh.srt", samples("第一句", "第二句"), role="c")
                self.assertEqual(app.projects(), [])
            project = app.open(draft.id)
            project.save_workspace(stage="review", episode=episode)
            self.assertEqual(project.workspace(), {"stage": "review", "episode": episode})
            app.timing_preview(project, episode, "original")
            app.confirm_selected_timing(project, episode)
            run = app.prepare(project, episode)

            def model(request):
                packet = json.loads(json.loads(request.content)["messages"][-1]["content"])
                rows = [{"group_id": row["group_id"], "status": "keep"} for row in packet["groups"]]
                return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"groups": rows})}}]})

            async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
                app.client = client
                for batch in project.jobs():
                    project.claim(batch)
                    await app.run_batch(project, batch)

            _, token, (groups, _) = review.choices_snapshot(app, project, episode)
            self.assertEqual(exports.ready(project), [])
            with self.assertRaisesRegex(ValueError, "完成该集审阅"):
                exports.prepare(app, project, episode)
            first = next(iter(groups.values()))[0]
            review.save_choice(project, episode, run, first, "manual", "用户手改")
            with self.assertRaisesRegex(ValueError, "建议已更新"):
                review.confirm_episode(project, episode, run, token, groups)
            self.assertEqual(len(project.decisions(episode)), 1)
            _, token, (groups, _) = review.choices_snapshot(app, project, episode)
            self.assertEqual(review.confirm_episode(project, episode, run, token, groups), 2)
            prepared = exports.prepare(app, project, episode)
            self.assertEqual(exports.prepare(app, project, episode), prepared)
            app.tmp.mkdir()
            restored = restore_backup(app.root, export_backup(project, app.tmp))
            self.assertEqual(exports.ready(restored), [])
            self.assertEqual(exports.prepare(app, restored, episode).read_bytes(), prepared.read_bytes())
            self.assertEqual(len(exports.ready(restored)), 1)
            record, = exports.ready(project)
            self.assertEqual(record["info"]["filename"], "Studio.S01E01.zh-Hans.ass")
            self.assertIn("用户手改".encode(), prepared.read_bytes())
            target = media / record["info"]["filename"]
            target.write_bytes(b"existing subtitle")
            kind, _, fingerprint = exports.deliver_video(app, project, record)
            self.assertEqual(kind, "conflict")
            self.assertEqual(target.read_bytes(), b"existing subtitle")
            target.write_bytes(b"changed by another user")
            self.assertEqual(exports.deliver_video(app, project, record, replacement=fingerprint)[0], "conflict")
            current = exports.existing(target)
            self.assertEqual(exports.deliver_video(app, project, record, replacement=current)[0], "success")
            self.assertEqual(target.read_bytes(), prepared.read_bytes())
            self.assertEqual(exports.deliver_video(app, project, record)[0], "success")
            target.unlink()
            self.assertEqual(exports.deliver_video(app, project, record)[0], "success")
            self.assertEqual(target.read_bytes(), prepared.read_bytes())
            self.assertEqual([row["status"] for row in project.rows("SELECT status FROM delivery ORDER BY id")],
                             ["conflict", "conflict", "success", "success", "success"])
            _, _, (groups, _) = review.choices_snapshot(app, project, episode)
            review.save_choice(project, episode, run, next(iter(groups.values()))[0], "manual", "再次更改")
            self.assertEqual(exports.ready(project), [])
            self.assertEqual(exports.deliver_video(app, project, record)[0], "failed")

    async def test_server_settings_reload_without_project_changes(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"SUBFORGE_DATA_DIR": directory}):
            first = Workbench.from_environment()
            provider = Provider("http://127.0.0.1:8000/v1", "fixture", "test")
            options = {**first.options, "default_sync": True}
            await first.configure(provider, options, 4, 75)
            restarted = Workbench.from_environment()
            self.assertEqual(restarted.provider, provider)
            self.assertEqual((restarted.concurrency, restarted.rpm, restarted.options["default_sync"]), (4, 75, True))
            self.assertEqual(restarted.projects(), [])

    async def test_catalog_returns_unique_exact_ids_and_accepts_manual_id(self):
        def provider(request):
            self.assertEqual(request.url.host, "api.bgm.tv")
            return httpx.Response(200, json={"data": [{"id": 42, "name": "作品", "name_cn": "样例", "date": "2025-04-01"}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            candidates = await catalog.search(client, "Bangumi", "样例")
            self.assertEqual(catalog.exact(candidates, "作品", 2025)["id"], "42")
            self.assertIsNone(catalog.exact(candidates, "作品", 2026))
            picked, = await catalog.search(client, "IMDb", "tt11280740")
            self.assertEqual(picked["url"], "https://www.imdb.com/title/tt11280740/")
