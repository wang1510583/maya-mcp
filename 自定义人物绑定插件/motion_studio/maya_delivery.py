"""In-memory, one-shot deliveries to a particular live Maya panel and rig."""

import base64
import secrets
import threading
import time

import library as lib
import maya_bridge as bridge

ONLINE = 6
QUEUE_TTL = 12
RUN_TTL = 15 * 60
RESULT_TTL = 10 * 60
MAX_PANELS = 16
MAX_HISTORY = 128
MAX_MIXES = 3
MAX_PEERS = 32

# Only metadata operations hold the peer lock. Bound expensive payloads
# and simultaneous solves across the whole remote service, not per IP.
_peers = {}
_peer_lock = threading.Lock()
_prepare_lock = threading.Lock()
_solve_lock = threading.Lock()


def token(value):
    lib.require(len(lib.identifier(value)) == 32, "动序连接编号无效")
    return value


def mixer():
    # A controller-only installation can still receive original native clips.
    try:
        import maya_mix
    except ImportError as exc:
        raise ValueError("剪辑导出需要 NumPy，请按说明安装 requirements.txt") from exc
    return maya_mix


def panel_info(obj):
    pid, scene, rigs = obj["pid"], obj["scene"], obj["rigs"]
    lib.require(type(pid) is int and 0 < pid < 2**32, "Maya 进程编号无效")
    lib.require(type(obj["busy"]) is bool, "Maya 状态无效")
    lib.require(isinstance(rigs, list) and len(rigs) <= 128, "Maya 角色列表无效")
    names = {}
    for rig in rigs:
        key = token(rig["id"])
        lib.require(key not in names, "Maya 角色编号重复")
        names[key] = lib.text(rig["name"], 1024)
    scene_token = obj.get("sceneToken", "")
    if scene_token != "":
        token(scene_token)
        lib.require(scene_token not in names, "Maya 场景编号与绑定编号重复")
    selected = obj["selected"]
    lib.require(selected == "" or selected in names, "当前 Maya 角色不在列表中")
    lib.require(isinstance(scene, str), "Maya 场景名称无效")
    scene = scene.replace("\\", "/").rsplit("/", 1)[-1]
    return dict(
        pid=pid,
        sceneToken=scene_token,
        version=lib.text(obj["version"], 64),
        scene=lib.text(scene, 512) if scene else "",
        rigs=[dict(id=k, name=v) for k, v in names.items()],
        selected=selected,
        busy=obj["busy"],
    )


