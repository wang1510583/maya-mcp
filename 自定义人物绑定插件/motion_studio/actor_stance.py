"""Fit a Motion Studio character to the integrated rig's anatomical A stance."""
import base64

import numpy as np

from fbx_math import length, unit, mul, inv, swing, rotate, reference, world
from fbx_retarget import Fit, facing
from standard_rig import humanoid

UP = np.array([0., 1., 0.])
SIDES = ("L", "R")
HEAD_SLOPE = -4.7
NECK_RISE = 8.5


def _orient(local, parents, goals):
    """Change only local rotations; helper bones continue inheriting their parents."""
    rotations = np.empty((len(parents), 4))
    for i, p in enumerate(parents):
        if i in goals:
            rotations[i] = unit(goals[i])
            local[i, 3:7] = mul(inv(rotations[p]), rotations[i]) if p >= 0 else rotations[i]
        else:
            q = local[i, 3:7]
            rotations[i] = mul(rotations[p], q) if p >= 0 else q


def _trunk_origin(hips, chest, parents):
    # Some game skeletons attach Pelvis and Spine next to each other under Root.
    ancestors = set()
    while chest >= 0:
        ancestors.add(chest)
        chest = parents[chest]
    while hips >= 0 and hips not in ancestors:
        hips = parents[hips]
    return hips


def _floor(model, chain, parents, fallback):
    """Minimum bind height weighted to this foot. A toe tip is often above the sole."""
    foot = {chain[2]}
    for i, p in enumerate(parents):
        if p in foot:
            foot.add(i)
    low = np.inf
    for m in model.get("meshes", []):
        if not m.get("visible", True) or not foot.intersection(m["joints"]):
            continue
        v = np.frombuffer(base64.b64decode(m["vertex"]), "<f4").reshape(-1, 16)
        include = np.isin(m["joints"], list(foot))
        mask = (include[v[:, 8:12].astype(int)] * v[:, 12:]).sum(axis=1) > .45
        if mask.any():
            low = min(low, v[mask, 1].min())
    return float(low) if np.isfinite(low) else fallback


def _leg(model, bind, posed, parents, left, forward, side):
    key = "leg_" + side
    chain = model["chains"][key]
    thigh, calf, ankle = chain[:3]
    a, b = length(np.diff(bind[chain[:3], :3], axis=0))
    out = left if side == "L" else -left
    heading = unit(forward + out * .10)
    # Rotate the shoe around the up axis only. Keeping its fitted pitch
    # preserves the vertical distance from ankle to heel and toe.
    toe = chain[-1]
    direction = bind[toe, :3] - bind[ankle, :3]
    probes = {}
    for sample in model.get("soles", {}).get(key, []):
        i = sample["index"]
        probes[sample["role"]] = bind[i, :3] + rotate(
            bind[i, 3:7], bind[i, 7:] * sample["point"]
        )
    if length(direction[[0, 2]]) < 1e-5 and "toe_end" in probes and "heel" in probes:
        direction = probes["toe_end"] - probes["heel"]
    direction[1] = 0.
    if length(direction) < 1e-5:
        direction = forward
    yaw = .5 * np.arctan2(np.cross(direction, heading)[1], direction @ heading)
    shoe = mul(np.r_[UP * np.sin(yaw), np.cos(yaw)], bind[ankle, 3:7])
    height = bind[ankle, 1]
    if model.get("version") == "FBX":
        floor = _floor(model, chain, parents, min((p[1] for p in probes.values()), default=0.))
        height -= floor
        # Away from the tip a curved shoe can be lower than either probe.
        # Project both pivot heights onto the true sole plane in bind space.
        for sample in model.get("soles", {}).get(key, []):
            i = sample["index"]
            delta = floor - probes[sample["role"]][1]
            sample["point"] = (sample["point"] + rotate(
                inv(bind[i, 3:7]), UP * delta
            ) / bind[i, 7:]).tolist()
            sample["floor"] = 0.
    start = posed[thigh, :3]
    spread = out * (.045 * (a + b))
    # Give the pole a small nonzero bend even for fully straight T-pose legs.
    max_drop = np.sqrt((.9998 * (a + b))**2 - spread @ spread)
    min_drop = np.sqrt(max(0., (abs(a - b) + .0001 * (a + b))**2 - spread @ spread))
    shift = height - start[1]

    def solve(lift, goals):
        delta = spread + UP * (shift - lift)
        distance = length(delta)
        axis = unit(delta)
        pole = unit(heading - axis * (axis @ heading))
        along = (a*a - b*b + distance*distance) / (2 * distance)
        bend = axis * along + pole * np.sqrt(max(0., a*a - along*along))
        for i, j, v in ((thigh, calf, bend), (calf, ankle, delta - bend)):
            goals[i] = mul(swing(bind[j, :3] - bind[i, :3], v), bind[i, 3:7])
        goals[ankle] = shoe

    return shift + min_drop, shift + max_drop, shift + .995 * (a + b), solve


