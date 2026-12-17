"""Portable character imports. No scene execution, no client-supplied paths."""
import base64
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import threading
import zipfile

import numpy as np
import library as lib
import actor_files
from actor_files import info as character_info, original, texture_files
from fbx_math import to_local, reference, unit, length, inv, rotate
from fbx_skeleton import Skeleton, SIDES, REQUIRED, signature
from fbx_motion import errors_for, center_parent
from fbx_scale import normalize_bind

LOCK = threading.Lock()
MAX_BONES = 1024


def mapping(nodes):
    sk = Skeleton(nodes)
    sig = signature(nodes)
    auto, method = sk.automatic()
    preset = lib.read(lib.DB).get("fbxMaps", {}).get(sig, {})
    roles = preset.get("roles", auto)
    upper = preset.get("centerParent", center_parent(sk, roles))
    meta = dict(
        skeleton=sig, roles=roles, centerParent=upper, required=REQUIRED,
        method="preset" if preset else method, basis="bind", takes=[], fps=30,
        detected=dict(roles=auto, centerParent=center_parent(sk, auto)),
        errors=errors_for(sk, roles, upper),
        people=[dict(name=nodes[r["hips"]]["name"], roles=r, active=True,
                     centerParent=center_parent(sk, r)) for r in sk.people],
        nodes=[dict(id=i, name=n["name"] or f"#{i}", parent=n["parent"],
                    joint=bool(n["joint"]), bone=i in sk.joints, bound="bind" in n,
                    position=sk.positions[i].tolist()) for i, n in enumerate(nodes) if i],
    )
    return sk, meta


def inspect(raw, filename):
    import fbx_skin
    with LOCK:
        scene = actor_files.unpack(raw, filename)
        lib.require(scene is not None, "请选择带蒙皮的角色 FBX")
        return mapping(fbx_skin.read(scene[0])["nodes"])[1]


def sole_points(model, bind):
    """Use vertices actually driven by each foot. Ignore low scenery and props."""
    result = {}
    for side in SIDES:
        role = "leg_" + side
        chain = model["chains"][role]
        ankle = chain[2]
        foot = {ankle}
        for j, bone in enumerate(model["bones"]):
            if bone["parent"] in foot:
                foot.add(j)
        selected = []
        ankle_weights = []
        for mesh in model["meshes"]:
            if not mesh["visible"] or not foot.intersection(mesh["joints"]):
                continue
            v = np.frombuffer(base64.b64decode(mesh["vertex"]), "<f4").reshape(-1, 16)
            joints = np.asarray(mesh["joints"])[v[:, 8:12].astype(int)]
            weights = np.sum(v[:, 12:] * np.isin(joints, list(foot)), axis=1)
            active = weights > .45
            selected.append(v[active, :3])
            ankle_weights.append(np.sum((joints[active] == ankle) * v[active, 12:], axis=1))
        if not selected or not any(len(s) for s in selected):
            continue
        pts = np.concatenate(selected)
        floor = float(pts[:, 1].min())
        axis = bind[chain[-1], :3] - bind[ankle, :3]
        axis[1] = 0
        if length(axis) < 1.e-5:
            axis = np.array([0., 0., 1.])
        low = pts[:, 1] <= floor + max(.15, (bind[ankle, 1]-floor)*.08)
        lower = pts[low]
        axis = unit(axis)
        along = lower @ axis
        result[role] = []
        probes = [(ankle, "heel", along.argmin()), (chain[-1], "toe_end", along.argmax())]
        # Some rigid shoes (including high heels) are entirely ankle weighted.
        # Driving the toe probe with an unweighted toe joint would drag the
        # pelvis down as that joint flexes at push-off.
        if np.all(np.concatenate(ankle_weights)[low] > .999):
            probes[1] = (ankle, "toe_end", along.argmax())
            across = lower @ np.cross(axis, [0., 1., 0.])
            used = {k for _, _, k in probes}
            for j, angle in enumerate((1, 2, 3, 5, 6, 7)):
                yaw = angle * np.pi / 4
                k = np.argmax(along * np.cos(yaw) + across * np.sin(yaw))
                if k not in used:
                    probes.append((ankle, f"edge{j}", k))
                    used.add(k)
        for index, label, k in probes:
            q = inv(bind[index, 3:7])
            point = rotate(q, lower[k] - bind[index, :3]) / bind[index, 7:]
            result[role].append(dict(role=label, index=index, floor=floor, point=point.tolist()))
    return result


