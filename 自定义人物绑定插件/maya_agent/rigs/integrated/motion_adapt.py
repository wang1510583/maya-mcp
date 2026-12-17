"""Resolve clip differences without resampling a controller curve."""
import json
import math
import re

import maya.cmds as c
import maya.api.OpenMaya as om

from maya_agent.rigs import scene_data
from . import motion_neck

# animCurve keys and handles already use API units. Only command-layer scalars
# and static offsets need conversion. Matrices are always in cm.
CM = {'mm':.1, 'cm':1., 'm':100., 'km':100000., 'in':2.54, 'ft':30.48,
      'yd':91.44, 'mi':160934.4}
DEG = {'deg':1., 'rad':180./math.pi}
XYZ = ('rotateX','rotateY','rotateZ')
SPINE = re.compile(r'body/spine[0-9]{2}$')
CHANNELS = {prefix+axis:kind for prefix,kind in
            [('translate','doubleLinear'), ('rotate','doubleAngle'), ('scale','double')]
            for axis in 'XYZ'}
TRANSFORM = tuple(CHANNELS)
CHANNELS.update(chestWeight='double', hipsWeight='double')
TAG = 'motionSpineData'


def cm():
    return CM[c.currentUnit(q=True, linear=True)]


def deg():
    return DEG[c.currentUnit(q=True, angle=True)]


def convert(clip):
    try:
        length = CM[clip['linear']]/cm()
        angle = DEG[clip['angle']]/deg()
        units = clip.get('referenceUnits', [clip['linear'],clip['angle']])
        ref_scale = (CM[units[0]], DEG[units[1]])
    except (KeyError, TypeError, IndexError):
        raise ValueError('动作文件的距离或角度单位无法识别。')
    # Do not mutate the loaded clip. Preview and repeated imports share it.
    tracks = {}
    for key, row in clip['tracks'].items():
        if 'value' in row:
            if row['type'] == 'doubleLinear':
                row = dict(row, value=row['value']*length)
            elif row['type'] == 'doubleAngle':
                row = dict(row, value=row['value']*angle)
        tracks[key] = row
    reference = {k:v*ref_scale[int(k.endswith(XYZ))] for k,v in clip['reference'].items()}
    return dict(clip, tracks=tracks, reference=reference,
                referenceUnits=['cm','deg'], linear=c.currentUnit(q=True, linear=True),
                angle=c.currentUnit(q=True, angle=True))


def _euler(values, old, new):
    angles = om.MEulerRotation(*[math.radians(v) for v in values], old)
    angles.reorderIt(new)
    return [math.degrees(v) for v in angles]


def shoulder_bases(relays, reference):
    # An Euler *difference* loses the choice of solution at the A pose.
    # The absolute solver angles let us choose the same branch on another rig.
    bases = {}
    for key in ('arm_L/shoulder_fk', 'arm_R/shoulder_fk'):
        if key not in relays or not all(key+'.'+a in reference for a in XYZ):
            continue
        offsets = scene_data.read(relays[key]+'.zeroChannelData')['offsets']
        bases[key] = [offsets[a]+reference[key+'.'+a] for a in XYZ]
    return bases


def match_shoulders(profile, relays, bases):
    if not bases:
        return profile
    if not isinstance(bases, dict):
        raise ValueError('肩部参考角度无效。')
    profile = dict(profile)
    for key in ('arm_L/shoulder_fk', 'arm_R/shoulder_fk'):
        if key not in bases or key not in relays or not all(key+'.'+a in profile for a in XYZ):
            continue
        values = bases[key]
        if (not isinstance(values, list) or len(values) != 3 or
                not all(type(v) in (int, float) and math.isfinite(v) for v in values)):
            raise ValueError('肩部参考角度无效：'+key)
        node = relays[key]
        data = scene_data.read(node+'.zeroChannelData')
        rest = [data['offsets'][a]-data.get('motionDelta', {}).get(a, 0.) for a in XYZ]
        order = c.getAttr(node+'.rotateOrder')
        source = om.MEulerRotation(*[math.radians(v) for v in values], order)
        target = om.MEulerRotation(*[math.radians(v+profile[key+'.'+a]) for a,v in zip(XYZ,rest)], order)
        closest = target.closestSolution(source)
        for a, angle, offset in zip(XYZ, closest, rest):
            profile[key+'.'+a] = math.degrees(angle)-offset
    return profile


