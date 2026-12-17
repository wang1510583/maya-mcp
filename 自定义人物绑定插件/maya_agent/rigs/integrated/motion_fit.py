"""Morphology of the source controls, independent of their animated values."""
import hashlib
import json
import math
import os

import maya.cmds as c
import maya.api.OpenMaya as om

from maya_agent.rigs import scene_data
from . import motion_hands

TAG = 'rigMotionProportions'
FIELD = 'sourceProportions'
TRANSLATIONS = ('translateX', 'translateY', 'translateZ')


def read_companion(path, raw, clip):
    """Pre-profile archives stay byte-for-byte intact, matched by their entire SHA."""
    if FIELD in clip:
        return
    key = hashlib.sha256(raw).hexdigest()
    directory = os.path.dirname(os.path.abspath(path))
    for folder in (directory, os.path.join(c.internalVar(userAppDir=True),'RigMotions')):
        meta = os.path.join(folder, '.rigprofiles', key+'.json')
        if os.path.isfile(meta):
            with open(meta,encoding='utf8') as f:
                record = json.load(f)
            if record.get('sha256') != key or FIELD not in record:
                raise ValueError('动作配套的比例信息不匹配。')
            clip[FIELD] = record[FIELD]
            return


def existing(root):
    path = root+'.'+TAG
    return json.loads(c.getAttr(path)) if c.objExists(path) and c.getAttr(path) else {}


def measure(rig, relays):
    limbs, hands = {}, {}
    for name, part in rig['parts'].items():
        if name in ('hand_L','hand_R'):
            hand = motion_hands.profile(part)
            if hand:
                hands[name] = hand
        if name not in ('leg_L','leg_R','arm_L','arm_R') or not part.get('lengths'):
            continue
        row = dict(lengths=list(part['lengths'][:2]))
        if name.startswith('leg_'):
            # The solver hip's local origin and the neutral ankle are in
            # character space. Never use the animated hip locator in world space.
            ankle = (part.get('pivot_placement') or {}).get('bind_ankle')
            hip = part.get('controls',{}).get('hip')
            if hip and ankle and len(ankle)==16:
                drop = c.getAttr(hip+'.matrix')[13]-ankle[13]
                if .5*sum(row['lengths']) < drop <= 1.001*sum(row['lengths']):
                    row['drop'] = drop
        pole = relays.get(name+'/pole_locator')
        if pole:
            data = scene_data.read(pole+'.zeroChannelData')
            row['pole'] = [data['offsets'][a]-data.get('motionDelta',{}).get(a,0.)
                           for a in TRANSLATIONS]
        limbs[name] = row
    return dict(version=1,limbs=limbs,hands=hands)


def _rename(rows, mapping):
    result = {}
    for key, row in rows.items():
        name, sep, attr = key.partition('.')
        new = mapping.get(name,name)+sep+attr
        if new in result:
            raise ValueError('手指通道重复：'+new)
        result[new] = row
    return result


def exported(rig, relays, plugs, orders, reference):
    state = existing(rig['root'])
    if FIELD not in state:
        return measure(rig,relays)
    inverse = {v:k for k,v in state.get('map',{}).items()}
    for block in (plugs,orders,reference):
        original = _rename(block,inverse)
        block.clear()
        block.update(original)
    for k,v in state.get('translations',{}).items():
        if k in reference:
            reference[k] = v
    return state[FIELD]


def _signature(tracks):
    data = json.dumps(tracks, sort_keys=True, allow_nan=False, separators=(',',':'))
    return hashlib.sha256(data.encode('utf8')).hexdigest()


def contacts(root, tracks):
    # A fitted sole can be close enough to the ground to be misclassified as
    # a new contact on every round trip. Reuse only while no channel changed.
    state = existing(root)
    if 'contacts' in state and state.get('signature') == _signature(tracks):
        return state['contacts']
    return None


def _numbers(values,count):
    return (isinstance(values,list) and len(values)==count and
            all(type(v) in (int,float) and math.isfinite(v) and abs(v)<1.e8 for v in values))


def _ratios(src, dst):
    ratios = {}
    for part,row in dst['limbs'].items():
        if part not in src['limbs']:
            continue
        source = src['limbs'][part]
        lengths = source.get('lengths') if isinstance(source,dict) else None
        if not _numbers(lengths,2) or min(lengths)<1.e-6:
            raise ValueError('动作中的肢体长度无效：'+part)
        ratio = sum(row['lengths'])/sum(lengths)
        if not math.isfinite(ratio) or ratio<=0:
            raise ValueError('角色的肢体长度无效：'+part)
        ratios[part] = 1. if abs(ratio-1.)<1.e-6 else ratio
    return ratios


def _hip_adjustment(rig, source, dst, legs, scale):
    # Account for sole thickness and bind-stance height. Even a few millimetres
    # of extra hip-to-ankle distance can flatten a softly bent knee.
    shifts = []
    for key in legs:
        s, d = source['limbs'][key], dst['limbs'][key]
        if 'drop' not in s or 'drop' not in d:
            continue
        if not _numbers([s['drop']],1) or not 0 < s['drop'] <= 1.001*sum(s['lengths']):
            raise ValueError('动作中的髋踝高度无效：'+key)
        shifts.append(scale*s['drop']-d['drop'])
    body = rig['parts'].get('body',{}).get('controls',{}).get('hips')
    if not shifts or not body:
        return {}
    dy = sum(shifts)/len(shifts)
    if abs(dy)<1.e-5:
        return {}
    # The body rig may have X, Y or Z up in controller space.
    parent = om.MMatrix(c.getAttr(body+'.parentMatrix[0]'))
    if rig.get('master_control'):
        parent *= om.MMatrix(c.getAttr(rig['master_control']+'.worldInverseMatrix[0]'))
    axis = om.MVector(0.,dy,0.)*parent.inverse()
    return dict(zip(TRANSLATIONS,axis))


