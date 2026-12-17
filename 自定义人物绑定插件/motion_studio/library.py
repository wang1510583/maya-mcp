"""Local, copy-on-import catalog. No mutation of Maya scenes or source clips."""

import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("MOTION_STUDIO_DATA") or ROOT / ".local").resolve()
MOTIONS = DATA / "motions"
ACTORS = DATA / "actors"
OUTPUTS = DATA / "exports"
JOBS = DATA / "jobs"
PROJECTS = DATA / "projects"
DB = DATA / "library.json"
LIBRARY = Path(
    os.environ.get("RIG_MOTION_DIR") or Path.home() / "Documents/maya/RigMotions"
)
LOCK = threading.RLock()
CATEGORIES = [
    "基础运动",
    "跳跃与越障",
    "战斗动作",
    "受击与受控",
    "交互与载具",
    "社交表情",
    "局外与过场",
]
SUBCATEGORIES = {
    "基础运动": ["待机", "走", "跑", "转身"],
    "跳跃与越障": ["跳跃", "攀爬"],
    "战斗动作": ["普攻", "技能", "闪避"],
    "受击与受控": ["受击", "倒地"],
    "交互与载具": ["交互", "骑乘"],
    "社交表情": ["挥手", "表情"],
    "局外与过场": ["展示", "过场"],
}
SEP = " / "
TANGENTS = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 27, 28, 29}
FPS = dict(film=24, game=15, pal=25, ntsc=30, show=48, palf=50, ntscf=60)
ID = re.compile("[a-f0-9]{16,64}")
MAX_BYTES = 64 * 1024 * 1024
STANDARD = "motion-studio-humanoid-a1"
INTERPOLATION = 1


def require(flag, message):
    if not flag:
        raise ValueError(message)


def now():
    return int(time.time() * 1000)


def identifier(s):
    require(isinstance(s, str) and ID.fullmatch(s), "编号无效")
    return s


def text(s, limit=90):
    require(
        isinstance(s, str)
        and 0 < len(s.strip()) <= limit
        and not re.search(r"[\x00-\x1f]", s),
        "名称为空、过长或含无效字符",
    )
    return s.strip()


def read(path):
    return json.loads(path.read_bytes())


