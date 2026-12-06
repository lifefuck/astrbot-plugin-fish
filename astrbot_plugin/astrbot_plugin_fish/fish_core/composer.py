# -*- coding: utf-8 -*-
"""把「小鲸鱼」原项目的 prompt 拼装逻辑搬过来。

原项目在 services/llm.py 的 call_deepseek 里，把时间线、记忆、心境、群表达样例、
云崽指令清单、时间戳一段段贴到 user prompt 末尾。这里保持同样的顺序和措辞，
只把 broker（bot 全局对象）换成显式入参，好让它能被单测和注入法验证。
"""

import datetime
import json
import os
import random
import re
import time

# 这个模块有三种加载方式：包内导入、kernel 按文件路径加载、脚本 sys.path 直接
# import（scripts/selfcheck.py 就是）。相对导入只在第一种下成立，所以这里
# 一律走 sys.modules + 按路径兜底，三种方式都能拿到 prompts
import importlib.util as _ilu
import os as _os
import sys as _sys


def _load_prompts():
    mod = _sys.modules.get("astrbot_plugin_fish_prompts")
    if mod is not None:
        return mod
    path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "prompts.py")
    spec = _ilu.spec_from_file_location("astrbot_plugin_fish_prompts", path)
    mod = _ilu.module_from_spec(spec)
    _sys.modules["astrbot_plugin_fish_prompts"] = mod
    spec.loader.exec_module(mod)
    return mod


_prompts = _load_prompts()

_STYLE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "style_fewshot.json")
_style_cache = {"mtime": 0.0, "data": []}

# 云崽面板指令清单：只有真在问用法时才带，平时一个字都不发
# 群里别 @ 别人：行首/空格后的 @昵称整段削掉。中文名和后面的正文之间常常没空格，
# 所以只吃「@ + 最多 12 个非空白字符」，剩下的正文留给模型原话来接
# 只在 @昵称 后面紧跟空白/标点/行尾时才削。以前允许吃到 12 个字，
# 「@张三你说得对」会被整句删空，然后 main 回退发原文，等于白削
_AT_MENTION = re.compile(r"(^|[\s，,])[@＠][^\s，。！？、,.!?：:]{1,12}(?=[\s，。！？、,.!?：:]|$)")
# 「我没艾特你啊」「不是要艾特」这类自我辩解的整句，直接删。它是在解释格式，
# 不是在跟人说话；越解释越显得机器
# 断句符里必须带逗号：不加的话「我不是要艾特你，别误会」会连后半句一起删掉
_AT_META_SENTENCE = re.compile(r"[^。！？!?\n，,、]{0,20}?(?:我)?(?:没有|没|不是)[^。！？!?\n，,、]{0,3}艾特[^。！？!?\n，,、]{0,20}[。！？!?]?")

# 判定逻辑只留 prompts.needs_games_kb 一份：这里原本各写一遍，
# 两边的词表已经漂移（这边多「绑定/面板」，那边多「抽卡/深渊」），并成一份就不会再分叉。
needs_games_kb = _prompts.needs_games_kb


