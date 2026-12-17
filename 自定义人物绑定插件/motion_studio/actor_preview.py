"""Offline previews for native clips on imported characters.

Use only an evaluated Maya cache from the same immutable motion. A transferred
preview is never eligible as a source for another transfer. Controller curves
and native imports remain the responsibility of the Maya plugin.
"""

import base64
from functools import lru_cache
import gzip
import json
import math
import zlib
from pathlib import Path

import numpy as np

import library as lib
from fbx_math import inv, length, reference, rotate, unit, world
from fbx_motion import MAX_SAMPLES, validate_transforms
from fbx_retarget import Fit, _fit_center, sole_probes
from fbx_skeleton import SIDES, head_chain
from maya_mix import _actor, _check_limbs


FORMAT = "motion-studio-preview-1"
DERIVED = "native-preview"


class MissingSource(ValueError):
    """No directly evaluated motion on any available actor."""


def _stamp(path):
    stat = path.stat()
    return (stat.st_mtime_ns, stat.st_size, stat.st_ino)


@lru_cache(maxsize=16)
def _skeleton(path, stamp, key, revision):
    # The Maya transfer reader also recovers a legacy lower neck, normalizes
    # finger numbering and discards unnecessary geometry from the source.
    return _actor(key, revision)


def _read_clip(path):
    with gzip.open(path) as stream:
        # Protect preview discovery from excessive decompression.
        data = stream.read(128 * 1024**2 + 1)
    lib.require(len(data) <= 128 * 1024**2, "角色预览文件过大")
    return json.loads(data)


def _decode(clip, count, duration):
    solved = clip.get("solved")
    error = "不是有效的 Maya 原生动作预览"
    lib.require(
        clip.get("format") == FORMAT and clip.get("boneCount") == count
        and isinstance(solved, dict) and not solved.get("source")
        and type(solved.get("curves")) is int and solved["curves"] > 0,
        error,
    )
    times = np.asarray(clip["times"], dtype=float)
    lib.require(
        times.ndim == 1 and 0 < len(times) <= 72001 and times[0] == 0
        and len(times) * count <= MAX_SAMPLES and np.all(np.isfinite(times))
        and np.all(np.diff(times) > 0) and abs(times[-1] - duration) < 1e-6,
        error,
    )
    values = np.frombuffer(base64.b64decode(clip["values"], validate=True), "<f4")
    local = values.reshape(len(times), count, 10)
    validate_transforms(local)
    lib.require(np.all(length(local[..., 3:7]) < 1.001), error)
    pins = clip.get("handPins", [])
    if pins:
        _sample_ids(times, [pin[k] for pin in pins for k in ("start", "end")])
    return times, local


@lru_cache(maxsize=1024)
def _quality(path, stamp, count, duration):
    # Cache only the small ranking value. Replacing either file triggers a
    # recheck, including when a Maya job supersedes a generated preview.
    clip = _read_clip(path)
    _decode(clip, count, duration)
    ratios = clip["solved"].get("ratios", {})
    return max((abs(math.log(r)) for r in ratios.values()), default=math.inf)


def _candidates(db, row):
    key = lib.identifier(row["id"])
    for actor in db["characters"].values():
        if actor.get("archived") or actor.get("sourceFormat") == "fbx":
            continue
        if actor.get("sourceFormat") == "cache" and key not in actor.get("nativeSources", ()):
            continue
        folder = lib.actor_dir(actor)
        path, model = folder / (key + ".gz"), folder / "model.json.gz"
        try:
            stamp = _stamp(path)
            source = _skeleton(model, _stamp(model), actor["id"], actor["revision"])
            rank = _quality(path, stamp, len(source["bones"]), row["duration"])
        except (OSError, EOFError, zlib.error, ValueError, KeyError, IndexError, TypeError, AttributeError):
            # A damaged or missing cache must not hide a valid second source.
            continue
        yield rank, actor, source, path


def available():
    """IDs of active native motions with a usable, non-derived Maya preview."""
    with lib.LOCK:
        db = lib.read(lib.DB)
    return {
        key for key, row in db["motions"].items()
        if not row.get("archived") and row.get("sourceFormat") != "fbx"
        and next(_candidates(db, row), None) is not None
    }


def _matching(source, model):
    return (
        source["bones"] == model["bones"]
        and source["reference"] == model["reference"]
        and source["chains"] == dict(model["chains"], head=head_chain(model))
        and all(source["digits"][hand] == model.get("digits", {}).get(hand, [[] for _ in range(5)])
                for hand in source["digits"])
    )


def _source(record, model, destination):
    with lib.LOCK:
        db = lib.read(lib.DB)
    candidates = sorted(
        _candidates(db, record),
        key=lambda item: (not _matching(item[2], model), item[0], item[1]["id"]),
    )
    for _, actor, source, path in candidates:
        if destination.resolve() == path.resolve():
            raise ValueError("保留现有 Maya 原生预览")
        try:
            clip = _read_clip(path)
            times, local = _decode(clip, len(source["bones"]), record["duration"])
        except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError, AttributeError):
            continue
        return actor, source, clip, times, local
    raise MissingSource("跳过原生动作预览，库中缺少该动作的 Maya 求值缓存。原动作仍可下载或导入 Maya。")