def order_plan(clip, orders, plugs):
    changes = {}
    for key, order in clip['orders'].items():
        if type(order) is not int or not 0 <= order < 6:
            raise ValueError('无效的旋转顺序：'+key)
        if key not in orders:
            if SPINE.fullmatch(key):
                continue
            raise ValueError('目标角色缺少控制器：'+key)
        if order == orders[key]:
            continue
        keys = [key+'.'+attr for attr in XYZ]
        nodes = {plugs[k].rsplit('.',1)[0] for k in keys if k in plugs and k in clip['tracks']}
        if len(nodes) != 1 or not all(k in plugs and k in clip['tracks'] for k in keys):
            raise ValueError('旋转顺序不同，缺少完整的 XYZ 旋转通道：'+key)
        node = nodes.pop()
        path = node+'.rotateOrder'
        if (not c.getAttr(path, settable=True) or c.connectionInfo(path, sfd=True)
                or any(c.lockNode(node,q=True,lock=True))):
            raise ValueError('目标旋转顺序已锁定或受驱动：'+key)
        changes[key] = (node, orders[key], order)
    return changes


def set_orders(root, changes):
    # The entire rotation is being replaced. Use the source Euler order on
    # the animator surface; move the fitted offsets into that basis too.
    if not changes:
        return
    profiles = {}
    for attr in ('rigStandardPose','rigMotionReference'):
        if c.objExists(root+'.'+attr):
            profiles[attr] = json.loads(c.getAttr(root+'.'+attr))
    for key,(node,old,new) in changes.items():
        base = [0.,0.,0.]
        path = node+'.zeroChannelData'
        data = json.loads(c.getAttr(path)) if c.objExists(path) else None
        if data:
            delta = data.get('motionDelta', {})
            base = [data['offsets'][a]-delta.get(a,0.) for a in XYZ]
        converted = _euler(base, old, new)
        names = [key+'.'+a for a in XYZ]
        for profile in profiles.values():
            if all(k in profile for k in names):
                pose = _euler([v+profile[k] for v,k in zip(base,names)], old, new)
                profile.update({k:v-b for k,v,b in zip(names,pose,converted)})
        if data:
            edges = scene_data.contextualize(data, node)['edges']
            for attr, value in zip(XYZ,converted):
                blend = edges[attr].split('.')[0]
                target = blend+'.inputB'
                if (c.nodeType(blend) != 'animBlendNodeAdditiveDA' or c.connectionInfo(target,sfd=True)
                        or not c.isConnected(node+'.'+attr, blend+'.inputA')
                        or abs(c.getAttr(target)*deg()-data['offsets'][attr]) > 1e-7):
                    raise ValueError('旋转偏移已被改动：'+key)
                c.setAttr(target, value/deg())
                data['offsets'][attr] = value
                data.get('motionDelta',{}).pop(attr,None)
            locked = c.getAttr(path, lock=True)
            if locked:
                c.setAttr(path, lock=False)
            c.setAttr(path, json.dumps(data), type='string', lock=locked)
        c.setAttr(node+'.rotateOrder',new)
    for attr,profile in profiles.items():
        c.setAttr(root+'.'+attr,json.dumps(profile),type='string')


def existing(root):
    path = root+'.'+TAG
    if not c.objExists(path) or not c.getAttr(path):
        return {}
    return scene_data.read(path)


def _spines(keys):
    return sorted(k for k in keys if SPINE.fullmatch(k))


def _split_helpers(state, replace_body, replace_neck):
    """An unrelated partial clip must not clear a previous spine or neck fit."""
    if not state or (replace_body and replace_neck):
        return state, {}
    if not replace_body and not replace_neck:
        return {}, state
    # The original format stores both independent subgraphs in one list.
    # Follow only connections between owned nodes, never scene connections.
    nodes = set(state['nodes'])
    pending = [state['helpers'].get(motion_neck.UPPER)]
    neck = set()
    while pending:
        node = pending.pop()
        if node in nodes and node not in neck:
            neck.add(node)
            pending.extend(c.listConnections(node) or [])

    def group(want_neck):
        owned = neck if want_neck else nodes-neck
        if not owned:
            return {}
        helpers = {k:v for k,v in state['helpers'].items() if v in owned}
        group = dict(nodes=sorted(owned), helpers=helpers,
                     outputs={k:v for k,v in state['outputs'].items() if v.partition('.')[0] in owned},
                     channels=[k for k in state['channels'] if k.partition('.')[0] in helpers],
                     reference={k:v for k,v in state['reference'].items() if k.partition('.')[0] in helpers},
                     expand=[] if want_neck else state.get('expand',[]))
        if want_neck:
            group[motion_neck.SPAN] = state[motion_neck.SPAN]
        return group
    return group(replace_neck), group(not replace_neck)


def _idle(body, key, state):
    role = key.split('/')[1]
    control = body.get('zero_controls',{}).get(role)
    if not control or not c.objExists(control):
        return False
    dst = _dst(body, key)
    if dst not in state.get('outputs',{}) and (c.connectionInfo(dst,sfd=True)
            or not om.MMatrix(c.getAttr(dst)).isEquivalent(om.MMatrix(),1e-9)):
        return False
    for attr in CHANNELS:
        plug = control+'.'+attr
        if not c.objExists(plug):
            continue
        if c.connectionInfo(plug,sfd=True):
            return False
        if attr in TRANSFORM and abs(c.getAttr(plug)-(1. if attr.startswith('scale') else 0.)) > 1.e-8:
            return False
    return True


