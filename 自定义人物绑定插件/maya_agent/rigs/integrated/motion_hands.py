"""Map finger animation in the palm frame. No key or tangent conversions."""
import math
import re

import maya.cmds as c
import maya.api.OpenMaya as om


def role(hand, finger, segment):
    return '%s/finger%02d_%02d' % (hand, finger+1, segment+1)


def _digit(node):
    # Names are used only to recognise a digit, never to look up a target.
    leaf = node.rsplit('|', 1)[-1].rsplit(':', 1)[-1].lower().replace('fbxasc032', ' ')
    for index, tokens in enumerate((('thumb','拇指'), ('index','forefinger','食指'),
                                    ('middle','中指'), ('ring','无名指'), ('pinky','pinkie','little','小指'))):
        if any(token in leaf for token in tokens):
            return index
    match = re.search(r'\bfinger([0-4])$', leaf) if 'bip' in leaf else None
    return int(match.group(1)) if match else None


def _origin(matrix):
    return om.MVector(list(matrix)[12:15])


def _rotation(matrix):
    return om.MTransformationMatrix(matrix).rotation(asQuaternion=True).asMatrix()


def _order(rows, labels):
    """Prefer a full set of identities, then sort knuckles from the thumb."""
    count = len(rows)
    if count != 5:
        return list(range(count))
    if set(labels) == set(range(5)):
        return [labels.index(i) for i in range(5)]
    points = [_origin(row[0]) for row in rows]
    if max(p.length() for p in points) < 1.e-6:
        return list(range(count))
    thumb = labels.index(0) if 0 in labels else min(range(count), key=lambda i: points[i].length())
    others = [i for i in range(count) if i != thumb]
    a,b = max(((i,j) for i in others for j in others if j > i),
              key=lambda pair: (points[pair[0]]-points[pair[1]]).length())
    width = points[b]-points[a]
    if width.length() < 1.e-6:
        return list(range(count))
    if (points[thumb]-(points[a]+points[b])*.5)*width > 0:
        width *= -1.
    order = [thumb] + sorted(others, key=lambda i: points[i]*width)
    if all(d is None or order[d] == i for i,d in enumerate(labels)):
        return order
    # Respect any unambiguous manually named fingers even on nonstandard palms.
    if len({d for d in labels if d is not None}) == sum(d is not None for d in labels):
        free = iter(i for i in order if labels[i] is None)
        return [labels.index(d) if d in labels else next(free) for d in range(count)]
    return order


def profile(hand):
    chains = hand.get('chains') or []
    targets = hand.get('original_target_mapping') or hand.get('target_mapping') or []
    if not chains or not hand.get('native_zero'):
        return None
    rows, labels = [], []
    for index, chain in enumerate(chains):
        row = []
        for segment in range(len(chain)):
            key = role('',index,segment)[1:]
            ctrl = hand['controls'].get(key)
            if not ctrl or not c.objExists(ctrl):
                return None
            parent = (c.listRelatives(ctrl, parent=True, fullPath=True) or [None])[0]
            if not parent or not c.objExists(parent+'.offsetParentMatrix'):
                return None
            # Neutral parent offsets are constant, including on a keyed fist.
            row.append(list(c.getAttr(parent+'.offsetParentMatrix')))
        if not row:
            return None
        labels.append(_digit(targets[chain[0]]['target']) if chain[0] < len(targets) else None)
        rows.append(row)
    result = dict(order=_order(rows,labels), fingers=rows)
    if len(rows) != 5:
        result['labels'] = labels
    return result


def anatomical_indices(data):
    """Map an anatomical digit (thumb=0) to the actual creation index."""
    if not data:
        return {}
    order = data['order']
    if len(order) == 5:
        return dict(enumerate(order))
    labels = data.get('labels')
    if labels is None:
        return {}
    if (not isinstance(labels,list) or len(labels)!=len(order)
            or any(i is not None and (type(i) is not int or not 0<=i<5) for i in labels)):
        raise ValueError('手指名称对应信息无效。')
    return {d:i for i,d in enumerate(labels) if d is not None and labels.count(d)==1}


def pairs(source, target):
    a, b = anatomical_indices(source), anatomical_indices(target)
    if len(source['order']) == len(target['order']) and (not a or not b):
        # Older equal-sized custom hands stored creation order only.
        return list(zip(source['order'],target['order']))
    return [(a[d],b[d]) for d in sorted(a.keys() & b.keys())]


