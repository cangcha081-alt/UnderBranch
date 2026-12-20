"""Editable source layouts and recoverable multi-file saves."""

from difflib import SequenceMatcher
import hashlib
import json
from pathlib import PurePosixPath
import re
import shutil
from tempfile import mkdtemp

from .projects import MAX_TEXT_BYTES, ProjectError, atomic_json, atomic_write, local_path

NEWLINE = re.compile(r"\r\n|\r|\n")
INCLUSION = re.compile(
    r"(?P<ignore>(?<!\\)%[^\n]*|\\verb\*?(?P<delimiter>[^a-zA-Z\s]).*?(?P=delimiter)"
    r"|\\begin\{(?P<verbatim>verbatim\*?|lstlisting|minted)\}[\s\S]*?\\end\{(?P=verbatim)\})"
    r"|\\(?P<command>InputIfFileExists|includeonly|include|input)(?![A-Za-z@])"
    r"(?:[ \t]*\{(?P<name>[^{}\n]+)\})?"
    r"|(?P<condition>\\(?:if[A-Za-z@]*|fi|else)(?![A-Za-z@]))|(?P<brace>(?<!\\)[{}])"
)


def normalized(text):
    return NEWLINE.sub("\n", text.removeprefix("\ufeff"))


def encode_edit(original, edited):
    """Keep the BOM and the original delimiters on matching lines."""
    edited = normalized(edited)
    clean = original.removeprefix("\ufeff")
    previous = normalized(clean)
    if edited == previous:
        return original.encode("utf-8")
    old_lines, new_lines = previous.split("\n"), edited.split("\n")
    delimiters = NEWLINE.findall(clean)
    default = delimiters[0] if delimiters else "\n"
    result = [default] * (len(new_lines) - 1)
    prefix = 0
    while prefix < min(len(old_lines), len(new_lines)) and old_lines[prefix] == new_lines[prefix]:
        prefix += 1
    suffix = 0
    while suffix < min(len(old_lines), len(new_lines)) - prefix and old_lines[-1 - suffix] == new_lines[-1 - suffix]:
        suffix += 1

    def copy(a, b, count):
        for offset in range(min(count, len(delimiters) - a, len(result) - b)):
            result[b + offset] = delimiters[a + offset]

    copy(0, 0, prefix)
    a_end, b_end = len(old_lines) - suffix, len(new_lines) - suffix
    copy(a_end, b_end, suffix)
    if (a_end - prefix) * (b_end - prefix) <= 1_000_000:
        match = SequenceMatcher(None, old_lines[prefix:a_end], new_lines[prefix:b_end], autojunk=False)
        for _, a, a_stop, b, b_stop in match.get_opcodes():
            copy(prefix + a, prefix + b, min(a_stop - a, b_stop - b))
    else:
        copy(prefix, prefix, min(a_end, b_end) - prefix)
    bom = "\ufeff" if original.startswith("\ufeff") else ""
    return (bom + "".join(line + eol for line, eol in zip(new_lines, result)) + new_lines[-1]).encode("utf-8")


def utf16(text):
    return len(text.encode("utf-16-le")) // 2


