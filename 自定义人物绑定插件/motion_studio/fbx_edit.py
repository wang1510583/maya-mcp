"""Create static FBX 7 pose variants without rebuilding meshes or parsing arrays.

Keep the original data in an immutable buffer. Only structural headers, selected
Model properties and animation metadata can change. No FBX-linked paths are read.
"""
from dataclasses import dataclass, field
import math
import re
import struct

_MAGIC = b"Kaydara FBX Binary  \0\x1a\0"
_ANIMATION = {b"AnimationCurve", b"AnimationCurveNode", b"AnimationLayer", b"AnimationStack",
              b"AnimationEvaluator", b"AnimCurve", b"AnimCurveNode", b"AnimLayer", b"AnimStack"}
_SIZE = 64 * 1024 * 1024
_MAX_NODES = 250000
_MAX_MODELS = 8192
_DEPTH = 96
_ERROR = "FBX 结构异常或不支持静态姿态导出，请改用原始 FBX。"


def _check(ok, message=_ERROR):
    if not ok:
        raise ValueError(message)


@dataclass(eq=False, slots=True)
class _Node:
    key: bytes
    start: int
    data: int
    begin: int
    end: int
    count: int = 0
    children: list = field(default_factory=list)
    block: bool = False


def _only(nodes, key):
    found = [n for n in nodes if n.key == key]
    _check(len(found) <= 1)
    return found[0] if found else None


def _vector(v):
    try:
        vals = tuple(float(x) for x in v)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("角色姿态变换无效") from exc
    _check(len(vals) == 3 and all(math.isfinite(x) and abs(x) < 1e8 for x in vals),
           "角色姿态变换无效")
    return vals


# Only names followed by a colon open nodes. Strings/comments can contain
# braces, colons, commas or whole lines that look like FBX geometry.
_TOK = re.compile(rb'"[^"]*"|["{}]|;[^\r\n]*|([A-Za-z_][a-zA-Z0-9_]{0,127})[ \t]{0,128}:')
_VALUE = re.compile(rb'\s*(?:"([^"]*)"|([+-]?\d{1,20}))\s*(?:,|(?=;)|$)')


