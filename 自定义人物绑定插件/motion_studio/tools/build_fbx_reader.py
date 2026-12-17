"""Rebuild fbx_reader with pinned, hash-checked ufbx, never during a file upload.

Windows: run with Python inside an x64 Native Tools Command Prompt (VS 2022).
For disconnected builds pass a folder containing ufbx.c, ufbx.h and LICENSE.
"""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parent
COMMIT = "29903ab594e6c569e41ec1bf683aff23a5356116"  # v0.25.0
FILES = {
    "ufbx.c": "fec0fc4fc19b5448bda73107a55ad3a64f84a05db87137f00d1cb06e77216f97",
    "ufbx.h": "8143498efaf5d79b78366e1c5017cf6a43302b0d3f80837d051530571ba9ce65",
    "LICENSE": "0dd48ebadf52273c736256325c8f078c03c8bb4facee22a4122de0ad3f615391",
}


def build(directory, offline=None):
    for name, sha in FILES.items():
        if offline:
            content = (offline / name).read_bytes()
        else:
            url = f"https://raw.githubusercontent.com/ufbx/ufbx/{COMMIT}/{name}"
            with urlopen(url, timeout=60) as f:
                content = f.read()
        if hashlib.sha256(content).hexdigest() != sha:
            raise SystemExit(f"ufbx hash mismatch: {name}")
        (directory / name).write_bytes(content)
    if (directory / "LICENSE").read_bytes().splitlines() != (
        ROOT / "ufbx-LICENSE.txt"
    ).read_bytes().splitlines():
        raise SystemExit("Please check ufbx-LICENSE.txt")
    shutil.copyfile(ROOT / "fbx_reader.cpp", directory / "fbx_reader.cpp")
    defines = ["UFBX_NO_STDIO", "UFBX_NO_TESSELLATION", "UFBX_NO_SUBDIVISION"]
    if os.name == "nt":
        target = "fbx_reader.exe"
        flags = ["cl", "/nologo", "/O2", "/MT", *("/D" + k for k in defines)]
        commands = [
            [*flags, "/c", "ufbx.c"],
            [
                *flags,
                "/EHsc",
                "/DNOMINMAX",
                "/std:c++17",
                "fbx_reader.cpp",
                "ufbx.obj",
                "/link",
                "/DYNAMICBASE",
                "/NXCOMPAT",
                "/OUT:" + target,
            ],
        ]
    else:
        target = "fbx_reader"
        flags = ["-O2", *("-D" + k for k in defines)]
        commands = [
            ["cc", *flags, "-c", "ufbx.c"],
            ["c++", *flags, "-std=c++17", "fbx_reader.cpp", "ufbx.o", "-o", target],
        ]
    for cmd in commands:
        subprocess.run(cmd, check=True, cwd=directory)
    shutil.copy2(directory / target, ROOT / target)
    print("Built", ROOT / target)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        build(Path(temp), Path(sys.argv[1]) if len(sys.argv) > 1 else None)
