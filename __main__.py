"""Run the single-user local workbench."""

import argparse
from contextlib import contextmanager
import errno
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
from traceback import format_exc
from urllib.parse import parse_qs, urlsplit
import webbrowser
from threading import Lock

from . import VERSION, runtime
from .compiler import Builds, TeXLive
from .projects import APP_ROOT, ProjectError, Projects, atomic_json
from . import transfer, templates
from .archive import MAX_ZIP_UPLOAD, ProjectTransfers, folder_path


STATIC = APP_ROOT / "app/static"
ASSETS = {
    "/app.js": "text/javascript; charset=utf-8",
    "/panels.js": "text/javascript; charset=utf-8",
    "/pdf_viewer.js": "text/javascript; charset=utf-8",
    "/insertion_preview.js": "text/javascript; charset=utf-8",
    "/documents.js": "text/javascript; charset=utf-8",
    "/style.css": "text/css; charset=utf-8",
    "/preferences.js": "text/javascript; charset=utf-8",
    "/home_quotes.js": "text/javascript; charset=utf-8",
    "/brand/underbranch.ico": "image/vnd.microsoft.icon",
    **{f"/brand/silhouette-{size}.png": "image/png" for size in (16, 32, 48, 64, 128, 256)},
    "/vendor/editor.js": "text/javascript; charset=utf-8",
    "/vendor/pdf.mjs": "text/javascript; charset=utf-8",
    "/vendor/pdf.worker.mjs": "text/javascript; charset=utf-8",
}
PROJECT_ROUTE = re.compile(r"^/api/projects/([a-f0-9]{32})(?:/(file|file-action|documents|build|pdf|preview|insert|activate|attachments|reuse|upload|template|combined|export|history|rename|reveal|analysis|synctex|bibliography|sheets))?$")
PDF_DATA = re.compile(r"^/vendor/(?:cmaps/[A-Za-z0-9_-]+\.bcmap|standard_fonts/[A-Za-z0-9_-]+\.(?:pfb|ttf))$")
MAX_BODY = 8 * 1024 * 1024
WORKBENCH_PORT = 41839


