"""Whole-character motion files. Semantic plugs only, no executable scene data."""
import json
import math
import os
import tempfile
from contextlib import contextmanager

import maya.cmds as c
import maya.api.OpenMaya as om

from maya_agent.rigs import arm_ik, scene_data, switch_panel, zero_channels
from . import motion_curves as curves, standard_pose, motion_adapt as adapt, motion_wrist, motion_fit, motion_support, motion_match

FORMAT = 'integrated-motion-1'
TICK_ENCODING = 'keyTickDrawSpecial'
PROFILE = 'rigMotionReference'
TR = zero_channels.TR


def roots():
    return sorted(c.ls('::*.integratedRigData', objectsOnly=True, long=True) or [])


def _actual(plug):
    seen = set()
    while plug and plug not in seen:
        seen.add(plug)
        sel = om.MSelectionList()
        sel.add(plug)
        p = sel.getPlug(0)
        if not om.MFnAttribute(p.attribute()).isProxyAttribute:
            return p.name()
        plug = c.connectionInfo(plug, sfd=True)
    raise ValueError('代理属性已失效：' + str(seen))


def _source(plug):
    src = c.connectionInfo(plug, sfd=True)
    if not src:
        return None
    node = src.split('.')[0]
    if c.nodeType(node) not in curves.TYPES or not src.endswith('.output'):
        raise ValueError('存在动画层、约束或其他驱动，无法无损传递：' + plug)
    return node


def _controls(rig):
    if rig.get('master_control'):
        yield 'master', rig['master_control']
    for part, data in sorted(rig['parts'].items()):
        controls = dict(data['controls'])
        controls.update(data.get('live_controls', {}))
        if data.get('zero_controls'):
            controls = data['zero_controls']
        for role, node in sorted(controls.items()):
            yield part+'/'+role, node
    for row in rig.get('generic_objects', []):
        if row.get('control'):
            node = scene_data.resolve_uuid(row['control_uuid'], rig['root'], row['control'])
            yield 'generic/'+str(row['number']), node


def _channels(rig, *, exclude=None, include=None):
    exclude = exclude or set()
    owners = {k.partition('.')[0] for k in include} if include is not None else None
    from maya_agent.rigs import live_edit
    if live_edit._gesture or arm_ik._pending or c.play(q=True, state=True):
        raise ValueError('请结束控制器拖动、模式切换或播放后再操作。')
    plugs, orders, seen, relays = {}, {}, set(), {}
    def put(key, path):
        if key in exclude or (include is not None and key not in include):
            return
        plug = _actual(path)
        if plug in seen:
            return
        if c.getAttr(plug, lock=True):
            raise ValueError('动画通道已锁定：' + plug)
        _source(plug)
        seen.add(plug)
        plugs[key] = plug

    def transform(key, node):
        if key in exclude or (owners is not None and key not in owners):
            return
        if not c.objExists(node):
            if include is not None:
                return
            raise ValueError('缺少控制器：' + node)
        orders[key] = c.getAttr(node+'.rotateOrder')
        driver = c.connectionInfo(node+'.rotateOrder', sfd=True)
        if driver and not (key.startswith('generic/') and driver.endswith('.rotateOrder')
                           and not c.connectionInfo(driver, sfd=True)):
            raise ValueError('旋转顺序受驱动：' + node)
        data = scene_data.read(node+'.zeroChannelData') if c.objExists(node+'.zeroChannelData') else {}
        if data:
            zero_channels.validate_gesture_inputs(zero_channels.registered_inputs(data))
            relays[key] = node
        attrs = set(c.listAttr(node, keyable=True, scalar=True) or [])
        # A channel hidden after keying still owns its original animation.
        direct = c.listConnections(node, s=True, d=False, type='animCurve', c=True, p=True) or []
        attrs.update(p.split('.', 1)[1] for p in direct[::2])
        for attr in sorted(attrs):
            if include is not None and key+'.'+attr not in include:
                continue
            path = node+'.'+attr
            if c.getAttr(path, lock=True):
                if c.listConnections(path, s=True, d=False, type='animCurve'):
                    raise ValueError('锁定通道含动画：' + path)
                continue
            if attr == 'current_rotation' and c.connectionInfo(_actual(path), sfd=True) and not c.listConnections(
                    _actual(path), s=True, d=False, type='animCurve'):
                continue  # elbow roll readout
            put(key+'.'+attr, path)

    # Claim the real mode and IK inputs before their visible proxy aliases.
    for name, entry in sorted(switch_panel.targets(rig).items()):
        if ('mode/'+name in exclude or (include is not None and 'mode/'+name not in include
                and not (name.startswith('wrist_') and any(k.startswith('ik/'+name+'/') for k in owners)))):
            continue
        data = arm_ik._switch_module(entry['owner'])._data(entry['owner'])
        put('mode/'+name, data['global_plug'])
        if name.startswith('wrist_'):
            for role, node in sorted(data['controls'].items()):
                transform('ik/'+name+'/'+role, node)
            for i, path in enumerate(data.get('offset_inputs', [])):
                put('ik/'+name+'/offset'+str(i), path)
        elif name.startswith('generic_'):
            for i, node in enumerate(data['offsets']):
                for attr in TR:
                    put(name+'/offset'+str(i)+'.'+attr, node+'.'+attr)
        elif name == 'hips' and not data.get('fixed_zero'):
            for i, node in enumerate(data['controls']):
                for group, paths in data['match_inputs'][node]['offsets'].items():
                    for j, path in enumerate(paths):
                        put('bodyMatch/{}/{}/{}'.format(i, group, j), path)
    for key, node in _controls(rig):
        transform(key, node)
    return plugs, orders, relays