def _sample_ids(times, requested):
    indices = np.searchsorted(times, np.asarray(requested, dtype=float) - 1e-7)
    if np.any(indices >= len(times)) or not np.allclose(times[indices], requested, atol=1e-7, rtol=0):
        raise ValueError("原生预览时间与动作不一致")
    return indices


def _retarget(model, source, local, times, authored, pins):
    """Retarget the evaluated skeleton in world space, preserving root travel."""
    _check_limbs(model)
    parents = [b["parent"] for b in source["bones"]]
    local = local.astype(float)
    local[..., 3:7] = unit(local[..., 3:7])
    frames = world(local, parents)
    del local
    neutral = reference(source)
    model = dict(model, chains=dict(model["chains"], head=head_chain(model)))
    chains = dict(source["chains"])
    if len(model["chains"]["head"]) == 1:
        chains["head"] = chains["head"][-1:]
    elif len(model["chains"]["head"]) == 2 and len(chains["head"]) == 3:
        chains["head"] = chains["head"][-2:]

    fit = Fit(model, chains, source["digits"], neutral, frames, times)
    fit.trunk()
    fit.limbs()
    # Fit.contact_tracks normally supplies the next normalization stage. Feed
    # the target solve unscaled source distances and the actual source sole.
    feet, spans = fit.contact_tracks(times[_sample_ids(times, authored)])
    feet /= fit.scale
    for i, side in enumerate(SIDES):
        part = "leg_" + side
        chain = chains[part]
        feet[:, i, [0, 2]] = (frames[:, chain[2], :3] - neutral[fit.sh, :3])[:, [0, 2]]
        if source["soles"].get(part):
            rotations = {j: frames[:, j, 3:7] for j in chain[2:]}
            offset, _ = sole_probes(source, part, neutral, rotations)
            feet[:, i, 1] = frames[:, chain[2], 1] + offset

        # The native wrist modes identify the exact hold. A motionless FK
        # wrist alone is not sufficient evidence of a planted hand.
        arm = "arm_" + side
        spans[arm] = []
        for pin in pins:
            if pin["part"] != arm:
                continue
            start, end = _sample_ids(times, [pin["start"], pin["end"]])
            height = float(frames[start, chains[arm][2], 1])
            height = max(0, min(height, fit.src_leg * 0.12)) if pin["ground"] else max(height, fit.src_leg * 0.14)
            spans[arm].append((int(start), int(end), height))

    fit.legs(feet, spans)
    fit.support(spans)
    poses = fit.local()
    for fitted in fit.stats.get("pins", []):
        for pin in pins:
            if all(fitted[x] == pin[x] for x in ("part", "start", "end")) and "release" in pin:
                fitted["release"] = pin["release"]

    # A travel root may have a rotated parent below it and a separate skinned
    # center of mass. Keep travel on the top node, subtract it from the pelvis
    # in its parent space and let the existing center fitter resolve skinning.
    top = fit.sh
    while parents[top] >= 0:
        top = parents[top]
    travel = frames[:, top, :3] - neutral[top, :3]
    travel[:, 1] = 0
    parents = [b["parent"] for b in model["bones"]]
    parent = parents[fit.dh]
    if parent >= 0:
        top = parent
        while parents[top] >= 0:
            top = parents[top]
        shift = fit.scale * rotate(fit.yaw, travel)
        poses[:, top, :3] += shift
        poses[:, fit.dh, :3] -= rotate(inv(fit.dq[parent]), shift) / fit.base[parent, 7:]
    _fit_center(fit, poses, parents)
    validate_transforms(poses)
    return poses, fit.stats


def write_preview(record, model, destination):
    """Write a derived preview atomically. Leave native curve files untouched."""
    destination = Path(destination)
    lib.require(record.get("sourceFormat") != "fbx", "请选择原生控制器动作")
    if destination.exists():
        existing = _read_clip(destination)
        lib.require(existing.get("solved", {}).get("source") == DERIVED, "保留现有 Maya 原生预览")
    actor, source, clip, times, local = _source(record, model, destination)
    count = len(model["bones"])
    lib.require(len(times) * count <= MAX_SAMPLES, "角色骨骼预览过大，请拆分动作")
    pins = clip.get("handPins", [])
    if _matching(source, model):
        values = clip["values"]
        stats = dict(method="direct", bones=count, pins=pins)
    else:
        poses, stats = _retarget(model, source, local, times, record["times"], pins)
        values = base64.b64encode(poses.astype("<f4").tobytes()).decode("ascii")
    notes = ["使用「" + actor["name"] + "」的 Maya 求值缓存适配角色，仅用于骨骼预览。"]
    if stats.get("unreachable"):
        notes.append("部分手腕支撑点超出目标臂长，已限制伸展，请检查接触位置。")
    result = dict(
        format=FORMAT, times=clip["times"], boneCount=count, values=values, notes=notes,
        handPins=stats.pop("pins", []), toePins=stats.pop("toePins", []),
        solved=dict(source=DERIVED, sourceActor=actor["id"], **stats),
    )
    raw = json.dumps(result, separators=(",", ":"), allow_nan=False).encode()
    lib.atomic(destination, gzip.compress(raw, compresslevel=4))
    return notes
