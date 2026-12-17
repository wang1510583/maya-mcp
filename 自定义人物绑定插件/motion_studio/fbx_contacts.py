"""Inference of stationary skeletal contacts. All positions are world-space cm."""

import base64

import numpy as np

from fbx_math import length, rotate


def stationary(times, end, driver, limb):
    """Require a still endpoint during actual upstream travel, not a held pose."""
    if len(times) < 4:
        return []
    dt = np.diff(times)
    speed = length(np.diff(end, axis=0)) / np.maximum(dt, 1e-8)
    still = speed < 0.016 * limb
    edges = np.flatnonzero(np.diff(np.r_[False, still, False]))
    spans = []
    for first, last in edges.reshape(-1, 2):
        if last - first < 3 or times[last] - times[first] < 0.065:
            continue
        interval = slice(first, last + 1)
        if np.max(length(end[interval] - end[first])) > 0.001 * limb:
            continue
        if np.max(length(driver[interval] - driver[first])) < 0.006 * limb:
            continue
        spans.append((int(first), int(last)))
    return spans


def planted(times, keys, end, driver, limb):
    """Recover keyed holds that tiny FBX tangent overshoots split at 60 Hz.

    Only consider densely keyed, near-identical positions. A sparse curve,
    a large excursion or a deliberate subframe key must retain its motion.
    """
    spans = stationary(times, end, driver, limb)
    if len(keys) < 4 or len(keys) == len(times):
        return spans
    samples = times[keys]
    for a, b in stationary(samples, end[keys], driver[keys], limb):
        first, last = int(keys[a]), int(keys[b])
        if (
            np.max(np.diff(samples[a : b + 1])) > 1 / 20 + 1e-6
            or np.max(length(end[keys[a : b + 1]] - end[first])) > 0.0001 * limb
            or np.max(length(end[first : last + 1] - end[first])) > 0.005 * limb
        ):
            continue
        spans = [(i, j) for i, j in spans if j < first or i > last]
        spans.append((first, last))
    return sorted(spans)


def steady_rotation(times, keys, quats, first, last):
    """Suppress only sub-degree ringing between effectively identical keys."""
    indices = keys[(keys >= first) & (keys <= last)]
    if len(indices) < 4 or np.max(np.diff(times[indices])) > 1 / 20 + 1e-6:
        return False
    origin = quats[indices[0]]
    if np.min(abs(quats[indices] @ origin)) < np.cos(np.deg2rad(0.005)) or np.min(
        abs(quats[first : last + 1] @ origin)
    ) < np.cos(np.deg2rad(0.5)):
        return False
    quats[first : last + 1] = origin
    return True


def toe_rolls(times, ankle, ball, gap, length_s, planted):
    """Fast roll over the ball of the foot, without pinning a lifting heel."""
    close = gap <= 0.013 * length_s
    dt = np.maximum(np.diff(times), 1e-8)
    speed = length(np.diff(ball[:, [0, 2]], axis=0)) / dt
    slow = (speed < 0.62 * length_s) & close[1:] & close[:-1]
    edges = np.flatnonzero(np.diff(np.r_[False, slow, False]))
    result = []
    for i, j in edges.reshape(-1, 2):
        if (
            i == 0
            or j == len(times) - 1
            or times[j] - times[i] < 0.049
            or any(i <= b and j >= a for a, b in planted)
        ):
            continue
        section = slice(i, j + 1)
        drift = length(np.ptp(ball[section][:, [0, 2]], axis=0))
        roll = (ankle[j, 1] - ball[j, 1]) - (ankle[i, 1] - ball[i, 1])
        if drift < 0.021 * length_s and roll > 0.022 * length_s:
            result.append((int(i), int(j)))
    return result


