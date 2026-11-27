# -*- coding: utf-8 -*-
"""vision_wait.wait_desc 的三个场景：等到识图 / 超时 / 识图失败。"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "astrbot_plugin"))

from astrbot_plugin_fish.fish_core import vision_wait  # noqa: E402

ok = 0
bad = []


def check(name, cond, extra=""):
    global ok
    if cond:
        ok += 1
        print("  ok   %s" % name)
    else:
        bad.append(name)
        print("  FAIL %s %s" % (name, extra))


async def main():
    # 1. 识图说得比 8 秒快：拿得到描述
    async def fast():
        await asyncio.sleep(0.05)
        return "图里是个初音手办"
    d = await vision_wait.wait_desc(fast(), budget=0.5)
    check("1 等到识图就按描述判", d == "图里是个初音手办", repr(d))

    # 2. 超时：返回空串，而且识图任务不许被取消（还要给时间线回填）
    state = {"done": False}

    async def slow():
        await asyncio.sleep(0.35)
        state["done"] = True
        return "迟到的描述"
    d = await vision_wait.wait_desc(slow(), budget=0.05)
    check("2 超时返回空串", d == "", repr(d))
    await asyncio.sleep(0.45)
    check("2b 超时后识图任务仍跑完（没被取消）", state["done"] is True)

    # 3. 识图失败：异常一律按看不见，不许把消息顶掉
    async def boom():
        await asyncio.sleep(0.01)
        raise RuntimeError("视觉端点 429")
    d = await vision_wait.wait_desc(boom(), budget=0.5)
    check("3 识图失败按看不见", d == "", repr(d))

    # 4. 空 awaitable（没图/被上层过滤）：直接返回空串，不报错
    d = await vision_wait.wait_desc(None, budget=0.5)
    check("4 无任务直接空串", d == "", repr(d))

    print("\n%d 通过 / %d 失败" % (ok, len(bad)))
    return 1 if bad else 0


sys.exit(asyncio.run(main()))
