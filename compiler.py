"""Program selection, bounded TeX subprocesses, and snapshot compilation."""

import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
from tempfile import TemporaryDirectory
import time
from threading import Lock, Thread
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile
from io import BytesIO

from . import runtime
from .runtime import system_path
from .projects import ProjectError, atomic_json, atomic_write


ENGINES = {"xelatex", "pdflatex"}
BIBLIOGRAPHIES = {"none", "bibtex", "biber"}
MAX_LOG = 512 * 1024
MAX_PDF = 32 * 1024 * 1024
TEX_FLAGS = ("-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error",
             "-file-line-error", "-synctex=1")
CREATE_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
RERUN = re.compile(r"Rerun to get|Please rerun LaTeX|Label\(s\) may have changed|No file [^\n]+\.(toc|lof|lot)\.", re.I)
AUX_SUFFIXES = (".aux", ".toc", ".out", ".lof", ".lot", ".bcf", ".bbl")
AUX_LIMIT = 4 * 1024 * 1024


def bibliography_signature(output, stem, backend):
    suffix = ".aux" if backend == "bibtex" else ".bcf"
    path = output / (stem + suffix)
    if not path.is_file() or path.stat().st_size > AUX_LIMIT:
        return None
    content = path.read_bytes()
    if backend == "bibtex":
        if b"\\@input" in content or b"\\bibdata" not in content:
            return None
        return tuple(line for line in content.splitlines()
                     if line.startswith((b"\\citation{", b"\\bibdata{", b"\\bibstyle{")))
    return content


def seed_output(output, stem, archive):
    if archive is None or not archive.is_file():
        return
    try:
        with ZipFile(archive) as files:
            members = {item.filename: item for item in files.infolist()}
            for suffix in AUX_SUFFIXES:
                name = stem + suffix
                if name in members and members[name].file_size <= AUX_LIMIT:
                    (output / name).write_bytes(files.read(name))
    except (BadZipFile, OSError):
        for suffix in AUX_SUFFIXES:
            (output / (stem + suffix)).unlink(missing_ok=True)


def store_seed(output, stem, archive):
    if sum(1 for _ in output.rglob("*.aux")) > 1:
        return  # A single-root seed cannot validate nested include auxiliaries.
    with BytesIO() as data:
        with ZipFile(data, "w", ZIP_DEFLATED) as files:
            for suffix in AUX_SUFFIXES:
                path = output / (stem + suffix)
                if path.is_file() and path.stat().st_size <= AUX_LIMIT:
                    files.write(path, path.name)
        atomic_write(archive, data.getvalue())


def explain(message):
    rules = (
        (r"Undefined control sequence", "遇到未定义的 LaTeX 命令。检查拼写，或加载定义该命令的宏包。"),
        (r"File [\x60'‘].*?[\x27’] not found|Cannot find.*\.bib", "找不到文档类、宏包、文献或资源文件。请检查文件名称、相对路径和编译环境。"),
        (r"(?:fontspec Error|cannot be found|font.*not found)", "字体无法加载。检查选定字体是否在当前编译环境中。"),
        (r"Runaway argument|File ended while scanning|Missing \} inserted|Extra \}", "参数或花括号未正确闭合。检查这一行及前几行。"),
        (r"Missing \$ inserted", "数学模式可能未正确配对。检查 $、数学环境和未转义的特殊字符。"),
        (r"Misplaced \\noalign|Extra alignment tab", "表格对齐有误。检查每行的 &、换行符和列数。"),
        (r"Option clash for package", "同一个宏包以不同选项重复加载。请合并它的配置。"),
        (r"Emergency stop|Fatal error", "编译提前停止。请查看这条错误前的原始日志。"),
    )
    return next((meaning for pattern, meaning in rules if re.search(pattern, message, re.I)),
                "编译器报告错误。请检查所指行及其上下文，并对照原始日志。")


