"""Motion Studio. Local or private Tailscale web app with an isolated Maya batch worker."""

import argparse
import gzip
import json
import mimetypes
import os
import secrets
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, unquote

import library as lib
import maya_bridge
import home_access
import maya_delivery
from maya_delivery import deliveries
import worker

STATIC = lib.ROOT / "dist"
picker_lock = threading.Lock()
CONTROL = lib.DATA / "service.json"
TOKEN = secrets.token_urlsafe(32)
VERSION = "1.9.3"
MAYA_POST = {
    "/api/maya/heartbeat": "heartbeat",
    "/api/maya/bye": "bye",
    "/api/maya/deliver": "deliver",
    "/api/maya/claim": "claim",
    "/api/maya/complete": "complete",
    "/api/maya/mix-solve": "mix_solve",
    "/api/maya/character": "character",
}


def pick(folder):
    lib.require(picker_lock.acquire(False), "已有打开的文件选择窗口")
    try:
        code = """
import tkinter as tk,sys
from tkinter import filedialog
root=tk.Tk()
root.withdraw()
root.wm_attributes('-topmost',True)
if sys.argv[1]=='folder':
    val=filedialog.askdirectory(parent=root,title='选择包含 .rigmotion 或 .fbx 动作的目录')
else:
    val=filedialog.askopenfilename(parent=root,title='选择可信的自定义绑定角色场景（单角色）',filetypes=[('Maya','*.mb *.ma')])
print(val or '')
root.destroy()
"""
        python = (
            Path(sys.executable).with_name("python.exe")
            if os.name == "nt"
            else sys.executable
        )
        proc = subprocess.run(
            [python, "-c", code, "folder" if folder else "actor"],
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            capture_output=True,
            timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        lib.require(proc.returncode == 0, "无法打开选择窗口，请使用本地命令行导入。")
        return proc.stdout.decode("utf8").strip()
    finally:
        picker_lock.release()


def index(remote=False):
    with lib.LOCK:
        db = lib.read(lib.DB)
        return dict(
            version=VERSION,
            remote=remote,
            engine=bool(worker.MAYA),
            characters=[
                worker.actor_state(a, db["motions"]) for a in db["characters"].values()
            ],
            motions=list(db["motions"].values()),
            categories=db["categories"],
            projects=lib.projects(),
            jobs=list(worker.HISTORY),
        )


def update(obj):
    op = obj["op"]
    if op in ("purgeReview", "purge"):
        import asset_trash
        return asset_trash.update(obj)
    if op == "sync" or op == "folder":
        folder = pick(True) if op == "folder" else lib.LIBRARY
        if not folder:
            return dict(cancelled=True)
        result = lib.sync(Path(folder), include_fbx=op == "folder")
        worker.previews()
        return result
    if op == "register":
        scene = pick(False)
        if not scene:
            return dict(cancelled=True)
        key = lib.add_actor(scene)
        return dict(id=key, jobs=worker.previews(key))
    if op == "cache":
        key = lib.identifier(obj["id"])
        if obj.get("refresh"):
            old = lib.read(lib.DB)["characters"][key]
            lib.require(not old.get("sourceFormat"), "导入的角色请使用导入角色界面更新")
            lib.add_actor(old["file"])
        return dict(jobs=worker.previews(key, obj.get("motion"), True))
    if op == "save":
        return lib.save_project(obj)
    if op == "deleteProject":
        key = lib.identifier(obj["id"])
        path = lib.PROJECTS / (key + ".json")
        with lib.LOCK:
            lib.require(
                path.exists() and lib.read(path)["rev"] == obj["rev"],
                "工程有新版本，请刷新后操作。",
            )
            (lib.PROJECTS / "trash").mkdir(exist_ok=True)
            path.replace(lib.PROJECTS / "trash" / path.name)
        return dict(ok=True)
    if op == "locate":
        folder = lib.MOTIONS
        if obj.get("id") and os.name == "nt":
            target = lib.motion_path(
                lib.read(lib.DB)["motions"][lib.identifier(obj["id"])]
            )
            lib.require(target.is_file(), "找不到该动作的本机副本")
            subprocess.Popen(["explorer.exe", "/select,", str(target)])
        elif os.name == "nt":
            os.startfile(folder)
        else:
            subprocess.Popen(
                ["open" if sys.platform == "darwin" else "xdg-open", str(folder)]
            )
        return dict(ok=True)
    result = lib.edit(obj)
    if obj.get("archived") is False:
        worker.previews()
    return result


class StudioServer(ThreadingHTTPServer):
    def service_actions(self):
        super().service_actions()
        maya_delivery.expire_all()


class Handler(BaseHTTPRequestHandler):
    server_version = "MotionStudio/1"

    def log_message(self, fmt, *args):
        if args and str(args[0]).startswith(("GET ", "POST /api/maya/heartbeat ")):
            return
        if sys.stderr:
            super().log_message(fmt, *args)

    def response(self, status, kind, size, compressed=False):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; worker-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        )
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()

    def obj(self, data, code=200):
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.response(code, "application/json; charset=utf-8", len(raw))
        self.wfile.write(raw)

    def send(self, path, kind=None):
        typ = (
            kind
            or {
                ".js": "text/javascript",
                ".html": "text/html; charset=utf-8",
                ".css": "text/css",
                ".svg": "image/svg+xml",
            }.get(path.suffix)
            or mimetypes.guess_type(path)[0]
            or "application/octet-stream"
        )
        with path.open("rb") as fp:
            self.response(200, typ, os.fstat(fp.fileno()).st_size, path.suffix == ".gz")
            shutil.copyfileobj(fp, self.wfile)

    def dispatch(self):
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin", "")
        route = unquote(urlsplit(self.path).path)
        access = getattr(self.server, "home_access", None)
        queue = deliveries
        if access:
            peer = self.client_address[0]
            if not access.allowed(peer, self.headers):
                return self.obj({"error": "请使用服务器显示的 Tailscale 地址"}, 403)
            if self.command == "POST" and route == "/login":
                return access.login(self)
            if not access.authorized(self.headers, peer):
                if self.command == "GET" and route in ("/", "/index.html", "/login"):
                    return access.page(self)
                return self.obj({"error": "请检查家庭服务器访问密钥或重新登录"}, 401)
            if route == "/api/stop":
                return self.obj({"error": "请在服务器上停止动作库"}, 403)
            if route.startswith("/api/maya/"):
                queue = maya_delivery.for_peer(peer)
        elif (
            host
            not in (
                "localhost:" + str(self.server.server_port),
                "127.0.0.1:" + str(self.server.server_port),
            )
            or origin
            and origin != "http://" + host
            or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")
        ):
            return self.obj({"error": "仅支持本机同源操作"}, 403)
        if self.command == "POST":
            if self.headers.get("X-Studio") != "1":
                return self.obj({"error": "无效请求"}, 403)
            length = int(self.headers.get("Content-Length", "0"))
            lib.require(0 < length <= lib.MAX_BYTES, "请求超过大小上限或为空")
            raw = self.rfile.read(length)
            if route == "/api/stop":
                if not secrets.compare_digest(raw, TOKEN.encode("ascii")):
                    return self.obj({"error": "无效的本机服务标识"}, 403)
                with lib.LOCK:
                    lib.require(
                        not worker.WORK.unfinished_tasks and not picker_lock.locked(),
                        "仍有后台任务或文件选择窗口，请稍后再试。",
                    )
                    worker.STOPPING = True
                    self.obj(dict(ok=True))
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if route in MAYA_POST:
                return self.obj(getattr(queue, MAYA_POST[route])(json.loads(raw)))
            if route == "/api/maya/send":
                return self.obj(queue.send(json.loads(raw)["id"]))
            if route == "/api/maya/solve":
                return self.obj(maya_bridge.solve(json.loads(raw)))
            if route == "/api/validate-fbx":
                return self.obj(lib.fbx_importer().validate_mapping(json.loads(raw)))
            if route == "/api/inspect-fbx":
                options = json.loads(unquote(self.headers.get("X-FBX-Map", "{}")))
                return self.obj(
                    lib.fbx_importer().inspect(
                        raw, lib.read(lib.DB), options.get("take", -1)
                    )
                )
            if route in ("/api/inspect-actor", "/api/actor-upload", "/api/actor-associate"):
                import actor_import
                filename = unquote(self.headers.get("X-Filename", ""))
                options = json.loads(unquote(self.headers.get("X-FBX-Map", "{}")))
                if route == "/api/inspect-actor":
                    return self.obj(actor_import.inspect(raw,filename))
                if route == "/api/actor-associate":
                    return self.obj(actor_import.associate(raw, filename, options))
                result = actor_import.upload(raw, filename, options)
                jobs = worker.previews(result["id"])
                return self.obj(dict(result, jobs=jobs))
            if route == "/api/actor-pose":
                import actor_import
                result = actor_import.save_pose(json.loads(raw))
                return self.obj(dict(result, jobs=worker.previews(result["id"])))
            if route == "/api/upload":
                name = unquote(self.headers.get("X-Filename", ""))
                options = self.headers.get("X-FBX-Map")
                config = json.loads(unquote(options)) if options else None
                return self.obj(lib.import_motions(raw, name, config=config))
            if route == "/api/prepare":
                return self.obj(dict(jobs=worker.previews()))
            if route == "/api/action":
                obj = json.loads(raw)
                if access and (obj.get("op") in ("register", "locate", "folder", "sync")
                               or (obj.get("op") == "cache" and obj.get("refresh"))):
                    return self.obj({"error": "远程动作库不支持此本机文件操作"}, 403)
                return self.obj(update(obj))
            if route == "/api/fbx":
                return self.obj(dict(id=worker.export_fbx(json.loads(raw))))
            raise FileNotFoundError()
        if route == "/api/health":
            return self.obj(dict(app="motion-studio", version=VERSION, pid=os.getpid(), remote=bool(access)))
        if route == "/api/maya/targets":
            return self.obj(queue.targets())
        if route.startswith("/api/maya/delivery/"):
            return self.obj(queue.status(route[len("/api/maya/delivery/"):]))
        if route.startswith("/api/maya/layout/"):
            return self.obj(maya_bridge.layout(lib.identifier(route[len("/api/maya/layout/"):])))
        if route == "/api/maya/selection":
            return self.obj(queue.selection())
        if route == "/api/client-download":
            package = lib.ROOT.parent / "客户端安装包" / "集成角色绑定_1.35.0.zip"
            return self.send(package, "application/zip")
        if route == "/api/library":
            return self.obj(index(remote=bool(access)))
        if route.startswith("/api/"):
            command, *keys = route[5:].split("/")
            keys = [lib.identifier(k) for k in keys]
            if command in ("actor-cache", "actor-fbx", "actor-initial"):
                import actor_import
                data = (actor_import.archive(keys[0]) if command == "actor-cache"
                        else actor_import.actor_files.package(keys[0], command == "actor-initial"))
                self.response(200, "application/zip", len(data))
                return self.wfile.write(data)
            if command == "project":
                return self.send(lib.PROJECTS / (keys[0] + ".json"), "application/json")
            if command == "motion":
                path = lib.motion_path(lib.read(lib.DB)["motions"][keys[0]])
                return self.send(
                    path,
                    "application/octet-stream"
                    if path.suffix == ".fbx"
                    else "application/json",
                )
            if command == "native":
                return self.obj(maya_bridge.native(keys[0]))
            if command == "standard":
                row = lib.read(lib.DB)["motions"][keys[0]]
                lib.require(row.get("sourceFormat") == "fbx", "请选择已导入的 FBX 动作")
                importer = lib.fbx_importer()
                from standard_rig import humanoid

                payload = dict(model=humanoid(), clip=importer.preview(None, row))
                data = gzip.compress(
                    json.dumps(
                        payload, separators=(",", ":"), allow_nan=False
                    ).encode(),
                    compresslevel=3,
                )
                self.response(200, "application/json", len(data), compressed=True)
                self.wfile.write(data)
                return
            if command in ("actor", "preview"):
                db = lib.read(lib.DB)
                actor = db["characters"][keys[0]]
                path = (
                    lib.actor_dir(actor) / "model.json.gz"
                    if command == "actor"
                    else worker.cache_file(actor, keys[1], db["motions"][keys[1]])
                )
                return self.send(path, "application/json")
            if command == "output":
                return self.send(
                    lib.OUTPUTS / (keys[0] + ".fbx"), "application/octet-stream"
                )
            raise FileNotFoundError()
        path = (STATIC / (route.lstrip("/") or "index.html")).resolve()
        if not path.is_relative_to(STATIC) or not path.is_file():
            raise FileNotFoundError()
        self.send(path)

    def handle_request(self):
        try:
            self.dispatch()
        except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            return
        except (FileNotFoundError, KeyError, IndexError):
            self.obj({"error": "资源不存在或预览尚未生成"}, 404)
        except lib.MappingRequired as ex:
            self.obj({"error": str(ex)[:400], "mapping": True}, 422)
        except (ValueError, TypeError, OverflowError) as ex:
            self.obj({"error": str(ex)[:400]}, 400)
        except Exception as ex:
            traceback.print_exc()
            self.obj({"error": str(ex)[:400]}, 500)

    do_GET = do_POST = handle_request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--tailnet", action="store_true", help="仅监听本机 Tailscale IPv4，要求访问密钥")
    parser.add_argument("--actor", action="append", default=[])
    parser.add_argument("--sync", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    lib.ensure_dirs()
    for scene in args.actor:
        lib.add_actor(scene)
    if args.sync or not lib.read(lib.DB)["motions"]:
        if lib.LIBRARY.exists():
            lib.sync()
    if not args.build_only:
        host = home_access.address() if args.tailnet else "127.0.0.1"
        server = StudioServer((host, args.port), Handler)
        if args.tailnet:
            server.home_access = home_access.HomeAccess(
                host, server.server_port, home_access.access_key(lib.DATA)
            )
    worker.start()
    if worker.MAYA and (args.actor or args.sync or args.build_only):
        worker.previews()
    if args.build_only:
        worker.WORK.join()
        print(list(worker.HISTORY))
        return
    record = dict(token=TOKEN, pid=os.getpid(), port=server.server_port)
    if not args.tailnet:
        lib.atomic(CONTROL, record)
    try:
        print(f"Motion Studio http://{host}:{server.server_port}/", flush=True)
        if args.tailnet:
            print(f"访问密钥保存在 {lib.DATA / 'home.key'}", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if not args.tailnet and CONTROL.exists() and lib.read(CONTROL).get("token") == TOKEN:
            CONTROL.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
