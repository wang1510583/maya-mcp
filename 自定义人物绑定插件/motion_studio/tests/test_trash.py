"""Exercise the purge API only with synthetic files in a fresh private catalog."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import actor_files
import library as lib
import server
import worker
from test_catalog import example


class RecycleBin(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.outside = Path(temp.name).resolve()
        root = self.outside / "catalog"
        cfg = dict(DATA=root, DB=root / "library.json", JOBS=root / "jobs",
                   OUTPUTS=root / "exports")
        for ctx in (
            patch.multiple(lib, **cfg, PROJECTS=root / "projects", MOTIONS=root / "motions",
                           ACTORS=root / "actors", LIBRARY=self.outside / "native"),
            patch.multiple(worker, **cfg, MAYA=None, PENDING=set(), HISTORY=[]),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)
        lib.ensure_dirs()
        self.assertEqual(lib.DB.resolve(), root / "library.json")

    def request(self, kind, keys, **options):
        self.assertEqual(lib.DATA, self.outside / "catalog")
        return server.update(dict(op="purgeReview", kind=kind, ids=keys) | options)

    def confirm(self, kind, keys, token=None):
        if token is None:
            token = self.request(kind, keys)["token"]
        self.request(kind, keys, op="purge", token=token)

    def actor(self, name, asset=None):
        scene = self.outside / (name + ".mb")
        scene.write_bytes(b"external Maya scene")
        key = lib.add_actor(scene)
        db = lib.read(lib.DB)
        row = db["characters"][key]
        if asset:
            row["asset"] = asset
        row.update(revision=2, archived=True)
        lib.atomic(lib.DB, db)
        for revision in ("1", "2"):
            lib.atomic(lib.ACTORS / key / revision / "model.json.gz", b"model")
        return key

    def motion(self, name, archived=True):
        payload = json.dumps(dict(example(), name=name)).encode()
        key, _ = lib.add_motion(payload, name + ".rigmotion")
        if archived:
            lib.edit(dict(op="motion", id=key, archived=True))
        return key

    def test_scoped_review_then_confirm_and_reimport(self):
        first, second = self.motion("one"), self.motion("two")
        file = lib.MOTIONS / (first + ".rigmotion")
        data = file.read_bytes()
        before = lib.DB.read_bytes()
        review = self.request("motion", [first])
        self.assertEqual(review["eligible"], [first])
        self.assertEqual(lib.DB.read_bytes(), before)
        self.assertEqual(file.read_bytes(), data)
        self.confirm("motion", [first], review["token"])
        self.assertFalse(file.exists())
        self.assertEqual(set(lib.read(lib.DB)["motions"]), {second})
        self.assertTrue((lib.MOTIONS / (second + ".rigmotion")).is_file())
        self.assertEqual(lib.add_motion(data, "one.rigmotion"), (first, True))

    def test_invalid_targets_tampering_and_stale_confirmation(self):
        archived, active = self.motion("old"), self.motion("active", False)
        outside = self.outside / "protected.rigmotion"
        outside.write_bytes(b"do not touch")
        before = lib.DB.read_bytes()
        token = self.request("motion", [archived])["token"]
        for kind, ids, proof in [
            ("motion", [archived, active], token),
            ("motion", ["../../protected.rigmotion"], token),
            ("motion", [archived], "incorrect"),
            ("actor", [archived], token),
            ("unknown", [archived], token),
        ]:
            with self.subTest(kind=kind, ids=ids), self.assertRaises(ValueError):
                self.confirm(kind, ids, proof)
        self.assertEqual(outside.read_bytes(), b"do not touch")
        self.assertEqual(lib.DB.read_bytes(), before)
        lib.edit(dict(op="motion", id=archived, archived=False))
        with self.assertRaises(ValueError):
            self.confirm("motion", [archived], token)
        self.assertFalse(lib.read(lib.DB)["motions"][archived]["archived"])
        self.assertTrue((lib.MOTIONS / (archived + ".rigmotion")).is_file())

    def test_multiple_takes_keep_shared_fbx_until_last_reference(self):
        a, b = "a" * 24, "b" * 24
        raw = b"shared multi-take FBX"
        source = hashlib.sha256(raw).hexdigest()[:24]
        db = lib.read(lib.DB)
        for key in (a, b):
            db["motions"][key] = dict(
                id=key, name=key, archived=True, sourceFormat="fbx",
                fbx=dict(source=source, takeName=key),
            )
            lib.atomic(lib.standard_path(key), b"standard track")
        lib.atomic(lib.DB, db)
        original = lib.motion_path(db["motions"][a])
        original.write_bytes(raw)
        actor = self.actor("hero")
        for rev in ("1", "2"):
            base = lib.ACTORS / actor / rev
            for key in (a,b):
                for version in ("stride3", "stride4"):
                    lib.atomic(base / f"{key}.{lib.STANDARD}.{version}.gz", b"preview")
        self.confirm("motion", [a])
        self.assertEqual(original.read_bytes(), raw)
        self.assertFalse(lib.standard_path(a).exists())
        self.assertTrue(lib.standard_path(b).is_file())
        self.assertFalse(list(lib.ACTORS.rglob(a + ".*.gz")))
        self.assertEqual(len(list(lib.ACTORS.rglob(b + ".*.gz"))), 4)
        self.confirm("motion", [b])
        self.assertFalse(original.exists())
        self.assertFalse(lib.standard_path(b).exists())
        self.assertTrue((lib.ACTORS / actor / "2/model.json.gz").is_file())

    def test_actor_assets_and_external_scenes(self):
        def store(images):
            return actor_files.store(b"shared FBX", "hero.fbx", images, [])
        first = store({"cloth.png": b"cloth", "face.png": b"face"})
        second = store({"cloth.png": b"cloth"})
        a, b = self.actor("a", first), self.actor("b", second)
        assets = lib.ACTORS / "_assets"
        self.confirm("actor", [a])
        self.assertFalse((lib.ACTORS / a).exists())
        self.assertTrue((lib.ACTORS / b / "1/model.json.gz").is_file())
        self.assertEqual({f.name for f in assets.iterdir()},
                         {second["sha256"], second["textures"][0]["sha256"]})
        self.assertEqual((self.outside / "a.mb").read_bytes(), b"external Maya scene")
        self.confirm("actor", [b])
        self.assertFalse(assets.exists() and list(assets.iterdir()))
        self.assertEqual((self.outside / "b.mb").read_bytes(), b"external Maya scene")

    def test_bulk_skips_referenced_clips_and_both_project_actors(self):
        used, free = self.motion("used"), self.motion("free")
        target, source, extra = [self.actor(name) for name in ("target", "source", "extra")]
        project = dict(format="motion-studio-project-1", actor=target, source=source,
                       tracks=[dict(clips=[dict(motion=used)])])
        row = lib.save_project(dict(name="Shared project", data=project))
        for kind, held, removable, table in (
            ("motion", [used], free, "motions"),
            ("actor", [target, source], extra, "characters"),
        ):
            keys = [*held, removable]
            review = self.request(kind, keys)
            self.assertEqual(review["eligible"], [removable])
            self.assertEqual({x["id"] for x in review["blocked"]}, set(held))
            self.assertTrue(all(x["reason"] for x in review["blocked"]))
            self.confirm(kind, keys, review["token"])
            self.assertEqual(set(lib.read(lib.DB)[table]), set(held))
        self.assertEqual(lib.read(lib.PROJECTS / (row["id"] + ".json"))["data"], project)

    def test_blocks_current_track_or_newly_queued_worker(self):
        key = self.motion("in-use")
        held = self.request("motion", [key], used=[key])
        self.assertFalse(held["eligible"])
        token = self.request("motion", [key])["token"]
        worker.PENDING.add(("actor", key))
        with self.assertRaises(ValueError):
            self.confirm("motion", [key], token)
        self.assertTrue((lib.MOTIONS / (key + ".rigmotion")).exists())

    def test_linked_files_are_never_followed(self):
        key = self.motion("link")
        path = lib.MOTIONS / (key + ".rigmotion")
        outside = self.outside / "original"
        path.rename(outside)
        try:
            path.symlink_to(outside)
        except OSError:
            self.skipTest("Symlinks unavailable")
        before = lib.DB.read_bytes()
        with self.assertRaises(ValueError):
            self.confirm("motion", [key])
        self.assertTrue(path.is_symlink() and outside.is_file())
        self.assertEqual(lib.DB.read_bytes(), before)

    def test_native_profile_and_embedded_clip_references(self):
        key = self.motion("clip")
        actor = self.actor("hero")
        row = lib.read(lib.DB)
        row["characters"][actor]["nativeSources"] = [key]
        lib.atomic(lib.DB, row)
        raw = (lib.MOTIONS / (key + ".rigmotion")).read_bytes()
        profile = lib.MOTIONS / ".rigprofiles" / (hashlib.sha256(raw).hexdigest() + ".json")
        lib.atomic(profile, b"paired")
        self.confirm("motion", [key])
        self.assertFalse(profile.exists())
        self.assertEqual(lib.read(lib.DB)["characters"][actor]["nativeSources"], [])

    def test_atomic_failure_rolls_back_all_files(self):
        keys = [self.motion("one"), self.motion("two")]
        actor = self.actor("actor")
        for key in keys:
            lib.atomic(lib.ACTORS / actor / "1" / (key + ".gz"), b"preview")
        def snapshot():
            return {f.relative_to(lib.DATA): f.read_bytes()
                    for f in lib.DATA.rglob("*") if f.is_file()}
        before = snapshot()
        token = self.request("motion", keys)["token"]
        original = lib.atomic

        def fail_db(path, value):
            if path == lib.DB:
                raise OSError("simulated catalog failure")
            return original(path, value)

        with patch.object(lib, "atomic", side_effect=fail_db):
            with self.assertRaises((OSError, ValueError)):
                self.confirm("motion", keys, token)
        self.assertEqual(snapshot(), before)
