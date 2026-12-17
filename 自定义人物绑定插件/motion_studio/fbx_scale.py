"""Adapt FBX world-space bind frames for the positive-scale character solver."""
import base64

import numpy as np

from fbx_math import frame_rotation, length, rotate, unit
from fbx_motion import validate_transforms
from library import require


MIN_SCALE = 1.e-7


def _inverse_palette(mesh):
    # Three.js stores a column-major inverse bind matrix for every skin slot.
    return np.frombuffer(base64.b64decode(mesh["inverse"]), "<f4").reshape(-1, 4, 4)


def _recover_frame(palettes, message):
    """Only use an invertible, shear-free bind agreed on by all affected skins."""
    mats = np.asarray(palettes, dtype=float)
    require(np.isfinite(mats).all() and np.allclose(mats[:, :, 3], [0, 0, 0, 1]), message)
    try:
        world = np.linalg.inv(mats)
    except np.linalg.LinAlgError as exc:
        raise ValueError(message) from exc
    require(np.isfinite(world).all() and np.allclose(world, world[0], atol=1.e-4, rtol=1.e-6), message)
    axes = world[0, :3, :3]
    scale = length(axes)
    require(np.min(scale) > MIN_SCALE, message)
    if np.linalg.det(axes) < 0:
        scale[0] *= -1
    x, y, _ = axes / scale[:, None]
    q = frame_rotation(np.eye(3)[0], np.eye(3)[1], x, y)
    require(np.allclose(rotate(q, np.eye(3) * scale[:, None]), axes,
                        rtol=1.e-5, atol=1.e-6), message)
    return np.r_[world[0, 3, :3], q, scale]


def _restore_singular(bind, bones, meshes, mapped):
    missing = np.flatnonzero(np.min(np.abs(bind[:, 7:]), axis=1) <= MIN_SCALE)
    if not len(missing):
        return
    evidence = {i: [] for i in missing}
    for mesh in meshes:
        for joint, matrix in zip(mesh["joints"], _inverse_palette(mesh)):
            if joint in evidence:
                evidence[joint].append(matrix)
    for i in missing:
        bone = bones[i]
        message = ("骨骼「" + bone["name"] + "」存在零缩放，缺少可靠的绑定矩阵。"
                   "请检查该骨骼及父级的缩放后重新导出 FBX。")
        if evidence[i]:
            bind[i] = _recover_frame(evidence[i], message)
        else:
            # A collapsed group with no weights or anatomical role has no
            # independent deformation. Its children already have world binds.
            require(i not in mapped, message)
            parent = bone["parent"]
            bind[i, 3:] = bind[parent, 3:] if parent >= 0 else [0, 0, 0, 1, 1, 1, 1]


def normalize_bind(bind, bones, meshes, mapped):
    """Keep every joint pivot, child world frame, and skin deformation intact.

    Write B' = B F and inverse' = F inverse, with F the diagonal reflection
    of this joint in bind space. F F = I, even for multiple reflected axes.
    Call before deriving local TRS so a reflected parent cannot flip a child.
    The input arrays belong to the preview, never to the stored original FBX.
    """
    require(np.isfinite(bind).all(), "骨骼包含无效位置或旋转")
    _restore_singular(bind, bones, meshes, mapped)
    signs = np.sign(bind[:, 7:])
    bind[:, 7:] = np.abs(bind[:, 7:])
    validate_transforms(bind)
    bind[:, 3:7] = unit(bind[:, 3:7])
    if not np.any(signs < 0):
        return
    for mesh in meshes:
        factors = signs[mesh["joints"]]
        if np.any(factors < 0):
            inverse = _inverse_palette(mesh).copy()
            # Multiplying the rows of a column-major matrix also transforms
            # its translation. The homogeneous fourth row stays unchanged.
            inverse[:, :, :3] *= factors[:, None, :]
            mesh["inverse"] = base64.b64encode(inverse).decode("ascii")
