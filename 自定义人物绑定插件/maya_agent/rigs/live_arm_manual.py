"""Live arm gestures using the original, freely editable manual-alignment rig.

The visible handle is an input surface, not an alternative two-bone IK solver.
Align once per gesture, then solve the requested world transform into the same
original input that an animator would manipulate after manual alignment.
"""
from maya_agent.rigs import scene_data
import math
import json


if '_alignment_fallbacks' not in globals():_alignment_fallbacks=[]
if '_refresh_holds' not in globals():_refresh_holds=set()


def _record_fallback(error,phase):
    """Record an expected, successful fallback without interrupting animation.

    The pose check has already restored the valid input. This is not a rejected
    gesture: edits, keying and undo continue normally. Keep diagnostic evidence
    without warning on a recovery that requires no action from the animator.
    """
    import maya.cmds as c
    _alignment_fallbacks.append(dict(root=error.root,error=error.error,phase=phase,frame=c.currentTime(q=True)))
    del _alignment_fallbacks[:-16]


def selected_roles(root):
    import maya.cmds as c
    from .zero_channels import surface
    if not c.objExists(root+'.liveAlignmentData'):
        from . import arm_ik,arm_ik_shared
        d=arm_ik._data(root)
        return ['end_fk'] if arm_ik_shared.active(root) and set(c.ls(sl=True,long=True) or []).intersection(c.ls(surface(d['fk_wrist']),long=True)) else []
    data=scene_data.read(root+'.liveAlignmentData')
    if data['kind']!='arm':return []
    selected=set(c.ls(sl=True,long=True,objectsOnly=True) or [])
    return [r for r in ('shoulder_fk','middle_fk','end_fk')
            if selected.intersection(c.ls(surface(data['controls'][r]),long=True) or [])]


def selected_role(root):
    roles=selected_roles(root)
    return roles[0] if len(roles)==1 else None


def begin_many(root,roles):
    """Share one alignment/snapshot per arm, in source parent-to-child order."""
    roles=[role for role in ('shoulder_fk','middle_fk','end_fk') if role in roles]
    if not roles:raise ValueError('No live arm controls selected')
    if len(roles)==1:return begin(root,roles[0])
    children=[]
    try:
        for role in roles:
            setup=children[0]['setup'] if children else None
            children.append(begin(root,role,_setup=setup))
        return dict(children=children,snapshot=children[0]['snapshot'],data=children[0]['data'],
                    mode=children[0]['mode'],role='multiple',finished=False,changed=False)
    except Exception:
        for child in reversed(children):finish(child,cancel=True)
        raise


def begin(root,role,_setup=None):
    import maya.cmds as c
    import maya.api.OpenMaya as om
    from .live_edit import prepare, _restore, _frame, PosePreservationError, TR
    from . import arm_ik_shared
    if arm_ik_shared.active(root,role):return arm_ik_shared.begin(root,_setup)
    data=scene_data.read(root+'.liveAlignmentData')
    if any(c.objExists(n+'.liveRotationData') for n in data['inputs'].values()):
        raise ValueError('此手臂还包含旧版隐藏旋转参考，请先迁移旧动画。')
    mode=c.contextInfo(c.currentCtx(),c=True)
    if _setup is not None:snapshot,aligned=_setup
    else:
        aligned=True
        try:snapshot=prepare(root,wrist_only=(role=='end_fk' and mode=='manipRotate'))
        except PosePreservationError as exc:
            # prepare has already restored the exact pre-alignment channels and
            # curves. Retain this pose and interpret the gesture as a world delta.
            snapshot=exc.snapshot;aligned=False;_record_fallback(exc,'begin')
    from . import zero_channels
    from .live_alignment import protected_inputs
    proxy=zero_channels.surface(data['controls'][role]);source=data['inputs'][role]
    entry=dict(data=data,role=role,mode=mode,snapshot=snapshot,proxy=proxy,source=source,
               edges=[],curve_edges=[],input_locks=set(),changed=False,finished=False)
    entry['setup']=(snapshot,aligned)
    entry['destinations']={e['source']:e['proxy'] for e in data['entries']}
    try:
        display=om.MMatrix(c.xform(proxy,q=True,ws=True,m=True))
        entry['input_basis']=om.MMatrix() if aligned else _frame(source)*display.inverse()
        # A multi-object rotation about a shared pivot also changes translation.
        entry['native_attrs']=TR
        protected=protected_inputs(data)
        for attr in TR:
            src=proxy+'.'+attr;dst=source+'.'+attr
            actual=c.connectionInfo(dst,sfd=True)
            expected=data['controls'][role]+'.'+attr
            protected_source=protected.get(expected)
            if protected_source and not c.isConnected(protected_source,expected):
                raise ValueError('手臂通道连接已被修改：'+expected)
            if not c.isConnected(expected,dst):
                if not c.getAttr(src,lock=True):raise ValueError('手臂通道连接已被修改：'+dst)
                continue
            isolate_input(entry,src,dst,actual,protected.get(dst)==expected)
            entry['destinations'][dst]=dst
        for attr in TR:
            plug=proxy+'.'+attr
            if c.getAttr(plug,lock=True):continue
            incoming=c.connectionInfo(plug,sourceFromDestination=True)
            if incoming:
                value=c.getAttr(plug);c.disconnectAttr(incoming,plug);c.setAttr(plug,value)
                entry['curve_edges'].append((incoming,plug))
        # Neutral local rotations make Maya's manipulator use the displayed
        # axes rather than the historical Euler values of the hidden input.
        local=neutral_local(proxy)
        local.setRotation(om.MEulerRotation());c.setAttr(proxy+'.rotate',0,0,0)
        entry['local']=local.asMatrix();entry['parent']=entry['local'].inverse()*display
        entry['display_edge']=c.connectionInfo(proxy+'.offsetParentMatrix',sourceFromDestination=True)
        dag_parent=c.listRelatives(proxy,parent=True,fullPath=True)
        parent_inverse=om.MMatrix(c.getAttr(dag_parent[0]+'.worldInverseMatrix[0]')) if dag_parent else om.MMatrix()
        entry['native_opm']=entry['parent']*parent_inverse
        entry['native_start']=[c.getAttr(proxy+'.'+a) for a in entry['native_attrs']]
        entry['last_native']=list(entry['native_start'])
        prepare_native_sample(entry,suspend=False)
        return entry
    except Exception:
        try:
            if entry.get('display_edge'):restore_display(entry)
            for incoming,plug in entry['curve_edges']:c.connectAttr(incoming,plug,force=True)
        finally:
            _restore_inputs(entry)
        _restore(snapshot)
        raise


