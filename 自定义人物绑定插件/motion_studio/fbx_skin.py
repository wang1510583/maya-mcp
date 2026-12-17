"""Read only FBX skin data, isolated from the server and animation reader."""

import base64
import io
import os
from pathlib import PurePosixPath
import re
import struct
import subprocess
import threading
import unicodedata

import numpy as np

import library as lib
from actor_cache import MAX_SKIN_MESHES
from fbx_math import rotate, unit

READER = lib.ROOT / "tools" / ("fbx_skin_reader.exe" if os.name == "nt" else "fbx_skin_reader")
_LOCK = threading.BoundedSemaphore(1)
_INVALID = "角色网格或蒙皮数据不完整，请重新导出 FBX。"
_ERRORS = {
    b"NO_SKIN": "这个 FBX 没有带蒙皮的模型。请连同骨骼、网格和蒙皮权重一起导出，纯骨骼动画请使用「导入动作」。",
    b"SIZE": "FBX 文件为空或超过读取器容量，请检查文件大小和读取器版本。",
    b"MESH_COUNT": f"蒙皮网格超过 {MAX_SKIN_MESHES} 个，请合并部分分件。",
    b"NODES": "FBX 节点超过 8192 个，请移除不参与角色的场景节点。",
    b"CORNERS": "蒙皮网格面顶点总数超过 400 万，请简化模型。",
    b"TRIANGLES": "蒙皮网格三角面总数超过 160 万，请简化模型。",
    b"POLYGON": "单个多边形超过 16384 个三角面，请先三角化该多边形。",
    b"PACK": "单个网格无法在内存限额内构建索引，请拆分该网格。",
    b"MESH_MATERIALS": "单个网格超过 512 个材质槽，请合并材质。",
    b"MATERIALS": "FBX 材质或纹理引用过多，请清理未使用的材质。",
    b"TEXTURES": "FBX 贴图文件超过 2048 个，请清理未使用的贴图。",
    b"LINKS": "FBX 材质贴图连接超过 16384 个，请清理重复连接。",
    b"TEXTURE_SIZE": "FBX 内嵌贴图超过 64 MB，请减小贴图。",
    b"OUTPUT_SIZE": "解码后网格、蒙皮和贴图合计超过 96 MB，请简化模型或减小贴图。",
    b"SKIN": "FBX 的蒙皮权重或关节引用无效。",
    b"MATRIX": "FBX 的网格绑定矩阵无效。",
    b"INVALID": "FBX 角色包含无效的变换或顶点数据。",
}


def _skin_error(nodes, joints, inverse, values):
    """Compare the rendered skin at bind to the imported mesh in centimetres."""
    bind = np.array([nodes[i]["bind"] for i in joints])
    transforms = np.zeros((len(joints), 4, 3))
    transforms[:, :3] = rotate(unit(bind[:, 3:7])[:, None], np.eye(3) * bind[:, None, 7:])
    transforms[:, 3] = bind[:, :3]
    matrices = np.frombuffer(inverse, "<f4").reshape(-1, 4, 4) @ transforms
    error = 0.0
    for start in range(0, len(values), 16384):
        block = values[start:start + 16384]
        xyzw = np.column_stack([block[:, :3], np.ones(len(block))])
        indices = block[:, 8:12].astype(int)
        posed = np.einsum("vi,vkij,vk->vj", xyzw, matrices[indices], block[:, 12:16])
        error = max(error, float(np.max(np.linalg.norm(posed - block[:, :3], axis=1))))
    return error


# Names are lookup keys for in-memory bytes only. FBX paths never reach a filesystem API.
def _basename(path):
    return unicodedata.normalize("NFC", path.replace("\\", "/").rsplit("/", 1)[-1].strip())


_FORMATS = {
    "PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "TGA": ".tga",
    "TIFF": ".tif", "BMP": ".bmp", "DDS": ".dds",
}
_COLOR = re.compile(r"base.?colou?r|diffuse|albedo|(?:^|[._ -])(dif+|d|alb|col|cm|bc)(?=[._ -]|$)", re.I)
_AUX = re.compile(
    r"normal|rough|bump|displace|height|specular|metal|gloss|mask|ambient|occlusion|"
    r"emiss|opacity|alpha|transparen|(?:^|[._ -])(n|s|ao|orm|rma|nrm|norm|spec)(?=[._ -]|$)", re.I
)


