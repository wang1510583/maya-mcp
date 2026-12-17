"""Map Motion Studio's fitted skeleton into the registered Maya rig inputs."""

from array import array
import base64
import bisect
import math
import re

import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma
import maya.cmds as c

from maya_agent.rigs import head_knee_space, live_edit as live
from . import motion_library as ml, motion_hands, studio_client as client


def validate_scene():
    if (
        c.upAxis(q=True, axis=True) != "y"
        or c.currentUnit(q=True, linear=True) != "cm"
        or c.currentUnit(q=True, angle=True) != "deg"
    ):
        raise ValueError("骨骼动作写入需要 Y 向上、厘米和度。原生动作可自动转换单位。")
    if c.play(q=True, state=True) or not c.undoInfo(q=True, state=True):
        raise ValueError("请先停止播放并启用 Maya 撤销。")


def position(matrix):
    return om.MVector(matrix[12], matrix[13], matrix[14])


def rigid(matrix):
    m = om.MTransformationMatrix(matrix)
    q = m.rotation(asQuaternion=True)
    return om.MMatrix(list(q.asMatrix())[:12] + list(position(matrix)) + [1.0])


def local_data(matrix):
    return [
        *position(matrix),
        *om.MTransformationMatrix(matrix).rotation(asQuaternion=True),
        1.0,
        1.0,
        1.0,
    ]


def table(rig, selection=None):
    targets = {}
    for part, d in rig["parts"].items():
        entries = d.get("original_target_mapping") or d["target_mapping"]
        if selection and part in selection:
            entries = [entries[i] for chain in selection[part] for i, _ in chain]
        targets[part] = [
            head_knee_space._constraint_target(v)
            if v.get("driver") and v.get("constraint")
            else v["target"]
            for v in entries
        ]
    return targets


def profile(rig, targets, selection):
    # Use resolved output axes in the actual character's own A pose.
    bones = [dict(name="motionRoot", part="root", parent=-1)]
    reference = local_data(om.MMatrix())
    rest = [om.MMatrix()]
    chains, digits, soles = {}, {}, {}

    def link(key, node, parent):
        i = len(bones)
        world = rigid(live._frame(node))
        bones.append(dict(name=node.rsplit("|", 1)[-1], part=key, parent=parent))
        reference.extend(local_data(world * rest[parent].inverse()))
        rest.append(world)
        return i

    def chain(key, parent):
        row = chains[key] = []
        for n in targets.get(key, []):
            parent = link(key, n, parent)
            row.append(parent)
        return parent

    chest = chain("body", 0)
    chain("head", chest)
    for side in ("L", "R"):
        shoulder = chain("shoulder_" + side, chest)
        wrist = chain("arm_" + side, shoulder)
        leg, hand = "leg_" + side, "hand_" + side
        chain(leg, chains["body"][0])
        d = rig["parts"][leg]
        soles[leg] = []
        for role, index in [("heel", 2), ("toe_end", 3)]:
            joint = chains[leg][index]
            pt = (
                om.MPoint(position(live._frame(d["controls"][role])))
                * rest[joint].inverse()
            )
            soles[leg].append(
                dict(
                    index=joint,
                    point=[pt.x, pt.y, pt.z],
                    floor=ml._ground(rig).get(leg, 0.0),
                    role=role,
                )
            )
        if not targets.get(hand):
            continue
        # Each finger has its own anatomical slot. A missing index finger
        # leaves a hole instead of shifting every subsequent finger.
        row = chains[hand] = []
        digits[hand] = []
        for finger in selection[hand]:
            parent = wrist
            digits[hand].append([])
            for _ in finger:
                parent = link(hand, targets[hand][len(row)], parent)
                row.append(parent)
                digits[hand][-1].append(parent)
    return dict(
        bones=bones, reference=reference, chains=chains, digits=digits, soles=soles
    ), rest


