"""Content-addressed original character files, separate from the motion catalog."""
import base64
import hashlib
import io
import re
import zipfile
from pathlib import PurePosixPath

import library as lib

MAX_TOTAL = 88 * 1024**2
PICTURES = {".jpg",".jpeg",".png",".bmp",".tga",".tif",".tiff",".webp",".dds"}


def file_name(value):
    name = lib.text(value, 220)
    lib.require(not re.search(r'[\\/:*?"<>|]', name) and not name.endswith((".", " "))
                and not re.fullmatch(r"(?i)(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?",name),
                "文件名包含不支持的字符，请重命名后重试")
    return name


def unpack(raw, filename):
    """Accept one FBX plus textures, or let the cache importer read its ZIP."""
    if not filename.lower().endswith(".zip"):
        return (raw, file_name(filename), {}) if filename.lower().endswith(".fbx") else None
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            lib.require(len(z.infolist()) <= 512, "ZIP 内的文件过多")
            entries = []
            for item in z.infolist():
                path = PurePosixPath(item.filename.replace("\\","/"))
                lib.require(not path.is_absolute() and ".." not in path.parts and ":" not in str(path),
                            "角色 ZIP 中有无效路径")
                if item.is_dir() or "__MACOSX" in path.parts or path.name.startswith("."):
                    continue
                if path.suffix.lower() in PICTURES | {".fbx"}:
                    entries.append((path, item))
            scenes = [(p,i) for p,i in entries if p.suffix.lower()==".fbx"]
            if not scenes:
                return None
            lib.require(len(scenes)==1, "请选择只包含一个 FBX 角色的压缩包")
            lib.require(sum(i.file_size for p,i in entries) <= MAX_TOTAL, "FBX 和贴图解压后不能超过 88 MB")
            path, entry = scenes[0]
            lib.require(entry.file_size <= lib.MAX_BYTES, "原始 FBX 不能超过 64 MB")
            textures = {}
            seen = set()
            for p,i in entries:
                if i is entry:
                    continue
                n=file_name(p.name)
                lib.require(n.casefold() not in seen, "贴图重名，请使用不同的文件名：" + n)
                seen.add(n.casefold())
                textures[n]=z.read(i)
            return z.read(entry),file_name(path.name),textures
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        raise ValueError("请使用未加密、完整的 ZIP 文件") from exc


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _path(digest):
    return lib.ACTORS / "_assets" / lib.identifier(digest)


def store(raw, name, textures, missing):
    lib.require(len(textures) <= 256, "每个角色最多保留 256 个贴图文件")
    total = len(raw) + sum(map(len,textures.values()))
    lib.require(total <= MAX_TOTAL, "FBX 和贴图合计超过 88 MB，请缩小贴图")
    files = []
    seen = set()
    for n, data in textures.items():
        n=file_name(n)
        lib.require(PurePosixPath(n).suffix.lower() in PICTURES and n.casefold() not in seen,
                    "贴图重名或格式不受支持：" + n)
        seen.add(n.casefold())
        files.append(dict(name=n,sha256=_sha(data)))
    for data in [raw,*textures.values()]:
        path = _path(_sha(data))
        if not path.is_file():
            lib.atomic(path, data)
    return dict(filename=file_name(name),sha256=_sha(raw),textures=files,
                missing=list(dict.fromkeys(missing))[:128])


def _record(actor, expected=None):
    item=lib.read(lib.DB)["characters"][lib.identifier(actor)]
    lib.require(not item.get("archived"), "角色已移入回收站")
    source=item.get("asset")
    lib.require(source, "该角色只有预览缓存，请先关联原始 FBX")
    if expected is not None:
        lib.require(source["sha256"] == expected, "原始角色文件已改变，请重新导出")
    return item,source


def info(actor):
    row,source=_record(actor)
    return dict(name=row["name"],filename=source["filename"],sha256=source["sha256"])


def _read(digest):
    data=_path(digest).read_bytes()
    lib.require(_sha(data)==digest, "原始角色文件校验未通过")
    return data


def original(actor, expected):
    return _read(_record(actor,expected)[1]["sha256"])


def texture_files(actor, expected):
    files=_record(actor,expected)[1]["textures"]
    return [dict(f,data=base64.b64encode(_read(f["sha256"])).decode("ascii")) for f in files]


def initial_data(actor, expected_source, expected_pose=None):
    from fbx_pose_export import initial
    row, item = _record(actor, expected_source)
    data = initial(row, item, _read(item["sha256"]))
    if expected_pose is not None:
        lib.require(_sha(data) == expected_pose, "角色初始姿态已改变，请重新导出。")
    return data


def initial_info(actor):
    row, item = _record(actor)
    data = initial_data(actor, item["sha256"])
    return dict(name=row["name"] + " · 初始姿态",
                filename=item["filename"][:-4] + "_初始姿态.fbx", pose="initial",
                sourceHash=item["sha256"], sha256=_sha(data))


def package(actor, use_initial=False):
    _,item=_record(actor)
    blob=io.BytesIO()
    with zipfile.ZipFile(blob, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as z:
        for f in item["textures"]:
            z.writestr(file_name(f["name"]), _read(f["sha256"]))
        if use_initial:
            z.writestr(file_name(item["filename"][:-4] + "_初始姿态.fbx"),
                       initial_data(actor, item["sha256"]))
        else:
            z.writestr(file_name(item["filename"]), _read(item["sha256"]))
    return blob.getvalue()
