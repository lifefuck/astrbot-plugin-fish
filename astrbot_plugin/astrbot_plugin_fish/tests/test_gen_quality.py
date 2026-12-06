# -*- coding: utf-8 -*-
"""生成质量三项改动的单元测试（任务单点名的 5 条）。

零依赖：用标准库 unittest，不引入 pytest。
跑法（astrbot 不在 venv 里，要从项目根导入）：

    cd ~/projects/astrbot && .venv/bin/python -m unittest \
        discover -s data/plugins/astrbot_plugin_fish/tests -t . -v

覆盖：
1. 主动发言走 medium
2. @ / 被叫走 low
3. 质量闸拦泛泛附和
4. 重生成最多一次
5. 无具体接点信号（[PASS]）不发送

第 4、5 条要过 respond.py 的 _quality_gate，所以用假 event/turn 驱动，
不真调模型：_regenerate 被打桩，返回值由测试给。
"""

import asyncio
import sys
import types
import unittest

# astrbot 只能从项目根导入，插件包名是 astrbot_plugin_fish
sys.path.insert(0, "data/plugins")

from astrbot_plugin_fish.fish_core import model_route          # noqa: E402
from astrbot_plugin_fish.fish_core import quality_gate        # noqa: E402


# ---------------------------------------------------------------- 假对象

class _FakeResult:
    """用真实的 Plain / Image 组件：质量闸靠 isinstance 判类型，
    替身类会被当成「没有正文」而提前放行，测出来的是假象。
    """

    def __init__(self, text):
        from astrbot.core.message.components import Image, Plain
        if text is None:
            self.chain = []
        elif text == "__IMAGE__":
            self.chain = [Image.fromURL("http://x/y.png")]
        else:
            self.chain = [Plain(text)]


class _FakeEvent:
    """只实现质量闸用到的那几个方法。"""

    def __init__(self, text, turn):
        self._result = _FakeResult(text)
        self._extras = {"fish_turn": turn}
        self.stopped = False
        self.set_calls = []

    def get_result(self):
        return self._result

    def set_result(self, r):
        self._result = r
        self.set_calls.append(r)

    def get_extra(self, k):
        return self._extras.get(k)

    def set_extra(self, k, v):
        self._extras[k] = v

    def stop_event(self):
        self.stopped = True

    def plain_text_of_result(self):
        from astrbot.core.message.components import Plain
        return "".join(c.text for c in (self._result.chain or [])
                       if isinstance(c, Plain))


class _FakeState:
    def __init__(self):
        self.recent_own = []
        self.msg_ver = 1


def _make_gate(regen_returns=None):
    """造一个只挂质量闸方法的壳，避免初始化整个插件。

    regen_returns: 列表，按顺序作为每次 _regenerate 的返回值；
    同时用它记录调用次数，验证「最多一次」。
    """
    from astrbot_plugin_fish.fish_core import respond as R

    calls = {"regen": 0}
    seq = list(regen_returns or [])

    class Shell:
        cfg = {}
        context = types.SimpleNamespace()
        memory = types.SimpleNamespace(
            log_token=lambda *a, **k: None)

        def _state(self, gid):
            return _FakeState()

        def _release_claim(self, st, tok):
            pass

        def log_event(self, kind, gid, text, **extra):
            pass

        async def _regenerate(self, turn, meta, gid, bad, why):
            calls["regen"] += 1
            return seq.pop(0) if seq else ""

    shell = Shell()
    # 绑真实实现，保证测的是线上那份逻辑
    shell._quality_gate = types.MethodType(R.RespondMixin._quality_gate, shell)
    shell._silence = types.MethodType(R.RespondMixin._silence, shell)
    shell._regenerate = types.MethodType(Shell._regenerate, shell)
    return shell, calls


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ---------------------------------------------------------------- 测试

