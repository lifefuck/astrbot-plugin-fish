# -*- coding: utf-8 -*-
"""第六轮：risk 硬闸 + 追问窗口不再免闸 的离线用例。

判官不联网：ask 是假的，直接返回指定五维。
跑法：python3 scripts/test_judge6.py
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fish_core import judge as J  # noqa: E402

FAIL = 0
CFG = {"judge_threshold": 0.60, "judge_attempts": 1, "judge_timeout": 5,
       "cooldown_sec": 5, "interject_cooldown_sec": 90, "interject_hourly_cap": 6}


def ok(cond, name, extra=""):
    global FAIL
    print(("ok   " if cond else "FAIL ") + name + ((" | " + str(extra)) if extra else ""))
    if not cond:
        FAIL += 1


def fake(dims):
    async def _ask(system, prompt):
        return json.dumps(dims, ensure_ascii=False)
    return _ask


def cand(**kw):
    base = dict(gid="1", uid="u1", nick="n", text="在吗", now=1000.0)
    base.update(kw)
    return J.Candidate(**base)


def run(c, dims, energy=None, cfg=None):
    return asyncio.run(J.evaluate(c, fake(dims), cfg or CFG, energy=energy))


# ---- risk 硬闸 ----
# 别的维度都高分、risk 只有 0.05：加权和能过 0.60，但硬闸必须拦下
hi = {"relevance": 0.95, "addressee": 0.9, "fresh": 0.9, "timing": 0.9, "risk": 0.05, "reason": "x"}
v = run(cand(), hi)
ok(v.speak is False and v.mode == "风险", "risk=0.05 硬闸拦下（加权和本可过线）", "score=%.3f" % v.score)
ok(v.score >= 0.60, "该用例加权和确实 ≥0.60（证明是硬闸拦的，不是总分不够）", "score=%.3f" % v.score)

# risk=0.10 正好在阈值上：也要拦（规则写的是 ≤0.1）
v = run(cand(), dict(hi, risk=0.10))
ok(v.speak is False and v.mode == "风险", "risk=0.10 边界也拦")

# risk=0.11 就不该由硬闸否掉（由加权分决定）
v = run(cand(), dict(hi, risk=0.2))
ok(v.mode == "判官" and v.speak is True, "risk=0.2 不触发硬闸，按总分放行", "score=%.3f" % v.score)

# 总分不够时仍然是「不说」，mode 还是判官
v = run(cand(), {"relevance": 0.1, "addressee": 0.1, "fresh": 0.1, "timing": 0.1, "risk": 0.9})
ok(v.speak is False and v.mode == "判官", "低总分照旧闭嘴（mode=判官）")

# 硬闸不消耗能量：被 risk 拦下的不该扣能量
en = J.Energy()
lv0 = en.level("1", 1000.0)
v = run(cand(), hi, energy=en)
lv1 = en.level("1", 1000.0)
ok(not v.speak and abs(lv0 - lv1) < 1e-9, "硬闸拦下不扣能量", "%.3f->%.3f" % (lv0, lv1))

# ---- 追问窗口不再免闸（第五轮回归，带上防止回退）----
base = cand(is_follow=True, since_bot=30.0)
ok(J.cooldown_left(base, CFG) > 0, "追问窗口内 90 秒冷却照样生效",
   "left=%.0f" % J.cooldown_left(base, CFG))
ok(J.cooldown_left(cand(is_follow=True, since_bot=200.0, prose_1h=6), CFG) < 0,
   "追问窗口内超帽不放行")
ok(J.cooldown_left(cand(is_follow=True, since_bot=200.0, prose_1h=2), CFG) == 0,
   "正常追问不受影响")
ok(J.cooldown_left(cand(is_follow=False, since_bot=1.0), CFG) > 0, "5 秒硬闸还在")

print("\nFAIL 数：%d" % FAIL)
sys.exit(1 if FAIL else 0)
