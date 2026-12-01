from __future__ import annotations

import json
import re
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from uuid import uuid4

from .project import Project, encode, file_digest

SOURCE = re.compile(r"sources/[0-9a-f]{64}\.(?:ass|srt)")
MAX_BYTES = 4 * 1024 ** 3


def export_backup(project: Project, temp: Path) -> Path:
    with tempfile.TemporaryDirectory(dir=temp, prefix="snapshot-") as folder:
        root = Path(folder) / project.id
        project.snapshot(root)
        paths = [root / "project.sqlite", *sorted((root / "sources").glob("*"))]
        manifest = {"format": 1, "project": project.id,
                    "files": {path.relative_to(root).as_posix(): file_digest(path) for path in paths}}
        output = temp / f"backup-{uuid4().hex}.zip"
        try:
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as package:
                package.writestr("manifest.json", encode(manifest))
                for path in paths:
                    package.write(path, path.relative_to(root).as_posix())
            return output
        except BaseException:
            output.unlink(missing_ok=True)
            raise


def restore_backup(root: Path, archive: Path) -> Project:
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix=".restoring-") as folder:
        stage = Path(folder) / "project"
        stage.mkdir()
        with zipfile.ZipFile(archive) as package:
            members = package.infolist()
            if len(members) > 100_000 or sum(item.file_size for item in members) > MAX_BYTES:
                raise ValueError("备份文件过大")
            if "manifest.json" not in package.namelist() or package.getinfo("manifest.json").file_size > 16 * 1024 * 1024:
                raise ValueError("备份清单缺失或过大")
            manifest = json.loads(package.read("manifest.json"))
            if not isinstance(manifest, dict) or manifest.get("format") != 1 or not isinstance(manifest.get("files"), dict):
                raise ValueError("备份格式不受支持")
            paths = manifest["files"]
            if "project.sqlite" not in paths or sorted(package.namelist()) != sorted(["manifest.json", *paths]):
                raise ValueError("备份文件清单和实际内容不一致")
            for name, signature in paths.items():
                if (name != "project.sqlite" and not SOURCE.fullmatch(name)) or not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
                    raise ValueError("备份清单含不支持的路径或指纹")
                path = stage / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with package.open(name) as source, path.open("xb") as output:
                    shutil.copyfileobj(source, output)
                if file_digest(path) != signature:
                    raise ValueError("备份文件校验失败")
        project = Project(stage)
        with project.connect() as db:
            integrity = db.execute("PRAGMA quick_check").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if integrity != "ok" or version != 1 or db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("备份数据库损坏或版本不受支持")
            db.execute("SELECT title,language FROM settings").fetchone()
            needed = {f"sources/{row[0]}{row[1]}" for row in db.execute("SELECT DISTINCT digest,format FROM asset")}
            if needed != paths.keys() - {"project.sqlite"}:
                raise ValueError("备份缺少引用的原始字幕")
            db.execute("UPDATE batch SET status='queued',after=0 WHERE status='running'")
        destination = root / uuid4().hex
        stage.rename(destination)
    return Project(destination)
