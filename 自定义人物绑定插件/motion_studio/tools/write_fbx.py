"""Write a new, skeleton-only FBX from the web player's resolved joint poses.

This worker creates only scratch nodes. Controller animation is never converted
or overwritten. All Maya names originate in a locally registered actor.
"""

from array import array
import json
from pathlib import Path
import base64
import re
import math

import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma
import maya.cmds as c
import maya.mel as mel


def export(job):
    data = json.loads(Path(job["input"]).read_bytes())
    frames = data["frames"]
    items = data["bones"]
    floats = array("f")
    floats.frombytes(base64.b64decode(data["values"]))
    c.loadPlugin("fbxmaya", quiet=True)
    c.currentUnit(
        linear="cm",
        angle="deg",
        time={24: "film", 25: "pal", 30: "ntsc", 48: "show", 50: "palf", 60: "ntscf"}[
            data["fps"]
        ],
    )
    c.playbackOptions(
        minTime=0, maxTime=frames - 1, animationStartTime=0, animationEndTime=frames - 1
    )
    times = om.MTimeArray([om.MTime(i, om.MTime.uiUnit()) for i in range(frames)])
    joints = []
    attrs = (
        ["translate" + x for x in "XYZ"]
        + ["rotate" + x for x in "XYZ"]
        + ["scale" + x for x in "XYZ"]
    )
    for i, item in enumerate(items):
        name = re.sub(
            r"[^\w]+", "_", item["name"].replace(" ", "FBXASC032").split(":")[-1]
        )
        if not name or name[0].isdigit():
            name = "joint_" + name
        parent = {"parent": joints[item["parent"]]} if item["parent"] != -1 else {}
        j = c.createNode("joint", name=name, skipSelect=True, **parent)
        j = c.ls(j, long=True)[0]
        c.setAttr(j + ".segmentScaleCompensate", 0)
        joints.append(j)
        rows = []
        prev = None
        for f in range(frames):
            k = (f * len(items) + i) * 10
            x, y, z, qx, qy, qz, qw, sx, sy, sz = floats[k : k + 10]
            q = om.MQuaternion(qx, qy, qz, qw)
            e = q.normal().asEulerRotation()
            if prev is not None:
                e = e.closestSolution(prev)
            prev = e
            rows.append([x, y, z, e.x, e.y, e.z, sx, sy, sz])
        for k, col in enumerate(zip(*rows)):
            attr = j + "." + attrs[k]
            rotation = 3 <= k < 6
            if max(col) - min(col) < 1e-7:
                c.setAttr(attr, math.degrees(col[0]) if rotation else col[0])
                continue
            sel = om.MSelectionList()
            sel.add(attr)
            fn = oma.MFnAnimCurve()
            fn.create(sel.getPlug(0))
            fn.addKeys(
                times,
                om.MDoubleArray(col),
                oma.MFnAnimCurve.kTangentLinear,
                oma.MFnAnimCurve.kTangentLinear,
                False,
            )
    c.currentTime(0)
    c.select(joints, r=True)
    mel.eval(
        "FBXResetExport; FBXExportBakeComplexAnimation -v false; FBXExportCameras -v false; FBXExportLights -v false; FBXExportInputConnections -v false;"
    )
    dest = Path(job["export"]).resolve()
    if dest.exists():
        raise ValueError("导出编号已存在。")
    c.file(
        str(dest).replace("\\", "/"),
        type="FBX export",
        exportSelected=True,
        force=False,
        options="v=0;",
    )
