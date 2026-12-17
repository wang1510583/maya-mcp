"""Optional direct Tailscale listener. The default loopback app never reads a home key."""

from http.cookies import SimpleCookie, CookieError
import hmac
import ipaddress
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time
from urllib.parse import parse_qs

RANGE = ipaddress.ip_network("100.64.0.0/10")
LIFETIME = 12 * 3600


def address():
    result = subprocess.run(["tailscale", "ip", "-4"], check=True, timeout=8,
                            stdout=subprocess.PIPE, text=True)
    value = ipaddress.ip_address(result.stdout.strip())
    if value not in RANGE:
        raise ValueError("找不到本机的 Tailscale IPv4 地址。")
    return str(value)


def access_key(folder):
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "home.key"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w", encoding="ascii") as out:
            out.write(secrets.token_urlsafe(32) + "\n")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and info.st_mode & 0o077):
        raise ValueError("请将 home.key 设为仅文件所有者可读写的普通文件。")
    value = path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{10,256}", value):
        raise ValueError("home.key 的访问密钥格式不正确。")
    return value


class HomeAccess:
    def __init__(self, host, port, key):
        self.host = host if port == 80 else f"{host}:{port}"
        self.origin = "http://" + self.host
        self.key = key.encode("ascii")
        self.signer = secrets.token_bytes(32)
        self.cookie = "studio_home_" + str(port)

    def allowed(self, peer, headers):
        return (ipaddress.ip_address(peer) in RANGE
                and headers.get("Host") == self.host
                and headers.get("Origin", self.origin) == self.origin
                and headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site"))

    def _ticket(self, peer, until):
        data = f"{peer}|{until}".encode("ascii")
        return str(until) + "." + hmac.digest(self.signer, data, "sha256").hex()

    def authorized(self, headers, peer):
        auth = headers.get("Authorization")
        if auth is not None:
            return secrets.compare_digest(auth.encode(), b"Bearer " + self.key)
        try:
            jar = SimpleCookie(headers.get("Cookie", ""))
            value = jar[self.cookie].value
            until = int(value.partition(".")[0])
            return time.time() < until and secrets.compare_digest(
                value.encode(), self._ticket(peer, until).encode()
            )
        except (KeyError, ValueError, CookieError):
            return False

    def login(self, handler):
        # The credential is sent once in a form body. Only a short-lived,
        # peer-bound ticket goes back to the browser.
        if handler.headers.get("Origin") != self.origin:
            return handler.obj({"error": "请从动序登录页提交"}, 403)
        size = int(handler.headers.get("Content-Length", 0))
        if not 0 < size <= 1024:
            return handler.obj({"error": "无效的登录请求"}, 400)
        fields = parse_qs(handler.rfile.read(size).decode("utf8"), max_num_fields=4)
        key = fields.get("key", [""])[0]
        if not secrets.compare_digest(key.encode(), self.key):
            return self.page(handler, failed=True)
        ticket = self._ticket(handler.client_address[0], int(time.time()) + LIFETIME)
        handler.send_response(303)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Location", "/")
        handler.send_header("Set-Cookie", f"{self.cookie}={ticket}; Path=/; HttpOnly; SameSite=Strict; Max-Age={LIFETIME}")
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    def page(self, handler, failed=False):
        html = Path(__file__).with_name("home_login.html").read_text(encoding="utf8")
        error = "密钥不正确，请重新输入。" if failed else ""
        body = html.replace("{{error}}", error).encode("utf8")
        handler.response(401 if failed else 200, "text/html; charset=utf-8", len(body))
        handler.wfile.write(body)
