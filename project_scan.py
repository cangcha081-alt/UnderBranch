"""Inspect static TeX declarations and identify usable entry files."""

from pathlib import PurePosixPath
import re

from .projects import IMAGES, MAX_TEXT_BYTES

COMMAND = re.compile(
    r"(?<!\\)%[^\r\n]*|\\(documentclass|input|include|usepackage|RequirePackage|"
    r"bibliography|bibliographystyle|addbibresource|includegraphics)\s*(?:\[([^\]]*)\]\s*)?\{([^{}]+)\}"
)


def inspect_project(root, paths, preferred=None):
    files = {relative: path for path, relative in paths}
    paths = set(files)
    declarations, non_utf8 = {}, set()
    budget = 12 * MAX_TEXT_BYTES
    for relative, path in files.items():
        if path.suffix.lower() not in {".tex", ".sty", ".cls"} or relative.startswith("attachments/"):
            continue
        if path.stat().st_size > min(MAX_TEXT_BYTES, budget):
            continue
        data = path.read_bytes()
        budget -= len(data)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            non_utf8.add(relative)
            text = data.decode("utf-8", errors="replace")
        declarations[relative] = [(match[1], match[2] or "", match[3].strip())
                                  for match in COMMAND.finditer(text) if match[1]]
    candidates = sorted((name for name, commands in declarations.items() if name.lower().endswith(".tex")
                         and any(cmd == "documentclass" for cmd, _, _ in commands)),
                        key=lambda name: (name.casefold() != "main.tex", name.count("/"), name.casefold()))
    entry = preferred if preferred in candidates else next(iter(candidates), None)
    edges, libraries, required, missing, dynamic, visited = [], set(), set(), set(), set(), set()
    engines = {"xelatex", "pdflatex"}
    backend = "none"
    database_commands = {"bibliography", "addbibresource"}

    def visit(relative):
        nonlocal backend
        if relative in visited:
            return
        visited.add(relative)
        for cmd, options, values in declarations.get(relative, ()):
            for value in map(str.strip, values.split(",") if cmd in {"usepackage", "RequirePackage", "bibliography"} else [values]):
                if not value:
                    continue
                if any(char in value for char in "\\#$") or value.startswith("-"):
                    dynamic.add(value)
                    continue
                if cmd in {"documentclass", "usepackage", "RequirePackage", "bibliographystyle"}:
                    suffix = ".cls" if cmd == "documentclass" else ".bst" if cmd == "bibliographystyle" else ".sty"
                    target = value + suffix
                    if target in paths:
                        visit(target)
                    else:
                        required.add(target)
                    if value in {"biblatex", "apa7"}:
                        backend = "bibtex" if "backend=bibtex" in options.replace(" ", "") else "biber"
                    if value.startswith("ctex") or value in {"fontspec", "xeCJK"}:
                        engines.discard("pdflatex")
                    continue
                suffixes = (".bib",) if cmd in database_commands else (".tex",) if cmd in {"input", "include"} else (".pdf", ".png", ".jpg", ".jpeg", ".eps")
                options_for_path = [value] if PurePosixPath(value).suffix else [value + suffix for suffix in suffixes]
                directory = PurePosixPath(relative).parent
                targets = options_for_path + [(directory / name).as_posix() for name in options_for_path]
                target = next((name for name in targets if name in paths), None)
                if target:
                    edges.append({"from": relative, "to": target, "command": cmd})
                    if cmd in {"input", "include"}:
                        visit(target)
                    if cmd in database_commands:
                        libraries.add(target)
                else:
                    missing.add(value)
                if cmd == "bibliography" and backend == "none":
                    backend = "bibtex"
                if cmd == "addbibresource" and backend == "none":
                    backend = "biber"

    if entry:
        visit(entry)
    return {"entry": entry, "entries": candidates, "relations": edges, "bib": sorted(libraries),
            "resources": [rel for rel, path in files.items() if path.suffix.lower() in IMAGES | {".pdf", ".eps", ".svg"}],
            "required": sorted(required), "missing": sorted(missing), "dynamic": sorted(dynamic),
            "non_utf8": sorted(non_utf8 & visited), "bibliography": backend, "engines": sorted(engines)}
