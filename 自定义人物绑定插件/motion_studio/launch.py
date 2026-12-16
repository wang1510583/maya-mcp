"""Start or stop only the matching loopback instance. No system-wide installation."""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser

from library import ROOT, DATA, read

CONTROL = DATA / "service.json"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(url, token=None):
    req = urllib.request.Request(
        url, data=token.encode("ascii") if token else None, headers={"X-Studio": "1"}
    )
    with HTTP.open(req, timeout=0.8) as res:
        return json.load(res)


def health(url):
    try:
        result = request(url + "api/health")
        return result if result.get("app") == "motion-studio" else {}
    except (OSError, ValueError, AttributeError):
        return {}


def control():
    try:
        return read(CONTROL)
    except (OSError, ValueError):
        return {}


def run(args):
    existing = control()
    port = existing.get("port", args.port)
    url = "http://127.0.0.1:%d/" % port
    live = health(url)
    if live and live.get("pid") != existing.get("pid"):
        raise RuntimeError("这个端口由另一份动作库占用，请先检查正在运行的服务。")
    if args.stop:
        if not live:
            print("动作库未运行。")
            return
        try:
            request(url + "api/stop", existing["token"])
        except urllib.error.HTTPError as exc:
            raise RuntimeError(json.load(exc).get("error", "无法停止动作库")) from exc
        for _ in range(40):
            if not health(url):
                print("动作库已停止，所有文件保留。")
                return
            time.sleep(0.15)
        raise RuntimeError("服务仍在退出，请稍后再试。")
    if not live:
        if not (ROOT / "dist/index.html").is_file():
            raise RuntimeError(
                "网页构建文件缺失，请先在此文件夹运行 npm ci 和 npm run build。"
            )
        DATA.mkdir(parents=True, exist_ok=True)
        with (DATA / "service.log").open("ab") as out:
            cmd = [
                sys.executable,
                "-u",
                str(ROOT / "server.py"),
                "--port",
                str(args.port),
            ]
            child = subprocess.Popen(
                cmd,
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                env=dict(os.environ, PYTHONUTF8="1"),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        url = "http://127.0.0.1:%d/" % args.port
        for _ in range(80):
            time.sleep(0.14)
            live = health(url)
            if live and live["pid"] == control().get("pid"):
                break
            if child.poll() is not None:
                raise RuntimeError(
                    "启动失败，请检查端口是否被占用。详细信息见 "
                    + str(DATA / "service.log")
                )
        else:
            raise RuntimeError("本机服务启动超时，请查看 " + str(DATA / "service.log"))
    print("动序 · Motion Studio  " + url)
    if not args.no_open:
        webbrowser.open(url, new=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--no-open", action="store_true")
    try:
        run(parser.parse_args())
    except Exception as err:
        print(str(err), file=sys.stderr)
        sys.exit(1)
