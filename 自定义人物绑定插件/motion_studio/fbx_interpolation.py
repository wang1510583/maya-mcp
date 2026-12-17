"""Correct short, spurious revolutions in derived anatomical FBX samples.

The raw reader and original curves stay untouched. All tests are made in a
joint's own parent space: a fast-moving parent is not a wrist rotation.
"""

from collections import defaultdict

import numpy as np

from fbx_math import dot, inv, mul, rotate, unit


def _angle(a, b):
    return 2 * np.arccos(np.clip(abs(dot(a, b)), 0, 1))


def _short_arc(a, b, t):
    """Shortest quaternion arc with the exact original timing."""
    if dot(a, b) < 0:
        b = -b
    theta = np.arccos(np.clip(dot(a, b), 0, 1))
    # Only used for nonzero rotations smaller than 45 degrees.
    return unit(np.sin((1 - t) * theta)[:, None] * a + np.sin(t * theta)[:, None] * b)


def _spans(times, curves, local, fps):
    # Translation keys, markers or keys on other joints must not split a
    # rotation interval. Conversely, preserve all three rotation axes' keys.
    keys = np.asarray(sorted({v for stamps, _ in curves for v in stamps}))
    if len(keys) < 3:
        return
    idx = np.searchsorted(times, keys - 1e-8)
    if idx[-1] >= len(times) or np.any(abs(times[idx] - keys) > 1e-8):
        return
    dense = np.diff(keys) * fps <= 1.001
    neighbor = np.r_[False, dense[:-1]] | np.r_[dense[1:], False]
    eligible = dense & neighbor & (np.diff(idx) > 1)
    if not np.any(eligible):
        return
    for stamps, steps in curves:
        for step in steps:
            j = abs(step)
            start, stop = np.searchsorted(keys, [stamps[j - 1], stamps[j]])
            eligible[start:stop] = False
    # Only a near-return within one densely keyed frame can qualify. Do
    # not collapse a held pose, a deliberate 360 key or a broad swing.
    ends = _angle(local[idx[:-1]], local[idx[1:]])
    eligible &= (ends > np.deg2rad(0.05)) & (ends < np.deg2rad(45))
    if not np.any(eligible):
        return
    arc = np.r_[0.0, np.cumsum(_angle(local[:-1], local[1:]))]
    for j in np.flatnonzero(eligible & (np.diff(arc[idx]) > np.deg2rad(225))):
        a, b = idx[j : j + 2]
        sample = slice(a + 1, b)
        t = (times[sample] - times[a]) / (times[b] - times[a])
        desired = _short_arc(local[a], local[b], t)
        if np.max(_angle(local[sample], desired)) > np.pi / 2:
            yield a, b, desired


def repair_rotations(sk, curves, ids, frames, times, fps, joints):
    """Rotate affected subtrees about the joint, leaving endpoints unchanged.

    World-space FK is evaluated by ufbx first. Transport the wrist, fingers
    and other descendants with the corrected parent without smoothing any
    child's local motion or re-evaluating an unrelated branch.
    """
    channels = defaultdict(list)
    slots = {i: j for j, i in enumerate(ids)}
    for i, kind, stamps, steps in curves:
        if 3 <= kind <= 5 and i in joints and i in slots and sk.parent[i] in slots:
            channels[i].append((stamps, steps))
    report = []
    for i in sorted(channels):
        j = slots[i]
        parent = frames[:, slots[sk.parent[i]], 3:7]
        current = frames[:, j, 3:7]
        local = unit(mul(inv(parent), current))
        fixes = list(_spans(times, channels[i], local, fps))
        if not fixes:
            continue
        children = [slots[k] for k in ids if i in sk.paths[k]]
        for a, b, desired in fixes:
            middle = slice(a + 1, b)
            correction = unit(mul(mul(parent[middle], desired), inv(current[middle])))
            pivot = frames[middle, j : j + 1, :3].copy()
            moved = frames[middle, children]
            moved[..., :3] = pivot + rotate(correction[:, None], moved[..., :3] - pivot)
            moved[..., 3:7] = unit(mul(correction[:, None], moved[..., 3:7]))
            frames[middle, children] = moved
        # Bound catalog size even for long clips.
        report.append(
            dict(
                node=i,
                name=sk.nodes[i]["name"],
                count=len(fixes),
                ranges=[
                    [round(float(times[a]) * fps, 5), round(float(times[b]) * fps, 5)]
                    for a, b, _ in fixes[:32]
                ],
            )
        )
    return report
