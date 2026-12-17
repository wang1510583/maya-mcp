"""Validate Motion Studio character caches before publishing any files."""

import base64
import binascii
import gzip
import io
import json
import math
import re
import stat
import struct
import zipfile
import zlib
from pathlib import PurePosixPath

import numpy as np

import library as lib
from library import require

MIB = 1024 * 1024
MAX_SKIN_MESHES = 1024
MODEL_MAX = 128 * MIB
PREVIEW_MAX = 96 * MIB
TOTAL_MAX = 256 * MIB
CHAINS = ("arm_L", "arm_R", "leg_L", "leg_R")
HANDS = ("hand_L", "hand_R")
INVALID = "角色缓存格式无效，请上传动序角色缓存 model.json.gz，或包含单个角色缓存的 ZIP。"
BAD_RIG = "请检查角色的骨骼层级、身体和双臂双腿映射。"
BAD_SKIN = "角色缓存的蒙皮、材质或三角面数据不完整。"
BAD_PREVIEW = "角色包中的动作预览不完整，或与当前库的动作不匹配。"


def _text(value, limit=512):
    return (isinstance(value, str) and len(value) <= limit and
            not re.search(r"[\x00-\x08\x0b-\x1f\ud800-\udfff]|(?:https?|file|javascript):|<script", value, re.I))


def _number(x):
    return type(x) in (int, float) and -1e8 < x < 1e8


def _numbers(seq, count):
    return isinstance(seq, list) and len(seq) == count and all(map(_number, seq))


def _array(encoded, columns, kind="<f4"):
    require(isinstance(encoded, str) and 0 < len(encoded) <= MODEL_MAX, BAD_SKIN)
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("缓存中的二进制数据编码无效。") from exc
    require(len(data) > 0 and len(data) % (4 * columns) == 0, BAD_SKIN)
    result = np.frombuffer(data, kind).reshape(-1, columns)
    if kind == "<f4":
        require(np.isfinite(result).all() and abs(result).max() < 1e9, BAD_SKIN)
    return result


def _trs(values, count):
    require(len(values) == count, BAD_RIG)
    magnitude = np.linalg.norm(values[:, 3:7], axis=1)
    require(np.max(np.abs(magnitude - 1)) < 0.001 and
            np.min(values[:, 7:]) > 1e-7 and np.max(values[:, 7:]) < 1e5, BAD_RIG)


def _indices(row, count):
    return (isinstance(row, list) and len(row) <= count
            and all(type(i) is int and 0 <= i < count for i in row)
            and len(row) == len(set(row)))


