"""SmartDrop previews scoped to a project, source revision and import position."""

import base64
import binascii
from collections import OrderedDict
from hashlib import sha256
import json
from pathlib import PurePosixPath
import re
import shutil
from threading import Lock
from time import monotonic
from uuid import uuid4

from .projects import ProjectError, local_path, atomic_write, atomic_json, IMAGES
from .smartdrop import Preview, image_preview, preview


USEPACKAGE = re.compile(r"\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]*\]\s*)?\{([-\w, ]+)\}")
INCLUDE = re.compile(r"\\(?:input|include)\s*\{([-\w/.]+)\}")
MAX_IMAGE = 5 * 1024 * 1024
AUTO_FIGURE_LABEL = re.compile(rb"\\label\{fig:[0-9a-f]{12}-[0-9a-f]{12}\}")
EXTENSIONS = {"markdown": ".md", "text": ".txt", "latex": ".tex", "csv": ".csv", "tsv": ".tsv",
              "html": ".html", "docx": ".docx", "xlsx": ".xlsx", "math": ".tex"}


def decoded(value, maximum):
    if not isinstance(value, str) or len(value) > maximum * 4 // 3 + 8:
        raise ProjectError("文件大小超出限制。")
    try:
        data = base64.b64decode(value, validate=True)
    except binascii.Error as error:
        raise ProjectError("文件编码无效。") from error
    if len(data) > maximum:
        raise ProjectError("文件大小超出限制。")
    return data


