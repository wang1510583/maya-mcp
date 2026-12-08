"""Scene-persistent mirror partners for an integrated character's generic props."""
import json
from collections import namedtuple

import maya.cmds as c
import maya.api.OpenMaya as om

from maya_agent.rigs import live_edit, scene_data


ATTRIBUTE = 'genericMirrorPairs'
GenericPose = namedtuple('GenericPose', 'node goal destinations animated')


def _selection():
    selected = c.ls(sl=True, long=True) or []
    return [c.listRelatives(n, p=True, f=True)[0]
            if '.' not in n and c.objectType(n, isAType='shape') else n for n in selected]


def _member(root, row, kind):
    identity = row.get(kind+'_uuid')
    if not identity:
        return None
    # Resolve the UUID in this character's reference. A new local object that
    # happens to reuse a deleted object's name must never inherit its pairing.
    if not c.referenceQuery(root, isNodeReferenced=True):
        matches = c.ls(identity, long=True) or []
        return matches[0] if len(matches) == 1 else None
    try:
        return (c.ls(scene_data.resolve_uuid(identity, root, row[kind]), long=True) or [None])[0]
    except ValueError:
        return None


def _members(root, rig, selection):
    """Both the prop and its box controller select the same animation input."""
    rows = {}
    for row in rig.get('generic_objects', []):
        control = _member(root, row, 'control')
        target = _member(root, row, 'target')
        if row.get('control_uuid') is None:
            control = target  # Earlier rigs animate the prop itself.
        aliases = selection.intersection((control, target))
        rows[row['target_uuid']] = (control, aliases)
    return rows


def _pairs(root):
    plug = root+'.'+ATTRIBUTE
    return json.loads(c.getAttr(plug) or '[]') if c.objExists(plug) else []


def _neutral_axes(node, row):
    """Use the fitted parent space and intrinsic axes, independent of posed wrists."""
    from .mirror_pose import _rotation
    def angles(attr):
        values = c.getAttr(node+'.'+attr)[0]
        return [om.MAngle(v,om.MAngle.uiUnit()).asRadians() for v in values]
    axis = om.MEulerRotation(*angles('rotateAxis')).asMatrix()
    orient = om.MEulerRotation(*angles('jointOrient')).asMatrix() if c.nodeType(node)=='joint' else om.MMatrix()
    stored = row.get('hierarchy_driver', {}).get('control_matrix')
    offset = om.MMatrix(stored if stored else c.getAttr(node+'.offsetParentMatrix'))
    basis = axis * orient * _rotation(offset)
    if not c.getAttr(node+'.inheritsTransform'):
        return basis
    # The builder fits target 1 under the master to the prop's original
    # parent frame. It stays there through animated parent/space changes.
    constraints = c.listConnections(row['group']+'.translateX', s=True, d=False, type='parentConstraint') or []
    if len(constraints) != 1:
        raise ValueError('无法读取通用部件的绑定空间：'+node)
    targets = c.parentConstraint(constraints[0], q=True, targetList=True) or []
    if len(targets) != 2:
        raise ValueError('通用部件的双空间约束已改变：'+node)
    return basis * _rotation(om.MMatrix(c.xform(targets[1],q=True,ws=True,m=True)))


