"""Match a human skeleton by role and ancestry. Indices always refer to FBX nodes."""

from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import re

import numpy as np

from fbx_aliases import classify_alias, is_attachment


SIDES = ("L", "R")
DIGITS = ("thumb", "index", "middle", "ring", "pinky")
ARM = ("upperarm", "forearm", "wrist")
LEG = ("thigh", "calf", "foot")
CENTER = ("hips", "chest", "neck", "head")
PAIRED = ("clavicle", *ARM, *LEG, "toe", *DIGITS)
SLOTS = [*CENTER, *(k + "_" + s for s in SIDES for k in PAIRED)]
REQUIRED = ["hips", *(k + "_" + s for s in SIDES for k in (*ARM, *LEG))]
ALIASES = {
    "hips": (
        "pelvis",
        "hips",
        "hip",
        "waist",
        "cog",
        "hipcenter",
        "骨盆",
        "腰",
        "胯",
        "下半身",
    ),
    "chest": (
        "chest",
        "upperchest",
        "spine",
        "ribcage",
        "torso",
        "back",
        "胸",
        "脊柱",
        "上半身",
    ),
    "neck": ("neck", "颈", "脖子", "首"),
    "head": ("head", "skull", "头", "頭"),
    "clavicle": (
        "clavicle",
        "scapula",
        "clav",
        "collar",
        "collarbone",
        "shoulder",
        "锁骨",
        "肩",
        "肩膀",
    ),
    "upperarm": ("upperarm", "uparm", "arm", "humerus", "大臂", "上臂", "腕"),
    "forearm": ("forearm", "lowerarm", "loarm", "elbow", "小臂", "前臂", "肘", "ひじ"),
    "wrist": ("hand", "wrist", "palm", "手", "手腕", "手首"),
    "thigh": ("thigh", "upleg", "upperleg", "femur", "hip", "大腿", "足"),
    "calf": ("calf", "shin", "lowleg", "lowerleg", "leg", "knee", "小腿", "膝", "ひざ"),
    "foot": ("foot", "ankle", "脚", "脚踝", "足首"),
    "toe": ("toe", "toes", "toebase", "ball", "football", "脚趾", "つま先"),
    "thumb": ("thumb", "finger0", "拇指", "親指"),
    "index": ("index", "indexfinger", "forefinger", "finger1", "食指", "人差指"),
    "middle": ("middle", "middlefinger", "mid", "finger2", "中指"),
    "ring": ("ring", "ringfinger", "finger3", "无名指", "薬指"),
    "pinky": ("pinky", "pinkie", "little", "littlefinger", "finger4", "小指"),
}
SKIP = re.compile(
    r"twist|roll|helper|socket|target|pole|nub|effector|clothing|corrective|ik(f|h|_|$)|(^|_)ik|_end($|_)|end$|_ctrl|_acc($|_)|metacarp|weapon|_tw\d|adjust|_aux|_drv"
)
PREFIX = re.compile(
    r"^(?:mixamorig\d*|bip(?:ed)?\d*|def|org|jnt|skel|joint|bone|cc|bn|bind|rig(?!ht))[_ .-]*"
)


def clean(name):
    """Keep numbering and sides for exact skeleton and reusable map matching."""
    return re.sub(
        r"fbxasc032", " ", name.rsplit("|", 1)[-1].rsplit(":", 1)[-1].lower()
    ).strip()


def signature(nodes):
    tree = [(clean(n["name"]), n["parent"], n["joint"]) for n in nodes]
    return hashlib.sha256(json.dumps(tree).encode()).hexdigest()[:24]


