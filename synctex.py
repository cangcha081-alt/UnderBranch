"""Query the SyncTeX sidecar belonging to the visible PDF artifact."""

import gzip
import math
import os
from pathlib import Path, PurePosixPath
import posixpath
import shutil
import subprocess
from tempfile import TemporaryDirectory

from .compiler import CREATE_FLAGS
from .projects import ProjectError


def sync_name(value, files, snapshot=None):
    name = value.strip().replace("\\", "/").removeprefix("./")
    if snapshot:
        name = posixpath.normpath(name)
        prefix = posixpath.normpath(snapshot.replace("\\", "/")) + "/"
        if os.name == "nt":
            name, prefix = name.casefold(), prefix.casefold()
        if name.startswith(prefix):
            name = name[len(prefix):]
        return files.get(name)
    if name in files:
        return name
    matches = [file for file in files if name.endswith("/" + file)]
    return max(matches, key=len) if matches else None


def input_path(value, files, snapshot):
    # TeX Live on Windows can write paths in the active ANSI code page.
    for encoding in ("utf-8", "mbcs") if os.name == "nt" else ("utf-8",):
        try:
            name = value.decode(encoding)
        except UnicodeDecodeError:
            continue
        if relative := sync_name(name, files, snapshot):
            return name, relative
    return None, None


def query(builds, project_id, payload):
    state = builds.status(project_id)
    artifact = payload.get("artifact")
    if state["state"] != "succeeded" or not artifact or artifact != state["artifact"]:
        raise ProjectError("当前 PDF 属于较早的编译版本。请成功编译当前源文件后再定位。", 409)
    key = state.get("compiled_key")
    program = builds.adapter.program("synctex")
    sidecar = builds.root / project_id / (artifact + ".synctex.gz")
    if not key or not sidecar.is_file() or not program:
        raise ProjectError("此版本缺少 SyncTeX 记录或运行工具。请使用支持 SyncTeX 的环境强制重新编译。", 404)
    snapshot = state.get("artifact_snapshot")

    def check_source(collect=False):
        with builds.projects.lock:
            _, root = builds.projects._record(project_id)
            if builds.projects.copy_files(root, None)[0] != key[0]:
                raise ProjectError("源文件在这份 PDF 生成后发生了变化。请重新编译再定位。", 409)
            if collect:
                return {relative.casefold() if snapshot and os.name == "nt" else relative: relative
                        for path, relative in builds.projects._paths(root) if path.suffix.lower() == ".tex"}

    def checked(result):
        latest = builds.status(project_id)
        if latest["state"] != "succeeded" or latest["artifact"] != artifact:
            raise ProjectError("定位期间 PDF 版本已改变，请按当前版本重新定位。", 409)
        check_source()
        return {"artifact": artifact, **result}

    files = check_source(collect=True)
    with TemporaryDirectory(prefix="synctex-", dir=builds.root) as temporary:
        work = Path(temporary)
        stem = PurePosixPath(key[1]).stem
        local = work / (stem + ".synctex.gz")
        shutil.copyfile(sidecar, local)
        (work / (stem + ".pdf")).touch()
        try:
            with gzip.open(local, "rb") as source:
                inputs = {}
                amount = 0
                for row in iter(lambda: source.readline(8192), b""):
                    amount += len(row)
                    if amount > 24 * 1024 * 1024:
                        raise ProjectError("SyncTeX 记录超过可查询的大小。", 413)
                    if row.startswith(b"Input:"):
                        name, relative = input_path(row.split(b":", 2)[-1].strip(), files, snapshot)
                        if relative:
                            inputs.setdefault(relative, []).append(name)
        except (gzip.BadGzipFile, EOFError) as error:
            raise ProjectError("此 PDF 的 SyncTeX 文件损坏，请强制重新编译。", 409) from error
        mode = payload.get("direction")
        if mode == "forward":
            name, line, column = payload.get("path"), payload.get("line"), payload.get("column", 1)
            if not isinstance(name, str) or name not in inputs or type(line) is not int or not 1 <= line <= 2_000_000:
                raise ProjectError("这份 PDF 中没有该源文件或选中行的同步记录。", 404)
            if type(column) is not int or not 1 <= column <= 2_000_000:
                raise ProjectError("源代码列号无效。")
            commands = [["view", "-i", f"{line}:{column}:{value}", "-o", stem + ".pdf"] for value in inputs[name]]
        elif mode == "reverse":
            page, x, y = payload.get("page"), payload.get("x"), payload.get("y")
            if type(page) is not int or not 1 <= page <= 20000 or any(
                type(value) not in {int, float} or not math.isfinite(value) or abs(value) > 100000 for value in (x, y)
            ):
                raise ProjectError("PDF 页码或坐标无效。")
            commands = [["edit", "-o", f"{page}:{x:.5f}:{y:.5f}:{stem}.pdf"]]
        else:
            raise ProjectError("同步定位方向无效。")
        for command in commands[:4]:
            try:
                result = subprocess.run([str(program), *command], cwd=work, creationflags=CREATE_FLAGS,
                                        env=builds.adapter.environment(work, work), capture_output=True, timeout=4)
            except subprocess.TimeoutExpired as error:
                raise ProjectError("SyncTeX 查询超时，请重新编译后再定位。", 504) from error
            data = {}
            for row in result.stdout.splitlines():
                label, _, value = row.partition(b":")
                data.setdefault(label, value)
            try:
                if mode == "forward" and all(item in data for item in (b"Page", b"x", b"y")):
                    return checked({"page": int(data[b"Page"]), "x": float(data[b"x"]), "y": float(data[b"y"])})
                if mode == "reverse":
                    _, relative = input_path(data.get(b"Input", b"").strip(), files, snapshot)
                    if relative and (line := int(data[b"Line"])) > 0:
                        column = int(data.get(b"Column", b"-1"))
                        return checked({"path": relative, "line": line, "column": column if column > 0 else None})
            except (KeyError, ValueError):
                continue
    raise ProjectError("没有找到与所选位置匹配的源代码或 PDF 正文。", 404)