def spine_plan(rig, clip, orders, neck=None):
    source = _spines(clip['orders'])
    body = rig['parts'].get('body', {})
    # Discovery intentionally skips unmatched target controls. Their physical
    # topology still determines which source curves need auxiliary transforms.
    target = _spines('body/'+name for name in body.get('controls', {}))
    has_body = bool(source or 'body/chest' in clip['orders'])
    has_neck = any(k.startswith('head/neck') for k in clip['orders'])
    state, keep = _split_helpers(existing(rig['root']), has_body, has_neck)
    if not has_body:
        target = []
    extra = source[len(target):]
    expand = target[len(source):] if source else []
    if source != target:
        if any(roles != ['body/spine%02d'%i for i in range(1,len(roles)+1)] for roles in (source,target)):
            # With a gap, only direct semantic matches are safe.
            extra, expand = [], []
        if expand and not body.get('zero_controls',{}).get(source[-1].split('/')[1]):
            expand = []
        expand = [k for k in expand if _idle(body, k, state)]
    if not extra and not expand and not state and neck is None:
        return None
    compatible = []
    for role in extra:
        attrs = {k.rsplit('.',1)[1]:v['type'] for k,v in clip['tracks'].items() if k.startswith(role+'.')}
        if not all(a in attrs for a in XYZ) or any(CHANNELS.get(a)!=t for a,t in attrs.items()):
            # An incomplete source segment cannot safely drive a helper.
            break
        compatible.append(role)
    return dict(extra=compatible, expand=expand, targets=target, source=source,
                state=state, keep=keep, neck=neck)


def time_label(unit):
    fps = {'game':15,'film':24,'pal':25,'ntsc':30,'show':48,'palf':50,'ntscf':60}.get(unit)
    return str(fps)+' fps' if fps else unit


def notes(clip, orders, spine):
    items = []
    if clip['time'] != c.currentUnit(q=True,time=True):
        items.append('帧率 {} → {}，保持时长，可能出现小数帧'.format(
            time_label(clip['time']), time_label(c.currentUnit(q=True,time=True))))
    if clip['linear'] != c.currentUnit(q=True,linear=True) or clip['angle'] != c.currentUnit(q=True,angle=True):
        items.append('按场景距离和角度单位换算静态值')
    if spine and (spine['extra'] or spine['expand']):
        items.append('中间脊柱 {} → {} 节，{}'.format(len(spine['source']),len(spine['targets']),
                      '多出的曲线保存在脊柱辅助控制器上' if spine['extra'] else '多出的节段跟随相邻控制器'))
    if spine and spine.get('neck') is not None:
        items.append('颈部 2 → 1 节，下段曲线保留在辅助控制器上并参与头颈跟随')
    if orders:
        items.append('将 {} 个控制器的旋转顺序设为源动作的顺序'.format(len(orders)))
    return items


def extra_plugs(state):
    return {key:state['helpers'][key.rsplit('.',1)[0]]+'.'+key.rsplit('.',1)[1]
            for key in state.get('channels',[])}


def export_spines(rig, plugs, orders, reference):
    state = existing(rig['root'])
    for key, node in state.get('helpers',{}).items():
        orders[key] = c.getAttr(node+'.rotateOrder')
    plugs.update(extra_plugs(state))
    reference.update(state.get('reference',{}))
    # Exclude unedited follower segments on a return trip to the shorter rig.
    for key in state.get('expand',[]):
        tracks = [k for k in plugs if k.startswith(key+'.')]
        if any(c.connectionInfo(plugs[k],sfd=True) or (k.endswith(TRANSFORM)
               and abs(c.getAttr(plugs[k])-(1. if '.scale' in k else 0.))>1e-8) for k in tracks):
            continue
        orders.pop(key,None)
        for k in tracks:
            del plugs[k]
            reference.pop(k,None)
    return motion_neck.export(rig, state, plugs, orders, reference)


def _owned(root, node):
    if (not c.objExists(node+'.motionSpineOwner') or not c.isConnected(root+'.message',node+'.motionSpineOwner')
            or c.referenceQuery(node,isNodeReferenced=True) or any(c.lockNode(node,q=True,lock=True))):
        raise ValueError('动作辅助节点已改变或受保护：'+node)


def select_helpers(root):
    helpers = list(existing(root).get('helpers',{}).values())
    if not helpers:
        raise ValueError('当前角色没有脊柱或颈部辅助控制器。')
    for node in helpers:
        _owned(root,node)
    c.select(helpers, replace=True)


