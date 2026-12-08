"""Mirror selected animator controls using the owning character's role map."""
from collections import namedtuple
import math

import maya.cmds as c
import maya.api.OpenMaya as om

from maya_agent.rigs import live_edit, scene_data, zero_channels
from . import generic_mirror
from .box_preview import _path

TR = live_edit.TR
FLIP_X = om.MMatrix((-1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1))
FLIP_Z = om.MMatrix((1,0,0,0, 0,1,0,0, 0,0,-1,0, 0,0,0,1))
# Dependencies such as the wrist-to-pole and foot-to-knee spaces cross DAG branches.
ORDER = ('clavicle', 'shoulder_fk', 'middle_fk', 'end_fk', 'end_locator',
         'pole_locator', 'foot', 'heel', 'toe_end', 'ball', 'toe', 'knee')
PARENT_ROLE = {'middle_fk':'shoulder_fk', 'end_fk':'middle_fk', 'heel':'foot',
               'toe_end':'heel', 'ball':'toe_end', 'toe':'toe_end'}


def _rotation(matrix):
    return om.MTransformationMatrix(matrix).rotation(asQuaternion=True).asMatrix()


def _fit_reflection(rig):
    anchors = rig.get('mirror_anchors')
    if not anchors:
        # Legacy clavicle zero groups retain their original fitting matrices.
        anchors = []
        for side in ('L','R'):
            part = rig['parts'].get('shoulder_'+side, {})
            node = _path(c, part.get('controls', {}).get('clavicle'))
            if node:
                parent = c.listRelatives(node, parent=True, fullPath=True)
                if parent:
                    anchors.append(c.getAttr(parent[0]+'.matrix')[12:15])
    if len(anchors) != 2:
        # Center-only characters may have been fitted away from X=0. Use
        # the stored fitting pivot, never the translated/animated controller.
        body, head = rig['parts'].get('body'), rig['parts'].get('head')
        origin_x = 0.0
        if body and c.objExists(body['namespace']+':bodyDrive_hipsReference'):
            origin_x = c.getAttr(body['namespace']+':bodyDrive_hipsReference.matrix')[12]
        elif head and head.get('head_position') and c.objExists(head['head_position']):
            rest = c.getAttr(head['head_position']+'.restTranslate')[0]
            origin_x = (om.MPoint(*rest) * om.MMatrix(c.getAttr(head['root']+'.matrix'))).x
        matrix = list(FLIP_X)
        matrix[12] = 2 * origin_x
        return om.MMatrix(matrix)
    left, right = [om.MVector(*p) for p in anchors]
    normal = left-right
    normal.y = 0.0  # This rig fits Y-up characters. Uneven shoulders do not tilt the plane.
    if normal.length() < 1e-8:
        return FLIP_X
    normal.normalize()
    offset = normal * ((left+right) * normal)
    rows = [float(i==j)-2*normal[i]*normal[j] if j<3 else 0.0
            for i in range(3) for j in range(4)]
    return om.MMatrix(rows + list(offset) + [1.0])


def _surface(part, role):
    return (part.get('zero_controls', {}).get(role) or
            part.get('live_controls', {}).get(role) or part['controls'].get(role))


def _wrist_basis(part):
    wrist = part.get('mirror_wrist_frame')
    if wrist is None:
        # Older hand modules have no stored wrist frame. Maya dagPose stores
        # the original world matrix independently of current skinned animation.
        plug = c.connectionInfo(part['root'] + '.offsetParentMatrix', sfd=True)
        owner = plug.split('.')[0] if plug else ''
        for member in (c.listConnections(owner + '.message', s=False, d=True,
                                         type='dagPose', plugs=True) if owner else []) or []:
            pose, attr = member.split('.', 1)
            if attr.startswith('members[') and c.getAttr(pose + '.bindPose'):
                wrist = c.getAttr(pose + '.worldMatrix' + attr[7:])
                break
    if wrist is None:
        raise ValueError('旧手指绑定缺少手腕绑定姿态：' + part['root'])
    return _rotation(om.MMatrix(wrist))


def _finger_frame(part, role):
    """Fitted frame relative to the wrist origin, regardless of current pose."""
    node = part['controls'][role]
    basis = om.MMatrix()
    root = _path(c, part['root'])
    while True:
        group = c.listRelatives(node, parent=True, fullPath=True)[0]
        basis *= om.MMatrix(c.getAttr(group + '.offsetParentMatrix'))
        node = c.listRelatives(group, parent=True, fullPath=True)[0]
        if node == root:
            return basis * _wrist_basis(part)
        if not node.startswith(root + '|'):
            raise ValueError('手指控制器层级已改变：' + role)


