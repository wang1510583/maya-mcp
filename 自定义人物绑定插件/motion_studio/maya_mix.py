"""Transfer a rendered browser timeline to a live Maya reference rig.

The browser sends only local TRS samples. Read topology and neutral transforms
from the matching immutable actor cache. A Maya profile has no skin, helper
joints or original DAG, so all correspondences are anatomical in world space.
"""

import base64
import binascii
import gzip
import json
import math

import numpy as np

import library as lib
from fbx_math import dot, inv, length, reference, rotate, to_local, unit, world
from fbx_retarget import Fit, sole_probes
from fbx_skeleton import SIDES, head_chain


def _actor(key, revision):
    with lib.LOCK:
        actor = lib.read(lib.DB)["characters"].get(lib.identifier(key))
        lib.require(
            actor and not actor.get("archived")
            and type(revision) is int and actor["revision"] == revision,
            "网页角色已更新或不可用，请刷新动作库后重新导出",
        )
        path = lib.actor_dir(actor) / "model.json.gz"
    try:
        with gzip.open(path) as stream:
            cached = json.load(stream)
    except (OSError, ValueError, EOFError) as exc:
        raise ValueError("请先更新网页角色缓存") from exc
    # Never retain skin, textures or other render data in the delivery queue.
    model = {k: cached[k] for k in ("bones", "chains", "reference")}
    model["chains"]["head"] = head_chain(model)
    model["soles"] = cached.get("soles", {})
    model["digits"] = {}
    for side in SIDES:
        hand = "hand_" + side
        rows = cached.get("digits", {}).get(hand, [])
        # Older caches did not identify the missing digit on partial hands.
        model["digits"][hand] = rows if len(rows) == 5 else [[] for _ in range(5)]
    _check_limbs(model)
    return model


def _check_limbs(model):
    chains = model["chains"]
    lib.require(
        chains.get("body")
        and all(
            len(chains.get(kind + side, [])) >= 3
            for side in SIDES for kind in ("leg_", "arm_")
        ),
        "混合导出需要身体、双臂和双腿完整的角色绑定",
    )