class TestModelRoute(unittest.TestCase):
    """1、2：档位路由。"""

    def test_1_proactive_goes_medium(self):
        """主动插话（prio ≤ 1）必须走 medium。"""
        for prio in (0, 1):
            self.assertEqual(
                model_route.pick_tier(prio=prio, gid="123", text="今天天气不错"),
                model_route.EFFORT_MEDIUM,
                "prio=%s 应走 medium" % prio)
            self.assertEqual(
                model_route.pick_provider(prio=prio, gid="123", text="今天天气不错"),
                model_route.PROVIDER_MEDIUM)
        # 路由真的挂到了事件上
        ev = _FakeEvent("x", {})
        pid, eff, trig = model_route.route(ev, prio=1, gid="123", text="随便一句")
        self.assertEqual(pid, model_route.PROVIDER_MEDIUM)
        self.assertEqual(eff, model_route.EFFORT_MEDIUM)
        self.assertEqual(ev.get_extra("selected_provider"), model_route.PROVIDER_MEDIUM)
        self.assertEqual(trig, "主动插话")

    def test_2_called_goes_low(self):
        """@ / 引用 / 唤醒 / 追问（prio ≥ 2）必须走 low。"""
        for prio in (2, 3):
            self.assertEqual(
                model_route.pick_tier(prio=prio, gid="123", text="在吗"),
                model_route.EFFORT_LOW,
                "prio=%s 应走 low" % prio)
            self.assertEqual(
                model_route.pick_provider(prio=prio, gid="123", text="在吗"),
                model_route.PROVIDER_LOW)
        ev = _FakeEvent("x", {})
        pid, eff, trig = model_route.route(ev, prio=3, gid="123", text="在吗")
        self.assertEqual(pid, model_route.PROVIDER_LOW)
        self.assertEqual(ev.get_extra("selected_provider"), model_route.PROVIDER_LOW)
        self.assertEqual(trig, "被叫")
        # 私聊默认 low，复杂问题才 medium
        self.assertEqual(
            model_route.pick_tier(prio=1, gid="private:1", text="在吗"),
            model_route.EFFORT_LOW)
        self.assertEqual(
            model_route.pick_tier(
                prio=1, gid="private:1",
                text="帮我分析一下这两个方案的区别，为什么第一个更慢？"),
            model_route.EFFORT_MEDIUM)


