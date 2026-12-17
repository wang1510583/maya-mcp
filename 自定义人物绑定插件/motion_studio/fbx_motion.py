"""FBX import. Original files are immutable. Preview sampling never writes keys."""

import base64
import gzip
import hashlib
import json
import math
import os
import re
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

import numpy as np

import library as lib
import standard_motion as standard
from fbx_interpolation import repair_rotations
from fbx_math import inv, length, reference, rotate, to_local, unit
from fbx_skeleton import (
    Skeleton,
    SIDES,
    REQUIRED,
    clean,
    head_chain,
    signature,
    mapping_errors,
)
from standard_rig import humanoid


READER = lib.ROOT / "tools" / ("fbx_reader.exe" if os.name == "nt" else "fbx_reader")
READERS = threading.BoundedSemaphore(2)
CONVERT = threading.RLock()
MAX_TIMES = 36001
MAX_SAMPLES = 2_000_000
BASIS = {"auto", "bind", "rest", "zero", "first", "frame"}
NAMES = {
    "bind": "蒙皮绑定姿势",
    "rest": "文件默认姿势",
    "zero": "关节预旋转",
    "first": "首个关键帧",
    "actor": "同骨架角色的绑定姿势",
    "standard": "系统标准骨架 A1",
}
METHOD = {
    "names": "名称与层级",
    "hierarchy": "层级与位置",
    "manual": "手动映射",
    "preset": "已保存映射",
}