def diagnostics(text, files, failed, source=None):
    if not failed:
        return []
    located = []
    tool = None
    log_lines = text.splitlines()
    for log_line, line in enumerate(log_lines, 1):
        if line.startswith("> "):
            tool = line.split()[1]
            continue
        match = re.match(r"^(.+?):(\d+):\s*(.+)", line)
        detail, path, number = line.strip(), None, None
        if match:
            candidate, sequence, detail = match.groups()
            candidate = candidate.replace("\\", "/").removeprefix("./")
            mapped = [name for name in files if name == candidate or candidate.endswith("/" + name)]
            if mapped:
                path, number = max(mapped, key=len), int(sequence)
        if tool == "bibtex":
            bib = re.search(r"line\s+(\d+)\s+of file\s+(.+?\.bib)\b", line, re.I)
            if bib and (name := bib[2].replace("\\", "/").removeprefix("./")) in files:
                path, number = name, int(bib[1])
        if not path and re.search(r"\bWarning\b", detail) and not re.search(r"\bERROR\b", detail):
            continue
        if not path and not re.search(r"\bERROR\b|\berror:|not found|^! |undefined|退出码|超过|I couldn't open", detail, re.I):
            continue
        related = sorted(name for name in files if name.lower().endswith(".bib") and Path(name).name in line)
        context = []
        if path and source:
            try:
                lines = (source / path).read_text(encoding="utf-8").splitlines()
                context = [{"line": i + 1, "text": lines[i][:300]}
                           for i in range(max(0, number - 3), min(len(lines), number + 2))]
            except (OSError, UnicodeError):
                pass
        located.append({"path": path, "line": number, "detail": detail, "message": explain(detail),
                        "tool": tool, "log_line": log_line, "related": related, "context": context})
    return sorted(located, key=lambda issue: issue["path"] is None)[:15]