def _profile(root, automatic=True):
    if standard_pose.manual(root):
        return json.loads(c.getAttr(root+'.'+PROFILE))
    return standard_pose.read(root) if automatic else {}


def _ground(rig):
    result = {}
    for part, data in rig['parts'].items():
        if not part.startswith('leg_'):
            continue
        points = (data.get('pivot_placement') or {}).get('bind_points')
        result[part] = min(points[k][1] for k in ('heel', 'toe_end')) if points else 0.
    return result


def _sole(part, tick):
    # Query the fitted reverse foot in DG context, without moving the time slider.
    time = om.MTime(tick, om.MTime.k6000FPS).asUnits(om.MTime.uiUnit())
    def height(role):
        n = part['controls'][role]
        pivot = [x*adapt.cm() for x in c.getAttr(n+'.rotatePivot')[0]]
        world = om.MMatrix(c.getAttr(n+'.worldMatrix[0]', time=time))
        return (om.MPoint(*pivot)*world).y
    return min(height('heel'), height('toe_end'))


def _heights(leg, times):
    # A timed getAttr can reuse Maya's previous DG context even after a new
    # connection or key edit. Invalidate that context before each read pass.
    times = sorted(times)
    if times:
        _sole(leg, times[-1] if len(times) > 1 else times[0]+1)
    return {t:_sole(leg, t) for t in times}


def _times(tracks):
    return sorted({k[0] for row in tracks.values() for k in row.get('curve', {}).get('keys', [])})


def _reference(rig, relays, profile=None):
    if profile is None:
        profile = _profile(rig['root'])
    result = standard_pose.world_reference(rig, profile)
    for key, node in relays.items():
        data = scene_data.read(node+'.zeroChannelData')
        for attr in data['offsets']:
            if attr.startswith('rotate') or (standard_pose.is_ik(key) and key+'.'+attr in profile):
                # Re-exporting a retargeted clip must not apply its offset twice.
                result[key+'.'+attr] = (profile.get(key+'.'+attr, 0.) -
                                        data.get('motionDelta', {}).get(attr, 0.))
    return result


def motion_rig(root, people_only=False):
    rig = scene_data.read(root+'.integratedRigData')
    return dict(rig, generic_objects=[]) if people_only else rig