def reader(raw, take=-1, ids=None, times=None):
    lib.require(0 < len(raw) <= lib.MAX_BYTES, "FBX 为空或超过 64 MB")
    lib.require(READER.is_file(), "未安装 FBX 读取器，请按动作库说明构建 fbx_reader")
    payload = struct.pack("<Ii", len(raw), take) + raw
    if take >= 0:
        lib.require(
            0 < len(ids) <= 1024
            and 0 < len(times) <= MAX_TIMES
            and len(times) * len(ids) <= MAX_SAMPLES,
            "FBX 动作过长或骨骼过多，请分段上传",
        )
        payload += struct.pack("<II", len(ids), len(times))
        payload += np.asarray(ids, "<u4").tobytes() + np.asarray(times, "<f8").tobytes()
    with READERS:
        try:
            result = subprocess.run(
                [str(READER)],
                input=payload,
                capture_output=True,
                timeout=45,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as e:
            raise ValueError("FBX 解析超时，请精简场景或分段上传") from e
        except OSError as e:
            raise ValueError("无法运行 FBX 读取器，请检查安装") from e
    if result.returncode:
        reason = result.stderr[:40].strip()
        if reason in (b"SIZE", b"KEYS", b"NODES", b"TAKES"):
            raise ValueError("FBX 节点、动画段或关键帧过多，请精简后重试")
        if reason in (b"TIME", b"NONFINITE", b"EVALUATE"):
            raise ValueError("FBX 动画中存在无法求值的时间或变换")
        raise ValueError("无法读取 FBX，请检查文件是否完整，或重新导出 FBX 骨骼动画")
    if take < 0:
        return json.loads(result.stdout)
    lib.require(
        len(result.stdout) == len(times) * len(ids) * 40, "FBX 读取器返回的数据不完整"
    )
    out = (
        np.frombuffer(result.stdout, "<f4")
        .reshape(len(times), len(ids), 10)
        .astype(np.float64)
    )
    out[..., 3:7] = unit(out[..., 3:7])
    validate_transforms(out)
    return out


def validate_transforms(data):
    lib.require(
        np.all(np.isfinite(data))
        and np.max(np.abs(data)) < 1e8
        and np.min(length(data[..., 3:7])) > 0.999,
        "骨骼包含无效位置或旋转",
    )
    lib.require(
        np.min(data[..., 7:]) > 1e-7, "骨骼存在零缩放或负缩放，请先清理镜像缩放"
    )


def read_scene(raw, catalog):
    info = reader(raw)
    lib.require(math.isfinite(info["fps"]) and 0 < info["fps"] <= 6000, "FBX 帧率无效")
    lib.require(
        any(t["active"] for t in info["takes"]),
        "FBX 没有可播放的骨骼动画，请检查是否只导出了模型、静态姿势或约束",
    )
    sk = Skeleton(info["nodes"])
    lib.require(len(sk.nodes) >= len(REQUIRED) + 1, "FBX 缺少完整的人形骨架")
    sig = signature(sk.nodes)
    preset = catalog.get("fbxMaps", {}).get(sig)
    if preset:
        roles, method = preset["roles"], "preset"
    else:
        roles, method = sk.automatic()
    return info, sk, sig, roles, method


def ground_parent(sk, hips):
    return next(
        (
            i
            for i in reversed(sk.paths[hips][1:-1])
            if clean(sk.nodes[i]["name"]).replace("_", "")
            in ("root", "rootmotion", "global")
        ),
        None,
    )


def center_parent(sk, roles):
    """Suggest a second COM input. Never turn a sibling or mesh into the pelvis."""
    hip = roles.get("hips")
    if type(hip) is not int or not 0 < hip < len(sk.nodes):
        return 0
    parent = sk.parent[hip]
    if sk.torso_branch(hip) != hip:
        return parent
    if parent > 0 and sk.nodes[parent]["joint"]:
        name = clean(sk.nodes[parent]["name"])
        if np.linalg.norm(
            sk.positions[hip] - sk.positions[parent]
        ) < 1.0e-4 or re.fullmatch(r"bip(?:ed)?\d*|com|centerofmass|cog", name):
            return parent
    return ground_parent(sk, hip) or 0


def travel_root(sk, roles, extra):
    """Keep waist rotation and sway separate from actual ground travel."""
    hips = roles["hips"]
    ground = ground_parent(sk, hips)
    if extra:
        lib.require(sk.between(extra, hips), "质心骨骼层级已改变，请重新映射")
    foot_y = min(sk.positions[roles["foot_" + s], 1] for s in SIDES)
    height = sk.positions[hips, 1] - foot_y

    def near_floor(i):
        return height > 1e-5 and abs(sk.positions[i, 1] - foot_y) < 0.35 * height

    # A joint called Root may be the common waist pivot, with separate
    # spine and pelvis children. Its motion is already in the world pose.
    if (
        ground
        and sk.torso_origin(hips) == ground
        and height > 1e-5
        and not near_floor(ground)
    ):
        ground = ground_parent(sk, ground)
    if ground is None and extra and near_floor(extra):
        return extra
    return ground


def errors_for(sk, roles, parent):
    errors = mapping_errors(sk, roles)
    hip = roles.get("hips")
    if type(parent) is not int or parent < 0 or parent >= len(sk.nodes):
        errors["centerParent"] = "请指定文件中的质心上级骨骼"
    elif parent and (type(hip) is not int or not 0 < hip < len(sk.nodes)):
        errors["centerParent"] = "请先选择骨盆"
    elif parent and (parent in roles.values() or not sk.between(parent, hip)):
        errors["centerParent"] = (
            "两根质心骨骼必须在同一父子链上，上级不能同时指定其他部位"
        )
    if "hips" not in errors and all(
        k in roles and k not in errors for k in ("thigh_L", "thigh_R")
    ):
        hub = sk.common([roles["thigh_L"], roles["thigh_R"]])
        if (
            hub in sk.labels["hips"]
            and sk.between(hip, hub)
            and np.linalg.norm(sk.positions[hip] - sk.positions[hub]) > 1.0e-4
        ):
            errors["hips"] = (
                "请选择大腿分叉处的骨盆 "
                + sk.nodes[hub]["name"]
                + "，上级可追加到质心上级"
            )
    if "centerParent" in errors:
        errors.setdefault("hips", errors["centerParent"])
    return errors


def validate_mapping(obj):
    """Check an edit using the small source hierarchy. Import rechecks the raw FBX."""
    invalid = "FBX 骨骼层级无效"
    nodes = [dict(name="", parent=-1, rest=[0, 0, 0], joint=False)]
    lib.require(isinstance(obj, dict), invalid)
    tree = obj["tree"]
    lib.require(isinstance(tree, list) and 0 < len(tree) <= 8192, invalid)
    depth = [0]
    for row in tree:
        lib.require(isinstance(row, list) and len(row) == 4, invalid)
        p, name, joint, xyz = row
        lib.require(
            type(p) is int
            and 0 <= p < len(nodes)
            and depth[p] < 1024
            and isinstance(name, str)
            and isinstance(joint, bool)
            and isinstance(xyz, list)
            and len(xyz) == 3
            and all(type(v) in (int, float) and math.isfinite(v) for v in xyz),
            invalid,
        )
        nodes.append(dict(name=name, parent=p, joint=joint, rest=xyz))
        depth.append(depth[p] + 1)
    roles = obj["roles"]
    lib.require(isinstance(roles, dict) and len(roles) <= 64, invalid)
    return dict(errors=errors_for(Skeleton(nodes), roles, obj.get("centerParent", 0)))


def source_motion(raw, sk, take, fps, entry):
    """World joint positions from ufbx. No template or normalized animation here."""
    ids = sorted(sk.joints)
    if not ids or len(ids) > 1024:
        return None
    start = min(c[2][0] for c in entry["curves"])
    stop = max(c[2][-1] for c in entry["curves"])
    # A bounded set of poses for inspecting occluded joints. Keep true frame numbers.
    count = min(601, 240000 // len(ids), max(1, round((stop - start) * fps) + 1))
    times = np.linspace(start, stop, count)
    try:
        values = reader(raw, take, ids, times)[..., :3]
    except ValueError:
        # A bad accessory or negative scale must not hide the source hierarchy.
        return None
    return dict(
        ids=ids,
        take=take,
        frames=(times * fps).round(5).tolist(),
        values=base64.b64encode(values.astype("<f4").tobytes()).decode("ascii"),
    )


def inspect(raw, catalog, preview_take=-1):
    info, sk, sig, roles, method = read_scene(raw, catalog)
    detected = sk.automatic()[0] if method == "preset" else roles
    moving = {i for t in info["takes"] for i in t["active"]}
    people = [
        dict(
            roles=person,
            centerParent=center_parent(sk, person),
            name=sk.nodes[person["hips"]]["name"],
            active=not moving.isdisjoint(relevant(sk, person)),
        )
        for person in sk.people
    ]
    if method == "multiple":
        roles = next((p["roles"] for p in people if p["active"]), roles)
    preset = catalog.get("fbxMaps", {}).get(sig, {})
    parent = preset.get("centerParent", center_parent(sk, roles))
    selected = next(
        (i for i, t in enumerate(info["takes"]) if t["active"] and i == preview_take),
        next(i for i, t in enumerate(info["takes"]) if t["active"]),
    )
    return dict(
        skeleton=sig,
        centerParent=parent,
        detected=dict(roles=detected, centerParent=center_parent(sk, detected)),
        errors=errors_for(sk, roles, parent),
        motion=source_motion(raw, sk, selected, info["fps"], info["takes"][selected]),
        people=people,
        roles=roles,
        method=method,
        fps=info["fps"],
        required=REQUIRED,
        basis=catalog.get("fbxMaps", {}).get(sig, {}).get("basis", "auto"),
        nodes=[
            dict(
                id=i,
                name=n["name"] or f"#{i}",
                parent=n["parent"],
                joint=n["joint"],
                bone=i in sk.joints,
                bound="bind" in n,
                position=sk.positions[i].tolist(),
            )
            for i, n in enumerate(sk.nodes)
            if i
        ],
        takes=[
            dict(
                id=i,
                name=t["name"] or f"Take {i + 1}",
                start=round(min(c[2][0] for c in t["curves"]) * info["fps"], 6),
                end=round(max(c[2][-1] for c in t["curves"]) * info["fps"], 6),
            )
            for i, t in enumerate(info["takes"])
            if t["active"]
        ],
    )


def actor_model(actor):
    with gzip.open(lib.actor_dir(actor) / "model.json.gz") as fh:
        return json.load(fh)


def match_actor(sk, model, roles):
    """Exact playback needs both matching identities and matching bind offsets.

    A clavicle may have been reparented to the chest by the custom rig. Allow
    ancestor contraction only when the offsets still agree in target space.
    """
    lookup = {}
    for i, n in enumerate(sk.nodes):
        name = clean(n["name"])
        lookup[name] = i if name not in lookup else None
    ids = [lookup.get(clean(b["name"])) for b in model["bones"]]
    # Some exporters rename just the outer root to the scene or file name.
    # Only accept the sole root above an otherwise fully named hierarchy.
    # Its descendants must still pass all ancestry, offset and scale tests.
    missing = [i for i, j in enumerate(ids) if j is None]
    if len(missing) == 1 and model["bones"][missing[0]]["parent"] == -1:
        top = missing[0]
        children = [ids[i] for i, b in enumerate(model["bones"]) if b["parent"] == top]
        parents = {sk.parent[j] for j in children}
        if len(parents) == 1:
            root = next(iter(parents))
            if root > 0 and sk.parent[root] == 0 and sk.nodes[root]["joint"]:
                ids[top] = root
    if not all(ids) or len(set(ids)) != len(ids):
        return
    chains = model["chains"]
    for side in SIDES:
        for part, names in (
            ("arm", ("upperarm", "forearm", "wrist")),
            ("leg", ("thigh", "calf", "foot")),
        ):
            chain = chains.get(part + "_" + side, [])
            if [ids[j] for j in chain[:3]] != [roles[k + "_" + side] for k in names]:
                return
    if ids[chains["body"][0]] != roles["hips"]:
        return
    parents = [b["parent"] for b in model["bones"]]
    if any(p >= 0 and not sk.between(ids[p], ids[i]) for i, p in enumerate(parents)):
        return
    src = np.array(
        [sk.nodes[i].get("bind", sk.nodes[i]["rest"]) for i in ids], dtype=float
    )
    if np.min(src[:, 7:]) < 1e-7:
        return
    base = np.asarray(model["base"]).reshape(-1, 10)
    loc = to_local(src, parents)
    check = [i for i, j in enumerate(ids) if j not in sk.paths[roles["hips"]]]
    if (
        not check
        or np.max(abs(loc[check, :3] - base[check, :3])) > 0.003
        or np.max(abs(loc[:, 7:] - base[:, 7:])) > 0.001
    ):
        return
    return ids


def calibration(sk, model, roles):
    """Recover the bind axes after a rename by checking anatomical offsets.

    Do not decide this by height alone. Verify the local positions (including
    direction) of every matched link and knuckle, in the parent joint frame.
    This is a reference-pose match only, not a direct playback shortcut.
    """
    chains, digits = sk.resolve(roles)
    pairs, links = {}, []
    for part, source in chains.items():
        if not source:
            continue
        dst = head_chain(model) if part == "head" else model["chains"].get(part, [])
        if len(source) > len(dst) or (part == "body" and len(source) != len(dst)):
            return
        other = dst[-len(source) :] if part == "head" else dst[: len(source)]
        pairs.update(zip(source, other))
        if part.startswith(("arm_", "leg_")) or part == "body":
            links.extend(zip(source, source[1:]))
    for side in SIDES:
        links.append((roles["hips"], roles["thigh_" + side]))
        key = "hand_" + side
        dst = model.get("digits", {}).get(key, [])
        for k, src in enumerate(digits[key]):
            if not src:
                continue
            if k >= len(dst) or len(src) > len(dst[k]):
                return
            pairs.update(zip(src, dst[k]))
            links.append((roles["wrist_" + side], src[0]))
            links.extend(zip(src, src[1:]))
    if len(links) < 10:
        return
    src = np.asarray([n["rest"] for n in sk.nodes], dtype=float)
    dst = reference(model, "base")
    start = np.asarray([i for i, j in links])
    end = np.asarray([j for i, j in links])

    def offsets(values, a, b):
        return rotate(inv(values[a, 3:7]), values[b, :3] - values[a, :3])

    actual = offsets(src, start, end)
    expected = offsets(dst, [pairs[i] for i in start], [pairs[j] for j in end])
    if np.all(length(actual - expected) < 0.002 + 0.0003 * length(expected)):
        return pairs


def fit_score(sk, roles, field):
    """Assess whether a fallback pose is plausibly upright, not a collapsed zero pose."""
    pts = {
        k: np.array(sk.nodes[i].get(field, sk.nodes[i]["rest"])[:3])
        for k, i in roles.items()
    }
    up = np.array([0.0, 1.0, 0.0])
    orientation = []
    for side in SIDES:
        hip, knee, ankle = (pts[k + "_" + side] for k in ("thigh", "calf", "foot"))
        orientation.extend([unit(hip - knee) @ up, unit(knee - ankle) @ up])
    if "head" in pts:
        orientation.extend([unit(pts["head"] - pts["hips"]) @ up] * 2)
    return float(np.mean(orientation))


def basis_for(sk, roles, request, catalog):
    complete = all("bind" in sk.nodes[roles[k]] for k in REQUIRED)
    if request == "bind" and not complete:
        raise ValueError("FBX 没有完整的蒙皮绑定姿势，请选自动或文件默认姿势")
    if request == "zero" and "zero" not in sk.nodes[roles["hips"]]:
        raise ValueError("此 FBX 无法读取关节预旋转")
    if request != "auto":
        return request, None
    if complete:
        return "bind", None
    names = {clean(n["name"]) for n in sk.nodes}
    rig = humanoid()
    if all(b["name"] in names for b in rig["bones"]) and match_actor(sk, rig, roles):
        return "standard", None
    # Only consult this catalog's read-only, revisioned character snapshots.
    for a in catalog["characters"].values():
        if a.get("archived") or not (lib.actor_dir(a) / "model.json.gz").is_file():
            continue
        try:
            model = actor_model(a)
            exact = all(
                clean(b["name"]) in names for b in model["bones"]
            ) and match_actor(sk, model, roles)
            if exact or calibration(sk, model, roles):
                return "actor", dict(id=a["id"], revision=a["revision"])
        except (OSError, KeyError, ValueError):
            continue
    if "zero" in sk.nodes[roles["hips"]] and fit_score(sk, roles, "zero") > max(
        0.93, fit_score(sk, roles, "rest") + 0.045
    ):
        return "zero", None
    return "rest", None


def automatic_frame(raw, take, first, times, roles, sk):
    """Without a bind, avoid treating a turned, crouching default as neutral."""
    rest = fit_score(sk, roles, "rest")
    if rest > 0.935:
        return None
    samples = np.unique(
        np.rint(np.linspace(0, len(times) - 1, min(len(times), 128))).astype(int)
    )
    keys = list(roles)
    at = first + np.asarray(times)[samples]
    frames = reader(raw, take, [roles[k] for k in keys], at)
    pts = {k: frames[:, i, :3] for i, k in enumerate(keys)}
    vertical, feet = [], []
    for side in SIDES:
        leg = [pts[k + "_" + side] for k in ("thigh", "calf", "foot")]
        vertical.extend(unit(a - b)[:, 1] for a, b in zip(leg, leg[1:]))
        feet.append(pts.get("toe_" + side, leg[2])[:, 1])
    if "head" in pts:
        vertical.extend([unit(pts["head"] - pts["hips"])[:, 1]] * 2)
    span = np.median(length(pts["thigh_L"] - pts["calf_L"])) + 1e-6
    # Prefer a bilateral stance over a straighter frame in mid-jump.
    scores = np.mean(vertical, axis=0)
    scores -= np.clip((np.max(feet, axis=0) - np.min(feet)) / span, 0.0, 1.0) * 0.22
    best = int(np.argmax(scores))
    if scores[best] > rest + 0.055:
        return float(at[best])
    return None


def relevant(sk, roles):
    # Exclude cameras, props and any other character in this file. Root-motion
    # curves can live on a non-joint ancestor of the pelvis.
    hips = roles["hips"]
    upper = sk.torso_branch(hips)
    ids = {i for i in sk.joints if hips in sk.paths[i] or upper in sk.paths[i]}
    for joint in roles.values():
        ids.update(sk.paths[joint][1:])
    return ids


def channels(info, take, ids):
    return [c for c in info["takes"][take]["curves"] if c[0] in ids]


def timing(curves, fps):
    authored = sorted({t for c in curves for t in c[2]})
    if len(authored) < 2:
        return
    start, stop = authored[0], authored[-1]
    duration = stop - start
    lib.require(
        1e-6 < duration <= 600 and len(authored) <= MAX_TIMES,
        "FBX 动作过长或时间点过多，请拆为不超过 10 分钟的片段",
    )
    # Preview times only. Keep fractional authored keys, plus one-sided values
    # around held segments. The source file and key list stay byte-exact.
    rate = max(60, min(120, fps))
    instants = {t - start for t in authored}
    for k in range(1, math.ceil(duration * rate)):
        t = k / rate
        if t < duration - 1e-8:
            instants.add(round(t, 10))
    for _, _, times, steps in curves:
        for j in steps:
            d = min(1e-6, (times[abs(j)] - times[abs(j) - 1]) / 4)
            t = times[j] - d if j > 0 else times[-j - 1] + d
            instants.add(round(t - start, 10))
    # FBX ticks and decimal rates such as 29.97 can differ by a few nanoseconds.
    out = []
    exact = {t - start for t in authored}
    for t in sorted(instants):
        if out and t - out[-1] < 1e-8:
            if t in exact:
                out[-1] = t
        else:
            out.append(t)
    lib.require(len(out) <= MAX_TIMES, "FBX 预览时间点过多，请分段上传")
    out[0], out[-1] = 0.0, duration
    return start, [t - start for t in authored], out


def describe(raw, catalog, config=None, *, scene=None):
    """Return one independent entry per animated take. No catalog writes here."""
    if config is None:
        config = {}
    lib.require(isinstance(config, dict), "FBX 导入参数无效")
    info, sk, sig, roles, method = scene or read_scene(raw, catalog)
    preset = catalog.get("fbxMaps", {}).get(sig, {})
    basis = config.get("basis", preset.get("basis", "auto"))
    lib.require(isinstance(basis, str) and basis in BASIS, "参考姿势类型无效")
    if "roles" in config:
        lib.require(sig == config.get("skeleton"), "文件骨架已改变，请重新匹配")
        roles, method = config["roles"], "manual"
    if method == "multiple":
        raise lib.MappingRequired("FBX 包含多套人物骨架，请指定要使用的角色")
    lib.require(isinstance(roles, dict), "部位映射无效")
    automatic_parent = center_parent(sk, roles)
    parent = config.get(
        "centerParent",
        preset.get("centerParent", automatic_parent)
        if method == "preset"
        else automatic_parent,
    )
    try:
        errors = errors_for(sk, roles, parent)
        if errors:
            raise ValueError(next(iter(errors.values())))
        chains, fingers = sk.resolve(roles)
        for side in SIDES:
            for kind in ("arm_", "leg_"):
                points = sk.positions[chains[kind + side][:3]]
                lib.require(
                    np.min(length(np.diff(points, axis=0))) > 1e-5,
                    "映射到的肢体关节重叠，请检查辅助骨和参考姿势",
                )
    except ValueError as e:
        if method == "manual":
            raise
        raise lib.MappingRequired("未能确认人形关节，请在「FBX 骨骼映射」中检查") from e
    base_pose, actor = basis_for(sk, roles, basis, catalog)
    ids = relevant(sk, roles)
    choice = config.get("take", -1)
    lib.require(
        type(choice) is int and -1 <= choice < len(info["takes"]), "所选动画段不存在"
    )
    raw_key = hashlib.sha256(raw).hexdigest()[:24]
    size = sum(len(chain) for chain in chains.values()) + sum(
        len(chain) for digits in fingers.values() for chain in digits
    )
    count = sum(len(f) >= 2 for hand in fingers.values() for f in hand)
    warnings = []
    if method == "hierarchy":
        warnings.append("按层级和位置推断，请核对左右与手指")
    if count < 10:
        warnings.append(f"识别到 {count}/10 条指链，缺失的手指沿用目标角色的参考姿势")
    if any(len(chains["leg_" + s]) < 4 for s in SIDES):
        warnings.append("缺少脚趾关节，脚底接触将通过脚踝估算")
    if "head" not in roles:
        warnings.append("未匹配头部，头部将跟随上级关节")
    result = []
    for i, take in enumerate(info["takes"]):
        if (choice >= 0 and choice != i) or ids.isdisjoint(take["active"]):
            continue
        curves = channels(info, i, ids)
        stamps = timing(curves, info["fps"])
        if not stamps:
            continue
        first, authored, times = stamps
        lib.require(len(times) * size <= MAX_SAMPLES, "FBX 动作过长，请分段上传")
        name = take["name"].strip()[:72] or f"Take {i + 1}"
        pose, pose_time = base_pose, None
        if basis == "frame":
            frame = config.get("frame")
            lib.require(
                type(frame) in (int, float) and math.isfinite(frame), "请输入参考帧"
            )
            pose_time = frame / info["fps"]
            lib.require(
                first - 1e-6 <= pose_time <= first + authored[-1] + 1e-6,
                "参考帧超出动画段范围",
            )
        if basis == "auto" and pose == "rest":
            pose_time = automatic_frame(raw, i, first, times, roles, sk)
            if pose_time is not None:
                pose = "frame"
        # Do not register an unusable clip and leave every character with a
        # failed job. Evaluate the selected pose and representative transforms
        # before committing a new record, including animation of parent scale.
        if (
            not result
            or pose_time is not None
            or pose == "first"
            or any(c[1] >= 6 for c in curves)
        ):
            checks = [first, first + authored[-1] / 2, first + authored[-1]]
            if pose_time is not None:
                checks.append(pose_time)
            reader(raw, i, sorted(roles.values()), sorted(set(checks)))
        pose_label = NAMES.get(pose)
        if pose == "frame":
            pose_label = (
                "自动选帧" if basis == "auto" else "指定帧"
            ) + f" · {pose_time * info['fps']:.3f} f"
        notes = list(warnings)
        if pose not in ("actor", "bind", "standard"):
            notes.append("使用" + pose_label + "作为参考，请核对身体朝向与起始姿态")
        options = dict(
            source=raw_key, take=i, roles=roles, pose=pose, poseTime=pose_time
        )
        # Catalog contents may change between imports. A different available
        # reference actor alone must not turn the same upload into a new clip.
        identity = dict(source=raw_key, take=i, roles=roles, basis=basis)
        if parent != automatic_parent:
            identity["centerParent"] = parent
        if basis == "frame":
            identity["frame"] = pose_time
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[
            :24
        ]
        detail = dict(
            **options,
            centerParent=parent,
            skeleton=sig,
            method=method,
            methodLabel=METHOD[method],
            poseLabel=pose_label,
            actor=actor,
            takeName=name,
            takeCurves=len(take["curves"]),
            takeKeys=sum(len(c[2]) for c in take["curves"]),
            digits=count,
            warnings=notes,
            ascii=info["ascii"],
            first=first,
            basis=basis,
        )
        meta = dict(
            sourceFormat="fbx",
            fbx=detail,
            times=authored,
            fps=info["fps"],
            start=round(first * info["fps"], 7),
            duration=authored[-1],
            frames=round(authored[-1] * info["fps"], 5),
            events=[],
            controls=size,
            standard=False,
            curves=len(curves),
            keys=sum(len(c[2]) for c in curves),
            version=f"FBX {info['version']}",
        )
        result.append((key, meta))
    lib.require(result, "此角色没有可播放的骨骼关键帧，检查动画段或导出设置")
    save = (
        dict(
            roles=roles,
            centerParent=parent,
            basis=basis if basis != "frame" else "auto",
        )
        if method == "manual" and config.get("remember") is True
        else None
    )
    return result, save


def reference_for(sk, detail, ids, first):
    basis = detail["pose"]
    if basis == "first":
        return first.copy()
    poses = np.array([n.get(basis, n["rest"]) for n in sk.nodes], dtype=float)
    if basis in ("actor", "standard"):
        model = humanoid() if basis == "standard" else actor_model(detail["actor"])
        matched = match_actor(sk, model, detail["roles"])
        if matched:
            poses[matched] = reference(model, "base")
        else:
            pairs = calibration(sk, model, detail["roles"])
            lib.require(pairs, "源角色的绑定缓存无法匹配，请重新选择 FBX 参考姿势")
            poses[list(pairs)] = reference(model, "base")[list(pairs.values())]
    if basis == "bind":
        # Some leaves or unskinned parents have no cluster. Preserve their
        # *local* defaults under the nearest parent with a real bind matrix.
        from fbx_math import mul

        local = to_local(
            np.array([n["rest"] for n in sk.nodes], dtype=float), sk.parent
        )
        for i, n in enumerate(sk.nodes):
            if "bind" not in n and i > 0:
                parent = poses[sk.parent[i]]
                poses[i, :3] = parent[:3] + rotate(
                    parent[3:7], local[i, :3] * parent[7:]
                )
                poses[i, 3:7] = mul(parent[3:7], local[i, 3:7])
                poses[i, 7:] = parent[7:] * local[i, 7:]
    data = poses[ids]
    data[:, 3:7] = unit(data[:, 3:7])
    validate_transforms(data)
    return data


def exact_source(sk, detail, ids):
    """Optional lossless channel for identity playback, including twist helpers.

    Keep only this actor's branch. Cross-skeleton playback and the canonical
    mannequin never read these motion samples.
    """
    lookup = {i: j for j, i in enumerate([0, *ids])}
    nodes = []
    for i in lookup:
        node = sk.nodes[i]
        pose = node.get("bind", node["rest"])
        nodes.append(
            dict(
                name=node["name"],
                joint=node["joint"],
                rest=pose,
                parent=lookup.get(node["parent"], -1),
            )
        )
    roles = {k: lookup[i] for k, i in detail["roles"].items()}
    return dict(nodes=nodes, roles=roles)


def standardize(raw, record, scene=None):
    detail = record["fbx"]
    lib.require(
        hashlib.sha256(raw).hexdigest()[:24] == detail["source"], "FBX 源文件校验失败"
    )
    if scene is None:
        info = reader(raw)
        sk = Skeleton(info["nodes"])
    else:
        info, sk = scene[:2]
    roles, take = detail["roles"], detail["take"]
    chains, digits = sk.resolve(roles)
    branch = sorted(relevant(sk, roles))
    curves = channels(info, take, set(branch))
    start, authored, times = timing(curves, info["fps"])
    times = np.asarray(times, dtype=float)
    ids = sorted(
        {i for row in chains.values() for i in row}
        | {i for hand in digits.values() for finger in hand for i in finger}
    )
    slots = {i: j for j, i in enumerate(ids)}
    compact = {k: [slots[i] for i in v] for k, v in chains.items()}
    fingers = {k: [[slots[i] for i in f] for f in v] for k, v in digits.items()}
    extra = detail.get("centerParent", center_parent(sk, roles))
    ground = travel_root(sk, roles, extra)
    stamp = times + start
    # Include a manually picked reference in the same correction pass.
    # It is a probe only and does not become a preview time or an output key.
    ref = None
    probe = False
    if detail["pose"] == "frame":
        ref_time = detail["poseTime"]
        ref = int(np.argmin(abs(stamp - ref_time)))
        if abs(stamp[ref] - ref_time) > 1e-8:
            ref = int(np.searchsorted(stamp, ref_time))
            stamp = np.insert(stamp, ref, ref_time)
            probe = True
    exact = (
        detail["basis"] == "auto"
        and extra == center_parent(sk, roles)
        and (detail["method"] not in ("manual", "preset") or roles == sk.automatic()[0])
        and len(branch) <= 1024
        and len(branch) * len(stamp) <= MAX_SAMPLES
    )
    if exact:
        try:
            all_frames = reader(raw, take, branch, stamp)
        except ValueError:
            # An unrelated accessory with zero scale must not invalidate
            # the humanoid channels. They are re-checked separately below.
            exact = False
    # Only mapped anatomical rotations are candidates. Do not touch the
    # pelvis trajectory, props or unrelated helpers, even on an exact match.
    anatomy = set(ids) - {roles["hips"]}
    sampled = branch
    if not exact:
        # Some limbs contain an unmapped helper between anatomical joints.
        # Include its orientation to measure the real joint-local arc.
        sampled = sorted(set(ids) | {sk.parent[i] for i in anatomy if sk.parent[i] > 0})
        if len(sampled) > 1024 or len(sampled) * len(stamp) > MAX_SAMPLES:
            sampled = ids
        try:
            all_frames = reader(raw, take, sampled, stamp)
        except ValueError:
            if sampled == ids:
                raise
            sampled = ids
            all_frames = reader(raw, take, ids, stamp)
    repairs = repair_rotations(
        sk, curves, sampled, all_frames, stamp, info["fps"], anatomy
    )
    positions = {i: j for j, i in enumerate(sampled)}
    frames = all_frames[:, [positions[i] for i in ids]]
    root = None
    if ground:
        root = (
            all_frames[:, positions[ground], :3]
            if ground in positions
            else reader(raw, take, [ground], stamp)[:, 0, :3]
        )
    if ref is not None:
        neutral = frames[ref].copy()
        if probe:
            frames = np.delete(frames, ref, axis=0)
            if root is not None:
                root = np.delete(root, ref, axis=0)
    else:
        neutral = reference_for(sk, detail, ids, frames[0])
    if root is None:
        root = np.zeros((len(times), 3))
    header, tracks = standard.normalize(
        compact, fingers, neutral, frames, times, root, info["fps"], authored
    )
    if exact:
        header["exact"] = exact_source(sk, detail, branch)
        tracks["exact"] = all_frames.astype("<f4")
    descriptor, data = standard.pack(record["id"], header, tracks)
    descriptor["interpolation"] = lib.INTERPOLATION
    if repairs:
        descriptor["rotationRepairs"] = repairs
    return descriptor, data


def cached(record):
    detail = record.get("canonical", {})
    if detail.get("format") != lib.STANDARD:
        return
    try:
        data = lib.standard_path(record["id"]).read_bytes()
    except FileNotFoundError:
        return
    if (
        len(data) == detail["bytes"]
        and hashlib.sha256(data).hexdigest() == detail["sha256"]
    ):
        return data


def import_file(raw, name, category, config):
    # Serialize costly normalization but leave browsing and native clips free.
    # Stage all takes on disk. A bad take must not publish a partial library.
    with CONVERT, tempfile.TemporaryDirectory(dir=lib.DATA) as folder:
        db = lib.read(lib.DB)
        scene = read_scene(raw, db)
        entries, preset = describe(raw, db, config, scene=scene)
        staged = {}
        for key, meta in entries:
            previous = db["motions"].get(key)
            if (
                previous
                and not lib.needs_rotation_scan(previous)
                and cached(previous) is not None
            ):
                continue
            row = previous or dict(id=key, **meta)
            descriptor, data = standardize(raw, row, scene)
            file = Path(folder) / key
            file.write_bytes(data)
            staged[key] = (descriptor, file)
        return lib.register_import(raw, name, category, config, entries, preset, staged)


def ensure_standard(record, raw=None, *, upgrade=False):
    """Upgrade an older FBX or repair a missing derived file from its original."""

    def usable(row):
        if upgrade and lib.needs_rotation_scan(row):
            return None
        return cached(row)

    data = usable(record)
    if data is not None:
        return record, data
    with CONVERT:
        key = record["id"]
        current = lib.read(lib.DB)["motions"].get(key)
        if current:
            record = current
            data = usable(record)
            if data is not None:
                return record, data
        if raw is None:
            raw = lib.motion_path(record).read_bytes()
        descriptor, data = standardize(raw, record)
        if current:
            with lib.LOCK:
                db = lib.read(lib.DB)
                record = db["motions"][key]
                if cached(record) != data:
                    lib.atomic(lib.standard_path(key), data)
                record.update(standard=True, canonical=descriptor)
                lib.atomic(lib.DB, db)
        else:
            record = dict(record, standard=True, canonical=descriptor)
        return record, data


def preview(raw, record, model=None):
    """Load the shared motion. Supplying no actor previews the standard rig."""
    if raw is not None:
        lib.require(
            hashlib.sha256(raw).hexdigest()[:24] == record["fbx"]["source"],
            "FBX 源文件校验失败",
        )
    record, data = ensure_standard(record, raw)
    detail = record["fbx"]
    with standard.archive(record, data) as tracks:
        header = standard.manifest(record, tracks)
        canonical = model is None
        if canonical:
            model = header["rig"]
        parents = [b["parent"] for b in model["bones"]]
        times = tracks["times"].tolist()
        lib.require(
            canonical or len(times) * len(parents) <= MAX_SAMPLES,
            "目标骨架预览过大，请分段上传",
        )
        exact = header.get("exact")
        ids = None
        if exact and (not canonical or detail["pose"] == "standard"):
            ids = match_actor(Skeleton(exact["nodes"]), model, exact["roles"])
        if ids and model.get("version") == "FBX":
            # A bind facing the opposite way must use the normalized reference.
            from fbx_retarget import facing
            table = model["chains"]
            if facing(table, reference(model, "base")[:, :3]) @ facing(table, reference(model)[:, :3]) < .999:
                ids = None
        if ids:
            frames = tracks["exact"][:, np.asarray(ids) - 1].astype(float)
            frames[..., 3:7] = unit(frames[..., 3:7])
            poses = to_local(frames, parents)
            notes = ["同骨架，使用随标准动作保留的原始关节变换"]
            stats = dict(method="direct", bones=len(ids))
        else:
            poses, stats = standard.retarget(header, tracks, model)
            notes = [
                detail["methodLabel"] + " · " + detail["poseLabel"] + " → 标准骨架 A1",
                *detail["warnings"],
            ]
            if stats.get("unreachable"):
                notes.append("部分手腕支撑点超出目标臂长，已限制伸展，请检查接触位置")
    validate_transforms(poses)
    return dict(
        format="motion-studio-preview-1",
        times=times,
        notes=notes,
        boneCount=len(parents),
        handPins=stats.pop("pins", []),
        toePins=stats.pop("toePins", []),
        solved=dict(source="fbx", standard=lib.STANDARD, **stats),
        values=base64.b64encode(poses.astype("<f4").tobytes()).decode("ascii"),
    )


def write_preview(record, model, destination):
    data = preview(None, record, model)
    encoded = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
    lib.atomic(destination, gzip.compress(encoded, compresslevel=4))