class Imports:
    def __init__(self, projects):
        self.projects = projects
        self.lock = Lock()
        self.previews = OrderedDict()

    def packages(self, project_id, entry):
        with self.projects.lock:
            _, root = self.projects._record(project_id)
            pending = [entry] if isinstance(entry, str) and entry else []
            visits, packages = set(), set()
            while pending and len(visits) < 32:
                relative = pending.pop()
                if relative in visits:
                    continue
                visits.add(relative)
                path = local_path(root, relative)
                if not path.is_file() or path.suffix.lower() not in {".tex", ".sty", ".cls"}:
                    continue
                with path.open("rb") as stream:
                    source = stream.read(256_000).decode("utf-8", errors="replace")
                source = re.sub(r"(?<!\\)%[^\n]*", "", source)
                for found in USEPACKAGE.findall(source):
                    packages.update(item.strip() for item in found.split(","))
                pending.extend(item if "." in item.rsplit("/", 1)[-1] else item + ".tex"
                               for item in INCLUDE.findall(source))
            return packages

    def prepare(self, project_id, payload):
        relative = payload.get("path")
        revision = payload.get("revision")
        entry = payload.get("entry")
        source = self.projects.read(project_id, relative)
        if source["revision"] != revision:
            raise ProjectError("文件发生变化，请保存后重新预览。", 409)
        start, end = payload.get("start"), payload.get("end")
        normalized = source["text"].replace("\r\n", "\n").replace("\r", "\n")
        if not (type(start) is int and type(end) is int and 0 <= start <= end <= len(normalized)):
            raise ProjectError("请选择源文件中的插入位置。")
        kind = payload.get("kind")
        assets = []
        table_options = payload.get("table", {})
        if not isinstance(table_options, dict):
            raise ProjectError("表格选项无效。")
        if kind == "image":
            images = payload.get("images") or [{"content": payload.get("content"), "caption": payload.get("caption", ""),
                                               "name": payload.get("name"), "label": payload.get("label", "")}]
            if not isinstance(images, list) or not 1 <= len(images) <= 12 or not all(isinstance(item, dict) for item in images):
                raise ProjectError("一批最多选择 12 张图片。")
            width = payload.get("width", 80)
            parts, blocks, labels, total = [], [], set(), 0
            for item in images:
                data = decoded(item.get("content"), MAX_IMAGE)
                caption, label = item.get("caption", ""), item.get("label", "")
                total += len(data)
                if total > 12 * 1024 * 1024 or not isinstance(caption, str) or len(caption) > 180 or type(width) is not int:
                    raise ProjectError("图片大小或配置超出限制。")
                if isinstance(label, str) and label and label in labels:
                    raise ProjectError("同一批图片不能使用重复标签。")
                if isinstance(label, str) and label:
                    labels.add(label)
                piece = image_preview(data, caption=caption, width_percent=width, label=label,
                                      align=payload.get("align", "center"), placement=payload.get("placement", "htbp"))
                parts.append(piece.latex)
                blocks.append({"tag": "image", "text": caption, "asset": len(assets)})
                filename = item.get("name") or "导入图片" + piece.asset.suffix
                if not isinstance(filename, str):
                    raise ProjectError("图片文件名格式有误。")
                assets.append((piece.asset.as_posix(), data, filename, piece.latex))
            result = Preview("\n".join(parts), ("graphicx",), blocks=tuple(blocks))
            original, extension = assets[0][1], PurePosixPath(assets[0][0]).suffix
        elif kind in {"docx", "xlsx", "html"}:
            from .office import MAX_OFFICE, docx_preview, xlsx_preview
            if kind == "html":
                from .richtext import convert_html
                content = payload.get("content")
                if not isinstance(content, str):
                    raise ProjectError("请提供有效富文本。")
                result, media = convert_html(content, table_options)
                original = content.encode("utf-8")
            else:
                original = decoded(payload.get("content"), MAX_OFFICE)
                if kind == "docx":
                    result, media = docx_preview(original, table_options)
                else:
                    result = xlsx_preview(original, payload.get("sheet"), payload.get("region", ""), table_options)
                    media = []
            assets = [(path, content, name or PurePosixPath(path).name,
                       image_preview(content, caption=name[:180]).latex) for path, content, name in media]
            extension = EXTENSIONS[kind]
        else:
            content = payload.get("content")
            if not isinstance(content, str):
                raise ProjectError("请输入待转换文本。")
            result = preview(content, kind, table_options, payload.get("math", "inline"))
            original = (decoded(payload["original"], 1024 * 1024)
                        if payload.get("original") else content.encode("utf-8"))
            extension = EXTENSIONS[kind]
        existing = self.packages(project_id, entry)
        missing = sorted(set(result.packages) - existing)
        token = uuid4().hex
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            name = ("剪贴板图片" if kind == "image" else "导入片段") + extension
        name = PurePosixPath(name.replace("\\", "/")).name[:150]
        # A preview is small-lived and bound to the exact selection and disk revision.
        with self.lock:
            while len(self.previews) >= 8:
                self.previews.popitem(last=False)
            self.previews[token] = (monotonic(), project_id, relative, revision,
                                    start, end, result.latex, assets, kind, original, extension, name)
        return {"token": token, "latex": result.latex, "packages": result.packages,
                "missing": missing, "warnings": result.warnings, "asset": assets[0][0] if assets else None,
                "blocks": result.blocks,
                "images": [{"content": base64.b64encode(content).decode("ascii"), "extension": PurePosixPath(path).suffix}
                           for path, content, _, _ in assets]}

    def apply(self, project_id, token, insert=True):
        if not isinstance(token, str):
            raise ProjectError("预览无效。")
        with self.lock:
            record = self.previews.get(token)
            if not record or record[1] != project_id or monotonic() - record[0] > 600:
                raise ProjectError("预览已过期，请重新生成。", 409)
            _, _, path, revision, start, end, latex, assets, kind, original, extension, name = record
            with self.projects.lock:
                _, root = self.projects._record(project_id)
                self.projects.history.before_first_edit(project_id)
                folders = []
                def store(title, media_kind, suffix, content, fragment):
                    encoded = fragment.encode("utf-8")
                    fingerprint = AUTO_FIGURE_LABEL.sub(b"", encoded)
                    identity = json.dumps([title[:150], media_kind, suffix]).encode("utf-8")
                    identifier = sha256(identity + b"\0" + sha256(content).digest() + fingerprint).hexdigest()[:32]
                    folder = local_path(root, f"attachments/{identifier}")
                    if folder.is_dir():
                        manifest = local_path(root, f"attachments/{identifier}/item.json")
                        original = local_path(root, f"attachments/{identifier}/original{suffix}")
                        latex_file = local_path(root, f"attachments/{identifier}/fragment.tex")
                        if manifest.is_file() and original.is_file() and latex_file.is_file() and (
                            original.stat().st_size == len(content) and latex_file.stat().st_size == len(encoded)
                            and original.read_bytes() == content
                            and AUTO_FIGURE_LABEL.sub(b"", latex_file.read_bytes()) == fingerprint
                        ):
                            return identifier
                        # Preserve any existing user-modified attachment.
                        identifier = uuid4().hex
                        folder = local_path(root, f"attachments/{identifier}")
                    folder.parent.mkdir(exist_ok=True)
                    folder.mkdir()
                    folders.append(folder)
                    atomic_write(folder / ("original" + suffix), content)
                    atomic_write(folder / "fragment.tex", encoded)
                    atomic_json(folder / "item.json", {"name": title[:150], "kind": media_kind, "extension": suffix})
                    return identifier

                try:
                    primary = store(name, kind, extension, original, latex) if kind != "image" else None
                    for asset_path, data, title, fragment in assets:
                        identifier = store(title, "image", PurePosixPath(asset_path).suffix, data, fragment)
                        primary = primary or identifier
                    files = [(asset_path, data) for asset_path, data, _, _ in assets]
                    if insert:
                        saved = self.projects.insert(project_id, path, revision, start, end, latex, files)
                    else:
                        self.projects.write_assets(root, files)
                        self.projects.history.changed(project_id)
                        saved = {}
                except Exception:
                    for folder in folders:
                        shutil.rmtree(folder)
                    raise
            del self.previews[token]
            saved.update(cursor=start + len(latex), attachment=f"attachments/{primary}", latex=latex,
                         start=start, end=end)
            return saved

    def attachments(self, project_id, relative=None):
        with self.projects.lock:
            _, root = self.projects._record(project_id)
            container = local_path(root, "attachments")
            if relative is None:
                return [self._attachment(root, f"attachments/{path.name}", False)
                        for path in sorted(container.iterdir()) if container.is_dir()
                        and re.fullmatch(r"[0-9a-f]{32}", path.name)
                        and (path / "item.json").is_file()] if container.is_dir() else []
            return self._attachment(root, relative, True)

    @staticmethod
    def _attachment(root, relative, full):
        if re.fullmatch(r"attachments/[0-9a-f]{32}", relative):
            local_path(root, relative)
            try:
                item = json.loads(local_path(root, relative + "/item.json").read_text(encoding="utf-8"))
                item["path"] = relative
                if full:
                    if item["extension"] not in set(EXTENSIONS.values()) | IMAGES:
                        raise ProjectError("附件格式未知。")
                    source = local_path(root, relative + "/original" + item["extension"])
                    if source.stat().st_size > 12 * 1024 * 1024:
                        raise ProjectError("附件超过 12 MiB。")
                    content = source.read_bytes()
                    item["content"] = base64.b64encode(content).decode("ascii")
                    item["latex"] = local_path(root, relative + "/fragment.tex").read_text(encoding="utf-8")
                return item
            except FileNotFoundError as error:
                raise ProjectError("附件已被移动。", 404) from error
        path = local_path(root, relative)
        if not path.is_file() or path.suffix.lower() not in IMAGES or path.stat().st_size > MAX_IMAGE:
            raise ProjectError("图片不存在或超过 5 MiB。", 404)
        data = path.read_bytes()
        result = image_preview(data, caption="")
        return {"path": relative, "name": path.name, "kind": "image", "extension": path.suffix.lower(),
                "content": base64.b64encode(data).decode("ascii"),
                "latex": result.latex, "asset": result.asset.as_posix()}

    def reuse(self, project_id, payload):
        relative = payload.get("attachment")
        if not isinstance(relative, str):
            raise ProjectError("请选择附件。")
        item = self.attachments(project_id, relative)
        latex = item["latex"]
        if item["kind"] == "image":
            latex = re.sub(r"\\label\{fig:[^}]+\}", lambda _: "\\label{fig:" + uuid4().hex[:20] + "}", latex)
        start, end = payload.get("start"), payload.get("end")
        assets = [(item["asset"], decoded(item["content"], MAX_IMAGE))] if item.get("asset") else []
        saved = self.projects.insert(project_id, payload.get("path"), payload.get("revision"), start, end, latex, assets)
        return {**saved, "start": start, "end": end, "latex": latex, "cursor": start + len(latex)}