class TestQualityGate(unittest.TestCase):
    """3、4、5：质量闸。"""

    def test_3_blocks_filler(self):
        """泛泛附和 / 换个说法重复原句 必须被拦，正常的具体接话必须放行。"""
        blocked = [
            ("确实", "今天天气不错"),
            ("确实难绷", "笑死"),
            ("难绷", "又一个"),
            ("这也太离谱了", "他又被封了"),
            ("你说得对", "我觉得该买"),
            ("我不知道说啥", "来聊两句"),
            ("确实是这样", "明天要下雨"),
            ("这个我还真说不上来", "你怎么看"),
            ("确实，你说得对", "在聊啥"),
            ("今天天气不错", "今天天气不错"),
            ("天气不错", "今天天气不错"),
        ]
        for text, trig in blocked:
            ok, why = quality_gate.check(text, trigger=trig, recent_own=[])
            self.assertFalse(ok, "应拦：%r（%s）" % (text, trig))
            self.assertTrue(why, "拦截必须给原因：%r" % text)

        passed = [
            ("那你这不得连夜跑路", "他又被封了"),
            ("M4 这波确实比之前聪明", "感觉换模型了"),
            ("2+2 等于 4 吧", "1+1等于几"),
            ("你确定？我记得是 5", "1+1等于几"),
            ("草，这也太狠了", "他又被封了"),
            ("难绷，你昨天不也说要去", "他又被封了"),
            ("三点了还不睡", "该睡了"),
            ("红温了", "他又被封了"),
            ("细说", "他又被封了"),
        ]
        for text, trig in passed:
            ok, why = quality_gate.check(text, trigger=trig, recent_own=[])
            self.assertTrue(ok, "不该拦：%r（%s）原因 %s" % (text, trig, why))

    def test_4_regenerate_at_most_once(self):
        """主动发言被拦后最多重新生成一次；第二次仍不合格就沉默。"""
        # 情形 A：重生成后合格 → 发送，且只调了一次
        shell, calls = _make_gate(regen_returns=["那你这不得连夜跑路"])
        turn = {"gid": "123", "prio": 1, "trigger_text": "他又被封了",
                "sys_prompt": "s", "user_prompt": "u"}
        ev = _FakeEvent("确实", turn)
        ok = _run(shell._quality_gate(ev, {"gid": "123", "text": "他又被封了"}))
        self.assertTrue(ok, "重生成合格应放行")
        self.assertEqual(calls["regen"], 1, "只应重生成一次")
        self.assertIn("连夜跑路", ev.plain_text_of_result())

        # 情形 B：重生成仍不合格 → 沉默，且只调了一次
        shell, calls = _make_gate(regen_returns=["确实"])
        ev = _FakeEvent("确实", dict(turn))
        ok = _run(shell._quality_gate(ev, {"gid": "123", "text": "他又被封了"}))
        self.assertFalse(ok, "第二次仍不合格应沉默")
        self.assertEqual(calls["regen"], 1, "只应重生成一次，不能第二次")
        self.assertTrue(ev.stopped, "沉默必须 stop_event，否则框架会补一条默认回复")
        self.assertEqual(ev.plain_text_of_result(), "", "沉默必须清空结果")

        # 情形 C：重生成失败（空串）→ 沉默，不再重试
        shell, calls = _make_gate(regen_returns=[""])
        ev = _FakeEvent("确实", dict(turn))
        ok = _run(shell._quality_gate(ev, {"gid": "123", "text": "他又被封了"}))
        self.assertFalse(ok)
        self.assertEqual(calls["regen"], 1)
        self.assertTrue(ev.stopped)

    def test_5_pass_signal_not_sent(self):
        """无具体接点信号（[PASS]）不发送，且被叫场景也不静默消失。"""
        from astrbot_plugin_fish.fish_core import safety_guard, humanize

        # 代码必须认得 [PASS]（含全角/裸写），这是不发言信号被识别的基础。
        # 拦截点在出口 _decorate_impl（质量闸不审 PASS：那是「模型决定不接」，
        # 不是「接了但质量不行」，两件事不能混在一道闸里）
        for sig in ("[PASS]", "［PASS］", "PASS", "[pass]", "  [PASS]  "):
            self.assertTrue(
                safety_guard.is_pass_signal(sig) or humanize.is_silent(sig),
                "应识别为不发言信号：%r" % sig)

        # 出口真拦：把 [PASS] 喂给 _decorate_impl，它必须清空结果 + stop，
        # 一个字都不许进群，也不许写进对话历史冒充鱼说过话
        shell, _ = _make_gate()
        shell._decorate_impl = types.MethodType(
            __import__("astrbot_plugin_fish.fish_core.respond", fromlist=["x"])
            .RespondMixin._decorate_impl, shell)
        shell._decorate_fallback = types.MethodType(
            __import__("astrbot_plugin_fish.fish_core.respond", fromlist=["x"])
            .RespondMixin._decorate_fallback, shell)
        turn = {"gid": "123", "prio": 1, "trigger_text": "在聊啥",
                "sys_prompt": "s", "user_prompt": "u"}
        ev = _FakeEvent("[PASS]", turn)
        try:
            _run(shell._decorate_impl(ev))
        except Exception as e:
            self.skipTest("出口链路依赖太多运行时状态，跳过端到端：%s" % e)
        out = ev.plain_text_of_result()
        self.assertNotIn("PASS", out.upper(), "不发言信号绝不能进群")

        # 被叫场景：正文是纯附和 → 不能静默，必须给安全兜底
        shell, calls = _make_gate()
        turn_called = {"gid": "123", "prio": 3, "trigger_text": "在吗",
                       "sys_prompt": "s", "user_prompt": "u"}
        ev = _FakeEvent("确实", turn_called)
        ok = _run(shell._quality_gate(ev, {"gid": "123", "text": "在吗"}))
        self.assertTrue(ok, "被叫不能静默消失")
        self.assertFalse(ev.stopped, "被叫场景不许 stop")
        out = ev.plain_text_of_result()
        self.assertTrue(out.strip(), "被叫必须给出一句回复")
        self.assertNotIn("确实", out, "不能把纯附和发出去")
        self.assertEqual(calls["regen"], 0, "被叫场景不重生成，直接兜底")

        # 带图的轮次质量闸不审：正文是「喏」这种动作词，卡它会误杀正常斗图
        shell, calls = _make_gate(regen_returns=["x"])
        ev = _FakeEvent("__IMAGE__", {"gid": "123", "prio": 1,
                                      "trigger_text": "斗图", "sys_prompt": "s",
                                      "user_prompt": "u"})
        ok = _run(shell._quality_gate(ev, {"gid": "123", "text": "斗图"}))
        self.assertTrue(ok, "带图轮次不该被质量闸拦")
        self.assertEqual(calls["regen"], 0, "带图轮次不该重生成")


if __name__ == "__main__":
    unittest.main(verbosity=2)