def _clear(root, state):
    if not state:
        return
    nodes = state['nodes']
    outputs = state['outputs']
    for node in nodes:
        _owned(root,node)
        if c.nodeType(node) in ('transform','orientConstraint') and c.listRelatives(node,children=True):
            raise ValueError('动作辅助节点下有额外对象，无法自动替换。')
        for plug in c.listConnections(node, s=False, d=True, p=True) or []:
            if plug.split('.')[0] not in nodes and plug not in outputs:
                raise ValueError('动作辅助节点已连接到其他对象：'+plug)
    for plug,src in outputs.items():
        if not c.isConnected(src,plug) or src.split('.')[0] not in nodes:
            raise ValueError('动作补偿连接已改变：'+plug)
        c.disconnectAttr(src, plug)
        c.setAttr(plug, *list(om.MMatrix()), type='matrix')
    c.delete(nodes)
    c.setAttr(root+'.'+TAG, '', type='string')


def _dst(body, role):
    return body['controls'][role.split('/')[1]]+'.offsetParentMatrix'


def install(rig, clip, plan, plugs):
    if not plan:
        return
    root, body = rig['root'], rig['parts'].get('body')
    _clear(root,plan['state'])
    if not plan['extra'] and not plan['expand'] and plan.get('neck') is None and not plan.get('keep'):
        return
    state = plan.get('keep') or dict(nodes=[],helpers={},channels=[],outputs={},reference={},expand=[])
    state['expand'].extend(plan['expand'])
    def make(kind, name):
        options = dict(parent=root) if kind in ('transform','orientConstraint') else {}
        namespace = (body or rig['parts']['head'])['namespace']
        n = c.createNode(kind, name=namespace+':motion_'+name+'#',skipSelect=True,**options)
        c.addAttr(n, ln='motionSpineOwner', at='message', hidden=True)
        c.connectAttr(root+'.message',n+'.motionSpineOwner')
        state['nodes'].append(n)
        return n
    def connect(src, key):
        dst = _dst(body, key)
        if (not c.getAttr(dst,settable=True) or c.connectionInfo(dst,sfd=True) or
                not om.MMatrix(c.getAttr(dst)).isEquivalent(om.MMatrix(),1e-9)):
            raise ValueError('脊柱已有自定义偏移矩阵：'+key)
        c.connectAttr(src,dst)
        state['outputs'][dst] = src

    # Keep separate editable Maya curves for every source segment. Additional
    # local deltas compose in chain order, after the last shared controller.
    if plan['extra']:
        product = make('multMatrix','spineDelta')
        for index, key in enumerate(plan['extra']):
            role = key.split('/')[1]
            node = make('transform',role+'_')
            state['helpers'][key] = node
            c.setAttr(node+'.visibility',False)
            c.setAttr(node+'.rotateOrder',clip['orders'][key])
            for attr in ('chestWeight','hipsWeight'):
                c.addAttr(node,ln=attr,at='double',keyable=True)
            for name in clip['tracks']:
                if name.startswith(key+'.'):
                    state['channels'].append(name)
            for name,value in clip['reference'].items():
                if name.startswith(key+'.'):
                    state['reference'][name] = value
            angles = [math.radians(clip['reference'].get(key+'.'+a,0.)) for a in XYZ]
            inverse = om.MEulerRotation(*angles, clip['orders'][key]).asMatrix().inverse()
            c.setAttr(product+'.matrixIn[{}]'.format(2*index), *list(inverse), type='matrix')
            c.connectAttr(node+'.matrix',product+'.matrixIn[{}]'.format(2*index+1))
        connect(product+'.matrixSum',plan['targets'][-1] if plan['targets'] else 'body/chest')
        plugs.update(extra_plugs(state))
    elif plan['expand']:
        # Extra target segments gradually return to the chest's neutral delta.
        last = plan['source'][-1].split('/')[1]
        surface = body.get('zero_controls',{}).get(last)
        if not surface:
            raise ValueError('多节脊柱跟随需要归零控制器。')
        for i,key in enumerate(plan['expand']):
            blend = make('blendMatrix','spineFollow')
            c.connectAttr(surface+'.matrix',blend+'.target[0].targetMatrix')
            c.setAttr(blend+'.target[0].weight',1.-(i+1)/(len(plan['expand'])+1.))
            connect(blend+'.outputMatrix',key)
    if plan.get('neck') is not None:
        motion_neck.install(rig['parts']['head'], clip, plan['neck'], state, make, cm())
        plugs.update(extra_plugs(state))
    if not c.objExists(root+'.'+TAG):
        c.addAttr(root,ln=TAG,dt='string',hidden=True)
    c.setAttr(root+'.'+TAG,json.dumps(state),type='string')
