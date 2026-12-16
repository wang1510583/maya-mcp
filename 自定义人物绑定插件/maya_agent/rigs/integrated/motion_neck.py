"""Keep both original neck curves when the receiving rig has one neck control."""
import math

import maya.cmds as c
import maya.api.OpenMaya as om

LOWER, UPPER = 'head/neck1', 'head/neck2'
SPAN = 'neckSpanCm'


def _swap(mapping):
    """The single visible neck drives the upper joint. The lower one is auxiliary."""
    out = {}
    for key, value in mapping.items():
        name, sep, attr = key.partition('.')
        name = {LOWER: UPPER, UPPER: LOWER}.get(name, name)
        out[name+sep+attr] = value
    return out


def export(rig, state, plugs, orders, reference):
    if SPAN in state:
        for mapping in (plugs, orders, reference):
            restored = _swap(mapping)
            mapping.clear()
            mapping.update(restored)
        return state[SPAN]
    if UPPER not in orders or 'head/neck3' in orders:
        return None
    head = rig['parts']['head']
    # The inter-segment offset is local to the first control. A keyed frame
    # (or a moved master) cannot change its value. Maya API matrices use cm.
    group = head['neck_groups'][1]
    constraints = c.listConnections(group+'.translateX', s=True, d=False, type='pointConstraint') or []
    if len(constraints) != 1:
        return None
    targets = c.pointConstraint(constraints[0], q=True, targetList=True)
    if len(targets) != 1 or c.listRelatives(targets[0], parent=True, fullPath=True) != c.ls(
            head['controls']['neck1'], long=True):
        return None
    sel = om.MSelectionList()
    sel.add(targets[0])
    return list(om.MFnTransform(sel.getDagPath(0)).transformation().asMatrix())[12:15]


def prepare(clip, orders, channels):
    if UPPER not in clip['orders'] or UPPER in orders or LOWER not in orders or SPAN not in clip:
        return clip, None
    span = clip[SPAN]
    if (not isinstance(span, list) or len(span) != 3 or
            not all(type(x) in (int, float) and math.isfinite(x) for x in span)):
        raise ValueError('动作文件中的颈部间距无效。')
    for name in (LOWER, UPPER):
        attrs = {k.split('.',1)[1]:v['type'] for k,v in clip['tracks'].items()
                 if k.startswith(name+'.')}
        if name not in clip['orders'] or attrs != channels:
            raise ValueError('双节颈部需要完整的位移、旋转和缩放通道：'+name)
    # Neither the loaded file nor its curve rows are changed by a preview.
    converted = dict(clip, **{key:_swap(clip[key]) for key in ('orders','tracks','reference')})
    orders[UPPER] = converted['orders'][UPPER]
    return converted, span


def install(head, clip, span, state, make, distance=1.):
    node = head['controls']['neck1']
    dst = node+'.offsetParentMatrix'
    if (not c.getAttr(dst, settable=True) or c.connectionInfo(dst, sfd=True) or
            not om.MMatrix(c.getAttr(dst)).isEquivalent(om.MMatrix(), 1e-9)):
        raise ValueError('颈部已有自定义偏移矩阵：'+node)
    group = head['neck_groups'][0]
    lower = make('transform', 'lowerNeck_')
    c.setAttr(lower+'.visibility', False)
    c.setAttr(lower+'.rotateOrder', clip['orders'][UPPER])
    state[SPAN] = span
    state['helpers'][UPPER] = lower
    state['channels'].extend(k for k in clip['tracks'] if k.startswith(UPPER+'.'))
    state['reference'].update({k:v for k,v in clip['reference'].items() if k.startswith(UPPER+'.')})

    def multiply(*matrices):
        result = make('multMatrix','neckProduct')
        for index, source in enumerate(matrices):
            c.connectAttr(source, result+'.matrixIn[%d]'%index)
        return result+'.matrixSum'

    def direction(matrix, point):
        result = make('pointMatrixMult','neckVector')
        c.setAttr(result+'.inPoint', *[v/distance for v in span])
        c.setAttr(result+'.vectorMultiply', not point)
        c.connectAttr(matrix, result+'.inMatrix')
        return result+'.output'

    def blend(weight):
        # Match head_neck.build, including its shortest-path interpolation.
        # Never read head.worldMatrix: head translation follows this chain.
        orient = make('orientConstraint','neckOrientation')
        c.setAttr(orient+'.interpType', 2)
        c.connectAttr(group+'.parentInverseMatrix[0]', orient+'.constraintParentInverseMatrix')
        for i, target in enumerate((head['chest_orientation'], head['controls']['head'])):
            plug = orient+'.target[%d].target'%i
            c.setAttr(plug+'Weight', weight if i else 1.-weight)
            c.connectAttr(target+'.rotate', plug+'Rotate')
            c.connectAttr(target+'.rotateOrder', plug+'RotateOrder')
            c.connectAttr(target+'.parentMatrix[0]', plug+'ParentMatrix')
        matrix = make('composeMatrix','neckFrame')
        c.connectAttr(orient+'.constraintRotate', matrix+'.inputRotate')
        return matrix

    # The single neck anchor already follows the chest. Replace only the
    # first segment's rest vector with its rotated/scaled/translated vector.
    first, last = blend(1./3.), blend(2./3.)
    moved = multiply(lower+'.matrix', first+'.outputMatrix')
    rest = multiply(head['chest_orientation']+'.worldMatrix[0]', group+'.parentInverseMatrix[0]')
    # Keep this subtraction in linear units. A unitless vector node creates
    # implicit unitConversion nodes in metre/mm scenes on every import.
    a, b = direction(moved,True), direction(rest,False)
    for axis in 'XYZ':
        delta = make('animBlendNodeAdditiveDL','neckShift')
        c.setAttr(delta+'.weightA',1.)
        c.setAttr(delta+'.weightB',-1.)
        c.connectAttr(a+axis,delta+'.inputA')
        c.connectAttr(b+axis,delta+'.inputB')
        c.connectAttr(delta+'.output',last+'.inputTranslate'+axis)
    inverse = make('pickMatrix','neckInverse')
    c.setAttr(inverse+'.useTranslate', False)
    c.connectAttr(group+'.inverseMatrix', inverse+'.inputMatrix')
    src = multiply(last+'.outputMatrix', inverse+'.outputMatrix')
    c.connectAttr(src, dst)
    state['outputs'][dst] = src
