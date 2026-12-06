# -*- coding: utf-8 -*-
"""生成后质量闸：主动发言出口的最后一道，拦「没有具体接点」的回复。

只做本地确定性判断，不新增模型调用（任务单硬要求）。判断依据四类：
1. 泛泛附和：整句只是「确实/难绷/确实难绷」这类，没有踩到任何具体的事
2. 换个说法重复原句：跟触发句或最近群友的话重合度过高
3. 没有具体接点：既没引用具体词、也没具体事实/反问/情绪，只在评价「这话说得」
4. 明显答非所问：问句没被回应，或回复跟触发句零重叠且触发句有明确语义

为什么不用模型判：多一次调用就多一倍延迟和成本，而且「有没有具体接点」
本来就是可判的形态问题——有没有具体名词、有没有反问、有没有超出原句的信息。
判不准就放行：宁可放过一条平庸的，也不误杀正常接梗（任务单只要求拦住
明显没接点的）。

重生成策略：主动发言被拦 → 最多重新生成一次；第二次仍不合格 → 沉默。
被叫（@/引用/唤醒）不因质量闸静默：先试本地改写，仍不合格发安全兜底。
"""

from __future__ import annotations

import re

from . import repeat_guard

# 纯语气词/纯附和：整句只有这些就等于没说话
_FILLER_ONLY = re.compile(
    r"^[\s，,。.！!？?～~、…\.]*(?:"
    r"确实|确实确实|确实啊|确实哦|难绷|难绷啊|真难绷|太真实|太真实了|"
    r"确实难绷|真的|真的假的|草|乐|典|绷|6|啊|哦|嗯|嗯嗯|哈哈|哈哈哈|"
    r"笑死|绝了|无语|服了|好|好的|行|可以|收到|对|对的|是啊|没错|"
    r"那确实|那必须的|必须的|包是的|没毛病|合理|确实合理|有道理|"
    r"太强了|确实强|牛|牛逼|厉害|可以的|心疼|抱抱|加油"
    r")+[\s，,。.！!？?～~、…\.]*$"
)

# 「只在评价这句话本身」的句式：没有具体接点的典型形态
_META_ONLY = re.compile(
    r"^[\s，,。.！!？?～~、…\.]*(?:"
    r"你这话说的|这话说的|你说的对|你说得对|这话没毛病|这话在理|"
    r"确实是这样|就是这样|说的没错|说得没错|这话我认同|"
    r"你还真别说|你还别说|该说不说|有一说一|"
    r"我不知道该说什么|我不知道说啥|我不知道说点什么"
    r")[\s，,。.！!？?～~、…\.]*$"
)

# 「我不知道/说不上来」这类空手话：不含任何具体内容。
# 词表对齐 respond.py 的 SAFE_FALLBACKS——那些是被叫时的安全兜底，
# 不能当正文发，否则每次卡壳都吐同一句，群里就成了口头禅
_HEDGING = re.compile(
    r"^[\s，,。.！!？?～~、…\.]*(?:"
    r"这个我还真说不上来|我还真说不上来|说不上来|"
    r"你这句把我问住了|把我问住了|"
    r"等我想想再说|等我想想|我想想|"
    r"这个我不太确定|我不太确定|不太确定|"
    r"我不知道该说啥|不知道该说啥|不知道说啥|不知道说点什么|"
    r"我也不知道|我哪知道|这我哪知道|这我真不知道|"
    r"这个我不懂|我不懂|不太懂|"
    r"容我想想|我想想再说|这个嘛|"
    r")[\s，,。.！!？?～~、…\.]*$"
)