def _finger_pairs(part, other, reflection):
    # Finger numbers follow the user's load order, which can differ by side.
    def knuckles(hand):
        return {r:om.MVector(*list(_finger_frame(hand, r))[12:15])
                for r in hand['controls'] if r.endswith('_01')}

    def nearest(points, target):
        distances = sorted(((p-target).length(), r) for r,p in points.items())
        if distances and (len(distances) == 1 or distances[1][0]-distances[0][0] > 1e-6):
            return distances[0][1]

    left, right = knuckles(part), knuckles(other)
    pairs = {}
    for role, point in left.items():
        match = nearest(right, point * reflection)
        if match and nearest(left, right[match] * reflection) == role:
            pairs[role.split('_')[0]] = match.split('_')[0]
    return pairs


def _pose(part, role):
    """The animator surface and the solver input may occupy entirely different spaces."""
    source = part['controls'][role]
    surface = _surface(part, role)
    ik = part.get('world_ik') or {}
    active = bool(ik and c.getAttr(ik['global_plug']) >= .5)
    if active and role in ('pole_locator', 'end_fk'):
        source = surface = ik['controls']['pole' if role == 'pole_locator' else 'wrist']
    if not c.objExists(source) or not c.objExists(surface):
        raise ValueError('绑定记录中的控制器已删除：' + surface)
    return source, surface, active


def _local_goal(part, other, role, target_role, src, dst, reflection):
    if role == 'clavicle':
        def basis(node):
            zero = c.listRelatives(node, parent=True, fullPath=True)[0]
            return _rotation(om.MMatrix(c.getAttr(zero + '.matrix')))
        mapping = basis(src) * reflection * basis(dst).inverse()
    else:
        mapping = (_rotation(_finger_frame(part, role)) * reflection *
                   _rotation(_finger_frame(other, target_role)).inverse())
    rot = om.MEulerRotation(*[math.radians(v) for v in c.getAttr(src+'.rotate')[0]],
                            c.getAttr(src+'.rotateOrder')).asMatrix()
    goal = om.MTransformationMatrix(mapping.inverse() * rot * mapping).rotation()
    goal.reorderIt(c.getAttr(dst+'.rotateOrder'))
    previous = om.MEulerRotation(*[math.radians(v) for v in c.getAttr(dst+'.rotate')[0]], goal.order)
    translation = om.MVector(*c.getAttr(src+'.translate')[0]) * mapping
    return list(translation) + [math.degrees(v) for v in goal.closestSolution(previous)]


CenterPose = namedtuple('CenterPose', 'order node goal destinations animated')


def _world_reflection(rig, reflection):
    master = rig.get('master_control') or rig['root']
    frame = om.MMatrix(c.xform(master, q=True, ws=True, m=True))
    return frame.inverse() * reflection * frame


def _center_pose(rig, part, role, reflection):
    node = part['controls'][role]
    control = _surface(part, role)
    if 'hips' in part['controls']:
        # Body fitting writes the bone axes into each control's zero group.
        basis_node = node[:-5] + '_zero'
        reverse = part.get('body_drive', {}).get('global_plug')
        first = 'chest' if reverse and c.getAttr(reverse) else 'hips'
        order = 0 if role == first else 1 if role in ('hips','chest') else 2
    else:
        # All necks and the head share the head module's original upright axes.
        basis_node = part['root']
        order = 3 if role == 'head' else 4 + int(role[4:])
    basis = _rotation(om.MMatrix(c.getAttr(basis_node + '.matrix')))
    linear = list(reflection)
    linear[12:15] = (0,0,0)
    local_flip = basis * om.MMatrix(linear) * basis.inverse()
    current = live_edit._frame(node)
    rigid = list(_rotation(current))
    rigid[12:15] = list(current)[12:15]
    goal = local_flip * om.MMatrix(rigid) * _world_reflection(rig, reflection)
    destinations = {node+'.'+a: control+'.'+a for a in TR}
    if role == 'head':
        # Native translation follows the neck. Its offset is the editable input
        # behind the visible positionOffset proxy and owns its animation curves.
        for a in 'XYZ':
            attr = '.positionOffset'+a
            if c.objExists(control+attr) and c.getAttr(control+attr, lock=True):
                raise ValueError('目标通道已锁定：' + control+attr)
            destinations[node+'.translate'+a] = node+attr
    if c.objExists(control+'.zeroChannelData'):
        data = scene_data.read(control+'.zeroChannelData')
        zero_channels.validate_gesture_inputs(zero_channels.registered_inputs(data))
    animated = {}
    for plug in destinations.values():
        if c.getAttr(plug, lock=True):
            raise ValueError('目标通道已锁定：' + plug)
        animated[plug] = _animated(plug)
    return CenterPose(order, node, goal, destinations, animated)