def _optional(rig, row):
    """Pair optional controls once, before inspecting their incoming animation."""
    parts = rig["parts"]
    layout = row.get("layout") if row else None
    if row and layout is None:
        layout = client.call("maya/layout/" + client.identifier(row["id"]))
        roles = row["fbx"]["roles"]
    else:
        roles = layout["roles"] if layout else {}
    active = layout["active"] if layout else {}
    selection, keep, notes = {}, set(), []

    def include(part, chains):
        selection[part] = chains
        paired = {name for chain in chains for _, name in chain}
        keep.update(
            part + "/" + name for name in parts[part]["controls"] if name not in paired
        )

    head = parts.get("head")
    if head:
        names = {n: role for role, n in head["controls"].items()}
        rows = [(i, names[t["control"]]) for i, t in enumerate(head["target_mapping"])]
        if layout:
            # As in motion_neck, a single neck corresponds to the upper one.
            neck_count = active.get("head", 0) - int("head" in roles)
            necks = [pair for pair in rows if pair[1].startswith("neck")]
            heads = [pair for pair in rows if pair[1] == "head" and "head" in roles]
            rows = (necks[-neck_count:] if neck_count > 0 else []) + heads
        include("head", [rows])
        if "head/head" in keep:
            keep.add("mode/head")
        if not rows:
            notes.append("头颈没有可匹配的部位，保留角色原有头颈动画。")
        elif len(rows) < len(head["target_mapping"]):
            notes.append("仅匹配共有的头颈部位，保留其余控制器上的动画。")
    elif active.get("head"):
        notes.append("角色未绑定头颈，跳过对应动作。")

    for side, label in (("L", "左"), ("R", "右")):
        shoulder = "shoulder_" + side
        if shoulder in parts and layout and not active.get(shoulder):
            include(shoulder, [])
            notes.append("源动作缺少" + label + "锁骨，保留该控制器原动画。")
        elif shoulder not in parts and active.get(shoulder):
            notes.append("角色未绑定" + label + "锁骨，跳过对应动作。")
        leg = "leg_" + side
        if layout and active[leg] < 4:
            keep.add(leg + "/toe")
            notes.append("源动作缺少" + label + "脚趾，保留脚趾控制器原动画。")

        hand = "hand_" + side
        lengths = layout["fingers"][hand] if layout else [3] * 5
        if hand not in parts:
            if any(lengths):
                notes.append("角色未绑定" + label + "手指，跳过对应动作。")
            continue
        data = parts[hand]
        info = motion_hands.profile(data) if any(lengths) else None
        identities = motion_hands.anatomical_indices(info) if info else {}
        fingers = [[] for _ in range(5)]
        for digit, index in identities.items():
            count = lengths[digit]
            for segment, joint in enumerate(data["chains"][index][:count]):
                fingers[digit].append(
                    (joint, "finger%02d_%02d" % (index + 1, segment + 1))
                )
        include(hand, fingers)
        matched = sum(map(len, fingers))
        preserved = len(data["controls"]) - matched
        skipped = sum(lengths) - matched
        if preserved or skipped:
            notes.append(
                f"{label}手指匹配 {matched} 节，跳过源动作 {skipped} 节，保留目标 {preserved} 节原动画。"
            )
    return selection, keep, notes


def plan(root, row=None):
    validate_scene()
    rig = ml.motion_rig(root, True)
    if not all(k in rig["parts"] for k in ("body", "arm_L", "arm_R", "leg_L", "leg_R")):
        raise ValueError("套用骨骼动作需要身体、双臂和双腿。")
    selection, keep, notes = _optional(rig, row)
    plugs, orders, _ = ml._channels(rig, exclude=keep)
    tracks = {}
    animated = []
    for key, p in plugs.items():
        attr = key.rsplit(".", 1)[-1]
        drive = not key.startswith("ik/") and (
            key.startswith(("mode/", "bodyMatch/"))
            or attr in ml.TR
            or attr.startswith("positionOffset")
        )
        if drive:
            value = 0.0
            if not key.startswith(("mode/", "bodyMatch/")):
                animated.append(key)
        else:
            # Inactive wrist IK and constant keys from a previous clip must
            # not extend the range when this animation is exported again.
            node = ml._source(p)
            if not node:
                continue
            if not key.startswith("ik/"):
                keys = ml.curves.read(node)["keys"]
                if any(
                    abs(k[1] - keys[0][1]) > 1e-8 or abs(k[5]) + abs(k[7]) > 1e-8
                    for k in keys
                ):
                    continue  # Independent keyed settings belong to the artist.
            value = c.getAttr(p)
        if (
            c.referenceQuery(p.split(".")[0], isNodeReferenced=True)
            or c.lockNode(p.split(".")[0], q=True, lock=True)[0]
        ):
            raise ValueError("控制器被引用或锁定：" + p)
        tracks[key] = dict(type=c.getAttr(p, type=True), value=value)
    clip = dict(
        studioChannels=animated,
        mixed=bool(row and row.get("layout")),
        studioSelection=selection,
        studioKeep=keep,
        studioNotes=notes,
        format=ml.FORMAT,
        time=c.currentUnit(q=True, time=True),
        angle="deg",
        linear="cm",
        reference={},
        tracks=tracks,
        orders=orders,
        contact={},
    )
    return ml._prepare(root, clip, True, static_reset=True, exclude=keep)


