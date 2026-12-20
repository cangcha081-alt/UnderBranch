"""Runtime policy for the single-process workbench. Never discover tools through PATH."""
import hashlib
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock

from .projects import APP_ROOT, ProjectError, reparse

TEX = ("xelatex", "pdflatex", "bibtex", "biber", "synctex", "kpsewhich")
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
FONT_CACHE = re.compile(r"texmf-var/fonts/cache/[0-9a-f]{32}-x64\.cache-\d+")


def system_path():
    root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    return [str(root / "System32"), str(root)] if os.name == "nt" else ["/usr/bin", "/bin"]


def inventory(root, prefix=""):
    """Use directory enumeration rather than opening 27k files for every keystroke."""
    with os.scandir(root) as entries:
        for entry in entries:
            name = prefix + entry.name
            info = entry.stat(follow_symlinks=False)
            if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ProjectError(f"运行目录包含链接或重解析点：{name}")
            if entry.is_dir():
                yield from inventory(entry.path, name + "/")
            else:
                yield name, info.st_size, info.st_mtime_ns


class Runtime:
    def __init__(self, root=APP_ROOT, *, development=False, tex=None, pandoc=None):
        self.root = Path(root).resolve()
        self.base = self.root / "runtime"
        self.portable = not development
        self.mode = "Portable" if self.portable else "Development"
        self.tree = self.base / "texlive"
        self.bin = self.tree / "bin/windows" if self.portable else (Path(tex).resolve() if tex else None)
        self.pandoc = self.base / "pandoc/pandoc.exe" if self.portable else (Path(pandoc).resolve() if pandoc else None)
        self.python = self.base / "python/python.exe" if self.portable else Path(sys.executable)
        self.lock = Lock()
        self._alias_lock = Lock()
        self._alias_dir = None

    def program(self, name):
        if name == "python":
            path = self.python
        elif name == "pandoc":
            path = self.pandoc
        elif self.bin and name in (*TEX, "pdftotext", "pdffonts", "xdvipdfmx", "fc-list"):
            path = self.bin / (name + (".exe" if os.name == "nt" else ""))
        else:
            return None
        if path and path.is_file() and (not self.portable or (path.resolve() == path and not reparse(path))):
            return path
        return None

    def check_python(self):
        if not self.portable:
            return
        home = self.python.parent
        allowed = {home / "python314.zip", home, home / "packages", self.root}
        if (self.program("python") != Path(sys.executable).resolve() or not sys.flags.isolated
                or not sys.flags.no_site or not sys.flags.utf8_mode
                or {Path(p).resolve() for p in sys.path} != allowed):
            raise ProjectError("Portable 仅支持随包隔离 Python。请使用 Start-UnderBranch.cmd。")

    def environment(self, scratch, snapshot, *, conversion=False):
        keys = {"SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "OS",
                "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
        env = {k: v for k, v in os.environ.items() if k.upper() in keys}
        env.update({k: str(scratch) for k in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "APPDATA", "FC_CACHEDIR",
                                              "LOCALAPPDATA", "XDG_CACHE_HOME", "PAR_GLOBAL_TMPDIR")})
        env["PATH"] = os.pathsep.join(system_path())
        if conversion:
            return env
        if self.bin:
            env["PATH"] = str(self.bin) + os.pathsep + env["PATH"]
        env.update(TEXMFHOME=str(scratch / "texmf-home"), TEXMFVAR=str(scratch / "texmf-var"),
                   TEXMFCONFIG=str(scratch / "texmf-config"), BIBINPUTS=str(snapshot) + os.pathsep,
                   openin_any="p", openout_any="p", max_print_line="1024")
        if self.portable:
            env.update(TEXMFCNF="$SELFAUTOPARENT;$SELFAUTOPARENT/texmf-dist/web2c",
                       FONTCONFIG_FILE=str(self.tree / "texmf-var/fonts/conf/fonts.conf"),
                       OSFONTDIR=str(scratch / "empty"), TEXLIVE_WINDOWS_TRY_EXTERNAL_PERL="0")
        return env

    def fingerprint(self):
        if not self.portable:
            # No manifest for developer-managed trees. Do not reuse build artifacts.
            return None
        manifest = self.base / "texlive.json"
        if not manifest.is_file() or self.tree.resolve() != self.tree:
            raise ProjectError("专用 TeX Live 目录或资源清单缺失。")
        digest = hashlib.sha256(manifest.read_bytes())
        for record in sorted(inventory(self.tree)):
            if not FONT_CACHE.fullmatch(record[0]):
                digest.update(repr(record).encode("utf8"))
        return digest.hexdigest()

    @contextmanager
    def command(self, executable, env):
        # Windows TeX binaries mix ANSI and UTF-8 for their own installation path.
        if not self.portable or os.name != "nt" or str(self.tree).isascii():
            yield executable, env
            return
        import _winapi
        # Reuse one name within this process so Fontconfig does not create
        # another set of path-keyed caches on every TeX pass.
        with self._alias_lock:
            if self._alias_dir is None:
                self._alias_dir = TemporaryDirectory(prefix="ub-tl-")
            alias = Path(self._alias_dir.name) / "tl"
            if not str(alias).isascii():
                raise ProjectError("编译器需要可写的 ASCII 临时路径。请检查当前用户临时目录。")
            _winapi.CreateJunction(str(self.tree), str(alias))
            try:
                path = alias / executable.relative_to(self.tree)
                if path.resolve(strict=True) != executable:
                    raise ProjectError("编译器临时路径与随包程序不一致。")
                yield path, dict(env, PATH=os.pathsep.join([str(path.parent), *system_path()]),
                                 FONTCONFIG_FILE=str(alias / "texmf-var/fonts/conf/fonts.conf"))
            finally:
                alias.rmdir()

    def verify(self):
        if not self.portable:
            return "外部环境无随包清单"
        self.check_python()
        count = 0
        for folder, manifest in [(self.tree, self.base / "texlive.json"),
                                 (self.base / "python", self.base / "python/manifest.json"),
                                 (self.base / "pandoc", self.base / "pandoc/manifest.json")]:
            if not manifest.is_file() or manifest.resolve() != manifest or folder.resolve() != folder:
                raise ProjectError(f"缺少或无法信任 {manifest.name}")
            files = json.loads(manifest.read_bytes())["files"]
            actual = {name for name, _, _ in inventory(folder) if folder / name != manifest}
            if folder == self.tree:
                # Fontconfig generates machine/path-specific binary caches at runtime.
                files = {key: value for key, value in files.items() if not FONT_CACHE.fullmatch(key)}
                actual = {key for key in actual if not FONT_CACHE.fullmatch(key)}
            if not files or actual != set(files):
                raise ProjectError(f"{folder.name} 清单差异：{sorted(actual ^ set(files))[:4]}")
            for name, expected in files.items():
                with (folder / name).open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise ProjectError(f"校验失败：{name}")
            count += len(files)
        return f"SHA-256 通过 · {count} 文件"

    def describe(self):
        return dict(mode=self.mode, directory=str(self.bin or ""),
                    programs=[name for name in TEX if self.program(name)])

    def inspect(self, deep=False):
        if not self.lock.acquire(False):
            raise ProjectError("已有环境检测正在执行。", 409)
        try:
            tools = {"Python": dict(path=sys.executable, version=platform.python_version())}
            issues = []
            try:
                self.check_python()
            except ProjectError as exc:
                issues.append(str(exc))
            for name in (*TEX, "pandoc"):
                tool = self.program(name)
                version = "缺失"
                if tool:
                    try:
                        with TemporaryDirectory(prefix="ub-version-") as tmp:
                            env = self.environment(Path(tmp), Path(tmp), conversion=name == "pandoc")
                            proc = subprocess.run([tool, "--version"], env=env, cwd=tmp, stdout=subprocess.PIPE,
                                                  stderr=subprocess.STDOUT, timeout=70, creationflags=FLAGS)
                            output = proc.stdout.decode("utf8", "replace").strip()
                            if not output or (proc.returncode and not (name == "synctex" and "SyncTeX command line" in output)):
                                raise ValueError(output[:120])
                            version = next((line for line in output.splitlines() if "SyncTeX command line" in line),
                                           output.splitlines()[0])
                    except (OSError, subprocess.SubprocessError, ValueError) as exc:
                        version = f"检测失败 · {exc}"
                        issues.append(name)
                else:
                    issues.append(f"缺少 {name}")
                tools[name] = dict(path=str(tool or ""), version=version)
            integrity = "未执行全量校验"
            if deep:
                try:
                    integrity = self.verify()
                except (OSError, KeyError, ValueError, TypeError, ProjectError) as exc:
                    integrity = f"未通过 · {exc}"
                    issues.append(integrity)
            return dict(**self.describe(), tools=tools, integrity=integrity, issues=issues)
        finally:
            self.lock.release()


current = Runtime()