def plant_toe(times, target, toe, sole, spans, leg):
    """Use the target's actual toe-end pivot during a heel lift."""
    pins = []
    for first, last in spans:
        # The target's shoe may still be touching at the heel. Retain that
        # roll until the toe becomes the lowest probe, never push below it.
        y = toe[first : last + 1, 1] + sole[first : last + 1]
        touching = y < 1e-5
        edges = np.flatnonzero(np.diff(np.r_[False, touching, False]))
        for begin, end in edges.reshape(-1, 2):
            i, j = first + int(begin), first + int(end) - 1
            if times[j] - times[i] < 0.03:
                continue
            span = slice(i, j + 1)
            points = target[span] + toe[span]
            anchor = np.median(points, axis=0)
            anchor[1] = 0.0
            offset = anchor - points
            if np.max(length(offset)) > 0.035 * leg:
                continue
            # Ease only the correction. Preserve the entering/leaving
            # trajectory, including the first and last pose of a loop.
            width = min(0.035, times[i] - times[0], times[-1] - times[j])
            window, weight = ramp(times, i, j, width)
            samples = np.clip(np.arange(window.start, window.stop), i, j) - i
            target[window] += weight[:, None] * offset[samples]
            target[window, 1] = np.maximum(target[window, 1], sole[window])
            pins.append((i, j))
    return pins


def ramp(times, first, last, width=0.06):
    start = np.searchsorted(times, times[first] - width)
    end = np.searchsorted(times, times[last] + width, side="right")
    window = slice(start, end)
    u = np.clip(
        1
        - np.maximum(times[first] - times[window], times[window] - times[last]) / width,
        0,
        1,
    )
    return window, u * u * (3 - 2 * u)


def hand_vertices(model, side):
    """Skin the same hand vertices as the renderer, including blended weights.

    The wrist pivot is above the palm. Measuring contact at the pivot alone
    either floats the hand or drives the fingertips into the floor.
    """

    def values(data):
        return np.frombuffer(base64.b64decode(data), dtype="<f4")

    hand = set(model["chains"].get("hand_" + side, []))
    hand.add(model["chains"]["arm_" + side][2])
    batches = []
    for mesh in model.get("meshes", []):
        if not mesh.get("visible", True) or not hand.intersection(mesh["joints"]):
            continue
        vertices = values(mesh["vertex"]).reshape(-1, 16)
        indices = vertices[:, 8:12].astype(int)
        ids = np.asarray(mesh["joints"])[indices]
        weights = vertices[:, 12:]
        keep = np.sum(np.isin(ids, list(hand)) * weights, axis=1) > 0.88
        if not np.any(keep):
            continue
        # Bind inverse matrices have the Maya row-vector convention.
        inv_bind = values(mesh["inverse"]).reshape(-1, 4, 4)
        coords = np.column_stack((vertices[keep, :3], np.ones(int(keep.sum()))))
        local = np.einsum("vi,vkij->vkj", coords, inv_bind[indices[keep]])[..., :3]
        batches.append((ids[keep], local, weights[keep]))
    return batches


def lowest_hand(batches, pose):
    bottom = np.inf
    for ids, points, weights in batches:
        bones = pose[ids]
        y = bones[..., 1] + rotate(bones[..., 3:7], points * bones[..., 7:])[..., 1]
        bottom = min(bottom, float(np.min(np.sum(y * weights, axis=1))))
    return bottom


def reachable_anchor(starts, goal, radius, ground):
    # Project onto the intersection of reachable spheres. A planted hand
    # may move in the horizontal plane here but never below the floor.
    goal = goal.copy()
    for _ in range(20):
        vector = goal - starts
        distances = length(vector)
        far = int(np.argmax(distances))
        if distances[far] <= radius + 1e-6:
            return goal
        if ground:
            boundary = np.sqrt(max(0.0, radius**2 - vector[far, 1] ** 2))
            v = vector[far, [0, 2]]
            goal[[0, 2]] = starts[far, [0, 2]] + v * boundary / max(1e-8, length(v))
        else:
            goal = starts[far] + vector[far] * radius / distances[far]
    return goal