def _standard_pose(rig, keep):
    pose = ml.standard_pose.read(rig["root"])
    if pose:
        return pose
    if not any(key.startswith(("head/", "shoulder_", "leg_")) for key in keep):
        return ml.standard_pose.register(rig)
    # On older rigs fitting a pose stages the zero inputs. Do not write to
    # retained animation, or save a partial result as the character's pose.
    parts = rig["parts"].copy()
    for part, data in rig["parts"].items():
        controls = data.get("zero_controls", {})
        used = {k: v for k, v in controls.items() if part + "/" + k not in keep}
        if (controls and not used) or (part == "head" and "mode/head" in keep):
            del parts[part]
        elif len(used) < len(controls):
            parts[part] = dict(data, zero_controls=used)
    return ml.standard_pose.fit(dict(rig, parts=parts))


def neutral(job):
    rig, plugs, relays, old, clip, _, spine, replaced, fit = job
    for key, node in old.items():
        c.disconnectAttr(node + ".output", replaced[key])
    ml.adapt.install(rig, clip, spine, plugs)
    ml.motion_wrist.clear(rig)
    for side in ("L", "R"):
        ml._clear_ground(rig["parts"]["leg_" + side])
    ml._align(rig, relays, {})
    fit["keep_controls"] = clip["studioKeep"]
    ml.motion_fit.install(rig, fit, 1.0)
    for key in clip["tracks"]:
        c.setAttr(plugs[key], clip["tracks"][key]["value"])
    pose = _standard_pose(rig, clip["studioKeep"])
    for key, value in pose.items():
        if key in clip["tracks"]:
            c.setAttr(plugs[key], value)


def unpack(clip, model, row):
    n = len(model["bones"])
    a = array("f")
    a.frombytes(base64.b64decode(clip["values"], validate=True))
    times = clip["times"]
    if (
        not times
        or clip["boneCount"] != n
        or len(a) != 10 * n * len(times)
        or not all(math.isfinite(v) for v in a)
    ):
        raise ValueError("骨架预览数据不完整。")
    for t in row["times"]:
        j = bisect.bisect_left(times, t)
        i = min(
            (max(0, j - 1), min(len(times) - 1, j)), key=lambda k: abs(times[k] - t)
        )
        if abs(times[i] - t) > 1.0e-6:
            raise ValueError("缺少源动作关键时刻。")
        world = []
        for k, bone in enumerate(model["bones"]):
            idx = 10 * (i * n + k)
            x, y, z, qx, qy, qz, qw, sx, sy, sz = a[idx : idx + 10]
            q = om.MQuaternion(qx, qy, qz, qw).normal()
            local = om.MMatrix(list(q.asMatrix())[:12] + [x, y, z, 1.0])
            world.append(
                local * world[bone["parent"]] if bone["parent"] >= 0 else local
            )
        yield t, world


