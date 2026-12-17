"""Conservative extra anatomical labels for the FBX hierarchy matcher."""

import re
import unicodedata


def _lookup(groups):
    return {word: key for key, words in groups.items() for word in words.split()}


_CENTER = _lookup(
    {
        "hips": "pelvis hips hip hipcenter hipcentre pelvisroot lowerbody sacrum cog com centerofmass "
        "骨盆 盆骨 骨盤 髋 髖 胯 腰骨 臀部 质心 質心 下半身 gupen pengu",
        "chest": "spine spineupper upperspine thorax chest upperchest chestupper thoracic ribcage torso "
        "胸 胸部 胸椎 脊椎 脊柱 脊背 上半身 xiong jizhu jizhui",
        "neck": "neck neckbase baseneck neckpart cervical 颈 頸 脖子 颈部 頸部 颈椎 頸椎 首 bozi jingbu",
        "head": "head skull cranium 头 頭 头部 頭部 头骨 頭骨 tou toubu",
    }
)
_LIMBS = _lookup(
    {
        "clavicle": "clavicle clavical clav clavic collar collarbone shoulder shldr scapula "
        "锁骨 鎖骨 肩 肩膀 肩胛骨 肩甲骨 suogu jian",
        "upperarm": "upperarm armupper armup uparm armu uarm humerus bicep biceps arm "
        "上臂 大臂 上胳膊 肱骨 上腕 腕 shangbi dabi",
        "forearm": "forearm lowerarm loarm armlo armlow armlower armfore elbow elbo elb ulna radius "
        "前臂 下臂 小臂 手肘 肘 肘部 前腕 ひじ ヒジ qianbi xiaobi zhou",
        "wrist": "hand wrist wrst palm hnd carpus 手腕 腕部 手掌 手 手首 shouwan shou",
        "thigh": "thigh thighbone upleg upperleg legupper legup uleg legu femur hip "
        "大腿 上腿 大腿骨 股骨 髋 髖 足 datui",
        "calf": "calf lowerleg lowleg loleg leglower leglo leglow shin shinbone tibia knee leg "
        "小腿 下腿 膝盖 膝蓋 膝 脛 ひざ ヒザ xiaotui xigai",
        "foot": "foot ankle ank ft 脚 脚腕 脚踝 踝 踝部 足首 腳 腳踝 jiao jiaohuai",
        "toe": "toe toes toebase toesbase football ball ballfoot balloffoot toeball "
        "脚趾 腳趾 脚尖 前脚掌 足先 つま先 爪先 jiaozhi",
    }
)
_DIGITS = _lookup(
    {
        "thumb": "thumb thmb pollex 拇指 大拇指 姆指 親指 muzhi",
        "index": "index forefinger pointer 食指 人差指 人差し指 人指 shizhi",
        "middle": "middle 中指 zhongzhi",
        "ring": "ring 无名指 無名指 薬指 wumingzhi",
        "pinky": "pinky pinkie little 小指 小拇指 xiaozhi",
    }
)
_SIDES = _lookup(
    {"L": "left l lf lt lft 左 左侧 左側 zuo", "R": "right r rt rgt 右 右侧 右側 you"}
)
_AFFIX = set(
    "joint jnt bind bnd def bone bn sk skel skin j fk link 骨骼 骨架 关节 關節".split()
)
_ATTACH = set(
    "attachment attach socket weapon sword axe bow gun rifle shield holster prop item "
    "cape cloth clothing skirt jacket sleeve armor armour backpack hair helmet accessory spring "
    "effector target pole polevector locator loc marker dummy twist roll helper aux "
    "auxiliary corrective end tip nub slider slide metacarpal metacarp fuzhu".split()
)
_BLOCK = re.compile(
    r"buffbone|socket|attachment|weapon|shoulderpad|scapulapad|twist|metacarp|endsite|"
    r"武器|挂点|掛點|道具|披风|披風|布料|裙|头发|頭髮|辅助|輔助|補助|末端|扭转|扭轉|捩|弹簧"
)
_BOUNDARY = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_DIGIT = re.compile(
    r"(?:hand|wrist)?(?:f|finger|digit)?("
    + "|".join(_DIGITS)
    + r")(?:finger)?(?:proximal|intermediate|distal|prox|inter|dist|[abc])?$"
)


def _tokens(name):
    # A shoulder in the DAG path or a character namespace is not the bone's side.
    leaf = unicodedata.normalize("NFKC", name.rsplit("|", 1)[-1].rsplit(":", 1)[-1])
    leaf = re.sub("fbxasc(?:032|045|046|095)", " ", leaf, flags=re.I)
    leaf = re.sub(r"([左右](?:侧|側)?)", r" \1 ", leaf)
    leaf = re.sub(r"关节|關節|骨骼|骨架", " ", leaf)
    # MMD deformation legs use a D suffix distinct from IK target chains.
    leaf = re.sub(r"(足首|足|膝|ひざ|ヒザ)D$", r"\1", leaf)
    return re.findall(r"[^\W_\d]+|\d+", _BOUNDARY.sub(" ", leaf).casefold())


def _attachment(words):
    return bool(_ATTACH.intersection(words) or _BLOCK.search("".join(words)))


def is_attachment(name):
    """Exclude definite props and markers, not entire control-only hierarchies."""
    return _attachment(_tokens(name))


def classify_alias(name):
    """Match complete anatomical terms. Do not guess a side from node order."""
    words = _tokens(name)
    if not words or _attachment(words) or "ik" in words or "meta" in words:
        return None
    sides = {_SIDES[w] for w in words if w in _SIDES}
    if len(sides) > 1:
        return None
    side = next(iter(sides), None)
    terms = [w for w in words if w not in _AFFIX and w not in _SIDES]
    if not terms:
        return None
    if not side and terms[-2:] == ["root", "m"]:
        return "hips"
    if not side and terms[-1] in ("m", "c", "center", "centre"):
        terms.pop()
    numbered = bool(terms and terms[-1].isdecimal())
    if numbered:
        terms.pop()
    if not terms:
        return None
    # Keep generic numbered deformation spans available for geometric splitting.
    if (
        numbered
        and terms[-1] in ("arm", "leg", "palm")
        and (
            len(terms) < 2
            or terms[-2] not in ("up", "upper", "fore", "lo", "lower", "low")
        )
    ):
        return None
    # Inspect at most the final four terms, taking the most specific first.
    # Asset and rig prefixes can then be arbitrary without matching substrings
    # such as "arm" in "alarm" or "ring" in "spring".
    for n in range(min(4, len(terms)), 0, -1):
        word = "".join(terms[-n:])
        if not side and word in _CENTER:
            return _CENTER[word]
        if side:
            role = _LIMBS.get(word)
            if not role and (match := _DIGIT.fullmatch(word)):
                role = _DIGITS[match[1]]
            if role:
                return role + "_" + side
        else:
            # Compact names such as lforearm and handrt.
            for key, suffix in _SIDES.items():
                for bare in (word.removeprefix(key), word.removesuffix(key)):
                    if bare == word or bare in ("arm", "leg", "palm") and numbered:
                        continue
                    if bare in _LIMBS:
                        return _LIMBS[bare] + "_" + suffix
                    if match := _DIGIT.fullmatch(bare):
                        return _DIGITS[match[1]] + "_" + suffix
    return None
