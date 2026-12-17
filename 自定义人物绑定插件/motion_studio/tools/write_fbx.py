"""Write a new, skeleton-only FBX from the web player's resolved joint poses.

This worker creates only scratch nodes. Controller animation is never converted
or overwritten. The skeleton comes from the local actor or the fixed A1 rig.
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

from curve_fit import fitted_order, slopes


def fit_handles(samples, index, rows, order):
    """Use two in-between FK solutions for the shape of each cubic segment.

    No keys are placed at these times. Each Euler triple is resolved on the
    branch of the two integer keys to keep turns through +/-180 continuous.
    """
    if samples is None or index not in samples[0]:
        return
    bones, values, probes = samples
    size = len(bones) * 7
    column = bones.index(index) * 7
    handles = []
    for frame, (a, b) in enumerate(zip(rows, rows[1:])):
        points = []
        for step, t in enumerate(probes[frame]):
            k = (2 * frame + step) * size + column
            x, y, z, *q = values[k : k + 7]
            expected = om.MEulerRotation(
                *(u + (v - u) * t for u, v in zip(a[3:6], b[3:6])), order
            )
            e = (
                om.MQuaternion(*q)
                .normal()
                .asEulerRotation()
                .reorder(order)
                .closestSolution(expected)
            )
            points.append([x, y, z, e.x, e.y, e.z])
        handles.append(
            [
                slopes(u, v, x, y, i >= 3, *probes[frame])
                for i, (u, v, x, y) in enumerate(zip(a, b, *points))
            ]
        )
    return handles


def add_fitted_keys(fn, times, col, handles, axis, fps):
    slopes_by_interval = [h[axis] for h in handles]
    outgoing = [pair[0] for pair in slopes_by_interval]
    incoming = [pair[1] for pair in slopes_by_interval]
    outgoing.append(incoming[-1])
    incoming.insert(0, outgoing[0])
    unit_time = om.MDoubleArray([1.0 / fps] * len(col))
    kind = om.MIntArray([oma.MFnAnimCurve.kTangentFixed] * len(col))
    fn.addKeysWithTangents(
        times,
        om.MDoubleArray(col),
        tangentInTypeArray=kind,
        tangentOutTypeArray=kind,
        tangentInXArray=unit_time,
        tangentOutXArray=unit_time,
        tangentInYArray=om.MDoubleArray(incoming),
        tangentOutYArray=om.MDoubleArray(outgoing),
        tangentsLockedArray=[False] * len(col),
        weightsLockedArray=[False] * len(col),
        convertUnits=False,
    )


def export(job):
    data = json.loads(Path(job["input"]).read_bytes())
    frames = data["frames"]
    items = data["bones"]
    floats = array("f")
    floats.frombytes(base64.b64decode(data["values"]))
    samples = None
    if frames > 1 and data.get("guides"):
        points = array("f")
        points.frombytes(base64.b64decode(data["guides"]["values"]))
        samples = data["guides"]["bones"], points, data["guides"]["times"]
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
        order = (
            fitted_order(floats, frames, len(items), i)
            if samples and i in samples[0]
            else 0
        )
        if order:
            c.setAttr(j + ".rotateOrder", order)
        rows = []
        prev = None
        for f in range(frames):
            k = (f * len(items) + i) * 10
            x, y, z, qx, qy, qz, qw, sx, sy, sz = floats[k : k + 10]
            q = om.MQuaternion(qx, qy, qz, qw)
            e = q.normal().asEulerRotation()
            if order:
                e.reorderIt(order)
            if prev is not None:
                e = e.closestSolution(prev)
            prev = e
            rows.append([x, y, z, e.x, e.y, e.z, sx, sy, sz])
        handles = fit_handles(samples, i, rows, order)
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
            if handles and k < 6:
                add_fitted_keys(fn, times, col, handles, k, data["fps"])
                continue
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
