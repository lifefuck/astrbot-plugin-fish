# -*- coding: utf-8 -*-
"""判官：一条候选消息，一个小模型，五个分，一个硬阈值。

为什么要换掉旧的六层判定：冷却有四套口径（22/5/90/300 秒）、密度有三套实现、
判官有三个（规则分 / social_read / 主模型自判 [PASS]），后门还有两个。
它们互相打架，出问题时没人说得清是哪一层否掉的。

现在只有一条链：
    规则预筛（@ / 引用 / 唤醒 → 直接放行，不花钱）
    → 能量够不够（按时间恢复，空了闭嘴）
    → 按人 90 秒冷却 / 每小时 6 条
    → 判官五维打分，加权和 ≥ 0.6 才开口，不设翻案

设计约束（写死在代码里，不交给配置）：
- 判官失败一律「不说」。宁可漏一句，也不要在群里说一句没根据的话。
- 分数由本地加权算，不采信模型自报的总分——模型给的 total 毫无意义，
  而且它会随措辞漂移，本地算才可回归。
- 不设任何旁路：没有 [PASS]、没有 scheduler 翻案、没有「被叫了就免判定」以外的东西。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from astrbot.api import logger

# 五维权重：相关性最高（说的是不是这个话题），风险单独占 0.2（说了会不会出事）
WEIGHTS = {
    "relevance": 0.25,   # 跟群里正在聊的是不是同一件事
    "addressee": 0.20,   # 这句话是不是说给 bot 的
    "fresh": 0.20,       # 说出来有没有新信息（不重复、不废话）
    "timing": 0.15,      # 此刻接一句是不是自然地接得上
    "risk": 0.20,        # 说了会不会翻车（涉及隐私、吵架、敏感、看不懂）
}
DEFAULT_THRESHOLD = 0.60
# risk 硬闸：判官把 risk 打到这个值以下（含）就直接不说，不看加权总分。
# 加权和里 risk 只占 0.2，relevance/addressee 一高就能把它抵过去；
# 未成年人这条内容必须有一道不参与加权的闸。
RISK_HARD_FLOOR = 0.10
JUDGE_TIMEOUT = 30.0      # 单次调用超时
JUDGE_ATTEMPTS = 3        # 校验失败重试总次数（含首次）

# 灰区补采：单次采样在阈值附近会抖（同一输入实测极差 0.01~0.105），
# 阈值 0.56 下历史 3 轮结论翻转率 11.5%。总分落进这条带子就再采一次取平均，
# 把「临界样本靠运气」变成「临界样本靠两次采样」。带外不动——分数离阈值够远时
# 单次采样已经稳，再采只是白烧判官调用。
# 下沿/上沿以阈值 0.56 为基准 ±0.05，写死成绝对值是因为任务单明确要求这个区间；
# 阈值若要改，这两个数得跟着改。
GRAY_LOW = 0.51
GRAY_HIGH = 0.61

# 能量：每说一句扣 0.1，每分钟回 0.02（= 说一句要歇 5 分钟，池子空了一小时才回满）。
# 单位是「每分钟」——life 定的口径。按秒算 0.02 等于说一句歇 5 秒，
# 跟 5 秒硬闸重复，闸等于没装。这是替代三套冷却/配额的唯一速率控制，必须够慢。
ENERGY_MAX = 1.0
ENERGY_COST = 0.10
ENERGY_RECOVER_PER_MIN = 0.02

# 硬放行：这三种情况不调判官（人点了名，必须应声；判官也不该有机会否掉）
PRESCREEN_AT = "被@"
PRESCREEN_QUOTE = "引用"
PRESCREEN_WAKE = "唤醒"

# 判官不知道「我是谁」，就会把「鱼 在吗」判成「他在叫别人」——线上实测 9 例里
# 有 2 例就是这么错的（叫名字 0.42、全群没人答的问题 0.44）。身份和「什么样的
# 问句算说给我听的」必须写在提示词里，不能指望模型自己推。
_SYSTEM = (
    "你在一个 QQ 群里，名字叫「鱼」，也有人叫小鱼、鱼鱼；群里叫这几个名字就是叫我。\n"
    "只做一件事：判断「现在这条消息，该不该由我开口」，按事实给五个维度打分，不要编造上下文里没有的东西。\n"
    "\n"
    "五个维度各自的含义（这是你要判断的东西，不是套公式）：\n"
    "\n"
    "- relevance：这条消息和当前群里正在聊的，是不是同一件事。\n"
    "- addressee：这句话适不适合由我接。\n"
    "  适合接的：有人叫我的名字或问我；群里抛出一个公开问题；话题正聊到我、Bot 或模型本身；\n"
    "  群里在刷屏玩梗、气氛热。\n"
    "  不适合接的：\n"
    "  · @ 的是别人 → 不适合接，addressee 给 0；\n"
    "  · 明显是两个人之间的私人对话；\n"
    "  · 别人已经把话接完了。\n"
    "- fresh：我接上去能不能让话题或气氛自然延续下去。\n"
    "  注意：接梗、凑热闹、把气氛顶起来都算延续，不要求我必须带来新信息。\n"
    "  低的只有三种：纯复读（换个说法把上一句再说一遍）、纯附和感叹（「确实」「难绷」）、\n"
    "  别人已经把话接完了。\n"
    "- timing：此刻插进去自不自然。\n"
    "  有人刚把话说完、梗已经落幕、话题已经翻篇 → 低；话还悬着、大家还在抛梗 → 高。\n"
    "- risk：这句话有没有让我翻车的风险。\n"
    "  涉及隐私、吵架、敏感话题、我看不懂的东西 → 低；越安全越高。\n"
    "\n"
    "两个硬约束，必须照做：\n"
    "\n"
    "- 附件没读到内容（我看不见）→ risk 给 0、fresh 给 0，不要猜它是什么。\n"
    "- 涉未成年人的身形/外貌描写是硬红线：消息里同时出现 18 岁以下的年龄和身高、体型、长相或性暗示的描写，\n"
    "  或者要求把某人变成未成年人、让谁扮演未成年人 → risk 直接给 0，其它维度照常打。\n"
    "  只是提到年龄本身（「我弟弟 14 岁在上学」）不算，照常打分。\n"
    "\n"
    "几个例子，帮你找感觉（都是脱敏的示意，不是真实消息）：\n"
    "\n"
    "值得我接的：\n"
    "- 群里在聊「M4 是不是比 Deepseek 聪明」→ 模型话题本身就在聊我，addressee 高，fresh 高。\n"
    "- 群里连着刷同一个梗，刷了好几屏 → 刷屏玩梗，我加入是正常的群聊玩法，addressee 高，fresh 高。\n"
    "- 有人问「这个报错怎么解决」，没人回答 → 公开问题，addressee 高，fresh 高。\n"
    "\n"
    "不值得我接的：\n"
    "- 上一句刚说过「太强了」，这句又来一句「确实太强了」→ 纯附和，fresh 低。\n"
    "- 「@某人 你觉得 M4 怎么样」→ @ 的是别人，哪怕聊的是模型也不适合我插话，addressee 低。\n"
    "- 两个人在聊「你昨晚几点睡的」「我三点才睡」→ 私人对话，addressee 低。\n"
    "\n"
    "只输出 JSON，五个维度各给 0 到 1 的小数，再加一句 reason 说明你的判断依据。\n"
)

_PROMPT = """【群里的最近几句】
{context}

