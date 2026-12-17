"""Static FBX export structure tests. No external files or Maya required."""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fbx_edit import Document
from fbx_fixture import fixture


def packet(version):
    header = struct.Struct("<QQQB" if version >= 7500 else "<IIIB")
    result = bytearray(b"Kaydara FBX Binary  \0\x1a\0" + struct.pack("<I", version))
    null = bytes(header.size)

    def row(key, args=(), children=None):
        pos = len(result)
        result.extend(null + key)
        start = len(result)
        for v in args:
            if isinstance(v, bytes):
                result.extend(b"S" + struct.pack("<I", len(v)) + v)
            elif isinstance(v, int):
                result.extend(b"L" + struct.pack("<q", v))
            else:
                result.extend(b"D" + struct.pack("<d", v))
        length = len(result) - start
        if children is not None:
            for child in children:
                row(*child)
            result.extend(null)
        header.pack_into(result, pos, len(result), len(args), length, len(key))

    def prop(key, *v):
        return b"P", (key, key, b"", b"A", *v)

    attrs = [prop(b"RotationOrder", 3), prop(b"PreRotation", -90., 0., 0.),
             prop(b"Lcl Rotation", 30., 40., 50.), prop(b"Lcl Scaling", 2.54, 2.54, 2.54)]
    row(b"FBXHeaderExtension", (), [(b"FBXVersion", (version,))])
    row(b"Definitions", (), [
        (b"Count", (7,)),
        (b"ObjectType", (b"Model",), [(b"Count", (2,))]),
        (b"ObjectType", (b"AnimationCurve",), [(b"Count", (1,))]),
    ])
    row(b"Objects", (), [
        (b"Model", (7, b"root\0\1Model", b"Null"), [(b"Properties70", (), attrs)]),
        (b"Model", (8, b"ns:Child\0\1Model", b"LimbNode")),
        (b"AnimationStack", (9, b"Take\0\1AnimStack", b"")),
        (b"AnimationLayer", (10, b"Main\0\1AnimLayer", b"")),
        (b"AnimationCurveNode", (11, b"T\0\1AnimCurveNode", b"")),
        (b"AnimationCurve", (12, b"\0\1AnimCurve", b"")),
        (b"Custom", (20, b'{"unknown": [\x00\x10]}'), [(b"Nested", (b"not a prop",))])
    ])
    row(b"Connections", (), [
        (b"C", (b"OO", 7, 0)), (b"C", (b"OO", 8, 7)), (b"C", (b"OO", 10, 9)),
        (b"C", (b"OP", 11, 7, b"Lcl Translation")), (b"C", (b"OP", 12, 11, b"d|X")),
    ])
    result.extend(null + b"x"*16)
    result.extend(bytes(16-len(result)%16))
    result.extend(bytes(4) + struct.pack("<I", version) + bytes(120) + b"f"*16)
    return bytes(result)


class StaticPoseFile(unittest.TestCase):
    def test_binary_versions_replace_insert_remove_animation(self):
        for version in (7300, 7400, 7500):
            with self.subTest(version=version):
                original = packet(version)
                edit = Document(original)
                self.assertEqual(edit.names, ["root", "ns:Child"])
                result = edit.render({0: [1, 2, 3], 1: [4, 5, 6]}, {0: (7, 8, 9)})
                self.assertEqual(original, packet(version))
                self.assertEqual(len(result) % 16, 0)
                self.assertEqual(result[-144:], original[-144:])
                self.assertIn(b"x"*16, result)
                self.assertIn(b'{"unknown": [\x00\x10]}', result)
                self.assertIn(b"PreRotation", result)
                self.assertIn(b"D"+struct.pack("<d", 2.54), result)
                self.assertNotIn(b"Animation", result)
                reread = Document(result)
                self.assertEqual(reread.names, edit.names)
                links = next(n for n in reread.roots if n.key == b"Connections")
                self.assertEqual([reread._read(n, 3) for n in links.children], [[b"OO", 7, 0], [b"OO", 8, 7]])
                self.assertEqual(result.count(b"RotationOrder"), 2)
                self.assertIn(b"".join(b"D"+struct.pack("<d", x) for x in (1.,2.,3.)), result)
                self.assertIn(b"".join(b"D"+struct.pack("<d", x) for x in (7.,8.,9.)), result)
                self.assertEqual(result, edit.render({0: [1, 2, 3], 1: [4, 5, 6]}, {0: (7, 8, 9)}))
                self.assertNotEqual(result, edit.render({}, {}))

    def test_ascii(self):
        scene = fixture(takes=("Walk", "Run"))
        edit = Document(scene.replace(b'\nC: ', b'\n; FBX object link\nC: '))
        self.assertEqual(edit.names[:2], ["rig0:Root", "rig0:Hips"])
        data = edit.render({1: [32.2, 21, 90]}, {0: [0, 5, 1]})
        self.assertEqual(Document(data).names, edit.names)
        self.assertNotIn(b"AnimationLayer", data)
        self.assertNotIn(b"AnimationCurve", data)
        self.assertNotIn(b'"OO",10001,10000', data)
        self.assertIn(b'"OO",101,100', data)
        self.assertIn(b'"RotationOrder","enum","","",0', data)
        self.assertIn(b'"A",32.2,21.0,90.0', data)
        self.assertIn(b'"A",0.0,5.0,1.0', data)

    def test_ascii_models_without_properties_and_opaque_strings(self):
        raw = b'''; ascii 7.4
Objects: {
 Model: 11, "Model::Bip001", "LimbNode" { }
 Other: 4, "Content::string;a:{", "opaque" { Custom: 42 }
}
Connections: { C: "OO", 11, 0 }
'''
        doc = Document(raw)
        data = doc.render({0: [0, 0, 180]}, {0: [0, .001, 0]})
        self.assertIn(b'"Content::string;a:{", "opaque" { Custom: 42 }', data)
        self.assertIn(b"Properties70", data)
        self.assertEqual(Document(data).names, ["Bip001"])

    def test_bad_structure_or_values(self):
        for raw in (b"", b"XXX", b"Objects: {", b"Objects: { Model: 1, 1 }", packet(7400)[:110],
                    b"Objects: { Model: 1, \"A\" {} Model: 1, \"B\" {} }",
                    b"Objects: { Model: 1, \"A\" {} Model: 2, \"A\" {} }",
                    b"Nested: {"*100 + b"}"*100, packet(7500)[:27] + b"\xff"*128):
            with self.assertRaises(ValueError):
                Document(raw)
        doc = Document(packet(7500))
        for vals in ({0:[1, 2]}, {0:[1, 2, float("nan")]}, {-1:[1,2,3]}, {False:[1,2,3]}):
            with self.assertRaises(ValueError):
                doc.render(vals, {})


if __name__ == "__main__":
    unittest.main()