class Solver:
    def __init__(self, rig, targets, model, rest, clip):
        self.parts = rig["parts"]
        self.mixed = clip["mixed"]
        self.channels = set(clip["studioChannels"])
        self.chains = model["chains"]
        self.rest = rest
        self.offset = {}
        self.dest = {}
        self.controls = {}
        self.torso = targets["body"]
        self.master = rig.get("master_control")
        for key, part in self.parts.items():
            ctrls = part["controls"]
            for role, control in part.get("zero_controls", {}).items():
                for a in ml.TR:
                    self.dest[ctrls[role] + "." + a] = control + "." + a
            if key in clip["studioSelection"]:
                items = [
                    ctrls[name]
                    for chain in clip["studioSelection"][key]
                    for _, name in chain
                ]
                if not items:
                    continue
            elif key == "body":
                items = [r["control"] for r in part["target_mapping"]]
            elif key.startswith("arm_"):
                items = [ctrls[k] for k in ("shoulder_fk", "middle_fk", "end_fk")]
            elif key.startswith("shoulder_"):
                items = [ctrls["clavicle"]]
            elif key.startswith("leg_"):
                toe = None if key + "/toe" in clip["studioKeep"] else ctrls["toe"]
                items = [None, None, ctrls["foot"], toe]
            else:
                continue
            self.controls[key] = items
            for n, i in zip(items, self.chains[key]):
                if n:
                    self.offset[n] = rigid(live._frame(n)) * rest[i].inverse()

    def match(self, key, world, order=None, move=False):
        ctrl = self.controls.get(key, [])
        for j in range(len(ctrl)) if order is None else order:
            n = ctrl[j]
            if n:
                live._world(
                    n, self.offset[n] * world[self.chains[key][j]], self.dest, move
                )

    def pose(self, world):
        if self.master:
            for axis, value in zip("XYZ", position(world[0])):
                c.setAttr(self.master + ".translate" + axis, value)
        body = self.controls["body"]
        order = [0, len(body) - 1] + list(range(1, len(body) - 1))
        self.match("body", world, order)
        self.translate_body(world)
        if "head" in self.controls and self.mixed:
            self.mixed_head(world)
        elif "head" in self.controls:
            self.match(
                "head", world, [-1] + list(range(len(self.controls["head"]))), False
            )
        for side in ("L", "R"):
            arm, leg = "arm_" + side, "leg_" + side
            self.match("shoulder_" + side, world, move=True)
            self.match(arm, world)
            self.pole(arm, world, "pole_locator")
            self.match("hand_" + side, world)
            self.match(leg, world, [2, 3], True)
            self.pole(leg, world, "knee")

    def mixed_head(self, world):
        # A retained lower neck can already have animation. Fit the matched
        # necks in order, then apply only the head's point-constraint residual.
        head = self.parts["head"]["controls"]["head"]
        pairs = list(zip(self.controls["head"], self.chains["head"]))
        if pairs[-1][0] == head:
            self.match("head", world, [-1])
        for i, (node, joint) in enumerate(pairs):
            if node != head:
                self.match("head", world, [i], True)
            elif all("head/head.positionOffset" + a in self.channels for a in "XYZ"):
                target = position(self.offset[node] * world[joint])
                delta = (target - position(live._frame(node))) * live._parent_frame(node).inverse()
                for axis, value in zip("XYZ", delta):
                    plug = node + ".positionOffset" + axis
                    c.setAttr(plug, c.getAttr(plug) + value)

    def translate_body(self, world):
        # Chest and hips influence spine translations. Measure the rig's
        # response in this pose instead of assigning the same motion twice.
        from maya_agent.rigs.body_direction import _linear_solve

        axes = [
            self.dest[n + ".translate" + axis]
            for n in self.controls["body"]
            for axis in "XYZ"
        ]

        def positions():
            return [v for node in self.torso for v in position(live._frame(node))]

        goals = [v for j in self.chains["body"] for v in position(world[j])]
        base = positions()
        columns = []
        for plug in axes:
            value = c.getAttr(plug)
            c.setAttr(plug, value + 1.0)
            columns.append([a - b for a, b in zip(positions(), base)])
            c.setAttr(plug, value)
        for _ in range(3):
            delta = [a - b for a, b in zip(goals, positions())]
            if max(map(abs, delta)) < 1e-5:
                return
            for plug, v in zip(axes, _linear_solve(list(zip(*columns)), delta)):
                c.setAttr(plug, c.getAttr(plug) + v)
        if max(abs(a - b) for a, b in zip(goals, positions())) > 0.02:
            raise ValueError("身体控制器无法对齐，请检查已有约束和缩放。")

    def pole(self, leg, world, role):
        hip, knee, foot = [position(world[i]) for i in self.chains[leg][:3]]
        axis = (foot - hip).normal()
        pole = knee - hip - axis * ((knee - hip) * axis)
        if pole.length() > 1e-5:
            length = (knee - hip).length() + (foot - knee).length()
            part = self.parts[leg]
            target = knee + pole.normal() * length
            ml.standard_pose._point(part, role, target)
            # The wrist/ankle can still land exactly on target when a stale
            # pole turns the joint the wrong way. Check before writing keys.
            actual = position(live._frame(part["controls"][role]))
            error = (actual - target).length()
            if not math.isfinite(error) or error > max(0.001, length * 1e-5):
                raise ValueError(f"{leg} 极向量未能对齐，已取消导入。请检查控制器驱动。")


