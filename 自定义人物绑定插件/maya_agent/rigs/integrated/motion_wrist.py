"""Match world wrist and pole translations at imported space changes."""
import maya.api.OpenMaya as om
import maya.cmds as c

from . import motion_adapt, standard_pose

OWNER = 'rigMotionWristOwner'


def _create(kind, node):
    helper = c.createNode(kind, name='motionWristMatch#', skipSelect=True)
    c.addAttr(helper, ln=OWNER, at='message', hidden=True)
    c.connectAttr(node+'.message', helper+'.'+OWNER)
    return helper


def _owned(node, helper):
    return (c.objExists(helper+'.'+OWNER) and c.isConnected(node+'.message', helper+'.'+OWNER)
            and not c.referenceQuery(helper, isNodeReferenced=True)
            and not any(c.lockNode(helper, q=True, lock=True))
            and len(c.listConnections(helper, s=False, d=True, p=True) or []) == 1)


def clear(rig):
    """Remove only our solver offsets. Keep the fitted A-pose shift separate."""
    for _, _, _, node in standard_pose.world_controls(rig):
        path = node+'.offsetParentMatrix'
        src = c.connectionInfo(path, sfd=True)
        if not src:
            continue
        helper = src.split('.')[0]
        if c.nodeType(helper) != 'composeMatrix' or not _owned(node, helper):
            raise ValueError('世界 IK 已有其他矩阵偏移：'+node)
        inputs = set(c.listConnections(helper, s=True, d=False) or []) - {node}
        for curve in inputs:
            if (c.nodeType(curve) != 'animCurveTL' or not _owned(node, curve)
                    or c.connectionInfo(curve+'.input', sfd=True) not in ('', 'time1.outTime')):
                raise ValueError('手腕切换偏移已连接其他驱动：'+node)
        c.disconnectAttr(src, path)
        c.delete([helper]+list(inputs))
        base = om.MTransformationMatrix()
        base.setTranslation(om.MVector(standard_pose._shift(node)), om.MSpace.kTransform)
        c.setAttr(path, *list(base.asMatrix()), type='matrix')


def _events(row):
    keys = row.get('curve', {}).get('keys', [])
    for old, new in zip(keys, keys[1:]):
        if (old[1] >= .5) != (new[1] >= .5):
            time = om.MTime(new[0], om.MTime.k6000FPS).asUnits(om.MTime.uiUnit())
            yield time, new[1] >= .5


def _position(node, time):
    return om.MVector(c.getAttr(node+'.worldMatrix[0]', time=time)[12:15])


def _install(node, samples):
    base = om.MVector(standard_pose._shift(node))
    if all((value-base).length() < 1e-7 for _, _, value in samples):
        return
    compose = _create('composeMatrix', node)
    for i, axis in enumerate('XYZ'):
        path = compose+'.inputTranslate'+axis
        values = [value[i]/motion_adapt.cm() for _, _, value in samples]
        if max(values)-min(values) < 1e-9:
            c.setAttr(path, values[0])
            continue
        curve = _create('animCurveTL', node)
        # Only real mode edges are anchors. Interpolate across one IK span,
        # then hold until the next entry. No keys on the animator's curves.
        for (time, entering, _), value in zip(samples, values):
            c.setKeyframe(curve, t=time, v=value, itt='linear', ott='linear' if entering else 'step')
        c.connectAttr(curve+'.output', path)
    c.connectAttr(compose+'.outputMatrix', node+'.offsetParentMatrix')


def match(rig, tracks, plugs):
    """Run inside the motion edit transaction, after all channels are live."""
    matched = 0
    for side in ('L', 'R'):
        key = 'mode/wrist_'+side
        events = list(_events(tracks.get(key, {})))
        if not events:
            continue
        arm = rig['parts']['arm_'+side]
        world = arm['world_ik']['controls']
        pairs = [(world['wrist'], arm['controls']['end_locator']),
                 (world['pole'], arm['controls']['pole_locator'])]
        mode = plugs[key]
        source = c.connectionInfo(mode, sfd=True)
        if not source or c.nodeType(source.split('.')[0]) != 'animCurveTU':
            raise ValueError('手腕模式曲线无法核对：'+mode)
        samples = {node:[] for node, _ in pairs}
        # The FK locator itself changes space at the switch. Evaluate its FK
        # branch at the exact key, not the previous frame or a nearby sample.
        c.disconnectAttr(source, mode)
        try:
            c.setAttr(mode, 0)
            for node, goal in pairs:
                standard_pose._set_shift(node, standard_pose._shift(node))
                base = om.MVector(standard_pose._shift(node))
                _position(goal, events[0][0]+1)  # invalidate a cached timed DG context
                for time, entering in events:
                    parent = om.MMatrix(c.getAttr(node+'.parentMatrix[0]', time=time))
                    delta = (_position(goal, time)-_position(node, time))*parent.inverse()
                    samples[node].append((time, entering, base+delta))
        finally:
            c.connectAttr(source, mode)
        for node, _ in pairs:
            _install(node, samples[node])
        matched += len(events)
    return matched