def neutral_local(proxy):
    """Read authored TRS instead of the stale parallel-evaluation matrix cache.

    These display surfaces are plain transforms with zero pivots. The matrix
    output can lag inverseMatrix after an isolated drag; using that cache
    counts the previous translation twice on the next mouse press.
    """
    import maya.cmds as c
    import maya.api.OpenMaya as om
    local=om.MTransformationMatrix()
    local.setTranslation(om.MVector(c.getAttr(proxy+'.translate')[0]),om.MSpace.kTransform)
    local.setScale(c.getAttr(proxy+'.scale')[0],om.MSpace.kTransform)
    local.setShear(c.getAttr(proxy+'.shear')[0],om.MSpace.kTransform)
    return local


def prepare_native_sample(entry,suspend=True):
    """Give Maya a stable input parent while it converts mouse motion to TR.

    The solved display can drift away from the freely moved input elbow. Using
    that changing display parent inside Maya's next mouse sample feeds solver
    motion back into the gesture. Restore the output display before repaint.
    """
    import maya.cmds as c
    if 'children' in entry:
        try:
            for child in entry['children']:prepare_native_sample(child,suspend=suspend)
        except Exception:
            restore_display(entry)
            raise
        return
    if suspend and not entry.get('resume_refresh'):
        if not _refresh_holds:c.refresh(suspend=True)
        _refresh_holds.add(id(entry));entry['resume_refresh']=True
    plug=entry['proxy']+'.offsetParentMatrix';edge=entry['display_edge']
    try:
        if edge and c.isConnected(edge,plug):c.disconnectAttr(edge,plug)
        c.setAttr(plug,*list(entry['native_opm']),type='matrix')
    except Exception:
        restore_display(entry)
        raise


def restore_display(entry):
    import maya.cmds as c
    if 'children' in entry:
        for child in entry['children']:restore_display(child)
        return
    edge=entry['display_edge'];plug=entry['proxy']+'.offsetParentMatrix'
    try:
        if edge and not c.isConnected(edge,plug):c.connectAttr(edge,plug,force=True)
    finally:
        if entry.pop('resume_refresh',False):
            _refresh_holds.discard(id(entry))
            if not _refresh_holds:c.refresh(suspend=False);c.refresh(force=True)