def register_selected():
    from .mirror_pose import _fit_reflection, _world_reflection
    selected = _selection()
    if len(selected) != 2 or len(set(selected)) != 2:
        raise ValueError('请选中同一角色的两个不同通用部件或其控制器。')
    candidates = []
    for root in c.ls('::*.integratedRigData', objectsOnly=True, long=True) or []:
        rig = scene_data.read(root+'.integratedRigData')
        members = _members(root, rig, set(selected))
        hits = [[(identity,control) for identity,(control,aliases) in members.items()
                 if n in aliases and control] for n in selected]
        if all(len(hit)==1 for hit in hits) and hits[0][0][0] != hits[1][0][0]:
            candidates.append((root, rig, [hit[0] for hit in hits]))
    if len(candidates) != 1:
        raise ValueError('请选择同一角色已添加的两个不同通用部件，可选原物件或控制器。')
    root, rig, found = candidates[0]
    (first, a), (second, b) = found
    names = (a.rsplit('|',1)[-1], b.rsplit('|',1)[-1])
    pairs = _pairs(root)
    ids = {first, second}
    if any(set(p['members']) == ids for p in pairs):
        return '已有镜像配对：{} ↔ {}'.format(*names)
    reflection = list(_world_reflection(rig, _fit_reflection(rig)))
    reflection[12:15] = (0,0,0)
    rows = {row['target_uuid']:row for row in rig['generic_objects']}
    basis = _neutral_axes(b, rows[second]) * om.MMatrix(reflection) * _neutral_axes(a, rows[first]).inverse()
    kept = [p for p in pairs if not ids.intersection(p['members'])]
    replaced = len(kept) != len(pairs)
    kept.append(dict(members=[first,second], basis=list(basis)))
    # Keep custom mappings separate from the builder's rig definition.
    plug = root+'.'+ATTRIBUTE
    if any(c.lockNode(root,q=True,lock=True)) or (c.objExists(plug) and not c.getAttr(plug,settable=True)):
        raise ValueError('角色的镜像配对数据已锁定。')
    c.undoInfo(openChunk=True, chunkName='AddGenericMirrorPair')
    created = False
    try:
        if not c.objExists(plug):
            c.addAttr(root,longName=ATTRIBUTE,dataType='string',hidden=True)
            created = True
        c.setAttr(plug,json.dumps(kept),type='string')
    except Exception:
        if created:
            c.deleteAttr(plug)
        raise
    finally:
        c.undoInfo(closeChunk=True)
    return ('已更新镜像配对：' if replaced else '已添加镜像配对：') + '{} ↔ {}'.format(*names)


def plan(selection):
    from .mirror_pose import _animated, _fit_reflection, _rotation, _world_reflection
    poses, matched = [], set()
    for root in c.ls('::*.genericMirrorPairs', objectsOnly=True, long=True) or []:
        if not c.objExists(root+'.integratedRigData'):
            continue
        pairs = _pairs(root)
        rig = scene_data.read(root+'.integratedRigData')
        rows = _members(root, rig, selection)
        reflection = _world_reflection(rig, _fit_reflection(rig))
        for pair in pairs:
            left, right = pair['members']
            basis = om.MMatrix(pair['basis'])
            for source, dest, flip in ((left,right,basis),(right,left,basis.inverse())):
                src, aliases = rows.get(source,(None,set()))
                if not aliases:
                    continue
                dst = rows.get(dest,(None,set()))[0]
                if not src or not dst:
                    raise ValueError('配对的通用部件缺少控制器，请恢复或重新配对。')
                if matched.intersection(aliases):
                    raise ValueError('此通用部件有重复的镜像记录：'+src)
                matched.update(aliases)
                frame = live_edit._frame(src)
                rigid = list(_rotation(frame))
                rigid[12:15] = list(frame)[12:15]
                goal = flip * om.MMatrix(rigid) * reflection
                plugs = [dst+'.'+a for a in live_edit.TR]
                animated = {p:_animated(p) for p in plugs if not c.getAttr(p,lock=True)}
                if not animated:
                    raise ValueError('目标通用部件的位移和旋转已锁定：'+dst)
                poses.append(GenericPose(dst,goal,{p:p for p in plugs},animated))
    return sorted(poses,key=lambda p:p.node.count('|')), matched


def apply(poses, auto):
    from .mirror_pose import _pose_error, _key_change
    # Limb controls and other generic parents can drive these spaces. All goals
    # were captured before any writes. Finish parents before keying children.
    before = {p:c.getAttr(p) for pose in poses for p in pose.animated}
    for _ in range(len(poses)):
        for pose in poses:
            if _pose_error(pose) > 1e-7:
                live_edit._world(pose.node, pose.goal, pose.destinations)
        if all(_pose_error(p) < 1e-5 for p in poses):
            break
    if any(_pose_error(p) >= 1e-5 for p in poses):
        raise ValueError('通用部件未达到镜像姿态，请检查目标的锁定通道和空间。')
    final = {p:c.getAttr(p) for p in before}
    for pose in poses:
        for plug, animated in pose.animated.items():
            _key_change(plug, before[plug], final[plug], animated or auto)