def key_plan(row, clip):
    """Sample interior poses for slopes. Never write them as extra keys."""
    authored = row["times"]
    available = clip["times"]
    points = []
    indices = []
    for i, t in enumerate(authored):
        if i:
            a = authored[i - 1]
            mid = (a + t) * 0.5
            j = bisect.bisect_left(available, mid)
            v = min(available[max(0, j - 1) : j + 1], key=lambda x: abs(mid - x))
            if abs(v - mid) < (t - a) * 0.18:
                points.append(v)
        indices.append(len(points))
        points.append(t)
    return points, indices


def animate(plug, ticks, series, schedule):
    if not all(math.isfinite(v) for v in series):
        raise ValueError("控制器得到无效数值：" + plug)
    if max(series) - min(series) < 1e-7:
        c.setAttr(plug, series[0])
        return 0
    kind = {"doubleAngle": "animCurveTA", "doubleLinear": "animCurveTL"}.get(
        c.getAttr(plug, type=True), "animCurveTU"
    )
    times, indices = schedule
    if kind == "animCurveTA":
        series = [math.radians(v) for v in series]
    values = om.MDoubleArray([series[j] for j in indices])
    node = c.createNode(kind, name="motionStudio#", skipSelect=True)
    fn = ml.curves._fn(node)
    if len(times) == len(indices):
        linear = oma.MFnAnimCurve.kTangentLinear
        fn.addKeys(ticks, values, linear, linear, False)
    else:
        # A quadratic through the two key poses and one interior sample
        # expressed as unweighted Hermite slopes. Each side uses its own
        # interval length in seconds, including fractional FBX key times.
        dt = []
        incoming = []
        outgoing = []
        for a, b in zip(indices, indices[1:]):
            duration = times[b] - times[a]
            delta = series[b] - series[a]
            correction = 0.0
            if b == a + 2:
                t = (times[a + 1] - times[a]) / duration
                correction = (series[a + 1] - series[a] - delta * t) / (t * (1 - t))
                if kind == "animCurveTA" and abs(correction) > math.pi:
                    correction = 0.0
            dt.append(duration)
            outgoing.append(delta + correction)
            incoming.append(delta - correction)
        fixed = om.MIntArray([oma.MFnAnimCurve.kTangentFixed] * len(ticks))
        fn.addKeysWithTangents(
            ticks,
            values,
            tangentInTypeArray=fixed,
            tangentOutTypeArray=fixed,
            tangentInXArray=om.MDoubleArray([dt[0]] + dt),
            tangentOutXArray=om.MDoubleArray(dt + [dt[-1]]),
            tangentInYArray=om.MDoubleArray([outgoing[0]] + incoming),
            tangentOutYArray=om.MDoubleArray(outgoing + [incoming[-1]]),
            tangentsLockedArray=[False] * len(ticks),
            weightsLockedArray=[False] * len(ticks),
            convertUnits=False,
        )
    c.connectAttr(node + ".output", plug)
    return 1


def tick_array(row, start):
    base = om.MTime(start, om.MTime.uiUnit()).asUnits(om.MTime.k6000FPS)
    values = [round(base + 6000 * t) for t in row["times"]]
    if not values or any(a >= b for a, b in zip(values, values[1:])):
        raise ValueError("关键时刻超出 Maya 时间精度。")
    return om.MTimeArray([om.MTime(t, om.MTime.k6000FPS) for t in values])