def layout(projects, project_id, entry):
    with projects.lock:
        _, root = projects._record(project_id)
        documents, parts, seen = {}, [], set()
        remaining = 12 * MAX_TEXT_BYTES

        def visit(path, ancestry=()):
            nonlocal remaining
            if path in ancestry:
                raise ProjectError(f"发现循环引用：{path}。请打开原文件。", 422)
            if path in seen:
                raise ProjectError(f"文件 {path} 被多次引用。请打开原文件。", 422)
            if len(ancestry) >= 24 or len(seen) >= 160:
                raise ProjectError("包含层级或文件数量过多。请打开原文件。", 422)
            _, raw, revision = projects._read(root, path)
            source = normalized(raw)
            remaining -= len(raw.encode("utf-8"))
            if remaining < 0:
                raise ProjectError("全文超过 24 MiB。请打开原文件。", 422)
            documents[path] = {"path": path, "text": source, "revision": revision}
            seen.add(path)
            start = 0
            group = conditional = 0

            def part(end, editable=True):
                if end > start or editable and not source:
                    parts.append({"path": path, "from": utf16(source[:start]), "to": utf16(source[:end]),
                                  "editable": editable})

            for hit in INCLUSION.finditer(source):
                if hit["ignore"]:
                    continue
                if hit["brace"]:
                    group = max(0, group + (1 if hit["brace"] == "{" else -1))
                    continue
                if hit["condition"]:
                    if not group:
                        conditional = max(0, conditional + (0 if hit["condition"] == "\\else" else
                                                            -1 if hit["condition"] == "\\fi" else 1))
                    continue
                command, name = hit["command"], hit["name"]
                if command == "InputIfFileExists" and name and re.fullmatch(r"underbranch(?:-[a-z0-9-]+)?-style\.tex", name):
                    continue  # An optional ReadyWrite preference remains a separate file.
                if (group or conditional or command not in {"input", "include"} or not name or not re.fullmatch(r"[-\w .\/]+", name)
                        or re.search(r"\\(?:if[A-Za-z@]*|def|gdef|edef|xdef|newcommand|renewcommand)\b", source[:hit.start()].split("\n")[-1])):
                    raise ProjectError(f"无法安全展开 {path} 中的引用。请打开原文件。", 422)
                filename = name.strip()
                if not PurePosixPath(filename).suffix:
                    filename += ".tex"
                # TeX runs in the project root. Relative-to-includer resolution is left to TeX.
                if not local_path(root, filename).is_file() or not filename.lower().endswith(".tex"):
                    raise ProjectError(f"无法定位引用 {filename}。请打开原文件。", 422)
                part(hit.start())
                start = hit.start()
                end = hit.end()
                if source[end:end + 1] == "\n":
                    end += 1
                part(end, False)
                start = end
                visit(filename, (*ancestry, path))
            part(len(source))

        visit(entry)
        return {"entry": entry, "files": list(documents.values()), "parts": parts}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def recover(projects, project_id, root):
    folder = projects.data / "transactions" / project_id
    if not folder.is_dir():
        return
    for journal in sorted(folder.iterdir()):
        manifest = journal / "manifest.json"
        if not manifest.is_file():
            shutil.rmtree(journal)
            continue
        entries = json.loads(manifest.read_text(encoding="utf-8"))
        if not (journal / "committed").exists():
            rollback = []
            for index, item in enumerate(entries):
                target = local_path(root, item["path"])
                current = digest(target.read_bytes()) if target.is_file() else None
                if current == item["after"]:
                    rollback.append((target, (journal / f"{index}.old").read_bytes()))
                elif current != item["before"]:
                    raise ProjectError(f"保存恢复等待处理，{item['path']} 已被外部修改。原稿保存在事务目录。", 409)
            for target, content in rollback:
                atomic_write(target, content)
        shutil.rmtree(journal)


def save_batch(projects, project_id, changes):
    if not isinstance(changes, list) or not 1 <= len(changes) <= 192:
        raise ProjectError("文件保存批次无效。")
    with projects.lock:
        _, root = projects._record(project_id)
        recover(projects, project_id, root)
        staged, result, seen = [], [], set()
        for item in changes:
            if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("path", "revision", "text")):
                raise ProjectError("文件保存参数无效。")
            path = item["path"]
            if path.casefold() in seen:
                raise ProjectError("批次包含重复文件。")
            seen.add(path.casefold())
            target, raw, revision = projects._read(root, path)
            if revision != item["revision"]:
                raise ProjectError(f"{path} 已被外部修改。当前批次尚未写入，请保留编辑稿。", 409)
            data = encode_edit(raw, item["text"])
            if len(data) > MAX_TEXT_BYTES:
                raise ProjectError(f"{path} 超过 2 MiB。", 413)
            after = digest(data)
            result.append({"path": path, "revision": after, "text": normalized(item["text"])})
            if after != revision:
                staged.append((path, target, raw.encode("utf-8"), revision, data, after))
        if not staged:
            return result
        projects.history.before_first_edit(project_id)
        folder = projects.data / "transactions" / project_id
        folder.mkdir(parents=True, exist_ok=True)
        from pathlib import Path
        journal = Path(mkdtemp(dir=folder, prefix="save-"))
        try:
            for index, (_, _, original, _, data, _) in enumerate(staged):
                atomic_write(journal / f"{index}.old", original)
                atomic_write(journal / f"{index}.new", data)
            atomic_json(journal / "manifest.json", [{"path": path, "before": before, "after": after}
                                                     for path, _, _, before, _, after in staged])
            for index, (path, target, _, before, _, _) in enumerate(staged):
                if digest(target.read_bytes()) != before:
                    raise ProjectError(f"{path} 在保存时被外部修改。", 409)
                atomic_write(target, (journal / f"{index}.new").read_bytes())
            atomic_write(journal / "committed", b"ok")
        except (OSError, ProjectError):
            recover(projects, project_id, root)
            raise
        shutil.rmtree(journal, ignore_errors=True)
        projects.history.changed(project_id)
        return result
