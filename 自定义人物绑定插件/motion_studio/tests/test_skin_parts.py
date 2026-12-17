"""End-to-end mesh budgets with small synthetic skinned FBX parts."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import actor_cache
import actor_import
import fbx_skin
from fbx_fixture import fixture


def segmented(count):
    objects, connections = [], []
    identity = "1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1"
    for i in range(count):
        mesh, model, skin, joint = range(1000 + i * 4, 1004 + i * 4)
        objects.append(f"""
Geometry: {mesh}, "Geometry::part{i}", "Mesh" {{
  Vertices: *9 {{ a: 0,0,0, 1,0,0, 0,1,0 }}
  PolygonVertexIndex: *3 {{ a: 0,1,-3 }}
}}
Model: {model}, "Model::part{i}", "Mesh" {{ }}
Deformer: {skin}, "Deformer::skin{i}", "Skin" {{ }}
Deformer: {joint}, "SubDeformer::joint{i}", "Cluster" {{
  Indexes: *3 {{ a: 0,1,2 }}
  Weights: *3 {{ a: 1,1,1 }}
  Transform: *16 {{ a: {identity} }}
  TransformLink: *16 {{ a: {identity} }}
}}
""")
        for a,b in ((model,0), (mesh,model), (skin,mesh), (joint,skin), (100,joint)):
            connections.append(f'C: "OO",{a},{b}\n')
    raw = fixture(takes=())
    return raw.replace(b"Objects: {", b"Objects: {" + "".join(objects).encode()).replace(
        b"Connections: {", b"Connections: {\n" + "".join(connections).encode())


@unittest.skipUnless(fbx_skin.READER.is_file(), "Build fbx_skin_reader first")
class MeshBudget(unittest.TestCase):
    def test_parts_survive_reader_and_cache(self):
        # A fresh checkout has no catalog. Never load a user's saved bone maps.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        catalog = Path(folder.name) / "library.json"
        catalog.write_text("{}", encoding="utf-8")
        override = patch.object(actor_import.lib, "DB", catalog)
        override.start()
        self.addCleanup(override.stop)
        for n in (470, actor_cache.MAX_SKIN_MESHES):
            with self.subTest(n=n):
                model = actor_import.skeleton_model(segmented(n), {})
                actor_cache.validate(model)
                self.assertEqual(len(model["meshes"]), n)
                self.assertEqual(sum(m["triangles"] for m in model["meshes"]), n)
                self.assertEqual(len(set(m["name"] for m in model["meshes"])), n)

    def test_excess_mesh_count_names_the_specific_limit(self):
        with self.assertRaisesRegex(ValueError, "蒙皮网格超过 1024"):
            fbx_skin.read(segmented(actor_cache.MAX_SKIN_MESHES + 1))
