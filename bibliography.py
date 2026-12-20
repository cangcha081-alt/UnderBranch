"""Reviewable migrations from static BibTeX declarations to BibLaTeX."""

import hashlib
import re

from .project_scan import inspect_project
from .projects import ProjectError, atomic_write, local_path

LEGACY = re.compile(r"(?<!\\)%[^\n]*|\\(bibliographystyle|bibliography)\s*\{([^{}]+)\}")
NATBIB = re.compile(r"(?<!\\)%[^\n]*|\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]*\]\s*)?\{natbib\}")
BIBLATEX = re.compile(r"\\(?:usepackage|RequirePackage)(?:\s*\[[^\]]*\])?\s*\{[^{}]*\bbiblatex\b[^{}]*\}")
PUBLISHER = re.compile(r"\\documentclass(?:\s*\[[^\]]*\])?\s*\{(?:IEEEtran|acmart|elsarticle|llncs|revtex4-2|apa7)\}", re.I)


def configure(projects, project_id, entry, backend, approval=None):
    if backend != "biber":
        raise ProjectError("此向导用于迁移 BibTeX 到 Biber。其他文献配置请在源文件中编辑。")
    with projects.lock:
        _, root = projects._record(project_id)
        scan = inspect_project(root, projects._paths(root), entry)
        if scan["entry"] != entry:
            raise ProjectError("请选择合法的文档入口。")
        paths = {entry, *(item["to"] for item in scan["relations"] if item["command"] in {"include", "input"})}
        source = {}
        for name in sorted(paths):
            target = local_path(root, name)
            if target.suffix.lower() != ".tex":
                raise ProjectError("存在需要人工调整的本地类或样式文件。")
            source[name] = target.read_bytes().decode("utf-8")
        if scan["bibliography"] == "biber":
            return {"ready": True, "files": [], "bib": scan["bib"]}
        base = source[entry]
        if PUBLISHER.search(base):
            raise ProjectError("发行方文档类具有专用文献要求，请遵循该模板的文献配置。")
        if any(BIBLATEX.search(text) for text in source.values()):
            raise ProjectError("项目已经声明 BibLaTeX。请在当前导言区检查 backend 和旧 BibTeX 命令的冲突。")
        resources = scan["bib"]
        if scan["missing"] or not resources:
            raise ProjectError("请选择完整的 BibTeX 项目，补齐 .bib 和其他静态依赖后再切换。")
        if any(re.search(r"[^-\w./ ]", name) for name in resources):
            raise ProjectError("文献文件名含需手动确认的 TeX 特殊字符。")
        compatible_cites = any(re.search(r"\\cite[pt]\b|\\(?:usepackage|RequirePackage)(?:\s*\[[^\]]*\])?\s*\{natbib\}", text)
                               for text in source.values())
        options = "backend=biber,style=numeric" + (",natbib=true" if compatible_cites else "")
        hooks = (r"\usepackage[" + options + "]{biblatex}\n" +
                 "\n".join(r"\addbibresource{" + resource + "}" for resource in resources) + "\n")
        updated, events = {}, []
        printed = False
        for name, text in source.items():
            def replace(match):
                nonlocal printed
                if match[1] is None:
                    return match[0]
                if match[1] == "bibliographystyle" or printed:
                    return ""
                printed = True
                return r"\printbibliography"

            edited = LEGACY.sub(replace, text)
            edited = NATBIB.sub(lambda match: match[0] if match[0].startswith("%") else "", edited)
            if re.search(r"\\(?:usepackage|RequirePackage)(?:\s*\[[^\]]*\])?\s*\{[^{}]*\bnatbib\b[^{}]*\}", edited):
                raise ProjectError("检测到联合声明或自定义 natbib 配置，请先拆分并核对引用命令。")
            if name == entry:
                if r"\begin{document}" not in edited:
                    raise ProjectError("找不到正文边界，无法安全插入文献配置。")
                edited = edited.replace(r"\begin{document}", hooks + r"\begin{document}", 1)
            if edited != text:
                updated[name] = edited
                events.append({"path": name, "before": text, "after": edited})
        if not printed:
            raise ProjectError("未找到可安全转换的 BibTeX 文献列表。")
        token = hashlib.sha256(repr((project_id, entry, source, resources)).encode("utf-8")).hexdigest()
        if approval is None:
            return {"token": token, "files": events, "bib": resources,
                    "warnings": ["将改用 BibLaTeX 的数字文献样式。请核对自定义引用命令。"]}
        if token != approval:
            raise ProjectError("项目在预览后已改变，请重新检查修改。", 409)
        projects.history.capture(project_id, "文献配置变更前", forced=True)
        written = []
        try:
            for name, content in updated.items():
                atomic_write(local_path(root, name), content.encode("utf-8"))
                written.append(name)
        except OSError:
            for name in written:
                atomic_write(local_path(root, name), source[name].encode("utf-8"))
            raise
        projects.history.changed(project_id)
        return {"ready": True, "files": events, "bib": resources}
