"""Offline FBX regression tests, using only synthetic skeletons and a temporary catalog."""

import base64
import copy
import gzip
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fbx_motion as fbx
import library as lib
import worker
import standard_motion as standard
from standard_rig import humanoid
from tools.curve_fit import fitted_order, slopes
from fbx_contacts import plant_toe, planted, stationary, steady_rotation, toe_rolls
from fbx_fixture import BODY, fixture
from fbx_math import length, reference, rotate, swing, world
from fbx_retarget import Fit, fit_knee
from fbx_skeleton import Skeleton, classify, head_chain


def target_model(scale=1.0):
    bones = []
    values = []
    for i, (name, parent, x, y, z) in enumerate(BODY):
        bones.append(dict(name=("actor:" + name), parent=parent))
        values.extend([x * scale, y * scale, z * scale, 0, 0, 0, 1, 1, 1, 1])
    chains = dict(
        body=[1, 2, 3],
        head=[4, 5],
        shoulder_L=[6],
        shoulder_R=[14],
        arm_L=[7, 8, 9],
        arm_R=[15, 16, 17],
        leg_L=[10, 11, 12, 13],
        leg_R=[18, 19, 20, 21],
    )
    soles = {
        k: [dict(index=row[2], point=[0, -10 * scale, 0], floor=0)]
        for k, row in chains.items()
        if k.startswith("leg")
    }
    return dict(
        bones=bones,
        reference=values,
        base=values,
        chains=chains,
        soles=soles,
        meshes=[],
        digits={},
    )


def unpack(clip):
    return (
        np.frombuffer(base64.b64decode(clip["values"]), "<f4")
        .reshape(len(clip["times"]), -1, 10)
        .astype(float)
    )


def poses(clip, model):
    return world(unpack(clip), [b["parent"] for b in model["bones"]])