@lru_cache(maxsize=16384)
def classify(name):
    raw = clean(name)
    if SKIP.search(raw) or "_meta_" in raw or is_attachment(name):
        return None
    raw = re.sub(r"[ .\-]+", "_", PREFIX.sub("", raw))
    raw = re.sub(r"(?:_?(?:jnt|joint|bone|bind|bn))\d*$", "", raw)
    # Advanced Skeleton marks midline joints with _M. Do not treat a
    # generic scene "root" as hips, or identify a neck segment as the head.
    if raw == "root_m":
        return "hips"
    if re.fullmatch(r"neckpart_?\d+_m", raw):
        return "neck"
    raw = re.sub(r"_m$", "", raw)
    side = ""
    for token, s in (("left", "L"), ("right", "R"), ("左", "L"), ("右", "R")):
        if token in raw:
            raw = raw.replace(token, "_")
            side = s
            break
    if not side:
        match = re.search(r"(?:^|_)([lr])(?=_|$|\d+$)", raw)
        if match:
            side = match[1].upper()
            raw = raw[: match.start()] + "_" + raw[match.end() :]
    raw = raw.strip("_")
    # LArm / thighL are aliases only when the remaining name is a known role.
    options = [(side, raw)]
    if not side and raw:
        if raw[0] in "lr":
            options.append((raw[0].upper(), raw[1:]))
        if raw[-1] in "lr":
            options.append((raw[-1].upper(), raw[:-1]))
    for side, value in options:
        flat = value.replace("_", "")
        part = re.sub(r"\d+$", "", flat)
        last = re.sub(r"[\d_]+$", "", value).rsplit("_", 1)[-1]
        if re.search(r"(?:^|_)(?:arm|leg)_\d+$", value) and part not in (
            "upperarm",
            "upperleg",
            "lowerarm",
            "lowerleg",
        ):
            # Numbered deformation spans must be split at the bend, not
            # treated as a whole series of upper arms or calves.
            continue
        if side:
            # In RingFinger1_L the digit is Ring, 1 is the segment. Biped's
            # unqualified Finger1/Finger11 names follow a different convention.
            explicit = re.search(
                r"(thumb|index|middle|ring|pinky|pinkie|little)finger\d*$", flat
            )
            if explicit:
                digit = explicit[1]
                return (
                    ("pinky" if digit in ("pinkie", "little") else digit) + "_" + side
                )
            for digit in DIGITS:
                for word in ALIASES[digit]:
                    if re.search(
                        re.escape(word) + r"(?:\d+|proximal|intermediate|distal)?$",
                        flat,
                    ):
                        return digit + "_" + side
        for role, words in ALIASES.items():
            if role in DIGITS or (role in CENTER) == bool(side):
                continue
            if part in words:
                return role + ("_" + side if side else "")
        # A compound with an asset prefix (e.g. J_Bip_R_Lower_Arm)
        # is more specific than the final token "Arm".
        alias = classify_alias(name)
        if alias:
            return alias
        for role, words in ALIASES.items():
            if role not in DIGITS and (role in CENTER) != bool(side) and last in words:
                return role + ("_" + side if side else "")
    return None


def distance(v):
    return float(np.linalg.norm(v))


def head_chain(model):
    """Legacy rigs can tag the lower neck as torso, below the registered neck."""
    head = model["chains"].get("head", [])
    if len(head) == 2:
        parent = model["bones"][head[0]]["parent"]
        if (
            parent >= 0
            and parent not in model["chains"]["body"]
            and classify(model["bones"][parent]["name"]) == "neck"
        ):
            return [parent, *head]
    return head


