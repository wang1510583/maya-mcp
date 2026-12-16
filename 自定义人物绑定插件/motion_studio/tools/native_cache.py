"""Read a trusted integrated-rig scene in an isolated Maya batch process.

The source scene and controller clips are never saved. Only evaluated skeleton
preview samples go to the web player. Keep the original curves as separate files.
"""

from array import array
from pathlib import Path
import base64
import gzip
import json
import math
import os
import sys
import traceback
import re

import maya.cmds as c
import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from maya_agent.rigs import scene_data, head_knee_space
from maya_agent.rigs.integrated import motion_library as ml, motion_hands, box_preview


def packed(data, kind="f"):
    return base64.b64encode(array(kind, data).tobytes()).decode("ascii")


def save(path, data):
    path = Path(path)
    tmp = path.with_suffix(".writing")
    raw = json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf8")
    tmp.write_bytes(gzip.compress(raw, 4) if path.suffix == ".gz" else raw)
    tmp.replace(path)


def selection(name):
    sel = om.MSelectionList()
    sel.add(name)
    return sel


def dag(n):
    return selection(n).getDagPath(0)


def full(n):
    path = box_preview._path(c, n)
    if not path:
        raise ValueError("找不到唯一的绑定目标 " + n)
    return path


def target_path(row):
    # A grouped character no longer has the original absolute DAG path.
    # Use the rig's existing constraint validation and its real output.
    if row.get("constraint") and row.get("driver"):
        return full(head_knee_space._constraint_target(row))
    return full(row["target"])


def skin_data(rig):
    chains = {}
    for name, part in rig["parts"].items():
        targets = part.get("original_target_mapping") or part.get("target_mapping", [])
        chains[name] = [target_path(x) for x in targets if x.get("target")]
    for row in rig.get("generic_objects", []):
        target = scene_data.resolve_uuid(row["target_uuid"], rig["root"], row["target"])
        chains["generic_" + str(row["number"])] = [full(target)]
    nodes = set(n for part in chains.values() for n in part)
    if not nodes:
        raise ValueError("找不到已登记的骨骼，请使用本绑定系统的角色文件。")
    skins = set()
    for n in nodes:
        skins.update(c.listConnections(n, type="skinCluster") or [])
    items = []
    for s in sorted(skins):
        skin = oma.MFnSkinCluster(selection(s).getDependNode(0))
        influences = skin.influenceObjects()
        paths = [dp.fullPathName() for dp in influences]
        nodes.update(paths)
        items.append((s, skin, influences, paths))
    for n in list(nodes):
        parent = n.rsplit("|", 1)[0]
        while parent and c.nodeType(parent) == "joint":
            nodes.add(parent)
            parent = parent.rsplit("|", 1)[0]
    ordered = sorted(nodes, key=lambda n: (n.count("|"), n))
    ix = {n: i for i, n in enumerate(ordered)}
    labels = {n: k for k, parts in chains.items() for n in parts}
    bones = []
    for n in ordered:
        parent = n.rsplit("|", 1)[0]
        while parent and parent not in ix:
            parent = parent.rsplit("|", 1)[0]
        p = ix.get(parent, -1)
        bones.append(
            {
                "name": n.split("|")[-1].replace("FBXASC032", " "),
                "parent": p,
                "part": labels.get(n, bones[p]["part"] if p >= 0 else "root"),
            }
        )
    return ordered, bones, {k: [ix[n] for n in v] for k, v in chains.items()}, items