def prepare(rig, clip, relays):
    old = existing(rig['root'])
    source = clip.get(FIELD)
    empty = dict(old=old, new={}, scales={}, poles={}, ratios={}, fingers=False, legacy=True)
    if source is None:
        return clip, empty
    if (not isinstance(source,dict) or source.get('version')!=1 or
            not isinstance(source.get('limbs'),dict) or not isinstance(source.get('hands'),dict) or
            not isinstance(source.get('worldIK',{}),dict)):
        raise ValueError('动作中的角色比例信息无效。')
    dst = measure(rig,relays)
    ratios = _ratios(source,dst)
    # The hips, both feet and knees travel together. For asymmetrical actors
    # a common translation scale prevents the root and feet drifting apart.
    legs = [k for k in ratios if k.startswith('leg_')]
    scale = (sum(sum(dst['limbs'][k]['lengths']) for k in legs) /
             sum(sum(source['limbs'][k]['lengths']) for k in legs)) if legs else 1.
    scales, poles = {}, {}
    for key in relays:
        part,_,role = key.partition('/')
        if key in ('body/hips','body/chest') or (part in legs and role in ('foot','knee')):
            if abs(scale-1.)>1.e-6:
                scales[key] = scale
        if part.startswith('arm_') and part in ratios and role in ('end_fk','end_locator','pole_locator'):
            ratio = ratios[part]
            if abs(ratio-1.)>1.e-6:
                scales[key] = ratio
            # FK pole translations are in the lower arm frame. Scale the
            # entire signed vector, not a delta relative to the other rig.
            if role=='pole_locator' and 'pole' in source['limbs'][part]:
                pole = source['limbs'][part]['pole']
                if not _numbers(pole,3):
                    raise ValueError('动作中的肘部参考位置无效。')
                if any(abs(a-b)>1.e-6 for a,b in zip(pole,dst['limbs'][part]['pole'])) or ratio!=1.:
                    poles[key] = dict(zip(TRANSLATIONS, [v*ratio for v in pole]))
    mapping, hands = {}, {}
    for key,target in dst['hands'].items():
        if key not in source['hands'] or not any(n.startswith(key+'/') for n in clip['orders']):
            continue
        convert, adjust = motion_hands.plan(key,source['hands'][key],target)
        mapping.update({k:v for k,v in convert.items() if k!=v})
        hands.update(adjust)
    original_tracks = clip['tracks']
    if mapping:
        clip = dict(clip, **{k:_rename(clip[k],mapping) for k in ('tracks','orders','reference')})
    new = {}
    bias = _hip_adjustment(rig,source,dst,legs,scale) if clip.get('standardPose') else {}
    if mapping or hands or scales or poles or bias or source.get('handPins'):
        fitted = set(scales) | set(poles)
        keep = {name:value for name,value in clip['reference'].items()
                if name.endswith(TRANSLATIONS) and name.partition('.')[0] in fitted}
        new = {FIELD:source,'map':mapping,'hands':hands,'translations':keep}
    return clip,dict(old=old,new=new,scales=scales,poles=poles,bias=bias,ratios=ratios,
                     fingers=bool(mapping or hands),original=original_tracks)


def install(rig, plan, unit, source_contacts=None):
    old, new = plan['old'], plan['new']
    if source_contacts and 'original' in plan:
        new = dict(new,signature=_signature(plan['original']),contacts=source_contacts)
    if not old and not new:
        return
    keep = plan.get('keep_controls', set())
    hands = {k:v for k,v in new.get('hands',{}).items() if k not in keep}
    hands.update({k:v for k,v in old.get('hands',{}).items() if k in keep})
    if hands or 'hands' in new:
        new = dict(new, hands=hands)
    motion_hands.install(rig,old.get('hands',{}),hands,unit,keep)
    path = rig['root']+'.'+TAG
    if not c.objExists(path):
        c.addAttr(rig['root'],ln=TAG,dt='string',hidden=True)
    c.setAttr(path,json.dumps(new,allow_nan=False,separators=(',',':')) if new else '',type='string')


def notes(plan):
    messages = []
    if plan.get('legacy'):
        messages.append('此旧动作没有源角色比例和指链信息。建议从源角色重新导出，启用自动步幅和手指适配。')
    if plan['scales']:
        labels = dict(arm_L='左臂',arm_R='右臂',leg_L='左腿',leg_R='右腿')
        messages.append('按肢段比例调整步幅和极向量  '+'  '.join(
            labels[k]+' {:.1%}'.format(v) for k,v in sorted(plan['ratios'].items()) if v!=1.))
    if plan['fingers']:
        messages.append('按指链和掌面方向匹配手指，保留原始曲线')
    return messages