# 泛泛评价+无具体内容：整句只有「这也太 X 了」这种评价骨架。
# 挂了前缀（草，…/难绷，…）或后缀（…吧/…，你昨天…）就不算——那是在接话，
# 只有光秃秃一句评价才是没接点。宁可放过一条平庸的，也别把正常接梗掐掉。
# 副词段要能连用：口语里「这也太离谱了」「这真太抽象了」都是两个副词叠着说，
# 原来只允许一个，「也太」这种最常见的说法反而漏了
_VAGUE_EVAL = re.compile(
    r"^(?:这|那|这个|那个|这事|那事)"
    r"(?:也|真|太|好|挺|确实|可)+"
    r"(?:离谱|夸张|抽象|逆天|炸裂|狠|强|牛|猛|秀|绝|神|顶|典|乐|草|蚌埠住了)"
    r"(?:了|啊|哦|捏|呀)?$"
)

# 反问/追问：算具体接点（它在推进对话）
_QUESTION = re.compile(r"[？?]|(?:吗|呢|吧|啊)[？?]?$|^(?:啥|什么|怎么|为什么|谁|哪|几)")

# 具体名词信号：数字、英文标识、专有名词式的中文长词
_CONCRETE = re.compile(r"[0-9]{1,}|[A-Za-z]{2,}")

# 人称指代 + 动作/状态：说明这句在讲具体的人做了什么，不是空评价。
# 「三点了还不睡」「你不是刚吃过」「你这不得连夜跑路」都靠这个放行
_REFERENT = re.compile(
    r"(?:你|我|他|她|它|咱|咱们|大家|群里|别人)"
    r"[^\s，。！？,.!?]{0,6}?"
    r"(?:不|没|别|要|会|能|得|就|都|还|又|在|去|来|吃|睡|跑|买|看|说|写|玩|用|懂|知道|明白|信|怕|想|敢|好|饿|困|累|忙|闲|穷|富|胖|瘦|高|矮|快|慢|早|晚|多|少|对|错|行|可以|不行)"
)

# 时间/地点指向：三点、昨天、刚才、楼上、群里
_TIME_PLACE = re.compile(
    r"(?:[0-9一二两三四五六七八九十]+(?:点|号|天|周|月|年|小时|分钟|秒))"
    r"|(?:昨天|今天|明天|前天|后天|刚才|刚刚|上次|这次|那年|那天|今晚|昨晚|今早|明早)"
    r"|(?:楼上|楼下|群里|家里|公司|学校|宿舍|床上|工位|地铁|高铁)"
)

# 群聊里正常的短接梗：单发这些不算「没接点」，它们是在接气氛。
# 判官放行它们是有道理的——真正该拦的是「只有附和、没有任何推进」，
# 而不是「话短」。红温、蚌埠住了、那必须的、典中典都带明确的情绪指向
_SHORT_REACT = frozenset((
    "红温", "红温了", "蚌埠住了", "典中典", "那必须的", "那必须的啊", "必须的",
    "包是的", "稳了", "寄了", "飞起来了", "起飞", "泪目", "啊这", "这啥",
    "还有这事", "真有这事", "细说", "细说细说", "展开讲讲", "讲讲",
    "不是哥们", "啊？", "？", "？？", "？？？", "啊？？", "啥意思",
    "那咋了", "那就", "那确实", "合理", "没毛病", "有道理",
    "笑不活", "笑死", "乐死", "绷不住了", "难绷死了",
))

_STOP = set("的了呢啊哦吧呀嘛哈嘿哇啦捏和与或但而就也都还又再很太真好更最"
            "这那之个位只条句次遍点些种样儿着过得地得着上下来去里外前后"
            "我你他她它们咱谁什怎几多少大小多少高低长短新旧快慢早晚"
            "是与否有无没不非可要会能想看说听做去来吃喝睡玩用买")


def _norm(s: str) -> str:
    return re.sub(r"[\s，,。.！!？?～~、…\.]+", "", str(s or ""))


def _cjk_bigrams(s: str) -> set:
    """中文取二元组，英文/数字整体保留。够用来判「这句和原句说的是不是同一件事」。"""
    t = re.sub(r"[\s，,。.！!？?～~、…\.]+", "", str(s or ""))
    grams = set(re.findall(r"[0-9A-Za-z]{2,}", t))
    for i in range(len(t) - 1):
        pair = t[i:i + 2]
        if re.match(r"[\u4e00-\u9fff]{2}", pair):
            grams.add(pair)
    return grams


