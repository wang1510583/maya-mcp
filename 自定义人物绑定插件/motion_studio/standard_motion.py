"""Shared A-pose motion, independent of the source file and target character.

The reusable animation consists of fixed-skeleton local rotations, pelvis travel
and unsolved foot/wrist constraints. We solve contact once on each *final*
skeleton. Never propagate a standardized actor's IK corrections to a second rig.
"""

import hashlib
import io
import json

import numpy as np

import library as lib
from fbx_math import dot, inv, length, mul, reference, rotate, unit, world
from fbx_retarget import Fit, solve
from fbx_skeleton import head_chain
from standard_rig import humanoid


def continuous(rotations):
    """Keep unit quaternions on a continuous hemisphere for interpolation."""
    q = unit(rotations)
    opposite = np.sum(q[1:] * q[:-1], axis=-1) < 0
    q[1:] *= np.cumprod(np.where(opposite, -1, 1), axis=0)[..., None]
    return q


def loop_end(frames, times, fps, authored, travel, leg):
    """Detect a held duplicate after a completed locomotion cycle.

    Only shorten loop playback. Keep every source time, including the last
    hold, available to the timeline and export.
    """
    if len(times) < 5 or length(travel[-1]) < leg * 0.1:
        return
    previous = times[-1] - 1 / fps
    i = int(np.argmin(abs(times - previous)))
    if (
        i < 2
        or i == len(times) - 1
        or abs(times[i] - previous) > 1e-6
        or abs(authored[-2] - previous) > 1e-6
    ):
        return
    end = frames[i]
    # Two identical FBX keys can overshoot between them due to the endpoint
    # tangent. Check the keyed endpoints and exclude any real subframe key.
    if (
        np.max(abs(frames[-1] - end)) > 1e-5
        or np.max(abs(frames[i:, :, :3] - end[:, :3])) > leg * 0.05
        or np.max(length(end[:, :3] - frames[0, :, :3] - travel[i])) > leg * 0.006
        or np.min(abs(dot(end[:, 3:7], frames[0, :, 3:7]))) < np.cos(np.deg2rad(0.5))
    ):
        return
    return float(times[i])


def normalize(chains, digits, neutral, frames, times, root, fps, authored):
    model = humanoid()
    fit = Fit(model, chains, digits, neutral, frames, times)
    fit.trunk()
    fit.limbs()
    feet, spans = fit.contact_tracks(authored)
    # Rest offsets belong to calibration, not animation. A motionless T-pose
    # source and a motionless A-pose source both encode *zero* rotations on
    # the same standard A rig. Preserve authored directions at playback by
    # applying the static calibration to the final character only.
    for i, rotation in fit.q.items():
        fit.q[i] = mul(rotation, inv(fit.offsets[i]))
    local = fit.local()
    travel = (root - root[0]) * [1, 0, 1]
    shift = fit.scale * rotate(fit.yaw, travel)
    # A missing source channel must not inject the standard mannequin's hand
    # or head into a target with a different neutral stance.
    active = {k: len(v) for k, v in chains.items()}
    fingers = {k: [len(row) for row in hand] for k, hand in digits.items()}
    header = dict(
        format=lib.STANDARD,
        scale=float(fit.scale),
        spans=spans,
        active=active,
        fingers=fingers,
        travel=travel[-1].tolist(),
        loopEnd=loop_end(frames, times, fps, authored, travel, fit.src_leg),
    )
    tracks = dict(
        times=times,
        axes=fit.offsets,
        feet=feet,
        root=shift,
        pelvis=local[:, fit.dh, :3] - shift,
        rotations=continuous(local[..., 3:7]),
    )
    for values in tracks.values():
        lib.require(
            np.isfinite(values).all() and np.max(abs(values)) < 1e8,
            "标准骨架含无效变换，请核对源姿势和骨长",
        )
    return header, tracks