def skeleton_model(raw, config, source=None):
    if source is None:
        import fbx_skin
        source = fbx_skin.read(raw)
    nodes = source["nodes"]
    sk, meta = mapping(nodes)
    roles = meta["roles"]
    manual = config.get("mapping")
    if manual is not None:
        lib.require(isinstance(manual, dict) and manual.get("skeleton") == meta["skeleton"],
                    "文件与骨骼映射不一致，请重新选择文件")
        roles = manual.get("roles")
        lib.require(isinstance(roles, dict), "骨骼映射无效")
    elif meta["errors"] or meta["method"] == "multiple":
        raise lib.MappingRequired("请检查角色骨骼映射")
    chains, digits = sk.resolve(roles)
    upper = manual.get("centerParent", 0) if manual else meta["centerParent"]
    bad = errors_for(sk, roles, upper)
    lib.require(not bad, "骨骼映射错误，请核对红色部位")
    for key, rows in digits.items():
        chains[key] = [i for row in rows for i in row]
    primary = {i: k for k, row in chains.items() for i in row}
    joints = set(primary)
    for mesh in source["meshes"]:
        joints.update(mesh["joints"])
    ordered = sorted({j for i in joints for j in sk.paths[i] if j})
    lib.require(0 < len(ordered) <= MAX_BONES, "骨骼数量超出上限，请只导出一个角色")
    ix = {j:i for i,j in enumerate(ordered)}
    bones = []
    for i in ordered:
        p = ix.get(sk.parent[i], -1)
        part = primary.get(i, bones[p]["part"] if p >= 0 else "root")
        bones.append(dict(name=nodes[i]["name"] or f"bone_{i}", parent=p, part=part))
    meshes = [dict(m, joints=[ix[i] for i in m["joints"]]) for m in source["meshes"]]
    bind = np.asarray([nodes[i]["bind"] for i in ordered], dtype=float)
    normalize_bind(bind, bones, meshes, {ix[i] for i in primary})
    local = to_local(bind, [b["parent"] for b in bones])
    base = local.ravel().tolist()
    chains = {k:[ix[j] for j in ids] for k, ids in chains.items()}
    digits = {k:[[ix[j] for j in row] for row in rows] for k,rows in digits.items()}
    lengths = {k:length(np.diff(bind[row[:3], :3], axis=0)).tolist()
               for k,row in chains.items() if k.startswith(("arm_","leg_"))}
    lib.require(all(min(v) > 1.e-5 for v in lengths.values()), "四肢关节重叠，请检查骨骼映射")
    model = dict(format="motion-studio-actor-1", version="FBX", namespace="FBX",
                 bones=bones, chains=chains, digits=digits, roles=[], base=base,
                 reference=base.copy(), lengths=lengths, meshes=meshes,
                 materials=source["materials"], warnings=source.get("warnings", []))
    model["soles"] = sole_points(model, bind)
    return model


def set_reference(model, mode):
    if mode == "keep":
        return
    lib.require(mode in ("bind", "standard"), "请选择初始姿态")
    model["reference"] = list(model["base"])
    if mode == "standard":
        from actor_stance import standard_pose, stance_issues
        model["reference"] = standard_pose(model)
        if model.get("version") == "FBX":
            bad = stance_issues(model)
            if bad:
                message = "系统 A Pose 需复核" + "、".join(bad) + "，请检查骨骼映射和初始姿态。"
                if message not in model.setdefault("warnings", []):
                    model["warnings"].insert(0, message)


def digest(model):
    # Stable across filename changes, gzip timestamp changes and role metadata.
    content = {k:model[k] for k in ("bones", "chains", "base", "reference", "meshes", "materials", "digits")}
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def same_actor(catalog, fingerprint):
    for record in catalog["characters"].values():
        if record.get("fingerprint") == fingerprint:
            return record
        if not record.get("fingerprint"):
            file = lib.actor_dir(record) / "model.json.gz"
            if file.is_file():
                with gzip.open(file) as fh:
                    if digest(json.load(fh)) == fingerprint:
                        return record


