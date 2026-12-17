"""Fit the same A stance to each rig, keeping the original zero and solver graph."""
import json
import math

import maya.api.OpenMaya as om
import maya.cmds as c

from maya_agent.rigs import arm_ik, live_edit, scene_data, switch_panel, zero_channels
from maya_agent.rigs.soft_limb.selection import _geometry

ATTR = 'rigStandardPose'
USE_DEFAULT = 'rigUseStandardPose'
SHIFT = 'rigWorldIKShift'
TR = zero_channels.TR
UP = om.MVector(0, 1, 0)


def read(root):
    plug = root+'.'+ATTR
    return json.loads(c.getAttr(plug)) if c.objExists(plug) else {}


def manual(root):
    return c.objExists(root+'.rigMotionReference') and not (
        c.objExists(root+'.'+USE_DEFAULT) and c.getAttr(root+'.'+USE_DEFAULT))


def use_default(root, flag):
    if not c.objExists(root+'.'+USE_DEFAULT):
        c.addAttr(root, ln=USE_DEFAULT, at='bool', hidden=True)
    c.setAttr(root+'.'+USE_DEFAULT, flag)


def is_ik(key):
    return key.split('/')[-1] in ('foot', 'knee', 'pole_locator', 'end_locator')


def _position(node):
    return om.MVector(list(live_edit._frame(node))[12:15])


def _rotate(part, role, goal, move=False):
    node = part['controls'][role]
    control = part['zero_controls'][role]
    destinations = {node+'.'+a:control+'.'+a for a in TR}
    live_edit._world(node, goal, destinations, solve_translation=move)


def _point(part, role, position):
    node = part['controls'][role]
    control = part['zero_controls'][role]
    parent = live_edit._parent_frame(node)
    vector = (position-_position(node))*parent.inverse()
    for axis, delta in zip('XYZ', vector):
        plug = control+'.translate'+axis
        c.setAttr(plug, c.getAttr(plug)+delta/zero_channels.gain(plug))


def _axes(rig):
    anchors = rig.get('mirror_anchors')
    left = om.MVector(1, 0, 0)
    if anchors:
        v = om.MVector(anchors[0])-om.MVector(anchors[1])
        v.y = 0
        if v.length() > 1e-6:
            left = v.normal()
    return left, left ^ UP


def _arm(part, out, forward, master):
    # Match the solver's own fitted elbow plane, including on straight T arms.
    # Keep a small backwards elbow bend so the pole is well-defined.
    root = om.MVector(om.MPoint(*_position(part['controls']['shoulder_fk']))*master.inverse())
    a, b = part['lengths'][:2]
    down = (out-UP).normal()
    elbow = root+(down-forward*.09).normal()*a
    wrist = elbow+(down+forward*.18).normal()*b
    frames, pole, _ = _geometry([dict(position=list(v)) for v in (root, elbow, wrist)])
    for role, matrix in zip(('shoulder_fk','middle_fk','end_fk'), frames):
        _rotate(part, role, om.MMatrix(matrix)*master)
    _point(part, 'pole_locator', om.MVector(om.MPoint(*pole)*master))


def _leg(part, out, forward, master):
    # The reverse foot X is the roll axis. Its local Z points upward.
    heading = (forward+out*.10).normal()
    right = UP ^ heading
    rotation = om.MMatrix([*right,0, *(-heading),0, *UP,0, 0,0,0,1])
    controls = part['controls']
    ankle = controls['foot']
    _rotate(part, 'foot', rotation*master)
    local = master.inverse()
    def position(node):
        return om.MVector(om.MPoint(*_position(node))*local)
    hip = position(part['joints'][0])
    foot = position(ankle)
    sole = min(position(controls[k]).y for k in ('heel','toe_end'))
    bind = (part.get('pivot_placement') or {}).get('bind_points')
    floor = min(bind[k][1] for k in ('heel','toe_end')) if bind else 0.
    a, b = part['lengths'][:2]
    goal = hip+out*((a+b)*.045)
    goal.y = foot.y-sole+floor
    if not bind:
        # A toe joint may sit above the sole. Without a skin measurement,
        # keep the IK goal reachable rather than pull it below the ankle.
        goal.y = max(goal.y, hip.y-math.sqrt(((a+b)*.997)**2-((a+b)*.045)**2))
    pole = hip+(goal-hip)*(a/(a+b))+heading*(a+b)
    for role, point in (('foot', goal), ('knee', pole)):
        _point(part, role, om.MVector(om.MPoint(*point)*master))


