from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from ..core.naming import VIDEO, basename, episode_code, paired_stem, suggested_role
from ..core.subtitles import FORMATS, Track, read_track

ROLES = {"s": "原语", "c": "中文初译", "a": "辅助译本", "r": "时间参考"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (title TEXT NOT NULL, language TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS episode (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0, video TEXT, lookup_name TEXT, timing TEXT, timing_draft TEXT, alignment TEXT, active_run INTEGER
);
CREATE TABLE IF NOT EXISTS asset (
    id INTEGER PRIMARY KEY, episode INTEGER NOT NULL REFERENCES episode(id), name TEXT NOT NULL,
    format TEXT NOT NULL, digest TEXT NOT NULL, encoding TEXT NOT NULL, origin TEXT NOT NULL, hint TEXT NOT NULL,
    UNIQUE (episode, name, digest, encoding)
);
CREATE TABLE IF NOT EXISTS binding (
    episode INTEGER NOT NULL REFERENCES episode(id), role TEXT NOT NULL, asset INTEGER NOT NULL REFERENCES asset(id),
    confirmed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (episode, role)
);
CREATE TABLE IF NOT EXISTS term (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, translation TEXT NOT NULL, aliases TEXT NOT NULL,
    scope TEXT NOT NULL, UNIQUE (name, scope)
);
CREATE TABLE IF NOT EXISTS run (
    id INTEGER PRIMARY KEY, episode INTEGER NOT NULL REFERENCES episode(id), revision INTEGER NOT NULL,
    fingerprint TEXT NOT NULL, plan TEXT NOT NULL, created REAL NOT NULL,
    UNIQUE (episode, revision, fingerprint)
);
CREATE TABLE IF NOT EXISTS batch (
    run INTEGER NOT NULL REFERENCES run(id), number INTEGER NOT NULL, fingerprint TEXT NOT NULL,
    spec TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    after REAL NOT NULL DEFAULT 0, result TEXT, usage TEXT, error TEXT,
    PRIMARY KEY (run, number)
);
CREATE INDEX IF NOT EXISTS batch_fingerprint ON batch(fingerprint, status);
CREATE INDEX IF NOT EXISTS batch_queue ON batch(status, after);
CREATE TABLE IF NOT EXISTS review (
    episode INTEGER NOT NULL REFERENCES episode(id), group_key TEXT NOT NULL, item TEXT NOT NULL,
    version INTEGER NOT NULL, decision TEXT NOT NULL, created REAL NOT NULL,
    PRIMARY KEY (episode, group_key, item, version)
);
CREATE TABLE IF NOT EXISTS export (
    id INTEGER PRIMARY KEY, episode INTEGER NOT NULL REFERENCES episode(id), run INTEGER REFERENCES run(id),
    path TEXT NOT NULL UNIQUE, mode TEXT NOT NULL, digest TEXT NOT NULL, summary TEXT NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS delivery (
    id INTEGER PRIMARY KEY, export INTEGER NOT NULL REFERENCES export(id), method TEXT NOT NULL,
    destination TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL
);
"""


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


def file_digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def publish(path: Path, content: bytes, *, reuse: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".subforge-", delete=False) as output:
        staged = Path(output.name)
        try:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        except BaseException:
            output.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        index = 1
        candidate = path
        while True:
            try:
                os.link(staged, candidate)
                return candidate
            except FileExistsError:
                if reuse:
                    if file_digest(candidate) != hashlib.sha256(content).hexdigest():
                        raise ValueError("已有素材的指纹不一致")
                    return candidate
                index += 1
                candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
    finally:
        staged.unlink(missing_ok=True)


class Project:
    def __init__(self, directory: Path):
        self.directory = directory
        self.database = directory / "project.sqlite"
        self.id = directory.name

    @classmethod
    def create(cls, root: Path, title: str, language: str) -> Project:
        title = title.strip()
        if not title or len(title) > 200:
            raise ValueError("请输入 1–200 字的工程名称")
        project = cls(root / uuid4().hex)
        project.directory.mkdir(parents=True)
        with project.connect(create=True) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
            db.execute("PRAGMA user_version = 1")
            db.execute("INSERT INTO settings VALUES (?,?)", (title, language.strip().lower() or "ja"))
        return project

    @contextmanager
    def connect(self, *, create: bool = False):
        if not create and not self.database.is_file():
            raise ValueError("找不到工程")
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def rows(self, sql: str, values: tuple = ()) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, values)]

    def settings(self) -> dict:
        return self.rows("SELECT * FROM settings")[0]

    def update_settings(self, title: str, language: str):
        title = title.strip()
        if not title or len(title) > 200:
            raise ValueError("请输入 1–200 字的工程名称")
        with self.connect() as db:
            current = db.execute("SELECT language FROM settings").fetchone()[0]
            db.execute("UPDATE settings SET title=?,language=?", (title, language))
            if language != current:
                db.execute("UPDATE episode SET revision=revision+1,active_run=NULL,alignment=NULL")

    def workspace(self) -> dict:
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace'").fetchone():
                return {}
            return {row["key"]: json.loads(row["value"]) for row in db.execute("SELECT * FROM workspace")}

    def save_workspace(self, **values):
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS workspace (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.executemany("INSERT INTO workspace VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           [(key, encode(value)) for key, value in values.items()])

    def episodes(self) -> list[dict]:
        return self.rows("""
            SELECT e.id, e.code, e.title, e.video, e.revision, e.active_run, e.timing IS NOT NULL AS timing,
                   e.timing_draft IS NOT NULL AS has_draft, json_extract(r.plan, '$.mode') AS run_mode,
                   (SELECT GROUP_CONCAT(role) FROM binding WHERE episode=e.id) AS roles,
                   COALESCE(SUM(b.status!='split'),0) AS batches, COALESCE(SUM(b.status='done'),0) AS done,
                   COALESCE(SUM(b.status='failed'),0) AS failed, COALESCE(SUM(b.status='running'),0) AS running
            FROM episode e LEFT JOIN run r ON r.id=e.active_run LEFT JOIN batch b ON b.run=r.id
            GROUP BY e.id ORDER BY e.code
        """)

    def episode(self, episode: int) -> dict:
        rows = self.rows("SELECT * FROM episode WHERE id=?", (episode,))
        if not rows:
            raise ValueError("找不到片集")
        return rows[0]

    def ensure_episode(self, name: str, db: sqlite3.Connection | None = None) -> int:
        if db is None:
            with self.connect() as connection:
                return self.ensure_episode(name, connection)
        code = episode_code(name) or paired_stem(name)
        if not code:
            raise ValueError("无法从名字识别片集，请手动选择")
        db.execute("INSERT OR IGNORE INTO episode(code,title) VALUES (?,?)", (code, episode_code(name) or Path(name).stem))
        return db.execute("SELECT id FROM episode WHERE code=?", (code,)).fetchone()[0]

    def set_lookup_name(self, name: str) -> int:
        name = basename(name)
        with self.connect() as db:
            episode = self.ensure_episode(name, db)
            db.execute("UPDATE episode SET lookup_name=? WHERE id=?", (name, episode))
            return episode

    @staticmethod
    def invalidate(db: sqlite3.Connection, episode: int, *, timing: bool = True):
        db.execute("UPDATE episode SET revision=revision+1,active_run=NULL WHERE id=?", (episode,))
        if timing:
            db.execute("UPDATE episode SET timing=NULL,timing_draft=NULL,alignment=NULL WHERE id=?", (episode,))

    def assets(self, episode: int) -> list[dict]:
        return self.rows("SELECT a.*, b.role, b.confirmed FROM asset a LEFT JOIN binding b ON a.id=b.asset WHERE a.episode=? ORDER BY a.id", (episode,))

    def bound(self, episode: int) -> dict[str, dict]:
        return {row["role"]: row for row in self.assets(episode) if row["role"]}

    def import_subtitle(self, name: str, content: bytes, *, role: str = "", episode: int | None = None,
                        origin: str = "上传", encoding: str | None = None) -> tuple[int, int]:
        name = basename(name)
        format_ = Path(name).suffix.lower()
        track = read_track(format_, content, encoding=encoding)
        signature = hashlib.sha256(content).hexdigest()
        with self.connect() as db:
            episode = episode or self.ensure_episode(name, db)
            hint = suggested_role(name, db.execute("SELECT language FROM settings").fetchone()[0])
            db.execute("INSERT OR IGNORE INTO asset(episode,name,format,digest,encoding,origin,hint) VALUES (?,?,?,?,?,?,?)",
                       (episode, name, format_, signature, track.encoding, origin, hint))
            active = db.execute("SELECT id FROM asset WHERE episode=? AND name=? AND digest=? AND encoding=?",
                                (episode, name, signature, track.encoding)).fetchone()[0]
            if role:
                self._bind(db, episode, role, active)
            elif hint and db.execute("INSERT OR IGNORE INTO binding(episode,role,asset) VALUES (?,?,?)", (episode, hint, active)).rowcount:
                self.invalidate(db, episode)
            publish(self.directory / "sources" / (signature + format_), content, reuse=True)
        return episode, active

    def _bind(self, db: sqlite3.Connection, episode: int, role: str, asset: int | None):
        if role not in ROLES:
            raise ValueError("未知字幕角色")
        present = db.execute("SELECT asset,confirmed FROM binding WHERE episode=? AND role=?", (episode, role)).fetchone()
        if (present[0] if present else None) == asset:
            if present and not present[1]:
                db.execute("UPDATE binding SET confirmed=1 WHERE episode=? AND role=?", (episode, role))
            return
        if asset is None:
            db.execute("DELETE FROM binding WHERE episode=? AND role=?", (episode, role))
        else:
            if not db.execute("SELECT 1 FROM asset WHERE episode=? AND id=?", (episode, asset)).fetchone():
                raise ValueError("素材不属于该片集")
            db.execute("DELETE FROM binding WHERE episode=? AND asset=?", (episode, asset))
            db.execute("INSERT OR REPLACE INTO binding VALUES (?,?,?,1)", (episode, role, asset))
        self.invalidate(db, episode)

    def bind(self, episode: int, role: str, asset: int | None):
        with self.connect() as db:
            self._bind(db, episode, role, asset)

    def relocate_asset(self, asset: int, destination: int):
        with self.connect() as db:
            row = db.execute("SELECT episode FROM asset WHERE id=?", (asset,)).fetchone()
            if not row:
                raise ValueError("找不到素材")
            if row[0] == destination:
                return
            db.execute("DELETE FROM binding WHERE asset=?", (asset,))
            db.execute("UPDATE asset SET episode=? WHERE id=?", (destination, asset))
            self.invalidate(db, row[0])
            self.invalidate(db, destination)

    def track(self, asset: dict, role: str) -> Track:
        path = self.directory / "sources" / (asset["digest"] + asset["format"])
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != asset["digest"]:
            raise ValueError(f"原始素材已变动：{asset['name']}")
        return read_track(asset["format"], content, role, asset["encoding"])

    def set_video(self, name: str, video: dict, episode: int | None = None) -> int:
        explicit = episode is not None
        with self.connect() as db:
            episode = episode or self.ensure_episode(name, db)
            current = db.execute("SELECT video FROM episode WHERE id=?", (episode,)).fetchone()
            if not current:
                raise ValueError("找不到片集")
            serialized = encode(video)
            if current[0] != serialized:
                if current[0] and not explicit:
                    raise ValueError("该片集已有不同视频，请手动指定导入位置再替换")
                db.execute("UPDATE episode SET video=? WHERE id=?", (serialized, episode))
                self.invalidate(db, episode)
        return episode

    def store_uploaded_video(self, name: str, staged: Path, episode: int | None = None, *, signature: str) -> int:
        name = basename(name)
        suffix = Path(name).suffix.lower()
        if suffix not in VIDEO:
            raise ValueError("不支持的视频格式")
        target = self.directory / "media" / (signature + suffix)
        video = {"kind": "upload", "path": target.name, "name": name, "size": staged.stat().st_size}
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            explicit = episode is not None
            episode = episode or self.ensure_episode(name, db)
            current = db.execute("SELECT video FROM episode WHERE id=?", (episode,)).fetchone()
            if not current:
                raise ValueError("找不到片集")
            serialized = encode(video)
            if current[0] != serialized and current[0] and not explicit:
                raise ValueError("该片集已有不同视频，请手动指定导入位置再替换")
            target.parent.mkdir(exist_ok=True)
            if not target.exists():
                os.replace(staged, target)
            if current[0] != serialized:
                db.execute("UPDATE episode SET video=? WHERE id=?", (serialized, episode))
                self.invalidate(db, episode)
        return episode

    def confirm_timing(self, episode: int, revision: int, value: dict):
        with self.connect() as db:
            proposed = encode(value)
            if not db.execute("UPDATE episode SET timing=?,timing_draft=NULL,alignment=NULL WHERE id=? AND revision=? AND timing_draft=?",
                              (proposed, episode, revision, proposed)).rowcount:
                raise ValueError("素材已变动，请重新生成对轴预览")
            self.invalidate(db, episode, timing=False)

    def save_timing_draft(self, episode: int, revision: int, value: dict):
        with self.connect() as db:
            if not db.execute("UPDATE episode SET timing_draft=? WHERE id=? AND revision=?", (encode(value), episode, revision)).rowcount:
                raise ValueError("素材已变动，请重新生成对轴预览")

    def save_alignment(self, episode: int, run: int, value: list[dict]):
        with self.connect() as db:
            if not db.execute("UPDATE episode SET alignment=? WHERE id=? AND active_run=?", (encode(value), episode, run)).rowcount:
                raise ValueError("任务已变动，请重新打开审阅")
            self.invalidate(db, episode, timing=False)

    def terms(self) -> list[dict]:
        return self.rows("SELECT * FROM term ORDER BY name,scope")

    def save_term(self, name: str, translation: str, aliases: str, scope: str):
        if not name.strip() or not translation.strip():
            raise ValueError("术语原文和译名均需填写")
        with self.connect() as db:
            db.execute("INSERT INTO term(name,translation,aliases,scope) VALUES (?,?,?,?) "
                       "ON CONFLICT(name,scope) DO UPDATE SET translation=excluded.translation,aliases=excluded.aliases",
                       tuple(field.strip() for field in (name, translation, aliases, scope)))

    def plan(self, episode: int, revision: int, snapshot: dict, items: list[tuple[str, dict]]) -> int:
        fingerprint = digest([snapshot, [key for key, _ in items]])
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM episode WHERE id=? AND revision=?", (episode, revision)).fetchone():
                raise ValueError("素材已变动，请重新开始")
            db.execute("INSERT OR IGNORE INTO run(episode,revision,fingerprint,plan,created) VALUES (?,?,?,?,?)",
                       (episode, revision, fingerprint, encode(snapshot), time.time()))
            run = db.execute("SELECT id FROM run WHERE episode=? AND revision=? AND fingerprint=?",
                             (episode, revision, fingerprint)).fetchone()[0]
            for number, (key, spec) in enumerate(items, 1):
                cached = db.execute("SELECT b.result FROM batch b JOIN run r ON r.id=b.run "
                                    "WHERE r.episode=? AND b.fingerprint=? AND b.status='done' LIMIT 1", (episode, key)).fetchone()
                db.execute("INSERT OR IGNORE INTO batch(run,number,fingerprint,spec,status,result) VALUES (?,?,?,?,?,?)",
                           (run, number, key, encode(spec), "done" if cached else "queued", cached[0] if cached else None))
            db.execute("UPDATE episode SET active_run=? WHERE id=?", (run, episode))
        return run

    def jobs(self, *, limit: int = 16) -> list[dict]:
        return self.rows("""SELECT b.*, r.episode, r.plan FROM batch b JOIN run r ON b.run=r.id
            JOIN episode e ON e.active_run=r.id WHERE b.status='queued' AND b.after<=?
            ORDER BY b.number,r.id LIMIT ?""", (time.time(), limit))

    def claim(self, batch: dict) -> bool:
        with self.connect() as db:
            return bool(db.execute("UPDATE batch SET status='running', attempts=attempts+1 WHERE run=? AND number=? "
                                   "AND status='queued' AND EXISTS (SELECT 1 FROM episode WHERE active_run=?)",
                                   (batch["run"], batch["number"], batch["run"])).rowcount)

    def finish(self, batch: dict, *, result=None, usage=None, error=None, delay: float | None = None):
        status = "done" if result is not None else "queued" if delay is not None else "failed"
        with self.connect() as db:
            totals = json.loads(batch["usage"] or "{}")
            for key, value in (usage or {}).items():
                totals[key] = totals.get(key, 0) + value
            db.execute("UPDATE batch SET status=?,result=?,usage=?,error=?,after=? WHERE run=? AND number=? AND status='running' "
                       "AND EXISTS (SELECT 1 FROM episode WHERE active_run=?)",
                       (status, encode(result) if result is not None else None, encode(totals), error,
                        time.time() + (delay or 0), batch["run"], batch["number"], batch["run"]))

    def enqueue_review(self, episode: int, run: int, key: str, spec: dict):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM episode WHERE id=? AND active_run=?", (episode, run)).fetchone():
                raise ValueError("当前建议已失效，请刷新")
            old = db.execute("SELECT status FROM batch WHERE run=? AND fingerprint=?", (run, key)).fetchone()
            if old:
                if old[0] == "failed":
                    db.execute("UPDATE batch SET status='queued',attempts=0,error=NULL,after=0 WHERE run=? AND fingerprint=?", (run, key))
                return
            number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM batch WHERE run=?", (run,)).fetchone()[0]
            db.execute("INSERT INTO batch(run,number,fingerprint,spec,status) VALUES (?,?,?,?, 'queued')",
                       (run, number, key, encode(spec)))

    def split_batch(self, batch: dict, children: list[tuple[str, dict]], usage: dict) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            totals = json.loads(batch["usage"] or "{}")
            for key, value in usage.items():
                totals[key] = totals.get(key, 0) + value
            if not db.execute("UPDATE batch SET status='split',usage=?,error=NULL WHERE run=? AND number=? AND status='running' "
                              "AND EXISTS (SELECT 1 FROM episode WHERE active_run=?)",
                              (encode(totals), batch["run"], batch["number"], batch["run"])).rowcount:
                return False
            number = db.execute("SELECT MAX(number) FROM batch WHERE run=?", (batch["run"],)).fetchone()[0]
            for index, (fingerprint, spec) in enumerate(children, number + 1):
                db.execute("INSERT INTO batch(run,number,fingerprint,spec,status) VALUES (?,?,?,?, 'queued')",
                           (batch["run"], index, fingerprint, encode(spec)))
            return True

    def recover(self):
        with self.connect() as db:
            db.execute("UPDATE batch SET status='queued',after=0 WHERE status='running'")
        for directory in ("sources", "exports"):
            for staged in (self.directory / directory).glob(".subforge-????????"):
                if staged.is_file() or staged.is_symlink():
                    staged.unlink(missing_ok=True)

    def retry(self, episode: int):
        with self.connect() as db:
            db.execute("UPDATE batch SET status='queued',attempts=0,error=NULL,after=0 WHERE status='failed' "
                       "AND run=(SELECT active_run FROM episode WHERE id=?)", (episode,))

    def active(self, episode: int) -> tuple[dict, list[dict]]:
        runs = self.rows("SELECT r.* FROM run r JOIN episode e ON e.active_run=r.id WHERE e.id=?", (episode,))
        if not runs:
            raise ValueError("请先运行该片集")
        return runs[0], self.rows("SELECT * FROM batch WHERE run=? ORDER BY number", (runs[0]["id"],))

    def decisions(self, episode: int) -> dict[tuple[str, str], dict]:
        return {(row["group_key"], row["item"]): {**json.loads(row["decision"]), "version": row["version"]}
                for row in self.rows("SELECT t.* FROM review t JOIN (SELECT group_key,item,MAX(version) AS v FROM review "
                                     "WHERE episode=? GROUP BY group_key,item) v ON t.group_key=v.group_key "
                                     "AND t.item=v.item AND t.version=v.v WHERE t.episode=?", (episode, episode))}

    def review(self, episode: int, run: int, group: str, item: str, version: int, value: dict):
        self.review_many(episode, run, [(group, item, version, value)])

    def review_many(self, episode: int, run: int, changes: list, *, revision: str | None = None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM episode WHERE id=? AND active_run=?", (episode, run)).fetchone():
                raise ValueError("素材或任务已更换，请刷新")
            if revision is not None and self.export_token(episode, run, db) != revision:
                raise ValueError("审阅或建议已更新，请刷新后重试")
            for group, item, version, value in changes:
                active = db.execute("SELECT COALESCE(MAX(version),0) FROM review WHERE episode=? AND group_key=? AND item=?",
                                    (episode, group, item)).fetchone()[0]
                if active != version:
                    raise ValueError("已在其他页面修改，请刷新后重试")
                db.execute("INSERT INTO review VALUES (?,?,?,?,?,?)", (episode, group, item, version + 1, encode({**value, "run": run}), time.time()))

    def export_token(self, episode: int, run: int, db: sqlite3.Connection | None = None) -> str:
        if db is None:
            with self.connect() as connection:
                return self.export_token(episode, run, connection)
        if not db.execute("SELECT 1 FROM episode WHERE id=? AND active_run=?", (episode, run)).fetchone():
            raise ValueError("片集任务已变动，请更新导出预览")
        reviews = db.execute("SELECT COUNT(*) FROM review WHERE episode=?", (episode,)).fetchone()[0]
        batches = [tuple(row) for row in db.execute("SELECT number,status,attempts,fingerprint FROM batch WHERE run=? ORDER BY number", (run,))]
        title = db.execute("SELECT title FROM settings").fetchone()[0]
        return digest([run, reviews, batches, title])

    def output(self, episode: int, run: int, mode: str, name: str, content: bytes, summary: dict) -> Path:
        signature = hashlib.sha256(content).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if self.export_token(episode, run, db) != summary.get("revision"):
                raise ValueError("准备导出时审阅已更新，请重新生成预览")
            directory = self.directory / "exports"
            if summary.get("prepared"):
                saved = db.execute("SELECT path FROM export WHERE episode=? AND run=? AND mode=? AND digest=? "
                                   "AND json_extract(summary,'$.revision')=? AND json_extract(summary,'$.prepared')=1 ORDER BY id DESC",
                                   (episode, run, mode, signature, summary["revision"])).fetchall()
                for entry in saved:
                    path = directory / basename(entry["path"])
                    if not path.exists() and not path.is_symlink():
                        return publish(path, content, reuse=True)
                    if path.is_file() and file_digest(path) == signature:
                        return path
            target = directory / basename(name)
            path, index = target, 1
            while path.exists() or db.execute("SELECT 1 FROM export WHERE path=?", (path.name,)).fetchone():
                index += 1
                path = target.with_name(f"{target.stem} ({index}){target.suffix}")
            path = publish(path, content)
            try:
                db.execute("INSERT INTO export(episode,run,path,mode,digest,summary,created) VALUES (?,?,?,?,?,?,?)",
                           (episode, run, path.name, mode, signature, encode(summary), time.time()))
            except BaseException:
                path.unlink(missing_ok=True)
                raise
        return path

    def record_delivery(self, export_id: int, method: str, destination: str, status: str, detail: str = ""):
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS delivery (id INTEGER PRIMARY KEY, export INTEGER NOT NULL REFERENCES export(id), "
                       "method TEXT NOT NULL, destination TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL)")
            db.execute("INSERT INTO delivery(export,method,destination,status,detail,created) VALUES (?,?,?,?,?,?)",
                       (export_id, method, destination, status, detail, time.time()))

    def snapshot(self, destination: Path):
        destination.mkdir(parents=True, exist_ok=False)
        copied = Project(destination)
        with self.connect() as source, copied.connect(create=True) as target:
            source.backup(target)
            needed = target.execute("SELECT DISTINCT digest,format FROM asset").fetchall()
        for sha, format_ in needed:
            source = self.directory / "sources" / (sha + format_)
            content = source.read_bytes()
            if hashlib.sha256(content).hexdigest() != sha:
                raise ValueError("快照发现已变更的原始字幕")
            publish(destination / "sources" / source.name, content, reuse=True)
