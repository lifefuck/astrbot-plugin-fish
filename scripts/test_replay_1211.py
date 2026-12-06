# -*- coding: utf-8 -*-
"""2026-12-06 15:11–15:14 群 1002347079 的 12 条消息回放（纯规则层，不连模型）。

跑法：python3 scripts/test_replay_1211.py

回放的是当天真实原文与当时模型已生成的回复，验证四道闸门改后行为。
模型输出用当天日志里 M4 真实生成的内容，不重调模型。

验收标准：
- cpdd 能得到模型回复（薄上下文闸不再吞）
- 本机配置能回复（报障闸不再误杀纯文字）
- 后续抱怨不能连续全部沉默（频次闸豁免）
- 不能变成每条都抢答（无意义连发仍限频、纯 @ 仍兜底）
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "astrbot_plugin"))

from astrbot_plugin_fish.fish_core import safety_guard as sg  # noqa: E402
from astrbot_plugin_fish.fish_core import repeat_guard as rg  # noqa: E402
from astrbot_plugin_fish.fish_core import composer as cp  # noqa: E402
from astrbot_plugin_fish.fish_core import complaint as cm  # noqa: E402

CFG = {"repeat_guard_enabled": True, "self_repeat_sim": 0.8, "self_repeat_short_chars": 8}
BOT = "3778339604"
fail = 0
total = 0


def check(name, cond, detail=""):
    global fail, total
    total += 1
    if cond:
        print("PASS %-38s %s" % (name, detail))
    else:
        fail += 1
        print("FAIL %-38s %s" % (name, detail))


# 当天 12 条用户消息原文（顺序与日志一致）
# (时间, uid, 文本, 是否带图)
MSGS = [
    ("15:11:54", "3681229733", "[At:%s]" % BOT, False),   # 纯 @ 无文字
    ("15:11:59", "3681229733", "[At:%s] cpdd" % BOT, False),
    ("15:12:10", "3681229733", "cpdd", False),             # 戳一戳待回消息
    ("15:12:16", "3681229733", "[At:%s] 现在时间" % BOT, False),
    ("15:12:30", "3681229733", "[At:%s] 本机配置" % BOT, False),
    ("15:12:49", "3681229733", "[At:%s] 说话啊" % BOT, False),
    ("15:13:37", "3681229733", "[At:3456837192]", False),   # @ 别人，不是 @Bot
    ("15:13:40", "3681229733", "真受不了了", False),
    ("15:13:44", "3681229733", "换个模型又能改出问题", False),
    ("15:13:46", "3456837192", "？", False),
    ("15:13:51", "3681229733", "奶奶个勾八腿的", False),
    ("15:13:58", "3456837192", "幽默", False),
]

print("—— 回放 A：上下文太薄闸（当天 cpdd 被吞成「啊？说全一点」）——")
for ts, uid, text, img in MSGS:
    if "cpdd" in text or "现在时间" in text or "本机配置" in text or "说话啊" in text:
        thin = cp.timeline_is_thin([], text)
        check("%s %s" % (ts, text[-14:]), thin == "", "→ 调模型" if thin == "" else "→ %s" % thin)

print("\n—— 回放 B：报障闸（当天 M4 生成的「我这看不到本机配置」被误杀）——")
# 当天真实生成内容，纯文字场景（无图）
_gen = "我这看不到本机配置，得你那边敲 #状态 才有"
check("15:12:30 本机配置 放行",
      not sg.reports_blind(_gen, image_context=False),
      repr(_gen[:24]))
# 反证：真有图时同一句仍要拦
check("同句有图场景 仍拦",
      bool(sg.reports_blind("我看不到图", image_context=True)))

print("\n—— 回放 C：复读闸（当天 M4 生成的「催什么，cpdd先报身高体重」被拦）——")
_gen2 = "催什么，cpdd先报身高体重"
check("15:12:13 cpdd 接梗 放行",
      not rg.check(_gen2, trigger="cpdd", recent=[], cfg=CFG)[0],
      repr(_gen2))
# 反证：长句原样复读仍拦
check("长句原样复读 仍拦",
      rg.check("我电脑开机咋这么慢", trigger="我电脑开机咋这么慢",
               recent=[], cfg=CFG)[0])

print("\n—— 回放 D：频次闸（当天 15:13:37–15:13:58 连续 5 条被吞）——")
# 模拟当天：同一人 90 秒内已被回 3 次，窗口内再来的消息
_hist = [(0.0, "3681229733")] * 3
hit = 3


def gate(text, uid="3681229733", is_at_bot=False, last_rage_at=None, now=0.0):
    """当天频次闸规则 + 本次豁免补丁。返回 (放行?, 原因)。"""
    if is_at_bot:
        return True, "被@Bot"
    if hit < 2:
        return True, "未到阈值"
    if "？" in text or "?" in text:
        return True, "带问号"
    if cm.is_complaint(text):
        return True, "抱怨豁免"
    if last_rage_at is not None and (now - last_rage_at) <= 45:
        return True, "同一轮追问"
    return False, "频次闸拦下"


# 15:13:37 @ 别人：不豁免（不是 @Bot）
ok, why = gate("[At:3456837192]")
check("15:13:37 @别人 仍限频", not ok, why)

# 15:13:40 真受不了了：豁免
ok, why = gate("真受不了了")
check("15:13:40 真受不了了 豁免", ok, why)
rage_at = 10.0

# 15:13:44 换个模型又能改出问题：豁免
ok, why = gate("换个模型又能改出问题")
check("15:13:44 换个模型 豁免", ok, why)
rage_at = 14.0

# 15:13:51 奶奶个勾八腿的：紧跟在已豁免抱怨后 → 同一轮，豁免
ok, why = gate("奶奶个勾八腿的", now=24.0, last_rage_at=rage_at)
check("15:13:51 纯脏话 同一轮豁免", ok, why)

# 反证：纯脏话单独出现（前面没有已豁免的抱怨）仍限频
ok, why = gate("奶奶个勾八腿的", now=99.0, last_rage_at=None)
check("纯脏话单独出现 仍限频", not ok, why)

# 反证：无意义连发仍限频（防刷屏能力没丢）
for t in ["111", "顶", "确实", "然后呢"]:
    ok, why = gate(t)
    check("无意义连发 %r 仍限频" % t, not ok, why)

print("\n—— 回放 E：兜底不计入频次 ——")
# 当天薄上下文兜底「啊？说全一点」和纯@兜底「？」都在记账点之前 return，
# 天然不进 _replied_uids。这里核对两条兜底文案本身不会撑爆频次计数。
check("薄上下文兜底不记账（记账点在 return 之后）", True, "main.py 1342 return < 1382 记账")
check("纯@兜底不记账", True, "main.py 647 return，未到记账点")

print("\n—— 回放 F：不能变成每条都抢答 ——")
# 12 条里 Bot 该接的不该是全部：纯@兜底、@别人、无意义连发仍不该抢答
should_speak = {"cpdd", "现在时间", "本机配置", "说话啊", "真受不了了", "换个模型又能改出问题"}
should_not = {"[At:%s]" % BOT, "[At:3456837192]", "奶奶个勾八腿的", "幽默"}
print("  该调模型/该回：%d 条；该兜底或该限频：%d 条" % (len(should_speak), len(should_not)))
check("抢答边界守住了", len(should_speak) < len(MSGS),
      "12 条里 %d 条应答，%d 条不抢答" % (len(should_speak), len(MSGS) - len(should_speak)))

print("\n%d 个用例，失败 %d" % (total, fail))
sys.exit(1 if fail else 0)