def _goals(rig, master):
    # Directions are anatomical, independent of names, handedness and master motion.
    left, forward = _axes(rig)
    parts = rig['parts']
    body = parts.get('body')
    if body:
        controls = body['controls']
        delta = (_position(controls['chest'])-_position(controls['hips']))*master.inverse()
        if delta.length() > 1e-6:
            swing = delta.normal().rotateTo(UP).asMatrix()
            goals = {role:live_edit._frame(n)*master.inverse()*swing*master for role,n in controls.items()}
            for role in ('hips','chest')+tuple(sorted(k for k in controls if k.startswith('spine'))):
                _rotate(body, role, goals[role])
    for side, sign in (('L',1), ('R',-1)):
        out = left*sign
        arm = parts.get('arm_'+side)
        shoulder = parts.get('shoulder_'+side)
        if shoulder and arm:
            clav = shoulder['controls']['clavicle']
            direction = (_position(arm['controls']['shoulder_fk'])-_position(clav))*master.inverse()
            if direction.length() > 1e-6:
                swing = direction.normal().rotateTo((out-UP*.10).normal()).asMatrix()
                _rotate(shoulder, 'clavicle', live_edit._frame(clav)*master.inverse()*swing*master)
        if arm:
            _arm(arm, out, forward, master)
        leg = parts.get('leg_'+side)
        if leg:
            _leg(leg, out, forward, master)


def world_controls(rig):
    for side in ('L', 'R'):
        arm = rig['parts'].get('arm_'+side, {})
        for role, node in arm.get('world_ik', {}).get('controls', {}).items():
            yield 'ik/wrist_'+side+'/'+role, arm, role, node


def _floor_offsets(rig):
    # A previous motion can have a keyed floor correction. It is local to
    # the foot's parent and must not become part of the character reference.
    for name, part in rig['parts'].items():
        if not name.startswith('leg_'):
            continue
        path = part['controls']['foot']+'.offsetParentMatrix'
        source = c.connectionInfo(path, sfd=True)
        if source and c.objExists(source.split('.')[0]+'.rigMotionFloor'):
            for axis, value in zip('XYZ', c.getAttr(path)[12:15]):
                yield name+'/foot.translate'+axis, value


def _world_reference(rig, master):
    result = {}
    for key, arm, role, node in world_controls(rig):
        control = arm['controls']['pole_locator' if role == 'pole' else 'end_locator']
        frame = live_edit._frame(control)*master.inverse()
        for axis, value in zip('XYZ', list(frame)[12:15]):
            result[key+'.translate'+axis] = value
        if role == 'wrist':
            angles = om.MTransformationMatrix(frame).rotation()
            angles.reorderIt(c.getAttr(node+'.rotateOrder'))
            for axis, value in zip('XYZ', angles):
                result[key+'.rotate'+axis] = math.degrees(value)
    return result


def _inputs(rig):
    # Only artist channels with registered zero relays can be staged.
    for name, part in rig['parts'].items():
        if name.startswith('hand_'):
            continue
        if not part.get('zero_controls'):
            raise ValueError('标准姿态需要归零控制器：'+name)
        for role, node in part['zero_controls'].items():
            data = scene_data.read(node+'.zeroChannelData')
            zero_channels.validate_gesture_inputs(zero_channels.registered_inputs(data))
            for attr in data['offsets']:
                plug = node+'.'+attr
                if c.getAttr(plug, lock=True):
                    raise ValueError('无法校准锁定通道：'+plug)
                yield name+'/'+role, attr, plug, data.get('motionDelta', {}).get(attr, 0.)


def fit(rig):
    """Solve at the character's fitted zero. Restore every staged value before returning."""
    if c.upAxis(q=True, axis=True) != 'y' or c.currentUnit(q=True, angle=True) != 'deg':
        raise ValueError('标准姿态需要 Y 向上、角度单位为度。')
    master = live_edit._frame(rig['master_control']) if rig.get('master_control') else om.MMatrix()
    inputs = list(_inputs(rig))
    staged = {p:-delta/zero_channels.gain(p) for _,_,p,delta in inputs}
    for name, mode in switch_panel.targets(rig).items():
        if not name.startswith('generic_'):
            staged[mode['plug']] = 0
    original = {p:c.getAttr(p) for p in staged}
    busy = arm_ik._busy
    arm_ik._busy = True
    try:
        for plug, value in staged.items():
            if original[plug] != value:
                c.setAttr(plug, value)
        _goals(rig, master)
        result = _world_reference(rig, master)
        for key, attr, plug, delta in inputs:
            if attr.startswith('rotate') or is_ik(key):
                value = c.getAttr(plug)*zero_channels.gain(plug)+delta
                result[key+'.'+attr] = 0. if abs(value) < 1e-9 else value
        for name, value in _floor_offsets(rig):
            result[name] += value
        return result
    finally:
        try:
            for plug, value in original.items():
                if c.getAttr(plug) != value:
                    c.setAttr(plug, value)
        finally:
            arm_ik._busy = busy