def atomic(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    raw = (
        obj
        if isinstance(obj, bytes)
        else json.dumps(
            obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
    )
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        # Windows indexing or a concurrent, short-lived reader can hold the
        # old catalog open. Keep the replacement atomic, even on a retry.
        for delay in (0.01, 0.03, 0.08, 0.16, None):
            try:
                os.replace(tmp, path)
                break
            except PermissionError as e:
                if delay is None or getattr(e, "winerror", None) not in (5, 32):
                    raise
                time.sleep(delay)
    finally:
        Path(tmp).unlink(missing_ok=True)


def ensure_dirs():
    for d in (MOTIONS, ACTORS, PROJECTS, JOBS, OUTPUTS):
        d.mkdir(parents=True, exist_ok=True)
    if not DB.exists():
        categories = [
            item
            for k in CATEGORIES
            for item in [k] + [k + SEP + v for v in SUBCATEGORIES[k]]
        ]
        atomic(DB, dict(characters={}, motions={}, categories=categories, version=2))
    else:
        db = read(DB)
        if db.get("version", 1) < 2:
            db["categories"] = [
                item
                for k in db["categories"]
                for item in [k] + [k + SEP + v for v in SUBCATEGORIES.get(k, [])]
            ]
            db["version"] = 2
            atomic(DB, db)


def guess_category(name):
    n = name.lower()
    if re.match(r"^(?:attack|atk|普攻|普通攻击)[_ .-]*\d*$", n):
        return "战斗动作" + SEP + "普攻"
    for parent, rows in SUBCATEGORIES.items():
        for child in rows:
            if child in n:
                return parent + SEP + child
    for alias, child in [
        ("walk", "走"),
        ("idle", "待机"),
        ("sprint", "跑"),
        ("run", "跑"),
        ("turn", "转身"),
    ]:
        if alias in n:
            return "基础运动" + SEP + child
    for category, pattern in zip(
        CATEGORIES,
        [
            r"walk|move|sprint|idle|run|locomotion|疾跑|行走|走路|站立|待机|转身|奔跑",
            r"jump|vault|climb|跳|翻越|攀爬",
            r"attack|skill|shoot|combat|攻击|战斗|技能|挥击",
            r"hit|hurt|fall|受击|倒地",
            r"interact|drive|交互|骑乘",
            r"emote|wave|表情|挥手|招手",
            r"lobby|cinema|过场|展示",
        ],
    ):
        if re.search(pattern, n):
            return category
    return "未分类"


def describe(clip):
    require(
        isinstance(clip, dict) and clip.get("format") == "integrated-motion-1",
        "仅支持自定义绑定的 .rigmotion 文件",
    )
    for field in ["tracks", "orders", "reference", "contact"]:
        require(isinstance(clip.get(field), dict), "动作文件缺少 " + field)
    for field in ["linear", "angle", "time"]:
        require(isinstance(clip.get(field), str), "动作文件缺少 " + field)
    unit = clip["time"]
    fps = FPS.get(unit) or (
        float(unit[:-3]) if re.fullmatch(r"[\d.]+fps", unit) else None
    )
    require(fps and 0 < fps <= 6000, "不支持的帧率 " + unit)
    curves = keys = 0
    times = set()
    events = []

    def finite(v):
        return type(v) in (int, float) and math.isfinite(v) and abs(v) < 1e14

    for name, row in clip["tracks"].items():
        require(
            isinstance(row, dict)
            and isinstance(row.get("type"), str)
            and re.fullmatch(r"[\w/]+(?:\.[\w]+)?", name),
            "通道无效 " + str(name)[:40],
        )
        if "curve" not in row:
            v = row.get("value")
            require(finite(v) or isinstance(v, bool), "通道数值无效 " + name)
            continue
        cr = row["curve"]
        require(
            isinstance(cr, dict)
            and cr.get("kind") in ("animCurveTA", "animCurveTL", "animCurveTU")
            and type(cr.get("weighted")) is bool
            and cr.get("pre") in (0, 1, 3, 4, 5)
            and cr.get("post") in (0, 1, 3, 4, 5),
            "曲线设置无效 " + name,
        )
        vals = cr.get("keys")
        require(isinstance(vals, list) and len(vals), "缺少关键帧 " + name)
        prev = None
        curves += 1
        for key in vals:
            require(
                isinstance(key, list)
                and len(key) == 12
                and all(finite(v) for v in key[:8])
                and all(type(t) is int and t in TANGENTS for t in key[2:4])
                and all(isinstance(v, bool) for v in key[8:])
                and (prev is None or prev[0] < key[0]),
                "关键帧无效 " + name,
            )
            keys += 1
            times.add(key[0])
            if (
                name.startswith("mode/")
                and prev is not None
                and (prev[1] >= 0.5) != (key[1] >= 0.5)
            ):
                events.append(
                    {"key": name[5:], "tick": key[0], "value": int(key[1] >= 0.5)}
                )
            prev = key
    require(times, "没有可播放的关键帧")
    start, end = min(times), max(times)
    for e in events:
        e["time"] = (e.pop("tick") - start) / 6000
    return dict(
        curves=curves,
        keys=keys,
        times=[(v - start) / 6000 for v in sorted(times)],
        duration=(end - start) / 6000,
        start=start * fps / 6000,
        fps=fps,
        frames=round((end - start) * fps / 6000, 4),
        events=sorted(events, key=lambda e: e["time"]),
        standard=bool(clip.get("standardPose")),
        controls=len(clip["orders"]),
        version=str(clip.get("version", "—"))[:20],
    )


class MappingRequired(ValueError):
    """Valid FBX file that needs an explicit human joint assignment."""


def fbx_importer():
    # A machine set up only for Maya clips can still use the native library.
    try:
        import fbx_motion
    except ImportError as e:
        raise ValueError("FBX 导入需要 NumPy，请按说明安装 requirements.txt") from e
    return fbx_motion


def motion_path(row):
    if row.get("sourceFormat") == "fbx":
        return MOTIONS / (identifier(row["fbx"]["source"]) + ".fbx")
    return MOTIONS / (identifier(row["id"]) + ".rigmotion")


def needs_rotation_scan(row):
    return (
        row.get("sourceFormat") == "fbx"
        and row.get("canonical", {}).get("interpolation", 0) < INTERPOLATION
        and motion_path(row).is_file()
    )


def standard_path(key):
    return DATA / "standard" / (identifier(key) + "." + STANDARD + ".npz")


def import_motions(raw, name, category=None, config=None):
    require(len(raw) <= MAX_BYTES, "文件超过 64 MB")
    name = text(name, 240)
    extension = Path(name).suffix.lower()
    require(extension in (".rigmotion", ".fbx"), "请选择 .rigmotion 或 .fbx 动作文件")
    text(Path(name).stem, 160)
    if extension == ".fbx":
        return fbx_importer().import_file(raw, name, category, config)
    key = hashlib.sha256(raw).hexdigest()[:24]
    entries = [(key, describe(json.loads(raw.decode("utf8"))))]
    return register_import(raw, name, category, config, entries, None, {})


def register_import(raw, name, category, config, entries, preset, staged):
    extension = Path(name).suffix.lower()
    label = text(Path(name).stem, 160)
    with LOCK:
        catalog = read(DB)
        records = catalog["motions"]
        existing = {r["name"].lower() for r in records.values()}
        category = category or guess_category(label)
        if category not in catalog["categories"]:
            parent = category.split(SEP)[0]
            category = parent if parent in catalog["categories"] else "未分类"
        created = []
        for key, meta in entries:
            if key in records:
                continue
            stem = label
            if len(entries) > 1:
                stem = label[:82] + " · " + meta["fbx"]["takeName"]
            unique, i = stem, 2
            while unique.lower() in existing:
                unique = f"{stem[:150]} ({i})"
                i += 1
            existing.add(unique.lower())
            records[key] = dict(
                id=key,
                name=unique,
                original=Path(name).name,
                created=now(),
                category=category,
                favorite=False,
                tags=[],
                bytes=len(raw),
                **meta,
            )
            created.append(key)
        keys = [key for key, _ in entries]
        # Every take and every mapping shares one byte-for-byte copy.
        path = motion_path(records[keys[0]])
        for key, (descriptor, file) in staged.items():
            atomic(standard_path(key), file.read_bytes())
            records[key].update(standard=True, canonical=descriptor)
        if not path.exists() or path.read_bytes() != raw:
            atomic(path, raw)
        if preset:
            catalog.setdefault("fbxMaps", {})[entries[0][1]["fbx"]["skeleton"]] = preset
        forget = (
            extension == ".fbx"
            and config
            and config.get("roles")
            and config.get("remember") is False
        )
        if forget:
            catalog.get("fbxMaps", {}).pop(entries[0][1]["fbx"]["skeleton"], None)
        if created or preset or forget or staged:
            atomic(DB, catalog)
        return dict(
            id=(created or keys)[0], ids=keys, added=bool(created), count=len(created)
        )


def add_motion(raw, name, category=None):
    result = import_motions(raw, name, category)
    return result["id"], result["added"]


def sync(folder=LIBRARY, include_fbx=False):
    require(folder.is_dir(), "未找到 Maya 动作库目录，请手动选择目录或拖入动作。")
    added = 0
    warnings = []
    categories = read(DB)["categories"]
    for current, dirs, files in os.walk(folder, followlinks=False):
        here = Path(current)
        rel = here.relative_to(folder).parts
        dirs[:] = sorted(
            n
            for n in dirs
            if len(rel) < 2
            and not n.startswith(".")
            and not (here / n).is_symlink()
            and (here / n).resolve().is_relative_to(folder.resolve())
            and (here / n).resolve()
            not in (DATA, MOTIONS, ACTORS, PROJECTS, JOBS, OUTPUTS)
        )
        for filename in sorted(files):
            path = here / filename
            if (
                path.suffix.lower()
                not in ((".rigmotion", ".fbx") if include_fbx else (".rigmotion",))
                or not path.is_file()
                or path.is_symlink()
            ):
                continue
            try:
                require(path.stat().st_size <= MAX_BYTES, "文件超过 64 MB")
                category = SEP.join(rel)
                if category not in categories:
                    category = rel[0] if rel and rel[0] in categories else None
                added += import_motions(path.read_bytes(), path.name, category)["count"]
            except (OSError, ValueError, TypeError, KeyError) as e:
                warnings.append(path.name + " · " + str(e))
    return {"added": added, "warnings": warnings}


def scene_stamp(p):
    stat = p.stat()
    return [stat.st_size, stat.st_mtime_ns]


def add_actor(scene, name=None, group="我的角色"):
    p = Path(scene).resolve(strict=True)
    require(p.is_file() and p.suffix.lower() in (".ma", ".mb"), "请选择 Maya 绑定场景")
    key = hashlib.sha256(str(p).casefold().encode()).hexdigest()[:20]
    with LOCK:
        catalog = read(DB)
        old = catalog["characters"].get(key, {})
        stamp = scene_stamp(p)
        record = {
            **old,
            "id": key,
            "file": str(p),
            "scene": p.name,
            "stamp": stamp,
            "group": text(old.get("group", group)),
            "name": text(name or old.get("name", p.stem)),
            "revision": old.get("revision", 0) + int(stamp != old.get("stamp")),
            "archived": False,
        }
        catalog["characters"][key] = record
        atomic(DB, catalog)
    return key


def actor_dir(actor):
    return ACTORS / identifier(actor["id"]) / str(actor["revision"])


def projects():
    result = []
    for path in PROJECTS.glob("*.json"):
        try:
            doc = read(path)
            result.append({k: doc[k] for k in ("id", "name", "updated", "rev")})
        except (KeyError, ValueError, OSError):
            continue
    return sorted(result, key=lambda d: -d["updated"])


def save_project(obj):
    name = text(obj["name"])
    key = identifier(obj["id"]) if obj.get("id") else secrets.token_hex(10)
    path = PROJECTS / (key + ".json")
    with LOCK:
        old = read(path) if path.exists() else None
        require(
            (not old and not obj.get("id")) or (old and obj.get("rev") == old["rev"]),
            "工程已在其他窗口更新或删除，请另存为新工程。",
        )
        require(
            isinstance(obj["data"], dict)
            and obj["data"].get("format") == "motion-studio-project-1",
            "工程格式无效",
        )
        body = dict(
            id=key,
            name=name,
            updated=now(),
            rev=1 + (old or {}).get("rev", 0),
            data=obj["data"],
        )
        if old:
            atomic(PROJECTS / "backup" / path.name, old)
        atomic(path, body)
        return {k: v for k, v in body.items() if k != "data"}


def edit(req):
    with LOCK:
        db = read(DB)
        op = req["op"]
        if op == "category":
            name = text(req["name"], 44)
            require("/" not in name, "分类名不能含斜杠")
            if req.get("parent"):
                parent = text(req["parent"], 44)
                require(
                    parent in db["categories"] and SEP not in parent, "一级分类不存在"
                )
                name = parent + SEP + name
            require(
                name not in ["未分类", "全部", "收藏"] and name not in db["categories"],
                "已有同名分类",
            )
            db["categories"].append(name)
        elif op == "removeCategory":
            name = text(req["name"], 100)
            require(name in db["categories"], "找不到分类")
            db["categories"] = [
                k
                for k in db["categories"]
                if k != name and not k.startswith(name + SEP)
            ]
            for r in db["motions"].values():
                if r["category"] == name or r["category"].startswith(name + SEP):
                    r["category"] = name.split(SEP)[0] if SEP in name else "未分类"
        elif op in ("motion", "actor"):
            records = db["motions" if op == "motion" else "characters"]
            record = records[identifier(req["id"])]
            if "name" in req:
                name = text(req["name"], 160)
                require(
                    not any(
                        v != record and v["name"].lower() == name.lower()
                        for v in records.values()
                    ),
                    "名称已存在",
                )
                record["name"] = name
            if "archived" in req:
                record["archived"] = bool(req["archived"])
            if op == "actor":
                if "group" in req:
                    record["group"] = text(req["group"])
            else:
                if "tags" in req:
                    require(
                        isinstance(req["tags"], list) and len(req["tags"]) <= 20,
                        "每个动作最多 20 个标签",
                    )
                    record["tags"] = list(
                        dict.fromkeys(text(tag, 32) for tag in req["tags"])
                    )
                if "favorite" in req:
                    record["favorite"] = bool(req["favorite"])
                if "category" in req:
                    require(
                        req["category"] in db["categories"] + ["未分类"], "分类不存在"
                    )
                    record["category"] = req["category"]
        else:
            raise ValueError("不支持此操作")
        atomic(DB, db)
    return {"ok": True}