def _skeleton(model):
    bones, chains = model.get("bones"), model.get("chains")
    require(isinstance(bones, list) and 1 <= len(bones) <= 1024, BAD_RIG)
    n = len(bones)
    ancestors = []
    for i, bone in enumerate(bones):
        require(isinstance(bone, dict) and set(bone) <= {"parent", "name", "part"}
                and _text(bone.get("name")) and _text(bone.get("part", "")), BAD_RIG)
        p = bone.get("parent")
        require(type(p) is int and -1 <= p < i, BAD_RIG)
        ancestors.append(ancestors[p] | {p} if p >= 0 else set())
        require(len(ancestors[-1]) <= 256, BAD_RIG)
    require(isinstance(chains, dict) and len(chains) <= n + 16, BAD_RIG)
    used = set()
    for key, row in chains.items():
        require(_text(key, 128) and _indices(row, n), BAD_RIG)
        if not key.startswith(("hand_", "generic_")):
            # Some game rigs make Pelvis and Spine siblings under the motion root.
            for i, (a, b) in enumerate(zip(row, row[1:])):
                split = key == "body" and i == 0 and ancestors[a].intersection(ancestors[b])
                require(a in ancestors[b] or split, BAD_RIG)
        if key in (*CHAINS, "body", "head", "shoulder_L", "shoulder_R"):
            require(used.isdisjoint(row), BAD_RIG)
            used.update(row)
    require(chains.get("body") and all(3 <= len(chains.get(k, [])) <= 4 for k in CHAINS), BAD_RIG)
    for key in ("base", "reference"):
        require(_numbers(model.get(key), n * 10), BAD_RIG)
        values = np.asarray(model[key], dtype=float).reshape(-1, 10)
        _trs(values, n)
        # Reject compounded scale overflow before the renderer traverses the graph.
        scales = values[:, 7:].copy()
        for i, bone in enumerate(bones):
            if bone["parent"] >= 0:
                scales[i] *= scales[bone["parent"]]
            require(np.all((scales[i] > 1e-7) & (scales[i] < 1e5)), BAD_RIG)
    digits = model.setdefault("digits", {})
    require(isinstance(digits, dict) and set(digits) <= set(HANDS), BAD_RIG)
    for hand, rows in digits.items():
        require(isinstance(rows, list) and len(rows) <= 12, BAD_RIG)
        wrist = chains["arm_" + hand[-1]][2]
        for row in rows:
            require(_indices(row, n) and len(row) <= 12 and used.isdisjoint(row)
                    and all(a in ancestors[b] for a, b in zip([wrist, *row], row)), BAD_RIG)
            used.update(row)
    soles = model.setdefault("soles", {})
    require(isinstance(soles, dict) and set(soles) <= {"leg_L", "leg_R"}, BAD_RIG)
    for leg, points in soles.items():
        require(isinstance(points, list) and len(points) <= 8, BAD_RIG)
        for p in points:
            require(isinstance(p, dict) and set(p) <= {"index", "point", "floor", "role"}
                    and type(p.get("index")) is int and p["index"] in chains[leg]
                    and _numbers(p.get("point"), 3) and _number(p.get("floor", 0))
                    and _text(p.get("role", "")), BAD_RIG)
    return n


