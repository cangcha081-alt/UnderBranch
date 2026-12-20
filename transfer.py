"""Native folder selection, combined LaTeX, and project export."""

from contextlib import suppress
import base64
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import unquote
from zipfile import ZIP_DEFLATED, ZipFile

from . import runtime
from .projects import APP_ROOT, MAX_PROJECT_BYTES, MAX_PROJECT_FILES, MAX_TEXT_BYTES, ProjectError, local_path


SCAN = re.compile(
    r"(?<!\\)%[^\n]*|\\begin\{(verbatim\*?|lstlisting|minted)\}.*?\\end\{\1\}"
    r"|\\(?:input|include)\s*\{([^{}\r\n]+)\}|\\InputIfFileExists\{([^{}\r\n]+)\}\{\}\{\}",
    re.S,
)
TYPES = {
    "zip": "application/zip",
    "md": "text/markdown; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "tex": "application/octet-stream",
}


def native_folder(initial=""):
    origin = Path(initial) if initial else None
    arguments = [str(origin)] if origin and origin.is_absolute() and origin.is_dir() else []
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "underbranch.transfer", *arguments],
            cwd=APP_ROOT, capture_output=True, timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired as error:
        raise ProjectError("文件夹选择超时。可以重新浏览或输入完整路径。", 408) from error
    if result.returncode:
        raise ProjectError("无法显示系统文件夹选择器，请输入完整路径。", 503)
    return result.stdout.decode("utf-8").strip()


def windows_folder(initial=""):
    import ctypes as c
    from ctypes import wintypes
    from uuid import UUID

    def guid(value):
        return (c.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le)

    def call(interface, index, result, arguments, *values):
        table = c.cast(interface, c.POINTER(c.POINTER(c.c_void_p)))[0]
        return c.WINFUNCTYPE(result, c.c_void_p, *arguments)(table[index])(interface, *values)

    def check(status):
        if status < 0:
            raise OSError(f"Windows folder dialog HRESULT 0x{status & 0xFFFFFFFF:08X}")

    ole = c.windll.ole32
    hr = wintypes.LONG
    pointer = c.POINTER(c.c_void_p)
    dialog = c.c_void_p()
    item = c.c_void_p()
    display = c.c_void_p()
    start_folder = c.c_void_p()
    check(ole.CoInitializeEx(None, 2))
    try:
        clsid = guid("dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7")
        iid = guid("d57c7288-d4ad-4768-be02-9d969532d960")
        check(ole.CoCreateInstance(c.byref(clsid), None, 1, c.byref(iid), c.byref(dialog)))
        flags = wintypes.DWORD()
        check(call(dialog, 10, hr, (c.POINTER(wintypes.DWORD),), c.byref(flags)))
        check(call(dialog, 9, hr, (wintypes.DWORD,), flags.value | 0x20 | 0x40 | 0x800))
        check(call(dialog, 17, hr, (wintypes.LPCWSTR,), "UnderBranch · 选择 LaTeX 项目文件夹"))
        if initial:
            shell_item = guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")
            status = c.windll.shell32.SHCreateItemFromParsingName(c.c_wchar_p(initial), None,
                                                                c.byref(shell_item), c.byref(start_folder))
            if status >= 0:
                call(dialog, 12, hr, (c.c_void_p,), start_folder)
        status = call(dialog, 3, hr, (wintypes.HWND,), None)
        if status & 0xFFFFFFFF == 0x800704C7:
            return ""
        check(status)
        check(call(dialog, 20, hr, (pointer,), c.byref(item)))
        check(call(item, 5, hr, (wintypes.DWORD, pointer), 0x80058000, c.byref(display)))
        return c.wstring_at(display)
    finally:
        if display:
            ole.CoTaskMemFree(display)
        for interface in (item, start_folder, dialog):
            if interface:
                call(interface, 2, wintypes.ULONG, ())
        ole.CoUninitialize()


def combined(root, entry, markers=True):
    bytes_left = MAX_TEXT_BYTES

    def include(relative, stack):
        nonlocal bytes_left
        if relative in stack or len(stack) >= 32:
            raise ProjectError(f"TeX 文件包含循环或层级过深：{relative}。")
        path = local_path(root, relative)
        if not path.is_file() or path.suffix.lower() != ".tex":
            raise ProjectError(f"找不到 TeX 文件 {relative}。")
        with path.open("rb") as source:
            data = source.read(bytes_left + 1)
        bytes_left -= len(data)
        if bytes_left < 0:
            raise ProjectError("合并后的 TeX 超过 2 MiB。")
        text = data.decode("utf-8-sig")

        def replace(match):
            filename = match.group(2) or match.group(3)
            if filename is None:
                return match.group(0)
            filename = filename.strip().replace("\\", "/")
            if not Path(filename).suffix:
                filename += ".tex"
            target = local_path(root, filename)
            if not target.is_file() and len(path.parent.relative_to(root).parts):
                filename = (path.parent.relative_to(root) / filename).as_posix()
                target = local_path(root, filename)
            if not target.is_file() and match.group(3):
                return ""
            if not target.is_file() and markers:
                return f"% 未找到或由 TeX 运行时加载：{filename}\n" + match.group(0)
            if not target.is_file():
                return match.group(0)
            replacement = include(filename, (*stack, relative))
            return (f"\n% ── {filename} ──\n{replacement}\n% ── 返回 {relative} ──\n"
                    if markers else "\n" + replacement + "\n")

        return SCAN.sub(replace, text)

    return include(entry, ())


