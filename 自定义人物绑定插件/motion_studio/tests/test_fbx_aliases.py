"""Name recognition samples with explicit and intentionally ambiguous labels."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fbx_aliases import classify_alias, is_attachment
from fbx_skeleton import classify


class Aliases(unittest.TestCase):
    def test_rig_conventions(self):
        cases = {
            "|left|joint|right:Actor:J_Bip_C_Hips": "hips",
            "Root_M": "hips",
            "C_Spine_Upper": "chest",
            "Joint_rib_cage_04": "chest",
            "SKEL_NeckBase_01": "neck",
            "Bip189FBXASC032Skull": "head",
            "ValveBiped.Bip01_L_Clavicle": "clavicle_L",
            "hero:LtBicep": "upperarm_L",
            "J_Bip_R_Lower_Arm": "forearm_R",
            "DEF-upper_arm.R.001": "upperarm_R",
            "Bip001FBXASC032RFBXASC032Forearm": "forearm_R",
            "Jnt_Char_ArmLower_L": "forearm_L",
            "game_rt_Elb_bind03": "forearm_R",
            "Rgr:LeftHand": "wrist_L",
            "Char|Character:anim_rgt_hnd_jnt": "wrist_R",
            "Rig.Femur.LF": "thigh_L",
            "Character.rt.Leg_Upper.03_bind": "thigh_R",
            "Armature.L.Leg_Lo": "calf_L",
            "BND_L_Tibia": "calf_L",
            "anklf": "foot_L",
            "FootBall_R": "toe_R",
            "Hero:mixamorig:LeftHandThumb1": "thumb_L",
            "DEF-f_index.01.L": "index_L",
            "RightHandMiddleIntermediate": "middle_R",
            "finger_ring_proximal_r": "ring_R",
            "L_Hand_Little_Dist": "pinky_L",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(classify_alias(name), expected)
                self.assertEqual(classify(name), expected)

    def test_chinese_japanese_and_pinyin(self):
        cases = {
            "盆骨": "hips",
            "胸椎_3": "chest",
            "颈部_02": "neck",
            "头部关节": "head",
            "左侧肩胛骨": "clavicle_L",
            "右上臂骨骼": "upperarm_R",
            "手肘右": "forearm_R",
            "左側手掌": "wrist_L",
            "右大腿关节": "thigh_R",
            "左髋关节": "thigh_L",
            "右膝蓋": "calf_R",
            "腳踝_L": "foot_L",
            "前脚掌_右": "toe_R",
            "Zuo_ShangBi_Jnt": "upperarm_L",
            "youshouwan": "wrist_R",
            "zuoxiaotui": "calf_L",
            "右股骨": "thigh_R",
            "左ひじ": "forearm_L",
            "左手首": "wrist_L",
            "右足首": "foot_R",
            "左足首D": "foot_L",
            "右ひざD": "calf_R",
            "左つま先": "toe_L",
            "左親指０": "thumb_L",
            "右人差し指１": "index_R",
            "右薬指２": "ring_R",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(classify_alias(name), expected)
                self.assertEqual(classify(name), expected)

    def test_never_derive_handedness_or_anatomy_from_numbers(self):
        for name in (
            "",
            "001",
            "Root",
            "Joint_Left_01",
            "L",
            "J_Finger_3",
            "J_L_Arm_01",
            "UN_j_R__Arm_02",
            "leg_02_L",
            "hand",
            "upper_arm",
            "hand:L",
            "Left_Right_Arm",
            "left:ankle",
            "Rig_Hand_L_Group",
            "L_Armchair",
            "L_Alarm",
            "Spring_L",
            "ik_foot_l",
            "R_Hand_Meta_Index",
            "UN_L_F_Meta_Index_1",
        ):
            with self.subTest(name=name):
                self.assertIsNone(classify_alias(name))

    def test_prefilter_excludes_only_clear_accessories(self):
        for name in (
            "R_BuffBone_Glb_Hand_Loc",
            "L_Shoulderpad",
            "L_Scapulapad",
            "Weapon",
            "SnapWeapon2Hand",
            "C_Cape_1",
            "front_cloth_2",
            "R_Parenting_Hand_Loc",
            "LeftLegTwist02",
            "Knee_L_Slide50",
            "Hip_R_middleSlider1",
            "j_socket_L_arm",
            "L_Bicep_EndSite",
            "DEF-hand.R.end",
            "左手武器挂点",
            "右脚辅助骨",
            "左腕捩",
        ):
            with self.subTest(name=name):
                self.assertTrue(is_attachment(name))
                self.assertIsNone(classify_alias(name))
                self.assertIsNone(classify(name))
        for name in (
            "Hand_R_Ctrl",
            "FK_L_Arm",
            "IK_Leg_R",
            "L_Elbow",
            "R_Shoulder",
            "左肩甲骨",
            "腕.L",
            "Weapon:Hero:Hand_L",
            "|armor|Root|L_UpArm",
        ):
            with self.subTest(name=name):
                self.assertFalse(is_attachment(name))


if __name__ == "__main__":
    unittest.main()
