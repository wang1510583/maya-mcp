"""Per-role FBX mapping feedback, independent of Maya and of the FBX reader."""

from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fbx_skeleton import REQUIRED, Skeleton, mapping_errors
from fbx_fixture import BODY


def fixture(anonymous=False):
    nodes = [dict(name="", parent=-1, joint=False, rest=[0, 0, 0])]
    for label, parent, x, y, z in BODY:
        origin = nodes[parent + 1]["rest"]
        point = np.add(origin, [x, y, z]).tolist()
        nodes.append(dict(name=label, parent=parent + 1, joint=True, rest=point))
    sk = Skeleton(nodes)
    roles, _ = sk.automatic()
    if anonymous:
        for i, node in enumerate(nodes):
            node["name"] = "joint_" + str(i)
            # Test unlabeled, reversed facing rigs as well.
            node["rest"][0] *= -1
        sk = Skeleton(nodes)
    return sk, roles


class MappingValidation(unittest.TestCase):
    def test_split_chest_keeps_fingertips_but_rejects_an_unrelated_root(self):
        from fbx_motion import relevant

        sk, roles = fixture()
        nodes = sk.nodes
        nodes[1]["rest"] = [0, 94, 0]
        nodes[3]["parent"] = 1
        for side in ("L", "R"):
            for name in ("Thumb", "Index", "Middle", "Ring", "Pinky"):
                prev = roles["wrist_" + side]
                for i in (1, 2):
                    nodes.append(
                        dict(
                            name=f"{side}_{name}_{i}",
                            parent=prev,
                            joint=True,
                            rest=[40, 120, i],
                        )
                    )
                    prev = len(nodes) - 1
        prop = len(nodes)
        nodes.append(dict(name="Weapon", parent=0, joint=True, rest=[0, 0, 0]))
        nodes.append(
            dict(
                name="R_BuffBone_Glb_Hand_Loc", parent=prop, joint=True, rest=[0, 0, 0]
            )
        )
        split = Skeleton(nodes)
        roles, method = split.automatic()
        self.assertEqual(method, "names")
        self.assertFalse(mapping_errors(split, roles))
        _, fingers = split.resolve(roles)
        ids = relevant(split, roles)
        self.assertNotIn(prop, ids)
        self.assertNotIn(prop + 1, ids)
        for hand in fingers.values():
            self.assertEqual([len(v) for v in hand], [2] * 5)
            self.assertTrue(all(v in ids for row in hand for v in row))
        self.assertIn("wrist_R", mapping_errors(split, dict(roles, wrist_R=prop + 1)))

    def test_generic_pelvis_can_be_inferred_from_two_named_leg_branches(self):
        sk, roles = fixture()
        sk.nodes[roles["hips"]]["name"] = "Main_Joint"
        found, method = Skeleton(sk.nodes).automatic()
        self.assertEqual(method, "hierarchy")
        self.assertEqual(roles, found)

    def test_shoulder_elbow_hand_without_a_separate_clavicle(self):
        sk, roles = fixture()
        for side in ("L", "R"):
            sk.nodes[roles["clavicle_" + side]]["name"] = "Joint"
            sk.nodes[roles["upperarm_" + side]]["name"] = side + "_Shoulder"
            sk.nodes[roles["forearm_" + side]]["name"] = side + "_Elbow"
        new = Skeleton(sk.nodes)
        found, _ = new.automatic()
        self.assertFalse(mapping_errors(new, found))
        for side in ("L", "R"):
            self.assertNotIn("clavicle_" + side, found)
            self.assertEqual(found["upperarm_" + side], roles["upperarm_" + side])

    def test_only_required_roles_need_assignments(self):
        sk, roles = fixture()
        self.assertEqual(mapping_errors(sk, roles), {})
        self.assertEqual(set(mapping_errors(sk, {})), set(REQUIRED))
        bare = {k: roles[k] for k in REQUIRED}
        self.assertEqual(mapping_errors(sk, bare), {})
        del bare["hips"]
        del bare["forearm_L"]
        self.assertEqual(set(mapping_errors(sk, bare)), {"hips", "forearm_L"})

    def test_invalid_id_and_duplicate_dont_corrupt_other_slots(self):
        sk, roles = fixture()
        for bad in (None, -1, 0, 1.5, True, "8", len(sk.nodes)):
            errors = mapping_errors(sk, dict(roles, wrist_L=bad))
            self.assertEqual(set(errors), {"wrist_L"})
        errors = mapping_errors(sk, dict(roles, wrist_R=roles["wrist_L"]))
        self.assertEqual(set(errors), {"wrist_L", "wrist_R"})
        self.assertIn("共用", errors["wrist_R"])
        self.assertEqual(mapping_errors(sk, roles), {})

    def test_wrong_side_or_anatomical_label_even_with_others_unassigned(self):
        sk, roles = fixture()
        sk.nodes[roles["calf_R"]]["name"] = "Knee_R"
        for slot, source in (
            ("wrist_L", "wrist_R"),
            ("thigh_R", "calf_R"),
            ("wrist_L", "foot_L"),
            ("hips", "chest"),
        ):
            masked = {slot: roles[source]}
            errors = mapping_errors(sk, masked)
            self.assertIn(slot, errors)
            self.assertNotIn("尚未", errors[slot])
        swapped = {
            k: roles[k[:-1] + ("R" if k.endswith("L") else "L")] if "_" in k else i
            for k, i in roles.items()
        }
        self.assertEqual(
            set(mapping_errors(sk, swapped)), {k for k in roles if "_" in k}
        )

    def test_ambiguous_labels_allow_structure_to_decide(self):
        sk, roles = fixture()
        sk.nodes[roles["upperarm_R"]]["name"] = "Shoulder_R"
        sk.nodes[roles["thigh_L"]]["name"] = "Leg_L"
        sk.nodes[roles["forearm_L"]]["name"] = "LArm"
        self.assertEqual(mapping_errors(sk, roles), {})

    def test_unnamed_joints_and_wrong_hierarchy(self):
        sk, roles = fixture(True)
        self.assertEqual(mapping_errors(sk, roles), {})
        swapped = dict(roles, wrist_L=roles["wrist_R"], wrist_R=roles["wrist_L"])
        self.assertEqual(set(mapping_errors(sk, swapped)), {"wrist_L", "wrist_R"})
        reversed_bones = dict(
            roles, forearm_L=roles["wrist_L"], wrist_L=roles["forearm_L"]
        )
        self.assertEqual(
            set(mapping_errors(sk, reversed_bones)), {"forearm_L", "wrist_L"}
        )
        wrong = dict(roles, chest=roles.pop("neck"))
        self.assertIn("chest", mapping_errors(sk, wrong))
        wrong = dict(roles, head=roles.pop("toe_R"))
        self.assertIn("head", mapping_errors(sk, wrong))

    def test_partial_arm_branches_without_an_explicit_chest(self):
        sk, roles = fixture(True)
        arms = {key: roles[key] for key in ("upperarm_L", "upperarm_R")}
        errors = mapping_errors(sk, dict(arms, head=roles["hips"]))
        self.assertNotIn("chest", errors)
        self.assertIn("head", errors)
        sk.nodes[roles["upperarm_L"]]["parent"] = -1
        errors = mapping_errors(Skeleton(sk.nodes), arms)
        self.assertIn("同一套", errors["upperarm_L"])
        self.assertIn("同一套", errors["upperarm_R"])

    def test_mixed_character_marks_only_the_misplaced_joint(self):
        sk, roles = fixture()
        second = []
        for i, node in enumerate(sk.nodes[1:], 1):
            parent = node["parent"]
            if parent:
                parent += len(sk.nodes) - 1
            second.append(dict(node, parent=parent))
        other = Skeleton(sk.nodes + second)
        for key in ("hips", "upperarm_L", "calf_R", "neck"):
            mixed = dict(roles)
            mixed[key] += len(sk.nodes) - 1
            self.assertEqual(set(mapping_errors(other, mixed)), {key})
        both = dict(
            upperarm_L=roles["upperarm_L"],
            upperarm_R=roles["upperarm_R"] + len(sk.nodes) - 1,
        )
        self.assertIn("同一套", mapping_errors(other, both)["upperarm_L"])

    def test_slider_and_control_require_a_matching_main_joint(self):
        sk, roles = fixture()
        nodes = list(sk.nodes)
        main = roles["calf_L"]
        nodes[main] = dict(nodes[main], name="Knee_L")
        first = len(nodes)
        for suffix in ("Slide50", "startSlider0", "middleSlider2", "ctrl"):
            parent = first if suffix == "middleSlider2" else nodes[main]["parent"]
            nodes.append(dict(nodes[main], name="Knee_L_" + suffix, parent=parent))
            errors = mapping_errors(Skeleton(nodes), dict(roles, calf_L=len(nodes) - 1))
            self.assertIn("主关节 Knee_L", errors["calf_L"])
        # No competing main joint in a controller-only hierarchy.
        sk.nodes[main]["name"] = "Knee_L_ctrl"
        self.assertEqual(mapping_errors(Skeleton(sk.nodes), roles), {})

    def test_zero_length_and_crossed_branches(self):
        sk, roles = fixture(True)
        leg = roles["thigh_L"]
        sk.positions[leg] = sk.positions[roles["calf_L"]]
        errors = mapping_errors(sk, roles)
        self.assertEqual(set(errors), {"thigh_L", "calf_L"})
        self.assertIn("重叠", errors["calf_L"])
        crossed = dict(upperarm_R=leg, thigh_L=roles["calf_L"])
        self.assertIn("同一条", mapping_errors(sk, crossed)["upperarm_R"])

    def test_duplicate_finger_chains_and_wrist_on_a_finger_tip(self):
        sk, roles = fixture()
        nodes = list(sk.nodes)
        tip = roles["wrist_L"]
        for name in ["LeftHandIndex1", "finger_aux", "LeftHandIndexEnd"]:
            nodes.append(dict(name=name, parent=tip, joint=True, rest=[0, 0, 0]))
            tip = len(nodes) - 1
        self.assertIn(
            "wrist_L", mapping_errors(Skeleton(nodes), dict(roles, wrist_L=tip))
        )
        for node in nodes[-3:]:
            node["name"] = "jnt"
        sk = Skeleton(nodes)
        errors = mapping_errors(sk, dict(roles, index_L=tip - 2, middle_L=tip - 1))
        self.assertEqual(set(errors), {"index_L", "middle_L"})


if __name__ == "__main__":
    unittest.main()