def _texture(url):
    require(isinstance(url, str) and url.startswith("data:image/png;base64,")
            and len(url) <= 32 * MIB, "角色贴图必须是缓存内嵌的 PNG。")
    data = base64.b64decode(url.partition(",")[2], validate=True)
    require(len(data) >= 33 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR", BAD_SKIN)
    width, height = struct.unpack(">II", data[16:24])
    require(0 < width <= 4096 and 0 < height <= 4096, "内嵌贴图尺寸过大。")
    return width * height


def _skin(model, n):
    materials = model.get("materials")
    require(isinstance(materials, dict) and len(materials) <= 2048, BAD_SKIN)
    pixels = 0
    for name, mat in materials.items():
        require(_text(name) and isinstance(mat, dict) and set(mat) <= {"name", "color", "map"}
                and _text(mat.get("name", "")), BAD_SKIN)
        if "color" in mat:
            require(_numbers(mat["color"], 3), BAD_SKIN)
        if mat.get("map") is not None:
            pixels += _texture(mat["map"])
            require(pixels <= 64 * 1024**2, "角色贴图总尺寸过大。")
    meshes = model.get("meshes")
    require(isinstance(meshes, list) and meshes, "该角色缓存没有可用的蒙皮模型。")
    require(len(meshes) <= MAX_SKIN_MESHES, f"角色蒙皮网格超过 {MAX_SKIN_MESHES} 个，请合并部分分件。")
    vertices = triangles = 0
    for m in meshes:
        require(isinstance(m, dict) and set(m) <= {"name", "bounds", "vertices", "vertex", "triangles",
                                                 "visible", "joints", "inverse", "groups", "skinError"}
                and _text(m.get("name")) and _numbers(m.get("bounds"), 6)
                and type(m.get("visible")) is bool and _number(m.get("skinError", 0)), BAD_SKIN)
        joints = m.get("joints")
        require(_indices(joints, n) and joints, BAD_SKIN)
        inverse = _array(m.get("inverse"), 16)
        require(len(inverse) == len(joints), BAD_SKIN)
        v = _array(m.get("vertex"), 16)
        vertices += len(v)
        require(vertices <= 1_500_000 and type(m.get("vertices")) is int and m["vertices"] > 0, BAD_SKIN)
        indices, weights = v[:, 8:12], v[:, 12:16]
        require(np.min(indices) >= 0 and np.max(indices) < len(joints)
                and np.equal(indices, np.floor(indices)).all()
                and np.min(weights) >= -1e-6 and np.max(weights) <= 1.00001
                and np.max(abs(weights.sum(axis=1) - 1)) < 0.001, BAD_SKIN)
        groups = m.get("groups")
        require(isinstance(groups, list) and 1 <= len(groups) <= 2048, BAD_SKIN)
        faces = 0
        for group in groups:
            require(isinstance(group, dict) and set(group) == {"material", "index"}
                    and isinstance(group.get("material"), str)
                    and group["material"] in materials, BAD_SKIN)
            ids = _array(group.get("index"), 3, "<u4")
            require(ids.max() < len(v), BAD_SKIN)
            faces += len(ids)
        triangles += faces
        require(triangles <= 3_000_000 and type(m.get("triangles")) is int
                and faces == m["triangles"], BAD_SKIN)


def validate(model):
    """Validate an actor from either the native cache or the local FBX reader."""
    require(type(model) is dict and model.get("format") == "motion-studio-actor-1", INVALID)
    fields = {"format", "version", "namespace", "bounds", "height", "bones", "chains",
              "digits", "base", "reference", "lengths", "materials", "meshes", "roles", "warnings", "soles"}
    require(set(model) <= fields, INVALID)
    for key in ("namespace", "version"):
        require(_text(model.setdefault(key, "")), INVALID)
    for key in ("roles", "warnings"):
        rows = model.setdefault(key, [])
        require(isinstance(rows, list) and len(rows) <= 4096 and all(_text(v, 4096) for v in rows), INVALID)
    lengths = model.setdefault("lengths", {})
    require(isinstance(lengths, dict) and len(lengths) <= 1024 and
            all(_text(k) and _numbers(v, 2) and min(v) > 0 for k, v in lengths.items()), BAD_RIG)
    if "height" in model:
        require(_number(model["height"]) and model["height"] > 0, BAD_RIG)
    if "bounds" in model:
        require(_numbers(model["bounds"], 6), BAD_RIG)
    _skin(model, _skeleton(model))
    return model


def _json(payload, limit):
    require(limit > 0, "角色包解压后过大。")
    if payload.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(payload)) as stream:
            payload = stream.read(limit + 1)
    require(0 < len(payload) <= limit, "角色包解压后过大，请减小模型或分开导入。")
    # Binary arrays are base64. Enforce a separate structural budget for JSON
    # lists/objects so a tiny gzip cannot force huge Python object allocations.
    require(payload.count(b",") < 500_000 and payload.count(b"[") < 100_000
            and payload.count(b"{") < 100_000, "角色包的结构过于复杂。")
    obj = json.loads(payload.decode("utf-8-sig"))
    require(isinstance(obj, dict), INVALID)
    return obj, len(payload)