class Deliveries:
    """The public session token is distinct from the private panel credential."""

    def __init__(self, *, remote=False):
        self.remote = remote
        self.lock = _peer_lock if remote else threading.Lock()
        self.panels = {}
        self.jobs = {}
        self.prepare_lock = _prepare_lock if remote else threading.Lock()
        self.solve_lock = _solve_lock if remote else threading.Lock()
        self.inbox = {}
        self.inbox_until = 0
        self.last_access = time.monotonic()

    def send(self, key):
        if not self.remote:
            return bridge.send(key)
        with lib.LOCK:
            item = bridge.notification(key)
        with self.lock:
            self.inbox = item
            self.inbox_until = time.monotonic() + bridge.SELECTION_TTL
        return {"ok": True}

    def selection(self):
        if not self.remote:
            return bridge.selection()
        with self.lock:
            return self.inbox.copy() if time.monotonic() < self.inbox_until else {}

    def _queues(self):
        # Called only while holding the shared metadata lock.
        return _peers.values() if self.remote else (self,)

    def _finish(self, job, status, message):
        job.update(status=status, message=message, expires=time.monotonic() + RESULT_TTL)
        job.pop("mix", None)
        job.pop("meta", None)
        panel = self.panels.get(job.pop("client"))
        if panel and panel["active"] == job["id"]:
            panel["active"] = None

    def _remove(self, client, message):
        panel = self.panels.pop(client, None)
        if panel and panel["active"]:
            self._finish(self.jobs[panel["active"]], "failed", message)

    def _expire(self):
        now = time.monotonic()
        if now >= self.inbox_until:
            self.inbox.clear()
        for key, job in list(self.jobs.items()):
            if job["expires"] > now:
                continue
            if job["status"] == "queued":
                self._finish(job, "failed", "Maya 未及时接收，已取消本次导入。")
            elif job["status"] == "running":
                self._finish(job, "failed", "等待 Maya 结果超时，请先检查场景。")
            else:
                del self.jobs[key]
        for client, panel in list(self.panels.items()):
            job = self.jobs.get(panel["active"])
            # Maya's UI thread may be occupied by the solve until complete.
            if now >= panel["until"] and not (job and job["status"] == "running"):
                self._remove(client, "动序面板已离线，未导入动作。")

    def expire(self):
        """Release abandoned mix buffers even if both apps stop polling."""
        with self.lock:
            self._expire()

    def heartbeat(self, obj):
        client = token(obj["client"])
        info = panel_info(obj)
        selection = self.selection()
        with self.lock:
            self._expire()
            panel = self.panels.get(client)
            # Opening another scene can leave both the PID and basename unchanged.
            if panel and any(panel["info"][k] != info[k] for k in ("pid", "scene", "sceneToken")):
                self._remove(client, "Maya 已切换场景，请重新选择目标角色。")
                panel = None
            if panel is None:
                lib.require(sum(len(q.panels) for q in self._queues()) < MAX_PANELS,
                            "连接的 Maya 面板过多")
                panel = self.panels[client] = dict(session=secrets.token_hex(16), active=None)
            panel.update(info=info, until=time.monotonic() + ONLINE)
            job = self.jobs.get(panel["active"])
            meta = None
            if job and job["status"] == "queued":
                if not self._has_target(panel, job["meta"]):
                    self._finish(job, "failed", "目标绑定已变化，请重新选择。")
                elif not info["busy"]:
                    meta = job["meta"]
            return dict(session=panel["session"], selection=selection, job=meta)

    def bye(self, obj):
        with self.lock:
            self._remove(token(obj["client"]), "动序面板已关闭，请检查 Maya 场景。")
        return dict(ok=True)

    def targets(self):
        with self.lock:
            self._expire()
            return dict(
                sessions=[
                    dict(
                        p["info"],
                        session=p["session"],
                        busy=bool(p["active"] or p["info"]["busy"]),
                    )
                    for p in self.panels.values()
                    if p["until"] > time.monotonic() or p["active"]
                ]
            )

    @staticmethod
    def _has_target(panel, meta):
        info = panel["info"]
        if meta["kind"] == "character":
            return bool(info["sceneToken"]) and info["sceneToken"] == meta["rig"]
        return any(row["id"] == meta["rig"] for row in info["rigs"])

    def _available(self, session, meta):
        self._expire()
        for client, panel in self.panels.items():
            if panel["session"] == session:
                if meta["kind"] == "character":
                    lib.require(panel["info"]["sceneToken"], "请更新动序插件以接收角色。")
                lib.require(self._has_target(panel, meta), "目标场景或绑定已变化，请重新选择。")
                lib.require(not panel["active"] and not panel["info"]["busy"], "Maya 正忙，请稍后再试。")
                return client, panel
        raise ValueError("Maya 已离线或切换场景，请重新选择目标角色。")

    def deliver(self, obj):
        session, rig = token(obj["session"]), token(obj["rig"])
        kind, start = obj["kind"], obj["start"]
        lib.require(
            (kind in ("original", "mix") and start in ("source", "current"))
            or (kind == "character" and start == "source"),
            "不支持的导入方式",
        )
        meta = dict(id=secrets.token_hex(16), rig=rig, kind=kind, start=start)
        mix = None
        # Do not monopolize the heartbeat lock while decoding a large preview.
        with self.prepare_lock:
            with self.lock:
                self._available(session, meta)
                if kind == "mix":
                    lib.require(
                        sum("mix" in j for q in self._queues() for j in q.jobs.values()) < MAX_MIXES,
                        "等待导入的混合动作过多，请稍后再试。",
                    )
            if kind == "character":
                import actor_import

                actor = lib.identifier(obj.get("actor"))
                lib.require(len(actor) == 20, "无效的角色编号")
                pose = obj.get("pose", "original")
                lib.require(pose in ("original", "initial"), "请选择原始姿态或初始姿态")
                info = (actor_import.actor_files.initial_info(actor) if pose == "initial"
                        else actor_import.character_info(actor))
                meta.update(actor=actor, **info)
            elif kind == "original":
                motion = lib.identifier(obj["motion"])
                lib.require(len(motion) == 24, "无效的动作编号")
                meta.update(motion=motion, name=bridge.motion(motion)["name"])
            else:
                mix = mixer().prepare(obj["mix"])
                meta.update(name=mix["name"], layout=mix["layout"], times=mix["times"])
            with self.lock:
                client, panel = self._available(session, meta)
                if len(self.jobs) >= MAX_HISTORY:
                    oldest = min(
                        (j for j in self.jobs.values() if "meta" not in j),
                        key=lambda j: j["expires"],
                    )
                    del self.jobs[oldest["id"]]
                key = panel["active"] = meta["id"]
                job = self.jobs[key] = dict(
                    id=key, client=client, status="queued", meta=meta,
                    message="等待 Maya 接收", expires=time.monotonic() + QUEUE_TTL,
                )
                if mix is not None:
                    job["mix"] = mix
                return dict(id=key, status="queued")

    def status(self, key):
        with self.lock:
            self._expire()
            job = self.jobs.get(token(key))
            lib.require(job, "导入记录已过期或服务已重启，请检查 Maya 场景。")
            return dict(id=key, status=job["status"], message=job["message"])

    def _owned(self, obj, status):
        self._expire()
        job = self.jobs.get(token(obj["id"]))
        lib.require(
            job and job["status"] == status and job["client"] == token(obj["client"]),
            "导入任务已过期、已处理或不属于当前面板。",
        )
        return job

    def claim(self, obj):
        with self.lock:
            job = self._owned(obj, "queued")
            panel = self.panels[job["client"]]
            rig = token(obj["rig"])
            lib.require(job["meta"]["rig"] == rig and self._has_target(panel, job["meta"]),
                        "目标场景或绑定已改变")
            lib.require(not panel["info"]["busy"], "Maya 正忙，请稍后再试。")
            job.update(status="running", message="Maya 正在导入", expires=time.monotonic() + RUN_TTL)
        return dict(ok=True)

    def complete(self, obj):
        status, message = obj["status"], obj["message"]
        lib.require(status in ("done", "failed") and isinstance(message, str), "无效的导入结果")
        with self.lock:
            job = self._owned(obj, "running")
            # A long solve pauses the UI timer. The panel's result
            # also proves it is still online until its next heartbeat.
            self.panels[job["client"]]["until"] = time.monotonic() + ONLINE
            self._finish(job, status, message[:1024])
        return dict(ok=True)

    def character(self, obj):
        # Never accept a path, actor ID or hash from the download request.
        # Keep slow reads and base64 encoding outside the heartbeat lock.
        with self.solve_lock:
            with self.lock:
                meta = self._owned(obj, "running")["meta"]
                lib.require(meta["kind"] == "character", "当前任务没有角色文件")
            import actor_import

            source = meta.get("sourceHash", meta["sha256"])
            if meta.get("pose") == "initial":
                raw = actor_import.actor_files.initial_data(meta["actor"], source, meta["sha256"])
            else:
                raw = actor_import.original(meta["actor"], source)
            data = base64.b64encode(raw).decode("ascii")
            del raw
            textures = actor_import.texture_files(meta["actor"], source)
            with self.lock:
                self._owned(obj, "running")
            return dict(data=data, sha256=meta["sha256"], textures=textures)

    def mix_solve(self, obj):
        with self.solve_lock:
            with self.lock:
                job = self._owned(obj, "running")
                lib.require("mix" in job, "当前任务没有混合动作")
                data = job["mix"]
            clip = mixer().solve(data, bridge.target(obj["model"]))
            with self.lock:
                self._owned(obj, "running")
            return clip