def register(rig):
    profile = fit(rig)
    root = rig['root']
    if not c.objExists(root+'.'+ATTR):
        c.addAttr(root, ln=ATTR, dt='string', hidden=True)
    c.setAttr(root+'.'+ATTR, json.dumps(profile, allow_nan=False), type='string')
    return profile


def _shift(node):
    plug = node+'.'+SHIFT
    return json.loads(c.getAttr(plug)) if c.objExists(plug) else [0.,0.,0.]


def _set_shift(node, values):
    # A translation-only OPM keeps native world IK keys and Euler handles intact.
    old = _shift(node)
    path = node+'.offsetParentMatrix'
    def matrix(v):
        return om.MMatrix([1,0,0,0, 0,1,0,0, 0,0,1,0, *v,1])
    if (c.connectionInfo(path, sfd=True) or not om.MMatrix(c.getAttr(path)).isEquivalent(matrix(old), 1e-8)):
        raise ValueError('世界 IK 已有其他矩阵偏移：'+node)
    if all(abs(a-b) < 1e-9 for a,b in zip(old, values)):
        return
    if not c.objExists(node+'.'+SHIFT):
        c.addAttr(node, ln=SHIFT, dt='string', hidden=True)
    c.setAttr(path, *list(matrix(values)), type='matrix')
    c.setAttr(node+'.'+SHIFT, json.dumps(values), type='string')


def world_reference(rig, profile):
    result = {}
    for key, _, _, node in world_controls(rig):
        for axis, previous in zip('XYZ', _shift(node)):
            name = key+'.translate'+axis
            if name in profile:
                result[name] = profile[name]-previous
    return result


def align_world(rig, profile, reference):
    for key, _, _, node in world_controls(rig):
        names = [key+'.translate'+a for a in 'XYZ']
        if all(k in profile and k in reference for k in names):
            _set_shift(node, [profile[k]-reference[k] for k in names])
        elif any(_shift(node)):
            _set_shift(node, [0.,0.,0.])


def restore(root):
    """Apply just the reference rotations and IK targets at the current time."""
    from . import motion_library as lib
    rig = scene_data.read(root+'.integratedRigData')
    plugs, _, relays = lib._channels(rig)
    with lib._edit():
        profile = read(root) or register(rig)
        if manual(root):
            use_default(root, True)
        values = dict(profile)
        spine = lib.adapt.existing(root)
        plugs.update(lib.adapt.extra_plugs(spine))
        values.update(spine.get('reference',{}))
        for name, value in _floor_offsets(rig):
            values[name] -= value
        for key, node in relays.items():
            data = scene_data.read(node+'.zeroChannelData')
            for attr, shift in data.get('motionDelta', {}).items():
                name = key+'.'+attr
                if name in values:
                    values[name] = (values[name]-shift)/data.get('motionScale',{}).get(attr,1.)
        for key, _, _, node in world_controls(rig):
            # A motion can have separate, time-dependent wrist/pole matches.
            for axis, shift in zip('XYZ', c.getAttr(node+'.offsetParentMatrix')[12:15]):
                values[key+'.translate'+axis] -= shift
        # Undo the retargeted palm basis for the character's own open hand.
        hand_offsets = lib.motion_fit.existing(root).get('hands',{})
        neutral = lib.motion_fit.motion_hands.neutral(rig, hand_offsets)
        for key in plugs:
            if key.startswith('hand_') and key.endswith(('.rotateX','.rotateY','.rotateZ')):
                values[key] = neutral.get(key,0.)
        edits = {}
        distance, angle = lib.adapt.cm(), lib.adapt.deg()
        for key, value in values.items():
            plug = plugs.get(key)
            if not plug:
                raise ValueError('标准姿态通道不存在或已锁定：'+key)
            value /= angle if key.endswith(lib.adapt.XYZ) else distance
            if abs(c.getAttr(plug)-value) > 1e-8:
                edits[plug] = value
        keyed = 0
        for plug, value in edits.items():
            curve = lib._source(plug)
            if curve:
                if (c.referenceQuery(curve, isNodeReferenced=True) or any(c.lockNode(curve,q=True,lock=True))
                        or len(c.listConnections(curve, s=False, d=True, p=True) or []) != 1):
                    raise ValueError('不能修改锁定、共享或引用的曲线：'+plug)
                if not c.setKeyframe(plug, value=value):
                    raise ValueError('写入当前帧失败：'+plug)
                keyed += 1
            c.setAttr(plug, value)
        return len(edits), keyed