class TeXLive:
    def __init__(self, bin_dir=None):
        self.runtime = runtime.Runtime(development=True, tex=bin_dir) if bin_dir else runtime.current
        self.bin = self.runtime.bin
        self.mode = self.runtime.mode

    def program(self, name):
        return self.runtime.program(name)

    def describe(self):
        return self.runtime.describe()

    def missing_packages(self, names):
        if not names:
            return []
        program = self.program("kpsewhich")
        if not program:
            return None
        names = names[:160]
        try:
            with TemporaryDirectory() as directory:
                root = Path(directory)
                result = subprocess.run([str(program), *names], cwd=root, env=self.environment(root, root),
                                        capture_output=True, timeout=8, creationflags=CREATE_FLAGS)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode not in {0, 1}:
            return None
        available = {Path(item).name.casefold() for item in result.stdout.decode("utf-8", errors="replace").splitlines()}
        return [name for name in names if name.casefold() not in available]

    def environment(self, scratch, snapshot):
        return self.runtime.environment(scratch, snapshot)

    def check(self, engine, bibliography):
        if engine not in ENGINES or bibliography not in BIBLIOGRAPHIES:
            raise ProjectError("请选择有效的引擎和参考文献后端。")
        for name in (engine, bibliography):
            if name != "none" and not self.program(name):
                raise ProjectError(f"所选编译环境中缺少 {name}。请检查编译环境与运行目录。")

    @staticmethod
    def _kill(process):
        if os.name == "nt":
            taskkill = Path(system_path()[0]) / "taskkill.exe"
            try:
                subprocess.run([str(taskkill), "/T", "/F", "/PID", str(process.pid)], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=5, creationflags=CREATE_FLAGS)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if process.poll() is None:
            process.kill()

    def run(self, name, args, cwd, environment, log, deadline):
        executable = self.program(name)
        if not executable:
            raise ProjectError(f"编译工具不可用：{name}。")
        with self.runtime.command(executable, environment) as (tool, env):
            self._execute(name, args, cwd, env, log, deadline, tool)

    def _execute(self, name, args, cwd, environment, log, deadline, executable):
        command = [str(executable), *args]
        log.extend(("\n> " + " ".join([name, *args]) + "\n").encode("utf-8"))
        if time.monotonic() >= deadline:
            raise RuntimeError("编译超过 90 秒。")
        process = subprocess.Popen(command, cwd=cwd, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=CREATE_FLAGS)
        limited = False

        def collect():
            nonlocal limited
            with process.stdout as output:
                while chunk := output.read1(16384):
                    remaining = MAX_LOG - len(log)
                    log.extend(chunk[:max(0, remaining)])
                    if len(chunk) > remaining:
                        limited = True
                        return

        reader = Thread(target=collect, daemon=True)
        reader.start()
        while reader.is_alive() and not limited and time.monotonic() < deadline:
            reader.join(0.05)
        if limited or time.monotonic() >= deadline:
            self._kill(process)
            reader.join(3)
            process.wait(timeout=5)
            raise RuntimeError("编译日志超过 512 KiB。" if limited else "编译超过 90 秒。")
        try:
            code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as error:
            self._kill(process)
            process.wait(timeout=5)
            raise RuntimeError("编译超过 90 秒。") from error
        if code:
            raise RuntimeError(f"{name} 返回退出码 {code}。")

    def compile(self, entry, engine, bibliography, snapshot, scratch, log, seed=None, same_references=False):
        deadline = time.monotonic() + 90
        source_directories = [path.relative_to(snapshot) for path in snapshot.rglob("*") if path.is_dir()]
        output = snapshot / ".underbranch-output"
        output.mkdir()
        for directory in source_directories:
            (output / directory).mkdir(parents=True, exist_ok=True)
        environment = self.environment(scratch, snapshot)
        args = [*TEX_FLAGS, "-output-directory=.underbranch-output", "./" + entry]
        stem = PurePosixPath(entry).stem
        seed_output(output, stem, seed)
        previous = bibliography_signature(output, stem, bibliography) if bibliography != "none" else None
        bbl = output / (stem + ".bbl")
        passes = 1
        offset = len(log)
        self.run(engine, args, snapshot, environment, log, deadline)
        if bibliography != "none":
            if same_references and previous and bbl.is_file() and bbl.stat().st_size and previous == bibliography_signature(output, stem, bibliography):
                log.extend("\n参考文献的引用、配置和数据一致，已复用文献中间文件。\n".encode("utf-8"))
            else:
                if bibliography == "biber":
                    # PAR on Windows can misdecode Chinese absolute cache paths.
                    with TemporaryDirectory(prefix="ub-par-") as folder:
                        env = dict(environment, BIBINPUTS=".." + os.pathsep)
                        env.update({k: folder for k in ("TEMP", "TMP", "TMPDIR", "PAR_GLOBAL_TMPDIR")})
                        self.run(bibliography, [stem], output, env, log, deadline)
                else:
                    self.run(bibliography, [stem], output, environment, log, deadline)
                offset = len(log)
                self.run(engine, args, snapshot, environment, log, deadline)
                passes += 1
        rerun = RERUN.search(log[offset:].decode("utf-8", errors="replace"))
        if rerun:
            self.run(engine, args, snapshot, environment, log, deadline)
            passes += 1
        pdf = output / f"{stem}.pdf"
        if not pdf.is_file() or pdf.stat().st_size > MAX_PDF:
            raise RuntimeError("未生成 PDF，或 PDF 超过 32 MiB。")
        sync = output / f"{stem}.synctex.gz"
        return pdf, sync, passes


