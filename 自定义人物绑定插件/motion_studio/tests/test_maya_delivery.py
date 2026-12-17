"""Test the live delivery protocol without a Maya process or a real catalog."""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import maya_delivery as delivery
import server


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.queue = delivery.Deliveries()
        self.panel = dict(
            client="a" * 32, pid=2300, version="1.7.0", scene="D:/test/角色.mb",
            rigs=[dict(id="1" * 32, name="A"), dict(id="2" * 32, name="B")],
            busy=False, selected="2" * 32,
        )
        self.now = 100
        for ctx in (
            patch.object(delivery, "time", Mock(monotonic=lambda: self.now)),
            patch.object(delivery, "_peers", {}),
            patch.object(delivery, "deliveries", self.queue),
            patch.object(delivery.bridge, "_latest", {}),
            patch.object(delivery.bridge, "motion", side_effect=lambda key: dict(id=key, name="Run")),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.session = self.queue.heartbeat(self.panel)["session"]
        self.job = dict(
            session=self.session, rig="1" * 32, start="current",
            kind="original", motion="7" * 24,
        )

    def enqueue(self):
        receipt = self.queue.deliver(self.job)
        self.assertEqual(receipt["status"], "queued")
        return dict(client=self.panel["client"], id=receipt["id"], rig=self.job["rig"])

    def test_private_panel_claim_and_result(self):
        q = self.queue
        targets = q.targets()
        self.assertNotIn(self.panel["client"], json.dumps(targets))
        self.assertEqual(targets["sessions"][0]["scene"], "角色.mb")
        self.assertFalse(targets["sessions"][0]["busy"])
        self.assertEqual(self.session, targets["sessions"][0]["session"])
        claim = self.enqueue()
        self.assertTrue(q.targets()["sessions"][0]["busy"])
        other = dict(self.panel, client="b" * 32, pid=2301)
        self.assertIsNone(q.heartbeat(other)["job"])
        offered = q.heartbeat(self.panel)
        self.assertEqual(offered, q.heartbeat(self.panel))
        self.assertEqual(offered["job"]["motion"], self.job["motion"])
        self.assertEqual(offered["job"]["rig"], self.job["rig"])
        self.assertNotIn(claim["client"], json.dumps(offered))
        for wrong in (dict(client=other["client"]), dict(client=self.session), dict(rig="2" * 32)):
            with self.assertRaises(ValueError):
                q.claim(dict(claim, **wrong))
        self.assertEqual(q.claim(claim), {"ok": True})
        self.assertIsNone(q.heartbeat(self.panel)["job"])
        self.assertEqual(q.status(claim["id"])["status"], "running")
        result = dict(claim, status="done", message="已导入 30 个键")
        with self.assertRaises(ValueError):
            q.complete(dict(result, client=other["client"]))
        self.now += delivery.ONLINE + 1  # Maya can block UI events while solving.
        self.assertTrue(q.targets()["sessions"][0]["busy"])
        q.complete(result)
        self.assertEqual(q.heartbeat(self.panel)["session"], self.session)
        self.assertEqual(q.status(claim["id"]), dict(
            id=claim["id"], status="done", message=result["message"]
        ))
        with self.assertRaises(ValueError):
            q.claim(claim)
        self.now += delivery.RESULT_TTL
        with self.assertRaises(ValueError):
            q.status(claim["id"])

    def test_session_and_scene_changes_do_not_replay(self):
        q = self.queue
        claim = self.enqueue()
        changed = dict(self.panel, scene="新角色.mb")
        new = q.heartbeat(changed)
        self.assertNotEqual(new["session"], self.session)
        self.assertIsNone(new["job"])
        self.assertEqual(q.status(claim["id"])["status"], "failed")
        with self.assertRaises(ValueError):
            q.deliver(self.job)
        self.job["session"] = new["session"]
        claim = self.enqueue()
        self.assertIsNone(q.heartbeat(dict(changed, rigs=[], selected=""))["job"])
        with self.assertRaises(ValueError):
            q.claim(claim)
        q.heartbeat(changed)
        self.assertIsNone(q.heartbeat(changed)["job"])
        claim = self.enqueue()
        q.bye(self.panel)
        self.assertEqual(q.targets(), dict(sessions=[]))
        self.assertEqual(q.status(claim["id"])["status"], "failed")

    def test_timeouts_and_busy(self):
        q = self.queue
        q.heartbeat(dict(self.panel, busy=True))
        with self.assertRaises(ValueError):
            q.deliver(self.job)
        q.heartbeat(self.panel)
        first = self.enqueue()
        self.now += delivery.ONLINE
        self.assertEqual(q.targets()["sessions"], [])
        self.assertEqual(q.status(first["id"])["status"], "failed")
        self.job["session"] = q.heartbeat(self.panel)["session"]
        claim = self.enqueue()
        for _ in range(delivery.QUEUE_TTL):
            self.now += 1
            self.assertIsNone(q.heartbeat(dict(self.panel, busy=True))["job"])
        self.assertEqual(q.status(claim["id"])["status"], "failed")
        q.heartbeat(self.panel)
        claim = self.enqueue()
        q.claim(claim)
        self.now += delivery.RUN_TTL
        self.assertEqual(q.status(claim["id"])["status"], "failed")
        self.assertIsNone(q.heartbeat(self.panel)["job"])

    def test_concurrent_submissions_and_claims(self):
        def attempt(fn, obj):
            try:
                return fn(obj)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            sent = list(filter(None, pool.map(
                lambda _: attempt(self.queue.deliver, self.job), range(8)
            )))
            self.assertEqual(len(sent), 1)
            claim = dict(client=self.panel["client"], id=sent[0]["id"], rig=self.job["rig"])
            got = list(filter(None, pool.map(
                lambda _: attempt(self.queue.claim, claim), range(8)
            )))
            self.assertEqual(got, [dict(ok=True)])

    def test_abandoned_payload_cleanup_and_capacity(self):
        q = self.queue
        mix = Mock()
        mix.prepare.return_value = dict(name="剪辑", times=[0.], layout={}, raw=b"private")
        other = dict(self.panel, client="c" * 32)
        session = q.heartbeat(other)["session"]
        self.job = dict(self.job, kind="mix", mix={})
        with patch.dict(sys.modules, maya_mix=mix), patch.object(delivery, "MAX_MIXES", 1):
            claim = self.enqueue()
            with self.assertRaises(ValueError):
                q.deliver(dict(self.job, session=session))
            self.now += delivery.ONLINE
            q.expire()
            self.assertNotIn("mix", q.jobs[claim["id"]])
            self.assertNotIn("client", q.jobs[claim["id"]])
            self.assertFalse(q.panels)
            self.assertFalse(q.jobs[claim["id"]].get("meta"))
            self.now += delivery.RESULT_TTL
            q.expire()
            self.assertFalse(q.jobs)

    def test_distinct_peers_do_not_share_panels_selections_or_jobs(self):
        a = delivery.for_peer("192.0.2.1")
        b = delivery.for_peer("192.0.2.2")
        self.assertIs(a, delivery.for_peer("192.0.2.1"))
        self.assertIsNot(a, b)
        self.queue.send("8" * 24)
        self.assertEqual(self.queue.selection(), delivery.bridge.selection())
        self.assertEqual(a.selection(), {})
        self.assertEqual(b.selection(), {})
        a.send("a" * 24)
        b.send("b" * 24)
        # Even matching client/rig identifiers on two computers are isolated.
        first = a.heartbeat(self.panel)
        self.assertEqual(first["selection"]["id"], "a" * 24)
        self.assertEqual(b.targets()["sessions"], [])
        second = b.heartbeat(self.panel)
        self.assertEqual(second["selection"]["id"], "b" * 24)
        self.assertEqual(self.queue.heartbeat(self.panel)["selection"]["id"], "8" * 24)
        self.assertNotEqual(first["session"], second["session"])
        request = dict(self.job, session=first["session"])
        with self.assertRaises(ValueError):
            b.deliver(request)
        receipt = a.deliver(request)
        claim = dict(client=self.panel["client"], id=receipt["id"], rig=request["rig"])
        self.assertIsNone(b.heartbeat(self.panel)["job"])
        self.assertEqual(a.heartbeat(self.panel)["job"]["id"], receipt["id"])
        with self.assertRaises(ValueError):
            b.status(receipt["id"])
        with self.assertRaises(ValueError):
            b.claim(claim)
        a.claim(claim)
        result = dict(claim, status="done", message="已导入")
        with self.assertRaises(ValueError):
            b.complete(result)
        b.bye(self.panel)
        a.complete(result)
        self.assertEqual(a.status(receipt["id"])["status"], "done")

    def test_peer_selection_and_queue_expiry(self):
        peer = "192.0.2.3"
        with ThreadPoolExecutor(max_workers=8) as pool:
            instances = list(pool.map(delivery.for_peer, [peer] * 32))
        self.assertEqual(len(set(instances)), 1)
        a = instances[0]
        a.send("a" * 24)
        a.heartbeat(self.panel)
        self.now += delivery.ONLINE
        delivery.expire_all()
        self.assertFalse(a.panels)
        self.assertIs(a, delivery.for_peer(peer))
        self.assertEqual(a.selection()["id"], "a" * 24)
        self.now += delivery.bridge.SELECTION_TTL
        delivery.expire_all()
        self.assertFalse(delivery._peers)
        self.assertEqual(delivery.for_peer(peer).selection(), {})
        with patch.object(delivery, "MAX_PEERS", 1):
            with self.assertRaises(ValueError):
                delivery.for_peer("192.0.2.4")
            self.now += delivery.ONLINE
            delivery.for_peer("192.0.2.4")
            self.assertNotIn(peer, delivery._peers)

    def test_remote_counters_bound_all_peers_together(self):
        a = delivery.for_peer("192.0.2.5")
        b = delivery.for_peer("192.0.2.6")
        def prepare(q):
            session = q.heartbeat(self.panel)["session"]
            return dict(self.job, session=session, kind="mix", mix={})

        with patch.object(delivery, "MAX_PANELS", 1):
            req_a = prepare(a)
            with self.assertRaises(ValueError):
                prepare(b)
        req_b = prepare(b)
        mix = Mock()
        mix.prepare.return_value = dict(name="混合片段", layout={}, times=[0., 1.])
        with patch.dict(sys.modules, maya_mix=mix), patch.object(delivery, "MAX_MIXES", 1):
            a.deliver(req_a)
            with self.assertRaises(ValueError):
                b.deliver(req_b)
            mix.prepare.assert_called_once()
            a.bye(self.panel)
            self.assertEqual(b.deliver(req_b)["status"], "queued")

    def test_mix_payload_kept_private_and_released(self):
        q = self.queue
        mix = Mock()
        payload = dict(name="剪辑", layout={"active": {}}, times=[0., 1.], private=b"pose")
        mix.prepare.return_value = payload
        mix.solve.return_value = dict(values="example")
        self.job = dict(self.job, kind="mix", mix={"clip": 1})
        model = dict(
            bones=[dict(name="base", parent=-1)], chains={}, soles={}, digits={},
            reference=[0, 0, 0, 0, 0, 0, 1, 1, 1, 1],
        )
        with patch.dict(sys.modules, maya_mix=mix):
            claim = self.enqueue()
            offered = q.heartbeat(self.panel)["job"]
            self.assertEqual(offered["times"], payload["times"])
            self.assertNotIn("motion", offered)
            self.assertNotIn("private", offered)
            request = dict(claim, model=model)
            with self.assertRaises(ValueError):
                q.mix_solve(request)
            q.claim(claim)
            for invalid in (
                dict(request, client=self.session),
                dict(request, model=dict(model, reference=[0] * 10)),
            ):
                with self.assertRaises(ValueError):
                    q.mix_solve(invalid)
            mix.solve.assert_not_called()
            self.assertEqual(q.mix_solve(request), mix.solve.return_value)
            self.assertIs(mix.solve.call_args.args[0], payload)
            q.complete(dict(claim, status="failed", message="用户取消"))
            self.assertNotIn("mix", q.jobs[claim["id"]])
            with self.assertRaises(ValueError):
                q.mix_solve(request)

    def _character_request(self):
        panel = dict(self.panel, sceneToken="d" * 32, rigs=[], selected="")
        session = self.queue.heartbeat(panel)["session"]
        message = dict(session=session, kind="character", start="source",
                       actor="4" * 20, rig=panel["sceneToken"])
        actors = Mock()
        actors.character_info.return_value = dict(
            name="Hero", filename="Hero.fbx", sha256="5" * 64
        )
        actors.original.return_value = b"FBX"
        actors.texture_files.return_value = []
        ctx = patch.dict(sys.modules, actor_import=actors)
        ctx.start()
        self.addCleanup(ctx.stop)
        return panel, message, actors

    def test_character_requires_scene_capability_and_matching_token(self):
        q = self.queue
        self.assertEqual(q.targets()["sessions"][0]["sceneToken"], "")
        with self.assertRaises(ValueError):
            q.deliver(dict(self.job, kind="character", start="source", actor="3" * 20))
        for value in (None, 42, "d" * 31, "1" * 32):
            with self.assertRaises(ValueError):
                q.heartbeat(dict(self.panel, sceneToken=value))
        panel, req, actors = self._character_request()
        info = q.targets()["sessions"][0]
        self.assertEqual(info["sceneToken"], panel["sceneToken"])
        self.assertEqual(info["rigs"], [])
        for changed in (dict(actor="a"*24), dict(start="current"), dict(rig="c"*32),
                        dict(kind="original", motion=self.job["motion"])):
            with self.assertRaises(ValueError):
                q.deliver(dict(req, **changed))
        actors.character_info.assert_not_called()
        self.assertIsNone(q.heartbeat(panel)["job"])

    def test_receive_character_without_rig(self):
        q = self.queue
        panel, req, actors = self._character_request()
        receipt = q.deliver(req)
        with self.assertRaises(ValueError):
            q.deliver(req)
        job = q.heartbeat(panel)["job"]
        actors.character_info.assert_called_once_with(req["actor"])
        self.assertEqual(job, dict(
            id=receipt["id"], kind="character", start="source", rig=req["rig"],
            actor=req["actor"], **actors.character_info.return_value
        ))
        auth = dict(id=job["id"], client=panel["client"])
        claim = dict(auth, rig=req["rig"])
        with self.assertRaises(ValueError):
            q.character(auth)
        with self.assertRaises(ValueError):
            q.claim(dict(auth, rig="a"*32))
        q.claim(claim)
        with self.assertRaises(ValueError):
            q.claim(claim)
        with self.assertRaises(ValueError):
            q.character(dict(auth, client="b"*32))
        actors.original.assert_not_called()
        result = q.character(dict(auth, actor="7"*20, sha256="1"*64))
        actors.original.assert_called_once_with(req["actor"], job["sha256"])
        actors.texture_files.assert_called_once_with(req["actor"], job["sha256"])
        self.assertEqual(result, dict(data="RkJY", sha256=job["sha256"], textures=[]))
        q.complete(dict(auth, status="done", message="已导入角色"))
        with self.assertRaises(ValueError):
            q.character(auth)
        self.assertEqual(q.status(job["id"])["status"], "done")

    def test_character_initial_variant_pins_pose_and_original_textures(self):
        q = self.queue
        panel, req, actors = self._character_request()
        info = dict(name="Hero · 初始姿态", filename="Hero_初始姿态.fbx",
                    pose="initial", sourceHash="5" * 64, sha256="6" * 64)
        actors.actor_files.initial_info.return_value = info
        actors.actor_files.initial_data.return_value = b"POSE"
        for bad in ("", None, "base", True):
            with self.assertRaises(ValueError):
                q.deliver(dict(req, pose=bad))
        actors.actor_files.initial_info.assert_not_called()
        q.deliver(dict(req, pose="initial"))
        job = q.heartbeat(panel)["job"]
        actors.actor_files.initial_info.assert_called_once_with(req["actor"])
        self.assertEqual(job["sha256"], info["sha256"])
        auth = dict(id=job["id"], client=panel["client"])
        q.claim(dict(auth, rig=req["rig"]))
        result = q.character(dict(auth, pose="original"))
        actors.actor_files.initial_data.assert_called_once_with(
            req["actor"], info["sourceHash"], info["sha256"])
        actors.texture_files.assert_called_once_with(req["actor"], info["sourceHash"])
        actors.original.assert_not_called()
        self.assertEqual(result, dict(data="UE9TRQ==", sha256=job["sha256"], textures=[]))

    def test_character_texture_files(self):
        q = self.queue
        panel, req, actors = self._character_request()
        receipt = q.deliver(req)
        claim = dict(id=receipt["id"], client=panel["client"], rig=req["rig"])
        q.claim(claim)
        textures = [dict(name="coat.png", data="MTA=", sha256="1"*64)]
        actors.texture_files.return_value = textures
        self.assertEqual(q.character(claim)["textures"], textures)
        actors.texture_files.assert_called_once_with(req["actor"], "5"*64)

    def test_character_old_scene_cannot_deliver_or_read(self):
        q = self.queue
        panel, req, actors = self._character_request()
        job = q.deliver(req)
        switched = dict(panel, sceneToken="9"*32)
        new = q.heartbeat(switched)
        self.assertNotEqual(req["session"], new["session"])
        self.assertIsNone(new["job"])
        self.assertEqual(q.status(job["id"])["status"], "failed")
        with self.assertRaises(ValueError):
            q.deliver(req)
        req.update(session=new["session"], rig=switched["sceneToken"])
        job = q.deliver(req)
        claim = dict(client=panel["client"], id=job["id"], rig=req["rig"])
        q.claim(claim)

        def switched_during_read(*args):
            self.assertIsNone(q.heartbeat(panel)["job"])
            return b"FBX"

        actors.original.side_effect = switched_during_read
        with self.assertRaises(ValueError):
            q.character(claim)
        self.assertEqual(q.status(job["id"])["status"], "failed")

    def test_character_timeout_and_non_character_job(self):
        q = self.queue
        claim = self.enqueue()
        q.claim(claim)
        with self.assertRaises(ValueError):
            q.character(claim)
        panel, req, actors = self._character_request()
        job = q.deliver(req)
        claim = dict(client=panel["client"], id=job["id"], rig=req["rig"])
        q.claim(claim)
        self.now += delivery.RUN_TTL
        with self.assertRaises(ValueError):
            q.character(claim)
        actors.original.assert_not_called()
        self.assertEqual(q.status(job["id"])["status"], "failed")

    def test_routes_and_origin_guard_without_opening_a_port(self):
        handler = server.Handler.__new__(server.Handler)
        handler.server = Mock(server_port=8001, home_access=None)
        handler.obj = lambda data, code=200: (code, data)

        def request(path, body=None, **headers):
            handler.path = "/api/maya/" + path
            handler.command = "GET" if body is None else "POST"
            raw = json.dumps(body).encode()
            handler.rfile = io.BytesIO(raw)
            handler.headers = {
                "Host": "127.0.0.1:8001", "X-Studio": "1", "Content-Length": str(len(raw)),
                **headers,
            }
            return handler.dispatch()

        with patch.object(server.deliveries, "panels", {}), patch.object(server.deliveries, "jobs", {}):
            self.assertEqual(request("heartbeat", self.panel, Origin="https://other")[0], 403)
            self.assertEqual(request("heartbeat", self.panel, **{"X-Studio": ""})[0], 403)
            session = request("heartbeat", self.panel)[1]["session"]
            self.assertEqual(request("targets")[1]["sessions"][0]["session"], session)
            key = request("deliver", dict(self.job, session=session))[1]["id"]
            claim = dict(id=key, client=self.panel["client"], rig=self.job["rig"])
            self.assertTrue(request("claim", claim)[1]["ok"])
            request("complete", dict(claim, status="done", message="OK"))
            self.assertEqual(request("delivery/" + key)[1]["status"], "done")
            request("bye", self.panel)
            self.assertEqual(request("targets")[1]["sessions"], [])