class Skeleton:
    def __init__(self, nodes):
        self.nodes = nodes
        self.parent = [n["parent"] for n in nodes]
        self.children = defaultdict(list)
        self.labels = defaultdict(list)
        self.positions = np.array([n.get("bind", n["rest"])[:3] for n in nodes])
        self.paths = []
        self.joints = set()
        self._parts = [set() for _ in nodes]
        self._torso = {}
        self.people = []
        for i, n in enumerate(nodes):
            parent = n["parent"]
            if parent >= i or parent < -1:
                raise ValueError("FBX 骨骼层级无效")
            self.paths.append((self.paths[parent] if parent >= 0 else ()) + (i,))
            if not i:
                continue
            role = classify(n["name"])
            if role:
                self.labels[role].append(i)
                self._parts[i].add(role)
            if n["joint"] or role:
                self.joints.update(self.paths[i][1:])
        if not self.joints:
            # Some DCCs export the complete hierarchy as Nulls.
            self.joints = set(range(1, len(nodes)))
        for i in sorted(self.joints):
            self.children[self.parent[i]].append(i)
        for i in sorted(self.joints, reverse=True):
            if self.parent[i] > 0:
                self._parts[self.parent[i]].update(self._parts[i])

    def between(self, a, b):
        path = self.paths[b]
        return path[path.index(a) + 1 :] if a in path else ()

    def common(self, ids):
        return [
            group[0]
            for group in zip(*(self.paths[i] for i in ids))
            if len(set(group)) == 1
        ][-1]

    def torso_branch(self, hips):
        if hips not in self._torso:
            self._torso[hips] = self._find_torso(hips)
        return self._torso[hips]

    def _find_torso(self, hips):
        """Find the single upper-body branch of a split-root biped.

        Some exporters attach Spine and Pelvis separately to the COM.
        Never search all scene roots for missing limbs: require one shared
        hub and a coherent trunk outside the leg subtree.
        """
        parent = self.parent[hips]
        if parent <= 0 or len(self.children[hips]) < 2:
            return hips
        own = self._parts[hips]
        if any(k in own for k in ("upperarm_L", "upperarm_R", "wrist_L", "wrist_R")):
            return hips
        candidates = []
        for other in self.children[parent]:
            if other == hips:
                continue
            names = self._parts[other]
            if "hips" in names or any("thigh_" + s in names for s in SIDES):
                continue
            arms = all(any(k + "_" + side in names for k in ARM) for side in SIDES)
            if arms or ("chest" in names and ("head" in names or "neck" in names)):
                candidates.append(other)
        if candidates:
            return candidates[0] if len(candidates) == 1 else hips
        # No anatomical names in this branch. A center near the waist,
        # two descending leg chains and a single rising neck/arm fork
        # let the ordinary proportional checks in by_shape run unchanged.
        if len(self.children[parent]) != 2 or "chest" in own:
            return hips
        other = next(i for i in self.children[parent] if i != hips)
        if self._parts[other] or is_attachment(self.nodes[other]["name"]):
            return hips
        pos = self.positions
        down = [
            pos[hips, 1] - pos[g, 1]
            for child in self.children[hips]
            for g in self.children[child]
        ]
        if len(down) < 2:
            return hips
        depth = sorted(down, reverse=True)[1]
        if depth <= 1e-5 or distance(pos[hips] - pos[parent]) > 0.7 * depth:
            return hips
        branch = other
        for _ in range(14):
            children = self.children[branch]
            if len(children) >= 3 and pos[branch, 1] - pos[hips, 1] > 0.15 * depth:
                return other
            if len(children) != 1:
                break
            branch = children[0]
        return hips

    def torso_origin(self, hips):
        branch = self.torso_branch(hips)
        return hips if branch == hips else self.parent[hips]

    def in_body(self, hips, key, node):
        branch = (
            hips if key.split("_", 1)[0] in (*LEG, "toe") else self.torso_branch(hips)
        )
        return branch in self.paths[node] and node != hips

    def named(self, hips):
        found = {"hips": hips}
        origin = self.torso_origin(hips)
        choices = {
            k: [i for i in v if self.in_body(hips, k, i)]
            for k, v in self.labels.items()
        }
        for side in SIDES:
            for group in (("clavicle", *ARM), (*LEG, "toe")):
                prev = origin if "wrist" in group else hips
                end_key = ("wrist_" if "wrist" in group else "foot_") + side
                ends = choices.get(end_key, [])
                for item in group:
                    key = item + "_" + side
                    candidates = [
                        i for i in choices.get(key, []) if self.between(prev, i)
                    ]
                    if ends and key != end_key and item != "toe":
                        candidates = [
                            i
                            for i in candidates
                            if any(self.between(i, end) for end in ends)
                        ]
                    if candidates:
                        # E.g. a driven joint and an unparented, similarly named control.
                        prev = min(
                            candidates,
                            key=lambda i: (
                                not self.nodes[i]["joint"],
                                len(self.paths[i]),
                            ),
                        )
                        found[key] = prev
        for key in ("head", "neck", "chest"):
            ids = choices.get(key, [])
            if key == "chest":
                tips = [found[k] for k in ("wrist_L", "wrist_R", "head") if k in found]
                ids = [i for i in ids if all(self.between(i, tip) for tip in tips)]
            if key == "neck" and "head" in found:
                ids = [i for i in ids if self.between(i, found["head"])]
            if ids:
                found[key] = (
                    max(ids, key=lambda i: len(self.paths[i]))
                    if key != "head"
                    else ids[0]
                )
        return found

    def automatic(self):
        if len(self.labels["hips"]) > 64:
            raise ValueError("场景中骨盆候选过多，请单独导出所需的人物骨架")
        # Recover an unnamed pelvis from the bilateral leg divergence.
        # Prefer a named pelvis if its subtree already owns both legs.
        pelvis = set(self.labels["hips"])
        for segment in LEG:
            a, b = (self.labels[segment + "_" + s] for s in SIDES)
            if len(a) == len(b) == 1:
                if self.paths[a[0]][0] != self.paths[b[0]][0]:
                    continue
                common = self.common([a[0], b[0]])
                if (
                    common
                    and common not in (a[0], b[0])
                    and not pelvis.intersection(self.paths[common])
                ):
                    pelvis.add(common)
                break
        options = [self.named(i) for i in sorted(pelvis)]

        def score(row):
            return sum(k in row for k in REQUIRED)

        inferred = pelvis.difference(self.labels["hips"])
        for row in options:
            if score(row) < len(REQUIRED) and self.complete_links(row):
                inferred.add(row["hips"])
        options.sort(
            key=lambda row: (score(row), len(self.paths[row["hips"]])), reverse=True
        )
        known = options[0] if options else {}
        candidates = {}
        for row in options:
            if score(row) == len(REQUIRED):
                candidates.setdefault(tuple(row[k] for k in REQUIRED[1:]), row)
        self.people = [self.with_digits(row) for row in candidates.values()]
        if len(self.people) > 1:
            return known, "multiple"
        if score(known) == len(REQUIRED):
            method = "hierarchy" if known["hips"] in inferred else "names"
            return known, method
        inferred = self.by_shape(known)
        if inferred:
            # Honor named left/right even on backward facing rigs.
            if any(
                k in known and k in inferred and inferred[k] != known[k]
                for k in REQUIRED
            ):
                return known, "incomplete"
            return self.with_digits({**inferred, **known}), "hierarchy"
        return known, "incomplete"

    def complete_links(self, roles):
        """Consolidate segmented arms/legs between recognized anatomical ends."""
        if not all("wrist_" + s in roles and "foot_" + s in roles for s in SIDES):
            return False
        chest = self.common([roles["wrist_L"], roles["wrist_R"]])
        changed = False
        for side in SIDES:
            for chain in (ARM, LEG):
                start, mid, end = (k + "_" + side for k in chain)
                if start in roles and mid in roles:
                    continue
                origin = (
                    roles.get("clavicle_" + side, chest)
                    if chain == ARM
                    else roles["hips"]
                )
                path = self.between(origin, roles[end])
                # A shoulder without a separate clavicle is the upper arm.
                if (
                    chain == ARM
                    and start not in roles
                    and len(path) == 2
                    and roles.get("clavicle_" + side) == origin
                    and re.search("shoulder|肩", clean(self.nodes[origin]["name"]))
                ):
                    roles[start] = roles.pop("clavicle_" + side)
                    roles[mid] = path[0]
                    changed = True
                    continue
                if start in roles:
                    path = (roles[start], *self.between(roles[start], roles[end]))
                if len(path) < 3:
                    continue
                points = self.positions[list(path)]
                steps = np.diff(points, axis=0)
                spans = np.linalg.norm(steps, axis=1)
                if min(spans) < 1e-6:
                    continue
                progress = np.cumsum(spans)[:-1] / sum(spans)
                dirs = steps / spans[:, None]
                turn = np.linalg.norm(dirs[1:] - dirs[:-1], axis=1)
                eligible = np.where((progress >= 0.30) & (progress <= 0.72))[0]
                if not len(eligible):
                    continue
                rank = turn - abs(progress - 0.5) * 0.15
                joint = int(eligible[np.argmax(rank[eligible])]) + 1
                roles[start] = path[0]
                if mid not in roles or roles[mid] == path[0]:
                    roles[mid] = path[joint]
                changed = True
        return changed

    def with_digits(self, roles):
        for side in SIDES:
            wrist = roles.get("wrist_" + side)
            if not wrist:
                continue
            keys = [name + "_" + side for name in DIGITS]
            for key in keys:
                ids = [i for i in self.labels[key] if self.between(wrist, i)]
                if ids:
                    roles[key] = min(ids, key=lambda i: len(self.paths[i]))
            if any(k in roles for k in keys):
                continue
            # An unlabeled hand can be resolved if it has exactly five distinct
            # finger chains. The thumb lies apart from the four knuckles.
            roots = [i for i in self.children[wrist] if len(self.finger_chain(i)) >= 2]
            if len(roots) != 5:
                continue
            p = self.positions[roots]
            d = np.linalg.norm(p[:, None] - p[None, :], axis=-1)
            near = np.sort(d, axis=1)[:, 1]
            thumb = int(np.argmax(near))
            if near[thumb] <= np.median(near) * 1.25:
                continue
            other = [i for i in range(5) if i != thumb]
            index = min(other, key=lambda i: d[thumb, i])
            order = [thumb, *sorted(other, key=lambda i: d[index, i])]
            roles.update(zip(keys, [roots[j] for j in order]))
        return roles

    def finger_chain(self, root):
        chain = [root]
        while len(chain) < 3:
            candidates = [
                i
                for i in self.children[chain[-1]]
                if not SKIP.search(clean(self.nodes[i]["name"]))
            ]
            if len(candidates) != 1:
                break
            chain.append(candidates[0])
        return chain

    def by_shape(self, known):
        """Find a pelvis, two two-link legs and a chest with two arms.

        Restrict this fallback to recognizable bipeds. Never use depth-first
        node order as a left/right or finger assignment.
        """
        pos = self.positions
        children = self.children
        longest, lengths = {}, {}
        for i in sorted(self.joints, reverse=True):
            paths = [longest[j] for j in children[i]]
            tail = max(paths, key=lambda path: lengths[path[0]], default=())
            longest[i] = (i,) + tail
            lengths[i] = distance(pos[i] - pos[self.parent[i]]) + (
                lengths[tail[0]] if tail else 0
            )

        def branches(i):
            return sorted(
                (j for j in children[i] if not is_attachment(self.nodes[j]["name"])),
                key=lengths.get,
                reverse=True,
            )[:8]

        def hand_like(joint):
            # Ignore an unusually long prop attached below a wrist. The fan
            # of articulated fingers is stronger evidence than total length.
            return sum(bool(children[k]) for k in children[joint]) >= 3

        def links(first, arm=False):
            path = longest[first]
            if arm:
                for j in range(2, min(10, len(path))):
                    if hand_like(path[j]):
                        a, b = np.linalg.norm(
                            np.diff(pos[list(path[j - 2 : j + 1])], axis=0), axis=1
                        )
                        if min(a, b) > 1e-6 and min(a, b) >= 0.44 * max(a, b):
                            return path[j - 2 : j + 1], a + b
            if len(path) < 3:
                return
            spans = [distance(pos[j] - pos[i]) for i, j in zip(path, path[1:])]
            i = max(range(len(spans) - 1), key=lambda j: min(spans[j : j + 2]))
            a, b = spans[i : i + 2]
            if (
                min(a, b) < 1e-6
                or min(a, b) < 0.44 * max(a, b)
                or a + b < 0.45 * lengths[first]
            ):
                return
            return path[i : i + 4], a + b

        best = None
        for pelvis in [known["hips"]] if "hips" in known else sorted(self.joints):
            upper = self.torso_branch(pelvis)
            if len(children[pelvis]) < (3 if upper == pelvis else 2):
                continue
            for trunk in branches(pelvis) if upper == pelvis else [upper]:
                legs = [links(i) for i in branches(pelvis) if i != trunk]
                legs = [v for v in legs if v]
                if len(legs) < 2:
                    continue
                (a, la), (b, lb) = legs[:2]
                if abs(la - lb) > 0.24 * max(la, lb):
                    continue
                width = pos[a[0]] - pos[b[0]]
                if not 0.02 * la < distance(width) < 0.74 * la:
                    continue
                # Follow the torso, stopping before shoulders split.
                for hub in longest[trunk][:14]:
                    if (
                        len(children[hub]) < 3
                        or pos[hub, 1] - pos[pelvis, 1] < 0.12 * la
                    ):
                        continue
                    arms = {i: links(i, arm=True) for i in branches(hub)}
                    pair = [i for i, v in arms.items() if v]
                    pair.sort(key=lambda i: not hand_like(arms[i][0][2]))
                    if len(pair) < 2:
                        continue
                    (c, lc), (d, ld) = (arms[i] for i in pair[:2])
                    if (
                        abs(lc - ld) > 0.24 * max(lc, ld)
                        or not 0.25 * la < lc < 1.35 * la
                    ):
                        continue
                    rest = [i for i in arms if i not in pair[:2]]
                    if not rest:
                        continue
                    head = max(rest, key=lambda i: pos[longest[i][-1], 1])
                    face = longest[head]
                    # A branching skull may attach directly to the chest.
                    if len(children[head]) > 1 and all(
                        distance(pos[j] - pos[head])
                        < 0.55 * distance(pos[head] - pos[hub])
                        for j in children[head]
                    ):
                        face = (head,)
                    sideways = pos[c[0]] - pos[d[0]]
                    if distance(sideways) < 0.03 * lc:
                        continue
                    # Derive the lateral from the feet where possible.
                    left_first = width[0] >= 0
                    if len(a) > 3 and len(b) > 3:
                        toe = pos[a[3]] + pos[b[3]] - pos[a[2]] - pos[b[2]]
                        if abs(
                            np.dot(width, np.cross([0, 1, 0], toe))
                        ) > 0.05 * distance(width) * distance(toe):
                            left_first = np.dot(width, np.cross([0, 1, 0], toe)) > 0
                    for side, chain in (("L", a), ("R", b)):
                        if known.get("thigh_" + side) == chain[0]:
                            left_first = True
                        if known.get("thigh_" + side) == (b if side == "L" else a)[0]:
                            left_first = False
                    arms_lr = (
                        [c, d]
                        if (np.dot(width, sideways) > 0) == left_first
                        else [d, c]
                    )
                    result = {
                        "hips": pelvis,
                        "chest": hub,
                        "head": face[min(1, len(face) - 1)],
                    }
                    if len(face) > 1:
                        result["neck"] = face[0]
                    for side, arm, leg in zip(
                        SIDES, arms_lr, [a, b] if left_first else [b, a]
                    ):
                        for names, chain in ((ARM, arm), ((*LEG, "toe"), leg)):
                            result.update(
                                (name + "_" + side, i) for name, i in zip(names, chain)
                            )
                        if self.parent[arm[0]] != hub:
                            result["clavicle_" + side] = self.parent[arm[0]]
                    score = min(la, lb) + min(lc, ld)
                    if best is None or score > best[0]:
                        best = score, result
        return best[1] if best else None

    def resolve(self, roles):
        if not isinstance(roles, dict) or any(
            k not in SLOTS or type(i) is not int or not 0 < i < len(self.nodes)
            for k, i in roles.items()
        ):
            raise ValueError("FBX 部位映射无效，请重新选择骨骼")
        if not all(roles.get(k) for k in REQUIRED):
            raise ValueError("请指定骨盆及左右手臂、腿部的主要关节")
        if len(set(roles.values())) != len(roles):
            raise ValueError("不同部位不能共用同一根骨骼")
        hips = roles["hips"]
        origin = self.torso_origin(hips)
        branch = self.torso_branch(hips)
        chains, digits = {}, {}
        used = set()
        for side in SIDES:
            for name, keys in (
                ("arm", ARM),
                ("leg", (*LEG, "toe")),
                ("shoulder", ("clavicle",)),
            ):
                nodes = [roles[k + "_" + side] for k in keys if k + "_" + side in roles]
                chains[name + "_" + side] = nodes
                prev = hips if name == "leg" else origin
                if name != "leg" and nodes and branch not in self.paths[nodes[0]]:
                    raise ValueError("上肢应属于同一角色的躯干分支")
                for i in nodes:
                    if not self.between(prev, i):
                        raise ValueError("请核对骨骼父子关系，关节必须沿肢体向外排列")
                    prev = i
            shoulder = roles.get("clavicle_" + side)
            if shoulder and not self.between(shoulder, roles["upperarm_" + side]):
                raise ValueError("锁骨应当是同侧上臂的上级关节")
            fingers = []
            for name in DIGITS:
                i = roles.get(name + "_" + side)
                if i and not self.between(roles["wrist_" + side], i):
                    raise ValueError("指根应在同侧手腕下方")
                finger = self.finger_chain(i) if i else []
                if used.intersection(finger):
                    raise ValueError("多根手指指向同一条指链")
                used.update(finger)
                fingers.append(finger)
            digits["hand_" + side] = fingers
        for a in ("thigh_L", "thigh_R", "upperarm_L", "upperarm_R"):
            for b in ("thigh_L", "thigh_R", "upperarm_L", "upperarm_R"):
                if self.between(roles[a], roles[b]):
                    raise ValueError("不同肢体不能处于同一条关节链")
        hub = self.common([roles["upperarm_L"], roles["upperarm_R"]])
        chest = roles.get("chest", hub)
        if chest not in self.paths[hub] or branch not in self.paths[chest]:
            raise ValueError("胸部需要位于骨盆和两侧上臂的共同上级之间")
        chains["body"] = [hips, *self.between(origin, chest)]
        head = roles.get("head")
        neck = roles.get("neck")
        if (head and not self.between(chest, head)) or (
            neck and not self.between(chest, neck)
        ):
            raise ValueError("头、颈需要在胸部关节下方")
        if head and neck and not self.between(neck, head):
            raise ValueError("头部应在颈部的子层级中")
        # Preserve a second named neck when the selected joint is the upper
        # one, while keeping an explicit single user mapping authoritative.
        lower = []
        if neck and head:
            lower = [
                i for i in self.between(chest, neck)[:-1] if i in self.labels["neck"]
            ][-1:]
        chains["head"] = lower + [i for i in (neck, head) if i is not None]
        return chains, digits


