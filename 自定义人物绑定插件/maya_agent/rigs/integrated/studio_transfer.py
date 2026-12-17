"""Receive one explicitly targeted export on the Maya main thread."""

import http.client
import os
import secrets
from pathlib import Path

import maya.api.OpenMaya as om
import maya.cmds as c

from . import VERSION, motion_library as ml, studio_client as client, studio_solve as solve


# New/open can replace the entire scene without changing its filename.
# Register once per Maya process, including across installer hot reloads.
_scene_epoch = globals().get("_scene_epoch", 0)
_scene_callbacks = globals().get("_scene_callbacks", [])


def _scene_changed(*_):
    global _scene_epoch
    _scene_epoch += 1


def _watch_scene():
    if not _scene_callbacks:
        for event in (om.MSceneMessage.kAfterNew, om.MSceneMessage.kAfterOpen):
            _scene_callbacks.append(om.MSceneMessage.addCallback(event, _scene_changed))


def _shift_native(clip, frame):
    """Shift the freshly decoded clip in Maya ticks, retaining every handle."""
    times = ml._times(clip["tracks"])
    if not times:
        raise ValueError("动作没有关键帧。")
    first = om.MTime(frame, om.MTime.uiUnit()).asUnits(om.MTime.k6000FPS)
    delta = round(first) - times[0]
    if not delta:
        return
    for track in clip["tracks"].values():
        for key in track.get("curve", {}).get("keys", []):
            key[0] += delta
    for part, ticks in clip["contact"].items():
        clip["contact"][part] = [tick + delta for tick in ticks]
    profile = clip.get(ml.motion_fit.FIELD, {})
    for field, count in (("worldIK", 1), ("handPins", 2)):
        for rows in profile.get(field, {}).values():
            for row in rows:
                for i in range(count):
                    row[i] += delta


def apply_job(root, job, credential, generate, people=True, ground=True):
    current = c.currentTime(q=True) if job["start"] == "current" else None
    if job["kind"] == "mix":
        row = {"times": job["times"], "layout": job["layout"]}
        start = 0.0 if current is None else current
        return generate(lambda cb: solve.apply(root, row, start, cb, delivery=credential))
    if job["kind"] != "original":
        raise ValueError("无法识别的导入方式。")
    key = client.identifier(job["motion"])
    row = next((m for m in client.call("library")["motions"]
                if m["id"] == key and not m.get("archived")), None)
    if not row:
        raise ValueError("找不到此动作，请刷新动作库。")
    if row.get("fbx"):
        fps = om.MTime(1, om.MTime.kSeconds).asUnits(om.MTime.uiUnit())
        start = row["start"] * fps / row["fps"] if current is None else current
        return generate(lambda cb: solve.apply(root, row, start, cb))
    clip, _, _ = client.native(root, row, people)
    if current is not None:
        _shift_native(clip, current)
    return ml.apply(root, clip, ground, people)


class Receiver:
    """Opaque tokens are valid for one panel and one live Maya node only."""

    def __init__(self):
        self.server = client.current
        self.key = secrets.token_hex(16)
        _watch_scene()
        self.scene = None
        self.epoch = -1
        self.scene_token = None
        self.bindings = {}
        self.report = None

    def sync(self):
        scene = c.file(q=True, sn=True)
        if scene != self.scene or self.epoch != _scene_epoch:
            self.epoch = _scene_epoch
            self.scene_token = secrets.token_hex(16)
            self.bindings.clear()
            self.scene = scene
        current = {}
        for root in ml.roots():
            old = self.bindings.get(root)
            selection = om.MSelectionList()
            selection.add(root)
            node = selection.getDependNode(0)
            if old and old[1].isValid() and old[1].object() == node:
                current[root] = old
            else:
                current[root] = secrets.token_hex(16), om.MObjectHandle(node)
        self.bindings = current

    def heartbeat(self, selected, busy=False):
        if self.server is not client.active():
            raise ValueError("动作库连接已改变，请刷新面板。")
        self.sync()
        return dict(
            client=self.key, pid=os.getpid(), version=VERSION,
            scene=Path(self.scene).name if self.scene else "未命名场景",
            sceneToken=self.scene_token,
            rigs=[dict(id=value[0], name=name) for name, value in self.bindings.items()],
            selected=self.bindings[selected][0] if selected in self.bindings else "",
            busy=bool(busy or self.report),
        )

    def resolve(self, identifier, character=False):
        self.sync()
        if character:
            if identifier != self.scene_token:
                raise ValueError("目标场景已经改变，请在网页重新选择。")
            return None
        for root, (key, _) in self.bindings.items():
            if key == identifier:
                return root
        raise ValueError("场景或绑定已经改变，未导入动作。请在网页重新选择。")

    def finish(self):
        if self.report:
            client.call("maya/complete", self.report, timeout=3, target=self.server)
            self.report = None

    def run(self, job, generate, people, ground):
        if self.server is not client.active():
            raise ValueError("动作库连接已改变，未导入动作。")
        character = job["kind"] == "character"
        root = self.resolve(job["rig"], character)
        auth = dict(client=self.key, id=job["id"])
        if not client.online(self.server):
            raise ValueError("动序服务已断开。")
        reply = client.call("maya/claim", dict(auth, rig=job["rig"]), timeout=4, target=self.server)
        if not reply.get("ok"):
            raise ValueError("网页导入请求已失效。")
        try:
            root = self.resolve(job["rig"], character)
            if character:
                from . import studio_character

                msg = studio_character.receive(
                    job, auth, self.server, lambda: self.resolve(job["rig"], True)
                )
            else:
                result = apply_job(root, job, auth, generate, people, ground)
                msg = "已将「{}」导入 {}，共 {} 条曲线".format(job["name"], root, result["curves"])
                if result.get("skipped"):
                    msg += "，跳过 {} 个未匹配通道".format(result["skipped"])
                msg += "。可在 Maya 按 Ctrl+Z 撤销。"
            self.report = dict(auth, status="done", message=msg)
        except Exception as exc:
            self.report = dict(auth, status="failed", message=str(exc) or "Maya 导入失败。")
        message = self.report["message"]
        try:
            self.finish()
        except (OSError, ValueError, http.client.HTTPException):
            message += "（正在重试回传结果）"
        return root, message