def _read(data):
    if not isinstance(data,dict):
        raise ValueError('缺少手掌参考信息。')
    order, fingers = data.get('order'), data.get('fingers')
    if (not isinstance(fingers,list) or not isinstance(order,list) or not fingers or
            any(type(i) is not int for i in order) or sorted(order) != list(range(len(fingers)))):
        raise ValueError('手指对应顺序无效。')
    rows = []
    for row in fingers:
        if not isinstance(row,list) or not row:
            raise ValueError('手指分段数据无效。')
        joints = []
        for raw in row:
            if (not isinstance(raw,list) or len(raw)!=16 or
                    any(type(v) not in (int,float) or not math.isfinite(v) or abs(v)>1.e8 for v in raw)):
                raise ValueError('指节参考矩阵无效。')
            local = om.MMatrix(raw)
            if local.det3x3() < 1.e-9:
                raise ValueError('指节参考朝向不可用。')
            joints.append(local)
        rows.append(joints)
    return [rows[i] for i in order]


def _palm(rows):
    if len(rows) < 3:
        return om.MMatrix()
    knuckles = [_origin(row[0]) for row in rows[1:]]
    forward = sum(knuckles, om.MVector()).normal()
    lateral = knuckles[0]-knuckles[-1]
    normal = (forward ^ lateral).normal()
    if min(normal.length(),forward.length()) < 1.e-6:
        return om.MMatrix()
    lateral = normal ^ forward
    return om.MMatrix([*forward,0, *lateral,0, *normal,0, 0,0,0,1])


def _axes(rows, index):
    # The next joint defines a bone's true forward axis, including rigs whose
    # fingers point down negative X or Y. Use the last known axis at a leaf.
    i = min(index+1,len(rows)-1)
    return _origin(rows[i]).normal() if i else om.MVector()


def plan(key, source, target):
    src, dst = _read(source), _read(target)
    mapping, adjustments = {}, {}
    matches = pairs(source, target)
    # Compare the same knuckles even on hands with missing or reordered fingers.
    rows = [(src[source['order'].index(i)], dst[target['order'].index(j)]) for i,j in matches]
    wrist = _palm([a for a,b in rows]).inverse()*_palm([b for a,b in rows])
    for (source_id,target_id),(s,d) in zip(matches,rows):
        s_abs = d_abs = om.MMatrix()
        parent = wrist
        for i,(sl,dl) in enumerate(zip(s,d)):
            start = role(key,source_id,i)
            end = role(key,target_id,i)
            mapping[start] = end
            s_abs, d_abs = _rotation(sl)*s_abs, _rotation(dl)*d_abs
            # In Maya row-vector order, the desired local rotation is
            # basis_i * original_curve * source_rest_i * inverse(basis_parent).
            # Keep the target translations, hence the target phalanx lengths.
            basis = d_abs*wrist.inverse()*s_abs.inverse()
            a,b = _axes(d,i),_axes(s,i)
            if min(a.length(),b.length()) > 1.e-6:
                basis = basis*(a*basis).rotateTo(b).asMatrix()
            after = _rotation(sl)*parent*_rotation(dl).inverse()
            parent = basis.inverse()
            if not (basis.isEquivalent(om.MMatrix(),1.e-7) and after.isEquivalent(om.MMatrix(),1.e-7)):
                angles = om.MTransformationMatrix(basis).rotation()
                adjustments[end] = [[math.degrees(v) for v in angles], list(after)]
    return mapping, adjustments


def neutral(rig, offsets):
    """Cancel our static basis on A-pose restore without changing the rig."""
    values = {}
    for key,(axis,after) in offsets.items():
        hand, name = key.split('/')
        ctrl = rig['parts'][hand]['controls'][name]
        basis = om.MEulerRotation(*[math.radians(a) for a in axis]).asMatrix()
        rot = om.MTransformationMatrix(basis.inverse()*om.MMatrix(after).inverse()).rotation()
        rot.reorderIt(c.getAttr(ctrl+'.rotateOrder'))
        for attr,angle in zip('XYZ',rot):
            values[key+'.rotate'+attr] = math.degrees(angle)
    return values