_HELPER = re.compile(
    r"(?:^|[. _-])(?:(?:start|middle|end)?slider?|ctrl|controller|helper|twist|"
    r"corrective|fuzhu|辅助骨?|aux|pole|socket)[_\d]*(?=[. _-]|$)"
)


def _main_joint(sk, index):
    """A helper suffix alone is not proof. Some rigs are entirely controls."""
    raw = clean(sk.nodes[index]["name"])
    base = _HELPER.sub("", raw).strip(". _-")
    if not base or base == raw:
        return
    label = classify(base)
    branch = sk.paths[index][1:]
    for i in sk.labels.get(label, ()) if label else sk.joints:
        if i == index or not sk.nodes[i]["joint"]:
            continue
        # A main joint may be a sibling of the slider's parent. Do not
        # borrow a matching name from another character in the same FBX.
        if i not in branch and sk.parent[i] not in branch and index not in sk.paths[i]:
            continue
        if clean(sk.nodes[i]["name"]) == base:
            return sk.nodes[i]["name"]


def _role_conflict(sk, key, index):
    """Trust explicit anatomical labels, never an absolute X direction."""
    name = sk.nodes[index]["name"]
    main = _main_joint(sk, index)
    if main:
        return f"选中的是辅助骨，请选择主关节 {main}"
    role, _, side = key.partition("_")
    label = classify(name)
    if not label:
        # End joints and some helper joints have no label of their own.
        # A tip on a named finger/toe is not a wrist/ankle.
        if role in ("wrist", "foot"):
            tips = DIGITS if role == "wrist" else ("toe",)
            for parent in reversed(sk.paths[index][1:-1]):
                ancestor = classify(sk.nodes[parent]["name"])
                if ancestor:
                    if ancestor.partition("_")[0] in tips:
                        return "请选择手腕或脚踝主关节，不要选择指尖或趾端"
                    break
        return
    source, _, direction = label.partition("_")
    if side and direction and direction != side:
        return "骨骼名称显示左右侧相反，请核对角色自身的左右侧"
    if role == source:
        return
    # Shoulder can mean the clavicle or the arm socket, and bare Arm/Leg
    # names are not enough to identify the proximal or distal segment.
    raw = clean(name)
    if {role, source} == {"clavicle", "upperarm"} and (
        "shoulder" in raw or "肩" in raw
    ):
        return
    stem = re.sub(r"left|right|[左右]|[\W_\d]", "", PREFIX.sub("", raw))
    if {role, source} == set(ARM[:2]) and re.fullmatch("[lr]?arm[lr]?", stem):
        return
    if {role, source} == set(LEG[:2]) and re.fullmatch("[lr]?leg[lr]?", stem):
        return
    return "骨骼名称与部位不符，请核对关节位置"