def register(model, previews, name, group, scene, kind, pose, asset=None):
    import actor_cache
    model = actor_cache.validate(model)
    fingerprint = digest(model)
    encoded = gzip.compress(json.dumps(model, ensure_ascii=False, allow_nan=False,
                                      separators=(",", ":")).encode(), compresslevel=5, mtime=0)
    lib.require(len(encoded) <= lib.MAX_BYTES, "角色缓存过大，请精简模型")
    with lib.LOCK:
        catalog = lib.read(lib.DB)
        existing = same_actor(catalog, fingerprint)
        if existing:
            lib.require(not existing.get("archived"), "该角色已移入回收站，请到角色管理中恢复")
            if asset and not existing.get("asset"):
                existing["asset"] = asset
                lib.atomic(lib.DB,catalog)
            return dict(id=existing["id"], added=False, name=existing["name"])
        key = fingerprint[:20]
        lib.require(key not in catalog["characters"], "角色编号冲突，请更换文件")
        titles = {row["name"].casefold() for row in catalog["characters"].values()}
        title = lib.text(name, 140)
        for n in range(2, 10002):
            if title.casefold() not in titles:
                break
            title = f"{name} ({n})"
        record = dict(id=key, name=title, group=lib.text(group), scene=scene,
                      sourceFormat=kind, fingerprint=fingerprint, initialPose=pose,
                      nativeSources=sorted(previews), revision=1, archived=False)
        if asset:
            record["asset"] = asset
        folder = lib.actor_dir(record)
        lib.atomic(folder/"model.json.gz", encoded)
        for motion, preview in previews.items():
            lib.atomic(folder/(lib.identifier(motion)+".gz"), preview)
        catalog["characters"][key] = record
        lib.atomic(lib.DB, catalog)
        return dict(id=key, added=True, name=title)


def upload(raw, filename, config):
    import actor_cache
    lib.require(isinstance(config, dict), "角色设置无效")
    filename = lib.text(filename.replace("\\","/").split("/")[-1], 255)
    name = lib.text(config.get("name") or Path(filename).stem, 140)
    group = lib.text(config.get("group") or "我的角色", 90)
    asset = None
    with LOCK:
        bundle = actor_files.unpack(raw, filename)
        kind = "fbx" if bundle else "cache"
        mode = config.get("pose", "auto")
        if mode == "auto":
            mode = "standard" if bundle else "keep"
        if bundle:
            import fbx_skin
            raw, filename, textures = bundle
            source = fbx_skin.read(raw, textures)
            model, previews = skeleton_model(raw, config, source), {}
            actor_cache.validate(model)
            asset = actor_files.store(raw, filename, source.get('textureFiles', {}),
                                      source.get('missingTextures', []))
        else:
            lib.require(filename.lower().endswith((".json", ".json.gz", ".zip")),
                        "请选择带蒙皮的 FBX 或动序角色缓存")
            model, previews = actor_cache.parse(raw)
        set_reference(model, mode)
        if mode != "keep":
            previews = {}
        result=register(model, previews, name, group, filename, kind, mode, asset)
        return dict(result, warnings=model["warnings"][:6], meshes=len(model["meshes"]),
                    bones=len(model["bones"]), textures=len((asset or {}).get('textures',[])))


def archive(key):
    """Export the model and only original, compatible controller previews."""
    actor = lib.read(lib.DB)["characters"][lib.identifier(key)]
    folder = lib.actor_dir(actor)
    lib.require((folder/"model.json.gz").is_file(), "角色还没有生成可用缓存")
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_STORED) as z:
        z.write(folder/"model.json.gz", "model.json.gz")
        for p in sorted(folder.glob("*.gz")):
            if not p.name.endswith(".gz") or len(p.stem)!=24 or not p.stem.isalnum():
                continue
            if actor.get("sourceFormat") and p.stem not in actor.get("nativeSources", []):
                continue
            if data.tell() + p.stat().st_size + 1024 < lib.MAX_BYTES:
                z.write(p, p.name)
    lib.require(data.tell()<=lib.MAX_BYTES,"角色缓存过大，请缩小贴图后导出")
    return data.getvalue()


