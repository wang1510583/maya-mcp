"""Source-joint interpolation tests independent of Maya or proprietary clips."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fbx_interpolation import repair_rotations
from fbx_math import to_local, world
from fbx_skeleton import Skeleton


def rotation(axis, degrees):
    a = np.radians(degrees) / 2.0
    out = np.zeros((len(a), 4))
    out[:, axis] = np.sin(a)
    out[:, 3] = np.cos(a)
    return out


class Interpolation(unittest.TestCase):
    def setUp(self):
        # Irregular times, with a separate prop's stepped key at frame 4.8.
        self.times = np.array([4.0, 4.4, 4.8 - 24e-6, 4.8, 5.0, 5.2, 5.6, 6.0]) / 24.0
        self.parents = [-1, 0, 1, 2, 0]
        self.sk = Skeleton(
            [
                dict(name=name, joint=i > 0, parent=p, rest=[0.0, i, 0.0])
                for i, (name, p) in enumerate(
                    zip(
                        ["Scene", "R_UpArm", "R_ForeArm", "R_Hand", "Weapon"],
                        self.parents,
                    )
                )
            ]
        )
        self.curves = [
            (2, 4, [4 / 24, 5 / 24, 6 / 24], []),
            (4, 3, [4 / 24, 0.2, 6 / 24], [1]),
        ]
        x = self.times * 24 - 4
        self.local = np.tile([0.0, 0, 0, 0, 0, 0, 1, 1, 1, 1], (len(x), 5, 1))
        self.local[:, 1, 0] = x * 3
        self.local[:, 1, 3:7] = rotation(2, 27 * x)
        self.local[:, 2, :3] = [4, 1, 0]
        self.local[:, 2, 3:7] = rotation(1, np.interp(x, [0, 1, 2], [-86, 269, 265]))
        self.local[:, 3, :3] = [8, 0, 0]
        self.local[:, 3, 3:7] = rotation(0, 12 * x * x)
        self.local[:, 4, 3:7] = rotation(0, np.where(x < 0.8, 0, 180))
        self.before = world(self.local, self.parents)

    def fix(self, frames):
        return repair_rotations(
            self.sk, self.curves, list(range(5)), frames, self.times, 24, {2, 3}
        )

    def test_forearm_wrap_keeps_child_rotation_and_unrelated_step(self):
        after = self.before.copy()
        log = self.fix(after)
        self.assertEqual(
            log, [dict(name="R_ForeArm", node=2, count=1, ranges=[[4.0, 5.0]])]
        )
        np.testing.assert_array_equal(
            after[[0, 4, 5, 6, 7]], self.before[[0, 4, 5, 6, 7]]
        )
        np.testing.assert_array_equal(after[:, [0, 1, 4]], self.before[:, [0, 1, 4]])
        local = to_local(after, self.parents)
        np.testing.assert_allclose(local[:, 3], self.local[:, 3], atol=1e-10)
        expected = rotation(1, -86.0 - (self.times[:4] * 24 - 4) * 5)
        np.testing.assert_allclose(local[:4, 2, 3:7], expected, atol=1e-10)
        self.assertEqual(self.fix(after), [])

    def test_respect_step_on_another_rotation_axis_and_real_subframe_keys(self):
        for extra in [
            (2, 3, [4 / 24, 5 / 24], [1]),
            (2, 3, [4 / 24, 5 / 24], [-1]),
            (2, 3, [4 / 24, 4.4 / 24, 5 / 24], []),
        ]:
            self.curves.append(extra)
            after = self.before.copy()
            self.assertEqual(self.fix(after), [])
            np.testing.assert_array_equal(after, self.before)
            self.curves.pop()

    def test_preserve_full_spin_sparse_keys_and_normal_fast_actions(self):
        for angles in ([0, 360, 720], [0, 150, 330], [70, 82, 61]):
            self.local[:, 2, 3:7] = rotation(
                1, np.interp(self.times * 24, [4, 5, 6], angles)
            )
            frames = world(self.local, self.parents)
            before = frames.copy()
            self.assertEqual(self.fix(frames), [])
            np.testing.assert_array_equal(before, frames)
        self.curves = [(2, 4, [4 / 24, 5 / 24], [])]
        self.assertEqual(self.fix(self.before.copy()), [])
        self.curves = [(2, 4, [4 / 24, 5 / 24, 6 / 24], [])]
        self.times *= 3
        self.curves = [(2, 4, [12 / 24, 15 / 24, 18 / 24], [])]
        self.assertEqual(self.fix(self.before.copy()), [])

    def test_parent_world_spin_is_not_a_child_discontinuity(self):
        self.local[:, 1, 3:7] = self.local[:, 2, 3:7]
        self.local[:, 2, 3:7] = [0, 0, 0, 1]
        frames = world(self.local, self.parents)
        self.assertEqual(self.fix(frames), [])


if __name__ == "__main__":
    unittest.main()