class Application(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, address, data, bin_dir):
        self.projects = Projects(data)
        self.adapter = TeXLive(bin_dir)
        self.builds = Builds(self.projects, self.adapter)
        self.transfers = ProjectTransfers(self.projects, self.adapter)
        self.imports = None
        self.session = secrets.token_urlsafe(32)
        self.picker = Lock()
        super().__init__(address, Handler)

    def server_bind(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    @property
    def origin(self):
        host, port = self.server_address
        return f"http://{host}:{port}"

    def server_close(self):
        super().server_close()
        self.transfers.close()

    def smartdrop(self):
        if self.imports is None:
            with self.projects.lock:
                if self.imports is None:
                    from .imports import Imports
                    self.imports = Imports(self.projects)
        return self.imports


def field(data, name, default=None):
    value = data.get(name, default)
    if not isinstance(value, str):
        raise ProjectError(f"字段 {name} 无效。")
    return value


class Handler(BaseHTTPRequestHandler):
    server_version = "UnderBranch/" + VERSION

    def respond(self, data, status=200, content_type="application/json; charset=utf-8"):
        content = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store" if content_type.startswith(("application/json", "text/html")) else "private, no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' blob: data:; font-src 'self' blob: data:; worker-src 'self' blob:; "
                         "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(content)

    def payload(self, limit=MAX_BODY):
        if self.headers.get_content_type() != "application/json":
            raise ProjectError("请求必须为 JSON。", 415)
        try:
            count = int(self.headers.get("Content-Length", "0"))
            if not 0 < count <= limit:
                raise ProjectError("请求体大小无效。", 413)
            body = json.loads(self.rfile.read(count).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            if isinstance(error, ProjectError):
                raise
            raise ProjectError("JSON 请求无效。") from error
        if not isinstance(body, dict):
            raise ProjectError("JSON 请求必须为对象。")
        return body

    def projects_route(self, method, project_id, action, query):
        projects = self.server.projects
        builds = self.server.builds
        if method == "GET":
            if action is None:
                return projects.describe(project_id)
            if action == "file":
                return projects.read(project_id, query.get("path", [""])[0])
            if action == "documents":
                from .documents import layout
                return layout(projects, project_id, query.get("entry", [""])[0])
            if action == "build":
                return builds.status(project_id)
            if action == "pdf":
                return builds.pdf(project_id, query.get("id", [""])[0])
            if action == "attachments":
                return self.server.smartdrop().attachments(project_id, query.get("path", [None])[0])
            if action == "analysis":
                with projects.lock:
                    _, root = projects._record(project_id)
                    return self.server.transfers.inspect(root, query.get("entry", [None])[0])
            if action == "history":
                if version := query.get("version", [""])[0]:
                    return projects.history.inspect(project_id, version, query.get("path", [None])[0])
                with projects.lock:
                    return projects.history.list(project_id)
            if action == "combined":
                with projects.lock:
                    _, root = projects._record(project_id)
                    return {"text": transfer.combined(root, query.get("entry", [""])[0])}
            if action == "export":
                kind = query.get("kind", [""])[0]
                pdf = None
                if kind == "zip" and query.get("pdf", [""])[0] == "1":
                    status = builds.status(project_id)
                    if not status["artifact"]:
                        raise ProjectError("尚无成功编译的 PDF。请取消包含 PDF 或先编译。")
                    pdf = builds.pdf(project_id, status["artifact"])
                return transfer.export(projects, project_id, query.get("entry", [""])[0], kind, pdf), transfer.TYPES[kind]
        if method == "PUT" and action == "file":
            payload = self.payload()
            return projects.save(project_id, field(payload, "path"), field(payload, "text"), field(payload, "revision"))
        if method == "PUT" and action == "documents":
            from .documents import save_batch
            return save_batch(projects, project_id, self.payload(32 * 1024 * 1024).get("files"))
        if method == "POST":
            if action == "activate":
                return projects.activate(project_id)
            payload = self.payload(18 * 1024 * 1024 if action in {"preview", "sheets"} else MAX_BODY)
            if action == "build":
                return builds.start(project_id, field(payload, "entry"), field(payload, "engine"),
                                    field(payload, "bibliography"), payload.get("force") is True)
            if action == "preview":
                return self.server.smartdrop().prepare(project_id, payload)
            if action == "sheets":
                from .imports import decoded
                from .office import MAX_OFFICE, sheets
                with projects.lock:
                    projects._record(project_id)
                return sheets(decoded(payload.get("content"), MAX_OFFICE))
            if action == "insert":
                return self.server.smartdrop().apply(project_id, payload.get("token"), payload.get("insert") is not False)
            if action == "reuse":
                return self.server.smartdrop().reuse(project_id, payload)
            if action == "upload":
                from .imports import decoded
                return projects.upload(project_id, field(payload, "name"), decoded(payload.get("content"), 5 * 1024 * 1024))
            if action == "file-action":
                return projects.change_file(project_id, field(payload, "operation"), field(payload, "path"), payload.get("destination"))
            if action == "template":
                return templates.apply(projects, project_id, payload.get("template"), payload.get("font"), payload.get("size_px"))
            if action == "rename":
                return projects.rename(project_id, field(payload, "name"))
            if action == "reveal":
                with projects.lock:
                    _, root = projects._record(project_id)
                    if sys.platform != "win32":
                        raise ProjectError("资源管理器入口适用于 Windows。", 501)
                    os.startfile(str(root), "explore")
                return {"folder": str(root)}
            if action == "history":
                return projects.history.restore(project_id, field(payload, "version"))
            if action == "bibliography":
                from .bibliography import configure
                return configure(projects, project_id, field(payload, "entry"), field(payload, "backend"),
                                 payload.get("approval"))
            if action == "synctex":
                from .synctex import query as sync_query
                return sync_query(builds, project_id, payload)
        raise ProjectError("接口未找到。", 404)

    def handle_request(self, method):
        try:
            if self.headers.get("Host") != self.server.origin.removeprefix("http://"):
                raise ProjectError("仅接受本机工作台的请求。", 403)
            origin = self.headers.get("Origin")
            if origin and origin != self.server.origin:
                raise ProjectError("请求来源不属于工作台。", 403)
            parsed = urlsplit(self.path)
            path = parsed.path
            if method == "GET" and path == "/":
                page = (STATIC / "index.html").read_text(encoding="utf-8")
                self.respond(page.replace("__UB_SESSION__", self.server.session)
                             .replace("__UB_TEMPLATE_OPTIONS__", templates.template_options())
                             .replace("__UB_VERSION__", VERSION).encode("utf-8"), content_type="text/html; charset=utf-8")
                return
            if method == "GET" and path in ASSETS:
                self.respond((STATIC / path[1:]).read_bytes(), content_type=ASSETS[path])
                return
            if method == "GET" and PDF_DATA.fullmatch(path):
                asset = STATIC / path[1:]
                if not asset.is_file():
                    raise ProjectError("PDF 字体资源未找到。", 404)
                self.respond(asset.read_bytes(), content_type="application/octet-stream")
                return
            if not path.startswith("/api/"):
                raise ProjectError("页面未找到。", 404)
            token = self.headers.get("X-UnderBranch-Session", "")
            if not token.isascii() or not secrets.compare_digest(token, self.server.session):
                raise ProjectError("工作台会话失效，请重新打开页面。", 403)
            if path in ("/api/runtime", "/api/runtime/verify") and method == "POST":
                self.respond(self.server.adapter.runtime.inspect(path.endswith("/verify")))
                return
            if path == "/api/state" and method == "GET":
                self.respond({**self.server.projects.list(), "runtime": self.server.adapter.describe()})
                return
            if path == "/api/choose-folder" and method == "POST":
                initial = field(self.payload(), "initial", "")
                if not self.server.picker.acquire(blocking=False):
                    raise ProjectError("文件夹选择器已打开。", 409)
                try:
                    self.respond({"folder": transfer.native_folder(initial)})
                finally:
                    self.server.picker.release()
                return
            if method == "POST" and path in {"/api/open", "/api/new"}:
                payload = self.payload()
                if path == "/api/open":
                    folder = field(payload, "folder")
                    if payload.get("copy") is True:
                        source = folder_path(folder, self.server.projects.data)
                        self.respond(self.server.projects.copy_from(source, field(payload, "name", source.name)))
                    else:
                        self.respond(self.server.projects.open(folder))
                else:
                    self.respond(self.server.projects.create(field(payload, "name"), field(payload, "template", "paper"),
                                                            field(payload, "bibliography", "template"),
                                                            field(payload, "structure", "inline")))
                return
            if method == "POST" and path == "/api/inspect-folder":
                root = folder_path(field(self.payload(), "folder"), self.server.projects.data)
                self.respond(self.server.transfers.inspect(root))
                return
            if method == "POST" and path == "/api/import/preview":
                from .imports import decoded
                payload = self.payload(MAX_ZIP_UPLOAD * 4 // 3 + 4096)
                self.respond(self.server.transfers.preview(field(payload, "name"),
                             decoded(payload.get("content"), MAX_ZIP_UPLOAD)))
                return
            if method == "POST" and path == "/api/import":
                payload = self.payload()
                self.respond(self.server.transfers.apply(field(payload, "token"), field(payload, "name")))
                return
            match = PROJECT_ROUTE.fullmatch(path)
            if match:
                project_id, action = match.groups()
                result = self.projects_route(method, project_id, action, parse_qs(parsed.query))
                if isinstance(result, tuple):
                    self.respond(result[0], content_type=result[1])
                else:
                    self.respond(result, content_type="application/pdf" if isinstance(result, bytes)
                                 else "application/json; charset=utf-8")
                return
            raise ProjectError("接口未找到。", 404)
        except ProjectError as error:
            self.respond({"error": str(error)}, error.status)
        except (OSError, UnicodeError) as error:
            if not isinstance(error, (BrokenPipeError, ConnectionResetError)):
                self.log_error("File operation failed: %s", error)
                self.respond({"error": "本机文件操作失败，请检查目录权限或文件编码。"}, HTTPStatus.INTERNAL_SERVER_ERROR)
        except ValueError as error:
            self.respond({"error": str(error)}, 400)
        except Exception:
            self.log_error("%s", format_exc())
            self.respond({"error": "本机工作台处理此操作时出错。请查看启动窗口中的错误信息。"}, 500)

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def do_PUT(self):
        self.handle_request("PUT")


@contextmanager
def instance_lock(path):
    with path.open("a+b") as file:
        file.seek(0)
        if sys.platform == "win32":
            from msvcrt import locking, LK_NBLCK
            locking(file.fileno(), LK_NBLCK, 1)
        else:
            from fcntl import flock, LOCK_EX, LOCK_NB
            flock(file, LOCK_EX | LOCK_NB)
        yield


def running_origin(data):
    try:
        connection = json.loads((data / "instance.json").read_text(encoding="utf-8"))
        origin = connection["origin"]
        address = re.fullmatch(r"http://127\.0\.0\.1:(\d{1,5})", origin)
        if not address:
            return None
        local = HTTPConnection("127.0.0.1", int(address[1]), timeout=2)
        try:
            local.request("GET", "/api/state", headers={"X-UnderBranch-Session": connection["session"]})
            if local.getresponse().status == 200:
                return origin
        finally:
            local.close()
    except (OSError, HTTPException, KeyError, TypeError, ValueError):
        return None
    return None


def bind_workbench(port, data, tex_bin, fallback=False):
    try:
        return Application(("127.0.0.1", port), data, tex_bin)
    except OSError as error:
        unavailable = (error.errno == errno.EADDRINUSE or
                       getattr(error, "winerror", None) in {10048, 10013})
        if not fallback or not unavailable:
            raise
        return Application(("127.0.0.1", 0), data, tex_bin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--development", action="store_true")
    parser.add_argument("--pandoc", type=Path)
    parser.add_argument("--tex-bin", type=Path)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not args.development and (args.tex_bin or args.pandoc):
        parser.error("External tools require --development")
    runtime.current = runtime.Runtime(development=args.development, tex=args.tex_bin, pandoc=args.pandoc)
    try:
        runtime.current.check_python()
    except ProjectError as exc:
        parser.error(str(exc))
    data = (args.data_dir or APP_ROOT / ".underbranch").resolve()
    use_workbench_port = args.port is None and args.data_dir is None
    port = WORKBENCH_PORT if use_workbench_port else (args.port or 0)
    data.mkdir(parents=True, exist_ok=True)
    if not (STATIC / "vendor/editor.js").is_file():
        parser.exit(1, "Local editor assets are missing. See README.md.\n")
    try:
        with instance_lock(data / "instance.lock"):
            with bind_workbench(port, data, None, use_workbench_port) as server:
                descriptor = data / "instance.json"
                atomic_json(descriptor, {"origin": server.origin, "session": server.session})
                print(server.origin, flush=True)
                try:
                    if not args.no_browser:
                        webbrowser.open(server.origin, new=1)
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    descriptor.unlink(missing_ok=True)
    except OSError as error:
        if origin := running_origin(data):
            print(origin, flush=True)
            if not args.no_browser:
                webbrowser.open(origin, new=1)
            return
        parser.exit(1, f"Cannot start this workbench directory. Close any running UnderBranch console and retry.\n{error}\n")


if __name__ == "__main__":
    main()
