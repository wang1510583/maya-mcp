"""Test a throwaway offline catalog, never the user's library."""

import concurrent.futures
import gzip
import hashlib
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import library as lib
import maya_bridge as bridge
import server
import worker


def example():
    def key(t, x):
        return [t, x, 2, 2, 1, 0, 1, 0, False, False, False, False]

    def curve(kind, keys):
        return dict(
            type="double",
            curve=dict(kind=kind, keys=keys, weighted=False, pre=0, post=0),
        )

    return dict(
        format="integrated-motion-1",
        version="test",
        linear="cm",
        angle="deg",
        time="ntsc",
        contact={},
        reference={},
        orders={"body/spine01": 0},
        tracks={
            "body/spine01.rotateZ": curve(
                "animCurveTA", [key(-200, 0), key(400, 1.3), key(5800, 0.2)]
            ),
            "mode/wrist_L": curve("animCurveTU", [key(-200, 0), key(2200, 1)]),
            "mode/wrist_R": dict(type="bool", value=True),
        },
    )


class Catalog(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.d = d = Path(area.name)
        for ctx in [
            patch.multiple(
                lib,
                DATA=d,
                DB=d / "library.json",
                MOTIONS=d / "motions",
                ACTORS=d / "actors",
                OUTPUTS=d / "exports",
                JOBS=d / "jobs",
                PROJECTS=d / "projects",
                LIBRARY=d / "native",
            ),
            patch.multiple(
                worker,
                DATA=d,
                DB=d / "library.json",
                OUTPUTS=d / "exports",
                JOBS=d / "jobs",
                MAYA=None,
            ),
        ]:
            ctx.start()
            self.addCleanup(ctx.stop)
        lib.ensure_dirs()
        self.raw = json.dumps(example()).encode()

    def test_maya_handoff_is_an_expiring_selection_only(self):
        key, _ = lib.add_motion(self.raw, "test.rigmotion")
        with patch.object(bridge, "_latest", {}):
            self.assertEqual(bridge.selection(), {})
            bridge.send(key)
            seen = bridge.selection()
            self.assertEqual(set(seen), {"id", "at", "token"})
            self.assertEqual(seen["id"], key)
            bridge.send(key)
            self.assertNotEqual(bridge.selection()["token"], seen["token"])
            with patch("maya_bridge.time.time", return_value=seen["at"] + 901):
                self.assertEqual(bridge.selection(), {})
            with self.assertRaises(ValueError):
                bridge.send("../../bad")
            lib.edit(dict(op="motion", id=key, archived=True))
            with self.assertRaises(ValueError):
                bridge.send(key)

    def test_maya_native_preserves_curves_and_checks_companion(self):
        key, _ = lib.add_motion(self.raw, "demo.rigmotion")
        self.assertEqual(bridge.native(key), example())
        digest = hashlib.sha256(self.raw).hexdigest()
        parent = lib.MOTIONS / ".rigprofiles"
        parent.mkdir()
        path = parent / (digest + ".json")
        path.write_text(
            json.dumps(dict(sha256=digest, sourceProportions={"version": 1}))
        )
        loaded = bridge.native(key)
        self.assertEqual(loaded.pop("sourceProportions"), {"version": 1})
        self.assertEqual(loaded, example())
        self.assertEqual((lib.MOTIONS / (key + ".rigmotion")).read_bytes(), self.raw)
        path.write_text(json.dumps(dict(sha256="wrong")))
        with self.assertRaises(ValueError):
            bridge.native(key)

    def test_time_scale(self):
        x = lib.describe(example())
        self.assertEqual(
            (x["frames"], x["duration"], x["fps"], x["keys"], x["curves"]),
            (30, 1, 30, 5, 2),
        )
        self.assertEqual(x["start"], -1)
        self.assertEqual(x["events"], [dict(key="wrist_L", time=0.4, value=1)])
        src = example()
        src["time"] = "23.976fps"
        self.assertEqual(lib.describe(src)["fps"], 23.976)

    def test_import_is_atomic_and_deduplicated(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(
                pool.map(
                    lambda n: lib.add_motion(self.raw, str(n) + ".rigmotion"), range(12)
                )
            )
        self.assertEqual(sum(added for k, added in rows), 1)
        first = rows[0][0]
        self.assertEqual(first, hashlib.sha256(self.raw).hexdigest()[:24])
        lib.edit(
            dict(
                op="motion",
                id=first,
                name="跳过",
                tags=["跑", "慢跑", "跑"],
                category="基础运动 / 跑",
                favorite=True,
            )
        )
        lib.edit(dict(op="motion", id=first, archived=True))
        self.assertFalse(lib.add_motion(self.raw, "副本.rigmotion")[1])
        lib.edit(dict(op="motion", id=first, archived=False))
        row = lib.read(lib.DB)["motions"][first]
        self.assertEqual(row["tags"], ["跑", "慢跑"])
        self.assertTrue(row["favorite"])
        self.assertEqual((lib.MOTIONS / (first + ".rigmotion")).read_bytes(), self.raw)

    def test_two_level_categories(self):
        root = self.d / "scene"
        lib.edit(dict(op="category", name="特殊"))
        lib.edit(dict(op="category", name="连续", parent="特殊"))
        folder = root / "特殊" / "连续"
        folder.mkdir(parents=True)
        (folder / "中文名称.rigmotion").write_bytes(self.raw)
        (folder / "invalid.rigmotion").write_bytes(b"broken")
        result = lib.sync(root)
        self.assertEqual(result["added"], 1)
        self.assertEqual(len(result["warnings"]), 1)

        def row():
            return next(iter(lib.read(lib.DB)["motions"].values()))

        self.assertEqual(row()["category"], "特殊 / 连续")
        lib.edit(dict(op="removeCategory", name="特殊 / 连续"))
        self.assertEqual(row()["category"], "特殊")
        lib.edit(dict(op="removeCategory", name="特殊"))
        self.assertEqual(row()["category"], "未分类")

    def test_invalid_curve_does_not_write(self):
        for i, n in [(0, -300), (1, float("nan")), (2, 99999), (9, 1)]:
            src = example()
            src["tracks"]["body/spine01.rotateZ"]["curve"]["keys"][1][i] = n
            with self.assertRaises(ValueError):
                lib.add_motion(json.dumps(src).encode(), "x.rigmotion")
        self.assertEqual(list(lib.MOTIONS.iterdir()), [])
        with self.assertRaises(ValueError):
            lib.add_motion(self.raw, "x.fbx")

    def test_revision_cas_and_backup(self):
        doc = dict(
            name="测试", data={"format": "motion-studio-project-1", "tracks": []}
        )
        first = lib.save_project(doc)
        rev = lib.save_project(dict(first, data=doc["data"], name="新版本"))
        self.assertEqual(rev["rev"], 2)
        with self.assertRaises(ValueError):
            lib.save_project(dict(first, data=doc["data"]))
        file = lib.PROJECTS / (first["id"] + ".json")
        self.assertEqual(lib.read(file)["name"], "新版本")
        self.assertEqual(lib.read(lib.PROJECTS / "backup" / file.name)["name"], "测试")
        with self.assertRaises(ValueError):
            server.update(dict(op="deleteProject", **first))
        server.update(dict(op="deleteProject", **rev))
        self.assertTrue((lib.PROJECTS / "trash" / file.name).is_file())
        self.assertFalse(file.exists())

    def test_actor_stamp_and_read_only(self):
        path = self.d / "trusted.mb"
        path.write_bytes(b"placeholder")
        a = lib.add_actor(path)
        lib.add_actor(path)
        self.assertEqual(lib.read(lib.DB)["characters"][a]["revision"], 1)
        path.write_bytes(b"updated-test-scene")
        lib.add_actor(path)
        actor = lib.read(lib.DB)["characters"][a]
        self.assertEqual(actor["revision"], 2)
        self.assertEqual(path.read_bytes(), b"updated-test-scene")
        self.assertNotIn("file", server.index()["characters"][0])
        with self.assertRaises(ValueError):
            lib.identifier("../a")

    def test_http_local_origin_and_raw_bytes(self):
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def request(path, headers=None, raw=None):
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=3)
            conn.request(
                "POST" if raw else "GET", path, body=raw, headers=headers or {}
            )
            resp = conn.getresponse()
            data = resp.read()
            conn.close()
            return resp.status, data

        self.assertEqual(request("/api/library")[0], 200)
        self.assertEqual(request("/api/library", {"Host": "foreign.invalid"})[0], 403)
        self.assertEqual(
            request("/api/library", {"Origin": "https://foreign.invalid"})[0], 403
        )
        self.assertEqual(request("/api/upload", raw=self.raw)[0], 403)
        self.assertEqual(request("/api/stop", {"X-Studio": "1"}, b"invalid")[0], 403)
        self.assertEqual(request("/../library.py")[0], 404)
        self.assertEqual(request("/api/motion/../server.py")[0], 400)
        self.assertEqual(
            request(
                "/api/upload", {"X-Studio": "1", "X-Filename": "bad.fbx"}, self.raw
            )[0],
            400,
        )
        status, data = request(
            "/api/upload", {"X-Studio": "1", "X-Filename": "valid.rigmotion"}, self.raw
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            request("/api/motion/" + json.loads(data)["id"]), (200, self.raw)
        )

    def test_missing_maya_does_not_create_false_export(self):
        file = self.d / "a.mb"
        file.write_bytes(b"dummy")
        key = lib.add_actor(file)
        actor = lib.read(lib.DB)["characters"][key]
        lib.atomic(
            lib.actor_dir(actor) / "model.json.gz", gzip.compress(b'{"bones":[{}]}')
        )
        with self.assertRaises(ValueError):
            worker.previews(force=True)
        with self.assertRaises(ValueError):
            worker.export_fbx(
                dict(name="fail", actor=key, frames=1, fps=30, values="AAAA")
            )
        self.assertFalse(list(lib.OUTPUTS.iterdir()))


if __name__ == "__main__":
    unittest.main()