def prepare(obj):
    """Validate timing, keys and packed samples before offering a job to Maya."""
    lib.require(isinstance(obj, dict), "缺少剪辑数据")
    name = lib.text(obj.get("name"), 200)
    times, keys = obj.get("times"), obj.get("keys")
    lib.require(
        isinstance(times, list) and 1 <= len(times) <= 72001
        and all(type(t) in (int, float) and 0 <= t <= 3600 and math.isfinite(t) for t in times)
        and times[0] == 0 and all(a < b for a, b in zip(times, times[1:])),
        "剪辑时间无效或过长，请拆分后导出",
    )
    lib.require(
        isinstance(keys, list) and 2 <= len(keys) <= 36001
        and all(type(i) is int and 0 <= i < len(times) for i in keys)
        and keys[0] == 0 and keys[-1] == len(times) - 1
        and all(
            b - a in (1, 2) and round(times[a] * 6000) < round(times[b] * 6000)
            for a, b in zip(keys, keys[1:])
        ),
        "剪辑关键时刻无效，请至少保留两个 Maya 可区分的关键时刻",
    )
    model = _actor(obj.get("actor"), obj.get("revision"))
    count = len(model["bones"])
    size = len(times) * count * 40
    payload = obj.get("values")
    lib.require(0 < size <= 46 * 1024**2, "剪辑数据过大，请分段导出")
    error = "剪辑骨骼数据无效，请刷新角色缓存后重试"
    lib.require(isinstance(payload, str) and len(payload) == 4 * ((size + 2) // 3), error)
    try:
        raw = base64.b64decode(payload, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError(error) from exc
    lib.require(len(raw) == size, error)
    local = np.frombuffer(raw, "<f4").reshape(len(times), count, 10)
    lib.require(
        np.isfinite(local).all() and np.max(abs(local[..., :3])) < 1e8
        and np.max(abs(length(local[..., 3:7]) - 1)) < 0.001
        and np.max(abs(local[..., 7:])) < 1e5,
        error,
    )
    layout = dict(
        active={k: len(v) for k, v in model["chains"].items()},
        fingers={k: list(map(len, v)) for k, v in model["digits"].items()},
        roles={"head": True} if model["chains"]["head"] else {},
    )
    return dict(
        name=name, layout=layout, times=[times[i] for i in keys],
        samples=times, source=model, local=local,
    )


def _same_rig(source, model, neutral, chains):
    """Return the cached joint index for each registered Maya joint."""
    indices = np.full(len(model["bones"]), -1, dtype=int)
    for part, dst in model["chains"].items():
        if part.startswith("hand_") or part == "root":
            continue
        src = chains.get(part, [])
        if len(src) != len(dst):
            return None
        indices[dst] = src
    for part, fingers in model.get("digits", {}).items():
        for src, dst in zip(source["digits"][part], fingers):
            if len(dst) > len(src):
                return None
            indices[dst] = src[:len(dst)]
    if np.any(indices[1:] < 0):
        return None
    # A newly built double neck may have a slightly different neutral
    # rotation from its single-neck cache. Compare physical rest transforms,
    # independent of namespaces, creation order and FBX name escaping.
    a, b = neutral[indices[1:]], reference(model)[1:]
    if np.any(length(a[:, :3] - b[:, :3]) > 0.1) or np.any(
        abs(dot(a[:, 3:7], b[:, 3:7])) < math.cos(math.radians(0.25))
    ):
        return None
    return indices


def _adapt(source, model, neutral, chains, frames, times, keys, travel):
    fit = Fit(model, chains, source["digits"], neutral, frames, times)
    fit.trunk()
    fit.limbs()
    # Fit.contact_tracks normally prepares contact data for another
    # normalization stage. Here Fit.legs needs unscaled source centimetres.
    feet, spans = fit.contact_tracks(keys)
    feet /= fit.scale
    for i, side in enumerate(SIDES):
        part = "leg_" + side
        chain = chains[part]
        feet[:, i, [0, 2]] = (frames[:, chain[2], :3] - neutral[fit.sh, :3])[:, [0, 2]]
        if source["soles"].get(part):
            rotations = {j: frames[:, j, 3:7] for j in chain[2:]}
            offset, _ = sole_probes(source, part, neutral, rotations)
            feet[:, i, 1] = frames[:, chain[2], 1] + offset
        arm = "arm_" + side
        spans[arm] = [(a, b, h / fit.scale) for a, b, h in spans[arm]]
    fit.legs(feet, spans)
    fit.support(spans)
    result = fit.local()
    shift = fit.scale * rotate(fit.yaw, travel)
    result[:, 0, :3] += shift
    result[:, fit.dh, :3] -= rotate(inv(fit.dq[0]), shift)
    return result


def solve(prepared, model):
    """Return a standard local pose stream, including slope-only samples."""
    _check_limbs(model)
    source, times = prepared["source"], prepared["samples"]
    count = len(model["bones"])
    lib.require(len(times) * count <= 2_000_000, "目标骨架数据过大，请分段导出")
    parents = [b["parent"] for b in source["bones"]]
    local = prepared["local"].astype(float)
    local[..., 3:7] = unit(local[..., 3:7])
    frames = world(local, parents)
    del local
    lib.require(np.isfinite(frames).all() and np.max(abs(frames)) < 1e8, "剪辑骨架变换超出范围")
    neutral = reference(source)
    chains = dict(source["chains"])
    head_count = len(model["chains"].get("head", []))
    chains["head"] = chains["head"][-head_count:] if head_count else []
    hips = chains["body"][0]
    top = hips
    while parents[top] >= 0:
        top = parents[top]
    # The web root may be a skinned center at pelvis height. Only transfer
    # its travel to the master. Body/world poses already include this motion.
    travel = frames[:, top, :3] - neutral[top, :3]
    travel[:, 1] = 0
    indices = _same_rig(source, model, neutral, chains)
    if indices is not None:
        poses = frames[:, indices]
        poses[..., 7:] = 1
        poses[:, 0, :3] = travel
        poses[:, 0, 3:7] = [0, 0, 0, 1]
        result = to_local(poses, [bone["parent"] for bone in model["bones"]])
    else:
        result = _adapt(
            source, model, neutral, chains, frames, np.asarray(times),
            np.asarray(prepared["times"]), travel,
        )
    lib.require(np.isfinite(result).all() and np.max(abs(result)) < 1e8, "剪辑重定向结果无效")
    return dict(
        times=times, boneCount=count,
        values=base64.b64encode(result.astype("<f4").tobytes()).decode("ascii"),
    )
