"""Lossless time curves. No playback sampling, key reduction or Euler filtering."""
import math

import maya.cmds as c
import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma

TYPES = ('animCurveTA', 'animCurveTL', 'animCurveTU')
FN = oma.MFnAnimCurve
TANGENTS = {getattr(FN, 'kTangent' + kind) for kind in
            ('Fixed', 'Linear', 'Flat', 'Smooth', 'Step', 'Slow', 'Fast',
             'Clamped', 'Plateau', 'StepNext', 'Auto', 'AutoMix', 'AutoEase', 'AutoCustom')}
INFINITY = {FN.kConstant, FN.kLinear, FN.kCycle, FN.kCycleRelative, FN.kOscillate}


def _fn(node):
    sel = om.MSelectionList()
    sel.add(node)
    return FN(sel.getDependNode(0))


def read(node):
    fn = _fn(node)
    if c.getAttr(node+'.rotationInterpolation') != 1:
        raise ValueError('不支持联动欧拉或四元数插值：' + node)
    if c.connectionInfo(node+'.input', sfd=True) not in ('', 'time1.outTime'):
        raise ValueError('不支持自定义时间驱动：' + node)
    # MTime ticks, radians, cm and tangent vectors are in native Maya units.
    # Maya 2024 returns key TIMES for keyframe(q=True, tickDrawSpecial=True).
    # Read the actual flag by key index, including keys at frame zero.
    keys = [[fn.input(i).asUnits(om.MTime.k6000FPS), fn.value(i),
             fn.inTangentType(i), fn.outTangentType(i),
             *fn.getTangentXY(i, True), *fn.getTangentXY(i, False),
             fn.tangentsLocked(i), fn.weightsLocked(i), fn.isBreakdown(i),
             bool(c.getAttr(node+'.keyTickDrawSpecial[%d]' % i))]
            for i in range(fn.numKeys)]
    data = dict(kind=c.nodeType(node), weighted=fn.isWeighted, pre=fn.preInfinityType,
                post=fn.postInfinityType, keys=keys)
    validate(data)
    return data


def validate(data):
    if (data['kind'] not in TYPES or data['pre'] not in INFINITY or data['post'] not in INFINITY
            or type(data['weighted']) is not bool or not data['keys']):
        raise ValueError('无效的曲线设置')
    previous = -math.inf
    for key in data['keys']:
        if (len(key) != 12 or not all(type(x) in (float, int) and math.isfinite(x) for x in key[:8])
                or not all(type(x) is bool for x in key[8:]) or key[0] <= previous
                or any(type(t) is not int or t not in TANGENTS for t in key[2:4])):
            raise ValueError('无效的关键帧或不支持的切线类型：' + str(key))
        previous = key[0]


def verify(node, data):
    got = read(node)
    if (len(got['keys']) != len(data['keys']) or
            any(got[k] != data[k] for k in ('kind', 'weighted', 'pre', 'post'))):
        raise ValueError('曲线设置或关键帧数量不一致：' + node)
    for i, (a, b) in enumerate(zip(got['keys'], data['keys'])):
        if not all(math.isclose(x, y, abs_tol=1e-10, rel_tol=1e-11) for x, y in zip(a, b)):
            raise ValueError('关键帧或切线回读不一致：{} 第 {} 个键 {} / {}'.format(node, i+1, a, b))


def build(data):
    """Only ever populate a fresh node. Undo/redo owns its lifetime via createNode."""
    validate(data)
    node = c.createNode(data['kind'], name='rigMotion#', skipSelect=True)
    fn = _fn(node)
    fn.setIsWeighted(data['weighted'])
    fn.setPreInfinityType(data['pre'])
    fn.setPostInfinityType(data['post'])
    col = list(zip(*data['keys']))
    fn.addKeysWithTangents(
        om.MTimeArray([om.MTime(t, om.MTime.k6000FPS) for t in col[0]]),
        om.MDoubleArray(col[1]), tangentInTypeArray=om.MIntArray(col[2]),
        tangentOutTypeArray=om.MIntArray(col[3]),
        tangentInXArray=om.MDoubleArray(col[4]), tangentInYArray=om.MDoubleArray(col[5]),
        tangentOutXArray=om.MDoubleArray(col[6]), tangentOutYArray=om.MDoubleArray(col[7]),
        tangentsLockedArray=list(col[8]), weightsLockedArray=list(col[9]), convertUnits=False)
    # Supplying XY causes Maya to mark handles fixed. Restore automatic,
    # linear and stepped types without editing the authored fixed handles.
    for i, key in enumerate(data['keys']):
        if fn.inTangentType(i) != key[2]:
            fn.setInTangentType(i, key[2])
        if fn.outTangentType(i) != key[3]:
            fn.setOutTangentType(i, key[3])
        if key[10]:
            fn.setIsBreakdown(i, True)
        if key[11]:
            c.keyframe(node, e=True, index=(i, i), tickDrawSpecial=True)
    verify(node, data)
    return node
