"""Maya batch regression. Call run(root, ml.capture(root, people_only=True))."""
from copy import deepcopy

import maya.cmds as c

from maya_agent.rigs.integrated import motion_hands, motion_library as ml


def _snapshot(plugs):
    result = {}
    for plug in plugs:
        curve = ml._source(plug)
        result[plug] = (curve, ml.curves.read(curve) if curve else c.getAttr(plug))
    return result


def _unchanged(snapshot):
    for plug, (curve, data) in snapshot.items():
        assert ml._source(plug) == curve, plug
        if curve:
            ml.curves.verify(curve, data)
        else:
            assert c.getAttr(plug) == data, plug


def run(root, clip):
    partial = deepcopy(clip)
    side = 'hand_L'
    hand = partial[ml.motion_fit.FIELD]['hands'][side]
    assert [len(row) for row in hand['fingers']] == [3] * 5
    rig = ml.motion_rig(root, people_only=True)
    plugs, _, _ = ml._channels(rig)
    target = motion_hands.profile(rig['parts'][side])
    mapping, _ = motion_hands.plan(side, hand, target)

    # Creation order may differ from anatomical order on either rig.
    missing = [motion_hands.role(side, 4, i) for i in range(3)]
    missing.append(motion_hands.role(side, 3, 2))
    common = motion_hands.role(side, 3, 1)
    kept = [plugs[mapping[owner] + '.rotateX'] for owner in missing]
    matched = plugs[mapping[common] + '.rotateX']
    hand['labels'] = [hand['order'].index(i) for i in range(4)]
    hand['order'] = list(range(4))
    hand['fingers'].pop()
    hand['fingers'][3].pop()
    for field in ('tracks', 'orders', 'reference'):
        partial[field] = {k: v for k, v in partial[field].items()
                          if k.partition('.')[0] not in missing}

    original = _snapshot(kept + [matched])
    # Give even previously static controls distinct animation to protect.
    with ml._edit():
        for i, plug in enumerate(kept + [matched]):
            c.setKeyframe(plug, time=(1,), value=7.0 + i)
            c.setKeyframe(plug, time=(9,), value=-13.0 - i)
    try:
        before = _snapshot(kept + [matched])
        expected = deepcopy(before[kept[0]][1])
        row = dict(type='doubleAngle', curve=expected)
        matched_key = common + '.rotateX'
        partial['tracks'][matched_key] = deepcopy(row)
        extra = 'missing/test'
        extra_key = extra + '.rotateX'
        partial['orders'][extra] = 0
        partial['tracks'][extra_key] = deepcopy(row)
        partial['reference'][extra_key] = 0.0

        # A shared static channel must not clear its keys if the only curve
        # belongs to an unknown controller.
        empty = dict(partial, contact={}, reference={}, standardPose=False,
                     orders={extra: 0, common: partial['orders'][common]},
                     tracks={extra_key: deepcopy(row),
                             matched_key: dict(type='doubleAngle', value=0.0)})
        for field in (ml.motion_fit.FIELD, ml.adapt.motion_neck.SPAN, 'shoulderBasisDeg'):
            empty.pop(field, None)
        for operation in (ml.preview, ml.apply):
            try:
                operation(root, empty, people_only=True)
            except ValueError as error:
                assert '关键帧' in str(error), error
            else:
                if operation is ml.apply:
                    c.undo()
                raise AssertionError(operation.__name__ + ' accepted unmatched animation')
            _unchanged(before)

        count, notes = ml.preview(root, partial, people_only=True)
        _unchanged(before)
        result = ml.apply(root, partial, people_only=True)
        try:
            assert result['skipped'] >= 1 and result['replaced'] == count, result
            _unchanged({plug: before[plug] for plug in kept})
            ml.curves.verify(ml._source(matched), expected)
        finally:
            c.undo()
        _unchanged(before)
    finally:
        c.undo()
    _unchanged(original)
    return dict(skipped=result['skipped'], curves=result['curves'], preserved=len(kept),
                no_match_rejected=True, undo=True, notes=notes)
