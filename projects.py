"""Persist local project registrations and revision-checked standard files."""

import hashlib
from datetime import datetime, timezone
import json
import ntpath
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import stat
import tempfile
from threading import RLock
from tempfile import TemporaryDirectory
from uuid import uuid4


APP_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = APP_ROOT / "templates/chinese-paper"
EDITABLE = {".tex", ".bib", ".sty", ".cls", ".txt", ".md", ".csv", ".tsv"}
IMAGES = {".png", ".jpg", ".jpeg"}
INTERNAL = {".git", ".underbranch", ".poc-results", "node_modules", "__pycache__"}
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_PROJECT_BYTES = 96 * 1024 * 1024
MAX_PROJECT_FILES = 3000
WINDOWS_RESERVED = getattr(ntpath, "isreserved", lambda name: PureWindowsPath(name).is_reserved())


class ProjectError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def atomic_write(target, data):
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".underbranch-", delete=False) as temporary:
        path = Path(temporary.name)
        try:
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary.close()
            os.replace(path, target)
        finally:
            temporary.close()
            path.unlink(missing_ok=True)


def atomic_json(target, value):
    atomic_write(target, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def reparse(path):
    try:
        details = path.lstat()
    except FileNotFoundError:
        return False
    return path.is_symlink() or bool(getattr(details, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def local_path(root, relative):
    if not isinstance(relative, str):
        raise ProjectError("文件路径无效。")
    parts = relative.split("/")
    if any(
        not part or part in {".", ".."} or part.rstrip(" .") != part
        or any(char in part for char in '\\:<>*?|"\0')
        or any(ord(char) < 32 for char in part)
        or WINDOWS_RESERVED(part)
        or part in INTERNAL or part.startswith(".underbranch-")
        for part in parts
    ):
        raise ProjectError("文件路径必须位于项目内。")
    path = root
    for part in parts:
        path = path / part
        if reparse(path):
            raise ProjectError("此工作台跳过链接及目录重解析点。")
    return path


class Projects:
    def __init__(self, data):
        from .history import History

        self.data = data
        self.lock = RLock()
        self.index = data / "projects.json"
        self.state = json.loads(self.index.read_text(encoding="utf-8")) if self.index.exists() else {
            "active": None, "projects": {},
        }
        # Resolve registrations in memory. Opening the app alone never rewrites a legacy index.
        for record in self.state["projects"].values():
            folder = Path(record["folder"])
            kind = record.get("location")
            if kind == "internal":
                if len(folder.parts) != 2 or folder.parts[0] != "projects":
                    raise ProjectError("项目索引中的内部路径不安全。")
                folder = local_path(data, folder.as_posix())
            elif kind is None and folder.parent.name == "projects" and (
                    folder.parent.parent.name == ".underbranch" or folder.parent.parent.name == data.name):
                # An old installation may still exist. Never silently reopen its copy.
                folder = local_path(data, "projects/" + folder.name)
            elif not folder.is_absolute() or kind not in (None, "external"):
                raise ProjectError("无法解析项目索引中的文件夹。")
            record["folder"] = str(folder)
        self.history = History(self)

    def persist(self):
        records = {}
        for key, record in self.state["projects"].items():
            path = Path(record["folder"])
            internal = path.parent == self.data / "projects"
            records[key] = dict(record, location="internal" if internal else "external",
                                folder=path.relative_to(self.data).as_posix() if internal else str(path))
        atomic_json(self.index, dict(self.state, projects=records, schema=2))

    def _record(self, project_id):
        try:
            record = self.state["projects"][project_id]
        except KeyError as error:
            raise ProjectError("项目未登记。", 404) from error
        root = Path(record["folder"])
        if reparse(root) or not root.is_dir() or root.resolve() != root:
            raise ProjectError("项目文件夹不可访问。请重新打开可用的项目。", 404)
        from .documents import recover
        recover(self, project_id, root)
        return record, root

    def list(self):
        with self.lock:
            return {"active": self.state["active"], "projects": [
                {"id": key, **value} for key, value in self.state["projects"].items()
            ]}

    def open(self, folder):
        from .archive import folder_path

        root = folder_path(folder, self.data)
        with self.lock:
            for project_id, record in self.state["projects"].items():
                if Path(record["folder"]) == root:
                    return self.activate(project_id)
            from .project_scan import inspect_project
            assessment = inspect_project(root, self._paths(root))
            project_id = uuid4().hex
            self.state["projects"][project_id] = {"folder": str(root), "name": root.name or str(root), "file": None,
                                                  "bibliography": assessment["bibliography"]}
            return self.activate(project_id)

    def target(self, parent, name):
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or "/" in name:
            raise ProjectError("请输入 1 至 80 个字符的项目名称。")
        return local_path(parent, name)

    def copy_from(self, source, name):
        with self.lock:
            parent = self.data / "projects"
            parent.mkdir(exist_ok=True)
            target = self.target(parent, name)
            if target.exists():
                raise ProjectError("项目文件夹已经存在，请更换名称。", 409)
            with TemporaryDirectory(prefix=".import-", dir=parent) as temporary:
                stage = Path(temporary) / "project"
                stage.mkdir()
                self.copy_files(source, stage)
                stage.rename(target)
            return self.open(str(target))

    def rename(self, project_id, name):
        with self.lock:
            record, root = self._record(project_id)
            target = self.target(root.parent, name)
            if name == root.name:
                return self.describe(project_id)
            if target.exists():
                raise ProjectError("已有同名项目文件夹，请更换名称。", 409)
            if self.data.is_relative_to(root):
                raise ProjectError("不能移动工作台数据目录或其上级目录。")
            self.history.capture(project_id, "重命名前", forced=True)
            previous = dict(record)
            root.rename(target)
            try:
                record.update(folder=str(target), name=name)
                self.persist()
            except OSError:
                target.rename(root)
                record.update(previous)
                raise
            return self.describe(project_id)

    def create(self, name, template="paper", bibliography=None, structure="split"):
        from .templates import create_template, template_bibliography, TEMPLATES
        if template not in TEMPLATES:
            raise ProjectError("请选择可用的文档模板。")
        if structure not in {"inline", "split"}:
            raise ProjectError("请选择可用的项目文件结构。")
        default = template_bibliography(template)
        if bibliography is None or bibliography == "template":
            bibliography = default
        if bibliography not in {"biber", "bibtex"} or (
            TEMPLATES[template][1] == "投稿与会议" and bibliography != default
        ):
            raise ProjectError("当前投稿模板请使用模板指定的文献工具。")
        with self.lock:
            parent = self.data / "projects"
            parent.mkdir(exist_ok=True)
            if not name.strip() or len(name) > 80 or "/" in name:
                raise ProjectError("请输入 1 至 80 个字符的项目名称。")
            target = self.target(parent, name)
            try:
                target.mkdir()
            except FileExistsError as error:
                raise ProjectError("项目文件夹已经存在，请打开它或使用其他名称。", 409) from error
            try:
                shutil.copytree(TEMPLATE, target, dirs_exist_ok=True)
                create_template(target, template, bibliography)
                if structure == "inline":
                    from .templates import inline_template
                    inline_template(target)
            except OSError:
                shutil.rmtree(target)
                raise
            project = self.open(str(target))
            self.state["projects"][project["id"]]["bibliography"] = bibliography
            self.state["projects"][project["id"]]["template"] = template
            self.state["projects"][project["id"]]["profile_entry"] = "main.tex"
            self.state["projects"][project["id"]]["structure"] = structure
            self.persist()
            return self.describe(project["id"])

    def activate(self, project_id):
        with self.lock:
            record, _ = self._record(project_id)
            record["last_opened_at"] = datetime.now(timezone.utc).isoformat()
            self.state["active"] = project_id
            self.persist()
            return self.describe(project_id)

    def _paths(self, root):
        count = 0
        for directory, dirs, files in os.walk(root):
            current = Path(directory)
            dirs[:] = sorted(name for name in dirs if name not in INTERNAL and not name.startswith(".")
                             and (current / name).resolve() != self.data and not reparse(current / name))
            for name in sorted(files):
                path = current / name
                if reparse(path) or name.startswith("."):
                    continue
                relative = path.relative_to(root).as_posix()
                local_path(root, relative)
                count += 1
                if count > MAX_PROJECT_FILES:
                    raise ProjectError(f"原型支持最多 {MAX_PROJECT_FILES} 个项目文件。")
                yield path, relative

    def describe(self, project_id):
        from .project_scan import inspect_project

        with self.lock:
            record, root = self._record(project_id)
            paths = list(self._paths(root))
            files = [{"path": rel, "editable": path.suffix.lower() in EDITABLE,
                      "image": path.suffix.lower() in IMAGES}
                     for path, rel in paths]
            scan = inspect_project(root, paths, record.get("profile_entry"))
            return {"id": project_id, **record, "entry": scan["entry"], "entries": scan["entries"], "files": files,
                    "bibliography": scan["bibliography"]}

    def upload(self, project_id, name, data):
        if not isinstance(name, str) or "/" in name or len(name) > 150:
            raise ProjectError("上传文件名无效。")
        with self.lock:
            _, root = self._record(project_id)
            target = local_path(root, name)
            if target.suffix.lower() not in EDITABLE | IMAGES | {".pdf"}:
                raise ProjectError("支持上传 TeX、Bib、样式、文本、表格、PNG、JPEG 或 PDF。")
            if target.exists():
                raise ProjectError(f"已有同名文件 {name}，请更名后上传。", 409)
            if target.suffix.lower() in EDITABLE:
                if len(data) > MAX_TEXT_BYTES:
                    raise ProjectError("文本文件超过 2 MiB。")
                data.decode("utf-8")
            self.history.before_first_edit(project_id)
            atomic_write(target, data)
            self.history.changed(project_id)
            return self.describe(project_id)

    def change_file(self, project_id, operation, relative, replacement=None):
        from .project_scan import COMMAND

        with self.lock:
            record, root = self._record(project_id)
            path = local_path(root, relative)
            if path.suffix.lower() not in EDITABLE | IMAGES | {".pdf", ".bst"} or relative.startswith("attachments/"):
                raise ProjectError("请选择源文件或项目资源。")
            destination = local_path(root, replacement) if operation == "rename" else path
            if operation not in {"create", "rename", "delete"}:
                raise ProjectError("未知的项目文件操作。")
            if operation in {"rename", "create"} and (not destination.parent.is_dir() or
                any(sibling.name.casefold() == destination.name.casefold() for sibling in destination.parent.iterdir())):
                raise ProjectError("目标目录不存在或包含同名文件。", 409)
            if operation == "create" and path.suffix.lower() not in EDITABLE:
                raise ProjectError("新建文件须使用受支持的文本扩展名。")
            if operation != "create" and not path.is_file():
                raise ProjectError("项目文件已不存在。", 404)
            if operation == "rename" and (destination.suffix.lower() != path.suffix.lower() or replacement.startswith("attachments/")):
                raise ProjectError("请保留扩展名，且目标须位于项目源文件目录。")
            if operation != "create":
                for source, name in self._paths(root):
                    if source == path or source.suffix.lower() not in {".tex", ".cls", ".sty"} or name.startswith("attachments/"):
                        continue
                    if source.stat().st_size > MAX_TEXT_BYTES:
                        raise ProjectError("有源文件超出可检查范围，暂不能改名或删除。", 409)
                    text = source.read_text(encoding="utf-8-sig", errors="replace")
                    for match in COMMAND.finditer(text):
                        if match[1] in {None, "documentclass"} and path.suffix.lower() != ".cls":
                            continue
                        if not match[1]:
                            continue
                        names = {path.name.casefold(), path.stem.casefold()}
                        values = re.split(r"\s*,\s*", match[3].strip())
                        dynamic = match[1] in {"input", "include", "includegraphics", "bibliography", "addbibresource"} and any(
                            character in match[3] for character in "\\#$"
                        )
                        if dynamic or any(PurePosixPath(value).name.casefold() in names for value in values):
                            raise ProjectError(f"{name} 可能引用该文件。请先调整引用，再改名或删除。", 409)
            self.history.capture(project_id, {"create": "新建文件前", "rename": "文件改名前", "delete": "删除文件前"}[operation],
                                 forced=True)
            if operation == "create":
                with path.open("xb"):
                    pass
            elif operation == "rename":
                path.rename(destination)
            else:
                path.unlink()
            fields = [field for field in ("file", "profile_entry") if record.get(field) == relative]
            if fields and operation != "create":
                for field in fields:
                    record[field] = replacement if operation == "rename" else None
                self.persist()
            self.history.changed(project_id)
            return self.describe(project_id)

    def _read(self, root, relative):
        target = local_path(root, relative)
        if target.suffix.lower() not in EDITABLE or not target.is_file():
            raise ProjectError("只支持打开项目内已有的文本源文件。", 404)
        with target.open("rb") as file:
            data = file.read(MAX_TEXT_BYTES + 1)
        if len(data) > MAX_TEXT_BYTES:
            raise ProjectError("文本文件超过 2 MiB。")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ProjectError("原型支持 UTF-8 文件。请先在本地编辑器另存为 UTF-8。") from error
        return target, text, hashlib.sha256(data).hexdigest()

    def read(self, project_id, relative):
        with self.lock:
            record, root = self._record(project_id)
            _, text, revision = self._read(root, relative)
            if relative != record["file"]:
                record["file"] = relative
                self.persist()
            return {"path": relative, "text": text.removeprefix("\ufeff"), "revision": revision}

    def write_assets(self, root, assets):
        created = []
        try:
            for relative, content in assets:
                image = local_path(root, relative)
                image.parent.mkdir(exist_ok=True)
                if image.exists():
                    if image.stat().st_size != len(content) or image.read_bytes() != content:
                        raise ProjectError("项目中有不同内容的同名图片。", 409)
                else:
                    atomic_write(image, content)
                    created.append(image)
        except (OSError, ProjectError):
            for image in created:
                image.unlink(missing_ok=True)
            raise
        return created

    def save(self, project_id, relative, text, revision, assets=()):
        with self.lock:
            _, root = self._record(project_id)
            target, original, latest = self._read(root, relative)
            if revision != latest:
                raise ProjectError("磁盘文件已有新版本。请先复制当前编辑内容，再重新打开文件。", 409)
            from .documents import encode_edit, normalized
            text = normalized(text)
            data = encode_edit(original, text)
            if len(data) > MAX_TEXT_BYTES:
                raise ProjectError("文本文件超过 2 MiB。")
            if data == original.encode("utf-8") and not assets:
                return {"path": relative, "text": text, "revision": latest}
            self.history.before_first_edit(project_id)
            created = self.write_assets(root, assets)
            try:
                atomic_write(target, data)
            except OSError:
                for image in created:
                    image.unlink(missing_ok=True)
                raise
            self.history.changed(project_id)
            return {"path": relative, "text": text, "revision": hashlib.sha256(data).hexdigest()}

    def insert(self, project_id, relative, revision, start, end, snippet, assets=()):
        with self.lock:
            _, root = self._record(project_id)
            _, current, latest = self._read(root, relative)
            from .documents import normalized
            current = normalized(current)
            if latest != revision:
                raise ProjectError("文件版本已变动，请重新预览并插入。", 409)
            if not (type(start) is int and type(end) is int and 0 <= start <= end <= len(current)):
                raise ProjectError("插入位置已失效。")
            return self.save(project_id, relative, current[:start] + snippet + current[end:], revision, assets)

    def snapshot(self, project_id, destination, entry):
        with self.lock:
            _, root = self._record(project_id)
            source = local_path(root, entry)
            if not source.is_file() or source.suffix.lower() != ".tex":
                raise ProjectError("请选择要编译的 TeX 入口。")
            return self.copy_files(root, destination)

    def copy_files(self, root, destination):
        size = 0
        fingerprint = hashlib.sha256()
        bibliography = hashlib.sha256()
        for path, relative in self._paths(root):
            with path.open("rb") as stream:
                data = stream.read(MAX_PROJECT_BYTES - size + 1)
            size += len(data)
            if size > MAX_PROJECT_BYTES:
                raise ProjectError("项目文件总量超过 96 MiB。")
            if destination is not None:
                target = destination.joinpath(*PurePosixPath(relative).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            record = relative.encode("utf-8") + b"\0" + hashlib.sha256(data).digest()
            fingerprint.update(record)
            if path.suffix.lower() in {".bib", ".bst"}:
                bibliography.update(record)
        return fingerprint.hexdigest(), bibliography.hexdigest()