def apply(root, row, start=0, progress=None, check=None, *, delivery=None):
    job = plan(root, row)
    rig, plugs, _, old, empty = job[:5]
    selection = empty["studioSelection"]
    targets = table(rig, selection)
    ticks = tick_array(row, start)
    # An unmatched neck/shoulder can be animated above a matched control.
    # Evaluate that parent at each sample while solving the child's channels.
    follow = any(
        key.startswith("shoulder_")
        or (key.startswith("head/neck") and targets.get("head"))
        for key in empty["studioKeep"]
    )
    original = c.currentTime(q=True)
    fps = om.MTime(1, om.MTime.kSeconds).asUnits(om.MTime.uiUnit())
    with ml._edit():
        neutral(job)
        model, rest = profile(rig, targets, selection)
        if delivery is not None:
            clip = client.call("maya/mix-solve", dict(delivery, model=model), timeout=120)
        else:
            clip = client.call(
                "maya/solve",
                dict(id=client.identifier(row["id"]), model=model),
                timeout=120,
            )
        solver = Solver(rig, targets, model, rest, empty)
        schedule = key_plan(row, clip)
        points, indices = schedule
        key_indices = {idx: k for k, idx in enumerate(indices)}
        channels = {plugs[k]: array("d") for k in empty["studioChannels"]}
        try:
            for i, (t, world) in enumerate(unpack(clip, model, dict(times=points))):
                if progress and i % 4 == 0:
                    progress(i, len(points))
                if follow:
                    # A mixed clip can sit above an animated, unmatched parent.
                    # Force its evaluation before solving the residual in that space.
                    c.currentTime(start + t * fps, update=delivery is not None)
                solver.pose(world)
                for plug, series in channels.items():
                    series.append(c.getAttr(plug))
                if check and i in key_indices:
                    check(key_indices[i], solver, targets, world)
        finally:
            if follow:
                c.currentTime(original)
        curves = sum(
            animate(plug, ticks, seq, schedule) for plug, seq in channels.items()
        )
        if old:
            c.delete(list(old.values()))
    return dict(curves=curves, keys=curves * len(ticks), samples=len(ticks))


def skeleton(row, start=0, progress=None):
    """Create only joints and curves from validated standard data, with no imported scripts."""
    validate_scene()
    data = client.call("standard/" + client.identifier(row["id"]), timeout=120)
    model = data["model"]
    bones = model["bones"]
    ticks = tick_array(row, start)
    if len(bones) != 57 or model.get("version") != "A1":
        raise ValueError("请更新动序插件以匹配标准骨架版本。")
    schedule = key_plan(row, data["clip"])
    values = [[array("d") for _ in range(6)] for _ in bones]
    previous = [None] * len(bones)
    for j, (_, world) in enumerate(
        unpack(data["clip"], model, dict(times=schedule[0]))
    ):
        if progress and j % 10 == 0:
            progress(j, len(schedule[0]))
        for i, b in enumerate(bones):
            parent = b["parent"]
            local = world[i] if parent < 0 else world[i] * world[parent].inverse()
            e = (
                om.MTransformationMatrix(local)
                .rotation(asQuaternion=True)
                .asEulerRotation()
            )
            if previous[i] is not None:
                e = e.closestSolution(previous[i])
            previous[i] = e
            for channel, v in zip(
                values[i], [*position(local), *(math.degrees(x) for x in e)]
            ):
                channel.append(v)
    with ml._edit():
        group = c.createNode("transform", name=":MotionStudio_A1_#", skipSelect=True)
        if "|" in group:
            group = c.ls(group, long=True)[0]
        joints = []
        count = 0
        for i, b in enumerate(bones):
            if (
                not re.fullmatch("[a-zA-Z0-9_]+", b["name"])
                or not -1 <= b["parent"] < i
            ):
                raise ValueError("标准骨架层级无效。")
            parent = joints[b["parent"]] if b["parent"] >= 0 else group
            joint = c.createNode(
                "joint", name=":" + b["name"], parent=parent, skipSelect=True
            )
            joint = c.ls(joint, long=True)[0]
            c.setAttr(joint + ".segmentScaleCompensate", False)
            joints.append(joint)
            for attr, series in zip(
                (
                    "translateX",
                    "translateY",
                    "translateZ",
                    "rotateX",
                    "rotateY",
                    "rotateZ",
                ),
                values[i],
            ):
                count += animate(joint + "." + attr, ticks, series, schedule)
    return dict(group=group, curves=count, samples=len(ticks))