def _numbers(s: str) -> set:
    """句里出现的数字（连同紧邻的运算符当作一个整体）。

    「2+2等于4吧」对比「1+1等于几」：数字串不同就是新答案，不能算复读。
    """
    return set(re.findall(r"[0-9]+(?:\s*[+\-*/×÷]\s*[0-9]+)*", str(s or "")))


def _content_chars(s: str) -> int:
    """去掉停用字和标点后的实义字数。"""
    t = _norm(s)
    return sum(1 for ch in t if ch not in _STOP and not ch.isdigit())


def is_filler(text: str) -> bool:
    """整句只有语气词/附和，没有信息量。

    按逗号/分号分句逐段判：「确实，你说得对」是两句附和拼一起，
    整句匹配会漏（合成「确实你说得对」不在词表里），分句就拦得住。
    """
    s = str(text or "").strip()
    if not s:
        return False
    if _FILLER_ONLY.match(s):
        return True
    segs = [x for x in re.split(r"[，,、；;]+", s) if x.strip()]
    if len(segs) < 2:
        return False
    # 每一段都是纯附和/纯评价 → 整句就是凑的
    return all(_FILLER_ONLY.match(x.strip()) or _META_ONLY.match(x.strip())
               for x in segs)


def is_meta_only(text: str) -> bool:
    """只在评价这句话本身，或明说「不知道说啥」。

    「这个我还真说不上来」「等我想想再说」这类兜底话也归这里：
    它们不含任何具体内容，发出去只是占个气泡，被叫时该走安全兜底而不是当正文。
    """
    s = str(text or "").strip()
    if not s:
        return False
    if _META_ONLY.match(s):
        return True
    if _HEDGING.match(s):
        return True
    segs = [x for x in re.split(r"[，,、；;]+", s) if x.strip()]
    if len(segs) < 2:
        return False
    return all(_META_ONLY.match(x.strip()) or _HEDGING.match(x.strip())
               for x in segs)


def is_vague_eval(text: str) -> bool:
    """纯形容词评价，没有具体对象。

    整句是评价骨架就算（「这也太离谱了」）；挂了前缀/后缀就不算
    （「草，这也太狠了」「这也太狠了吧」）——那是在接话，不是空评价。
    """
    return bool(_VAGUE_EVAL.match(str(text or "").strip()))


def has_concrete_anchor(text: str) -> bool:
    """有没有具体接点。

    判据不是「字数够不够」，而是「这句有没有指向具体的东西」：
    具体名词/数字/英文、反问、人称指代（你/我/他 + 动作或状态）、
    时间地点、明确的情绪词。纯附和句这些全都没有。
    靠字数判会把「三点了还不睡」这种有具体指向的短句误杀。
    """
    s = str(text or "").strip()
    if not s:
        return False
    if _CONCRETE.search(s):
        return True
    if _QUESTION.search(s):
        return True
    n = _norm(s)
    if n in _SHORT_REACT or s in _SHORT_REACT:
        return True
    if _REFERENT.search(s):
        return True
    if _TIME_PLACE.search(s):
        return True
    # 带语气前缀的评价句（「草，这也太狠了」）：前缀本身说明它在接这个话头，
    # 不是凭空冒出来的。整句评价骨架已经被 is_vague_eval 拦掉了，
    # 走到这里的都是挂了前缀的，放行
    if re.match(r"^(?:草|笑死|乐|典|绷|难绷|啊|哦|不是|我靠|卧槽|好家伙|蚌埠住了|红温|6)[，,、\s]", s):
        return True
    # 实义字数兜底。门槛压到 2：前面三条形态规则（纯附和/纯评价/空手话）
    # 已经把真正空洞的句子拦完了，走到这里还带 2 个实义字的多半有指向
    # （「约啥去」「催什么」「整谁」）。门槛再高就变成掐掉正常短句，
    # 400 条回测里那 45 条「没有具体接点」有一大半是这种
    return _content_chars(s) >= 2


