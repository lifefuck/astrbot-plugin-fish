# -*- coding: utf-8 -*-
"""判官灰区补采的单元测试（任务单点名的 4 条）。

零依赖：标准库 unittest，测试用替身驱动 ask，不新增任何模型调用。
跑法（astrbot 只能从项目根导入）：

    cd ~/projects/astrbot && .venv/bin/python -m unittest \
        discover -s data/plugins/astrbot_plugin_fish/tests -t . -v

覆盖：
1. 灰区补采：首次分落 0.51-0.61 时补采一次，取平均再比阈值
2. 非灰区不补采：灰区外只调一次判官
3. 补采失败回退：第二次采样全失败时用首次分数，不沉默也不改判
4. risk 硬闸：任一次采样 risk<=0.10 直接不接（含补采那次）
"""

import asyncio
import json
import sys
import unittest

sys.path.insert(0, "data/plugins")

from astrbot_plugin_fish.fish_core import judge            # noqa: E402
from astrbot_plugin_fish.fish_core.judge import (          # noqa: E402
    Candidate, evaluate, score_of)

THR = 0.56          # 线上阈值
W = judge.WEIGHTS


def _dims(total: float, risk: float = 0.90):
    """构造一组五维分，使加权和恰好等于 total（risk 单独指定）。

    其余四维按权重摊平剩下的分，risk 按 0.2 权重贡献 risk*0.2。
    """
    rest = total - risk * W["risk"]
    per = rest / (W["relevance"] + W["addressee"] + W["fresh"] + W["timing"])
    d = {"relevance": per, "addressee": per, "fresh": per, "timing": per,
         "risk": risk, "reason": "测试替身"}
    return d


def _resp(total: float, risk: float = 0.90) -> str:
    return json.dumps(_dims(total, risk), ensure_ascii=False)


