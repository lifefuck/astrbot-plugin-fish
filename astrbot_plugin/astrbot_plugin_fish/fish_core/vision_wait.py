# -*- coding: utf-8 -*-
"""判定前等识图：带图消息不能「还在识图就先判看不见」。

线上实测（2026-11-27 21:15）：三条图先是 `mode=看不见` 判否，5~7 秒后
`图片回填时间线` 才把描述写回来。等于所有带图消息在判定时都是瞎的——
纯图不回是对的，但「发图+一句问话」也一起被丢掉。

这里只做一件事：给一个识图 awaitable，最多等 budget 秒。
超时/异常都当「没看见」，和以前一致；但**不许把识图任务取消**——
它还在给时间线回填，取消掉后续消息就再也拿不到这张图的描述。
"""
import asyncio


async def wait_desc(awaitable, budget: float = 8.0) -> str:
    """等识图结果，最多 budget 秒。返回描述字符串，等不到就空串。"""
    if awaitable is None:
        return ""
    try:
        task = asyncio.ensure_future(awaitable)
    except Exception:  # noqa: BLE001 - 传进来的不是 awaitable
        return ""
    try:
        # shield：超时只取消这层等待，识图任务自己继续跑完去回填时间线
        out = await asyncio.wait_for(asyncio.shield(task), budget)
        return str(out or "")
    except (asyncio.TimeoutError, asyncio.CancelledError):
        # 超时后任务仍在跑，挂个回调把异常吃掉，避免 "exception was never retrieved"
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return ""
    except Exception:  # noqa: BLE001 - 识图链任何异常都按看不见处理
        return ""
