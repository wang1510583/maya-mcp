"""Serialize native work so only one Maya batch/license runs at a time."""

from collections import deque
import gzip
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import threading
import time

from library import (
    DATA,
    DB,
    JOBS,
    LOCK,
    OUTPUTS,
    ROOT,
    STANDARD,
    actor_dir,
    atomic,
    fbx_importer,
    identifier,
    motion_path,
    needs_rotation_scan,
    now,
    read,
    require,
    scene_stamp,
    standard_path,
    text,
)


def find_maya():
    places = [os.environ.get("MOTION_STUDIO_MAYA"), shutil.which("maya.exe")]
    if os.name == "nt":
        import winreg

        for year in (2024, 2023, 2022):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    rf"SOFTWARE\Autodesk\Maya\{year}\Setup\InstallPath",
                ) as k:
                    places.append(
                        Path(winreg.QueryValueEx(k, "MAYA_INSTALL_LOCATION")[0])
                        / "bin/maya.exe"
                    )
            except OSError:
                pass
    return next((str(p) for p in places if p and Path(p).is_file()), None)


MAYA = find_maya()
HISTORY = deque(maxlen=1024)
WORK = queue.Queue()
PENDING = set()
STOPPING = False


def cache_file(actor, key, row=None):
    if row is None:
        row = read(DB)["motions"].get(key, {})
    # Keep existing previews when the one-time rotation scan found no
    # artifacts. Use the standard track hash for corrected variants.
    suffix = "." + STANDARD + ".stride4" if row.get("sourceFormat") == "fbx" else ""
    meta = row.get("canonical", {})
    if suffix and meta.get("rotationRepairs"):
        suffix += "." + identifier(meta["sha256"])[:16]
    return actor_dir(actor) / (identifier(key) + suffix + ".gz")


def actor_state(actor, motions):
    directory = actor_dir(actor)
    ready = (directory / "model.json.gz").is_file()
    clean = {k: v for k, v in actor.items() if k not in ["file", "stamp", "fingerprint", "nativeSources","asset","sourceHash","poseDelta"]}
    try:
        stale = scene_stamp(Path(actor["file"])) != actor["stamp"]
    except (OSError, KeyError):
        stale = not actor.get("sourceFormat")
    return dict(
        **clean,
        originalFBX=(actor.get("asset") or {}).get("filename"),
        textureCount=len((actor.get("asset") or {}).get("textures", [])),
        missingTextures=(actor.get("asset") or {}).get("missing", []),
        stale=stale,
        ready=ready,
        clips=[
            k for k, m in motions.items() if ready and cache_file(actor, k, m).is_file()
        ],
    )