def pack(key, header, tracks):
    """Versioned data only, no pickled objects, scene code or external links."""
    model = humanoid()
    header.update(id=key, rig=model)
    encoded = json.dumps(header, allow_nan=False, separators=(",", ":")).encode()
    stream = io.BytesIO()
    np.savez_compressed(stream, header=np.frombuffer(encoded, "u1"), **tracks)
    data = stream.getvalue()
    meta = dict(
        format=lib.STANDARD,
        skeleton=model["version"],
        bones=len(model["bones"]),
        samples=len(tracks["times"]),
        travel=header["travel"],
        loopEnd=header["loopEnd"],
        holds=sum(len(v) for k, v in header["spans"].items() if k.startswith("arm_")),
        plants=sum(len(v) for k, v in header["spans"].items() if k.startswith("leg_")),
        rolls=sum(len(v) for k, v in header["spans"].items() if k.startswith("toe_")),
        bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    return meta, data


def archive(record, data):
    meta = record["canonical"]
    lib.require(
        meta["format"] == lib.STANDARD
        and len(data) == meta["bytes"]
        and hashlib.sha256(data).hexdigest() == meta["sha256"],
        "标准动作校验失败，请重建该动作",
    )
    return np.load(io.BytesIO(data), allow_pickle=False)


def manifest(record, tracks):
    header = json.loads(tracks["header"].tobytes())
    lib.require(
        header["format"] == lib.STANDARD
        and header["id"] == record["id"]
        and header["rig"] == humanoid(),
        "标准骨架版本不匹配，请重建该动作",
    )
    return header


def local_pose(model, tracks):
    template = np.asarray(model["reference"]).reshape(-1, 10)
    q = tracks["rotations"]
    local = np.broadcast_to(template, (len(q), *template.shape)).copy()
    local[:, 0, :3] = tracks["root"]
    local[:, model["chains"]["body"][0], :3] = tracks["pelvis"]
    local[..., 3:7] = q
    return local


def retarget(header, tracks, model):
    rig = header["rig"]
    local = local_pose(rig, tracks)
    frames = world(local, [b["parent"] for b in rig["bones"]])
    chains = {}
    for part, count in header["active"].items():
        chain = rig["chains"][part]
        if part == "body" or (part == "head" and count >= 3):
            chains[part] = chain
        elif part == "head" and count == 2:
            chains[part] = [chain[0], chain[-1]]
        elif part == "head" and count:
            chains[part] = chain[-1:]
        else:
            chains[part] = chain[:count]
    digits = {
        name: [row[:n] for row, n in zip(rig["digits"][name], sizes)]
        for name, sizes in header["fingers"].items()
    }
    if len(model["chains"].get("head", [])) == 1:
        # Fit.trunk samples the start of a chain for a single destination.
        # A head without neck controls needs the source head, not neck 1.
        chains["head"] = chains["head"][-1:]
    elif len(chains["head"]) == 3:
        head = head_chain(model)
        if len(head) == 2:
            # Preserve the upper neck on single-neck characters, matching Maya.
            chains["head"] = chains["head"][-2:]
        elif len(head) == 3:
            model = dict(model, chains=dict(model["chains"], head=head))
    # In-place loops have no duplicate travel key. Match both pose and
    # position before letting the correction filter wrap across the seam.
    end = header.get("loopEnd")
    if end is None and len(local) > 3:
        first, last = frames[0], frames[-1]
        if np.max(length(last[:, :3] - first[:, :3])) < 0.5 and np.min(
            abs(dot(last[:, 3:7], first[:, 3:7]))
        ) > np.cos(np.deg2rad(0.5)):
            end = float(tracks["times"][-1])
    result, stats = solve(
        model,
        chains,
        digits,
        reference(rig),
        frames,
        tracks["times"],
        axes=tracks["axes"],
        feet=tracks["feet"],
        spans=header["spans"],
        root=tracks["root"],
        loop_end=end,
    )
    stats["scale"] = round(stats["scale"] * header["scale"], 6)
    return result, stats
