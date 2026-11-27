# -*- coding: utf-8 -*-
"""复读闸（P4）的行为测试。纯字符串，不连网络。

跑法：python3 scripts/test_repeat_guard.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "astrbot_plugin"))

from astrbot_plugin_fish.fish_core import repeat_guard as rg  # noqa: E402

CFG = {"repeat_guard_enabled": True, "self_repeat_sim": 0.8, "self_repeat_short_chars": 8}
CASES = []


def case(name, expect_block, reply, trigger="", recent=(), **cfg):
    CASES.append((name, expect_block, reply, trigger, recent, {**CFG, **cfg}))


# 1 原样复读对方：群里 46 条盲回里最典型的一种
case("复读对方原句", True, "来了", trigger="来了")
# 2 短句回声：对方说「这波啊，这波是肉蛋葱鸡」，它回「这波」
case("短句回声", True, "这波", trigger="这波啊这波是肉蛋葱鸡")
# 3 正常的短回答不拦
case("正常短回答放行", False, "确实", trigger="今天下班早")
# 4 长句不同：不拦
case("正常长句放行", False, "那软件得先关掉快速启动，不然关机也白搭",
     trigger="我电脑开机咋这么慢")
# 5 重复自己：24 小时内说过一模一样的一句
case("重复自己原句", True, "喏", recent=("喏",))
# 6 近似重复：「然后呢」和「然后呢？」
case("近似重复", True, "然后呢？", recent=("然后呢",))
# 7 套话（≤8 字）用过一次就停
case("套话用过", True, "手欠是吧", recent=("别手欠是吧",))
# 8 长句意思不同：Jaccard 不够，不拦
case("长句不同不拦", False, "这游戏我上周刚通关，结局有点糊",
     recent=("这游戏我上个月通关了，剧情还行",))
# 9 关掉闸：一律放行
case("关闸放行", False, "来了", trigger="来了", repeat_guard_enabled=False)
# 10 空回复不拦
case("空回复放行", False, "", trigger="来了")

fail = 0
for name, exp, reply, trigger, recent, cfg in CASES:
    got, why = rg.check(reply, trigger=trigger, recent=list(recent), cfg=cfg)
    if got != exp:
        fail += 1
        print("FAIL %-14s expect %s got %s（%s）" % (name, exp, got, why))
    else:
        print("PASS %-14s %s" % (name, why or "-"))

print("\n%d 个用例，失败 %d" % (len(CASES), fail))
sys.exit(1 if fail else 0)