def material(shading_group):
    from PySide2.QtCore import QByteArray, QBuffer, QIODevice, Qt
    from PySide2.QtGui import QImage

    shader = (
        c.listConnections(shading_group + ".surfaceShader", s=True, d=False) or [""]
    )[0]
    mat = {"name": shader}
    if not shader:
        return mat
    history = c.ls(c.listHistory(shader) or [], type="file") or []
    candidates = []
    for fn in history:
        filename = c.getAttr(fn + ".fileTextureName") or ""
        if not os.path.isabs(filename):
            filename = c.workspace(expandName=filename)
        if not os.path.isfile(filename) or filename.startswith(("\\\\", "//")):
            continue
        if re.search(
            r"(normal|_n\.|rough|ramp|spec|metal|mask|occlu|height)",
            Path(filename).name,
            re.I,
        ):
            continue
        candidates.append(filename)
    for path in candidates:
        img = QImage(path)
        if img.isNull():
            continue
        if max(img.width(), img.height()) > 2048:
            img = img.scaled(2048, 2048, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        buf = QByteArray()
        device = QBuffer(buf)
        device.open(QIODevice.WriteOnly)
        if img.save(device, "PNG"):
            mat["map"] = "data:image/png;base64," + base64.b64encode(bytes(buf)).decode(
                "ascii"
            )
            break
    if not mat.get("map"):
        for attr in ("baseColor", "color", "outColor"):
            if not c.objExists(shader + "." + attr):
                continue
            v = c.getAttr(shader + "." + attr)
            if v and isinstance(v[0], tuple):
                mat["color"] = list(v[0][:3])
                break
    return mat


def mesh_record(info, ordered, materials, warnings):
    name, skin, influences, paths = info
    inverse = []
    for dp in influences:
        logical = skin.indexForInfluenceObject(dp)
        inv = c.getAttr("%s.bindPreMatrix[%d]" % (name, logical))
        inverse.extend(inv)
    for geometry in c.skinCluster(name, q=True, geometry=True) or []:
        path = dag(geometry)
        if path.apiType() == om.MFn.kTransform:
            path.extendToShape()
        if path.apiType() != om.MFn.kMesh:
            continue
        mesh = om.MFnMesh(path)
        cmp = om.MFnSingleIndexedComponent()
        group = cmp.create(om.MFn.kMeshVertComponent)
        cmp.setCompleteData(mesh.numVertices)
        weights, num = skin.getWeights(path, group)
        sk = []
        worst = 0
        for vi in range(mesh.numVertices):
            row = weights[vi * num : (vi + 1) * num]
            nz = sorted(
                ((w, index) for index, w in enumerate(row) if w > 1e-7), reverse=True
            )[:4]
            total = sum(w for w, i in nz)
            worst = max(worst, 1.0 - total)
            if not nz:
                nz, total = [(1.0, 0)], 1.0
            nz += [(0.0, 0)] * (4 - len(nz))
            sk.append([i for w, i in nz] + [w / total for w, i in nz])
        if worst > 0.001:
            warnings.append(
                geometry + " 使用最强的四个蒙皮权重，最大截断 %.2f%%" % (worst * 100)
            )
        gi = skin.indexForOutputShape(path.node())
        plug = selection("%s.input[%d].inputGeometry" % (name, gi)).getPlug(0)
        inp = om.MFnMesh(plug.asMObject())
        points = inp.getPoints(om.MSpace.kObject)
        if len(points) != mesh.numVertices:
            raise ValueError("蒙皮输入的点数不一致 " + geometry)
        # MFnMesh.getPoints(kObject) returns object coordinates even for
        # worldMesh inputs. Maya holds the world matrix on the geometry data.
        geo = om.MMatrix(c.getAttr(name + ".geomMatrix"))
        points = [v * geo for v in points]
        transforms = [
            om.MMatrix(inverse[i * 16 : i * 16 + 16]) * dp.inclusiveMatrix()
            for i, dp in enumerate(influences)
        ]
        actual = mesh.getPoints(om.MSpace.kWorld)
        error = 0.0
        for vi, point in enumerate(points):
            row = sk[vi]
            result = om.MVector()
            for j, w in zip(row[:4], row[4:]):
                if w > 0:
                    result += om.MVector(point * transforms[j]) * w
            error = max(error, (result - om.MVector(actual[vi])).length())
        if error > 0.05:
            warnings.append(
                geometry
                + " 预览与场景最大顶点偏差 %.3f cm，检查额外变形器和蒙皮方式。" % error
            )
        shader_list, face_material = mesh.getConnectedShaders(path.instanceNumber())
        shader_names = [om.MFnDependencyNode(v).name() for v in shader_list]
        for sg in shader_names:
            if sg not in materials:
                materials[sg] = material(sg)
        counts, verts = mesh.getVertices()
        triangle_counts, offsets = mesh.getTriangleOffsets()
        normals = [
            om.MVector(n).transformAsNormal(geo).normal()
            for n in inp.getNormals(om.MSpace.kObject)
        ]
        nids = inp.getNormalIds()[1]
        if len(nids) != len(verts):
            raise ValueError("蒙皮后修改了模型拓扑 " + geometry)
        u, v = mesh.getUVs()
        uids = mesh.getAssignedUVs()[1]
        use_uv = len(uids) == len(verts)
        indices = {}
        records = {}
        data = []
        start = 0
        for face, count in enumerate(triangle_counts):
            si = face_material[face] if face < len(face_material) else -1
            sg = shader_names[si] if si >= 0 else ""
            dest = indices.setdefault(sg, [])
            for offset in offsets[start : start + count * 3]:
                vi, ni, ui = verts[offset], nids[offset], uids[offset] if use_uv else -1
                key = (vi, ni, ui)
                if key not in records:
                    records[key] = len(records)
                    pt = points[vi]
                    normal = normals[ni]
                    uv = [u[ui], v[ui]] if ui >= 0 else [0, 0]
                    data.extend(
                        [pt.x, pt.y, pt.z, normal.x, normal.y, normal.z, *uv, *sk[vi]]
                    )
                dest.append(records[key])
            start += count * 3
        yield dict(
            name=path.fullPathName().split("|")[-2],
            vertex=packed(data),
            joints=[ordered.index(n) for n in paths],
            inverse=packed(inverse),
            groups=[
                dict(material=sg, index=packed(ids, "I")) for sg, ids in indices.items()
            ],
            visible=bool(path.isVisible()),
            vertices=mesh.numVertices,
            triangles=start // 3,
            bounds=c.exactWorldBoundingBox(path.fullPathName()),
            skinError=error,
        )


def frame(paths, bones):
    wm = [d.inclusiveMatrix() for d in paths]
    values = []
    for i, b in enumerate(bones):
        p = b["parent"]
        matrix = wm[i] if p < 0 else wm[i] * wm[p].inverse()
        transform = om.MTransformationMatrix(matrix)
        q = transform.rotation(asQuaternion=True)
        values.extend(
            [
                matrix[12],
                matrix[13],
                matrix[14],
                q.x,
                q.y,
                q.z,
                q.w,
                *transform.scale(om.MSpace.kTransform),
            ]
        )
    return values


def foot_contacts(rig, chains, paths):
    """Keep reverse-foot pivots in ankle/toe space, separate from the mesh."""
    result = {}
    floors = ml._ground(rig)
    for part, floor in floors.items():
        chain = chains.get(part, [])
        controls = rig["parts"][part].get("controls", {})
        samples = []
        for role, index in (("heel", 2), ("toe_end", 3)):
            name = controls.get(role)
            if name and len(chain) > index and c.objExists(name):
                joint = chain[index]
                world = om.MPoint(
                    *c.xform(name, q=True, worldSpace=True, rotatePivot=True)
                )
                local = world * paths[joint].inclusiveMatrixInverse()
                samples.append(
                    dict(
                        index=joint,
                        point=[local.x, local.y, local.z],
                        floor=floor,
                        role=role,
                    )
                )
        if samples:
            result[part] = samples
    return result


def digit_chains(rig, chains):
    """Joint indices by anatomical digit, not target creation / DAG order."""
    result = {}
    for name in ("hand_L", "hand_R"):
        hand = rig["parts"].get(name)
        if not hand or name not in chains:
            continue
        info = motion_hands.profile(hand)
        if info:
            result[name] = [
                [chains[name][j] for j in hand["chains"][i]]
                for i in info["order"]
            ]
    return result


def profile(root, rig, ordered, bones, chains, items, paths):
    materials = {}
    meshes = []
    warnings = []
    for info in items:
        meshes.extend(mesh_record(info, ordered, materials, warnings))
    base = frame(paths, bones)
    if not meshes:
        warnings.append("角色没有登记蒙皮模型，使用骨骼预览。")
    reference = base
    soles = {}
    try:
        ml.standard_pose.restore(root)
    except Exception as ex:
        warnings.append("无法还原系统 A Pose，使用场景初始姿势 " + str(ex))
    else:
        try:
            reference = frame(paths, bones)
            soles = foot_contacts(rig, chains, paths)
        finally:
            c.undo()
    return dict(
        format="motion-studio-actor-1",
        version=rig["version"],
        bones=bones,
        chains=chains,
        digits=digit_chains(rig, chains),
        base=base,
        reference=reference,
        meshes=meshes,
        materials=materials,
        warnings=warnings,
        soles=soles,
        lengths={
            k: list(r["lengths"])[:2]
            for k, r in rig["parts"].items()
            if r.get("lengths")
        },
        roles=sorted(ml._channels(rig)[1]),
        namespace=rig["namespace"],
    )


def hand_pins(pins, tracks, authored):
    """Only bridge a planted IK release directly into an adjacent FK key.

    The extra tick inserted before a space switch is a preview sample. It
    must not turn the final wrist motion into a last-tick rotation snap.
    """
    start = authored[0]
    following = dict(zip(authored, authored[1:]))
    result = []
    for side, spans in pins.items():
        keys = tracks.get("mode/wrist_" + side, {}).get("curve", {}).get("keys", [])
        exits = {b[0] for a, b in zip(keys, keys[1:]) if b[1] < 0.5 <= a[1]}
        for first, last, ground in spans:
            row = dict(
                part="arm_" + side,
                start=(first - start) / 6000,
                end=(last - start) / 6000,
                ground=ground,
            )
            after = following.get(last)
            if ground and after in exits and after - last <= 100:
                row["release"] = (after - start) / 6000
            result.append(row)
    return result


def motion_data(path, root, paths, bones):
    clip = ml.load(path)
    authored = ml._times(clip["tracks"])
    times = set(authored)
    start, end = min(times), max(times)
    frame_count = int(math.ceil((end - start) / 100.0))
    if frame_count > 36000 or (frame_count + len(times)) * len(paths) > 5000000:
        raise ValueError("单条预览过长，请拆为更短的片段。")
    times.update(start + i * 100.0 for i in range(frame_count))
    # Include the last Maya tick before a stepped switch. This is a playback
    # cache only and never used to reconstruct editable controller curves.
    for k, row in clip["tracks"].items():
        if not k.startswith("mode/"):
            continue
        keys = row.get("curve", {}).get("keys", [])
        times.update(
            b[0] - 1
            for a, b in zip(keys, keys[1:])
            if a[1] != b[1] and b[0] - 1 > start
        )
    notes = ml.preview(root, clip)[1]
    change = ml.apply(root, clip)
    times = sorted(times)
    frames = array("f")
    for tick in times:
        c.currentTime(tick / 100.0, edit=True)
        frames.extend(frame(paths, bones))
    if any(not math.isfinite(x) for x in frames):
        raise ValueError("骨骼求值含无效数值")
    return dict(
        format="motion-studio-preview-1",
        times=[(x - start) / 6000 for x in times],
        values=packed(frames),
        notes=notes,
        solved=change,
        handPins=hand_pins(change.get("handPins", {}), clip["tracks"], authored),
        boneCount=len(paths),
    )


def build(job, report):
    c.scriptEditorInfo(
        e=True, suppressResults=True, suppressWarnings=True, suppressInfo=True
    )
    try:
        c.loadPlugin("mtoa", quiet=True)
    except RuntimeError:
        pass
    c.file(
        job["scene"],
        open=True,
        force=True,
        executeScriptNodes=False,
        prompt=False,
        loadReferenceDepth="none",
    )
    c.evaluationManager(mode="off")
    c.currentUnit(time="ntscf", linear="cm", angle="deg")
    c.autoKeyframe(state=False)
    c.undoInfo(state=True)
    roots = ml.roots()
    if len(roots) != 1:
        raise ValueError(
            "请选择仅含一个本系统角色的独立场景。检测到 %s 个角色。" % len(roots)
        )
    root = roots[0]
    rig = scene_data.read(root + ".integratedRigData")
    ordered, bones, chains, items = skin_data(rig)
    paths = [dag(n) for n in ordered]
    if job.get("model"):
        actor = profile(root, rig, ordered, bones, chains, items, paths)
        save(job["model"], actor)
        report(
            dict(
                model=True,
                bones=len(paths),
                meshes=len(actor["meshes"]),
                warnings=actor["warnings"],
            )
        )
    for row in job["motions"]:
        try:
            c.currentTime(0)
            result = motion_data(row["source"], root, paths, bones)
            save(row["cache"], result)
            report(dict(clip=row["id"], ok=True, notes=result["notes"]))
        except Exception as ex:
            traceback.print_exc()
            report(dict(clip=row["id"], error=str(ex) or type(ex).__name__))
        c.flushUndo()


def main(path):
    job = json.loads(Path(path).read_text(encoding="utf-8"))

    def report(data):
        with Path(job["log"]).open("a", encoding="utf-8") as f:
            print(json.dumps(data, ensure_ascii=False), file=f)

    try:
        if job.get("export"):
            from write_fbx import export

            export(job)
        else:
            build(job, report)
        report({"done": True})
    except Exception as ex:
        report({"error": str(ex) or type(ex).__name__, "trace": traceback.format_exc()})


if __name__ == "__main__":
    main(os.environ["MOTION_STUDIO_JOB"])
