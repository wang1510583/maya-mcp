"""The Maya user's library address. Credentials stay outside the project."""

import base64
from dataclasses import dataclass, field
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit


def normalize(value):
    """Use a single origin for the browser, API client and Qt receiver."""
    text = value.strip()
    if not text or any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ValueError("请填写服务器地址，例如 100.100.100.10:8787。")
    if "://" not in text:
        text = "http://" + text
    try:
        parsed = urlsplit(text)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ValueError("请检查服务器地址和端口。") from None
    if (
        parsed.scheme not in ("http", "https")
        or not host
        or any(ch in text for ch in "@?#%\\")
        or parsed.path not in ("", "/")
        or parsed.netloc.endswith(":")
        or port == 0
    ):
        raise ValueError("请只填写服务器地址和端口，密钥请填在下方。")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
        if len(host) > 253 or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in host.split(".")
        ):
            raise ValueError("服务器主机名无效。")
    if parsed.scheme == "http":
        if host != "localhost" and not (
            ip and (ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10"))
        ):
            raise ValueError("HTTP 仅支持 Tailscale 数字地址或本机。其他地址请使用 HTTPS。")
        port = port or 8787
    if ip and ip.version == 6:
        host = "[" + str(ip) + "]"
    return parsed.scheme + "://" + host + (":" + str(port) if port else "")


@dataclass(frozen=True)
class Connection:
    url: str = ""
    secret: str = field(default="", repr=False)

    def __post_init__(self):
        if self.url or self.secret:
            object.__setattr__(self, "url", normalize(self.url))
            if not re.fullmatch(r"[A-Za-z0-9_-]{10,256}", self.secret):
                raise ValueError("请填写服务器提供的完整访问密钥。")

    def headers(self):
        headers = {"X-Studio": "1"}
        if self.url:
            headers["Authorization"] = "Bearer " + self.secret
        return headers


def _dpapi(data, url, decrypt=False):
    """Per-user Windows DPAPI, bound to the exact destination origin."""
    import ctypes as ct
    from ctypes import wintypes as wt

    class Blob(ct.Structure):
        _fields_ = [("size", wt.DWORD), ("data", ct.c_void_p)]

    def blob(raw):
        return Blob(len(raw), ct.cast(ct.create_string_buffer(raw), ct.c_void_p))

    crypt = ct.WinDLL("crypt32", use_last_error=True)
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    op = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    ptr = ct.POINTER(Blob)
    op.argtypes = [ptr, ct.c_void_p, ptr, ct.c_void_p, ct.c_void_p, wt.DWORD, ptr]
    op.restype = wt.BOOL
    kernel.LocalFree.argtypes = [ct.c_void_p]
    kernel.LocalFree.restype = ct.c_void_p
    result = Blob()
    if not op(blob(data), None, blob(url.encode("utf8")), None, None, 1, result):
        raise ct.WinError(ct.get_last_error())
    try:
        return ct.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


def _path():
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".config")
    return root / "MotionStudio" / "maya-connection.json"


def _stored():
    # Disposable Maya batch jobs must never use an artist's remote catalog.
    if os.environ.get("MOTION_STUDIO_DATA"):
        return {}
    try:
        return json.loads(_path().read_bytes())
    except FileNotFoundError:
        return {}


def _decode(state):
    url = normalize(state["url"])
    encrypted = base64.b64decode(state["credential"], validate=True)
    return Connection(url, _dpapi(encrypted, url, decrypt=True).decode("ascii"))


def load():
    state = _stored()
    if not state or state.get("mode") == "local":
        return Connection()
    return _decode(state)


def remembered():
    """Load a previous origin/key for the settings dialog only."""
    try:
        state = _stored()
        return _decode(state) if state.get("url") else None
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return None


def save(target, *, remembered=None):
    """Choose a library and optionally retain a verified remote when local."""
    remote = target if target.url else remembered
    if remote and remote.url and os.name != "nt":
        raise ValueError("远程密钥保存功能需要 Windows 用户加密。")
    record = {"mode": "remote" if target.url else "local"}
    if remote and remote.url:
        credential = _dpapi(remote.secret.encode("ascii"), remote.url)
        record.update(url=remote.url, credential=base64.b64encode(credential).decode("ascii"))
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            json.dump(record, f)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
