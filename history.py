"""Versioned project backups, stored beside application metadata."""

from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Timer
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

from .projects import MAX_PROJECT_BYTES, MAX_TEXT_BYTES, ProjectError, atomic_write, local_path

MAX_VERSIONS = 20
MAX_STORAGE = 256 * 1024 * 1024


class History:
    def __init__(self, projects):
        self.projects = projects
        self.pending = {}

    def folder(self, project_id):
        return self.projects.data / "history" / project_id

    def list(self, project_id):
        self.projects._record(project_id)
        versions = []
        for path in sorted(self.folder(project_id).glob("*.zip"), reverse=True):
            with ZipFile(path) as archive:
                versions.append({**json.loads(archive.comment), "id": path.stem, "size": path.stat().st_size})
        return versions

    def capture(self, project_id, reason, forced=False):
        with self.projects.lock:
            _, root = self.projects._record(project_id)
            folder = self.folder(project_id)
            folder.mkdir(parents=True, exist_ok=True)
            archive_id = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f") + "-" + uuid4().hex[:8]
            digest, size = hashlib.sha256(), 0
            with TemporaryDirectory(prefix=".stage-", dir=folder) as temporary:
                staged = Path(temporary) / "version.zip"
                with ZipFile(staged, "w", ZIP_DEFLATED) as archive:
                    for path, relative in self.projects._paths(root):
                        with path.open("rb") as stream:
                            content = stream.read(MAX_PROJECT_BYTES - size + 1)
                        size += len(content)
                        if size > MAX_PROJECT_BYTES:
                            raise ProjectError("项目超过 96 MiB，无法建立版本备份。")
                        digest.update(relative.encode("utf-8") + b"\0" + hashlib.sha256(content).digest())
                        archive.writestr(relative, content)
                    version = {"time": datetime.now(timezone.utc).isoformat(), "reason": reason,
                               "revision": digest.hexdigest()}
                    archive.comment = json.dumps(version, ensure_ascii=False).encode("utf-8")
                previous = self.list(project_id)
                if not forced and previous and version["revision"] == previous[0]["revision"]:
                    return previous[0]["id"]
                os.replace(staged, folder / (archive_id + ".zip"))
            retained_bytes = 0
            for number, path in enumerate(sorted(folder.glob("*.zip"), reverse=True)):
                retained_bytes += path.stat().st_size
                if number >= MAX_VERSIONS or retained_bytes > MAX_STORAGE:
                    path.unlink()
            return archive_id

    def before_first_edit(self, project_id):
        if not next(self.folder(project_id).glob("*.zip"), None):
            self.capture(project_id, "首次编辑前")

    def changed(self, project_id):
        if previous := self.pending.get(project_id):
            previous.cancel()

        def capture():
            with self.projects.lock:
                if self.pending.get(project_id) is not timer:
                    return
                self.pending.pop(project_id)
                try:
                    self.capture(project_id, "自动保存后的版本")
                except (OSError, ProjectError):
                    logging.exception("Could not create project history")

        timer = Timer(2, capture)
        timer.daemon = True
        self.pending[project_id] = timer
        timer.start()

    def archive(self, project_id, version):
        self.projects._record(project_id)
        if not isinstance(version, str) or not re.fullmatch(r"\d{20}-[a-f0-9]{8}", version):
            raise ProjectError("历史版本编号无效。")
        path = self.folder(project_id) / (version + ".zip")
        if not path.is_file():
            raise ProjectError("历史版本已过期或不存在。", 404)
        return ZipFile(path)

    def inspect(self, project_id, version, relative=None):
        with self.projects.lock, self.archive(project_id, version) as archive:
            if relative is None:
                return {"files": archive.namelist(), **json.loads(archive.comment)}
            if relative not in archive.namelist():
                raise ProjectError("此版本不存在所选文件。", 404)
            if archive.getinfo(relative).file_size > MAX_TEXT_BYTES:
                raise ProjectError("此文件过大，请预览其他源文件。")
            return {"text": archive.read(relative).decode("utf-8-sig")}

    def restore(self, project_id, version):
        from .archive import extract

        with self.projects.lock:
            _, root = self.projects._record(project_id)
            with TemporaryDirectory(prefix="restore-", dir=self.projects.data) as temporary:
                stage = Path(temporary) / "target"
                with self.archive(project_id, version) as archive:
                    extract(archive, stage)
                backup = self.capture(project_id, "恢复历史前", forced=True)
                original = dict((rel, path) for path, rel in self.projects._paths(root))
                desired = dict((rel, path) for path, rel in self.projects._paths(stage))
                if any(path.is_dir() for rel in desired if (path := local_path(root, rel)).exists()):
                    raise ProjectError("当前目录与历史文件同名。请先移动该目录。", 409)
                touched = []
                with self.archive(project_id, backup) as archive:
                    try:
                        for relative, source in desired.items():
                            target = local_path(root, relative)
                            target.parent.mkdir(parents=True, exist_ok=True)
                            atomic_write(target, source.read_bytes())
                            touched.append(relative)
                        for relative in original.keys() - desired.keys():
                            original[relative].unlink()
                            touched.append(relative)
                    except (OSError, ProjectError):
                        for relative in reversed(touched):
                            target = local_path(root, relative)
                            if relative in original:
                                atomic_write(target, archive.read(relative))
                            else:
                                target.unlink(missing_ok=True)
                        raise
                self.changed(project_id)
                return self.projects.describe(project_id)
