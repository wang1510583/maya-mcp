"""Run the optional workstation acceptance suite in a new disposable catalog."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def main():
    sys.path.insert(0, str(ROOT))
    import library
    import worker

    db = library.read(library.DB)
    names = {m["name"] for m in db["motions"].values() if not m.get("archived")}
    if (
        not {"02", "03", "04"}.issubset(names)
        or len(db["characters"]) != 2
        or not worker.MAYA
    ):
        raise RuntimeError(
            "集成验证使用本机双角色与 02、03、04 动作样本，并需要 Maya 2024。"
        )
    data = Path(tempfile.mkdtemp(prefix="motionstudio-qa-"))
    print("QA", data, flush=True)
    from fbx_fixture import fixture

    (data / "multi.fbx").write_bytes(fixture(takes=("Jump", "Leap"), unit=100.0))
    (data / "manual.fbx").write_bytes(fixture(anonymous=True))
    shutil.copy2(library.DB, data / "library.json")
    for name in ("actors", "motions"):
        shutil.copytree(library.DATA / name, data / name)
    if (library.DATA / "standard").is_dir():
        shutil.copytree(library.DATA / "standard", data / "standard")
    env = dict(
        os.environ,
        MOTION_STUDIO_DATA=str(data),
        MOTION_STUDIO_TEST=str(data),
        PYTHONUTF8="1",
    )

    def run(*args):
        subprocess.run(args, env=env, check=True, cwd=ROOT)

    run(sys.executable, "launch.py", "--no-open", "--port", "8791")
    try:
        run("node", "tests/retarget.mjs")
        run("node", "tests/web.mjs")
        run("node", "tests/expected.mjs")
        run(sys.executable, "tests/verify_fbx.py")
    finally:
        run(sys.executable, "launch.py", "--stop")
    print("PASS", data, flush=True)


if __name__ == "__main__":
    main()