def _fit_neck(model, parents, pose, goals, left, forward):
    """Use one sagittal target for different numbers and lengths of neck joints."""
    from fbx_skeleton import head_chain

    chain = head_chain(model)
    body = model["chains"]["body"]
    if not chain or len(body) < 2:
        return
    chest, head = body[-1], chain[-1]
    joints = [chest, *chain]
    vectors = np.diff(pose[joints, :3], axis=0)
    for parent, child in zip(joints, chain):
        i = parents[child]
        while i >= 0 and i != parent:
            i = parents[i]
        if i < 0:
            return
    if np.any(vectors @ UP <= 1e-5):
        return

    # Native reference stances place the head 4-5 degrees behind the chest,
    # with the neck rising forward at 8-9 degrees. A short neck therefore
    # needs a different upper-chest rotation than a long one.
    slope, rise = np.deg2rad([HEAD_SLOPE, NECK_RISE])
    radii = np.hypot(vectors @ UP, vectors @ forward)
    ratio = radii[1:].sum() * np.sin(rise - slope) / radii[0]
    if ratio >= 1:
        # An unusually short chest link can't reach both angles at once.
        # Prioritize the overall alignment without extending any link.
        aims = np.full(len(chain), slope)
    else:
        aims = np.full(len(chain), rise)
        aims[0] = slope - np.arcsin(ratio)
    angles = np.arctan2(vectors @ forward, vectors @ UP)
    # Guard unusual accessory hierarchies against extreme changes.
    bound = np.deg2rad(25.)
    for i, delta in zip(joints, np.clip(aims - angles, -bound, bound)):
        half = delta * .5
        goals[i] = mul(np.r_[left * np.sin(half), np.cos(half)], pose[i, 3:7])
    # Compensate for the parent rotations. Otherwise the face and long
    # hair would inherit the new pitch even when the gaze was already right.
    goals[head] = pose[head, 3:7]


