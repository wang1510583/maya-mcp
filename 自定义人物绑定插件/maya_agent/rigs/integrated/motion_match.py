"""Match partial native motions by semantic role, never Maya node order."""
from . import motion_fit, motion_hands, motion_neck

BLOCKS = ('orders', 'tracks', 'reference')


def _owner(key):
    return key.partition('.')[0]


def _drop(clip, names):
    for field in BLOCKS:
        clip[field] = {k:v for k,v in clip[field].items() if _owner(k) not in names}


def _hands(rig, clip, requested):
    profile = clip.get(motion_fit.FIELD)
    if not isinstance(profile, dict) or not isinstance(profile.get('hands'), dict):
        return
    profiles = dict(profile['hands'])
    clip[motion_fit.FIELD] = dict(profile, hands=profiles)
    for key in ('hand_L', 'hand_R'):
        src = profiles.get(key)
        roles = {n for n in requested if n.startswith(key+'/finger')}
        if not roles or key not in rig['parts']:
            profiles.pop(key, None)
            continue
        if src is None:
            continue
        dst = motion_hands.profile(rig['parts'][key])
        if not dst:
            profiles.pop(key, None)
            continue
        motion_hands._read(src)
        pairs = motion_hands.pairs(src, dst)
        mapping = {}
        rows = [list(row) for row in dst['fingers']]
        for i, j in pairs:
            count = min(len(src['fingers'][i]),len(rows[j]))
            for seg in range(count):
                old = motion_hands.role(key, i, seg)
                if old in roles:
                    mapping[old] = motion_hands.role(key, j, seg)
                    rows[j][seg] = src['fingers'][i][seg]
        total = sum(map(len, rows))
        if len(mapping) == len(roles) == total == sum(map(len, src['fingers'])):
            # Preserve the original, reversible numbering of complete hands.
            continue
        # A missing digit can occupy a name another digit needs. Drop it
        # before renaming. Keep a target-shaped reference for a later export.
        declared = {n for n in clip['orders'] if n.startswith(key+'/finger')}
        _drop(clip, (roles | declared) - mapping.keys())
        for field in BLOCKS:
            clip[field] = motion_fit._rename(clip[field],mapping)
        if mapping:
            profiles[key] = dict(dst, fingers=rows)
        else:
            profiles.pop(key, None)


def select(rig, clip):
    """Restrict discovery to relevant channels before Maya validates drivers."""
    clip = dict(clip)
    _hands(rig, clip, {_owner(k) for k in clip['tracks']})
    names = {_owner(k) for k in clip['tracks']}
    # An order alone does not carry any movement. In particular it must
    # not cause an old spine/neck helper to be removed.
    clip['orders'] = {k:v for k,v in clip['orders'].items() if k in names}
    generic = [row for row in rig.get('generic_objects', [])
               if 'generic/'+str(row['number']) in names or 'mode/generic_'+str(row['number']) in names]
    rig = dict(rig, generic_objects=generic)
    if 'chest' not in rig['parts'].get('body', {}).get('controls', {}):
        _drop(clip, {n for n in names if n.startswith('body/spine')})
    if motion_neck.SPAN in clip:
        for name in (motion_neck.LOWER, motion_neck.UPPER):
            if (name not in clip['orders'] or
                    not all(name+'.'+attr+axis in clip['tracks']
                            for attr in ('translate','rotate','scale') for axis in 'XYZ')):
                clip.pop(motion_neck.SPAN)
                break
    return rig, clip


def finish(rig, clip, fit, original, relays, extra, times):
    tracks = clip['tracks']
    owners = {_owner(k) for k in tracks}
    clip['orders'] = {k:v for k,v in clip['orders'].items() if k in owners}
    clip['reference'] = {k:v for k,v in clip['reference'].items()
                         if k in tracks and (k.startswith('ik/') or _owner(k) in relays or _owner(k) in extra)}
    clip['contact'] = {k:v for k,v in clip['contact'].items()
                       if k in rig['parts'] and k+'/foot' in owners}
    fit['matched'] = set(tracks)
    fit['skipped'] = len(original)-len(tracks)
    fit['keep_controls'] = {hand+'/'+role for hand in ('hand_L','hand_R')
                            for role in rig['parts'].get(hand,{}).get('controls',{})
                            if hand+'/'+role not in owners}
    fit['keep_controls'].update(set(fit['old'].get('hands',{}))-owners)
    if motion_fit.FIELD in clip:
        profile = dict(clip[motion_fit.FIELD])
        lost = set(times(original)) - set(times(tracks))
        for field, count in [('worldIK',1), ('handPins',2)]:
            if field not in profile or not isinstance(profile[field], dict):
                continue
            filtered = {}
            for side, rows in profile[field].items():
                if side in ('L','R') and ('mode/wrist_'+side not in tracks or
                                             'ik/wrist_'+side+'/wrist' not in owners):
                    continue
                if lost and isinstance(rows,list):
                    rows = [row for row in rows if not isinstance(row,list)
                            or not any(isinstance(t,(float,int)) and t in lost for t in row[:count])]
                filtered[side] = rows
            profile[field] = filtered
        clip[motion_fit.FIELD] = profile
        if motion_fit.FIELD in fit['new']:
            fit['new'][motion_fit.FIELD] = profile
        if 'original' in fit and len(fit['original']) != len(tracks):
            inverse = {v:k for k,v in fit['new'].get('map',{}).items()}
            fit['original'] = motion_fit._rename(tracks, inverse)
    messages = []
    for hand, label in (('hand_L', '左手'), ('hand_R', '右手')):
        prefix = hand+'/finger'
        src = len({_owner(k) for k in original if k.startswith(prefix)})
        count = sum(k.startswith(prefix) for k in owners)
        kept = sum(k.startswith(prefix) for k in fit['keep_controls'])
        if src != count or kept:
            messages.append('{}匹配 {} 节，跳过源动作 {} 节，保留目标 {} 节。'.format(label,count,src-count,kept))
    fit['messages'] = messages
    if not times(tracks):
        raise ValueError('没有可匹配的动画关键帧，未修改目标角色。')


def world_rig(rig, tracks):
    """Restrict owned wrist and hips corrections to the incoming controls."""
    owners = {_owner(k) for k in tracks}
    parts = {}
    for side in ('L','R'):
        name = 'arm_'+side
        if name in rig['parts'] and 'ik/wrist_'+side+'/wrist' in owners:
            parts[name] = rig['parts'][name]
    if 'body/hips' in owners:
        parts['body'] = rig['parts']['body']
    return dict(rig, parts=parts)