def associate(raw, filename, config):
    """Attach a separately supplied FBX to a cache. Keep the cached rig intact."""
    import fbx_skin
    import fbx_motion
    key = lib.identifier(config.get("actor"))
    with LOCK:
        incoming = actor_files.unpack(raw, filename)
        lib.require(incoming, "请提供原始 FBX 和贴图")
        fbx, name, textures = incoming
        source = fbx_skin.read(fbx, textures)
        with lib.LOCK:
            db = lib.read(lib.DB)
            actor = db["characters"][key]
            lib.require(not actor.get("archived"), "角色已归档")
            old = actor.get("asset")
            if old:
                lib.require(old["sha256"] == hashlib.sha256(fbx).hexdigest(),
                            "请选择与入库时相同的 FBX 文件")
                for f in old["textures"]:
                    source["textureFiles"].setdefault(f["name"],actor_files._read(f["sha256"]))
            else:
                sk, meta = mapping(source["nodes"])
                model = fbx_motion.actor_model(actor)
                mapped = fbx_motion.match_actor(sk,model,meta["roles"]) if not meta["errors"] else None
                if not mapped:
                    from fbx_skeleton import clean
                    found = {clean(n["name"]) for n in source["nodes"] if n["joint"]}
                    required = {clean(model["bones"][i]["name"]) for side in SIDES
                                for kind in ("arm_","leg_") for i in model["chains"][kind+side][:3]}
                    lib.require(required <= found,"该 FBX 四肢与缓存骨骼不匹配，请选择对应角色原文件")
            files=source["textureFiles"]
            missing=[n for n in source.get("missingTextures",[]) if n.casefold() not in {k.casefold() for k in files}]
            actor["asset"]=actor_files.store(fbx,name,files,missing)
            if old and actor.get("sourceFormat")=="fbx":
                src_model=fbx_motion.actor_model(actor)
                src_model["materials"]=source["materials"]
                src_model["warnings"]=source["warnings"]
                actor["fingerprint"]=digest(src_model)
                lib.atomic(lib.actor_dir(actor)/"model.json.gz", gzip.compress(json.dumps(src_model,allow_nan=False).encode()))
            lib.atomic(lib.DB,db)
        return dict(id=key, textures=len(files), missing=missing)


def rotated(values, offsets):
    from fbx_math import mul
    for index, q in offsets.items():
        i=int(index)
        values[...,i,3:7]=unit(mul(values[...,i,3:7],np.array(q)))


def pose_preview(path, offsets):
    if not offsets:
        return
    with gzip.open(path) as f:
        data=json.load(f)
    values=np.frombuffer(base64.b64decode(data["values"]),"<f4").copy().reshape(-1,data["boneCount"],10)
    rotated(values,offsets)
    data["values"]=base64.b64encode(values.tobytes()).decode()
    data.setdefault("notes",[]).append("已应用角色初始旋转调整")
    lib.atomic(path,gzip.compress(json.dumps(data,allow_nan=False,separators=(",",":")).encode(),compresslevel=4))


def save_pose(obj):
    """Change the reusable reference, with the original model retained in revision 1."""
    import worker, fbx_motion
    from fbx_math import mul
    key=lib.identifier(obj["id"])
    with LOCK,lib.LOCK:
        db=lib.read(lib.DB)
        actor=db["characters"][key]
        lib.require(actor.get("sourceFormat") in ("fbx","cache") and not actor.get("archived"),
                    "请先选择新导入的角色")
        lib.require(actor["revision"]==obj["revision"], "角色已变更，请刷新后重试")
        lib.require(not any(pair[0]==key for pair in worker.PENDING), "请等角色的预览任务完成后再调整初始姿态")
        model=fbx_motion.actor_model(dict(actor,revision=1))
        offsets={} if obj.get("reset") else dict(actor.get("poseDelta",{}))
        supplied=obj.get("offsets",{})
        lib.require(isinstance(supplied,dict) and len(supplied)<=len(model["bones"]), "初始姿态无效")
        for k, q in supplied.items():
            lib.require(k.isdecimal() and str(int(k))==k and int(k)<len(model["bones"])
                        and isinstance(q,list) and len(q)==4 and all(type(x) in (int,float) and math.isfinite(x) for x in q)
                        and abs(length(np.array(q))-1)<0.001, "初始姿态旋转无效")
            offsets[k]=unit(mul(np.array(offsets.get(k,[0,0,0,1])),np.array(q))).tolist()
        new=dict(actor,revision=actor["revision"]+1,poseDelta=offsets,customPose=bool(offsets))
        a=np.asarray(model["reference"],dtype=float).reshape(-1,10)
        rotated(a, offsets)
        model["reference"]=a.ravel().tolist()
        folder=lib.actor_dir(new)
        lib.atomic(folder/"model.json.gz",gzip.compress(json.dumps(model,allow_nan=False).encode()))
        for k in new.get("nativeSources",[]):
            path=folder/(lib.identifier(k)+".gz")
            lib.atomic(path,(lib.actor_dir(dict(actor,revision=1))/path.name).read_bytes())
            pose_preview(path,offsets)
        db["characters"][key]=new
        lib.atomic(lib.DB,db)
        return dict(id=key)