deliveries = Deliveries()


def _sweep():
    """Caller owns _peer_lock. Keep an idle grace period for new requests."""
    cutoff = time.monotonic() - ONLINE
    for peer, q in list(_peers.items()):
        q._expire()
        if q.last_access <= cutoff and not (q.panels or q.jobs or q.inbox):
            del _peers[peer]


def for_peer(peer: str) -> Deliveries:
    """Use the socket peer address chosen by the HTTP handler, never a body field."""
    lib.require(isinstance(peer, str) and 0 < len(peer) <= 128, "连接地址无效")
    with _peer_lock:
        q = _peers.get(peer)
        if q is None:
            _sweep()
            lib.require(len(_peers) < MAX_PEERS, "连接的电脑过多，请稍后再试。")
            q = _peers[peer] = Deliveries(remote=True)
        q.last_access = time.monotonic()
        return q


def active_assets(field):
    """Return only IDs being transferred, without exposing receiver metadata."""
    def keys(queues):
        return {j["meta"][field] for q in queues for j in q.jobs.values()
                if field in j.get("meta", {})}

    with deliveries.lock:
        used = keys([deliveries])
    with _peer_lock:
        return used | keys(_peers.values())


def expire_all():
    """Release inactive panels, selection messages and abandoned mix buffers."""
    deliveries.expire()
    with _peer_lock:
        _sweep()
