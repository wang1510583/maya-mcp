"""Catalog lookups, selection-only hand-off and numeric rig validation.

Explicit exports to a connected Maya panel use the separate maya_delivery queue.
"""

import hashlib
import json
import math
import secrets
import time

import library as lib


SELECTION_TTL = 15 * 60
_latest = {}


def motion(key):
    row = lib.read(lib.DB)["motions"][lib.identifier(key)]
    lib.require(not row.get("archived"), "动作已移入回收站，请先恢复")
    return row


def notification(key):
    """Validate a catalog ID without publishing it to any other receiver."""
    row = motion(key)
    return dict(id=row["id"], token=secrets.token_hex(12), at=time.time())


def send(key):
    global _latest
    with lib.LOCK:
        _latest = notification(key)
        return {"ok": True}


def selection():
    with lib.LOCK:
        return _latest.copy() if time.time() - _latest.get("at", 0) < SELECTION_TTL else {}


def native(key):
    row = motion(key)
    lib.require(row.get("sourceFormat") != "fbx", "请选择原生控制器动作")
    raw = lib.motion_path(row).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    lib.require(sha[:24] == key, "原生动作校验失败，请检查库文件")
    clip = json.loads(raw)
    lib.describe(clip)
    profile = lib.MOTIONS / ".rigprofiles" / (sha + ".json")
    if "sourceProportions" not in clip and profile.is_file():
        companion = lib.read(profile)
        lib.require(companion.get("sha256") == sha, "旧版动作比例文件校验失败")
        clip["sourceProportions"] = companion["sourceProportions"]
    return clip


def target(obj):
    """Only accept a bounded numeric reference rig. Never accept mesh data or paths."""
    error = "Maya 参考骨架数据无效"
    bones = obj["bones"]
    lib.require(isinstance(bones, list) and 1 <= len(bones) <= 512, error)

    def index(i):
        return type(i) is int and 0 <= i < len(bones)

    def numbers(items, count):
        return (
            isinstance(items, list)
            and len(items) == count
            and all(
                type(v) in (float, int) and math.isfinite(v) and abs(v) < 1e8
                for v in items
            )
        )

    for i, bone in enumerate(bones):
        lib.require(
            type(bone["parent"]) is int
            and -1 <= bone["parent"] < i
            and isinstance(bone["name"], str)
            and len(bone["name"]) <= 512,
            error,
        )
    parts = obj["chains"]
    lib.require(all(isinstance(m, dict) for m in (parts, obj["digits"], obj["soles"])), error)
    for chain in parts.values():
        lib.require(
            isinstance(chain, list)
            and len(chain) <= len(bones)
            and all(index(i) for i in chain)
            and len(set(chain)) == len(chain),
            error,
        )
    for hand in obj["digits"].values():
        lib.require(isinstance(hand, list) and len(hand) <= 5, error)
        for finger in hand:
            lib.require(
                isinstance(finger, list)
                and len(finger) <= 12
                and all(index(i) for i in finger),
                error,
            )
    for foot in obj["soles"].values():
        lib.require(isinstance(foot, list) and len(foot) <= 4, error)
        for point in foot:
            lib.require(
                index(point["index"])
                and numbers(point["point"], 3)
                and numbers([point["floor"]], 1),
                error,
            )
    reference = obj["reference"]
    lib.require(numbers(reference, 10 * len(bones)), error)
    for i in range(0, len(reference), 10):
        lib.require(
            min(reference[i + 7 : i + 10]) > 1e-6
            and abs(sum(q * q for q in reference[i + 3 : i + 7]) - 1) < 0.0001,
            error,
        )
    return dict(
        bones=bones,
        chains=parts,
        digits=obj["digits"],
        soles=obj["soles"],
        reference=reference,
        base=reference,
        meshes=[],
    )


def layout(key):
    """Give Maya the source chain lengths, not the size of the A1 mannequin."""
    row=motion(key)
    lib.require(row.get("sourceFormat")=="fbx", "请选择 FBX 骨骼动作")
    importer=lib.fbx_importer()
    row, raw=importer.ensure_standard(row)
    with importer.standard.archive(row,raw) as tracks:
        header=importer.standard.manifest(row,tracks)
        return dict(active=header["active"], fingers=header["fingers"])


def solve(obj):
    row = motion(obj["id"])
    lib.require(row.get("sourceFormat") == "fbx", "请选择 FBX 骨骼动作")
    return lib.fbx_importer().preview(None, row, target(obj["model"]))
