"""Round-trip static web reference poses through the same FBX reader as imports."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fbx_edit import Document
from fbx_fixture import fixture
from fbx_math import dot, reference, to_local, unit
from fbx_motion import READER, reader
from fbx_pose_export import posed_fbx
from test_fbx_edit import packet


def model_from(raw):
    nodes = reader(raw)["nodes"][1:]  # Exclude ufbx's synthetic scene root.
    bones = [dict(name=n["name"], parent=n["parent"] - 1) for n in nodes]
    transforms = np.array([n["rest"] for n in nodes], dtype=float)
    transforms[:, 7:] = np.abs(transforms[:, 7:])
    local = to_local(transforms, [b["parent"] for b in bones])
    return dict(bones=bones, reference=local.ravel().tolist())


@unittest.skipUnless(READER.is_file(), "Build the bundled FBX reader first")
class PoseExport(unittest.TestCase):
    def round_trip(self, raw, model, signs=None):
        snapshot = deepcopy(model)
        expected = reference(model)
        result = posed_fbx(raw, model)
        self.assertEqual(snapshot, model)
        check = reader(result)
        self.assertFalse(any(t["active"] for t in check["takes"]))
        nodes = {n["name"]: n for n in check["nodes"][1:]}
        self.assertEqual(len(nodes), len(model["bones"]))
        actual = np.asarray([nodes[b["name"]]["rest"] for b in model["bones"]])
        np.testing.assert_allclose(actual[:, :3], expected[:, :3], rtol=0, atol=1e-4)
        scales = expected[:, 7:] if signs is None else expected[:, 7:] * signs
        np.testing.assert_allclose(actual[:, 7:], scales, rtol=0, atol=1e-5)
        # Both quaternion signs are valid encodings of the same orientation.
        alignment = np.abs(dot(unit(actual[:, 3:7]), unit(expected[:, 3:7])))
        self.assertGreater(np.min(alignment), np.cos(np.deg2rad(.001)))
        return result

    def test_different_poses_keep_source_intact_and_remove_all_takes(self):
        raw = fixture(takes=("Walk", "Run"))
        model = model_from(raw)
        self.assertTrue(any(t["active"] for t in reader(raw)["takes"]))
        a = self.round_trip(raw, model)
        # The file writes parents depth-first; ufbx returns a different order.
        names = [b["name"] for b in model["bones"]]
        self.assertNotEqual(Document(raw).names, names)
        arm = names.index("rig0:LeftArm")
        model["reference"][arm * 10 + 3:arm * 10 + 7] = unit([.2, -.17, .35, .88]).tolist()
        model["reference"][:3] = [0., .018, 3.5]
        b = self.round_trip(raw, model)
        self.assertNotEqual(a, b)
        self.assertEqual(raw, fixture(takes=("Walk", "Run")))

    def test_mirrored_helper_preserves_reflection_and_child_world_poses(self):
        for scale in (b"-1,1,1", b"1,-1,1", b"1,1,-1"):
            with self.subTest(scale=scale):
                # A mirrored parent, a child that inherits the reflection
                # and a grandchild that cancels it with a second reflection.
                raw = fixture()
                for joint in (b"LeftShoulder", b"LeftForeArm"):
                    prefix, suffix = raw.split(b"Model::rig0:" + joint + b'"', 1)
                    raw = prefix + b"Model::rig0:" + joint + b'"' + suffix.replace(
                        b'"Lcl Scaling", "", "A",1,1,1', b'"Lcl Scaling", "", "A",' + scale, 1)
                model = model_from(raw)
                nodes = reader(raw)["nodes"][1:]
                signs = np.sign([n["rest"][7:] for n in nodes])
                reflected = {n["name"] for n,s in zip(nodes, signs) if np.prod(s) < 0}
                self.assertEqual(reflected, {"rig0:LeftShoulder", "rig0:LeftArm"})
                for i, bone in enumerate(model["bones"]):
                    if bone["name"].startswith("rig0:Left"):
                        model["reference"][i*10+3:i*10+7] = unit([.33, -.14, .19, .74]).tolist()
                self.round_trip(raw, model, signs)

    def test_zero_scale_in_source_cannot_be_exported_as_a_reflection(self):
        raw = fixture()
        collapsed = raw.replace(b'"Lcl Scaling", "", "A",1,1,1',
                                b'"Lcl Scaling", "", "A",0,1,1', 1)
        with self.assertRaises(ValueError):
            posed_fbx(collapsed, model_from(raw))

    def test_binary_scaled_pre_rotation_and_gimbal_lock(self):
        for version in (7400, 7500):
            with self.subTest(version=version):
                # Drop the intentionally incomplete animation stubs in packet().
                raw = Document(packet(version)).render({}, {})
                model = model_from(raw)
                model["reference"][:7] = [-8., 3., 11., .5, -.5, .5, .5]
                model["reference"][10:17] = [0., 4., 8., 0., 2**-.5, 0., 2**-.5]
                result = self.round_trip(raw, model)
                self.assertIn(b"PreRotation", result)
                self.assertIn(b'{"unknown": [\x00\x10]}', result)

    def test_ascii_z_up_units_pivot_and_post_rotation(self):
        raw = fixture(unit=100.)
        raw = raw.replace(b'"UpAxis", "int", "Integer", "",1', b'"UpAxis", "int", "Integer", "",2')
        raw = raw.replace(b'"FrontAxis", "int", "Integer", "",2', b'"FrontAxis", "int", "Integer", "",1')
        properties = b'''P: "RotationActive", "bool", "", "",1
    P: "PreRotation", "Vector3D", "Vector", "",15,24,-132
    P: "PostRotation", "Vector3D", "Vector", "",-25,-5,-8
    P: "RotationPivot", "Vector3D", "Vector", "",0.1,0.3,0.5
    P: "RotationOrder", "enum", "", "",4
    P: "Lcl Rotation",'''
        raw = raw.replace(b'P: "Lcl Rotation",', properties, 1)
        model = model_from(raw)
        model["reference"][:3] = [-2.5, 7.25, 4.75]
        model["reference"][3:7] = unit([.37, .6, -.22, .4]).tolist()
        result = self.round_trip(raw, model)
        self.assertIn(b'"PostRotation"', result)
        self.assertIn(b'"RotationPivot"', result)

    def test_reject_ambiguous_or_incompatible_bones_and_bad_transforms(self):
        raw = fixture()
        model = model_from(raw)
        for name in ("missing", model["bones"][1]["name"]):
            bad = deepcopy(model)
            bad["bones"][0]["name"] = name
            with self.assertRaises(ValueError):
                posed_fbx(raw, bad)
        with self.assertRaises(ValueError):
            posed_fbx(fixture(double=True), dict(bones=[dict(name="Root", parent=-1)],
                                                reference=model["reference"][:10]))
        for index, value in ((0, float("nan")), (7, 0.), (7, 1.25)):
            bad = deepcopy(model)
            bad["reference"][index] = value
            with self.assertRaises(ValueError):
                posed_fbx(raw, bad)


if __name__ == "__main__":
    unittest.main()
