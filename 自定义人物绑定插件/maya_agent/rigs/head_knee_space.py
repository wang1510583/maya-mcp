"""Pose-preserving head and knee spaces on the original controls."""
from maya_agent.rigs import scene_data
import json

VERSION='1.0.1'
OUTPUT_LINKS='matchedSpaceOutputs'


def _data(control):
    import maya.cmds as c
    return scene_data.read(control+'.matchedSpaceData')


def _legacy_constraints(control, role):
    """Locate the original target constraints belonging to this part only."""
    import maya.cmds as c
    path=(c.ls(control,long=True) or [control])[0]
    ancestor=path
    while ancestor:
        if c.objExists(ancestor+'.integratedRigData'):
            rig=json.loads(c.getAttr(ancestor+'.integratedRigData'))
            for part in rig['parts'].values():
                name=part.get('controls',{}).get(role)
                if name and c.ls(scene_data.contextualize(name,ancestor),long=True)==[path]:
                    return {m['target']:scene_data.contextualize(
                        dict(constraint=m['constraint'],driver=m['driver']),ancestor)
                        for m in part.get('original_target_mapping',[])}
            break
        ancestor=ancestor.rsplit('|',1)[0]
    return {}


def _legacy_path(name, owner):
    """Recover an old DAG path only when its complete suffix is unique."""
    import maya.cmds as c
    ref=c.referenceQuery(owner,referenceNode=True) if c.referenceQuery(owner,isNodeReferenced=True) else None
    if ref:
        prefix=c.referenceQuery(owner,namespace=True).strip(':')+':'
        name='|'.join(prefix+p if p and not p.startswith(prefix) else p for p in name.split('|'))
    leaf=name.rsplit('|',1)[-1]
    paths=c.ls(':'+leaf.lstrip(':'),long=True) or []
    if name.startswith('|'):
        paths=[p for p in paths if p.endswith(name)]
    paths=[p for p in paths if (c.referenceQuery(p,referenceNode=True)
           if c.referenceQuery(p,isNodeReferenced=True) else None)==ref]
    if len(paths)!=1:
        raise ValueError('无法唯一定位空间切换的姿态核对节点：'+name)
    return paths[0]


def _linked_node(plug, label):
    import maya.cmds as c
    edge=c.connectionInfo(plug,sourceFromDestination=True)
    paths=(c.ls(edge.split('.',1)[0],long=True) or []) if edge else []
    if len(paths)!=1:
        raise ValueError('空间切换的姿态核对连接已丢失或不唯一：'+label)
    return paths[0]


def _constraint_target(record):
    import maya.cmds as c
    node=record['constraint']
    driver=record['driver']+'.parentMatrix[0]'
    if (not c.objExists(node) or c.nodeType(node)!='parentConstraint' or
            not c.objExists(driver) or not c.isConnected(driver,node+'.target[0].targetParentMatrix')):
        raise ValueError('空间切换的原目标约束已改变：'+node)
    return _linked_node(node+'.constraintParentInverseMatrix',node)


def _validation_nodes(control):
    import maya.cmds as c
    raw=json.loads(c.getAttr(control+'.matchedSpaceData'))
    names=raw['joints']
    links=control+'.'+OUTPUT_LINKS
    if c.objExists(links):
        return [_linked_node(links+'[%d]'%i,name) for i,name in enumerate(names)]
    constraints=_legacy_constraints(control,raw['role'])
    return [_constraint_target(constraints[n]) if n in constraints else _legacy_path(n,control)
            for n in names]


def enable(rig,space,role):
    import maya.cmds as c
    from . import foot_space,arm_ik,live_edit
    if role not in ('head','knee'):raise ValueError('Unsupported matched space: '+role)
    source=rig['controls'][role]
    if space['control']!=source:raise ValueError('空间与控制器不匹配。')
    if c.objExists(source+'.matchedSpaceData'):
        data=_data(source);rig.setdefault('matched_spaces',{})[role]=data;return data
    control=rig.get('live_controls',{}).get(role,source)
    nodes=list(rig.get('joints',[]))+list(rig.get('output_frames',[]))
    nodes += [_constraint_target(m) for m in rig.get('original_target_mapping',[])]
    nodes=list(dict.fromkeys(nodes))
    if any(not c.objExists(n) for n in nodes):
        raise ValueError('缺少空间切换的姿态核对节点。')
    if not nodes:raise ValueError('Missing output nodes for space validation')
    live_edit.install();auto=c.autoKeyframe(q=True,state=True);busy=arm_ik._busy
    added=[]
    c.undoInfo(openChunk=True,chunkName='EnableMatchedHeadKneeSpace');c.autoKeyframe(state=False);arm_ik._busy=True
    try:
        foot_space._enum(space['attribute'],control+'.global')
        data=dict(version=VERSION,root=rig['root'],source=source,control=control,role=role,
                  global_plug=space['attribute'],driver=space['driver'],group=space['group'],joints=nodes)
        # Head translation is driven by neck position. Match its editable
        # additive offset instead of detaching or overriding that constraint.
        if role=='head':
            data['destinations']={source+'.translate'+a:source+'.positionOffset'+a for a in 'XYZ' if c.objExists(source+'.positionOffset'+a)}
        c.addAttr(source,longName=OUTPUT_LINKS,attributeType='message',multi=True,hidden=True)
        added.append(source+'.'+OUTPUT_LINKS)
        for index,node in enumerate(nodes):
            c.connectAttr(node+'.message',source+'.'+OUTPUT_LINKS+'[%d]'%index)
        c.addAttr(source,ln='matchedSpaceData',dt='string')
        added.append(source+'.matchedSpaceData')
        c.setAttr(source+'.matchedSpaceData',json.dumps(data),type='string',lock=True)
        rig.setdefault('matched_spaces',{})[role]=data
        return data
    except Exception:
        for plug in reversed(added):
            c.setAttr(plug,lock=False)
            c.deleteAttr(plug)
        raise
    finally:
        arm_ik._busy=busy;c.autoKeyframe(state=auto);c.undoInfo(closeChunk=True);arm_ik.install()


def _key(snapshot,plug,old):
    from .live_layers import key_mode_switch
    key_mode_switch(snapshot,plug)


def switch(control,value,key=None,previous=None):
    from .foot_space import _switch_data
    data=_data(control)
    return _switch_data(data,value,key,previous,_key,'头部' if data['role']=='head' else '膝盖',
                        validation_nodes=lambda:_validation_nodes(control))


def enable_character(root):
    import maya.cmds as c
    rig=scene_data.read(root+'.integratedRigData');upgraded=[]
    c.undoInfo(openChunk=True,chunkName='EnableCharacterHeadKneeSpaces')
    try:
        for key,part in rig['parts'].items():
            role='head' if key=='head' else 'knee' if key.startswith('leg') else None
            if not role:continue
            space=next((s for s in rig.get('spaces',[]) if s['control']==part['controls'][role]),None)
            if space:enable(part,space,role);upgraded.append(part['controls'][role])
        c.setAttr(root+'.integratedRigData',lock=False)
        c.setAttr(root+'.integratedRigData',json.dumps(rig,ensure_ascii=False),type='string',lock=True)
    finally:c.undoInfo(closeChunk=True)
    return upgraded