def _pose_error(pose):
    actual = live_edit._frame(pose.node)
    position = max(abs(actual[i]-pose.goal[i]) for i in (12,13,14))
    rotation = max(abs(a-b) for a,b in zip(_rotation(actual), _rotation(pose.goal)))
    return max(position, rotation)


def _match_body_positions(poses):
    # The spine slide and reverse body modes couple translations across
    # controls. Measure their linear response with rotations held fixed,
    # as in body_zero.switch, using only selected animator inputs.
    from maya_agent.rigs.body_direction import _linear_solve
    def positions():
        return [v for p in poses for v in list(live_edit._frame(p.node))[12:15]]
    plugs = [p.destinations[p.node+'.translate'+a] for p in poses for a in 'XYZ']
    wanted = [v for p in poses for v in list(p.goal)[12:15]]
    base = positions()
    columns = []
    for plug in plugs:
        old = c.getAttr(plug)
        try:
            c.setAttr(plug, old+1)
            columns.append([v-b for v,b in zip(positions(),base)])
        finally:
            c.setAttr(plug, old)
    for _ in range(3):
        delta = [w-v for w,v in zip(wanted, positions())]
        if max(map(abs,delta)) < 1e-6:
            break
        for plug, step in zip(plugs, _linear_solve(list(zip(*columns)), delta)):
            c.setAttr(plug, c.getAttr(plug)+step)


def _apply_centers(poses, auto):
    before = {plug:c.getAttr(plug) for pose in poses for plug in pose.animated}
    bodies = [p for p in poses if p.order < 3]
    for p in bodies:
        live_edit._world(p.node, p.goal, p.destinations)
    if any(_pose_error(p) > 1e-6 for p in bodies):
        _match_body_positions(bodies)
    # Head rotation feeds every neck blend. The last neck drives head position.
    heads = [p for p in poses if p.order == 3]
    for p in heads:
        live_edit._world(p.node, p.goal, p.destinations, solve_translation=False)
    for p in poses:
        if p.order > 3:
            live_edit._world(p.node, p.goal, p.destinations)
    for p in heads:
        live_edit._world(p.node, p.goal, p.destinations)
    if any(_pose_error(p) > 1e-5 for p in poses):
        raise ValueError('所选中线控制器无法达到镜像姿态，请检查控制器的空间与驱动。')
    final = {plug:c.getAttr(plug) for plug in before}
    for pose in poses:
        for plug, animated in pose.animated.items():
            _key_change(plug, before[plug], final[plug], animated or auto)


def _targets(selection, skipped):
    matched = set()
    for root in c.ls('::*.integratedRigData', objectsOnly=True, long=True) or []:
        rig = scene_data.read(root + '.integratedRigData')
        reflection = _fit_reflection(rig)
        for key, part in rig['parts'].items():
            center = key in ('body','head')
            if not center and not key.endswith(('_L', '_R')):
                continue
            other = rig['parts'].get(key[:-1] + ('R' if key.endswith('_L') else 'L'), {})
            fingers = None
            for role in part['controls']:
                if not center and role not in ORDER and not role.startswith('finger'):
                    continue
                handles = {_path(c, _surface(part, role))}
                ik = part.get('world_ik') or {}
                if role in ('end_fk','pole_locator') and ik and c.getAttr(ik['global_plug']) >= .5:
                    handles.add(_path(c, ik['controls']['wrist' if role == 'end_fk' else 'pole']))
                selected_handles = handles & selection
                if not selected_handles:
                    continue
                if matched & selected_handles:
                    raise ValueError('控制器的绑定记录不唯一：' + min(selected_handles))
                matched.update(selected_handles)
                if center:
                    yield rig, part, None, role, role, reflection
                    continue
                target_role = role
                if role.startswith('finger') and other:
                    if fingers is None:
                        fingers = _finger_pairs(part, other, reflection)
                    finger, segment = role.split('_')
                    target_role = fingers.get(finger, '') + '_' + segment
                if not other.get('controls', {}).get(target_role):
                    skipped.extend(sorted(selected_handles))
                    continue
                yield rig, part, other, role, target_role, reflection
    skipped.extend(sorted(selection - matched))


def _animated(plug):
    edge = c.connectionInfo(plug, sfd=True)
    if not edge:
        return False
    curve = edge.split('.')[0]
    types = ('animCurveTU',) if plug.rsplit('.',1)[-1].startswith('positionOffset') else ('animCurveTL','animCurveTA')
    if c.nodeType(curve) not in types or any(c.lockNode(curve,q=True,lock=True)):
        raise ValueError('目标通道有驱动或动画层，请检查：' + plug)
    time_source = c.connectionInfo(curve+'.input', sfd=True)
    if time_source and c.nodeType(time_source.split('.')[0]) != 'time':
        raise ValueError('目标曲线使用自定义时间输入：' + plug)
    return True