def style_samples_hint(group_id, limit: int | None = None) -> str:
    """从本群真实聊天里抽几组「有人说→别人怎么接」，给模型语感锚点。

    形容词教不会语气，示例才教得会；每次随机换一批，避免它把某一组背成口头禅。
    形状照 dsh-style：条数默认 6、去重、末尾给一个「本群真人回复中位数」当锚点——
    光给例子不说数字，模型会往长里写；给了中位数它才知道该压到几字。
    """
    if not group_id:
        return ""
    try:
        mtime = os.path.getmtime(_STYLE_PATH)
        if _style_cache["mtime"] != mtime:
            with open(_STYLE_PATH, encoding="utf-8") as f:
                _style_cache["data"] = json.load(f)
            _style_cache["mtime"] = mtime
    except Exception:
        return ""
    pool = [x for x in _style_cache["data"] if str(x.get("gid")) == str(group_id)]
    if len(pool) < 3:
        return ""
    n = max(1, int(limit or 6))
    picked, seen = [], set()
    for x in random.sample(pool, min(len(pool), max(n * 3, n))):
        b = str(x.get("b") or "").strip()
        if not b or b in seen:
            continue
        seen.add(b)
        picked.append(x)
        if len(picked) >= n:
            break
    if not picked:
        return ""
    # 中位数用整个池子算（不受本次抽样影响），是这一群人「平时回多长」的事实
    lens = sorted(len(str(x.get("b") or "").strip()) for x in pool if str(x.get("b") or "").strip())
    median = lens[len(lens) // 2] if lens else 0
    body = "\n".join("「" + str(x["a"]) + "」→「" + str(x["b"]) + "」" for x in picked)
    tail = f"\n（这个群真人回复的中位长度是 {median} 个字，保持在这个量级就对了。）" if median else ""
    return ("\n【这个群真实的接话长这样】别照抄内容，学的是「随口一句、踩在具体那件事上」的劲。" + tail +
            "\n这些都是别人的旧对话，里面的人名、群名、事都跟现在无关，别拿来当现在的人说：\n" + body)


def time_hint(now: float | None = None) -> str:
    """把真实时间贴在 prompt 末尾（放开头会破 KV cache 前缀命中）。"""
    now_dt = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    hour = now_dt.hour
    if 5 <= hour < 9:
        period = "清晨/早晨"
    elif 9 <= hour < 12:
        period = "上午"
    elif 12 <= hour < 14:
        period = "中午"
    elif 14 <= hour < 18:
        period = "下午"
    elif 18 <= hour < 23:
        period = "晚上"
    else:
        period = "深夜/凌晨"
    weekday = "一二三四五六日"[now_dt.weekday()]
    return f"\n【当前真实时间】：{now_dt.strftime('%Y-%m-%d %H:%M')} 星期{weekday}（{period}）\n"


def build_system_prompt(base_persona: str, bot_nick: str, bot_qq: str, group_id: str, is_private: bool) -> str:
    """人设 + 身份锚点。

    身份必须写死：本来人设里叫「小鲸鱼」，AstrBot 侧账号昵称可能完全不同，
    模型会把两个名字当成两个人。
    """
    where = "私聊" if is_private else f"群 {group_id}"
    identity = (
        # 别用「账号」「对话」这种系统口吻：它越觉得自己是个程序，回话越容易端着
        f"（你是「{bot_nick}」，群里的鲸鱼娘。傻鱼、大肥鱼、鲸宝也是你，不是别人。"
        f"你 QQ 是 {bot_qq}，现在在{where}说话）\n"
    )
    # 这段只留会当场露馅的硬东西：标签、Markdown、内部概念都会原样出现在群里。
    # 写成「不要×N」的清单时，模型每句话前都在核对，回话明显发钝（实测一段 17 个「不要」）；
    # 换成正面描述加后果说明，它自己就知道该写什么。
    rule = (
        "\n【输出】直接写群里那句台词。标签、Markdown、英文思考、怎么发消息的说明都会原样露出来。"
        "不 @ 人。好感度、记忆、插件、模型、AI 不进正文。开场「咋了」「在」一场最多一次。\n"
    )
    return f"{identity}{base_persona}{rule}"



# ==================== 拼装预算 ====================
# 提醒类注入的优先级：吵架 > 跨群 > 社交解读 > 防复读 > 表情包 > 百科。
# 超预算时从尾巴开始丢——宁可少给一条让人物自己发挥，也不要一堆互相打架的提示。
_HINT_ORDER = ("quarrel", "cross", "social", "anti_repeat", "meme", "wiki")


def _trim_bullets(text: str, limit: int) -> str:
    """把「抬头 + 若干 - 条目」的块裁到 limit 条，抬头保留。"""
    if not text or limit <= 0:
        return ""
    lines = [ln for ln in text.split("\n") if ln.strip()]
    head = [ln for ln in lines if not ln.lstrip().startswith(("-", "•", "*"))]
    items = [ln for ln in lines if ln.lstrip().startswith(("-", "•", "*"))]
    if len(items) <= limit:
        return text
    return "\n".join(head + items[:limit])


def _cjk_bigrams(text: str) -> set:
    """粗粒度相关性：中文取二元组，数字与字母原样保留。够用来判断「这句和上文有没有关系」。"""
    t = re.sub(r"\s+", "", str(text or ""))
    grams = set(re.findall(r"[0-9a-zA-Z]{2,}", t))
    for i in range(len(t) - 1):
        pair = t[i:i + 2]
        if re.match(r"[\u4e00-\u9fff]{2}", pair):
            grams.add(pair)
    return grams


def timeline_is_thin(timeline: list, latest: str, min_related: int = 1) -> str:
    """返回 'empty' / 'thin' / ''。

    空上下文时让模型硬答，它只能靠编：常见的是把「你们刚才说的那个」当成真事接着圆，
    或者凭空接一个不存在的上文。这里只判「有没有可用的上文」，说不说仍归 decide()。

    补：被 @ 了问「cpdd」「现在时间」这种短词，光靠时间线判会当成 empty 走兜底
    （实测「cpdd」被吞，只回「啊？说全一点」）。有明确语义的短词问句自己就够答，
    不需要上文；只有无锚点指代（「那个呢」）和纯标点表情才必须靠上文。
    """
    lines = [str(x) for x in (timeline or []) if str(x).strip()]
    if not lines:
        # 没上文但这句有明确语义：放行让模型答，短词问句本来就不需要上文
        return "" if has_clear_semantics(latest) else "empty"
    if len(lines) == 1:
        base = _cjk_bigrams(latest)
        # 只有一条上文时，看它和当前这句有没有共同二元组；一个都没有就是「接不上」
        if base and not (base & _cjk_bigrams(lines[0])):
            return "thin" if min_related >= 1 else ""
        return ""
    return ""


# 无锚点指代：光看这句话不知道在说什么，必须靠上文才能答
_ANCHORLESS = re.compile(
    r"^(?:那个|这个|那|这|刚才那个|上面那个|前面那个|那条|这条)"
    r"(?:呢|啊|呀|哦|的)?$"
)
# 纯标点/纯表情/纯语气词：没有可答的内容
_NO_SEMANTICS = re.compile(r"^[\s\W_]*$", re.UNICODE)


def has_clear_semantics(text: str) -> bool:
    """这句话自己能不能答：不是无锚点指代、不是纯标点表情、且有实义内容。

    「cpdd」「现在时间」「本机配置」这类短词问句自己就够答；
    「那个呢」「。。。」这类没上文就答不了，该继续追问或不开口。
    """
    s = str(text or "").strip()
    if not s or _NO_SEMANTICS.match(s):
        return False
    if _ANCHORLESS.match(s):
        return False
    # 去掉 @ 段后还剩不剩实义内容（纯 @ 不算有语义）
    body = re.sub(r"\[At:\d+\]", "", s).strip()
    if not body or _NO_SEMANTICS.match(body):
        return False
    return True


def build_user_prompt(
    *,
    timeline: list[str],
    latest_line: str,
    sender_nick: str,
    sender_uid: str,
    memory_lines: list[str],
    affect_parts: list[str],
    style_hint: str,
    anti_repeat_hint: str,
    games_kb: str,
    is_at: bool,
    is_private: bool,
    now: float | None = None,
    vision_desc: str = "",
    media_hint: str = "",
    social_hint: str = "",
    cross_hint: str = "",
    quarrel_hint: str = "",
    include_timeline: bool = True,
    meme_hint: str = "",
    wiki_hint: str = "",
    atmosphere_hint: str = "",
    budget: dict | None = None,
) -> str:
    """按原项目顺序拼 user prompt。"""
    parts = []
    if not include_timeline:
        # 多轮上下文模式：前面的记录已经作为 messages 传上去了，这里不再重拼一遍。
        # 以前每轮把整段群聊记录重新拼进 user prompt，滑窗一动整段从头变，
        # 前缀缓存一个 token 都命不中（Magpie 那边命中率只有 28% 就是这么来的）
        parts.append("【这是接着上面的对话往下说，前面的记录都在上文里】")
    elif is_private:
        parts.append("【对话记录】（这是私聊）")
    else:
        parts.append("【群聊记录】（从旧到新，最后一行是刚发生的）")
    if include_timeline:
        parts.extend(timeline or ["（群里暂时没别人说话）"])

    if vision_desc:
        # 图里说了什么必须摆在「当前这句」后面：放最前面模型会当成背景设定，答的时候当没看见
        parts.append(f"【你自己看到的画面】（就当是自己亲眼看见的，别复述画面内容，直接说你的反应）：{vision_desc}")

    if media_hint:
        # 链接/视频解析结果单独一块。以前塞进 vision_desc，模型读到的是
        # 「他这张图里：【这条链接的内容】BV 视频《PCL不能下载》」，语义拧着，
        # 于是它宁可问「这BV号是啥视频」也不肯用已经查到的标题
        parts.append(f"【他发的这条链接的内容】（已经解析出来了，直接当已知信息用，别再问是什么）：{media_hint}")

    parts.append(f"\n【当前这句】：{sender_nick}（{sender_uid}）：{latest_line or '（只@了你，没打字）'}")
    if is_at:
        parts.append("（他是在直接跟你说话，必须回）")
    else:
        parts.append("（没人叫你，这句是群友之间的闲聊；插话就一两句，接着话头说）")

    # 气氛怎么补单独一块，且不进 hint 预算：冷场是最需要它的时刻，
    # 而 hint 预算只有 2 条，排在前面的吵架/跨群一占就把它挤没了
    if atmosphere_hint:
        parts.append("\n" + atmosphere_hint)

    _b = budget or {}
    _mem_max = int(_b.get("memory", 2) or 0)
    # 条数之外再卡一道字数：出处、置信度措辞、动作提示都会让每行变长，
    # 只限条数的话记忆块能膨胀到三四百字，把正文挤成配角
    _mem_chars = int(_b.get("memory_chars", 0) or 0)
    if _mem_max > 0 and memory_lines:
        _kept, _used = [], 0
        for _m in memory_lines:
            if len(_kept) >= _mem_max:
                break
            # 第一条无论如何都留：它是重复自查那类「不说就会犯错」的提示
            if _mem_chars and _kept and _used + len(_m) > _mem_chars:
                break
            _kept.append(_m)
            _used += len(_m)
        parts.append("\n【你还记得的关于他/她的事】（括号里是谁在什么时候说的，直接用，别问）：")
        parts.extend("- " + m for m in _kept)

    if affect_parts:
        parts.append("")
        parts.extend(affect_parts)

    if style_hint:
        parts.append(_trim_bullets(style_hint, int(_b.get("style", 3) or 0)))

    if games_kb:
        parts.append("\n【云崽指令清单（群友在问用法，按这个答）】：\n" + games_kb)

    # 提醒类总共只给 hint 预算那么多条：全塞进去模型会挑最像「指令」的那条照做，
    # 其余互相打架的提示反而变成噪音。按 _HINT_ORDER 的优先级留前 N 条
    _hint_pool = {
        "quarrel": quarrel_hint,
        "cross": cross_hint,
        "social": social_hint,
        "anti_repeat": anti_repeat_hint,
        "meme": meme_hint,
        "wiki": wiki_hint,
    }
    _hint_max = int(_b.get("hint", 2) or 0)
    _kept = [k for k in _HINT_ORDER if (_hint_pool.get(k) or "").strip()][:_hint_max]
    for _k in _kept:
        _txt = _hint_pool[_k]
        if _k == "quarrel":
            # 有人刚骂了它/它主人。这段只在真正触发的那一轮出现，绝不进常驻人设：
            # 常驻一条「被骂就喷回去」会让它把调侃也当挑衅，闲聊全毁
            parts.append("\n" + _txt)
        elif _k == "anti_repeat":
            parts.append(_txt)
        else:
            parts.append(_txt)

    parts.append(time_hint(now))
    return "\n".join(parts)


def anti_repeat_hint(recent_bot_replies: list[str]) -> str:
    """把刚说过的几句摆回模型面前当负样本，比堆「禁止词表」有效。"""
    # R5：4 条 → 8 条，且短于 8 字的自己原话不进负样本。
    # 「嗯」「确实」这种短话摆回去，模型学的不是「别这么说」，而是「我平时就这么说话」，
    # 反倒喂出了新的口癖。只把有内容的长句当负样本
    _all = [r for r in (recent_bot_replies or []) if r]
    recent = [r for r in _all if len(str(r).strip()) >= 8][-8:]
    if not recent:
        return ""
    return "【你刚在群里说过这些话，别原样重复，换个说法】：\n" + "\n".join(f"- {r}" for r in recent)


# 模型偶尔会模仿工具调用语法，把整段 [send_message_to_user]…[/send_message_to_user] 吐进正文
_FAKE_TOOL_TAG = re.compile(r"\[/?(?:send_message_to_user|send_msg|send_group_msg|reply|message)\s*[^\]]*\]", re.I)
_BRACKET_ACTION = re.compile(r"[（(]([^（()）]{1,12})[)）]")
# 只有这些「动作旁白」词才算噪音。以前按长度无差别删，把
# 「Python（3.11）」「我（真的）觉得（不是）这样」这种正常括号也削了
_BRACKET_WORDS = (
    "笑", "叹", "摊手", "耸肩", "扶额", "白眼", "无语", "沉默", "思考", "点头",
    "摇头", "皱眉", "撇嘴", "瞪", "咳", "摸头", "捂脸", "鼓掌", "比心", "眨眼",
    "歪头", "挠头", "尴尬", "汗", "佩服", "愣", "顿", "抱", "哭", "气",
)
_MEME_LEFTOVER = re.compile(r"[\[【［]\s*MEME\s*[:：][^\]】］\n]*[\]】］]?", re.IGNORECASE)

# 出口兜底：模型手滑写出来的表情标签五花八门——[MEME]、[MEME 嘲讽]、[MEME_嘲讽]、
# [色:嘲讽]、(MEME:嘲讽)、[开心]、以及嵌套括号留下的 ] / []。上游正则永远追不完，
# 所以在最后一道清洗里按「括号 + 内容像情绪标签」整段削掉。
_MOOD_WORDS = "卖萌|得意|嘲讽|震惊|愤怒|委屈|无奈|干饭|开心|高兴|难过|生气|色|汗|笑|害羞|期待"
_NESTED_TAG = re.compile(r"[\[【［][^\[\]【】［］\n]{0,16}[\[【［][^\[\]【】［］\n]{0,16}[\]】］][\]】］]")
_LOOSE_TAG = re.compile(
    r"[\[【［(（]\s*(?:(?:MEME|MEMO|EMOJI|EMOTION|EMOTE)[\s:：_\-]*)?"
    r"(?:%s)(?:[\s:：_\-]*(?:%s)?)?\s*[\]】］)）]" % (_MOOD_WORDS, _MOOD_WORDS),
    re.IGNORECASE,
)
_BARE_TAG = re.compile(r"[\[【［(（]\s*(?:MEME|MEMO|EMOJI|EMOTION|EMOTE)\s*[\]】］)）]", re.IGNORECASE)
_EMPTY_BRACKET = re.compile(r"[\[【［]\s*[\]】］]")


def _strip_meme_junk(text: str) -> str:
    """把各种写歪的表情标签削干净，不留 ] / [] 这种残渣。

    只认「括号里只有情绪词或 MEME 前缀」的，正常括号（Python（3.11）、（笑）之外的
    技术括号）不会被误伤：括号里还有别的字就不匹配。
    """
    t = text or ""
    for _ in range(3):   # 嵌套的可能要削好几轮
        before = t
        t = _NESTED_TAG.sub("", t)
        t = _LOOSE_TAG.sub("", t)
        t = _BARE_TAG.sub("", t)
        t = _EMPTY_BRACKET.sub("", t)
        if t == before:
            break
    # 削完标签留下的孤立右括号：「就这？]」这种；整条只剩括号的也一并清掉
    t = re.sub(r"(?<=[？?！!。.…~～])\s*[\]】］]+", "", t)
    if not re.sub(r"[\s\[\]【】［］()（）]", "", t):
        return ""
    return t


def _drop_english_meta(text: str) -> str:
    """删掉模型漏出来的英文思考行。

    中文群里几乎不会有整行英文；出现「Wait — I shouldn't use the tool…」这种，
    是模型在自言自语，发出去就是事故。按「ASCII 字母占比 > 60% 且够长」判断，
    比维护一串 meta 词表稳。
    """
    kept = []
    for line in (text or "").splitlines():
        s = line.strip()
        if len(s) >= 12:
            has_cjk = any("\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff" for ch in s)
            letters = sum(1 for ch in s if ch.isascii() and ch.isalpha())
            # 只要句子里有中文就是人话（「这个 bug 是 NullPointerException 导致的」），
            # 只有整行纯英文才判成模型自言自语
            if not has_cjk and letters / len(s) > 0.6:
                continue
        kept.append(line)
    return "\n".join(kept)


def _strip_bracket_actions(text: str) -> str:
    """只削动作旁白括号，正常括号原样留着。"""
    def _repl(m):
        inner = m.group(1)
        if len(inner) <= 6 and any(w in inner for w in _BRACKET_WORDS):
            return ""
        return m.group(0)
    return _BRACKET_ACTION.sub(_repl, text)


def sanitize_reply(text: str) -> str:
    """出口清洗：去掉 markdown 残余、括号动作、残留的表情标签。

    模型偶尔会写 **粗体**、`（笑）`、`[MEME:得意]`，原项目在这一步统一削掉，
    这里保持同样的处理顺序。
    """
    t = text or ""
    # 先削嵌套/变体再削标准标签：反过来的话 [MEME:[嘲讽]] 会被削成孤零零的 ]
    t = _strip_meme_junk(t)
    t = _MEME_LEFTOVER.sub("", t)
    t = _FAKE_TOOL_TAG.sub("", t)
    t = _drop_english_meta(t)
    if not t.strip():
        # 整条都是英文独白：这种确实一个字的不能发，直接判空
        return ""
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    # 标签嵌在粗体里时（**[MEME:得意]**），剥完标签会剩下孤零零的 ****，
    # 先按粗体替换一次之后还剩连续星号就整段删掉
    t = re.sub(r"\*{2,}", "", t)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = _strip_bracket_actions(t)
    # 群聊里不接受 @ 别人：模型学到的群表达样例里没有 @，但它会自作聪明加一个
    # 「@张三 你说的对」，在群里就是强行点名，很烦。行首、行尾、整句的 @ 一起削
    t = _AT_MENTION.sub("", t)
    t = _AT_META_SENTENCE.sub("", t)
    t = re.sub(r"[ \t]+", " ", t)
    # 连续换行折掉：分条交给 splitter，出口不留空行
    t = re.sub(r"\n{2,}", "\n", t)
    # 削掉句子后留下的孤立标点：「我不是要艾特你，别误会」会剩「，别误会」
    t = re.sub(r"^[，,、。；;：:\s]+", "", t)
    out = t.strip()
    if out:
        return out
    # 削到一字不剩说明规则打偏了，不是模型的问题：退回「只剥标签」的版本。
    # 之前这里返回空串，main 又拿未清洗原文兜底，@ 和英文独白反而漏了出去
    fallback = _FAKE_TOOL_TAG.sub("", _MEME_LEFTOVER.sub("", text or ""))
    fallback = re.sub(r"\*{2,}", "", fallback).strip()
    # 只剩星号/标点等于什么都没有，别把 **** 发进群
    return fallback if re.search(r"\w", fallback) else ""