def pandoc_program():
    tool = runtime.current.program("pandoc")
    return str(tool) if tool else None


def run_pandoc(flags, data, directory):
    program = pandoc_program()
    if not program:
        raise ProjectError("当前模式缺少 Pandoc，请检查编译环境。PDF 与 ZIP 可直接下载。", 503)
    try:
        with TemporaryDirectory(prefix="ub-pandoc-") as scratch:
            env = runtime.current.environment(Path(scratch), Path(directory), conversion=True)
            result = subprocess.run([program, "--sandbox", "--data-dir", scratch, *flags],
                                    input=data, cwd=directory, env=env, capture_output=True, timeout=45,
                                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except subprocess.TimeoutExpired as error:
        raise ProjectError("文档转换超时。可先导出 PDF 或 ZIP。", 408) from error
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()[-700:]
        raise ProjectError("Pandoc 转换失败。 " + message, 422)
    return result.stdout


def embed_docx_images(document, root):
    remaining = 16 * 1024 * 1024
    encoded = {}

    def visit(value):
        nonlocal remaining
        if isinstance(value, list):
            for element in value:
                visit(element)
        elif isinstance(value, dict):
            if value.get("t") == "Image":
                resource = value["c"][2]
                name = unquote(resource[0])
                if name in encoded:
                    resource[0] = encoded[name]
                    return
                try:
                    path = local_path(root, name.removeprefix("./"))
                except ProjectError:
                    return
                if not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
                    return
                size = path.stat().st_size
                if size > min(5 * 1024 * 1024, remaining):
                    return
                data = path.read_bytes()
                kind = ("png" if data.startswith(b"\x89PNG\r\n\x1a\n") else
                        "jpeg" if data.startswith(b"\xff\xd8\xff") else None)
                if kind:
                    remaining -= len(data)
                    resource[0] = encoded[name] = "data:image/" + kind + ";base64," + base64.b64encode(data).decode("ascii")
            else:
                for element in value.values():
                    visit(element)
    visit(document)


def export(projects, project_id, entry, kind, included_pdf=None):
    if kind not in TYPES:
        raise ProjectError("未知的导出格式。")
    with TemporaryDirectory(prefix="export-", dir=projects.data) as temporary:
        snapshot = Path(temporary) / "source"
        if kind == "zip":
            with projects.lock:
                _, source = projects._record(project_id)
                projects.copy_files(source, snapshot)
            output = io.BytesIO()
            with ZipFile(output, "w", ZIP_DEFLATED) as archive:
                for path in sorted(snapshot.rglob("*")):
                    if path.is_file():
                        archive.write(path, path.relative_to(snapshot).as_posix())
                if included_pdf:
                    members = archive.infolist()
                    if len(members) >= MAX_PROJECT_FILES or sum(item.file_size for item in members) + len(included_pdf) > MAX_PROJECT_BYTES:
                        raise ProjectError("含 PDF 的 ZIP 超过项目导入上限。请取消包含 PDF，单独下载 PDF。")
                    name, suffix = "UnderBranch-preview.pdf", 0
                    names = {path.casefold() for path in archive.namelist()}
                    while name.casefold() in names:
                        suffix += 1
                        name = f"UnderBranch-preview-{suffix}.pdf"
                    archive.writestr(name, included_pdf)
            return output.getvalue()
        projects.snapshot(project_id, snapshot, entry)
        source = combined(snapshot, entry, markers=kind == "tex").encode("utf-8")
        if kind == "tex":
            return source
        target = Path(temporary) / ("document." + kind)
        if kind == "docx":
            document = json.loads(run_pandoc(["--from=latex", "--to=json"], source, snapshot))
            embed_docx_images(document, snapshot)
            input_format = "json"
            source = json.dumps(document, ensure_ascii=False).encode("utf-8")
        else:
            input_format = "latex"
        run_pandoc(["--from=" + input_format, "--to=" + ("markdown" if kind == "md" else "docx"),
                             "--wrap=none", "--standalone", "-o", str(target)], source, snapshot)
        return target.read_bytes()


if __name__ == "__main__":
    start = sys.argv[1] if len(sys.argv) > 1 else ""
    if os.name == "nt":
        print(windows_folder(start))
    else:
        import tkinter
        from tkinter import filedialog
        window = tkinter.Tk()
        window.withdraw()
        try:
            print(filedialog.askdirectory(parent=window, initialdir=start or None,
                                          title="UnderBranch · 选择 LaTeX 项目文件夹", mustexist=True))
        finally:
            with suppress(tkinter.TclError):
                window.destroy()
