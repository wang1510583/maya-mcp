"""Fit a static copy of a character FBX to the saved Motion Studio reference."""
from collections import Counter
import gzip
import hashlib
import json
import threading

import numpy as np

import library as lib
from fbx_math import dot, inv, length, mul, reference, to_local, unit
from fbx_skeleton import clean
from fbx_motion import reader, validate_transforms

_LOCK = threading.Lock()


def _match(wanted, existing):
    exact = {s:i for i,s in enumerate(existing) if s}
    counts = Counter(existing)
    normalized = [clean(s.rsplit(":", 1)[-1]) for s in existing]
    unique = {s:i for i,s in enumerate(normalized) if s}
    many = Counter(normalized)
    ids = []
    for name in wanted:
        if name and counts[name] == 1:
            ids.append(exact[name])
            continue
        n = clean(name.rsplit(":", 1)[-1])
        lib.require(n and many[n] == 1, "骨骼名称缺失或重复，无法安全适配初始姿态：" + name)
        ids.append(unique[n])
    lib.require(len(set(ids)) == len(ids), "原始骨架与角色缓存不匹配")
    return ids


def _xyz(q):
    """Extrinsic XYZ angles in degrees for FBX RotationOrder 0."""
    x, y, z, w = unit(q).T
    s = np.clip(2 * (w*y-z*x), -1, 1)
    roll = np.arctan2(2*(w*x+y*z), 1-2*(x*x+y*y))
    pitch = np.arcsin(s)
    yaw = np.arctan2(2*(w*z+x*y), 1-2*(y*y+z*z))
    pole = np.abs(s) > 1 - 1e-12
    roll[pole] = 2*np.arctan2(x[pole], w[pole])
    yaw[pole] = 0
    return np.rad2deg(np.stack([roll, pitch, yaw], axis=1))


def posed_fbx(raw, model):
    """Keep the imported skeleton, skin bind matrices, geometry and media.

    Measure the source's local coordinate system through the same reader as
    the importer. This accounts for pre/post rotations, pivots and source
    units, even when the file was authored Z-up or points backwards.
    """
    from fbx_edit import Document
    editor = Document(raw)
    names = [b["name"] for b in model["bones"]]
    parents = [b["parent"] for b in model["bones"]]
    keys = _match(names, editor.names)
    base = np.asarray(model["reference"], dtype=float).reshape(-1, 10)
    validate_transforms(base)
    desired = reference(model)
    empty = np.zeros((len(keys), 3))
    def render(r, t):
        data = editor.render(dict(zip(keys, r)), dict(zip(keys, t)))
        lib.require(len(data) <= lib.MAX_BYTES, "初始姿态 FBX 文件过大")
        return data

    def read_world(scene):
        nodes = scene["nodes"]
        ids = _match(names, [n["name"] for n in nodes])
        return np.asarray([nodes[j]["rest"] for j in ids], dtype=float)

    # Convert into the same right-handed world frames as the actor importer.
    # The original file keeps its signed scale channels and inverse binds.
    # Pin signs to the source so a lost reflection still fails validation.
    source_scale = read_world(reader(raw))[:, 7:]
    collapsed = np.flatnonzero(np.min(np.abs(source_scale), axis=1) <= 1.e-7)
    if len(collapsed):
        raise ValueError("源骨骼「" + names[collapsed[0]] +
                         "」存在零缩放，无法安全写回静态初始姿态，请导出原始姿态。")
    signs = np.sign(source_scale)

    def normalized_world(scene):
        w = read_world(scene)
        w[:, 7:] *= signs
        validate_transforms(w)
        w[:, 3:7] = unit(w[:, 3:7])
        return w

    def sample(r, t):
        return to_local(normalized_world(reader(render(r, t))), parents)

    q0 = sample(empty, empty)[:,3:7]
    axes = []
    for axis in np.eye(3):
        delta = mul(sample(empty + 90*axis, empty)[:,3:7], inv(q0))
        axes.append(unit(delta[:,:3] * np.where(delta[:,3:] < 0, -1, 1)))
    basis = np.stack(axes,axis=1)
    error = "源 FBX 的骨骼轴或缩放无法精确转换。请使用原始姿态导出。"
    lib.require(np.min(np.linalg.det(basis)) > .9999, error)
    target_q = mul(unit(base[:,3:7]), inv(q0))
    target_q[:,:3] = np.einsum("nij,nj->ni",basis,target_q[:,:3])
    angles = _xyz(target_q)
    zero = sample(angles, empty)[:,:3]
    translation_basis = np.stack(
        [sample(angles, empty + axis)[:,:3] - zero for axis in np.eye(3)], axis=2
    )
    try:
        shifts = np.linalg.solve(translation_basis, (base[:,:3]-zero)[...,None])[...,0]
    except np.linalg.LinAlgError as exc:
        raise ValueError(error) from exc
    lib.require(np.isfinite(shifts).all() and np.max(abs(shifts)) < 1.e8, error)
    result = render(angles, shifts)
    checked = reader(result)
    lib.require(not any(t["active"] for t in checked["takes"]), "无法移除旧旋转曲线，请导出原始姿态。")
    actual = normalized_world(checked)
    lib.require(
        np.max(length(actual[:,:3]-desired[:,:3])) < .005
        and np.min(abs(dot(unit(actual[:,3:7]), desired[:,3:7]))) > np.cos(np.deg2rad(.01))
        and np.allclose(actual[:,7:], desired[:,7:], atol=1e-5, rtol=1e-5), error)
    return result


def initial(actor, item, raw):
    """Content-keyed cache. Recalibrate when the pose or original changes."""
    with _LOCK:
        folder = lib.actor_dir(actor)
        with gzip.open(folder/"model.json.gz") as inp:
            model = json.load(inp)
        identity = json.dumps([item["sha256"],model["bones"],model["reference"]],
                              sort_keys=True,allow_nan=False).encode("utf8")
        key = hashlib.sha256(identity).hexdigest()
        file = folder/("initial-"+key+".fbx")
        if not file.exists():
            lib.atomic(file, posed_fbx(raw, model))
        return file.read_bytes()