def capture(root, people_only=False, system_fallback=False):
    rig = motion_rig(root, people_only)
    plugs, orders, relays = _channels(rig)
    inferred = None
    if system_fallback and not standard_pose.manual(root) and not standard_pose.read(root):
        # Fit stages and restores the inputs without registering a pose on the artist's rig.
        with _edit():
            inferred = standard_pose.fit(rig)
    reference = _reference(rig, relays, inferred)
    span = adapt.export_spines(rig, plugs, orders, reference)
    proportions = motion_fit.exported(rig, relays, plugs, orders, reference)
    tracks = {}
    for key, plug in plugs.items():
        node = _source(plug)
        row = dict(type=c.getAttr(plug, type=True))
        if node:
            row['curve'] = curves.read(node)
        else:
            row['value'] = c.getAttr(plug)
        tracks[key] = row
    times = _times(tracks)
    if not times:
        raise ValueError('当前角色没有控制器关键帧。')
    contact = motion_fit.contacts(root, tracks)
    original_support = contact is not None and 'handPins' in proportions
    if contact is None:
        contact = {}
        for part, floor in _ground(rig).items():
            leg = rig['parts'][part]
            tolerance = max(.05, sum(leg['lengths'][:2])*.001)
            contact[part] = [t for t,h in _heights(leg, times).items() if abs(h-floor) <= tolerance]
    clip = dict(format=FORMAT, version=rig['version'], tickEncoding=TICK_ENCODING,
                time=c.currentUnit(q=True, time=True),
                linear=c.currentUnit(q=True, linear=True), angle=c.currentUnit(q=True, angle=True),
                orders=orders, tracks=tracks, reference=reference, referenceUnits=['cm','deg'], contact=contact,
                standardPose=bool(inferred or standard_pose.read(root)) and not standard_pose.manual(root))
    if span is not None:
        clip[adapt.motion_neck.SPAN] = span
    if proportions['limbs'] or proportions['hands']:
        if not original_support:
            proportions = dict(proportions,worldIK=motion_wrist.capture(rig,tracks,times),
                               handPins=motion_support.capture(rig,tracks,times,_ground(rig)))
        clip[motion_fit.FIELD] = proportions
    if clip['standardPose']:
        bases = adapt.shoulder_bases(relays, reference)
        if bases:
            clip['shoulderBasisDeg'] = bases
    return clip


