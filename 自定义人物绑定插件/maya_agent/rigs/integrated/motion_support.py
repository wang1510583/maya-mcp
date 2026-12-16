"""Stationary world-IK spans. Inspect real skin support, never resample curves."""
import math

import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma
import maya.cmds as c

from maya_agent.rigs import head_knee_space
from . import motion_wrist as wrist

FIELD = 'handPins'


def _selection(node):
    selection = om.MSelectionList()
    selection.add(node)
    return selection


def _vertices(rig, side):
    """Hand-dominated skin vertices only. No selection or time-slider edits."""
    weights = {}
    for part in ('arm_'+side, 'hand_'+side):
        data = rig['parts'].get(part,{})
        rows = data.get('original_target_mapping') or data.get('target_mapping',[])
        for row in (rows[2:3] if part.startswith('arm_') else rows):
            joint = (head_knee_space._constraint_target(row)
                     if row.get('constraint') and row.get('driver') else row['target'])
            for node in set(c.listConnections(joint,type='skinCluster') or []):
                skin = oma.MFnSkinCluster(_selection(node).getDependNode(0))
                influence = _selection(joint).getDagPath(0)
                sel, values = skin.getPointsAffectedByInfluence(influence)
                index = 0
                for i in range(sel.length()):
                    path, group = sel.getComponent(i)
                    ids = om.MFnSingleIndexedComponent(group).getElements()
                    if path.apiType()==om.MFn.kMesh and path.isVisible():
                        dst = weights.setdefault(path.fullPathName(),{})
                        for j, vertex in enumerate(ids):
                            dst[vertex] = dst.get(vertex,0.)+values[index+j]
                    index += len(ids)
    return {key:[i for i,w in v.items() if w>.7] for key,v in weights.items()}


def _surface(rig, side):
    """Read the animated mesh in DG time; use a joint estimate without a skin."""
    arm = rig['parts']['arm_'+side]
    length = sum(arm['lengths'][:2])
    try:
        geometry = _vertices(rig,side)
    except (RuntimeError, ValueError, TypeError, KeyError):
        geometry = {}

    def height(tick):
        time = wrist._time(tick)
        ctx = om.MDGContext(om.MTime(time,om.MTime.uiUnit()))
        values = []
        for path, ids in geometry.items():
            if not ids:
                continue
            try:
                obj = _selection(path+'.outMesh').getPlug(0).asMObject(ctx)
                points = om.MFnMesh(obj).getPoints(om.MSpace.kObject)
                matrix = om.MMatrix(c.getAttr(path+'.worldMatrix[0]',time=time))
                values.append(min((points[i]*matrix).y for i in ids))
            except (IndexError, RuntimeError, TypeError):
                continue
        if values:
            return min(values)
        hand = rig['parts'].get('hand_'+side,{})
        nodes = [n for k,n in hand.get('controls',{}).items() if k.startswith('finger')]
        if nodes:
            return min(wrist._position(n,time).y for n in nodes)-.025*length
        return None

    return height


def _stationary(rig, side, tracks, times):
    """Include the IK entry, exclude FK exit and non-flat interpolations."""
    arm = rig['parts'].get('arm_'+side,{})
    nodes = arm.get('world_ik',{}).get('controls',{})
    if not nodes:
        return []
    active = set(wrist._ik_times(tracks,side,times))
    keys = tracks.get('mode/wrist_'+side,{}).get('curve',{}).get('keys',[])
    active.update(k[0] for p,k in zip(keys,keys[1:]) if p[1]<.5<=k[1])
    if len(active)<2:
        return []
    tolerance = max(1.e-5, sum(arm['lengths'][:2])*1.e-5)
    def point(t):
        return wrist._position(nodes['wrist'],wrist._time(t))
    spans = []
    previous = origin = None
    for tick in times:
        if tick not in active:
            previous = None
            continue
        current = point(tick)
        if (previous is not None and (current-origin).length()<tolerance and
                all((point(previous+(tick-previous)*u)-origin).length()<tolerance
                    for u in (1./3,2./3))):
            if spans and spans[-1][1]==previous:
                spans[-1][1] = tick
            else:
                spans.append([previous,tick])
        else:
            origin = current
        previous = tick
    return spans


