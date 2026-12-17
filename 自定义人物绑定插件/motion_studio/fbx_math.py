"""Vectorized TRS helpers. Quaternions use the same x,y,z,w order as Three.js."""

import numpy as np


def length(v):
    return np.linalg.norm(v, axis=-1)


def unit(v):
    return v / np.maximum(length(v)[..., None], 1e-12)


def dot(a, b):
    return np.sum(a * b, axis=-1)


def inv(q):
    return q * (-1, -1, -1, 1)


def mul(a, b):
    xyz = (
        a[..., :3] * b[..., 3:]
        + b[..., :3] * a[..., 3:]
        + np.cross(a[..., :3], b[..., :3])
    )
    w = a[..., 3] * b[..., 3] - dot(a[..., :3], b[..., :3])
    return np.concatenate([xyz, w[..., None]], axis=-1)


def rotate(q, v):
    u = q[..., :3]
    return v + 2 * np.cross(u, np.cross(u, v) + q[..., 3:] * v)


def swing(a, b):
    """Shortest arc with deterministic parallel and antiparallel limits."""
    a, b = unit(a), unit(b)
    cosine = dot(a, b)
    q = np.concatenate((np.cross(a, b), (1 + cosine)[..., None]), axis=-1)
    if np.any(cosine < -1 + 1e-9):
        ortho = unit(np.cross(a, np.eye(3)[np.argmin(abs(a), axis=-1)]))
        q = np.where(
            (cosine < -1 + 1e-9)[..., None],
            np.concatenate((ortho, np.zeros_like(ortho[..., :1])), axis=-1),
            q,
        )
    return unit(q)


def blend(a, b, t):
    t = np.asarray(t)[..., None]
    sign = np.where(dot(a, b) < 0, -1, 1)[..., None]
    return unit(a * (1 - t) + b * sign * t)


def frame_rotation(axis_a, plane_a, axis_b, plane_b):
    primary = swing(axis_a, axis_b)
    n1 = unit(np.cross(rotate(primary, axis_a), rotate(primary, plane_a)))
    n2 = unit(np.cross(axis_b, plane_b))
    if min(length(n1), length(n2)) < 1e-8:
        return primary
    # Rotate only about the primary axis to preserve its direction.
    axis = unit(axis_b)
    half = np.arctan2(dot(axis, np.cross(n1, n2)), dot(n1, n2)) / 2
    return mul(np.r_[axis * np.sin(half), np.cos(half)], primary)


def world(local, parents):
    out = local.copy()
    for i, parent in enumerate(parents):
        if parent < 0:
            continue
        ancestor = out[..., parent, :]
        q = ancestor[..., 3:7]
        child = out[..., i, :]
        child[..., :3] = ancestor[..., :3] + rotate(
            q, child[..., :3] * ancestor[..., 7:]
        )
        child[..., 3:7] = mul(q, child[..., 3:7])
        child[..., 7:] *= ancestor[..., 7:]
    return out


def to_local(poses, parents):
    out = poses.copy()
    for i, parent in enumerate(parents):
        if parent < 0:
            continue
        ancestor = poses[..., parent, :]
        q = inv(ancestor[..., 3:7])
        child = out[..., i, :]
        child[..., :3] = (
            rotate(q, child[..., :3] - ancestor[..., :3]) / ancestor[..., 7:]
        )
        child[..., 3:7] = mul(q, child[..., 3:7])
        child[..., 7:] /= ancestor[..., 7:]
    return out


def reference(model, field="reference"):
    local = np.array(model.get(field) or model["base"], dtype=float).reshape(-1, 10)
    local[:, 3:7] = unit(local[:, 3:7])
    return world(local, [bone["parent"] for bone in model["bones"]])