class Roles(unittest.TestCase):
    def test_aliases_and_helpers(self):
        for name, role in [
            ("Bip189FBXASC032LFBXASC032Forearm", "forearm_L"),
            ("Bob:mixamorig:RightUpLeg", "thigh_R"),
            ("mixamorigLeftHandPinky2", "pinky_L"),
            ("Bip001 L Finger02", "thumb_L"),
            ("Root_M", "hips"),
            ("NeckPart1_M", "neck"),
            ("Head_M", "head"),
            ("Scapula_R", "clavicle_R"),
            ("ThumbFinger1_L", "thumb_L"),
            ("IndexFinger2_L", "index_L"),
            ("MiddleFinger1_R", "middle_R"),
            ("RingFinger1_R", "ring_R"),
            ("PinkyFinger3_L", "pinky_L"),
            ("DEF-upper_arm.R", "upperarm_R"),
            ("DEF-forearm.L", "forearm_L"),
            ("clavicle_l", "clavicle_L"),
            ("CC_Base_R_Calf", "calf_R"),
            ("左手腕", "wrist_L"),
            ("ik_foot_l", None),
            ("hand_r_end", None),
            ("lowerarm_twist_01_l", None),
            ("UN_L_F_Meta_Index_1", None),
            ("UN_L_F_Index_1", "index_L"),
            ("UN_sp_Spine_5_Pelvis", "hips"),
            ("UN_Skull", "head"),
        ]:
            with self.subTest(name=name):
                self.assertEqual(classify(name), role)

    def test_segmented_limb_bend(self):
        nodes = [dict(name="", parent=-1, joint=False, rest=[0, 0, 0])]
        for name, parent, x, y, z in BODY:
            nodes.append(dict(name=name, parent=parent + 1, joint=True, rest=[x, y, z]))
        # Insert four helper joints in a single arm. Keep indices parent-first.
        nodes = nodes[:8]
        nodes.extend(
            dict(
                name="UN_j_L__Arm_0" + str(i),
                parent=7 + i,
                joint=True,
                rest=[i, 13 - max(0, i - 2), 0],
            )
            for i in range(5)
        )
        nodes.extend(
            [
                dict(name="LeftHand", parent=12, joint=True, rest=[5, 10, 0]),
                dict(name="RightHand", parent=4, joint=True, rest=[-5, 10, 0]),
            ]
        )
        sk = Skeleton(nodes)
        roles = dict(
            hips=2,
            clavicle_L=7,
            wrist_L=13,
            wrist_R=14,
            foot_L=7,
            foot_R=6,
            thigh_L=6,
            calf_L=7,
            thigh_R=2,
            calf_R=4,
            upperarm_R=6,
            forearm_R=7,
        )
        self.assertTrue(sk.complete_links(roles))
        self.assertEqual([roles["upperarm_L"], roles["forearm_L"]], [8, 10])

    def test_math_and_contacts(self):
        x = np.array([1.0, 0, 0])
        np.testing.assert_allclose(rotate(swing(x, -x), x), -x, atol=1e-9)
        times = np.arange(12) / 60.0
        held = np.zeros((12, 3))
        travel = np.arange(36).reshape(12, 3)
        self.assertEqual(stationary(times, held, travel, 60.0), [(0, 11)])
        self.assertEqual(stationary(times, held, held, 60.0), [])
        self.assertEqual(stationary(times, travel, held, 60.0), [])

    def test_ankle_hold_filters_tangent_ringing_without_erasing_authored_steps(self):
        times = np.arange(13) / 60
        keys = np.arange(0, 13, 2)
        hips = np.zeros((13, 3))
        hips[:, 2] = np.arange(13)
        foot = np.zeros_like(hips)
        foot[1::2, 1] = 0.12
        self.assertEqual(stationary(times, foot, hips, 80), [])
        self.assertEqual(planted(times, keys, foot, hips, 80), [(0, 12)])
        self.assertEqual(planted(times, np.arange(13), foot, hips, 80), [])
        foot[7, 1] = 2
        self.assertEqual(planted(times, keys, foot, hips, 80), [])
        rot = np.tile([0.0, 0.0, 0.0, 1.0], (13, 1))
        rot[1::2, 0] = 0.003
        rot[1::2, 3] = np.sqrt(1 - 0.003**2)
        self.assertFalse(steady_rotation(times, np.arange(13), rot, 0, 12))
        self.assertTrue(steady_rotation(times, keys, rot, 0, 12))
        self.assertTrue(np.all(rot == rot[0]))

    def test_forefoot_support_allows_the_heel_to_lift(self):
        times = np.arange(13) / 60
        toe = np.zeros((13, 3))
        toe[:, 2] = np.r_[-6, -3, np.zeros(9), 3, 6]
        ankle = toe.copy()
        ankle[:, 1] = 9 + 0.5 * np.arange(13)
        args = (times, ankle, toe, np.zeros(13), 90)
        spans = toe_rolls(*args, [])
        self.assertEqual(spans, [(2, 10)])
        self.assertEqual(toe_rolls(*args, [(5, 8)]), [])
        self.assertEqual(toe_rolls(times, ankle, toe, np.ones(13) * 6, 90, []), [])
        foot = ankle.copy()
        foot[2:11, 2] += np.linspace(-1, 1, 9)
        offset = toe - ankle
        before = foot.copy()
        self.assertEqual(plant_toe(times, foot, offset, ankle[:, 1], spans, 90), spans)
        np.testing.assert_allclose((foot + offset)[2:11], 0, atol=1e-8)
        np.testing.assert_allclose(foot[:, 1], before[:, 1])
        np.testing.assert_allclose(foot[[0, -1]], before[[0, -1]])

    def test_duplicate_loop_key_requires_a_finished_cycle_and_no_subframe_edit(self):
        times = np.arange(13) / 60
        keys = times[::2]
        travel = np.zeros((13, 3))
        travel[:, 2] = np.minimum(np.arange(13), 10) * 5.0
        pose = np.tile([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0], (13, 2, 1))
        pose[:, :, :3] += travel[:, None, :]

        def detect(authored):
            return standard.loop_end(pose, times, 30, authored, travel, 90)

        self.assertEqual(detect(keys), times[10])
        self.assertIsNone(detect(times))
        pose[-1, 1, 1] += 0.1
        self.assertIsNone(detect(keys))
        pose[-1, 1, 1] -= 0.1
        pose[0, 0, 0] += 3
        self.assertIsNone(detect(keys))

    def test_lower_neck_helper_is_used_only_when_not_registered_as_torso(self):
        model = humanoid()
        head = model["chains"]["head"]
        model["chains"]["head"] = head[1:]
        self.assertEqual(head_chain(model), head)
        model["chains"]["body"].append(head[0])
        self.assertEqual(head_chain(model), head[1:])

    def test_planted_step_keeps_knee_flexion_at_the_edge_of_reach(self):
        model = humanoid()
        base = reference(model)
        times = np.arange(8) / 60.0
        fit = Fit(
            model,
            model["chains"],
            model["digits"],
            base,
            np.tile(base, (8, 1, 1)),
            times,
        )
        fit.trunk()
        fit.limbs()
        feet, spans = fit.contact_tracks(times)
        feet[:, :, 2] += 10.0
        fit.legs(feet, spans)
        pose = world(fit.local(), [b["parent"] for b in model["bones"]])
        for side in ("leg_L", "leg_R"):
            leg = pose[0, model["chains"][side], :3]
            a, b = np.diff(leg[:3], axis=0)
            angle = np.degrees(np.arccos(a @ b / (length(a) * length(b))))
            self.assertGreater(angle, 6.5)
            np.testing.assert_allclose(leg[2, 1:], [9, 10], atol=1e-6)

    def test_cubic_tangents_match_guide_values_and_keep_the_key_endpoints(self):
        def pos(t):
            return 3 + 5 * t - 4 * t * t + 1.2 * t**3

        for p, q in [(1 / 3, 2 / 3), (0.536, 0.768), (0.232, 0.464)]:
            result = slopes(pos(0), pos(1), pos(p), pos(q), False, p, q)
            np.testing.assert_allclose(result, [5, 5 - 8 + 3.6], atol=1e-8)
        self.assertEqual(slopes(0, 1, 4, 3, True, 1 / 3, 2 / 3), (1, 1))
        plain = [0, 0, 0, 0, 0, 0, 1, 1, 1, 1]
        gimbal = [0, 0, 0, 0, 2**-0.5, 0, 2**-0.5, 1, 1, 1]
        self.assertEqual(fitted_order(plain + plain, 2, 1, 0), 0)
        self.assertIn(fitted_order(plain + gimbal, 2, 1, 0), (1, 2, 3, 4))

    def test_invalid_fbx_tangent_data_cannot_reach_maya(self):
        samples = np.zeros(14, dtype="<f4")
        data = dict(
            bones=[1],
            times=[[0.25, 0.75]],
            values=base64.b64encode(samples).decode("ascii"),
        )
        self.assertEqual(worker.tangent_guides(data, 2, 4), data)
        self.assertIsNone(worker.tangent_guides(None, 2, 4))
        samples[0] = float("inf")
        for change in [
            dict(bones=[4]),
            dict(bones=[-1]),
            dict(bones=[1, 1]),
            dict(times=[[0, 1]]),
            dict(times=[[0.5, 0.51]]),
            dict(times=[]),
            dict(values=""),
            dict(values=base64.b64encode(samples).decode("ascii")),
        ]:
            with self.assertRaises(ValueError):
                worker.tangent_guides(dict(data, **change), 2, 4)

    def test_lifting_foot_restores_bend_without_releasing_a_planted_step(self):
        model = humanoid()
        base = reference(model)
        times = np.arange(8) / 60
        fit = Fit(
            model,
            model["chains"],
            model["digits"],
            base,
            np.tile(base, (len(times), 1, 1)),
            times,
        )
        fit.trunk()
        fit.limbs()
        feet, spans = fit.contact_tracks(times)
        feet[:, :, 1] = 6
        feet[:, :, 2] += 10
        spans["leg_R"] = [(0, len(times) - 1)]
        fit.legs(feet, spans)
        pose = world(fit.local(), [b["parent"] for b in model["bones"]])
        left = model["chains"]["leg_L"]
        right = model["chains"]["leg_R"]
        np.testing.assert_allclose(
            length(pose[:, left[2], :3] - pose[:, left[0], :3]),
            length(base[left[2], :3] - base[left[0], :3]),
            atol=1e-6,
        )
        np.testing.assert_allclose(pose[:, right[2], 1], 15.0, atol=1e-6)
        np.testing.assert_allclose(pose[:, right[2], 2], 10.0, atol=1e-6)

    def test_negative_start_step_and_subframe(self):
        start, original, times = fbx.timing(
            [[1, 3, [-0.125, -0.011, 0.25], [1, -2]]], 24
        )
        self.assertEqual(start, -0.125)
        np.testing.assert_allclose(original, [0, 0.114, 0.375])
        self.assertTrue(all(t in times for t in original))
        self.assertTrue(any(0 < original[1] - t < 2.0e-6 for t in times))
        self.assertTrue(any(0 < t - original[1] < 2.0e-6 for t in times))
        self.assertTrue(np.all(np.diff(times) > 0))
        with self.assertRaises(ValueError):
            fbx.timing([[1, 1, [0.0, 601.0], []]], 60)

    def test_folded_leg_respects_both_reach_limits_and_floor(self):
        starts = np.array([[0.0, 21.0, 0.0], [0.0, 80.0, 0.0]])
        goals = np.array([[1.0, 0.0, 0.0], [70.0, -5.0, 0.0]])
        upper = np.tile([0.0, -26.0, 0.0], (2, 1))
        lower = np.tile([0.0, -53.0, 0.0], (2, 1))
        pole = np.tile([0.0, 0.0, 1.0], (2, 1))
        a, b = fit_knee(
            starts, goals, upper, lower, pole, 26.0, 53.0, np.array([8.0, 8.0])
        )
        result = starts + rotate(a, upper) + rotate(b, lower)
        np.testing.assert_allclose(result[:, 1], [8.0, 8.0], atol=1e-5)
        distances = length(result - starts)
        self.assertTrue(np.all((distances > 27.0) & (distances < 79.0)))


