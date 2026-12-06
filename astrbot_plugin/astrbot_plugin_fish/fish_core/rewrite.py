# -*- coding: utf-8 -*-
"""被拦后的本地改写：把命中闸门的句子改成能发的说法，不重新调模型。

为什么需要：被 @ 或 forced 时，模型已经写完一句合理的话，却因为命中报障闸/复读闸
被整条丢掉，群里看到的是「叫它它不理」。重新生成要重调模型（出口层拿不到本轮
prompt，改动面会扩到 _compose），而且大概率撞同一道闸——报障闸命中「我这看不到」
是因为模型真想说「看不到本机配置」，换个说法还是命中。

所以只做本地改写：删掉命中片段、补上通顺的收尾，然后重新过闸。
改写结果必须通顺且语义不变；做不到就返回空串，调用方直接发安全兜底，
宁可不回也不发残句。
"""
from __future__ import annotations

import re

# 只收句末标点：改写后拿它收尾，句子才不显得被凭空截断
_END_PUNCT = "。！？!?"

# 命中片段被删掉后留下的空壳：只剩这些就是残句，必须放弃改写
_SHELL_ONLY = re.compile(r"^[\s，,。！？!?、；;：:~～…—\-|]+$")


def _looks_broken(s: str) -> bool:
    """改写结果是不是残句：空、只剩标点、或短到不像一句话。"""
    t = str(s or "").strip()
    if not t or _SHELL_ONLY.match(t):
        return True
    # 实义内容太少（去掉标点后不足 4 个字）就发出去，群里看到的是半截话
    body = re.sub(r"[\s\W_]+", "", t, flags=re.UNICODE)
    return len(body) < 4


def drop_hit(text: str, hit: str) -> str:
    """删掉命中片段，返回通顺的结果；做不到返回空串。

    报障闸命中的都是「我看不到 X」这类自曝片段。直接删会留下半句，
    所以按句读：整句都是自曝就整句删，剩下的句子照发。
    """
    s = str(text or "").strip()
    h = str(hit or "").strip()
    if not s or not h:
        return ""
    if h not in s:
        return ""

    # 按句切：命中片段所在的那一句整句丢掉，保留其他句子
    sents = [x for x in re.split(r"(?<=[。！？!?])", s) if x.strip()]
    kept = [x for x in sents if h not in x]

    if kept:
        out = "".join(kept).strip()
    else:
        # 整句都是它：把命中片段摘掉，看剩下的部分能不能独立成句
        out = s.replace(h, "", 1).strip()
        # 摘完留下的开头/结尾标点清一下
        out = re.sub(r"^[，,、；;：:\s]+", "", out)
        out = re.sub(r"[，,、；;：:\s]+$", "", out)

    if _looks_broken(out):
        return ""

    # 句末补标点：摘掉后半句后句子常以逗号收尾，像没说完
    if out and out[-1] not in _END_PUNCT:
        out += "。"
    return out


def de_echo(reply: str, trigger: str) -> str:
    """把复读闸命中的回复改成不复读的说法；做不到返回空串。

    做法：回复里把对方原句那一段摘掉。摘完必须还剩一句有实义的话，
    否则宁可兜底——「催什么，先报身高体重」通顺，
    「，先报身高体重」这种残句不发。
    """
    r = str(reply or "").strip()
    t = str(trigger or "").strip()
    if not r or not t or t not in r:
        return ""
    out = r.replace(t, "", 1).strip()
    out = re.sub(r"^[，,、；;：:\s]+", "", out)
    out = re.sub(r"[，,、；;：:\s]+$", "", out)
    # 摘掉原句后可能出现连续逗号或「，，」这种破句
    out = re.sub(r"[，,]{2,}", "，", out)
    if _looks_broken(out):
        return ""
    if out and out[-1] not in _END_PUNCT:
        out += "。"
    return out
