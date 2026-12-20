"""Bounded project transfer between user folders and the local work area."""

import io
from pathlib import Path, PurePosixPath
import shutil
import stat
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from uuid import uuid4
from zipfile import ZipFile, BadZipFile

from .projects import MAX_PROJECT_BYTES, MAX_PROJECT_FILES, MAX_TEXT_BYTES, ProjectError, local_path, reparse
from .project_scan import inspect_project

MAX_ZIP_UPLOAD = MAX_PROJECT_BYTES + 4 * 1024 * 1024


def archive_files(archive):
    files, spellings, total = {}, {}, 0
    for item in archive.infolist():
        name = item.filename.rstrip("/")
        mode = item.external_attr >> 16
        if stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR} or item.flag_bits & 1:
            raise ProjectError("ZIP 不支持链接、特殊文件或加密条目。")
        if item.orig_filename != item.filename:
            raise ProjectError("ZIP 包含无效的文件名。")
        path = local_path(Path("."), name)
        for component in (path, *path.parents):
            key = component.as_posix().casefold()
            canonical = spellings.setdefault(key, component.as_posix())
            if canonical != component.as_posix():
                raise ProjectError("ZIP 有大小写冲突的文件或目录。")
        if item.is_dir():
            continue
        if name in files:
            raise ProjectError("ZIP 存在同名文件。")
        total += item.file_size
        if len(files) >= MAX_PROJECT_FILES or total > MAX_PROJECT_BYTES:
            raise ProjectError("ZIP 解包上限为 96 MiB 和 3000 个文件。", 413)
        files[name] = item
    if any(parent.as_posix() in files for name in files for parent in PurePosixPath(name).parents):
        raise ProjectError("ZIP 有同名文件和目录。")
    return files


def extract(archive, destination, unwrap=False):
    files = archive_files(archive)
    if unwrap and files:
        parts = [name.split("/") for name in files]
        while all(len(path) > 1 and path[0] == parts[0][0] for path in parts):
            parts = [path[1:] for path in parts]
        targets = ("/".join(path) for path in parts)
    else:
        targets = iter(files)
    for relative, item in zip(targets, files.values()):
        target = local_path(destination, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(item) as source, target.open("xb") as output:
            shutil.copyfileobj(source, output, length=64 * 1024)


def folder_path(value, data):
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_dir() or reparse(path):
        raise ProjectError("请选择可读的普通本地项目文件夹。")
    path = path.resolve(strict=True)
    if data.is_relative_to(path) or path.is_relative_to(data) and not path.is_relative_to(data / "projects"):
        raise ProjectError("请选择独立的 LaTeX 项目文件夹。")
    return path


class ProjectTransfers:
    def __init__(self, projects, adapter):
        self.projects = projects
        self.adapter = adapter
        self.pending = {}
        self.lock = Lock()

    def close(self):
        with self.lock:
            for _, temporary in self.pending.values():
                temporary.cleanup()
            self.pending.clear()

    def preview(self, name, content):
        if not isinstance(name, str):
            raise ProjectError("请选择 TeX 或 ZIP 文件。")
        filename = local_path(Path("."), name)
        if len(filename.parts) != 1 or filename.suffix.lower() not in {".tex", ".zip"}:
            raise ProjectError("请选择 TeX 或 ZIP 文件。")
        temporary = TemporaryDirectory(prefix="import-", dir=self.projects.data)
        try:
            root = Path(temporary.name)
            if filename.suffix.lower() == ".tex":
                if len(content) > MAX_TEXT_BYTES:
                    raise ProjectError("单个 TeX 文件超过 2 MiB。", 413)
                content.decode("utf-8-sig")
                (root / filename).write_bytes(content)
            else:
                try:
                    with ZipFile(io.BytesIO(content)) as source:
                        extract(source, root, unwrap=True)
                except (BadZipFile, NotImplementedError, RuntimeError) as error:
                    raise ProjectError("无法读取此 ZIP。请检查文件或重新压缩。") from error
            summary = self.inspect(root)
            if not summary["entries"] and not any(item.endswith(".tex") for item in summary["files"]):
                raise ProjectError("导入内容没有 TeX 文件。")
            token = uuid4().hex
            with self.lock:
                while self.pending and (len(self.pending) >= 3 or monotonic() - next(iter(self.pending.values()))[0] > 600):
                    _, dropped = self.pending.pop(next(iter(self.pending)))
                    dropped.cleanup()
                self.pending[token] = (monotonic(), temporary)
            return {**summary, "token": token, "name": filename.stem}
        except Exception:
            temporary.cleanup()
            raise

    def apply(self, token, name):
        if not isinstance(token, str):
            raise ProjectError("请先预览导入。")
        with self.lock:
            record = self.pending.get(token)
            if not record or monotonic() - record[0] > 600:
                raise ProjectError("导入预览已过期，请重新选择文件。", 409)
            project = self.projects.copy_from(Path(record[1].name), name)
            del self.pending[token]
            record[1].cleanup()
            return project

    def inspect(self, root, entry=None):
        files = list(self.projects._paths(root))
        summary = inspect_project(root, files, entry)
        tools = self.adapter.describe()["programs"]
        packages = self.adapter.missing_packages(summary["required"])
        readiness = list(summary["missing"]) + list(summary["non_utf8"])
        if packages is not None:
            readiness.extend(packages)
        if "xelatex" not in tools and not ("pdflatex" in tools and "pdflatex" in summary["engines"]):
            readiness.append("缺少适用的 LaTeX 引擎")
        if summary["bibliography"] != "none" and summary["bibliography"] not in tools:
            readiness.append("缺少 " + summary["bibliography"])
        return {**summary, "ready": bool(summary["entry"]) and not readiness,
                "unavailable": readiness, "files": [relative for _, relative in files]}
