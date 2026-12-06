# -*- coding: utf-8 -*-
"""复读闸：发出去之前查两遍，重复的句子直接丢掉。

为什么单独一个模块：这两条规则要在「出口」拦（模型已经写完、还没拆条），
而且判定必须可离线单测——线上出现过「来了」回「来了」、「喏」回「喏」，
以及同一句套话一天用两遍，都发生在措辞层，只能在出口按字面拦。

两条规则：
1. 复读对方：回复和触发消息几乎一样（短消息尤其明显）→ 不说。
   真人不会把别人刚说的话原样还回去，除非是在学嘴，那不是群聊。
2. 复读自己：和 24 小时内自己说过的话意思接近（字符 2-gram 相似度）→ 不说。
   短句（≤8 字）一律按套话处理：用过一次就停，直到群里有了新的事。
"""
from __future__ import annotations

import re

_PUNCT = re.compile(r"[\s，。！？、；：,.!?;:\"'“”‘’()（）\[\]【】~～…—\-·]+")


def norm(text: str) -> str:
    """归一化：去标点空白、转小写。表情/图片占位符保留，它们本身是内容。"""
    return _PUNCT.sub("", str(text or "")).lower()


def _grams(s: str) -> set:
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def similar(a: str, b: str) -> float:
    """字符 2-gram 的 Jaccard。中文里 0.8 以上基本就是同一句话换个语气词。"""
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


# R9 出口硬闸：只由语气词/单字构成的回复一律不发。
# 群里最刺眼的就是这种：有人发了张图，它回一个「嗯」。单字没有信息量，
# 而且它恰恰是「模型没话说又不肯闭嘴」的表现，属于必须挡在出口的
# 只收纯语气词，不收「确实」「然后呢」这类有实义的短回答——
# 那些短回答由下面「套话用过一次就停」管，塞进这里会把正常应答一起杀掉
_FILLER = {
    "嗯", "哦", "噢", "喔", "啊", "额", "呃", "唉", "呀", "哈", "嘿", "诶", "欸", "咦",
    "哎", "唔", "嗷", "草", "靠", "行", "好", "成", "对", "是", "在",
    "嗯嗯", "哦哦", "哈哈", "呵呵", "嘿嘿", "好的", "好滴", "好嘞", "行吧", "哈哈哈",
}


def only_filler(reply: str) -> bool:
    """整条只有语气词/单个字 —— R9 第二条硬闸。"""
    r = norm(reply)
    if not r:
        return False
    if len(r) <= 1:
        return True
    return r in _FILLER


def check(reply: str, *, trigger: str = "", recent=(), cfg: dict | None = None) -> tuple:
    """返回 (要不要拦, 原因)。原因直接进日志，方便事后复查。"""
    cfg = cfg or {}
    if not cfg.get("repeat_guard_enabled", True):
        return False, ""
    r = norm(reply)
    if not r:
        return False, ""

    # —— 0. R9 出口硬闸（不看配置，两个都硬拦）——
    # 0a. 只有语气词/单字
    if only_filler(reply):
        return True, "只有语气词（%s）" % str(reply)[:8]
    t = norm(trigger)
    # 0b. 把对方整句话还回去（回复包含触发原文）。
    # 早前门槛是「原文 ≥4 字且出现在回复里」，把「cpdd」这种 4 字黑话接梗也判成回声
    # （实测拦掉「催什么，cpdd先报身高体重」）。接梗时提一句对方原词是正常群聊，
    # 真复读是把长句原样搬回来：要求原文至少 8 字，且原文占回复的主要部分。
    if t and len(t) >= 8 and t in r and len(t) >= len(r) * 0.5:
        return True, "回声（回复包含对方原句）"
    # —— 1. 复读对方 ——
    # 整句相同：不管多长都是复读（「来了」回「来了」就是这么来的）
    if t and r == t:
        return True, "复读对方（原句）"
    # 短回复被对方那句话原样包着：「喏」→「喏」这种一字/两字回声
    if t and len(r) <= 6 and r in t:
        return True, "复读对方（短句回声）"

    # —— 2. 复读自己 ——
    sim_thr = float(cfg.get("self_repeat_sim", 0.8) or 0.8)
    short_cap = int(cfg.get("self_repeat_short_chars", 8) or 8)
    for item in recent or ():
        o = norm(item)
        if not o:
            continue
        if o == r:
            return True, "重复自己（原句）"
        # 短句按套话算：同样的「然后呢」「确实」一天说两次就是复读机
        if len(r) <= short_cap and (r in o or o in r):
            return True, "套话用过（%s）" % str(item)[:12]
        if len(r) >= 8 and similar(r, o) >= sim_thr:
            return True, "重复自己（近似 %.2f）" % similar(r, o)
    return False, ""
