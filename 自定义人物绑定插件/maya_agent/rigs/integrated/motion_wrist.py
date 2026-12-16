"""Match world wrist and pole translations at imported space changes."""
import math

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


def clear(rig, body=True):
    """Remove only our solver offsets. Keep the fitted A-pose shift separate."""
    nodes = [row[3] for row in standard_pose.world_controls(rig)]
    hips = rig['parts'].get('body',{}).get('controls',{}).get('hips')
    if body and hips:
        nodes.append(hips)
    for node in nodes:
        path = node+'.offsetParentMatrix'
        src = c.connectionInfo(path, sfd=True)
        if not src:
            continue
        helper = src.split('.')[0]
        if node==hips and not c.objExists(helper+'.'+OWNER):
            continue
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


def _ik_times(tracks, side, times):
    """Keep exact switch anchors. Within IK only use times the animator keyed."""
    row = tracks.get('mode/wrist_'+side,{})
    keys = row.get('curve',{}).get('keys') or []
    active = (keys[0][1] if keys else row.get('value',0)) >= .5
    i = 0
    for tick in times:
        previous = active
        while i < len(keys) and keys[i][0] <= tick:
            active = keys[i][1] >= .5
            i += 1
        if previous and active:
            yield tick


def _time(tick):
    return om.MTime(tick,om.MTime.k6000FPS).asUnits(om.MTime.uiUnit())


def _master(rig, time):
    ctrl = rig.get('master_control')
    return om.MMatrix(c.getAttr(ctrl+'.worldMatrix[0]',time=time)) if ctrl else om.MMatrix()


def capture(rig, tracks, times):
    """Sparse shoulder-relative wrist and pole vectors, in arm lengths."""
    result = {}
    for side in ('L','R'):
        arm = rig['parts'].get('arm_'+side,{})
        ik = arm.get('world_ik',{}).get('controls',{})
        if not ik:
            continue
        length = sum(arm['lengths'][:2])
        if length < 1.e-6:
            continue
        samples = []
        for tick in _ik_times(tracks,side,times):
            time = _time(tick)
            shoulder = _position(arm['controls']['shoulder_fk'],time)
            inverse = _master(rig,time).inverse()
            samples.append([tick]+[v for role in ('wrist','pole')
                                   for v in ((_position(ik[role],time)-shoulder)*inverse)/length])
        if samples:
            result[side] = samples
    return result


def _targets(rig, arm, side, tracks, times, anchors):
    rows = anchors.get(side,[])
    if not rows:
        return []
    allowed = set(_ik_times(tracks,side,times))
    if not isinstance(rows,list) or len(rows)>len(allowed):
        raise ValueError('世界 IK 参考位置数量不符。')
    length = sum(arm['lengths'][:2])
    targets = []
    for row in rows:
        if (not isinstance(row,list) or len(row)!=7 or
                not all(type(v) in (int,float) and math.isfinite(v) for v in row) or
                row[0] not in allowed or max(abs(v) for v in row[1:])>1.e5):
            raise ValueError('世界 IK 参考位置无效。')
        tick = row[0]
        allowed.remove(tick)
        time = _time(tick)
        shoulder = _position(arm['controls']['shoulder_fk'],time)
        master = _master(rig,time)
        targets.append((time,[shoulder+(om.MVector(row[k:k+3])*length)*master for k in (1,4)]))
    return targets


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
        # Only original key times. Interpolate inside IK, hold after exit.
        for (time, entering, _), value in zip(samples, values):
            c.setKeyframe(curve, t=time, v=value, itt='linear', ott='linear' if entering else 'step')
        c.connectAttr(curve+'.output', path)
    c.connectAttr(compose+'.outputMatrix', node+'.offsetParentMatrix')


def _finish(pairs, samples, spans):
    for index,(node,_) in enumerate(pairs):
        rows = sorted(samples[node])
        if not index:
            # Hold the entry correction throughout a stationary wrist span.
            # The pole remains free to move while the body pivots on the hand.
            for start, end, _ in spans:
                lo, hi = _time(start), _time(end)
                value = next((v for t,_,v in rows if t==lo), None)
                if value is not None:
                    rows = [(t,flag,value if lo<=t<=hi else v) for t,flag,v in rows]
        _install(node,rows)


def match(rig, tracks, plugs, times=(), anchors=None, pins=None):
    """Run inside the motion edit transaction, after all channels are live."""
    matched = 0
    for side in ('L', 'R'):
        key = 'mode/wrist_'+side
        events = list(_events(tracks.get(key, {})))
        if not events and not (anchors or {}).get(side):
            continue
        arm = rig['parts']['arm_'+side]
        world = arm['world_ik']['controls']
        pairs = [(world['wrist'], arm['controls']['end_locator']),
                 (world['pole'], arm['controls']['pole_locator'])]
        mode = plugs[key]
        source = c.connectionInfo(mode, sfd=True)
        if events and (not source or c.nodeType(source.split('.')[0]) != 'animCurveTU'):
            raise ValueError('手腕模式曲线无法核对：'+mode)
        samples = {node:[] for node, _ in pairs}
        # Read the actual shoulder before forcing FK for the mode edges.
        # The wrist is in world space, so a local arm gain alone cannot keep
        # its reach consistent while a shorter character crosses the scene.
        for time, targets in _targets(rig,arm,side,tracks,times,anchors or {}):
            for (node,_), target in zip(pairs,targets):
                parent = om.MMatrix(c.getAttr(node+'.parentMatrix[0]',time=time))
                offset = (target-_position(node,time))*parent.inverse()
                samples[node].append((time,True,om.MVector(standard_pose._shift(node))+offset))
        if not events:
            _finish(pairs,samples,(pins or {}).get(side,[]))
            continue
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
        _finish(pairs,samples,(pins or {}).get(side,[]))
        matched += len(events)
    return matched
