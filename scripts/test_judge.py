# -*- coding: utf-8 -*-
"""判官离线用例：给假模型，验分数/重试/超时/能量/预筛/冷却。

跑法：python3 scripts/test_judge.py
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "astrbot_plugin"))

from astrbot_plugin_fish.fish_core import judge as J  # noqa: E402

CFG = {"judge_threshold": 0.6, "judge_timeout": 30, "judge_attempts": 3,
       "cooldown_sec": 5, "interject_cooldown_sec": 90, "interject_hourly_cap": 6}

FAIL = []


def ok(name, cond, got=""):
    if cond:
        print("ok", name)
    else:
        FAIL.append(name)
        print("FAIL", name, "|", got)


def good(**kw):
    d = {"relevance": 0.9, "addressee": 0.3, "fresh": 0.8, "timing": 0.8, "risk": 0.9}
    d.update(kw)
    return json.dumps(d, ensure_ascii=False)


def cand(**kw):
    base = dict(gid="1001", uid="1002", nick="life", text="这游戏咋样",
                now=1000.0, since_bot=600.0, recent=[{"nick": "土子", "text": "这游戏挺好玩的"}])
    base.update(kw)
    return J.Candidate(**base)


async def main():
    # 1 预筛：被 @ 不调判官，一次都不
    called = []

    async def ask(system, prompt):
        called.append(prompt)
        return good()

    v = await J.evaluate(cand(is_at=True), ask, CFG)
    ok("1 被@预筛放行且不调模型", v.speak and not called, v.log_line())

    # 2 正常打分：期望值按当前 WEIGHTS 现算，别把权重写死在用例里
    # （第三轮把权重从 0.25/0.20/0.20/0.15/0.20 改成 0.30/0.10/0.25/0.15/0.20，
    #   写死的 0.745 从那时起就一直报假 FAIL，反而盖住了真回归）
    called.clear()
    v = await J.evaluate(cand(), ask, CFG)
    _d = {"relevance": 0.9, "addressee": 0.3, "fresh": 0.8, "timing": 0.8, "risk": 0.9}
    _want = sum(J.WEIGHTS[k] * _d[k] for k in J.WEIGHTS)
    ok("2 加权和算对", abs(v.score - _want) < 1e-6, (v.score, _want))
    ok("2b 过阈值开口", v.speak, v.log_line())

    # 3 低分不说：全 0.2
    async def low(s, p):
        return good(relevance=0.2, addressee=0.2, fresh=0.2, timing=0.2, risk=0.2)
    v = await J.evaluate(cand(), low, CFG)
    ok("3 低分闭嘴", not v.speak, v.log_line())

    # 4 非法输出重试一次后成功
    n = {"i": 0}

    async def flaky(s, p):
        n["i"] += 1
        return "我不知道该怎么说" if n["i"] == 1 else good()
    v = await J.evaluate(cand(), flaky, CFG)
    ok("4 坏输出重试后成功", v.speak and n["i"] == 2, v.log_line())

    # 5 三次都坏：失败默认不说
    n["i"] = 0

    async def broken(s, p):
        n["i"] += 1
        return '{"relevance": 0.9}'
    v = await J.evaluate(cand(), broken, CFG)
    ok("5 一直坏就闭嘴", (not v.speak) and v.failed and n["i"] == 3, v.log_line())

    # 6 分数越界也算坏
    async def out_of_range(s, p):
        return good(relevance=1.7)
    v = await J.evaluate(cand(), out_of_range, CFG)
    ok("6 越界当坏输出", not v.speak and v.failed, v.log_line())

    # 7 超时：失败闭嘴
    async def slow(s, p):
        await asyncio.sleep(3)
        return good()
    v = await J.evaluate(cand(), slow, {**CFG, "judge_timeout": 0.05})
    ok("7 超时闭嘴", not v.speak and v.failed, v.log_line())

    # 8 看不见：纯图不调判官
    called.clear()
    v = await J.evaluate(cand(text="", media_unseen="图片"), ask, CFG)
    ok("8 看不见不调模型", (not v.speak) and not called, v.log_line())

    # 9 能量：说一句扣 0.1，五秒回满
    e = J.Energy()
    ok("9 满能量", abs(e.level("g", 0.0) - 1.0) < 1e-9, e.level("g", 0.0))
    e.spend("g", 0.0)
    ok("9b 花掉 0.1", abs(e.level("g", 0.0) - 0.9) < 1e-9, e.level("g", 0.0))
    ok("9c 五秒只回一点点", abs(e.level("g", 5.0) - (0.9 + 5 * 0.02 / 60)) < 1e-6, e.level("g", 5.0))
    ok("9c2 说一句要歇五分钟", abs(J.Energy().level("g", 0.0) - 1.0) < 1e-9)
    e3 = J.Energy()
    e3.spend("g", 0.0)
    ok("9c3 三百秒才回满", abs(e3.level("g", 300.0) - 1.0) < 1e-6, e3.level("g", 300.0))
    e2 = J.Energy()
    e2._v["g"] = 0.0
    e2._t["g"] = 0.0
    v = await J.evaluate(cand(gid="g", now=1.0), ask, CFG, energy=e2)
    ok("9d 能量空就闭嘴", not v.speak and v.mode == "能量", v.log_line())

    # 9e 被 @ 不吃能量：点名必回，哪怕池子是空的
    e4 = J.Energy()
    e4._v["g2"] = 0.0
    e4._t["g2"] = 0.0
    v = await J.evaluate(cand(gid="g2", now=1.0, is_at=True), ask, CFG, energy=e4)
    ok("9e 被@不受能量限制", v.speak and v.mode == "预筛", v.log_line())

    # 10 冷却与配额
    ok("10 五秒硬闸", abs(J.cooldown_left(cand(since_bot=2.0), CFG) - 3.0) < 1e-9,
       J.cooldown_left(cand(since_bot=2.0), CFG))
    ok("10b 九十秒闸", abs(J.cooldown_left(cand(since_bot=30.0), CFG) - 60.0) < 1e-9,
       J.cooldown_left(cand(since_bot=30.0), CFG))
    # 10c-g：追问窗口不再豁免冷却和配额（第五轮）。窗口本身还在，只是不顶用了。
    ok("10c 追问窗口内照样过 90 秒闸",
       abs(J.cooldown_left(cand(since_bot=30.0, is_follow=True), CFG) - 60.0) < 1e-9,
       J.cooldown_left(cand(since_bot=30.0, is_follow=True), CFG))
    ok("10f 追问窗口内超帽不放行",
       J.cooldown_left(cand(since_bot=300.0, prose_1h=6, is_follow=True), CFG) < 0,
       J.cooldown_left(cand(since_bot=300.0, prose_1h=6, is_follow=True), CFG))
    ok("10g 正常追问不受影响（帽没满 + 冷却已过）",
       J.cooldown_left(cand(since_bot=300.0, prose_1h=2, is_follow=True), CFG) == 0.0,
       J.cooldown_left(cand(since_bot=300.0, prose_1h=2, is_follow=True), CFG))
    ok("10h 追问窗口内五秒硬闸照旧",
       abs(J.cooldown_left(cand(since_bot=1.0, is_follow=True), CFG) - 4.0) < 1e-9)
    ok("10i 关帽回放（cap=0）里追问也放行",
       J.cooldown_left(cand(since_bot=300.0, prose_1h=99, is_follow=True),
                       {**CFG, "interject_hourly_cap": 0}) == 0.0)
    ok("10j 非追问超帽行为没被顺带改掉",
       J.cooldown_left(cand(since_bot=300.0, prose_1h=6), CFG) < 0)
    ok("10d 每小时 6 条", J.cooldown_left(cand(since_bot=999.0, prose_1h=6), CFG) < 0)
    ok("10e 被@也要过五秒闸", J.cooldown_left(cand(since_bot=1.0, is_at=True), CFG) > 0)

    # 11 解析器：代码块包一层也能读
    ok("11 代码块也能解析", J.parse_scores("```json\n" + good() + "\n```") is not None)
    ok("12 缺一维判坏", J.parse_scores('{"relevance":0.5}') is None)

    print("\n判官用例：%d 通过 / %d 失败" % (12 - len(FAIL), len(FAIL)) if False else
          "\n判官用例：失败 %d" % len(FAIL))
    return 1 if FAIL else 0


sys.exit(asyncio.run(main()))
