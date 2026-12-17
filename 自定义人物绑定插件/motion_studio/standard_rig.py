"""Versioned Motion Studio humanoid. Centimetres, Y up, +X left, +Z forward.

The anatomical rules match integrated/standard_pose.py. Lengths are constants,
never sampled from a user's actor. All joint bases at rest are world aligned.
"""

import numpy as np

from fbx_math import unit
from fbx_skeleton import DIGITS, SIDES


def humanoid():
    bones, reference, chains, digits, soles = [], [], {}, {}, {}

    def joint(name, part, parent, offset):
        index = len(bones)
        bones.append(dict(name=name, part=part, parent=parent))
        reference.extend([*map(float, offset), 0, 0, 0, 1, 1, 1, 1])
        chains.setdefault(part, []).append(index)
        return index

    root = joint("root", "root", -1, [0, 0, 0])
    hips = joint("pelvis", "body", root, [0, 98, 0])
    # Six equal parameter intervals include the exact knots of the most
    # common 2-, 3- and 4-joint trunks, avoiding a second interpolation.
    chest = hips
    for i in range(1, 7):
        chest = joint(f"spine_{i:02}", "body", chest, [0, 7, 0])
    neck = joint("neck_01", "head", chest, [0, 9, 0])
    neck = joint("neck_02", "head", neck, [0, 4, 0])
    joint("head", "head", neck, [0, 6, 0])

    up, forward = np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0])
    for side, sign in zip(SIDES, (1.0, -1.0)):
        out = np.array([sign, 0.0, 0.0])
        suffix = "_" + side.lower()
        arm, leg, hand = (k + "_" + side for k in ("arm", "leg", "hand"))
        shoulder = joint(
            "clavicle" + suffix, "shoulder_" + side, chest, out * 3 + up * 6
        )
        upper = joint("upperarm" + suffix, arm, shoulder, (out - up * 0.10) * 15)
        down = unit(out - up)
        elbow = joint("lowerarm" + suffix, arm, upper, unit(down - forward * 0.09) * 29)
        axis = unit(down + forward * 0.18)
        wrist = joint("hand" + suffix, arm, elbow, axis * 26)

        # A consistent open palm for mapping the finger rows, thumb first.
        across = unit(forward - axis * (axis @ forward))
        inward = unit(-out - up)
        digits[hand] = []
        for name, (reach, width, splay, a, b) in zip(
            DIGITS,
            (
                (3.1, 3.2, 0.94, 3.6, 2.7),
                (8.7, 2.85, 0.075, 4.0, 2.5),
                (9.2, 0.95, 0.015, 4.4, 2.9),
                (8.8, -0.95, -0.045, 4.1, 2.6),
                (7.8, -2.85, -0.13, 3.2, 2.0),
            ),
        ):
            base = axis * reach + across * width
            aim = axis + across * splay
            if name == "thumb":
                base += inward * 0.95
                aim += inward * 0.38
            chain = []
            for i, v in enumerate((base, unit(aim) * a, unit(aim) * b), 1):
                chain.append(
                    joint(
                        f"{name}_{i:02}" + suffix,
                        hand,
                        chain[-1] if chain else wrist,
                        v,
                    )
                )
            digits[hand].append(chain)

        # The reverse-foot pivots lie on the ground. Solve the A-stance
        # knee analytically with the same pole and stance width as Maya.
        heading = unit(forward + out * 0.10)
        a, b, height = 45.0, 44.5, 9.0
        goal = out * ((a + b) * 0.045) - up * (98 - height)
        direction = unit(goal)
        pole = unit(heading - direction * (direction @ heading))
        along = (a * a - b * b + goal @ goal) / (2 * np.linalg.norm(goal))
        bend = direction * along + pole * np.sqrt(a * a - along * along)
        thigh = joint("thigh" + suffix, leg, hips, out * 9.0)
        knee = joint("calf" + suffix, leg, thigh, bend)
        ankle = joint("foot" + suffix, leg, knee, goal - bend)
        toe = joint("ball" + suffix, leg, ankle, heading * 13 - up * 7)
        soles[leg] = [
            dict(
                index=ankle,
                point=(-up * height - heading * 5).tolist(),
                floor=0,
                role="heel",
            ),
            dict(
                index=toe,
                point=(heading * 7 - up * 2).tolist(),
                floor=0,
                role="toe_end",
            ),
        ]
    return dict(
        format="motion-studio-actor-1",
        version="A1",
        bones=bones,
        chains=chains,
        digits=digits,
        base=list(reference),
        reference=reference,
        meshes=[],
        materials={},
        warnings=[],
        soles=soles,
        roles=[],
        namespace="",
    )
