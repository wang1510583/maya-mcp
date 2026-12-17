"""Receive immutable character FBX assets. No scene open or rig reconstruction."""

import base64
import hashlib
from pathlib import Path
import re
import tempfile

import maya.cmds as c
import maya.mel as mel

from . import studio_client as client


IMAGES = {".png", ".jpg", ".jpeg", ".tga", ".tiff", ".tif", ".bmp", ".exr",
          ".iff", ".hdr", ".dds", ".webp", ".tx", ".tiled", ".psd"}


def _decode(blob, digest):
    if (not isinstance(digest, str) or not re.fullmatch("[a-fA-F0-9]{64}", digest)
            or not isinstance(blob, str) or not 0 < len(blob) <= 4 * ((client.LIMIT + 2) // 3)):
        raise ValueError("角色文件大小或校验信息无效。")
    raw = base64.b64decode(blob, validate=True)
    if not 0 < len(raw) <= client.LIMIT or hashlib.sha256(raw).hexdigest() != digest.lower():
        raise ValueError("角色文件内容校验失败，请重新导出。")
    return raw


def _files(job, payload):
    if (not job["filename"].lower().endswith(".fbx") or job["sha256"] != payload["sha256"]):
        raise ValueError("角色 FBX 文件已变化，请重新导出。")
    raw = _decode(payload["data"], job["sha256"])
    images = payload.get("textures", [])
    if not isinstance(images, list) or len(images) > 256:
        raise ValueError("角色贴图列表无效。")
    # A fresh directory per delivery also isolates FBX's native .fbm extraction.
    # Never reuse or overwrite a previous import, even for the same FBX.
    workspace = Path(c.workspace(q=True, rootDirectory=True))
    base = workspace / "sourceimages" / "MotionStudio" / job["sha256"][:16]
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="asset_", dir=str(base)))
    source = folder / "character.fbx"
    source.write_bytes(raw)
    size = len(raw)
    del raw
    files = {}
    for image in images:
        name = image["name"]
        if (not isinstance(name, str) or not 0 < len(name) <= 255
                or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
                or name != name.strip(" .") or Path(name).suffix.lower() not in IMAGES):
            raise ValueError("贴图文件名无效。")
        data = _decode(image["data"], image["sha256"])
        size += len(data)
        if size > 92 * 1024**2:
            raise ValueError("角色和贴图总量超出限制。")
        key = name.casefold()
        if key in files:
            if Path(files[key]).read_bytes() != data:
                raise ValueError("角色贴图重名且内容不同，请更换贴图名称。")
            continue
        # Fixed filenames avoid device names and platform-specific path syntax.
        output = folder / ("texture_%03d" % len(files) + Path(name).suffix.lower())
        with output.open("xb") as stream:
            stream.write(data)
        files[key] = output.as_posix()
    return source.as_posix(), files


def _namespace(name):
    stem = re.sub("[^a-zA-Z0-9_]", "_", name).strip("_")[:48]
    prefix = "MS_" + (stem or "Character")
    value, suffix = prefix, 1
    while c.namespace(exists=":" + value):
        suffix += 1
        value = prefix + "_%02d" % suffix
    return value


def _link_files(previous, files):
    count = 0
    for node in c.ls(type="file", long=True) or []:
        if c.ls(node, uuid=True)[0] in previous:
            continue
        plug = node + ".fileTextureName"
        current = c.getAttr(plug) or ""
        key = current.replace("\\", "/").rsplit("/", 1)[-1].casefold()
        if key in files and c.getAttr(plug, settable=True):
            c.setAttr(plug, files[key], type="string")
            count += 1
    return count


def _import(source, name, files):
    if not c.pluginInfo("fbxmaya", q=True, loaded=True):
        c.loadPlugin("fbxmaya", quiet=True)
    if c.play(q=True, state=True) or not c.undoInfo(q=True, state=True):
        raise ValueError("请先停止播放并开启 Maya 撤销。")
    ns = c.namespaceInfo(currentNamespace=True, absoluteName=True)
    selected = c.ls(selection=True, long=True) or []
    auto = c.autoKeyframe(q=True, state=True)
    unit = c.currentUnit(q=True, time=True)
    frame = c.currentTime(q=True)
    bounds = {k: c.playbackOptions(q=True, **{k: True})
              for k in ("animationStartTime", "animationEndTime", "minTime", "maxTime")}
    previous = set(c.ls(type="file", uuid=True) or [])
    label = "MotionStudioImportFBX"
    started = False
    c.undoInfo(openChunk=True, chunkName=label)
    try:
        try:
            c.autoKeyframe(state=False)
            c.namespace(setNamespace=":")
            namespace = _namespace(name)
            # A real undoable item prevents a rejected file from undoing the
            # artist's previous edit. No temporary scene node is required.
            c.playbackOptions(minTime=bounds["minTime"])
            started = True
            mode = mel.eval("FBXImportMode -q;")
            if mode not in ("add", "merge", "exmerge"):
                raise ValueError("Maya 的 FBX 导入模式无法识别。")
            try:
                mel.eval("FBXImportMode -v add;")
                created = c.file(
                    source, i=True, type="FBX", options="fbx", prompt=False,
                    namespace=namespace, mergeNamespacesOnClash=False,
                    returnNewNodes=True, executeScriptNodes=False,
                    importFrameRate=False, importTimeRange="keep",
                )
            finally:
                mel.eval("FBXImportMode -v %s;" % mode)
            if not created and not c.ls(namespace + ":*", long=True):
                raise ValueError("FBX 没有可导入的模型或骨骼。")
            linked = _link_files(previous, files)
        finally:
            try:
                if c.currentUnit(q=True, time=True) != unit:
                    c.currentUnit(time=unit)
                if any(c.playbackOptions(q=True, **{k: True}) != v for k, v in bounds.items()):
                    c.playbackOptions(**bounds)
                if c.currentTime(q=True) != frame:
                    c.currentTime(frame)
                if selected:
                    c.select(selected, replace=True, noExpand=True)
                else:
                    c.select(clear=True)
            finally:
                c.namespace(setNamespace=ns)
                c.autoKeyframe(state=auto)
                c.undoInfo(closeChunk=True)
    except Exception:
        if started and c.undoInfo(q=True, undoName=True) == label:
            c.undo()
        raise
    return namespace, linked


def receive(job, credential, server, check_scene):
    payload = client.call("maya/character", credential, timeout=120, target=server)
    source, files = _files(job, payload)
    del payload
    check_scene()
    namespace, linked = _import(source, job["name"], files)
    message = "已导入「{}」原始 FBX · 命名空间 {}".format(job["name"], namespace)
    if files:
        message += " · 已保存 {} 张贴图，匹配 {} 个文件节点".format(len(files), linked)
    return message + "。"