def capture(rig, tracks, times, floors):
    pins = {}
    floor = sum(floors.values())/len(floors) if floors else None
    for side in ('L','R'):
        spans = _stationary(rig,side,tracks,times)
        if not spans:
            continue
        length = sum(rig['parts']['arm_'+side]['lengths'][:2])
        height = _surface(rig,side)
        for start, end in spans:
            height(start+1)  # invalidate a Maya timed mesh cached before the last edit
            low = height(start)
            ground = low is not None and floor is not None and abs(low-floor)<.03*length
            pins.setdefault(side,[]).append([start,end,ground])
    return pins


def verified(rig, tracks, times, profile):
    """Metadata may only pin an actual constant portion of a world IK curve."""
    pins = profile.get(FIELD,{})
    if not isinstance(pins,dict):
        raise ValueError('手部支撑段数据无效。')
    result = {}
    for side, rows in pins.items():
        if side not in ('L','R') or not isinstance(rows,list):
            raise ValueError('手部支撑侧别无效。')
        spans = _stationary(rig,side,tracks,times)
        last = -math.inf
        for item in rows:
            if (not isinstance(item,list) or len(item)!=3 or type(item[2]) is not bool or
                    not all(type(x) in (int,float) and math.isfinite(x) for x in item[:2])):
                raise ValueError('手部支撑段数据无效。')
            a,b,_ = item
            if (last>=a or not a<b or a not in times or b not in times or
                    not any(start<=a and b<=end for start,end in spans)):
                raise ValueError('手部支撑段与实际 IK 曲线不一致。')
            result.setdefault(side,[]).append(item)
            last = b
    return result


def settle(rig, pins, times, floors, anchors):
    """Bring the shoulders within reach while keeping both foot IKs in place."""
    if not floors or not any(row[2] for group in pins.values() for row in group):
        return False
    body = rig['parts'].get('body',{}).get('controls',{}).get('hips')
    if not body:
        return False
    floor = sum(floors.values())/len(floors)
    offsets = {}
    for side, spans in pins.items():
        height = _surface(rig,side)
        arm = rig['parts']['arm_'+side]
        length = sum(arm['lengths'][:2])
        for start, end, ground in spans:
            if not ground:
                continue
            # Maya can keep the last timed mesh output across a graph edit.
            # Request a different context before reading the new entry pose.
            height(start+1)
            low = height(start)
            if low is None or abs(low-floor)>.35*length:
                continue
            shift = floor-low
            # Lead in and release only at existing keys close to the span.
            before = [t for t in times if t<start]
            after = [t for t in times if t>end]
            if before:
                offsets.setdefault(min(before,key=lambda t:abs(t-(start-400))),0.)
            offsets[start] = offsets[end] = shift
            # Once the hand is planted the shoulder moves, not the wrist.
            # Recover the original reach at authored IK keys where feasible.
            lock = wrist._position(arm['world_ik']['controls']['wrist'],wrist._time(start))
            lock.y += shift
            for tick, *vectors in (anchors or {}).get(side,[]):
                if not start < tick <= end:
                    continue
                time = wrist._time(tick)
                shoulder = wrist._position(arm['controls']['shoulder_fk'],time)
                reach = (om.MVector(vectors[:3])*wrist._master(rig,time)).length()*length
                r2 = reach**2 - (lock.x-shoulder.x)**2 - (lock.z-shoulder.z)**2
                if r2 > 0 and shoulder.y>lock.y:
                    dy = lock.y+math.sqrt(r2)-shoulder.y
                    offsets[tick] = max(shift-.12*length,min(shift+.12*length,dy))
            if after and after[0]-end<=120:
                exit_height = height(after[0])
                if exit_height is not None and abs(exit_height-floor)<.25*length:
                    offsets[after[0]] = floor-exit_height
                    after = after[1:]
            if after:
                offsets.setdefault(min(after,key=lambda t:abs(t-(end+500))),0.)
    if not offsets or max(abs(v) for v in offsets.values())<.0001:
        return False
    opm = body+'.offsetParentMatrix'
    if (c.connectionInfo(opm,sfd=True) or not c.getAttr(opm,settable=True) or
            not om.MMatrix(c.getAttr(opm)).isEquivalent(om.MMatrix(),1.e-8)):
        raise ValueError('胯部已有其他矩阵偏移，无法自动匹配手部支撑。')
    samples = []
    for tick, delta in sorted(offsets.items()):
        time = wrist._time(tick)
        parent = om.MMatrix(c.getAttr(body+'.parentMatrix[0]',time=time))
        samples.append((time,True,om.MVector(0.,delta,0.)*parent.inverse()))
    wrist._install(body,samples)
    return True
