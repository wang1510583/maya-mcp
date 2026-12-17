"""Signed and singular FBX bind frames. Entirely synthetic skin palettes."""
import base64
from copy import deepcopy
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fbx_math import rotate, to_local, unit, world
from fbx_scale import normalize_bind


PARENTS = [-1, 0, 1]
BONES = [dict(name=name, parent=p) for name, p in zip(("Root", "Helper", "Tip"), PARENTS)]


def skeleton():
    result = np.array([
        [4, 9, -3, 0, 0, 0, 1, 1, 1, 1],
        [-1, 10, 2, .2, .3, .6, .8, 2, 3, .5],
        [-2, 12, 5, 0, 1, 0, 0, .75, .75, .75],
    ], dtype=float)
    result[:, 3:7] = unit(result[:, 3:7])
    return result


def matrix(frame):
    # Column vectors here. Transpose only at the Three.js byte boundary.
    m = np.eye(4)
    m[:3, :3] = rotate(frame[3:7], np.eye(3)).T @ np.diag(frame[7:])
    m[:3, 3] = frame[:3]
    return m


def mesh(bind, joints, extra=None):
    inv = np.array([np.linalg.inv(matrix(bind[j])) for j in joints])
    if extra is not None:
        inv = inv @ extra
    data = inv.transpose(0, 2, 1).astype("<f4").tobytes()
    return dict(joints=joints, inverse=base64.b64encode(data).decode("ascii"))


def palette(m):
    return np.frombuffer(base64.b64decode(m["inverse"]), "<f4").reshape(-1, 4, 4).transpose(0, 2, 1)


def skin(bind, m):
    return np.array([matrix(bind[j]) @ inv for j, inv in zip(m["joints"], palette(m))])


class BindScale(unittest.TestCase):
    def test_positive_frame_and_palette_are_unchanged(self):
        bind = skeleton()
        m = mesh(bind, [2, 0, 1])
        old, original = bind.copy(), deepcopy(m)
        normalize_bind(bind, BONES, [m], {0, 2})
        np.testing.assert_allclose(bind, old, atol=1.e-14)
        self.assertEqual(m, original)

    def test_unweighted_mirrored_parent_does_not_flip_its_child(self):
        bind = skeleton()
        bind[1, 7] *= -1
        original = bind.copy()
        m = mesh(bind, [0, 2])
        untouched = deepcopy(m)
        normalize_bind(bind, BONES, [m], {0, 2})
        local = to_local(bind, PARENTS)
        self.assertTrue((local[:, 7:] > 0).all())
        solved = world(local, PARENTS)
        np.testing.assert_allclose(solved[:, :7], original[:, :7], atol=1.e-12)
        np.testing.assert_allclose(solved[:, 7:], abs(original[:, 7:]))
        self.assertEqual(m, untouched)

    def test_multiaxis_mirrors_keep_skinning_for_all_slots_and_mesh_offsets(self):
        bind = skeleton()
        bind[0, 7:] *= [-1, -1, -1]
        bind[1, 7:] *= [1, -1, -1]
        bind[2, 7:] *= [1, -1, 1]
        offset = np.eye(4)
        offset[:3, 3] = [-3., 1.1, 7.]
        meshes = [mesh(bind, [2, 0, 1, 2]), mesh(bind, [1, 2, 0], offset)]
        old, before = bind.copy(), deepcopy(meshes)
        normalize_bind(bind, BONES, meshes, {0, 2})
        np.testing.assert_allclose(bind[:, 7:], abs(old[:, 7:]))
        np.testing.assert_allclose(bind[:, :7], old[:, :7], atol=1.e-14)
        # Arbitrary post-bind rotations and translations test real deformation,
        # including inverse-bind translations and repeated/reordered indices.
        for pose in (old, bind):
            pose[:, 3:7] = unit(np.array([.31, -.17, .28, .79]))
            pose[:, :3] += [9., -3., .5]
        for src, dst in zip(before, meshes):
            self.assertEqual(src["joints"], dst["joints"])
            np.testing.assert_allclose(skin(bind, dst), skin(old, src), atol=1.e-6)
        weights = np.array([.2, .3, .1, .4])
        def vertex(pose, m):
            return weights @ (skin(pose, m) @ [12., 4., 1., 1.])
        np.testing.assert_allclose(vertex(bind, meshes[0]), vertex(old, before[0]), atol=1.e-6)

    def test_zero_with_trustworthy_skins_recovers_full_frame(self):
        for sign in (1., -1.):
            with self.subTest(sign=sign):
                bind = skeleton()
                bind[1, 7] *= sign
                expected = bind.copy()
                meshes = [mesh(bind, [1]), mesh(bind, [2, 1])]
                bind[1] = 0.
                normalize_bind(bind, BONES, meshes, {1})
                expected[1, 7:] = abs(expected[1, 7:])
                np.testing.assert_allclose(matrix(bind[1]), matrix(expected[1]), atol=2.e-6)
                for m in meshes:
                    for result in skin(bind, m):
                        np.testing.assert_allclose(result, np.eye(4), atol=2.e-6)

    def test_zero_without_trustworthy_bind_names_the_affected_joint(self):
        bind = skeleton()
        valid = mesh(bind, [1])
        shear = np.eye(4)
        shear[0, 1] = .3
        other = skeleton()
        other[1, 1] += 1.
        for label, palettes in (
            ("missing", []),
            ("singular", [mesh(bind, [1], np.diag([0., 1., 1., 1.]))]),
            ("conflict", [valid, mesh(other, [1])]),
            ("shear", [mesh(bind, [1], shear)]),
        ):
            with self.subTest(label=label):
                bad = bind.copy()
                bad[1, 8] = 0.
                with self.assertRaisesRegex(ValueError, "Helper"):
                    normalize_bind(bad, BONES, palettes, {1} if not palettes else set())

    def test_collapsed_unmapped_helpers_keep_pivots_and_weighted_children(self):
        bind = skeleton()
        original = bind.copy()
        m = mesh(bind, [2])
        bind[:2, 3:] = 0.
        normalize_bind(bind, BONES, [m], {2})
        np.testing.assert_allclose(bind[:, :3], original[:, :3])
        np.testing.assert_allclose(bind[2], original[2])
        np.testing.assert_allclose(bind[1, 3:], bind[0, 3:])
        self.assertTrue((bind[:, 7:] > 0).all())
        np.testing.assert_allclose(skin(bind, m)[0], np.eye(4), atol=2.e-6)

    def test_collapsed_helper_inherits_rotated_parent_without_moving_pivot(self):
        bind = skeleton()
        bind[0, 3:] = bind[1, 3:]
        bind[0, 9] *= -1.
        bind[1, 7:] = 0.
        original = bind.copy()
        normalize_bind(bind, BONES, [], {0, 2})
        np.testing.assert_allclose(bind[1, 3:], bind[0, 3:])
        np.testing.assert_allclose(bind[:, :3], original[:, :3])
        np.testing.assert_allclose(bind[2], original[2])

    def test_invalid_number_still_fails(self):
        bad = skeleton()
        bad[1, 7] = float("nan")
        with self.assertRaises(ValueError):
            normalize_bind(bad, BONES, [], set())


if __name__ == "__main__":
    unittest.main()
