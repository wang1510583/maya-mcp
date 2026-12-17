"""Small, original skeletal motion fixtures. No actors or proprietary scenes."""

BODY = [
    ("Root", -1, 0, 0, 0),
    ("Hips", 0, 0, 90, 0),
    ("Spine", 1, 0, 14, 0),
    ("Spine1", 2, 0, 20, 0),
    ("Neck", 3, 0, 18, 0),
    ("Head", 4, 0, 10, 0),
]
for side, x in (("Left", 1), ("Right", -1)):
    offset = len(BODY)
    BODY.extend(
        [
            (side + "Shoulder", 3, x * 4, 10, 0),
            (side + "Arm", offset, x * 13, 0, 0),
            (side + "ForeArm", offset + 1, x * 28, 0, -1),
            (side + "Hand", offset + 2, x * 25, 0, 1),
            (side + "UpLeg", 1, x * 10, 0, 0),
            (side + "Leg", offset + 4, 0, -40, 4),
            (side + "Foot", offset + 5, 0, -40, -4),
            (side + "ToeBase", offset + 6, 0, -10, 15),
        ]
    )


def fixture(
    takes=("Jump",),
    anonymous=False,
    unit=1.0,
    static=False,
    double=False,
    partial=False,
):
    """ASCII FBX 7.4. Sparse keys, partial animation, Y up. Numbers in cm."""
    objects, connections = [], []
    for character in range(2 if double else 1):
        shift = character * 1000
        for i, (bone, parent, x, y, z) in enumerate(BODY):
            if partial and ("Hand" in bone or "ForeArm" in bone):
                continue
            name = "j" + str(i) if anonymous else bone
            key = 100 + shift + i
            objects.append(f"""Model: {key}, "Model::rig{character}:{name}", "LimbNode" {{
  Version: 232
  Properties70: {{
    P: "Lcl Translation", "Lcl Translation", "", "A",{x / unit},{y / unit},{z / unit}
    P: "Lcl Rotation", "Lcl Rotation", "", "A",0,0,0
    P: "Lcl Scaling", "Lcl Scaling", "", "A",1,1,1
  }}
}}
NodeAttribute: {key + 100}, "NodeAttribute::", "LimbNode" {{
  TypeFlags: "Skeleton"
}}""")
            connections.extend(
                [
                    f'C: "OO",{key},{0 if parent < 0 else 100 + shift + parent}',
                    f'C: "OO",{key + 100},{key}',
                ]
            )
    second = 46186158000
    for i, take in enumerate(takes):
        key = 10000 + i * 100
        objects.append(f"""AnimationStack: {key}, "AnimStack::{take}", "" {{
  Properties70: {{
    P: "LocalStart", "KTime", "Time", "",0
    P: "LocalStop", "KTime", "Time", "",{second}
  }}
}}
AnimationLayer: {key + 1}, "AnimLayer::Base", "" {{
}}""")
        connections.append(f'C: "OO",{key + 1},{key}')
        for j, (node, kind, attr, value) in enumerate(
            (
                (100, "T", "Y", (24 + i * 12) / unit),
                (107, "R", "Z", 55),
                (116, "R", "Y", -33),
            )
        ):
            mode = "Rotation" if kind == "R" else "Translation"
            curve = key + 2 + j * 2
            objects.append(f"""AnimationCurveNode: {curve},"AnimCurveNode::{kind}", "" {{
  Properties70: {{
    P: "d|{attr}","Number","","A",0
  }}
}}
AnimationCurve: {curve + 1},"AnimCurve::", "" {{
  Default: 0
  KeyVer: 4008
  KeyTime: *3 {{
    a: 0,{second // 2},{second}
  }}
  KeyValueFloat: *3 {{
    a: 0,{0 if static else value},0
  }}
  KeyAttrFlags: *1 {{
    a: 4
  }}
  KeyAttrDataFloat: *4 {{
    a: 0,0,0,0
  }}
  KeyAttrRefCount: *1 {{
    a: 3
  }}
}}""")
            connections.extend(
                [
                    f'C: "OO",{curve},{key + 1}',
                    f'C: "OP",{curve},{node},"Lcl {mode}"',
                    f'C: "OP",{curve + 1},{curve},"d|{attr}"',
                ]
            )
    return (
        f"""; FBX 7.4.0 project file
FBXHeaderExtension: {{
  FBXHeaderVersion: 1003
  FBXVersion: 7400
}}
GlobalSettings: {{
  Version: 1000
  Properties70: {{
    P: "UpAxis", "int", "Integer", "",1
    P: "UpAxisSign", "int", "Integer", "",1
    P: "FrontAxis", "int", "Integer", "",2
    P: "FrontAxisSign", "int", "Integer", "",1
    P: "CoordAxis", "int", "Integer", "",0
    P: "CoordAxisSign", "int", "Integer", "",1
    P: "UnitScaleFactor", "double", "Number", "",{unit}
    P: "TimeMode", "enum", "", "",6
  }}
}}
Objects: {{
"""
        + "\n".join(objects)
        + "\n}\nConnections: {\n"
        + "\n".join(connections)
        + "\n}\n"
    ).encode()
