# -*- coding: utf-8 -*-
"""开口判定的行为测试。不连网络、不读线上配置，纯合成信号。

跑法：python3 scripts/test_speak_decision.py
任何一个用例不通过就以非 0 退出，方便上灰度前当门禁。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "astrbot_plugin"))

from astrbot_plugin_fish.fish_core import speak_decision as sd  # noqa: E402

CFG = {"density_guard": True, "density_window_sec": 120, "density_limit": 2,
       "cooldown_sec": 5, "follow_min_gap_sec": 8, "cold_shoulder_strikes": 2,
       "judge_inline": True,
       # P1/P2/P4 本轮新增的三个闸，用例里显式打开
       "speak_default_silent": True, "one_shot_enabled": True,
       "interject_cooldown_sec": 90, "interject_hourly_cap": 6}

CASES = []


def case(name, expect_speak, expect_reason_has="", **kw):
    CASES.append((name, expect_speak, expect_reason_has, kw))


# 1 普通空气消息：没人叫、没有准入理由 -> P1 直接闭嘴（以前会走到质量分那一关）
case("空气消息不接", False, "默认不说")
# 2 @ 了机器人：必须应声
case("被@必回", True, "被@", is_at=True, text="在吗")
# 3 @ 但刚回过，冷却没到：仍然要等 —— 优先级不能跳过硬闸
case("被@仍受冷却", False, "冷却", is_at=True, text="在吗", now=100.0, last_bot_reply_ts=97.0)
# 4 被骂但没指向证据：不算被骂，退回普通
case("骂人无指向不算被骂", False, "默认不说", abused=True, abuse_evidence="", text="这破软件")
# 5 被骂且带指向：要接，但冷却照样算
case("被骂带指向但冷却未到", False, "冷却", abused=True, abuse_evidence="@我了还骂", text="你个傻子",
     now=100.0, last_bot_reply_ts=98.0)
# 6 主动插话撞密度闸（准入理由：小圈子，否则先被 P1 拦下，测不到密度闸）
case("密度闸拦主动插话", False, "已主动说", text="这个我懂", is_link=True,
     ambient_admit=sd.ADMIT_CIRCLE, now=200.0, interject_times=(190.0, 195.0))
# 7 追问窗口不受密度闸限制
case("追问窗口豁免密度", True, "追问", is_follow=True, text="然后呢",
     now=200.0, interject_times=(190.0, 195.0))
# 8 冷场退避：主动插话被压住
case("冷场退避", False, "冷场", text="哈哈哈", is_link=True,
     ambient_admit=sd.ADMIT_CIRCLE, now=100.0, silent_until=400.0)
# 9 说的是别人：不抢话
case("说的是别人", False, "默认不说", text="@张三 你昨天那个", at_targets=("999",),
     target_uid="999", uid="111", address_evidence="@张三")
# 10 判官坏了：默认不接（不是放行）
case("判官坏了默认不接", False, "判官不可用", is_follow=True, text="继续",
     judge_broken=True)
# 11 判官低分但被 @：仍然要应声
case("判官低分仍应声", True, "被@", is_at=True, text="在吗", judge_score=0.1, judge_threshold=0.5)
# 12 判官低分 + 追问：不接
case("判官低分不插话", False, "判官", is_follow=True, text="哦", judge_score=0.2, judge_threshold=0.5)
# 13 默认路径走 inline [PASS]（问全群的问题算准入）
case("默认路径inline_PASS", True, "", text="有人知道今天几度吗", is_link=True,
     ambient_admit=sd.ADMIT_GROUP_Q, judge_score=0.9, judge_threshold=0.48)
# 14 转发没人叫：不接
case("转发不接", False, "转发", has_forward=True, text="")

# 14.5 引用我发的消息：等于在跟我说话，要接
case("引用我要接", True, "引用我", text="你看这个", is_quote_bot=True, reply_to_uid="111", uid="222")
# 14.6 引用我 + 同时 @ 了别人：仍然要接，不能判成「说的是别人」
case("引用我且@别人也接", True, "引用我", text="你看这个",
     is_quote_bot=True, reply_to_uid="111", uid="222",
     at_targets=("999",), target_uid="", address_evidence="@别人")

# 14.7 收件人闸：旁听了两个人聊天，无指向证据 + 没质量分 -> 不插
case("旁听两人聊天不插", False, "收件人不是鱼", text="哈哈哈哈", is_link=True,
     addressee_score=0, addressee_reason="A↔B在聊")
# 14.8 灰区（40–70）没有追问窗口：交给判官裁决，过线就说。
# 以前额外要求必须在追问窗口内，结果「话题相邻」这类强信号永远进不了灰区
case("灰区无追问·判官过线则放行", True, "主动插话", text="你们聊啥呢", is_link=True,
     ambient_admit=sd.ADMIT_GROUP_Q, addressee_score=50, judge_score=0.82, addressee_reason="代词")
# 14.8b 灰区 + 判官没过线：仍然不接
case("灰区无追问·判官不过线不接", False, "收件人不是鱼", text="你们聊啥呢", is_link=True,
     addressee_score=50, judge_score=0.30, addressee_reason="代词")
# 14.9 灰区 + 追问窗口：放行（追问不装死）
case("灰区追问放行", True, "追问", is_follow=True, text="那再讲讲",
     addressee_score=50, addressee_reason="追问窗口")
# 14.10 低于灰区：追问也不放
case("低于灰区追问不放", False, "收件人不是鱼", is_follow=True, text="那再讲讲",
     addressee_score=20, addressee_reason="无信号")
# 14.11 被 @ 时收件人分再低也不许拦（人点名了必须应声）
case("被@不因收件人分被拦", True, "被@", is_at=True, text="在吗", addressee_score=0)
# 15 主动质量分不达标：不接（影子比对抓到的真实 bug：带分就一路放行）
case("主动质量不达标", False, "主动质量", text="今天好热", ambient_admit=sd.ADMIT_CIRCLE,
     judge_score=0.47, judge_threshold=0.48)
# 16 主动质量分达标：走 inline PASS
case("主动质量达标", True, "", text="今天好热", ambient_admit=sd.ADMIT_CIRCLE,
     judge_score=0.62, judge_threshold=0.48)

# 17 旁观态准入门槛：打分器给了结论，对象按它压主动路径
case("旁观准入门槛", False, "刚说过话", text="今天好热", ambient_admit=sd.ADMIT_CIRCLE,
     judge_score=0.7, ambient_gate_blocked="刚说过话，冷却中")
# 18 追问窗口总配额：已说 3 条（上限 3）不再接
case("追问配额用完", False, "追问窗口内已说", text="然后呢", is_follow=True, follow_left=2, recent_replies=3)
# 19 追问配额未满：正常接
case("追问配额未满", True, "", text="然后呢", is_follow=True, follow_left=2, recent_replies=1)

# 20 裸 @ 45 秒内已应过：不再应
case("裸@去重", False, "裸@ 45 秒内已应过", text="", is_at=True, empty=True, replied_recently=True)
# 21 裸 @ 首次：应声（本地，不调模型）
case("裸@首次", True, "", text="", is_at=True, empty=True, replied_recently=False)

# ============ P1–P4 本轮四条闸 ============
# P1-1 一字消息：不算准入，说不出凭什么开口
case("P1 一字消息不说", False, "默认不说", text="好")
# P1-2 别人之间的打招呼：不是在叫它
case("P1 别人打招呼", False, "默认不说", text="张三早啊")
# P1-3 问全群没人答：允许
case("P1 全群问题放行", True, "", text="有没有人知道这软件咋装", ambient_admit=sd.ADMIT_GROUP_Q,
     judge_score=0.7, judge_threshold=0.48)
# P1-4 已经有人答了：不补刀
case("P1 有人答了不说", False, "默认不说", text="有没有人知道这软件咋装", ambient_admit="")
# P1-5 叫它名字：算说给小圈子
case("P1 叫名字放行", True, "", text="小鲸鱼今天咋这么安静", ambient_admit=sd.ADMIT_CIRCLE,
     judge_score=0.7, judge_threshold=0.48)
# P1-6 关掉闸（回滚开关）：空气消息重新走质量分
case("P1 关闸后可插话", True, "", text="今天好热", judge_score=0.62, judge_threshold=0.48,
     _cfg_off_silent=True)

# P2-1 自己上一条之后没人说话：不许补刀
case("P2 没人接不补刀", False, "还没人说话", text="这个我懂", ambient_admit=sd.ADMIT_CIRCLE,
     msgs_since_bot=0, judge_score=0.9, judge_threshold=0.48)
# P2-2 90 秒冷却内：等
case("P2 九十秒冷却", False, "一回合冷却", text="这个我懂", ambient_admit=sd.ADMIT_CIRCLE,
     msgs_since_bot=3, now=1000.0, last_bot_reply_ts=940.0, judge_score=0.9, judge_threshold=0.48)
# P2-3 刚过 90 秒：放行
case("P2 冷却过了放行", True, "", text="这个我懂", ambient_admit=sd.ADMIT_CIRCLE,
     msgs_since_bot=3, now=1000.0, last_bot_reply_ts=905.0, judge_score=0.9, judge_threshold=0.48)
# P2-4 一小时 6 条用完：不再主动
case("P2 每小时配额用尽", False, "每小时 6 条", text="这个我懂", ambient_admit=sd.ADMIT_CIRCLE,
     msgs_since_bot=3, prose_1h=6, judge_score=0.9, judge_threshold=0.48)
# P2-5 被 @ 不受冷却和配额限制（人点了名必须应声）
# P2-5a 被 @ 免 90 秒那道：距上一条 15 秒（<90）照样应声
case("P2 被@免九十秒闸", True, "被@", is_at=True, text="在吗", msgs_since_bot=1, prose_1h=20,
     now=1000.0, last_bot_reply_ts=985.0)
# P2-5b 但 5 秒那道照旧生效：3 秒内不连发
case("P2 被@仍受五秒闸", False, "冷却", is_at=True, text="在吗", msgs_since_bot=1, prose_1h=20,
     now=1000.0, last_bot_reply_ts=997.0)

# P3-1 图没读到内容：主动路径一律不接
case("P3 看不见不接", False, "默认不说", text="", media_unseen="图片",
     judge_score=0.9, judge_threshold=0.48)
# P3-1b 有病有据（有准入理由）才轮到 P3 拦：证明 P3 自己也在生效，不是全靠 P1 挡
case("P3 单靠自己也能拦", False, "看不见不接", text="小鲸鱼看这个", media_unseen="图片",
     ambient_admit=sd.ADMIT_CIRCLE, judge_score=0.9, judge_threshold=0.48)
# P3-2 图没读到但被直接问：允许回（主流程只回一句没看到）
case("P3 被问图仍应声", True, "", is_at=True, text="", media_unseen="图片", empty=True,
     replied_recently=False)

fail = 0
for name, exp, rsub, kw in CASES:
    kw = dict(kw)
    cfg = dict(CFG)
    # 回滚开关的用例：这一条单独把 P1 关掉，验证默认行为确实能被配置撤回
    if kw.pop("_cfg_off_silent", False):
        cfg["speak_default_silent"] = False
    sig = sd.Signals(**{k: v for k, v in kw.items() if k != "inline_pass"})
    d = sd.decide(sig, cfg)
    ok = (d.speak == exp) and (rsub in d.reason)
    if name == "默认路径inline_PASS":
        ok = ok and d.inline_pass is True
    if not ok:
        fail += 1
        print("FAIL %-18s expect speak=%s/%s got: %s" % (name, exp, rsub, d.log_line()))
    else:
        print("PASS %-18s %s" % (name, d.log_line()))

# 旁路：三条前置动作必须显式登记 kind
for kind in ("inject_guard", "insult_action", "admin_action"):
    b = sd.bypass("命中" + kind, kind)
    if b.bypass != kind or b.speak:
        fail += 1
        print("FAIL 旁路 %s 登记错误" % kind)
    else:
        print("PASS 旁路 %-14s %s" % (kind, b.log_line()))

print("\n%d 个用例，失败 %d" % (len(CASES) + 3, fail))
sys.exit(1 if fail else 0)