def _key_change(plug, before, value, key):
    if key and abs(value-before) > 1e-8 and not c.setKeyframe(plug, value=value):
        raise ValueError('无法在当前帧写入关键帧：' + plug)


def _plan():
    selection = c.ls(sl=True, long=True) or []
    if not selection:
        raise ValueError('请先选择要镜像的控制器或已配对的通用部件，可多选。')
    nodes = {c.listRelatives(n, p=True, f=True)[0] if '.' not in n and c.objectType(n, isAType='shape')
             else n for n in selection}
    centers, actions, skipped = [], [], []
    props, matched = generic_mirror.plan(nodes)
    for rig, part, other, role, target_role, reflection in _targets(nodes-matched, skipped):
        if other is None:
            centers.append(_center_pose(rig, part, role, reflection))
            continue
        src, _, src_ik = _pose(part, role)
        dst, control, dst_ik = _pose(other, target_role)
        if role in ('end_fk', 'pole_locator') and src_ik != dst_ik:
            raise ValueError('请先将左右手腕切到相同的 FK / IK 模式。')
        local = role == 'clavicle' or role.startswith('finger')
        parent = None
        if local:
            goal = _local_goal(part, other, role, target_role, src, dst, reflection)
        else:
            axis = FLIP_Z if 'shoulder_fk' in part['controls'] else FLIP_X
            anchor = PARENT_ROLE.get(role)
            if anchor and not (role == 'end_fk' and src_ik):
                # Independent FK edits keep the target's own parent pose.
                frame = live_edit._frame(part['controls'][anchor])
                goal = axis * live_edit._frame(src) * frame.inverse() * axis
                parent = other['controls'][anchor]
            else:
                goal = axis * live_edit._frame(src) * _world_reflection(rig, reflection)
        registered = {}
        if c.objExists(control + '.zeroChannelData'):
            data = scene_data.read(control + '.zeroChannelData')
            registered = data['offsets']
            zero_channels.validate_gesture_inputs(zero_channels.registered_inputs(data))
        plugs = {}
        for attr in TR:
            plug = control + '.' + attr
            if c.getAttr(plug, lock=True):
                if attr in registered or c.getAttr(plug, keyable=True):
                    raise ValueError('目标通道已锁定：' + plug)
                continue
            plugs[attr] = _animated(plug)
        if not plugs:
            raise ValueError('目标没有可编辑的姿态通道：' + control)
        actions.append((role, dst, control, local, goal, plugs, parent))
    if not centers and not actions and not props:
        raise ValueError('所选对象中没有可镜像的部件。通用部件请先用「添加镜像」配对。')
    centers.sort(key=lambda p:p.order)
    actions.sort(key=lambda a: ORDER.index(a[0]) if a[0] in ORDER else len(ORDER))
    return centers, actions, props, skipped


def mirror_selected():
    centers, actions, props, skipped = _plan()  # Snapshot every source before writing either side.
    if not c.undoInfo(q=True, state=True):
        raise ValueError('请启用 Maya 撤销后再镜像姿态。')
    auto = c.autoKeyframe(q=True, state=True)
    chunk = 'MirrorSelectedRigPose'
    c.undoInfo(openChunk=True, chunkName=chunk)
    try:
        c.autoKeyframe(state=False)
        _apply_centers(centers, auto)
        for role, dst, control, local, goal, plugs, parent in actions:
            before = {attr:c.getAttr(control+'.'+attr) for attr in plugs}
            if local:
                for attr, value in zip(TR, goal):
                    if attr in plugs:
                        value += before[attr] - c.getAttr(dst+'.'+attr)
                        if abs(value-before[attr]) > 1e-8:
                            c.setAttr(control+'.'+attr, value)
            else:
                destinations = {dst+'.'+attr:control+'.'+attr for attr in TR}
                if parent:
                    goal = goal * live_edit._frame(parent)
                live_edit._world(dst, goal, destinations)
            after = {attr:c.getAttr(control+'.'+attr) for attr in plugs}
            for attr, animated in plugs.items():
                _key_change(control+'.'+attr, before[attr], after[attr], animated or auto)
        generic_mirror.apply(props, auto)
    except Exception:
        c.autoKeyframe(state=auto)
        c.undoInfo(closeChunk=True)
        if c.undoInfo(q=True, undoName=True) == chunk:
            c.undo()
        raise
    else:
        c.autoKeyframe(state=auto)
        c.undoInfo(closeChunk=True)
    return len(centers) + len(actions) + len(props), skipped