class _Ask:
    """判官 ask 替身：按队列依次返回，可记录调用次数。"""

    def __init__(self, seq):
        self.seq = list(seq)
        self.calls = 0

    async def __call__(self, system, prompt):
        self.calls += 1
        if not self.seq:
            raise AssertionError("ask 被调用次数超出预期")
        item = self.seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _cand(text="草"):
    return Candidate(
        gid="1002347079", uid="1", nick="群友", text=text, now=1.0,
        is_at=False, is_quote_bot=False, is_wake=False, is_follow=False,
        answered=False, media_unseen="",
        recent=[{"nick": "群友", "text": "这波啊，这波是肉蛋葱鸡"}],
        bot_recent=[{"text": "这波是开智了"}],
        since_bot=5.0, prose_1h=2, trigger="复读")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class TestGrayResample(unittest.TestCase):

    def test_1_gray_zone_resamples_and_averages(self):
        """灰区内补采一次，取平均后再跟阈值比。"""
        # 首次 0.54（灰区内，低于阈值），补采 0.64 → 平均 0.59 ≥ 0.56 → 接
        ask = _Ask([_resp(0.54), _resp(0.64)])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertEqual(ask.calls, 2, "灰区内应补采一次，共 2 次调用")
        self.assertAlmostEqual(v.score, 0.59, places=3, msg="应取两次平均")
        self.assertTrue(v.speak, "平均 0.59 ≥ 0.56 应放行")

        # 首次 0.60（灰区内，高于阈值），补采 0.50 → 平均 0.55 < 0.56 → 不接
        ask = _Ask([_resp(0.60), _resp(0.50)])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertEqual(ask.calls, 2)
        self.assertAlmostEqual(v.score, 0.55, places=3)
        self.assertFalse(v.speak, "平均 0.55 < 0.56 应拦下")

        # 边界值：0.51 和 0.61 都算灰区（含端点）
        for edge in (0.51, 0.61):
            ask = _Ask([_resp(edge), _resp(edge)])
            v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
            self.assertEqual(ask.calls, 2, "端点 %.2f 应算灰区" % edge)

    def test_2_outside_gray_zone_no_resample(self):
        """灰区外不补采，只调一次判官。"""
        # 低于下沿
        ask = _Ask([_resp(0.50)])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertEqual(ask.calls, 1, "0.50 在灰区外，不该补采")
        self.assertFalse(v.speak)

        # 高于上沿
        ask = _Ask([_resp(0.62)])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertEqual(ask.calls, 1, "0.62 在灰区外，不该补采")
        self.assertTrue(v.speak)

        # 端点外侧紧邻：0.509 / 0.611 都不补采
        for outside in (0.509, 0.611):
            ask = _Ask([_resp(outside)])
            _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
            self.assertEqual(ask.calls, 1, "%.3f 在灰区外，不该补采" % outside)

    def test_3_resample_failure_falls_back_to_first(self):
        """补采失败用首次分数：不能因此沉默，也不能放行异常。"""
        # 首次 0.54 在灰区；补采三次尝试全部抛异常 → 回退首次分数
        ask = _Ask([_resp(0.54), TimeoutError("补采超时"),
                    TimeoutError("补采超时"), TimeoutError("补采超时")])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertAlmostEqual(v.score, 0.54, places=3, msg="应回退首次分数")
        self.assertFalse(v.speak, "首次 0.54 < 0.56，应按首次分数拦下")
        self.assertFalse(v.failed, "补采失败不算判官整体失败，不能静默")

        # 补采返回的是垃圾文本（解析失败）同样回退
        ask = _Ask([_resp(0.60), "这不是 JSON", "还是不是", "依然不是"])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertAlmostEqual(v.score, 0.60, places=3)
        self.assertTrue(v.speak, "首次 0.60 ≥ 0.56，应按首次分数放行")
        self.assertFalse(v.failed)

        # 首次采样本身就全失败 → 这才是「判官失败」，应当沉默
        ask = _Ask([TimeoutError("首次超时"), TimeoutError("首次超时"),
                    TimeoutError("首次超时")])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertTrue(v.failed, "首次采样全失败才算判官失败")
        self.assertFalse(v.speak)

    def test_4_risk_hard_floor(self):
        """risk 硬闸：任一次采样 risk<=0.10 直接不接，不看总分。"""
        # 首次 risk 触闸（总分再高也不接，且不补采）
        ask = _Ask([_resp(0.80, risk=0.10)])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertEqual(ask.calls, 1, "首次 risk 触闸不该再补采")
        self.assertFalse(v.speak, "risk=0.10 触硬闸必须不接")
        self.assertEqual(v.mode, "风险")

        # 首次正常但落在灰区，补采那次 risk 触闸 → 仍然不接
        ask = _Ask([_resp(0.58, risk=0.90), _resp(0.60, risk=0.05)])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertEqual(ask.calls, 2, "首次在灰区应补采")
        self.assertFalse(v.speak, "补采那次 risk 触闸也必须不接")
        self.assertEqual(v.mode, "风险")
        self.assertAlmostEqual(v.score, 0.58, places=3,
                               msg="硬闸时报告首次分数，不取平均")

        # 两次 risk 都正常 → 正常走平均
        ask = _Ask([_resp(0.58, risk=0.90), _resp(0.60, risk=0.85)])
        v = _run(evaluate(_cand(), ask, {"judge_threshold": THR}))
        self.assertTrue(v.speak, "risk 都正常时按平均分判定")
        self.assertAlmostEqual(v.score, 0.59, places=3)

    def test_5_threshold_and_weights_untouched(self):
        """回归护栏：阈值、五维权重、risk 硬闸、提示词都没被动过。"""
        self.assertEqual(W, {"relevance": 0.25, "addressee": 0.20,
                             "fresh": 0.20, "timing": 0.15, "risk": 0.20})
        self.assertEqual(judge.DEFAULT_THRESHOLD, 0.60)
        self.assertEqual(judge.RISK_HARD_FLOOR, 0.10)
        self.assertEqual(judge.GRAY_LOW, 0.51)
        self.assertEqual(judge.GRAY_HIGH, 0.61)
        # 提示词 md5 必须是 v4
        import hashlib
        self.assertEqual(
            hashlib.md5(judge._SYSTEM.encode()).hexdigest(),
            "0e7e0e5ff7ac319a2c5c2b84f933e3e0",
            "判官提示词被改动了——任务单明确要求不动")


if __name__ == "__main__":
    unittest.main(verbosity=2)