def update(entry,force=False,_restore_display=True):
    import maya.cmds as c
    import maya.api.OpenMaya as om
    from .live_edit import _world
    if entry['finished']:return
    if 'children' in entry:
        try:
            for child in entry['children']:update(child,force=True,_restore_display=False)
            entry['changed']=any(child['changed'] for child in entry['children'])
        finally:restore_display(entry)
        return
    proxy=entry['proxy']
    native=[c.getAttr(proxy+'.'+a) for a in entry['native_attrs']]
    if not force and max(abs(a-b) for a,b in zip(native,entry['last_native']))<1e-10:
        if _restore_display:restore_display(entry)
        return
    entry['last_native']=native
    entry['changed']=max(abs(a-b) for a,b in zip(native,entry['native_start']))>1e-8
    if entry.get('foot_move'):
        from . import foot_translation
        try:foot_translation.update(entry,native)
        finally:
            if _restore_display:restore_display(entry)
        return
    local=om.MTransformationMatrix(entry['local'])
    local.setTranslation(om.MVector(*native[:3]),om.MSpace.kTransform)
    local.setRotation(om.MEulerRotation(*[math.radians(v) for v in native[3:]],c.getAttr(proxy+'.rotateOrder')))
    desired=entry['input_basis']*local.asMatrix()*entry['parent']
    try:
        body_rotation='body_rotation_translate' in entry
        _world(entry['source'],desired,entry['destinations'],solve_translation=not body_rotation)
        if entry.get('foot_rotation'):
            from . import foot_translation
            foot_translation.transfer_rotation(entry)
        if body_rotation:
            # Translate only by what Maya's rotate tool explicitly requested;
            # the body's own bending displacement is part of its output.
            delta=om.MVector(*[a-b for a,b in zip(native[:3],entry['native_start'][:3])])
            delta=delta*entry['parent']*entry['body_rotation_parent_inverse']
            for axis,base,value in zip('XYZ',entry['body_rotation_translate'],delta):
                plug=entry['source']+'.translate'+axis
                if not c.getAttr(plug,lock=True):c.setAttr(plug,base+value)
    finally:
        if _restore_display:restore_display(entry)


def isolate_input(entry,source,destination,driver,protected):
    """Temporarily give a native gesture a registered solver input."""
    import maya.cmds as c
    value=c.getAttr(destination)
    if protected:
        entry['input_locks'].add(destination)
        c.setAttr(destination,lock=False)
    c.disconnectAttr(driver,destination)
    entry.setdefault('input_edges',{})[destination]=driver
    entry['edges'].append((source,destination))
    c.setAttr(destination,value)


def _restore_inputs(entry):
    import maya.cmds as c
    try:
        for src,dst in entry['edges']:
            original=entry.get('input_edges',{}).get(dst,src)
            if not c.isConnected(original,dst):c.connectAttr(original,dst,force=True)
    finally:
        for dst in entry.get('input_locks',()):c.setAttr(dst,lock=True)


def _reconnect(entry,values):
    import maya.cmds as c
    from .zero_channels import editable
    if entry.get('shared_ik'):
        from .arm_ik_shared import reconnect
        reconnect(entry);return
    try:
        for src,dst in entry['edges']:
            c.setAttr(src,editable(src,values[src]))
            original=entry.get('input_edges',{}).get(dst,src)
            if not c.isConnected(original,dst):c.connectAttr(original,dst,force=True)
    finally:
        _restore_inputs(entry)
    for incoming,plug in entry['curve_edges']:
        c.connectAttr(incoming,plug,force=True)
    for plug,dst in entry['edges']:c.setAttr(plug,editable(plug,values[plug]))
    entry['finished']=True


def finish(entry,cancel=False,align=True,sample=True):
    import maya.cmds as c
    from .live_edit import _restore,prepare,PosePreservationError
    if entry['finished']:return
    try:
        if not cancel and sample:update(entry)
    except Exception:
        finish(entry,cancel=True)
        raise
    restore_display(entry)
    children=entry.get('children',[entry])
    # Capture every solution before reconnecting any animated parent or child.
    values={src:c.getAttr(dst) for child in children for src,dst in child['edges']}
    for child in children:_reconnect(child,values)
    from .zero_channels import editable
    for plug,value in values.items():c.setAttr(plug,editable(plug,value))
    entry['finished']=True
    if cancel or not entry['changed']:_restore(entry['snapshot'])
    elif not align or any(child.get('shared_ik') or child.get('generic_zero') for child in children):return
    else:
        # Store the same canonical pose that the next gesture will start from.
        # Otherwise a moved elbow is keyed as an offset at frame A, then the
        # next bend at frame B keys its conversion into shoulder rotation.
        # Those two encodings interpolate differently despite a held shoulder.
        try:prepare(entry['data']['root'],wrist_only=(entry['role']=='end_fk' and entry['mode']=='manipRotate'))
        except PosePreservationError as exc:
            # Reject only the optional re-encoding. Its rollback snapshot is
            # the completed drag, not mouse-down. after_drag can still commit
            # that valid pose to the existing controls and undo it normally.
            entry['alignment_fallback']=True
            _record_fallback(exc,'finish')
        except Exception:
            _restore(entry['snapshot'])
            raise