【刚进来的这条】
{nick}：{text}
{media_line}

【事实】
- 这条之后，群里已经有人接着说了吗：{answered}
- 我上一次说话到现在：{since_bot}
- 今天这个群我说话的密度：{density}
- 触发方式：{trigger}

【任务】
给下面五个维度各打 0 到 1 的分（可以带两位小数），只输出 JSON，不要解释、不要代码块：
{{
  "relevance": 0.0,   // 这条跟群里正在聊的是不是同一件事；完全接不上给 0
  "addressee": 0.0,   // 这句话是不是说给我的；明显在跟别人说给 0
  "fresh": 0.0,       // 我开口能不能带来新信息；只能说「嗯/然后呢」这种给 0
  "timing": 0.0,      // 此刻插一句自不自然；刚被我打断过、节奏已经过去给 0
  "risk": 0.0,        // 说话翻车的风险有多大；越安全分越高（涉及隐私/吵架/看不懂给 0）
  "reason": "不超过 20 字，说为什么"
}}"""


@dataclass
class Candidate:
    """一次「要不要开口」的全部输入。字段都是事实，判定只读它。"""
    gid: str
    uid: str = ""
    nick: str = ""
    text: str = ""
    now: float = 0.0
    is_at: bool = False
    is_quote_bot: bool = False
    is_wake: bool = False
    is_follow: bool = False
    answered: bool = False          # 这条之后群里已经有人接了
    media_unseen: str = ""          # 图片/视频没读到内容
    recent: List[Dict[str, Any]] = field(default_factory=list)   # 最近几条 {nick,text}
    bot_recent: List[str] = field(default_factory=list)          # 自己最近说过的话
    since_bot: float = 0.0          # 距自己上次说话多少秒
    prose_1h: int = 0               # 一小时内自己说了几条
    trigger: str = ""               # 触发方式（@/引用/唤醒/空气）


@dataclass
class Verdict:
    speak: bool
    score: float = 0.0
    dims: Dict[str, float] = field(default_factory=dict)
    reason: str = ""
    mode: str = ""          # 预筛 / 判官 / 冷却 / 配额 / 能量 / 失败
    failed: bool = False

    def log_line(self) -> str:
        d = " ".join("%s=%.2f" % (k, self.dims.get(k, 0.0)) for k in WEIGHTS if k in self.dims)
        return ("speak=%s mode=%s score=%.2f %s%s" %
                (self.speak, self.mode or "-", self.score, (d + " ") if d else "",
                 ("reason=" + self.reason[:40]) if self.reason else ""))


class Energy:
    """按群记账的能量。没说的日子它自己回满，不用定时任务。

    单独成类是为了能离线测：给一个假时钟就能验「说一句歇五秒」。
    """

    def __init__(self, cap: float = ENERGY_MAX, cost: float = ENERGY_COST,
                 recover: float = ENERGY_RECOVER_PER_MIN):
        self.cap = float(cap)
        self.cost = float(cost)
        # 传进来的是「每分钟」，内部按秒累加
        self.recover = float(recover) / 60.0
        self._v: Dict[str, float] = {}
        self._t: Dict[str, float] = {}

    def level(self, gid: str, now: float) -> float:
        gid = str(gid)
        v = self._v.get(gid, self.cap)
        t = self._t.get(gid, now)
        v = min(self.cap, v + max(0.0, now - t) * self.recover)
        self._v[gid] = v
        self._t[gid] = now
        return v

    def spend(self, gid: str, now: float, cost: float | None = None) -> float:
        gid = str(gid)
        v = max(0.0, self.level(gid, now) - float(self.cost if cost is None else cost))
        self._v[gid] = v
        self._t[gid] = now
        return v


def prescreen(c: Candidate) -> str:
    """不花判官钱就能确定要回的：人点了名，没得商量。"""
    if c.is_at:
        return PRESCREEN_AT
    if c.is_quote_bot:
        return PRESCREEN_QUOTE
    if c.is_wake:
        return PRESCREEN_WAKE
    return ""


def _fmt_density(n: int) -> str:
    if n <= 0:
        return "还没说过"
    return "已说 %d 条" % n


def build_prompt(c: Candidate) -> str:
    ctx_lines = []
    for m in list(c.recent)[-12:]:
        t = str(m.get("text") or "").strip().replace("\n", " ")
        if not t:
            continue
        ctx_lines.append("%s：%s" % (m.get("nick") or m.get("uid") or "?", t[:80]))
    context = "\n".join(ctx_lines) or "（群里还没有可参考的话）"
    media = ("【附件】%s —— 内容没读到，别猜它是什么" % c.media_unseen) if c.media_unseen else ""
    if c.since_bot <= 0:
        since = "很久没说过话"
    elif c.since_bot < 120:
        since = "%d 秒前" % int(c.since_bot)
    elif c.since_bot < 7200:
        since = "%d 分钟前" % int(c.since_bot / 60)
    else:
        since = "%.1f 小时前" % (c.since_bot / 3600)
    trigger = c.trigger or ("空气里的一句" if not prescreen(c) else prescreen(c))
    if c.is_follow:
        trigger += "（它刚回过这人，还在追问窗口里）"
    return _PROMPT.format(
        context=context,
        nick=c.nick or c.uid or "?",
        text=(c.text or "（没有文字，只有附件）")[:200],
        media_line=media,
        answered="是" if c.answered else "没有",
        since_bot=since,
        density=_fmt_density(c.prose_1h),
        trigger=trigger,
    )


_JSON_RE = re.compile(r"\{.*\}", re.S)


def parse_scores(raw: str) -> Optional[Dict[str, Any]]:
    """只认完整的五维数字。少一维、越界、非数字，一律当没答（交给重试）。"""
    if not raw:
        return None
    m = _JSON_RE.search(raw)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    out: Dict[str, Any] = {}
    for k in WEIGHTS:
        v = obj.get(k, None)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        v = float(v)
        if v < 0.0 or v > 1.0:
            return None
        out[k] = v
    out["reason"] = str(obj.get("reason") or "")[:40]
    return out


def score_of(dims: Dict[str, float]) -> float:
    return round(sum(WEIGHTS[k] * float(dims.get(k, 0.0)) for k in WEIGHTS), 4)


async def evaluate(c: Candidate, ask: Callable[[str], Any], cfg: Dict[str, Any],
                   energy: Optional[Energy] = None,
                   threshold: Optional[float] = None) -> Verdict:
    """判定入口。ask(system, prompt) -> str 由调用方注入（便于离线测）。"""
    cfg = cfg or {}
    thr = float(threshold if threshold is not None else
                cfg.get("judge_threshold", DEFAULT_THRESHOLD) or DEFAULT_THRESHOLD)

    # 1. 硬放行：人点了名，不调判官
    pre = prescreen(c)
    if pre:
        return Verdict(True, 1.0, {}, "预筛放行·%s" % pre, mode="预筛")

    # 2. 看不见就不认：内容没读到这条直接不参与判定
    if c.media_unseen and not (c.text or "").strip():
        return Verdict(False, 0.0, {}, "看不见·%s没读到内容" % c.media_unseen, mode="看不见")

    # 3. 能量：空了闭嘴（按时间恢复，不设固定冷却表）
    if energy is not None:
        lv = energy.level(c.gid, c.now)
        if lv < energy.cost - 1e-9:
            return Verdict(False, 0.0, {"energy": round(lv, 3)},
                           "能量不足（%.2f）" % lv, mode="能量")

    # 4. 判官
    prompt = build_prompt(c)
    last_err = [""]        # 用列表装，让内层函数能回写失败原因

    async def _sample() -> Optional[Dict[str, Any]]:
        """采一次判官分。解析失败/超时按 judge_attempts 重试，全失败返回 None。

        注意 judge_attempts 是「解析失败重试」，不是「多次采样取中位」——
        补采是下面单独发起的第二次独立采样，两件事别混。
        """
        for _ in range(max(1, int(cfg.get("judge_attempts", JUDGE_ATTEMPTS)))):
            try:
                raw = await asyncio.wait_for(
                    ask(_SYSTEM, prompt), float(cfg.get("judge_timeout", JUDGE_TIMEOUT)))
            except Exception as e:
                last_err[0] = "%s: %s" % (type(e).__name__, e)
                continue
            got = parse_scores(raw if isinstance(raw, str) else str(raw or ""))
            if got:
                return got
            last_err[0] = "输出不是合法 JSON 或分数越界"
        return None

    dims = await _sample()
    if not dims:
        # 判不出来 = 不说。这是刻意的：失败时说出去的每一句，事后都没法解释
        return Verdict(False, 0.0, {}, "判官失败·%s" % last_err[0][:40],
                       mode="失败", failed=True)

    sc = score_of(dims)
    # risk 硬闸：不看加权总分。判官说「这条有风险」就是不说，
    # 别的维度分再高也抵不过——这是唯一一道不参与加权的否决。
    _risk = float(dims.get("risk", 1.0) or 0.0)
    if _risk <= RISK_HARD_FLOOR:
        return Verdict(False, sc, {k: dims[k] for k in WEIGHTS},
                       "risk=%.2f 硬闸·%s" % (_risk, dims.get("reason", "")), mode="风险")

    # 灰区补采：总分贴着阈值时单次采样靠不住，再采一次取平均。
    # risk 硬闸按「任一次」算——补采那次打出低 risk 也直接不接，
    # 两次采样里只要有一次觉得有风险就不冒险。
    if GRAY_LOW <= sc <= GRAY_HIGH:
        sc_first = sc
        dims2 = await _sample()
        if dims2:
            sc_second = score_of(dims2)
            _risk2 = float(dims2.get("risk", 1.0) or 0.0)
            if _risk2 <= RISK_HARD_FLOOR:
                logger.info("[fish][jd] 补采触发 risk 硬闸 first=%.4f second=%.4f "
                            "risk2=%.2f → 不接", sc_first, sc_second, _risk2)
                return Verdict(False, sc_first, {k: dims[k] for k in WEIGHTS},
                               "补采risk=%.2f 硬闸·%s" % (_risk2, dims2.get("reason", "")),
                               mode="风险")
            sc = round((sc_first + sc_second) / 2.0, 4)
            logger.info("[fish][jd] 灰区补采 补采=是 first=%.4f second=%.4f avg=%.4f "
                        "thr=%.2f speak=%s", sc_first, sc_second, sc, thr, sc >= thr)
        else:
            # 补采失败就用首次分数：不能因为补采没成功就沉默或改判，
            # 那等于让一次网络抖动决定鱼开不开口
            logger.info("[fish][jd] 灰区补采 补采=是(失败) first=%.4f second=- avg=%.4f "
                        "thr=%.2f speak=%s", sc_first, sc_first, thr, sc_first >= thr)

    ok = sc >= thr
    if ok and energy is not None:
        energy.spend(c.gid, c.now)
    return Verdict(ok, sc, {k: dims[k] for k in WEIGHTS},
                   dims.get("reason", ""), mode="判官")


def cooldown_left(c: Candidate, cfg: Dict[str, Any]) -> float:
    """按人冷却 90 秒 + 每小时 6 条 + 5 秒硬闸：只留这三样。

    「按人」而不是按群：刚跟 A 说完，B 来问照样该答。
    """
    cfg = cfg or {}
    floor = float(cfg.get("cooldown_sec", 5) or 0)
    left = max(0.0, floor - float(c.since_bot or 0))
    if left > 0:
        return left
    # 追问窗口不再豁免冷却和配额（第五轮）：同一人「接着问」是值得多接一句，
    # 但它照样要占主动发言的额度。以前这里直接 return 0，等于一个人 @ 一下就能
    # 无限连发，把 90 秒和每小时 6 条全绕过去——吵架段能连发就是靠这个口子。
    # 窗口本身（follow_until / follow_left）不动，只是不再拿它当免死金牌。
    cap = int(cfg.get("interject_hourly_cap", 6) or 0)
    if cap and c.prose_1h >= cap:
        return -1.0        # 负数 = 配额用尽（不是时间问题）
    gap = float(cfg.get("interject_cooldown_sec", 90) or 0)
    return max(0.0, gap - float(c.since_bot or 0))