def save(root, path, overwrite=True):
    clip = capture(root)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf8') as stream:
            json.dump(clip, stream, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        # A second user may have created the same name during capture.
        if overwrite:
            os.replace(temp, path)
        elif os.name == 'nt':
            os.rename(temp, path)  # Windows fails if the destination exists.
        else:
            os.link(temp, path)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    return clip


def load(path):
    with open(path, 'rb') as stream:
        raw = stream.read()
    clip = json.loads(raw.decode('utf8'))
    if clip.get('format') != FORMAT:
        raise ValueError('不是本插件支持的动作文件。')
    motion_fit.read_companion(path,raw,clip)
    # Old exporters wrote bool(frame) for every tick. The rig version alone
    # cannot identify the exporter. Repair only a whole-file match in memory.
    if 'tickEncoding' not in clip:
        keys = [key for row in clip['tracks'].values()
                for key in row.get('curve', {}).get('keys', [])]
        if keys and all(len(k) == 12 and k[11] is bool(k[0]) for k in keys):
            for key in keys:
                key[11] = False
    return clip


def describe(clip):
    tracks = clip['tracks']
    counts = {k:len(v['curve']['keys']) for k,v in tracks.items() if 'curve' in v}
    return '{} 条曲线，{} 个键，其中模式键 {} 个'.format(
        len(counts), sum(counts.values()), sum(v for k,v in counts.items() if k.startswith('mode/')))


@contextmanager
def _edit():
    if not c.undoInfo(q=True, state=True):
        raise ValueError('请先开启 Maya 撤销。')
    busy, auto = arm_ik._busy, c.autoKeyframe(q=True, state=True)
    arm_ik._busy = True
    name = 'ApplyRigMotion'
    started = False
    c.undoInfo(openChunk=True, chunkName=name)
    try:
        try:
            # Even a failure on the first attribute must have its own undo
            # item. Maya batch returns an empty undoName for named chunks.
            marker = c.createNode('network', name='motionTransaction#', skipSelect=True)
            started = True
            c.delete(marker)
            c.autoKeyframe(state=False)
            yield
        finally:
            c.autoKeyframe(state=auto)
            c.undoInfo(closeChunk=True)
    except Exception:
        if started and c.undoInfo(q=True, undoName=True) in (name, '', None):
            c.undo()
        raise
    finally:
        arm_ik._busy = busy
        arm_ik._sync_mode_cache()


def select_reference(root, system):
    rig = scene_data.read(root+'.integratedRigData')
    if not system and not c.objExists(root+'.'+PROFILE):
        raise ValueError('此角色还没有手动参考姿态。')
    _channels(rig)
    with _edit():
        if system and not standard_pose.read(root):
            standard_pose.register(rig)
        standard_pose.use_default(root, system)


def calibrate(root):
    rig = scene_data.read(root+'.integratedRigData')
    plugs, _, relays = _channels(rig)
    if any(c.getAttr(v) for k,v in plugs.items() if k.startswith('mode/')):
        raise ValueError('请先将各模式切到 0，摆好共同参考姿态。')
    profile = {}
    for key, node in relays.items():
        data = scene_data.read(node+'.zeroChannelData')
        for attr in data['offsets']:
            if attr.startswith('rotate'):
                profile[key+'.'+attr] = c.getAttr(node+'.'+attr)*adapt.deg()+data.get('motionDelta', {}).get(attr, 0.)
    if not profile:
        raise ValueError('此角色没有可校准的归零旋转通道。')
    with _edit():
        if not c.objExists(root+'.'+PROFILE):
            c.addAttr(root, ln=PROFILE, dt='string')
        c.setAttr(root+'.'+PROFILE, json.dumps(profile), type='string')
        standard_pose.use_default(root, False)
    return len(profile)


def _number(value):
    if not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError('动作文件含无效数值。')
    return value


def _prepare(root, clip, people_only=False, *, static_reset=False, exclude=None):
    if clip.get('format') != FORMAT:
        raise ValueError('不支持的动作文件版本。')
    clip = adapt.convert(clip)
    rig = motion_rig(root, people_only)
    original = clip['tracks']
    order_only = set(clip['orders']) - {k.partition('.')[0] for k in original}
    if not static_reset:
        rig, clip = motion_match.select(rig, clip)
    plugs, orders, relays = _channels(rig, exclude=exclude, include=None if static_reset else clip['tracks'])
    clip, fit = motion_fit.prepare(rig,clip,relays)
    clip, neck = adapt.motion_neck.prepare(clip, orders, {a:adapt.CHANNELS[a] for a in adapt.TRANSFORM})
    spine = adapt.spine_plan(rig,clip,orders,neck)
    extra = set(spine['extra']) if spine else set()
    if neck is not None:
        extra.add(adapt.motion_neck.UPPER)
    old = {}
    if not static_reset and not _times(original):
        raise ValueError('动作文件没有关键帧。')
    available = dict(_controls(rig))
    matched = {}
    for key, row in clip['tracks'].items():
        plug = plugs.get(key)
        auxiliary = key.rsplit('.',1)[0] in extra
        if not plug and not auxiliary and '.' in key:
            owner, attr = key.rsplit('.', 1)
            control = available.get(owner)
            if control and attr in TR and c.objExists(control+'.'+attr):
                candidate = _actual(control+'.'+attr)
                if candidate not in plugs.values():
                    if c.getAttr(candidate, lock=True):
                        raise ValueError('动画通道已锁定：' + candidate)
                    _source(candidate)
                    plug = plugs[key] = candidate
        if not static_reset and not auxiliary and not plug:
            continue
        matched[key] = row
        if not auxiliary and (not plug or c.getAttr(plug, type=True) != row['type']):
            raise ValueError('目标角色缺少对应通道或属性类型不符：' + key)
        if 'curve' in row:
            data = row['curve']
            curves.validate(data)
            kind = {'doubleLinear':'animCurveTL', 'doubleAngle':'animCurveTA'}.get(row['type'], 'animCurveTU')
            if data['kind'] != kind:
                raise ValueError('动画曲线类型不符：' + key)
        else:
            _number(row['value'])
    if not static_reset:
        preserved = set(available) - set(clip['orders']) - set((spine or {}).get('expand', []))
        preserved -= order_only
        clip['tracks'] = matched
        motion_match.finish(rig, clip, fit, original, relays, extra, _times)
        fit['preserved'] = preserved
    changes = adapt.order_plan(clip, orders, plugs)
    replaced = {k:plugs[k] for k in clip['tracks'] if k in plugs}
    if spine:
        replaced.update(adapt.extra_plugs(spine['state']))
    for key, plug in replaced.items():
        curve = _source(plug)
        if curve:
            if (len(c.listConnections(curve, d=True, s=False, p=True) or []) != 1
                    or c.referenceQuery(curve, isNodeReferenced=True)
                    or any(c.lockNode(curve, q=True, lock=True))):
                raise ValueError('目标曲线被共享、引用或锁定：' + curve)
            curves.read(curve)
            old[key] = curve
    for key, value in clip['reference'].items():
        _number(value)
        if key.startswith('ik/') and key in plugs:
            continue
        if key.rsplit('.', 1)[0] not in relays and key.rsplit('.',1)[0] not in extra:
            raise ValueError('目标缺少归零控制器：' + key)
    return rig, plugs, relays, old, clip, changes, spine, replaced, fit


def _plan(root, clip):
    return _prepare(root, clip)[:4]


def preview(root, clip, people_only=False):
    _, _, _, old, prepared, changes, spine, _, fit = _prepare(root, clip, people_only)
    notes = adapt.notes(clip, changes, spine) + motion_fit.notes(fit)
    if fit['skipped']:
        notes.insert(0, '跳过 {} 个未匹配的源通道，实际导入 {}。'.format(fit['skipped'], describe(prepared)))
    notes.extend(fit['messages'])
    if fit.get('preserved'):
        notes.append('保留 {} 个目标控制器的原动画和静态值。'.format(len(fit['preserved'])))
    pins = prepared.get(motion_fit.FIELD,{}).get('handPins',{})
    if pins:
        notes.append('检测到世界 IK 手腕定点，保持手腕位置并允许肘部跟随身体。')
    return len(old), notes


def _align(rig, relays, reference, automatic=False, bases=None, fit=None):
    # The animator's editable values stay unchanged. Apply a constant reference
    # pose delta to the existing offset relay. Keep its metadata in sync for
    # interactive gestures, mode matching, mirroring and Euler filtering.
    if automatic and not standard_pose.read(rig['root']):
        standard_pose.register(rig)
    if automatic and standard_pose.manual(rig['root']):
        standard_pose.use_default(rig['root'], True)
    profile = standard_pose.read(rig['root']) if automatic else _profile(rig['root'], False)
    if automatic:
        profile = adapt.match_shoulders(profile, relays, bases)
    matched = (fit or {}).get('matched')
    scope = motion_match.world_rig(rig, matched) if matched is not None else rig
    standard_pose.align_world(scope, profile, reference)
    changed = 0
    scales = (fit or {}).get('scales',{})
    poles = (fit or {}).get('poles',{})
    for key, node in relays.items():
        path = node+'.zeroChannelData'
        original = json.loads(c.getAttr(path))
        bias = (fit or {}).get('bias',{}) if key=='body/hips' else {}
        data = scene_data.contextualize(original, node)
        delta = dict(data.get('motionDelta', {}))
        gains = dict(data.get('motionScale', {}))
        edits = {}
        for attr, value in data['offsets'].items():
            name = key+'.'+attr
            if matched is not None and name not in matched:
                continue
            rotation = attr.startswith('rotate')
            gain = 1. if rotation else scales.get(key,1.)
            prior_gain = gains.get(attr,1.)
            if (name not in reference and attr not in delta and attr not in bias and key not in poles
                    and gain == prior_gain == 1.):
                continue
            prev = delta.get(attr, 0.)
            desired = (_number(profile.get(name, 0.)) - gain*_number(reference[name])) if name in reference else 0.
            if key in poles and attr in poles[key]:
                desired = poles[key][attr] - (value-prev)
            desired += bias.get(attr,0.)
            if abs(desired-prev) < 1e-10 and abs(prior_gain-gain)<1.e-10:
                continue
            blend = data['edges'][attr].split('.')[0]
            target = blend+'.inputB'
            kind = 'animBlendNodeAdditiveDA' if rotation else 'animBlendNodeAdditiveDL'
            if (c.nodeType(blend) != kind or not c.isConnected(node+'.'+attr, blend+'.inputA')
                    or any(c.connectionInfo(blend+'.'+w,sfd=True) for w in ('weightA','weightB'))
                    or abs(c.getAttr(blend+'.weightA')-prior_gain)>1.e-6
                    or abs(c.getAttr(blend+'.weightB')-1.)>1.e-6
                    or c.connectionInfo(target, sfd=True) or abs(c.getAttr(target)*(adapt.deg() if rotation else adapt.cm())-value) > 1e-7):
                raise ValueError('归零通道比例或偏移已被修改：' + node)
            if gain != prior_gain:
                edits[blend+'.weightA'] = gain
            if gain == 1.:
                gains.pop(attr,None)
            else:
                gains[attr] = gain
            original['offsets'][attr] = value-prev+desired
            edits[target] = original['offsets'][attr]/(adapt.deg() if rotation else adapt.cm())
            delta[attr] = desired
        if edits:
            for plug, value in edits.items():
                c.setAttr(plug, value)
            original['motionDelta'] = delta
            if gains:
                original['motionScale'] = gains
            else:
                original.pop('motionScale',None)
            locked = c.getAttr(path, lock=True)
            if locked:
                c.setAttr(path, lock=False)
            c.setAttr(path, json.dumps(original), type='string', lock=locked)
            changed += 1
    return changed


def _clear_ground(leg):
    n = leg['controls']['foot']
    plug = n+'.offsetParentMatrix'
    incoming = c.connectionInfo(plug, sfd=True)
    if incoming:
        compose = incoming.split('.')[0]
        if (not c.objExists(compose+'.rigMotionFloor') or c.nodeType(compose) != 'composeMatrix'
                or len(c.listConnections(incoming, d=True, s=False, p=True) or []) != 1):
            raise ValueError('脚部已有外部矩阵驱动：' + n)
        children = c.listConnections(compose, s=True, d=False) or []
        for child in children:
            if (c.nodeType(child) != 'animCurveTL' or not c.objExists(child+'.rigMotionFloor')
                    or len(c.listConnections(child+'.output', s=False, d=True, p=True) or []) != 1):
                raise ValueError('脚底补偿节点连接已改变：' + n)
        c.delete([compose]+children)
        c.setAttr(plug, *list(om.MMatrix()), type='matrix')
    if not om.MMatrix(c.getAttr(plug)).isEquivalent(om.MMatrix(), 1e-9):
        raise ValueError('脚部存在自定义偏移矩阵：' + n)


def _floor_node(kind):
    node = c.createNode(kind, name='motionFloor#', skipSelect=True)
    c.addAttr(node, ln='rigMotionFloor', at='bool', dv=True)
    return node


def _plant(leg, floor, times, contacts, prevent_sink=False):
    # A separate IK offset, only at authored times. Never add keys to a control.
    if not contacts:
        return 0
    node = leg['controls']['foot']
    corrections = []
    # A different sole or stance width can put a support between the original
    # contact markers below ground. Correct only at existing authored times.
    # Never pull an airborne foot down unless the source marks a contact.
    heights = _heights(leg, times if prevent_sink else contacts)
    for tick in times:
        time = om.MTime(tick, om.MTime.k6000FPS).asUnits(om.MTime.uiUnit())
        value = om.MVector()
        if tick in contacts or (prevent_sink and heights[tick] < floor):
            dy = floor - heights[tick]
            if abs(dy) > max(.001, sum(leg['lengths'][:2])*.00001):
                parent = om.MMatrix(c.getAttr(node+'.parentMatrix[0]', time=time))
                value = om.MVector(0, dy/adapt.cm(), 0) * parent.inverse()
        corrections.append((time, value))
    if not any(v.length() > 1e-8 for _, v in corrections):
        return 0
    compose = _floor_node('composeMatrix')
    for i, axis in enumerate('XYZ'):
        plug = compose+'.inputTranslate'+axis
        values = [v[i] for _, v in corrections]
        if max(values)-min(values) < 1e-8:
            c.setAttr(plug, values[0])
            continue
        curve = _floor_node('animCurveTL')
        for j, (time, v) in enumerate(corrections):
            if 0 < j < len(values)-1 and values[j-1] == values[j] == values[j+1]:
                continue
            c.setKeyframe(curve, t=time, v=v[i], itt='linear', ott='linear')
        c.connectAttr(curve+'.output', plug)
    c.connectAttr(compose+'.outputMatrix', node+'.offsetParentMatrix')
    if any(abs(h-floor) > .005 for h in _heights(leg, contacts).values()):
        raise ValueError('脚底位置核对失败：' + node)
    return len(contacts)


def apply(root, clip, ground=True, people_only=False):
    rig, plugs, relays, old, clip, changes, spine, replaced, fit = _prepare(root, clip, people_only)
    times = _times(clip['tracks'])
    floors = _ground(rig)
    contacts = {k:set(times).intersection(v) for k,v in clip['contact'].items() if k in floors}
    with _edit():
        created = {k:curves.build(row['curve']) for k,row in clip['tracks'].items() if 'curve' in row}
        for key,node in old.items():
            c.disconnectAttr(node+'.output',replaced[key])
        adapt.set_orders(root, changes)
        adapt.install(rig, clip, spine, plugs)
        for part in contacts:
            _clear_ground(rig['parts'][part])
        scope = motion_match.world_rig(rig, clip['tracks'])
        motion_wrist.clear(scope)
        aligned = _align(rig, relays, clip['reference'], clip.get('standardPose', False),
                         clip.get('shoulderBasisDeg'), fit)
        for key, row in clip['tracks'].items():
            plug = plugs[key]
            if key in created:
                c.connectAttr(created[key]+'.output', plug)
            elif key in old or c.getAttr(plug) != row['value']:
                c.setAttr(plug, row['value'])
        if old:
            c.delete(list(old.values()))
        motion_fit.install(rig, fit, adapt.deg(), clip['contact'] if ground and any(contacts.values()) else None)
        profile = clip.get(motion_fit.FIELD,{})
        pins = motion_support.verified(rig,clip['tracks'],times,profile)
        anchors = profile.get('worldIK')
        wrists = motion_wrist.match(rig, clip['tracks'], plugs, times, anchors, pins)
        if ground and 'body' in scope['parts'] and motion_support.settle(rig,pins,times,floors,anchors):
            motion_wrist.clear(scope,body=False)
            wrists = motion_wrist.match(rig, clip['tracks'], plugs, times, anchors, pins)
        fitted_legs = bool(fit.get('bias') or any(k.startswith('leg_') for k in fit['scales']))
        planted = sum(_plant(rig['parts'][k], floors[k], times, v, fitted_legs)
                      for k,v in contacts.items()) if ground else 0
        for key, node in created.items():
            if _source(plugs[key]) != node:
                raise ValueError('曲线连接未生效：' + key)
            curves.verify(node, clip['tracks'][key]['curve'])
    # Legacy clips no longer carry trustworthy colors. Let the existing
    # wrist/foot display callback derive them from the imported modes.
    if 'tickEncoding' not in clip:
        from maya_agent.rigs import wrist_key_colors
        if wrist_key_colors._roots:
            wrist_key_colors._request()
    return dict(curves=len(created), replaced=len(old), aligned=aligned, planted=planted, wrists=wrists,
                ratios=fit['ratios'], fingers=fit['fingers'], handPins=pins,
                skipped=fit['skipped'], description=describe(clip))