def _preview(payload, n, duration, remaining):
    obj, size = _json(payload, min(PREVIEW_MAX, remaining))
    times, solved = obj.get("times"), obj.get("solved")
    require(obj.get("format") == "motion-studio-preview-1" and obj.get("boneCount") == n
            and isinstance(solved, dict), BAD_PREVIEW)
    if solved.get("source"):
        return None, size
    require(type(solved.get("curves")) is int and solved["curves"] > 0, BAD_PREVIEW)
    require(isinstance(times, list) and 1 <= len(times) <= 72_001
            and all(map(_number, times)) and times[0] == 0
            and all(a < b for a, b in zip(times, times[1:]))
            and abs(times[-1] - duration) < 1e-6, BAD_PREVIEW)
    _trs(_array(obj.get("values"), 10), len(times) * n)
    pins = obj.get("handPins", [])
    require(isinstance(pins, list) and len(pins) <= len(times) * 2, BAD_PREVIEW)
    for pin in pins:
        require(isinstance(pin, dict) and set(pin) <= {"part", "start", "end", "ground", "release"}
                and pin.get("part") in ("arm_L", "arm_R") and type(pin.get("ground")) is bool
                and _number(pin.get("start")) and _number(pin.get("end"))
                and 0 <= pin["start"] <= pin["end"] <= times[-1] + 1e-6
                and _number(pin.get("release", 0)), BAD_PREVIEW)
    notes = obj.get("notes", [])
    require(isinstance(notes, list) and len(notes) <= 1024 and all(_text(v, 4096) for v in notes), BAD_PREVIEW)
    require(type(solved.get("wrists", 0)) is int, BAD_PREVIEW)
    ratios = solved.get("ratios", {})
    require(isinstance(ratios, dict) and all(_text(k) and _number(v) and v > 0
                                             for k, v in ratios.items()), BAD_PREVIEW)
    # Return only whitelisted preview fields, never the uploaded gzip or
    # arbitrary nested input metadata.
    clean = dict(format=obj["format"], boneCount=n, times=times, values=obj["values"],
                 notes=notes, handPins=pins,
                 solved=dict(curves=solved["curves"], wrists=solved.get("wrists", 0), ratios=ratios))
    raw = json.dumps(clean, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf8")
    return gzip.compress(raw, compresslevel=2, mtime=0), size


def _bundle(archive):
    items = archive.infolist()
    require(0 < len(items) <= 512 and sum(f.file_size for f in items) <= TOTAL_MAX,
            "ZIP 文件数过多或内容过大，请只打包一个角色。")
    files = {}
    models = []
    for info in items:
        name = info.filename
        path = PurePosixPath(name)
        require(name == info.orig_filename and len(name) <= 512
                and not path.is_absolute() and ".." not in path.parts
                and "\\" not in name and ":" not in name
                and not (info.flag_bits & 1) and not stat.S_ISLNK(info.external_attr >> 16)
                and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                "角色 ZIP 含无效路径、链接或不支持的压缩方式。")
        if info.is_dir() or path.name in (".DS_Store", "Thumbs.db", "desktop.ini"):
            continue
        require(path not in files, "角色 ZIP 存在重复文件。")
        if path.name.lower() in ("model.json", "model.json.gz"):
            models.append(path)
        else:
            require(re.fullmatch(r"[0-9a-f]{24}(?:\.[\w-]+)*\.gz", path.name),
                    "请仅打包 model.json.gz 和相同目录的动作缓存。")
        files[path] = info
    require(len(models) == 1, "ZIP 中必须包含一个角色的 model.json.gz 或 model.json。")
    main = models[0]
    require(all(p.parent == main.parent for p in files), "请只打包单个角色的缓存目录。")
    require(files[main].file_size <= MODEL_MAX, "角色模型过大。")
    payload, size = _json(archive.read(files[main]), MODEL_MAX)
    model = validate(payload)
    previews = {}
    records = lib.read(lib.DB)["motions"] if lib.DB.is_file() else {}
    for path, info in files.items():
        if not re.fullmatch(r"[0-9a-f]{24}\.gz", path.name):
            continue
        key = path.stem
        record = records.get(key)
        if not record or record.get("sourceFormat") == "fbx" or record.get("archived"):
            continue
        require(info.file_size <= PREVIEW_MAX, BAD_PREVIEW)
        preview, expanded = _preview(archive.read(info), len(model["bones"]), record["duration"], TOTAL_MAX - size)
        size += expanded
        if preview:
            previews[key] = preview
    return model, previews


def parse(raw):
    """Read one portable character without extracting user-controlled paths."""
    require(isinstance(raw, bytes) and 0 < len(raw) <= lib.MAX_BYTES, "角色缓存为空或超过 64 MB。")
    try:
        if raw.startswith(b"PK"):
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                return _bundle(archive)
        model, _ = _json(raw, MODEL_MAX)
        return validate(model), {}
    except (zipfile.BadZipFile, gzip.BadGzipFile, zlib.error, EOFError, UnicodeError,
            json.JSONDecodeError, binascii.Error, OverflowError, RecursionError,
            struct.error, NotImplementedError, TypeError, IndexError, KeyError) as exc:
        raise ValueError(INVALID) from exc