class Builds:
    def __init__(self, projects, adapter):
        self.projects = projects
        self.adapter = adapter
        self.lock = Lock()
        self.root = projects.data / "builds"
        self.root.mkdir(exist_ok=True)
        self.running = None
        self.states = {}

    def _previous(self, project_id):
        folder = self.root / project_id
        manifest = folder / "latest.json"
        if manifest.is_file():
            info = json.loads(manifest.read_text(encoding="utf-8"))
            artifact = info.get("artifact")
            if artifact is None or (re.fullmatch(r"[0-9a-f]{32}", artifact) and (folder / (artifact + ".pdf")).is_file()):
                return info
        return {"state": "idle", "artifact": None, "log": "", "seconds": 0}

    def status(self, project_id):
        with self.projects.lock:
            self.projects._record(project_id)
        with self.lock:
            state = dict(self.states.get(project_id) or self._previous(project_id))
        artifact = state.get("artifact")
        state["sync_available"] = bool(state["state"] == "succeeded" and artifact and state.get("compiled_key")
                                       and (self.root / project_id / (artifact + ".synctex.gz")).is_file()
                                       and self.adapter.program("synctex"))
        return state

    def start(self, project_id, entry, engine, bibliography, force=False):
        files = {item["path"] for item in self.projects.describe(project_id)["files"]}
        self.adapter.check(engine, bibliography)
        with self.lock:
            if self.running is not None:
                raise ProjectError("已有编译任务正在运行。", 409)
            self.running = project_id
            previous = self._previous(project_id)
            state = {"state": "running", "artifact": previous["artifact"], "log": "", "seconds": 0}
            self.states[project_id] = state
            Thread(target=self._compile, args=(project_id, entry, engine, bibliography, previous, force, files), daemon=True).start()
            return state

    def _compile(self, project_id, entry, engine, bibliography, previous, force, files):
        started = time.monotonic()
        identifier = uuid4().hex
        directory = self.root / project_id
        log = bytearray()
        artifact = previous["artifact"]
        artifact_entry = previous.get("artifact_entry", previous.get("entry"))
        compiled_key = previous.get("compiled_key")
        compiled_bibliography = previous.get("compiled_bibliography")
        artifact_snapshot = previous.get("artifact_snapshot")
        reused = False
        passes = 0
        issues = []
        state = "failed"
        try:
            directory.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="compile-", dir=self.root) as temp:
                snapshot = Path(temp) / "source"
                scratch = Path(temp) / "temp"
                scratch.mkdir()
                digest, references = self.projects.snapshot(project_id, snapshot, entry)
                identity = self.adapter.runtime.fingerprint()
                key = [digest, entry, engine, bibliography, identity]
                reused = bool(identity) and not force and artifact and key == compiled_key and (directory / (artifact + ".synctex.gz")).is_file()
                if reused:
                    log.extend("源文件与编译设置一致，已复用上次成功的 PDF。".encode("utf-8"))
                else:
                    seed = directory / (artifact + ".aux.zip") if identity and not force and artifact and compiled_key and key[1:] == compiled_key[1:] else None
                    try:
                        pdf, sync, passes = self.adapter.compile(entry, engine, bibliography, snapshot, scratch, log,
                                                                seed, references == compiled_bibliography)
                    except (OSError, RuntimeError, ProjectError, subprocess.SubprocessError):
                        issues = diagnostics(log.decode("utf-8", errors="replace"), files, True, snapshot)
                        raise
                    atomic_write(directory / (identifier + ".pdf"), pdf.read_bytes())
                    if sync.is_file() and sync.stat().st_size < 8 * 1024 * 1024:
                        atomic_write(directory / (identifier + ".synctex.gz"), sync.read_bytes())
                    try:
                        store_seed(pdf.parent, pdf.stem, directory / (identifier + ".aux.zip"))
                    except OSError:
                        pass
                    artifact, artifact_entry, compiled_key, compiled_bibliography = identifier, entry, key, references
                    artifact_snapshot = snapshot.as_posix()
            state = "succeeded"
        except (OSError, RuntimeError, ProjectError, subprocess.SubprocessError) as error:
            log.extend(("\n" + str(error)).encode("utf-8"))
        raw = log.decode("utf-8", errors="replace")
        result = {"state": state, "artifact": artifact, "log": raw, "passes": passes, "reused": bool(reused),
                  "seconds": round(time.monotonic() - started, 2), "entry": entry, "engine": engine,
                  "artifact_entry": artifact_entry, "compiled_key": compiled_key, "artifact_snapshot": artifact_snapshot,
                  "compiled_bibliography": compiled_bibliography,
                  "diagnostics": issues or diagnostics(raw, files, state == "failed")}
        try:
            atomic_json(directory / "latest.json", result)
        except OSError as error:
            result["state"] = "failed"
            result["artifact"] = previous["artifact"]
            for field in ("artifact_entry", "compiled_key", "artifact_snapshot", "compiled_bibliography"):
                result[field] = previous.get(field)
            result["log"] += "\n" + str(error)
        with self.lock:
            self.states[project_id] = result
            self.running = None

    def pdf(self, project_id, artifact):
        state = self.status(project_id)
        if not state["artifact"] or artifact != state["artifact"]:
            raise ProjectError("当前项目没有此版本的预览。", 404)
        return (self.root / project_id / (artifact + ".pdf")).read_bytes()