def echoes_trigger(text: str, trigger: str) -> bool:
    """换个说法重复原句：实义内容几乎全来自触发句，自己没添东西。

    答算术题这类「复述数字但给了新答案」不算：它带来了触发句里没有的结论。
    所以除了重合度，还要求回复没有新增任何实义内容。
    """
    a, b = _norm(text), _norm(trigger)
    if not a or not b:
        return False
    if a == b:
        return True
    ga, gb = _cjk_bigrams(a), _cjk_bigrams(b)
    if not ga or not gb:
        return False
    overlap = len(ga & gb) / len(ga)
    if overlap < 0.8:
        return False
    # 数字串不同就是新答案（「1+1等于几」→「2+2等于4吧」），不算复读
    na, nb = _numbers(a), _numbers(b)
    if na and na != nb:
        return False
    # 复述之外没有任何新东西才判复读。
    # 数字整体算一个 gram，不参与「有没有新内容」的比较
    new_grams = {g for g in (ga - gb) if not re.fullmatch(r"[0-9]+", g)}
    return len(new_grams) == 0 and _content_chars(a) <= _content_chars(b) + 2


def is_off_answer(text: str, trigger: str) -> bool:
    """明显答非所问。

    这里只保留零重叠判断，但调用方默认不用它：拿 400 条真实发言回测，
    这条规则 31 次命中全是误杀——「约吗」→「约啥去」、「VPS装Windows？」
    →「能装，就是卡成PPT」都是正常作答，只是用词跟问句不重合。
    靠用词重合判语义不可靠；真答非所问的已经由判官 v4 拦在前面了。

    保留函数是为了以后有更可靠的判据（比如带上下文）时能在同一处接上，
    不必改调用点。
    """
    t, q = str(text or "").strip(), str(trigger or "").strip()
    if not t or not q:
        return False
    if not _QUESTION.search(q):
        return False   # 不是问句就没有「答非所问」这回事
    ga, gb = _cjk_bigrams(t), _cjk_bigrams(q)
    if not ga or not gb:
        return False
    return not (ga & gb)


def check(text: str, *, trigger: str = "", recent_own=None, cfg=None) -> tuple[bool, str]:
    """质量闸主入口。返回 (是否放行, 拦截原因)。

    顺序按「最像机器的先拦」排：纯附和 > 评价句 > 泛泛评价 > 复读 > 答非所问。
    repeat_guard 放在最后：它自己带一套规则，这里只是把它接进质量闸，
    不重复实现它的判断。
    """
    s = str(text or "").strip()
    if not s:
        return True, ""   # 空内容归上游「清洗后无正文」闸管，这里不重复拦
    # 短接梗先放行：它们在 _FILLER_ONLY 的词表里也有，但带明确情绪/追问指向。
    # 顺序反过来的话「红温了」「那必须的啊」会被当成纯附和拦掉，
    # 而这正是判官放行、群里也认的正常接话
    if _norm(s) in _SHORT_REACT or s in _SHORT_REACT:
        return True, ""
    if is_filler(s):
        return False, "泛泛附和"
    if is_meta_only(s):
        return False, "没有具体接点（只在评价这句话）"
    if is_vague_eval(s):
        return False, "没有具体接点（纯形容词评价）"
    if echoes_trigger(s, trigger):
        return False, "换个说法重复原句"
    # is_off_answer 有意不接：400 条真实发言回测显示它全是误杀，见函数说明。
    # 真答非所问的由判官 v4 拦在前面，本地规则不二次猜语义
    try:
        dup, why = repeat_guard.check(s, trigger=trigger,
                                      recent=list(recent_own or []), cfg=cfg or {})
        if dup:
            return False, "复读·%s" % why
    except Exception:
        # repeat_guard 异常不能连累质量闸：按放行处理，后面该拦的闸照拦
        pass
    if not has_concrete_anchor(s):
        return False, "没有具体接点"
    return True, ""