def stance_issues(model):
    """Check solved anatomical directions, independent of bone-local axes."""
    from fbx_skeleton import head_chain

    c = model["chains"]
    p = reference(model)[:, :3]
    template = humanoid()
    standard = reference(template)[:, :3]
    tolerance = np.cos(np.deg2rad(2.))
    bad = []
    hips, chest = c["body"][0], c["body"][-1]
    if unit(p[chest] - p[hips]) @ UP < tolerance:
        bad.append("躯干")
    head = head_chain(model)
    if head:
        delta = p[head[-1]] - p[chest]
        axis = np.array([0., np.cos(np.deg2rad(HEAD_SLOPE)), np.sin(np.deg2rad(HEAD_SLOPE))])
        if unit(delta) @ axis < tolerance:
            bad.append("头颈")
    else:
        bad.append("头颈未映射")
    for side, label in (("L", "左"), ("R", "右")):
        arm, shoulder = "arm_" + side, "shoulder_" + side
        def directions(chains, points):
            ids = chains.get(shoulder, [])[-1:] + chains[arm][:3]
            return unit(np.diff(points[ids], axis=0))
        solved = directions(c, p)
        desired = directions(template["chains"], standard)[-len(solved):]
        if np.any(np.sum(solved * desired, axis=1) < tolerance):
            bad.append(label + "臂")
        # Knee flexion can vary with femur/shin ratio. Check the ankle
        # direction and pole, not the exact amount of flexion or shoe pitch.
        leg = "leg_" + side
        thigh, knee, ankle = p[c[leg][:3]]
        ref = standard[template["chains"][leg][:3]]
        if (unit(ankle - thigh) @ unit(ref[2] - ref[0]) < tolerance
                or knee[2] <= min(thigh[2], ankle[2])):
            bad.append(label + "腿")
    return bad


def standard_pose(model):
    """Return flattened local TRS without replacing the bind pose or any lengths."""
    parents = [b["parent"] for b in model["bones"]]
    local = np.array(model["base"], dtype=float).reshape(-1, 10)
    local[:, 3:7] = unit(local[:, 3:7])
    bind = world(local, parents)
    chains = model["chains"]
    hips, chest = chains["body"][0], chains["body"][-1]
    left = facing(chains, bind[:, :3])
    if length(left) < .5:
        raise ValueError("无法确定角色左右方向，请核对左右腿和左右臂的映射。")
    forward = np.cross(left, UP)

    # The A1 limb directions already use the integrated Maya formulas:
    # clavicle -0.1 up, arm at 45 degrees, elbow -0.09 / +0.18 forward.
    a = humanoid()
    rest = reference(a)
    fit = Fit(dict(model, reference=model["base"]), a["chains"], a["digits"],
              rest, rest[None], np.zeros(1))
    fit.limbs()
    legs = set(chains["leg_L"] + chains["leg_R"])
    goals = {i: q[0] for i, q in fit.q.items() if i not in legs}
    origin = _trunk_origin(hips, chest, parents)
    direction = bind[chest, :3] - bind[hips, :3]
    if origin >= 0 and length(direction) > 1e-6:
        goals[origin] = mul(swing(direction, UP), bind[origin, 3:7])
    _orient(local, parents, goals)
    posed = world(local, parents)

    if model.get("version") == "FBX":
        _fit_neck(model, parents, posed, goals, left, forward)
        _orient(local, parents, goals)
        posed = world(local, parents)

    plans = [_leg(model, bind, posed, parents, left, forward, s) for s in SIDES]
    low = max(row[0] for row in plans)
    high = min(row[1] for row in plans)
    if low > high:
        raise ValueError("双腿长度与脚底高度不匹配，请核对腿部和脚踝映射。")
    # Both shoes must touch the floor. Move the whole reference, never
    # stretch a shin or change the relative offset of any attached root.
    shift = bind[hips, :3] - posed[hips, :3]
    if model.get("version") == "FBX":
        shift[1] = min(row[2] for row in plans)
    shift[1] = np.clip(shift[1], low, high)
    local[np.array(parents) < 0, :3] += shift
    for *_, solve in plans:
        solve(shift[1], goals)
    _orient(local, parents, goals)
    if model.get("version") == "FBX":
        # +X is anatomical left and +Z is front in the web viewport.
        # Turn every top-level component together. Never flip just a limb,
        # bake a reflection into the skin, or rotate the source bind matrices.
        half = .5 * np.arctan2(left[2], left[0])
        yaw = np.r_[UP * np.sin(half), np.cos(half)]
        roots = np.array(parents) < 0
        local[roots, :3] = rotate(yaw, local[roots, :3])
        local[roots, 3:7] = mul(yaw, local[roots, 3:7])
    return local.ravel().tolist()