def _rotation_input(part, node, needed):
    """Keep the native finger constraint in sync with the control's full rotation.

    A parentConstraint reads rotate and parentMatrix, skipping rotateAxis on
    the target itself. Children already inherit that axis, so joint positions
    alone can look correct while the skin twists. Use the *local* matrix here:
    the constraint already applies offsetParentMatrix through parentMatrix.
    """
    rows = [m for m in part['target_mapping'] if m['driver'] == node]
    if len(rows) != 1:
        raise ValueError('无法定位本角色的手指约束：'+node)
    row = rows[0]
    # Constraint short names can repeat under the output nodes of other rigs.
    output = row['target']
    constraint = c.connectionInfo(output+'.rotateX', sfd=True).partition('.')[0]
    slot = constraint+'.target[0].'
    dest = slot+'targetRotate'
    if (not constraint or constraint.rsplit('|', 1)[-1] != row['constraint'].rsplit('|', 1)[-1] or
            c.nodeType(constraint) != 'parentConstraint' or
            c.getAttr(constraint+'.target', multiIndices=True) != [0] or
            not c.isConnected(node+'.parentMatrix[0]', slot+'targetParentMatrix') or
            not c.isConnected(node+'.rotateOrder', slot+'targetRotateOrder') or
            not all(c.isConnected(constraint+'.constraintRotate'+a, output+'.rotate'+a)
                    for a in 'XYZ')):
        raise ValueError('手指约束的目标或连接已改变：'+node)
    direct = node+'.rotate'
    adapter = None
    if not c.isConnected(direct, dest):
        adapter = c.connectionInfo(dest, sfd=True).partition('.')[0]
        if (not adapter or c.nodeType(adapter) != 'decomposeMatrix' or
                not c.objExists(adapter+'.rigMotionFinger') or
                not c.getAttr(adapter+'.rigMotionFinger') or
                not c.isConnected(node+'.matrix', adapter+'.inputMatrix') or
                not c.isConnected(node+'.rotateOrder', adapter+'.inputRotateOrder') or
                not c.isConnected(adapter+'.outputRotate', dest) or
                len(c.listConnections(adapter, s=False, d=True, p=True) or []) != 1 or
                len(c.listConnections(adapter, s=True, d=False, p=True) or []) != 2):
            raise ValueError('手指约束已有其他驱动或补偿节点被改动：'+node)
    if bool(adapter) == needed:
        return
    if (any(c.lockNode(constraint, q=True, lock=True)) or
            any(c.getAttr(dest+a, lock=True) for a in ('','X','Y','Z')) or
            (adapter and (any(c.lockNode(adapter, q=True, lock=True)) or
                          c.referenceQuery(adapter, isNodeReferenced=True)))):
        raise ValueError('手指旋转连接已锁定或补偿节点属于引用：'+node)
    if needed:
        adapter = c.createNode('decomposeMatrix', name='motionFinger#', skipSelect=True)
        c.addAttr(adapter, ln='rigMotionFinger', at='bool', dv=True, hidden=True)
        c.connectAttr(node+'.matrix', adapter+'.inputMatrix')
        c.connectAttr(node+'.rotateOrder', adapter+'.inputRotateOrder')
        c.disconnectAttr(direct, dest)
        c.connectAttr(adapter+'.outputRotate', dest)
    else:
        c.disconnectAttr(adapter+'.outputRotate', dest)
        c.connectAttr(direct, dest)
        c.delete(adapter)


def install(rig, old, new, unit, keep=()):
    """Change only owned neutral offsets and finger inputs inside the import undo."""
    for key in sorted(set(old) | set(new)):
        if key in keep:
            continue
        hand, name = key.split('/')
        if hand not in ('hand_L','hand_R') or not re.fullmatch(r'finger\d+_\d+',name):
            raise ValueError('未识别的手指控制器：'+key)
        node = rig['parts'][hand]['controls'][name]
        opp = node+'.offsetParentMatrix'
        axis = node+'.rotateAxis'
        expected, base = old.get(key, ([0.,0.,0.],list(om.MMatrix())))
        current = [v*unit for v in c.getAttr(axis)[0]]
        if (any(c.lockNode(node,q=True,lock=True)) or
                any(c.connectionInfo(p,sfd=True) or not c.getAttr(p,settable=True)
                    for p in [opp,axis]+[axis+a for a in 'XYZ']) or
                any(abs(a-b)>1.e-6 for a,b in zip(current,expected)) or
                not om.MMatrix(c.getAttr(opp)).isEquivalent(om.MMatrix(base),1.e-7)):
            raise ValueError('指节有自定义轴向、矩阵或锁定，无法自动替换：'+node)
        values, matrix = new.get(key, ([0.,0.,0.],list(om.MMatrix())))
        needs_axis = any(abs(a)>1.e-8 for a in values)
        if needs_axis or any(abs(a)>1.e-8 for a in expected):
            _rotation_input(rig['parts'][hand], node, needs_axis)
        c.setAttr(axis, *[v/unit for v in values], type='double3')
        c.setAttr(opp, *matrix, type='matrix')