@unittest.skipUnless(
    fbx.READER.is_file(), "build tools/fbx_reader before running FBX integration tests"
)
class Import(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = path = Path(temp.name)
        for ctx in [
            patch.multiple(
                lib,
                DATA=path,
                DB=path / "library.json",
                MOTIONS=path / "motions",
                ACTORS=path / "actors",
                OUTPUTS=path / "exports",
                JOBS=path / "jobs",
                PROJECTS=path / "projects",
            ),
            patch.multiple(
                worker,
                DATA=path,
                DB=path / "library.json",
                JOBS=path / "jobs",
                MAYA=None,
            ),
        ]:
            ctx.start()
            self.addCleanup(ctx.stop)
        lib.ensure_dirs()

    def record(self, raw, opts=None):
        result = lib.import_motions(raw, "挥手.FBX", config=opts)
        return lib.read(lib.DB)["motions"][result["id"]]

    def test_standard_track_is_a_pose_at_reference_and_shared_without_a_source(self):
        raw = fixture()
        row = self.record(raw)
        self.assertTrue(row["standard"])
        self.assertEqual(lib.read(lib.DB)["characters"], {})
        self.assertEqual(row["canonical"]["samples"], 61)
        track = lib.standard_path(row["id"])
        before = track.read_bytes()
        with standard.archive(row, before) as data:
            manifest = standard.manifest(row, data)
            rig = manifest["rig"]
            self.assertEqual(rig, humanoid())
            self.assertEqual(len(rig["bones"]), 57)
            self.assertEqual(len(rig["digits"]["hand_R"]), 5)
            frames = standard.local_pose(rig, data)
            reference = np.asarray(rig["reference"]).reshape(-1, 10)
            # T-stance in the FBX, A-stance in the standard rest channels.
            np.testing.assert_allclose(frames[0], reference, atol=1e-6)
            self.assertLess(reference[rig["chains"]["arm_L"][1], 1], -10)
            np.testing.assert_allclose(length(frames[..., 3:7]), 1, atol=1e-8)
            self.assertTrue(
                np.all(np.sum(frames[1:, :, 3:7] * frames[:-1, :, 3:7], axis=-1) >= 0)
            )
            self.assertFalse(np.allclose(frames[0], frames[30]))
        # Play on an actor that didn't exist at ingest. No FBX parse or Maya.
        lib.motion_path(row).rename(self.root / "offline.fbx")
        with patch.object(fbx, "reader", side_effect=AssertionError("FBX reparse")):
            standard_clip = fbx.preview(None, row)
            self.assertEqual(standard_clip["boneCount"], 57)
            for scale in (0.6, 1.0, 1.8):
                clip = fbx.preview(None, row, target_model(scale))
                self.assertEqual(clip["solved"]["standard"], lib.STANDARD)
                self.assertEqual(
                    clip["solved"]["method"], "direct" if scale == 1 else "human"
                )
            self.assertEqual(track.read_bytes(), before)

    def test_maya_solve_on_uncatalogued_skeleton_and_reject_bad_parent(self):
        import maya_bridge

        row = self.record(fixture())
        model = humanoid()
        model["meshes"] = ["ignored"]
        self.assertEqual(maya_bridge.target(model)["meshes"], [])
        result = maya_bridge.solve(dict(id=row["id"], model=model))
        self.assertEqual(result["boneCount"], 57)
        self.assertEqual(result["values"], fbx.preview(None, row)["values"])
        model["bones"][1]["parent"] = 1
        with self.assertRaises(ValueError):
            maya_bridge.solve(dict(id=row["id"], model=model))

    def test_same_normalized_skeleton_across_names_and_units(self):
        a = self.record(fixture())
        b = self.record(fixture(anonymous=True, unit=100.0))
        self.assertNotEqual(a["id"], b["id"])
        with (
            standard.archive(a, fbx.cached(a)) as left,
            standard.archive(b, fbx.cached(b)) as right,
        ):
            self.assertEqual(
                standard.manifest(a, left)["rig"], standard.manifest(b, right)["rig"]
            )
            for key in ("times", "pelvis", "root", "rotations", "feet"):
                np.testing.assert_allclose(left[key], right[key], atol=1e-5)

    def test_direct_only_for_matching_anatomy_and_no_manual_override(self):
        raw = fixture()
        model = target_model()
        model["bones"][0]["name"] = "DifferentRoot"
        row = self.record(raw)
        self.assertEqual(fbx.preview(None, row, model)["solved"]["method"], "direct")
        model["bones"][0]["name"] = "Root"
        manual = self.record(raw, {"basis": "frame", "frame": 15})
        self.assertEqual(fbx.preview(None, manual, model)["solved"]["method"], "human")
        self.assertNotEqual(row["id"], manual["id"])
        self.assertEqual(len(list(lib.MOTIONS.glob("*.fbx"))), 1)
        with standard.archive(manual, fbx.cached(manual)) as tracks:
            pose = standard.local_pose(humanoid(), tracks)
            neutral = np.asarray(humanoid()["reference"]).reshape(-1, 10)
            np.testing.assert_allclose(pose[30], neutral, atol=1e-6)

    def test_map_preview_uses_source_nodes_and_take_poses(self):
        raw = fixture(takes=("first", "second"))
        first = fbx.inspect(raw, lib.read(lib.DB))
        second = fbx.inspect(raw, lib.read(lib.DB), 1)
        self.assertEqual(first["errors"], {})
        self.assertEqual(first["centerParent"], 1)
        for item, y in [(first, 24), (second, 36)]:
            self.assertEqual(len(item["nodes"]), len(BODY))
            self.assertEqual(item["nodes"][1]["parent"], 1)
            pose = item["motion"]
            points = np.frombuffer(base64.b64decode(pose["values"]), "<f4").reshape(
                len(pose["frames"]), len(pose["ids"]), 3
            )
            self.assertEqual(pose["frames"][15], 15.0)
            self.assertAlmostEqual(points[15, 0, 1], y)
        tree = [
            [n["parent"], n["name"], n["joint"], n["position"]] for n in first["nodes"]
        ]
        args = dict(tree=tree, roles=first["roles"], centerParent=1)
        self.assertEqual(fbx.validate_mapping(args)["errors"], {})
        args["centerParent"] = first["roles"]["foot_L"]
        self.assertIn("hips", fbx.validate_mapping(args)["errors"])
        with self.assertRaises(ValueError):
            self.record(
                raw,
                dict(
                    skeleton=first["skeleton"],
                    roles=first["roles"],
                    centerParent=args["centerParent"],
                ),
            )

    def test_dual_center_combines_animated_parent_and_pelvis_once(self):
        # Both joints rotate, and a nonstandard parent carries the travel.
        raw = (
            fixture()
            .replace(b"rig0:Root", b"rig0:GroundDriver")
            .replace(b'10003,10002,"d|Y"', b'10003,10002,"d|Z"')
            .replace(b"10004,107,", b"10004,101,")
            .replace(b"10006,116,", b"10006,100,")
        )
        info = fbx.inspect(raw, lib.read(lib.DB))
        config = dict(
            skeleton=info["skeleton"],
            roles=info["roles"],
            centerParent=1,
            remember=True,
            basis="rest",
        )
        row = self.record(raw, config)
        self.assertEqual(row["fbx"]["centerParent"], 1)
        self.assertEqual(fbx.inspect(raw, lib.read(lib.DB))["centerParent"], 1)
        self.assertEqual(self.record(raw)["id"], row["id"])
        model = target_model()
        result = poses(fbx.preview(None, row, model), model)
        source = fbx.reader(raw, 0, [1, 2], [0.5])[0]
        self.assertGreater(abs(source[0, 2]), 10)
        np.testing.assert_allclose(result[30, 0, :3], source[0, :3], atol=1e-5)
        np.testing.assert_allclose(result[30, 1, [0, 2]], source[1, [0, 2]], atol=1e-5)
        self.assertAlmostEqual(abs(result[30, 1, 3:7] @ source[1, 3:7]), 1.0, places=6)
        self.assertNotEqual(
            row["id"], self.record(raw, dict(config, centerParent=0))["id"]
        )

    def test_split_torso_biped_is_imported_without_the_mapping_dialog(self):
        # Root at waist level. Pelvis carries the legs, its sibling Spine
        # carries both arms. A horizontal root curve belongs to the COM.
        for anonymous in (False, True):
            raw = (
                fixture(anonymous=anonymous)
                .replace(b'C: "OO",102,101', b'C: "OO",102,100')
                .replace(b'"A",0.0,90.0,0.0', b'"A",0.0,-4.0,0.0', 1)
                .replace(b'"A",0.0,0.0,0.0', b'"A",0.0,94.0,0.0', 1)
                .replace(b'"d|Y"', b'"d|X"')
            )
            info = fbx.inspect(raw, lib.read(lib.DB))
            self.assertEqual(info["errors"], {})
            self.assertEqual(info["centerParent"], 1)
            self.assertEqual(info["detected"]["roles"], info["roles"])
            self.assertEqual(info["method"], "hierarchy" if anonymous else "names")
            sk = Skeleton(fbx.reader(raw)["nodes"])
            chains, _ = sk.resolve(info["roles"])
            self.assertEqual(chains["body"], [2, 3, 6])
            row = self.record(raw)
            self.assertEqual(row["canonical"]["travel"], [0, 0, 0])
            self.assertEqual(row["curves"], 3)
            fitted = poses(fbx.preview(None, row), humanoid())
            self.assertGreater(fitted[30, 1, 0], 20.0)
            self.assertAlmostEqual(fitted[30, 0, 0], 0.0)
            tree = [
                [n["parent"], n["name"], n["joint"], n["position"]]
                for n in info["nodes"]
            ]
            self.assertFalse(
                fbx.validate_mapping(dict(tree=tree, **info["detected"]))["errors"]
            )

    def test_horizontal_ground_root_is_preserved_once(self):
        raw = fixture().replace(b'"d|Y"', b'"d|Z"')
        row = self.record(raw)
        rig = target_model(1.4)
        clip = fbx.preview(None, row, rig)
        fitted = poses(clip, rig)
        np.testing.assert_allclose(fitted[[0, 30, 60], 0, 2], [0, 33.6, 0], atol=1e-4)
        np.testing.assert_allclose(fitted[:, 1, 2], fitted[:, 0, 2], atol=1e-4)
        np.testing.assert_allclose(unpack(clip)[:, 1, 2], 0, atol=1e-5)
        np.testing.assert_allclose(
            poses(fbx.preview(None, row), humanoid())[30, 0, 2],
            24 * 89.5 / (2 * np.hypot(40, 4)),
            atol=1e-5,
        )

    def test_unwrap_dense_forearm_before_normalization_and_exact_playback(self):
        raw = (
            fixture()
            .replace(b"0,23093079000,46186158000", b"0,1539538600,3079077200")
            .replace(b"0,55,0", b"-85,269,265")
            .replace(b"10004,107,", b"10004,108,")
        )
        original = raw.replace(b"-85,269,265", b"-85,-91,-95")
        row = self.record(raw)
        reference = self.record(original)
        self.assertEqual(row["canonical"]["rotationRepairs"][0]["ranges"], [[0.0, 1.0]])
        self.assertNotIn("rotationRepairs", reference["canonical"])
        self.assertEqual(lib.motion_path(row).read_bytes(), raw)
        self.assertEqual(row["times"], reference["times"])
        self.assertEqual(row["keys"], reference["keys"])
        for target in (None, target_model(), target_model(0.6)):
            a = unpack(fbx.preview(None, row, target))
            b = unpack(fbx.preview(None, reference, target))
            np.testing.assert_allclose(a[:, :, :3], b[:, :, :3], atol=2e-5)
            np.testing.assert_allclose(
                np.abs(np.sum(a[:, :, 3:7] * b[:, :, 3:7], axis=-1)), 1, atol=1e-6
            )
        # A user-supplied reference probe also uses the repaired interval
        # without being inserted as a key or a cached playback sample.
        manual = self.record(raw, dict(basis="frame", frame=0.7))
        self.assertEqual(manual["canonical"]["samples"], row["canonical"]["samples"])
        self.assertEqual(manual["times"], row["times"])
        self.assertEqual(
            fbx.preview(None, manual)["times"], fbx.preview(None, row)["times"]
        )

    def test_upgrade_rotation_scan_invalidates_only_a_changed_actor_preview(self):
        raw = (
            fixture()
            .replace(b"0,23093079000,46186158000", b"0,1539538600,3079077200")
            .replace(b"0,55,0", b"-85,269,265")
            .replace(b"10004,107,", b"10004,108,")
        )
        actor = dict(id="a" * 20, revision=1)
        for source, changed in ((raw, True), (fixture(), False)):
            with patch.object(fbx, "repair_rotations", return_value=[]):
                saved = self.record(source)
            key = saved["id"]
            db = lib.read(lib.DB)
            db["motions"][key]["canonical"].pop("interpolation")
            lib.atomic(lib.DB, db)
            oldpath = worker.cache_file(actor, key)
            worker.run_task(dict(kind="standard", id="abc1234567891234", inputs=[key]))
            new = lib.read(lib.DB)["motions"][key]
            self.assertEqual(new["canonical"]["interpolation"], lib.INTERPOLATION)
            self.assertEqual(worker.cache_file(actor, key) != oldpath, changed)
            self.assertEqual(
                new["canonical"]["sha256"] != saved["canonical"]["sha256"], changed
            )
            self.assertEqual(lib.motion_path(new).read_bytes(), source)
            with patch.object(
                fbx, "reader", side_effect=AssertionError("already converted")
            ):
                fbx.ensure_standard(new, upgrade=True)

    def test_legacy_upgrade_and_repair_retain_metadata_and_ids(self):
        raw = fixture()
        row = self.record(raw)
        key = row["id"]
        path = lib.standard_path(key)
        lib.edit(dict(op="motion", id=key, name="Custom", tags=["keep"], favorite=True))
        before = lib.read(lib.DB)
        saved = before["motions"][key]
        saved.pop("canonical")
        saved["standard"] = False
        lib.atomic(lib.DB, before)
        path.unlink()
        task = dict(kind="standard", id="abc1234567891234", inputs=[key])
        with patch.object(
            worker, "launch", side_effect=AssertionError("Unexpected Maya")
        ):
            worker.run_task(task)
        current = lib.read(lib.DB)["motions"][key]
        self.assertIsNotNone(fbx.cached(current))
        for k, v in saved.items():
            if k != "standard":
                self.assertEqual(current[k], v)
        path.write_bytes(b"bad cache")
        self.assertIsNone(fbx.cached(current))
        fbx.preview(None, current)
        self.assertIsNotNone(fbx.cached(lib.read(lib.DB)["motions"][key]))
        self.assertEqual(lib.motion_path(current).read_bytes(), raw)
        path.unlink()
        lib.motion_path(row).write_bytes(b"not the original")
        with self.assertRaisesRegex(ValueError, "校验"):
            fbx.preview(None, current)
        self.assertFalse(path.exists())

    def test_bad_second_take_does_not_publish_first_take(self):
        raw = fixture(takes=("First", "Bad"))
        original = fbx.standardize

        def partial(raw, record, scene):
            if record["fbx"]["take"] == 1:
                raise ValueError("Second take")
            return original(raw, record, scene)

        with patch.object(fbx, "standardize", side_effect=partial):
            with self.assertRaisesRegex(ValueError, "Second take"):
                self.record(raw)
        self.assertEqual(lib.read(lib.DB)["motions"], {})
        self.assertFalse(list(lib.MOTIONS.iterdir()))
        self.assertFalse(list(self.root.rglob("*.npz")))

    def test_duplicate_skips_conversion_and_keeps_one_motion_per_take(self):
        raw = fixture(takes=("First", "Second"))
        first = self.record(raw)
        with patch.object(
            fbx, "standardize", side_effect=AssertionError("unneeded solve")
        ):
            other = self.record(raw)
        self.assertEqual(first, other)
        self.assertEqual(len(list(self.root.rglob("*.npz"))), 2)
        self.assertEqual(len(list(lib.MOTIONS.glob("*.fbx"))), 1)
        for row in lib.read(lib.DB)["motions"].values():
            self.assertEqual(row["times"], [0, 0.5, 1])
            self.assertTrue(fbx.cached(row))

    def test_sparse_original_round_trip_and_direct_playback(self):
        raw = fixture()
        row = self.record(raw)
        duplicate = lib.import_motions(raw, "duplicate.fbx")
        self.assertEqual(duplicate["count"], 0)
        self.assertEqual(row["times"], [0, 0.5, 1])
        self.assertEqual((row["fps"], row["keys"], row["curves"]), (30, 9, 3))
        self.assertEqual(row["events"], [])
        self.assertEqual(row["fbx"]["digits"], 0)
        model = target_model()
        clip = fbx.preview(raw, row, model)
        self.assertEqual(clip["solved"]["method"], "direct")
        self.assertEqual(len(clip["times"]), 61)
        self.assertEqual(lib.motion_path(row).read_bytes(), raw)
        self.assertEqual(
            lib.motion_path(row).stem, hashlib.sha256(raw).hexdigest()[:24]
        )
        np.testing.assert_allclose(poses(clip, model)[[0, 30, 60], 1, 1], [90, 114, 90])
        self.assertEqual(lib.read(lib.DB)["motions"][row["id"]]["times"], [0, 0.5, 1])

    def test_unnamed_scaled_jump_and_units(self):
        for unit in (1.0, 100.0):
            raw = fixture(anonymous=True, unit=unit)
            row = self.record(raw)
            self.assertEqual(row["fbx"]["method"], "hierarchy")
            for scale in (0.60, 1.8):
                model = target_model(scale)
                clip = fbx.preview(raw, row, model)
                self.assertEqual(clip["solved"]["method"], "human")
                self.assertAlmostEqual(clip["solved"]["scale"], scale, places=4)
                data = poses(clip, model)
                np.testing.assert_allclose(
                    data[[0, 30, 60], 12, 1], np.array([10, 34, 10]) * scale, atol=0.03
                )
                local = unpack(clip)
                keep = np.arange(len(BODY)) != 1
                expected = np.asarray(model["base"]).reshape(-1, 10)
                self.assertLess(
                    np.max(abs(local[:, keep, :3] - expected[keep, :3])), 0.0001
                )
                np.testing.assert_allclose(length(local[..., 3:7]), 1.0, atol=1e-5)
                self.assertGreater(data[30, 8, 1] - data[30, 7, 1], 20 * scale)
                self.assertLess(data[30, 16, 1], data[30, 15, 1] + 0.001)

    def test_two_takes_preset_and_immutable_versions(self):
        raw = fixture(takes=("Walk", "Leap"))
        info = fbx.inspect(raw, lib.read(lib.DB))
        self.assertEqual(len(info["takes"]), 2)
        opts = dict(
            skeleton=info["skeleton"], roles=info["roles"], take=1, remember=True
        )
        second = self.record(raw, opts)
        self.assertEqual(second["fbx"]["takeName"], "Leap")
        self.assertEqual(second["fbx"]["method"], "manual")
        self.assertEqual(fbx.inspect(raw, lib.read(lib.DB))["method"], "preset")
        result = lib.import_motions(raw, "运动.fbx")
        self.assertEqual(len(result["ids"]), 2)
        self.assertEqual(result["count"], 1)
        self.assertIn(second["id"], result["ids"])
        self.assertEqual(len(list(lib.MOTIONS.glob("*.fbx"))), 1)
        model = target_model()
        np.testing.assert_allclose(
            poses(fbx.preview(raw, second, model), model)[30, 1, 1], 126
        )
        other = self.record(
            raw, {**opts, "basis": "frame", "frame": 0, "remember": False}
        )
        self.assertNotEqual(second["id"], other["id"])
        self.assertEqual(fbx.inspect(raw, lib.read(lib.DB))["method"], "names")
        self.assertEqual(lib.read(lib.DB)["motions"][second["id"]], second)
        with self.assertRaises(ValueError):
            self.record(raw, {**opts, "basis": "frame", "frame": 999})

    def test_decline_invalid_static_or_ambiguous_without_catalog_writes(self):
        for raw in (
            b"not an FBX",
            fixture(takes=()),
            fixture(static=True),
            fixture(partial=True),
        ):
            with self.assertRaises(ValueError):
                self.record(raw)
        raw = fixture(double=True)
        with self.assertRaises(lib.MappingRequired):
            self.record(raw)
        info = fbx.inspect(raw, lib.read(lib.DB))
        opts = dict(roles=info["roles"], skeleton=info["skeleton"])
        self.assertEqual([p["active"] for p in info["people"]], [True, False])
        with self.assertRaises(ValueError):
            self.record(raw, {**opts, "roles": info["people"][1]["roles"]})
        for change in (
            dict(hips=-1),
            dict(hips="2"),
            dict(hips=info["roles"]["foot_L"]),
            dict(wrist_L=info["roles"]["wrist_R"], wrist_R=info["roles"]["wrist_L"]),
        ):
            with self.assertRaises(ValueError):
                self.record(raw, {**opts, "roles": {**info["roles"], **change}})
        with self.assertRaises(ValueError):
            self.record(raw, {**opts, "skeleton": "bad"})
        self.assertEqual(lib.read(lib.DB)["motions"], {})
        self.assertEqual(list(lib.MOTIONS.iterdir()), [])
        self.assertEqual(self.record(raw, opts)["fbx"]["method"], "manual")

    def test_offline_actor_and_directory_import(self):
        folder = self.root / "source"
        folder.mkdir()
        file = folder / "跳.fbx"
        raw = fixture(takes=("A", "B"))
        file.write_bytes(raw)
        self.assertEqual(lib.sync(folder)["added"], 0)
        self.assertEqual(lib.sync(folder, include_fbx=True)["added"], 2)
        scene = folder / "source.mb"
        scene.write_bytes(b"dummy-unopened")
        key = lib.add_actor(scene)
        db = lib.read(lib.DB)
        actor = db["characters"][key]
        model = target_model(0.8)
        lib.atomic(
            lib.actor_dir(actor) / "model.json.gz",
            gzip.compress(json.dumps(model).encode()),
        )
        scene.unlink()
        with (
            patch.object(
                worker, "launch", side_effect=AssertionError("must not launch Maya")
            ),
            patch.object(worker, "enqueue", side_effect=lambda item: item),
        ):
            try:
                (task,) = worker.previews()
                self.assertTrue(task["offline"])
                worker.run_task(task)
            finally:
                for mid in db["motions"]:
                    worker.PENDING.discard((key, mid))
        self.assertEqual(len(worker.actor_state(actor, db["motions"])["clips"]), 2)
        self.assertEqual(file.read_bytes(), raw)
        self.assertEqual(list(lib.MOTIONS.glob("*.rigmotion")), [])

    def test_calibration_and_no_bogus_direct_when_names_match(self):
        raw = fixture()
        info = fbx.reader(raw)
        sk = Skeleton(info["nodes"])
        roles, _ = sk.automatic()
        model = target_model()
        self.assertTrue(fbx.match_actor(sk, model, roles))
        renamed = copy.deepcopy(model)
        for i, b in enumerate(renamed["bones"]):
            b["name"] = "b" + str(i)
        self.assertFalse(fbx.match_actor(sk, renamed, roles))
        self.assertTrue(fbx.calibration(sk, renamed, roles))
        self.assertFalse(fbx.match_actor(sk, target_model(1.1), roles))
        self.assertFalse(fbx.calibration(sk, target_model(1.1), roles))

    def test_automatic_frame_for_crouched_defaults(self):
        raw = fixture()
        sk = Skeleton(fbx.reader(raw)["nodes"])
        roles, _ = sk.automatic()
        for side in ("L", "R"):
            sk.nodes[roles["calf_" + side]]["rest"][2] += 55
        time = fbx.automatic_frame(raw, 0, 0, [0, 0.5, 1], roles, sk)
        self.assertIn(time, (0.0, 1.0))


if __name__ == "__main__":
    unittest.main()
