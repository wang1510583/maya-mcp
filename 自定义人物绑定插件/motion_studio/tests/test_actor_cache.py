"""Portable character cache tests, independent of real user scenes."""

import base64
import gzip
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zipfile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import actor_cache as cache


def pack(data, fmt="<f4"):
    return base64.b64encode(np.asarray(data, fmt).tobytes()).decode("ascii")


def bundle(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in files.items():
            z.writestr(k, v)
    return data.getvalue()


def model():
    # Split centre, bare hands, no head, three-joint legs. Each vertex has UVs
    # and the same single influence, padded to the four-weight shader format.
    chains = dict(body=[1, 2, 3], arm_L=[4, 5, 6], arm_R=[7, 8, 9],
                  leg_L=[10, 11, 12], leg_R=[13, 14, 15])
    parents = [-1, 0, 0, 2, 3, 4, 5, 3, 7, 8, 1, 10, 11, 1, 13, 14]
    bones = [dict(name="bone" + str(i), part="body", parent=p) for i,p in enumerate(parents)]
    trs = [0, 1, 0, 0, 0, 0, 1, 1, 1, 1] * len(bones)
    vertices = [xyz + [0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0]
                for xyz in ([0, 0, 0], [1, 0, 0], [0, 1, 0])]
    mesh = dict(name="body", vertex=pack(vertices), joints=[1], inverse=pack(np.eye(4)),
                groups=[dict(material="uniform", index=pack([0, 1, 2], "<u4"))],
                visible=True, vertices=3, triangles=1, bounds=[0, 0, 0, 1, 1, 0])
    return dict(format="motion-studio-actor-1", version="FBX", bones=bones, chains=chains,
                digits={"hand_L": [[] for _ in range(5)]}, base=trs, reference=trs[:],
                materials={"uniform": dict(color=[.4, .4, .4])}, meshes=[mesh])


class ActorCacheTest(unittest.TestCase):
    def setUp(self):
        self.actor = model()
        self.raw = json.dumps(self.actor).encode()
        self.zipped = gzip.compress(self.raw)

    def test_raw_json_gzip_and_nested_zip(self):
        for raw in (self.raw, self.zipped, bundle({"person/1/model.json.gz": self.zipped})):
            actor, previews = cache.parse(raw)
            self.assertEqual(actor["bones"], self.actor["bones"])
            self.assertFalse(previews)

    def test_reject_non_assets_and_paths(self):
        for raw in (b"PK-invalid", b"not json", gzip.compress(b"{}"), self.zipped[:-4]):
            with self.assertRaises(ValueError):
                cache.parse(raw)
        for name in ("../bad.gz", "/tmp/model.json", "C:/model.json.gz", "a\\model.json.gz",
                     "run.py", "model.json", "hidden/model.json.gz"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                cache.parse(bundle({"model.json.gz": self.zipped, name:self.zipped}))
        with patch.object(cache, "MODEL_MAX", len(self.raw) - 1), self.assertRaises(ValueError):
            cache.parse(self.zipped)

    def test_reject_invalid_skeleton_or_skin(self):
        for change in (lambda a: a["bones"][1].update(parent=1),
                       lambda a: a["chains"].update(arm_L=[4, 12, 6]),
                       lambda a: a["base"].__setitem__(0, float("nan")),
                       lambda a: a["meshes"][0].update(joints=[16]),
                       lambda a: a["meshes"][0].update(vertex=pack([0] * 48)),
                       lambda a: a["meshes"][0]["groups"][0].update(index=pack([0, 1, 3], "<u4")),
                       lambda a: a["materials"]["uniform"].update(map="https://invalid/image.png"),
                       lambda a: a.update(script="invalid")):
            actor = model()
            change(actor)
            with self.assertRaises(ValueError):
                cache.parse(json.dumps(actor).encode())

    def test_preview_matches_catalog_and_skeleton(self):
        key = "a" * 24
        preview = dict(format="motion-studio-preview-1", times=[0, 1], boneCount=16,
                       values=pack(self.actor["base"] * 2), solved={"curves": 1})

        def content():
            return bundle({"1/model.json.gz": self.zipped, "1/"+key+".gz":
                           gzip.compress(json.dumps(preview).encode())})

        db = {"motions": {key: {"duration": 1}}}
        with patch.object(cache.lib, "DB", Path(__file__)), patch.object(cache.lib, "read", return_value=db):
            parsed = cache.parse(content())[1]
            self.assertEqual(json.loads(gzip.decompress(parsed[key]))["times"], [0, 1])
            preview["solved"]["source"] = "native-preview"
            self.assertFalse(cache.parse(content())[1])
            preview["boneCount"] = 15
            with self.assertRaises(ValueError):
                cache.parse(content())


if __name__ == "__main__":
    unittest.main()