def mapping_errors(sk, roles):
    """Collect per-slot diagnostics while an FBX map is being edited.

    Resolve only needs to reject the first invalid complete mapping. The
    editor must also show every missing required slot and all independent
    mistakes without turning an entire limb red for one bad assignment.
    """
    roles = roles if isinstance(roles, dict) else {}
    errors = {k: "尚未指定必选部位" for k in REQUIRED if k not in roles}
    assigned = {}
    owners = defaultdict(list)
    for key, i in roles.items():
        if key not in SLOTS:
            errors[key] = "未知的模板部位"
        elif type(i) is not int or not 0 < i < len(sk.nodes):
            errors[key] = "请指定文件中的有效关节"
        elif not np.isfinite(sk.positions[i]).all():
            errors[key] = "关节坐标无效，请检查文件参考姿势"
        else:
            assigned[key] = i
            owners[i].append(key)
    for i, keys in owners.items():
        for key in keys:
            if len(keys) > 1:
                errors[key] = (
                    f"#{i} {sk.nodes[i]['name']} 被多个部位共用，请只保留一个映射"
                )
            else:
                conflict = _role_conflict(sk, key, i)
                if conflict:
                    errors[key] = conflict

    # Do not use already invalid assignments to validate neighboring slots.
    nodes = {k: i for k, i in assigned.items() if k not in errors}
    hips = nodes.get("hips")
    if hips and len(nodes) > 1:
        outside = [
            k for k, i in nodes.items() if k != "hips" and not sk.in_body(hips, k, i)
        ]
        # If no selected joint descends from the pelvis, the pelvis itself
        # is the likely mistake. Avoid blaming every otherwise valid limb.
        if len(outside) == len(nodes) - 1 and len(outside) > 1:
            errors["hips"] = "所选骨盆不在其他关节的上级，请核对源角色"
            del nodes["hips"]
        else:
            for key in outside:
                errors[key] = "请选择同一角色对应分支中的关节"
                del nodes[key]

    def ordered(keys, message):
        previous = None
        for key in keys:
            if key not in nodes or key in errors:
                continue
            if previous and not sk.between(nodes[previous], nodes[key]):
                errors[key] = message
                if previous in assigned and sk.between(nodes[key], nodes[previous]):
                    errors[previous] = message
                continue
            previous = key

    starts = []
    used = {}
    for side in SIDES:
        for parts in (ARM, LEG):
            chain = [part + "_" + side for part in parts]
            start = next((key for key in chain if key in nodes), None)
            if start:
                starts.append(start)
            ordered(chain, "关节应从骨盆沿同侧肢体向外排列")
            for a, b in zip(chain, chain[1:]):
                if (
                    a in nodes
                    and b in nodes
                    and distance(sk.positions[nodes[a]] - sk.positions[nodes[b]])
                    <= 1e-5
                ):
                    errors[a] = errors[b] = "相邻关节位置重叠，请检查辅助骨和参考姿势"
        clavicle = "clavicle_" + side
        arm = "upperarm_" + side
        if (
            clavicle in nodes
            and arm in nodes
            and not sk.between(nodes[clavicle], nodes[arm])
        ):
            errors[clavicle] = "锁骨应位于骨盆与同侧上臂之间"
        ordered(["foot_" + side, "toe_" + side], "脚趾应在同侧脚踝下方")
        for digit in DIGITS:
            key = digit + "_" + side
            if key not in nodes:
                continue
            ordered(["wrist_" + side, key], "指根应在同侧手腕下方")
            for bone in sk.finger_chain(nodes[key]):
                if bone in used:
                    errors[key] = errors[used[bone]] = "多根手指指向同一条指链"
                used[bone] = key
    for j, a in enumerate(starts):
        for b in starts[j + 1 :]:
            if sk.between(nodes[a], nodes[b]) or sk.between(nodes[b], nodes[a]):
                errors[a] = errors[b] = "不同肢体不能处于同一条关节链"

    arms = [nodes[k] for k in ("upperarm_L", "upperarm_R") if k in nodes]
    chest = nodes.get("chest")
    if chest is not None and any(not sk.between(chest, i) for i in arms):
        errors["chest"] = "胸部应位于骨盆与两侧上臂的共同上级之间"
    if chest is None and len(arms) == 2:
        if sk.paths[arms[0]][0] == sk.paths[arms[1]][0] and (hub := sk.common(arms)):
            nodes["chest"] = hub
        else:
            errors["upperarm_L"] = errors["upperarm_R"] = "请选择同一套骨架的关节"
    ordered(["chest", "neck", "head"], "头颈关节应从胸部向颈部、头部排列")
    return errors
