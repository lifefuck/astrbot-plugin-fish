# -*- coding: utf-8 -*-
"""按触发类型给主模型选档位（low / medium），不改全局默认 provider。

为什么走 event.set_extra("selected_provider")：
AstrBot 选对话模型时优先读这个 extra（见
astrbot/core/astr_agent_runtime/main_agent/providers.py 的 select_chat_provider），
读不到才回落到会话/全局默认。所以它是框架原生的「本条消息换模型」入口：
- 不碰 cmd_config.json 里的全局 provider_id 和 fallback_provider_ids，
  其它插件、ab! 指令、默认人格一律还是原来的模型；
- 不用 monkey-patch，没有共享状态，不存在并发竞态；
- 每条事件各带各的 extra，互不干扰。

档位规则（任务单）：
- 判官主动放行的发言（prio ≤ 1）→ medium：边界场景多，需要它自己想清楚再开口
- @ / 引用 / 唤醒 / 戳一戳 / 简单问答（prio ≥ 2）→ low：被人叫了必须应声，快比深重要
- 私聊默认 low，复杂问题才 medium
"""

from __future__ import annotations

# provider id（对应 data/cmd_config.json 里 provider 数组的 id）
PROVIDER_LOW = "minimax-m4-low"
PROVIDER_MEDIUM = "minimax-m4-medium"
EFFORT_LOW = "low"
EFFORT_MEDIUM = "medium"

# prio 语义见 fish_core/speak_decision.py：
#   3 = 被 @ / 引用 / 唤醒 / 被骂到头上    2 = 追问窗口
#   1 = 主动插话                        0 = 没人叫，空气里的一句
PRIO_CALLED_MIN = 2

# 私聊里值得上 medium 的信号：长问题 / 要方案 / 要解释。
# 只看长度和疑问词，不做语义判断——语义判断得调模型，那就本末倒置了
_COMPLEX_HINT = ("为什么", "怎么", "如何", "解释", "区别", "原理", "方案", "建议",
                 "分析", "对比", "推荐", "教程", "报错", "报错信息", "帮我写",
                 "写一个", "总结", "为什么", "能不能", "是不是")
_COMPLEX_MIN_LEN = 40


def is_private(gid: str) -> bool:
    """fish 的私聊状态键是 private:uid。"""
    return str(gid or "").startswith("private")


def private_is_complex(text: str) -> bool:
    """私聊这句算不算复杂问题：够长，或带明确的求解/解释类词。"""
    s = str(text or "").strip()
    if len(s) >= _COMPLEX_MIN_LEN:
        return True
    return any(h in s for h in _COMPLEX_HINT)


def pick_tier(*, prio: int, gid: str = "", text: str = "") -> str:
    """返回 "low" 或 "medium"。

    prio 缺失（None / 非法值）按 low 处理：拿不准就别烧 medium。
    """
    try:
        p = int(prio)
    except (TypeError, ValueError):
        p = PRIO_CALLED_MIN
    if is_private(gid):
        return EFFORT_MEDIUM if private_is_complex(text) else EFFORT_LOW
    if p >= PRIO_CALLED_MIN:
        return EFFORT_LOW
    return EFFORT_MEDIUM


def pick_provider(*, prio: int, gid: str = "", text: str = "") -> str:
    """按档位返回 provider id。"""
    return PROVIDER_MEDIUM if pick_tier(prio=prio, gid=gid, text=text) == EFFORT_MEDIUM \
        else PROVIDER_LOW


def describe_trigger(*, prio: int, gid: str = "", text: str = "") -> str:
    """给日志用的触发类型描述。"""
    try:
        p = int(prio)
    except (TypeError, ValueError):
        p = PRIO_CALLED_MIN
    if is_private(gid):
        return "私聊·复杂" if private_is_complex(text) else "私聊"
    if p >= 3:
        return "被叫"
    if p == 2:
        return "追问窗口"
    return "主动插话"


def route(event, *, prio: int, gid: str = "", text: str = "") -> tuple[str, str, str]:
    """把选中的 provider 挂到事件上，返回 (provider_id, effort, 触发类型)。

    调用方必须在 request_llm 之前调它。挂不上去（框架没这个 extra）时返回
    空 provider，调用方照常走全局默认——路由失败不该让这轮发不出话。
    """
    tier = pick_tier(prio=prio, gid=gid, text=text)
    pid = PROVIDER_MEDIUM if tier == EFFORT_MEDIUM else PROVIDER_LOW
    trig = describe_trigger(prio=prio, gid=gid, text=text)
    try:
        event.set_extra("selected_provider", pid)
    except Exception:
        return "", tier, trig
    return pid, tier, trig