def launch(jobdir, job, task):
    jobdir.mkdir(parents=True, exist_ok=True)
    spec = jobdir / "job.json"
    log = jobdir / "events.log"
    atomic(spec, dict(**job, log=str(log)))
    mel = jobdir / "start.mel"
    mel.write_text(
        "python(\"import os, runpy;runpy.run_path(os.environ['MOTION_STUDIO_WORKER'],run_name='__main__')\");\n",
        encoding="ascii",
    )
    env = dict(
        os.environ,
        MAYA_APP_DIR=str(DATA / "maya-batch"),
        MAYA_SKIP_USERSETUP_PY="1",
        MAYA_DISABLE_CIP="1",
        MAYA_DISABLE_CER="1",
        MAYA_DISABLE_ADP="1",
        MAYA_DISABLE_OPENCL="1",
        MAYA_ENABLE_LEGACY_VIEWPORT="1",
        MOTION_STUDIO_JOB=str(spec),
        MOTION_STUDIO_WORKER=str(ROOT / "tools/native_cache.py"),
    )
    for key in ("PYTHONPATH", "PYTHONHOME", "MAYA_SCRIPT_PATH"):
        env.pop(key, None)
    Path(env["MAYA_APP_DIR"]).mkdir(exist_ok=True)
    with (jobdir / "maya.log").open("wb") as f:
        proc = subprocess.Popen(
            [MAYA, "-batch", "-noAutoloadPlugins", "-script", mel.as_posix()],
            cwd=str(jobdir),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=env,
            stdout=f,
            stderr=subprocess.STDOUT,
        )
        started = time.monotonic()
        while proc.poll() is None:
            if time.monotonic() - started > max(300, 120 * task["total"]):
                proc.kill()
                proc.wait()
                raise RuntimeError("Maya 后台处理超时，请检查本机授权和场景。")
            if log.exists():
                task["progress"] = max(0, len(log.read_bytes().splitlines()))
            time.sleep(0.4)
    events = (
        [json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
        if log.exists()
        else []
    )
    names = read(DB)["motions"]
    errors = [
        (names.get(e["clip"], {}).get("name", e["clip"]) + " · " if "clip" in e else "")
        + e["error"]
        for e in events
        if e.get("error")
    ]
    if not events or not events[-1].get("done"):
        errors.append("Maya 未正常完成任务，请检查本机 Maya 安装和任务日志。")
    if errors:
        raise ValueError("\n".join(errors[:6]))


def run_task(task):
    jobdir = JOBS / task["id"]
    if task["kind"] == "standard":
        importer = fbx_importer()
        errors = []
        for i, key in enumerate(task["inputs"]):
            task["progress"] = i
            row = read(DB)["motions"][key]
            try:
                importer.ensure_standard(row, upgrade=True)
                previews(clip_id=key, cached_only=True)
            except (OSError, KeyError, ValueError, RuntimeError) as exc:
                errors.append(row["name"] + " · " + str(exc))
        if errors:
            raise ValueError("\n".join(errors[:6]))
    elif task["kind"] == "preview":
        db = read(DB)
        actor = db["characters"][task["actor"]]
        require(
            actor["revision"] == task["revision"], "角色版本已更改，请重新生成预览。"
        )
        loc = actor_dir(actor)
        loc.mkdir(exist_ok=True, parents=True)
        job = {"scene": actor.get("file"), "motions": []}
        imported, errors, adapted = [], [], []
        if task["model"] or not (loc / "model.json.gz").exists():
            job["model"] = str(loc / "model.json.gz")
        for key in task["inputs"]:
            row = db["motions"][key]
            if row.get("sourceFormat") == "fbx":
                imported.append(row)
                continue
            if actor.get("sourceFormat") in ("fbx", "cache"):
                adapted.append(row)
                continue
            job["motions"].append(
                dict(
                    id=key,
                    source=str(motion_path(row)),
                    cache=str(cache_file(actor, key, row)),
                )
            )
        if job["motions"] or "model" in job:
            try:
                scene = Path(actor["file"])
                require(
                    scene.is_file() and scene_stamp(scene) == actor["stamp"],
                    "绑定源场景已变化或不可用，请从角色菜单重新载入该文件。已有缓存可继续播放。",
                )
                launch(jobdir, job, task)
            except (OSError, ValueError, RuntimeError) as exc:
                if not imported or not (loc / "model.json.gz").is_file():
                    raise
                errors.append(str(exc))
        source_actor = dict(actor, revision=1) if actor.get("poseDelta") else actor
        if adapted:
            import actor_preview
            model = fbx_importer().actor_model(source_actor)
            for index, row in enumerate(adapted):
                task["progress"] = index
                try:
                    path = cache_file(actor, row["id"], row)
                    actor_preview.write_preview(row, model, path)
                    if actor.get("poseDelta"):
                        import actor_import
                        actor_import.pose_preview(path, actor["poseDelta"])
                except actor_preview.MissingSource as e:
                    task.setdefault("skipped", []).append(row["name"] + " · " + str(e))
                except (ValueError, RuntimeError, OSError, KeyError, TypeError, IndexError) as exc:
                    errors.append(row["name"] + " · " + str(exc))
        if imported:
            # Never pass uploaded FBX data to Maya or execute scene scripts.
            importer = fbx_importer()
            model = importer.actor_model(source_actor)
            for index, row in enumerate(imported):
                task["progress"] = task["total"] - len(imported) + index
                try:
                    if needs_rotation_scan(row):
                        row, _ = importer.ensure_standard(row, upgrade=True)
                    path = cache_file(actor, row["id"], row)
                    importer.write_preview(row, model, path)
                    if actor.get("poseDelta"):
                        import actor_import
                        actor_import.pose_preview(path, actor["poseDelta"])
                except (
                    KeyError,
                    ValueError,
                    TypeError,
                    OSError,
                    RuntimeError,
                    IndexError,
                ) as exc:
                    errors.append(row["name"] + " · " + str(exc))
        if errors:
            raise ValueError("\n".join(errors[:6]))
    else:
        dest = OUTPUTS / (task["id"] + ".fbx")
        job = dict(export=str(dest), input=str(jobdir / "frames.json"))
        launch(jobdir, job, task)
        require(dest.is_file() and dest.stat().st_size > 1024, "FBX 导出失败。")
        (jobdir / "frames.json").unlink(missing_ok=True)


def consume():
    while True:
        task = WORK.get()
        try:
            task["status"] = "running"
            run_task(task)
            task.update(status="done", progress=task["total"])
        except Exception as exc:
            task.update(status="failed", error=str(exc)[:800])
        finally:
            with LOCK:
                for key in task["inputs"]:
                    PENDING.discard((task["actor"], key))
                if task.get("model"):
                    PENDING.discard((task["actor"], "model"))
                task["updated"] = now()
                try:
                    atomic(JOBS / task["id"] / "status.json", task)
                except OSError:
                    pass
            WORK.task_done()


def enqueue(task):
    require(not STOPPING, "本机服务正在退出")
    require(
        MAYA or task.get("offline"),
        "当前机器没有找到 Maya 2024，无法生成新缓存或导出 FBX。已缓存的内容可继续使用。",
    )
    task.update(status="queued", progress=0, updated=now())
    atomic(JOBS / task["id"] / "status.json", task)
    HISTORY.appendleft(task)
    WORK.put(task)
    return task["id"]


def previews(actor_id=None, clip_id=None, force=False, cached_only=False, include=None):
    ids = []
    with LOCK:
        db = read(DB)
        if actor_id:
            require(actor_id in db["characters"], "找不到角色")
        native = None
        for key, actor in db["characters"].items():
            if actor.get("archived") or (actor_id and actor_id != key):
                continue
            ready = (actor_dir(actor) / "model.json.gz").is_file()
            if cached_only and not ready:
                continue
            portable = actor.get("sourceFormat") in ("fbx", "cache")
            if portable and native is None:
                import actor_preview
                native = actor_preview.available()
            inputs = [
                k
                for k, m in db["motions"].items()
                if (not clip_id or k == clip_id)
                and (include is None or k in include)
                and not m.get("archived")
                and ((not portable and (MAYA or force))
                     or (ready and (m.get("sourceFormat") == "fbx"
                         or (portable and k in native and k not in actor.get("nativeSources", [])))))
                and (
                    force
                    or not cache_file(actor, k, m).exists()
                    or needs_rotation_scan(m)
                )
                and (key, k) not in PENDING
            ]
            model = (
                not portable and (not ready or (force and not clip_id))
                and (key, "model") not in PENDING
                and bool(MAYA or force)
            )
            if not (model or inputs):
                continue
            task = dict(
                id=secrets.token_hex(10),
                name=actor["name"],
                actor=key,
                revision=actor["revision"],
                kind="preview",
                inputs=inputs,
                model=model,
                offline=ready
                and not model
                and (portable or all(db["motions"][i].get("sourceFormat") == "fbx" for i in inputs)),
                total=len(inputs) + int(model),
            )
            ids.append(enqueue(task))
            PENDING.update((key, k) for k in inputs + (["model"] if model else []))
    return ids


def tangent_guides(guides, frames, bone_count):
    """Validate only numeric interpolation samples against the server skeleton."""
    import array
    import base64
    import math

    if guides is None:
        return
    message = "骨骼曲线的帧间数据无效"
    require(isinstance(guides, dict) and frames > 1, message)
    bones = guides.get("bones")
    require(
        isinstance(bones, list)
        and 0 < len(bones) <= bone_count
        and all(type(j) is int and 0 <= j < bone_count for j in bones)
        and len(set(bones)) == len(bones),
        message,
    )
    times = guides.get("times")
    require(isinstance(times, list) and len(times) == frames - 1, message)
    for pair in times:
        require(
            isinstance(pair, list)
            and len(pair) == 2
            and all(type(v) in (int, float) and 0.05 <= v <= 0.95 for v in pair)
            and pair[1] - pair[0] >= 0.08,
            message,
        )
    values = guides.get("values")
    require(isinstance(values, str), message)
    points = array.array("f")
    points.frombytes(base64.b64decode(values, validate=True))
    require(
        len(points) == 14 * len(bones) * (frames - 1)
        and all(math.isfinite(v) and abs(v) < 1e8 for v in points),
        message,
    )
    return dict(bones=bones, times=times, values=values)


def export_fbx(obj):
    import base64
    import array
    import math

    actor = obj["actor"]
    if actor == "standard":
        from standard_rig import humanoid

        bones = humanoid()["bones"]
    else:
        record = read(DB)["characters"][identifier(actor)]
        with gzip.open(actor_dir(record) / "model.json.gz") as fp:
            bones = json.load(fp)["bones"]
    n = obj["frames"]
    rate = obj["fps"]
    require(
        type(n) is int and 1 <= n <= 36001 and rate in [24, 25, 30, 48, 50, 60],
        "时长或帧率无效",
    )
    values = array.array("f")
    values.frombytes(base64.b64decode(obj["values"], validate=True))
    require(
        len(values) == n * len(bones) * 10
        and all(math.isfinite(x) and abs(x) < 1e8 for x in values),
        "骨骼帧数据不完整",
    )
    guides = tangent_guides(obj.get("guides"), n, len(bones))
    key = secrets.token_hex(10)
    with LOCK:
        require(MAYA and not STOPPING, "当前无法启动 Maya 后台。")
        label = text(obj["name"], 200)
        atomic(
            JOBS / key / "frames.json",
            dict(bones=bones, frames=n, fps=rate, values=obj["values"], guides=guides),
        )
        return enqueue(
            dict(id=key, name=label, actor=actor, kind="fbx", inputs=[], total=1)
        )


def start():
    # Do not automatically rerun Maya after a crash or license interruption.
    records = []
    for path in JOBS.glob("*/status.json"):
        try:
            row = read(path)
            if identifier(row["id"]) != path.parent.name:
                continue
            if row["status"] in ("queued", "running"):
                row.update(status="failed", error="服务曾中断，请重新提交此任务。")
                atomic(path, row)
            if (
                row["kind"] == "fbx"
                and row["status"] == "done"
                and not (OUTPUTS / (row["id"] + ".fbx")).exists()
            ):
                continue
            records.append(row)
        except (KeyError, OSError, TypeError, ValueError):
            continue
    HISTORY.extend(sorted(records, key=lambda r: -r.get("updated", 0))[:512])
    threading.Thread(target=consume, name="native-worker", daemon=True).start()
    # Upgrade existing FBX entries by ID, retaining edits, project links and
    # the original file. This job uses no Maya license or open scene.
    catalog = read(DB)
    pending = [
        k
        for k, row in catalog["motions"].items()
        if row.get("sourceFormat") == "fbx"
        and not row.get("archived")
        and (
            row.get("canonical", {}).get("format") != STANDARD
            or not standard_path(k).is_file()
            or needs_rotation_scan(row)
        )
    ]
    # Existing standard tracks already carry the full pelvis world motion.
    # Refresh just the derived FBX previews when the solver changes.
    refresh = {
        key
        for key, row in catalog["motions"].items()
        if row.get("sourceFormat") == "fbx" and not row.get("archived")
    }.difference(pending)
    if refresh:
        previews(cached_only=True, include=refresh)
    if pending:
        enqueue(
            dict(
                id=secrets.token_hex(10),
                name="更新 FBX 标准动作与旋转插值",
                actor="standard",
                kind="standard",
                inputs=pending,
                total=len(pending),
                offline=True,
            )
        )


if __name__ == "__main__":
    from library import ensure_dirs

    ensure_dirs()
    start()
    print(MAYA, previews(), flush=True)
    WORK.join()
    print(list(HISTORY), flush=True)