class Document:
    """Model indices refer to file order, not to ufbx's topological order."""

    def __init__(self, raw):
        _check(isinstance(raw, bytes) and 0 < len(raw) <= _SIZE,
               "FBX 为空或超过 64 MB。")
        self.raw = raw
        self.binary = raw.startswith(_MAGIC)
        self._count = 0
        if self.binary:
            _check(len(raw) >= 27)
            self.version = struct.unpack_from("<I", raw, 23)[0]
            _check(7000 <= self.version < 8000)
            self.header = struct.Struct("<QQQB" if self.version >= 7500 else "<IIIB")
            self.null = bytes(self.header.size)
            self.roots, self.tail = self._binary(27, len(raw), 0)
        else:
            self.roots = self._ascii()
            header = _only(self.roots, b"FBXHeaderExtension")
            version = _only(header.children, b"FBXVersion") if header else None
            self.version = self._read(version, 1)[0] if version else 7400
            _check(isinstance(self.version, int) and 7000 <= self.version < 8000)
        self.names = []
        self._models = []
        self._remove = set()
        self._changes = {}
        self._scan()

    def _binary(self, pos, limit, depth):
        _check(depth <= _DEPTH)
        rows = []
        size = self.header.size
        while pos < limit:
            _check(pos + size <= limit)
            end, count, length, n = self.header.unpack_from(self.raw, pos)
            if end == 0:
                _check(self.raw[pos:pos+size] == self.null)
                _check(not depth or pos + size == limit)
                return rows, pos + size
            self._count += 1
            data = pos + size + n
            begin = data + length
            _check(self._count <= _MAX_NODES and n and begin <= end <= limit and count <= length)
            node = _Node(self.raw[pos+size:data], pos, data, begin, end, count)
            if begin < end:
                node.block = True
                node.children, finish = self._binary(begin, end, depth + 1)
                _check(finish == end)
            rows.append(node)
            pos = end
        raise ValueError(_ERROR)

    def _ascii(self):
        roots = []
        stack = []
        children = roots
        leaf = None
        for match in _TOK.finditer(self.raw):
            token = self.raw[match.start()]
            if token == 59:  # comment
                continue
            if token == 34:  # string
                _check(match.end() > match.start()+1)
                continue
            if token == 123:  # {
                _check(leaf is not None and len(stack) < _DEPTH)
                leaf.block = True
                leaf.begin = match.end()
                stack.append((leaf, children))
                children = leaf.children
                leaf = None
                continue
            if leaf:
                leaf.end = leaf.begin = match.start()
                leaf = None
            if token == 125:  # }
                _check(stack)
                node, children = stack.pop()
                node.end = match.end()
                continue
            self._count += 1
            _check(self._count <= _MAX_NODES)
            leaf = _Node(match[1], match.start(), match.end(), 0, 0)
            children.append(leaf)
        _check(not stack)
        if leaf:
            leaf.end = leaf.begin = len(self.raw)
        return roots

    def _read(self, node, count):
        """Only read the prefix we need. Everything else remains opaque."""
        pos, stop = node.data, node.begin
        result = []
        if not self.binary:
            for _ in range(count):
                match = _VALUE.match(self.raw, pos, min(stop, pos + 16384))
                _check(match is not None)
                result.append(match[1] if match[1] is not None else int(match[2]))
                pos = match.end()
            return result
        _check(node.count >= count)
        for _ in range(count):
            _check(pos < stop)
            tag = self.raw[pos:pos+1]
            pos += 1
            if tag == b"S":
                _check(pos+4 <= stop)
                n = struct.unpack_from("<I", self.raw, pos)[0]
                pos += 4
                _check(n <= 16384 and pos+n <= stop)
                result.append(self.raw[pos:pos+n])
                pos += n
            else:
                fmt = {b"L": "<q", b"I": "<i", b"Y": "<h"}.get(tag)
                _check(fmt and pos + struct.calcsize(fmt) <= stop)
                result.append(struct.unpack_from(fmt, self.raw, pos)[0])
                pos += struct.calcsize(fmt)
        return result

    def _scan(self):
        objects = _only(self.roots, b"Objects")
        _check(objects is not None)
        seen, removed = set(), set()
        for node in objects.children:
            if node.key != b"Model" and node.key not in _ANIMATION:
                continue
            ident = self._read(node, 1)[0]
            _check(type(ident) is int and ident != 0 and ident not in seen)
            seen.add(ident)
            if node.key in _ANIMATION:
                removed.add(ident)
                self._remove.add(node)
                continue
            raw_name = self._read(node, 2)[1]
            _check(isinstance(raw_name, bytes) and len(raw_name) <= 4096)
            name = raw_name.split(b"\0\1", 1)[0].removeprefix(b"Model::").decode("utf8", "replace")
            self.names.append(name)
            self._models.append(node)
            _check(len(self._models) <= _MAX_MODELS)
        _check(self.names)
        _check(len(self.names) == len(set(self.names)), "FBX 模型节点重名，无法安全映射初始姿态。")
        connections = _only(self.roots, b"Connections")
        if connections and removed:
            for link in connections.children:
                if link.key in (b"C", b"Connect"):
                    _, src, dst = self._read(link, 3)
                    _check(type(src) is int and type(dst) is int)
                    if src in removed or dst in removed:
                        self._remove.add(link)
        defs = _only(self.roots, b"Definitions")
        if defs:
            decrease = 0
            for item in defs.children:
                if item.key == b"ObjectType" and self._read(item, 1)[0] in _ANIMATION:
                    self._remove.add(item)
                    count = _only(item.children, b"Count")
                    if count:
                        value = self._read(count, 1)[0]
                        _check(type(value) is int and 0 <= value <= 0x7fffffff)
                        decrease += value
            count = _only(defs.children, b"Count")
            if count and decrease:
                total = self._read(count, 1)[0]
                _check(type(total) is int and 0 <= total <= 0x7fffffff)
                self._changes[count] = (b"Count", (max(0, total-decrease),))
        self._remove.update(n for n in self.roots if n.key == b"Takes")
        docs = _only(self.roots, b"Documents")
        if docs:
            for doc in docs.children:
                for props in doc.children:
                    if props.key == b"Properties70":
                        for p in props.children:
                            if p.key == b"P" and self._read(p,1)[0] == b"ActiveAnimStackName":
                                self._remove.add(p)

    def render(self, rotations, translations):
        _check(isinstance(rotations, dict) and isinstance(translations, dict))
        ids = rotations.keys() | translations.keys()
        _check(all(type(i) is int and 0 <= i < len(self.names) for i in ids))
        changes = self._changes.copy()
        additions = {}
        for i in ids:
            model = self._models[i]
            props = _only(model.children, b"Properties70")
            _check(not any(p.key == b"Properties60" for p in model.children))
            fields = {}
            if i in rotations:
                fields[b"RotationOrder"] = (b"enum", b"", b"", 0)
                fields[b"Lcl Rotation"] = (b"Lcl Rotation", b"", b"A", *_vector(rotations[i]))
            if i in translations:
                fields[b"Lcl Translation"] = (b"Lcl Translation", b"", b"A", *_vector(translations[i]))
            if props:
                seen = set()
                for p in props.children:
                    if p.key != b"P":
                        continue
                    key = self._read(p, 1)[0]
                    if key in (b"RotationOrder", b"Lcl Rotation", b"Lcl Translation"):
                        _check(key not in seen)
                        seen.add(key)
                    if key in fields:
                        _check(not p.children)
                        changes[p] = (b"P", (key, *fields.pop(key)))
            if fields:
                additions[props or model] = [(b"P", (k, *v)) for k,v in fields.items()]
        if self.binary:
            return self._emit_binary(changes, additions)
        return self._emit_ascii(changes, additions)

    def _emit_binary(self, changes, additions):
        out = bytearray(self.raw[:27])
        def header(key, count, data):
            pos = len(out)
            out.extend(self.header.pack(0, count, len(data), len(key)))
            out.extend(key)
            out.extend(data)
            return pos

        def finish(pos):
            struct.pack_into("<Q" if self.version >= 7500 else "<I", out, pos, len(out))

        def write(key, fields):
            buf = bytearray()
            for val in fields:
                if isinstance(val, bytes):
                    buf.extend(b"S" + struct.pack("<I", len(val)) + val)
                elif isinstance(val, int):
                    buf.extend(b"I" + struct.pack("<i", val))
                else:
                    buf.extend(b"D" + struct.pack("<d", val))
            finish(header(key, len(fields), buf))

        def emit(nodes):
            for n in nodes:
                if n in self._remove:
                    continue
                if n in changes:
                    write(*changes[n])
                    continue
                pos = len(out)
                out.extend(memoryview(self.raw)[n.start:n.begin])
                emit(n.children)
                if n in additions:
                    if n.key == b"Model":
                        start = header(b"Properties70", 0, b"")
                    for item in additions[n]:
                        write(*item)
                    if n.key == b"Model":
                        out.extend(self.null)
                        finish(start)
                if n.block or n in additions:
                    out.extend(self.null)
                finish(pos)
                _check(len(out) <= _SIZE, "姿态 FBX 超过 64 MB")

        emit(self.roots)
        out.extend(self.null)
        footer = self.raw[self.tail:]
        # Standard footer: 16-byte file ID, alignment padding, 4 reserved bytes,
        # version, 120 zeros and 16-byte signature. Preserve unknown footer bytes.
        if (160 <= len(footer) <= 176 and
                footer[-140:-136] == struct.pack("<I",self.version) and
                not any(footer[16:-144])):
            out.extend(footer[:16])
            out.extend(bytes(16 - (len(out) % 16)))
            out.extend(footer[-144:])
        else:
            out.extend(footer)
        _check(len(out) <= _SIZE, "姿态 FBX 超过 64 MB")
        return bytes(out)

    def _emit_ascii(self, changes, additions):
        def line(key, fields):
            vals = [b'"'+v+b'"' if isinstance(v, bytes) else str(v).encode() for v in fields]
            return key + b": " + b",".join(vals) + b"\n"

        edits = [(n.start, n.end, b"") for n in self._remove]
        edits.extend((n.start, n.end, line(*data)) for n,data in changes.items())
        for node, fields in additions.items():
            data = b"\n" + b"".join(line(*item) for item in fields)
            pos = node.end - 1
            if node.key == b"Model":
                data = b"\nProperties70: {" + data + b"}\n"
            if not node.block:
                pos = node.end
                data = b" {"+data+b"}\n"
            edits.append((pos, pos, data))
        out = bytearray()
        cursor = 0
        for start, end, replacement in sorted(edits):
            _check(cursor <= start <= end <= len(self.raw))
            out.extend(memoryview(self.raw)[cursor:start])
            out.extend(replacement)
            cursor = end
        out.extend(memoryview(self.raw)[cursor:])
        _check(len(out) <= _SIZE, "姿态 FBX 超过 64 MB")
        return bytes(out)
