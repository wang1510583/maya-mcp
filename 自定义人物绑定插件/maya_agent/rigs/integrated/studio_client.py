"""Motion Studio client. Local launch or an explicitly configured remote."""

import gzip
import io
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.parse import quote, urlsplit

from . import studio_connection as settings

STUDIO = Path(__file__).resolve().parents[3] / "motion_studio"
DATA = Path(os.environ.get("MOTION_STUDIO_DATA") or STUDIO / ".local")
LIMIT = 64 * 1024 * 1024
try:
    current = settings.load()
except (OSError, KeyError, ValueError, TypeError, AttributeError):
    # Never fall back to a different library if a saved key cannot be read.
    current = None


def active():
    if current is None:
        raise ValueError("无法读取已保存的连接，请重新打开「连接设置」。")
    return current


def endpoint():
    try:
        record = json.loads((DATA / "service.json").read_bytes())
        return int(record["port"]), int(record["pid"])
    except (OSError, KeyError, TypeError, ValueError):
        return 8787, None


def base_url(target=None):
    return (target or active()).url or "http://127.0.0.1:%d" % endpoint()[0]


def call(route, body=None, filename=None, timeout=40, *, target=None):
    target = target or active()
    url = urlsplit(base_url(target))
    transport = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    connection = transport(url.hostname, url.port, timeout=timeout)
    headers = target.headers()
    if filename:
        headers["X-Filename"] = quote(filename, safe="")
    elif body is not None:
        body = json.dumps(
            body, allow_nan=False, ensure_ascii=False, separators=(",", ":")
        ).encode()
        headers["Content-Type"] = "application/json"
    if body and len(body) > LIMIT:
        raise ValueError("单次传输上限为 64 MB。")
    try:
        connection.request(
            "POST" if body is not None else "GET", "/api/" + route, body, headers
        )
        reply = connection.getresponse()
        if reply.status in (401, 403):
            raise ValueError("动作库拒绝访问，请检查访问密钥和网络权限。")
        raw = reply.read(128 * 1024 * 1024 + 1)
        if reply.getheader("Content-Encoding") == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                raw = stream.read(128 * 1024 * 1024 + 1)
        if len(raw) > 128 * 1024 * 1024:
            raise ValueError("动作过大，请拆分后导入。")
        if reply.status == 404 and route.startswith(("maya/", "native/")):
            raise ValueError("未找到动作或接口，请刷新并检查动序服务版本。")
        if reply.getheader("Content-Type", "").split(";")[0] != "application/json":
            raise ValueError("服务返回的数据格式无效，请检查服务器地址。")
        data = json.loads(raw)
        if reply.status != 200:
            raise ValueError(data.get("error", "动作库请求失败"))
        return data
    finally:
        connection.close()


def probe(target, timeout=5):
    info = call("health", timeout=timeout, target=target)
    if not isinstance(info, dict) or info.get("app") != "motion-studio":
        raise ValueError("目标地址未运行动序服务。")
    if target.url:
        version = str(info.get("version", ""))
        if not re.fullmatch(r"\d+\.\d+\.\d+", version) or tuple(map(int, version.split("."))) < (1, 8, 0):
            raise ValueError("远程连接需要动序服务器 1.8.0 或更高版本。")
    else:
        _, pid = endpoint()
        if not pid or info.get("pid") != pid:
            raise ValueError("本机动作库进程未匹配。")
    return info


def online(target=None):
    try:
        target = target or active()
        probe(target, timeout=4 if target.url else 0.7)
        return True
    except (OSError, ValueError, http.client.HTTPException):
        return False


def connect(target=None):
    target = target or active()
    if target.url:
        probe(target)
    elif not online(target):
        launcher = STUDIO / "launch.py"
        if not launcher.is_file():
            raise ValueError("请将 motion_studio 与 maya_agent 放在同一个插件目录。")
        executable = shutil.which("python.exe") or shutil.which("python")
        if not executable:
            raise ValueError("请先双击 motion_studio 下的启动动作库.cmd。")
        env = dict(os.environ)
        for key in ("PYTHONPATH", "PYTHONHOME", "MAYA_SCRIPT_PATH"):
            env.pop(key, None)
        subprocess.Popen(
            [executable, str(launcher), "--no-open"],
            cwd=str(STUDIO),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for _ in range(50):
            time.sleep(0.12)
            if online(target):
                break
        else:
            raise ValueError("服务未启动，请检查 motion_studio/.local/service.log。")
    return base_url(target) + "/"


def configure(target, *, persist=True):
    """Switch only after validating the selected server and access key."""
    global current
    connect(target)
    if persist:
        settings.save(target, remembered=None if target.url else settings.remembered())
    current = target


def catalog():
    connect()
    return call("library")


def identifier(key):
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{24}", key):
        raise ValueError("动作编号无效。")
    return key


def upload(raw, name):
    if not online():
        raise ValueError("动作库未连接，请刷新或检查连接设置。")
    result = call("upload", raw, name)
    if (
        name.lower().endswith(".rigmotion")
        and hashlib.sha256(raw).hexdigest()[:24] != result["id"]
    ):
        raise ValueError("动作库回传文件校验失败。")
    try:
        call("prepare", {})
    except (ValueError, OSError, http.client.HTTPException) as ex:
        result["warning"] = "动作已入库，预览任务需要重新提交。" + str(ex)
    return result


def send_native(root, name, people_only):
    from . import motion_library as ml

    name = name.strip()
    if (
        not name
        or len(name) > 150
        or any(ch in '/\\:*?"<>|' or ord(ch) < 32 for ch in name)
    ):
        raise ValueError("请填写有效的动作名称。")
    clip = ml.capture(root, people_only=people_only, system_fallback=True)
    # Older rigs have extra solver-offset channels. Keep them in the file
    # for a reversible same-layout import without forcing them on newer rigs.
    offsets = {k: v for k, v in clip["tracks"].items() if legacy_offset(k)}
    if offsets:
        clip["studioRigOffsets"] = offsets
        clip["tracks"] = {k: v for k, v in clip["tracks"].items() if k not in offsets}
    raw = json.dumps(
        clip, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    return upload(raw, name + ".rigmotion")


def legacy_offset(k):
    return (
        k.startswith(("leg_", "arm_"))
        and ".animationOffset" in k
        or k.startswith("ik/wrist_")
        and (".ikOffset" in k or "/offset" in k)
    )


def native(root, row, people_only):
    from . import motion_library as ml

    clip = call("native/" + identifier(row["id"]))
    skip = ("generic/", "generic_", "mode/generic_") if people_only else ()
    for field in ("orders", "tracks", "reference"):
        clip[field] = {
            k: v for k, v in clip[field].items() if not k.startswith(tuple(skip))
        }
    old = clip.get("studioRigOffsets", {})
    if not old and isinstance(clip.get("legacySource"), dict):
        old = clip["legacySource"].get("rigOffsets", {})
    for key, track in old.items():
        if legacy_offset(key):
            clip["tracks"][key] = track
    if "tickEncoding" not in clip:
        keys = [
            k
            for tr in clip["tracks"].values()
            for k in tr.get("curve", {}).get("keys", [])
        ]
        if keys and all(len(k) == 12 and k[11] is bool(k[0]) for k in keys):
            for k in keys:
                k[11] = False
    count, details = ml.preview(root, clip, people_only)
    return clip, count, details