def _image(data, size=0):
    """Allow only image decoders. Re-encode the preview; preserve supplied bytes separately."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data), formats=list(_FORMATS)) as image:
            if image.width > 8192 or image.height > 8192 or image.width * image.height > 4096 * 8192:
                raise ValueError("单张贴图不得超过 8192 像素或 3200 万像素")
            if not size:
                result = _FORMATS[image.format], image.width * image.height
                image.verify()
                return result
            image.load()
            image.thumbnail((size, size), Image.Resampling.LANCZOS)
            mode = "RGBA" if "A" in image.getbands() or image.has_transparency_data else "RGB"
            out = io.BytesIO()
            image.convert(mode).save(out, format="PNG", compress_level=3)
            return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii")
    except (Image.DecompressionBombError, OSError, SyntaxError, TypeError, IndexError, struct.error, KeyError) as exc:
        raise ValueError("贴图数据无效或格式不支持") from exc


def _textures(reader, provided, materials, warnings):
    from actor_files import file_name, PICTURES
    refs, names, files, stems = {}, {}, {}, {}
    pixels = 0

    def add(name, content, embedded):
        nonlocal pixels
        try:
            ext, area = _image(content)
        except ValueError as exc:
            if embedded:
                warnings.add("部分内嵌贴图无法读取，请附带对应的原始图片")
                return name
            raise ValueError(f"无法读取贴图 {name}，{exc}") from exc
        suffix = PurePosixPath(name).suffix.lower()
        if suffix not in PICTURES and embedded:
            name += ext
            suffix = ext
        lib.require(suffix in PICTURES, "贴图扩展名不受支持：" + name)
        name = file_name(name)
        key = name.casefold()
        if key in names:
            lib.require(files[names[key]] == content, "存在内容不同的同名贴图，请先重命名：" + name)
            return name
        pixels += area
        lib.require(pixels <= 256 * 1024**2, "角色的贴图总像素过多，请缩小图片")
        files[name] = content
        names[key] = name
        stems.setdefault(PurePosixPath(key).stem, []).append(name)
        return name

    for path, data in (provided or {}).items():
        add(_basename(path), data, False)

    for _ in range(reader.integer(2048)):
        index = reader.integer()
        relative, absolute = reader.text(), reader.text()
        name = _basename(relative) or _basename(absolute)
        data = reader.block(reader.integer(64 * 1024**2))
        if not name:
            name = f"embedded_{index}"
        if data:
            name = add(name, bytes(data), True)
        refs[index] = name

    # File-system separators, case, and the original drive never affect matching.
    # If a supplied image uses another extension, keep the actual filename for export.
    matched = {}
    missing = []
    for index, name in refs.items():
        key = name.casefold()
        actual = names.get(key)
        if not actual:
            alternatives = stems.get(PurePosixPath(key).stem, [])
            if len(alternatives) == 1:
                actual = alternatives[0]
        if actual:
            matched[index] = actual
        else:
            missing.append(name)
    missing = sorted(set(missing))
    if missing:
        warnings.add("缺少 %d 张贴图：%s%s" % (
            len(missing), "、".join(s[:120] for s in missing[:4]), "…" if len(missing) > 4 else ""
        ))

    # Use explicit FBX/PBR base color before named custom shader slots.
    # Do not use normals, specular, opacity or masks as the display color.
    choices = {}
    auxiliary = set()
    for _ in range(reader.integer(4096)):
        key = "material_" + str(reader.integer())
        best = 0
        for _ in range(reader.integer(16384)):
            index = reader.integer()
            priority = reader.integer(2)
            slot = reader.text() + " " + reader.text()
            if key not in materials or index not in matched:
                continue
            name = matched[index]
            score = priority + 3 if priority else 0
            if not priority and _AUX.search(slot):
                auxiliary.add(name)
            elif not priority:
                if _COLOR.search(slot):
                    score = 3
                elif not _AUX.search(name):
                    score = 2 if _COLOR.search(name) else 1
            if score > best:
                choices[key] = name
                best = score
    if len(materials) == 1 and not choices:
        candidates = [name for name in files if name not in auxiliary and not _AUX.search(name)]
        if len(candidates) == 1:
            choices[next(iter(materials))] = candidates[0]
    if choices:
        # actor_cache caps embedded previews at 64 MP total. Reuse decoded
        # images across materials while budgeting the expanded JSON, too.
        size = min(2048, int((48 * 1024**2 / len(choices)) ** .5))
        maps = {}
        payload = 0
        for key, name in choices.items():
            if name not in maps:
                try:
                    maps[name] = _image(files[name], size)
                except ValueError as exc:
                    raise ValueError("无法解码贴图 " + name + "，请重新导出。") from exc
            payload += len(maps[name])
            lib.require(payload <= 88 * 1024**2, "角色预览贴图过大，请缩小图片")
            materials[key]["map"] = maps[name]
    return dict(textureRefs=list(dict.fromkeys(refs.values())), textureFiles=files, missingTextures=missing)


class _Reader:
    def __init__(self, data):
        self.data = memoryview(data)
        self.offset = 0

    def block(self, size):
        start = self.offset
        self.offset += size
        lib.require(self.offset <= len(self.data), _INVALID)
        return self.data[start:self.offset]

    def integer(self, limit=0xFFFFFFFF):
        value = struct.unpack("<I", self.block(4))[0]
        lib.require(value <= limit, _INVALID)
        return value

    def text(self):
        return bytes(self.block(self.integer(4096))).decode("utf8", "replace").replace("\x00", "").strip()

    def pose(self):
        return list(struct.unpack("<10d", self.block(80)))

    def nodes(self):
        result = []
        for i in range(self.integer(8192)):
            parent = self.integer()
            if parent == 0xFFFFFFFF:
                parent = -1
            lib.require(parent < i, _INVALID)
            result.append(dict(
                parent=parent, joint=bool(self.integer(1)), name=self.text(),
                rest=self.pose(), bind=self.pose(),
            ))
        return result

    def mesh(self, nodes, materials, warnings):
        node = nodes[self.integer(len(nodes) - 1)]
        name = node["name"] or "Mesh"
        visible = bool(self.integer(1))
        vertices = self.integer(4_000_000)
        count = self.integer(2048)
        joints = [self.integer(len(nodes) - 1) for _ in range(count)]
        inverse = self.block(count * 64)
        flags = self.integer()
        for bit, msg in (
            (1, "双四元数蒙皮按线性权重预览"),
            (2, "多层蒙皮只使用首个蒙皮层"),
            (4, "部分顶点缺少权重，使用首个绑定关节"),
            (8, "仅保留每个顶点最强的四项权重"),
            (16, "已按面重建部分缺失或无效的顶点法线"),
        ):
            if flags & bit:
                warnings.add(msg)
        packed = self.integer(4_000_000)
        lib.require(packed > 0 and count > 0, _INVALID)
        vertex = self.block(packed * 64)
        values = np.frombuffer(vertex, dtype="<f4").reshape(packed, 16)
        lib.require(np.isfinite(values).all() and np.max(values[:, 8:12]) < count, _INVALID)
        xyz = values[:, :3]
        bounds = np.r_[xyz.min(axis=0), xyz.max(axis=0)].tolist()
        groups = []
        triangles = 0
        for _ in range(self.integer(513)):
            key = "material_" + str(self.integer())
            label = self.text() or "Material"
            rgb = struct.unpack("<3f", self.block(12))
            materials[key] = dict(name=label, color=[min(1.0, max(0.0, v)) for v in rgb])
            total = self.integer(4_800_000)
            indices = self.block(total * 4)
            lib.require(total and total % 3 == 0 and np.max(np.frombuffer(indices, "<u4")) < packed, _INVALID)
            triangles += total // 3
            groups.append(dict(material=key, index=base64.b64encode(indices).decode("ascii")))
        error = _skin_error(nodes, joints, inverse, values)
        if error > 0.05:
            warnings.add("部分网格的骨骼绑定矩阵不一致，预览可能与原始网格有少量偏差")
        return dict(
            name=name, vertex=base64.b64encode(vertex).decode("ascii"),
            joints=joints, inverse=base64.b64encode(inverse).decode("ascii"),
            groups=groups, visible=visible, vertices=vertices, triangles=triangles,
            bounds=bounds, skinError=error,
        )

    def decode(self, textures=None):
        version = self.block(4)
        lib.require(version in (b"SKN1", b"SKN2"), _INVALID)
        nodes = self.nodes()
        lib.require(nodes, _INVALID)
        meshes, materials, warnings = [], {}, set()
        for _ in range(self.integer(MAX_SKIN_MESHES)):
            mesh = self.mesh(nodes, materials, warnings)
            if mesh["triangles"]:
                meshes.append(mesh)
        extra = _textures(self, textures, materials, warnings) if version == b"SKN2" else {}
        lib.require(self.offset == len(self.data) and meshes, _INVALID)
        return dict(nodes=nodes, meshes=meshes, materials=materials, warnings=sorted(warnings), **extra)


def read(raw, textures=None):
    """The node IDs here match fbx_motion.reader. Mesh joints use those same IDs."""
    lib.require(0 < len(raw) <= lib.MAX_BYTES, "角色 FBX 为空或超过 64 MB")
    lib.require(READER.is_file(), "未安装角色 FBX 读取器，请在服务端构建 fbx_skin_reader")
    with _LOCK:
        try:
            result = subprocess.run(
                [str(READER)], input=struct.pack("<I", len(raw)) + raw,
                capture_output=True, timeout=45,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("角色 FBX 解析超时，请精简模型。") from exc
        except OSError as exc:
            raise ValueError("无法启动角色 FBX 读取器。") from exc
        if result.returncode:
            raise ValueError(_ERRORS.get(result.stderr[:40].strip(), _INVALID))
        return _Reader(result.stdout).decode(textures)
