# -*- coding: utf-8 -*-
"""每日聊天质量度量：从 journald 的插件日志 + fish_turn_logs 数六项指标。

为什么从 journald 取「群消息记录」：插件只把「决定回」的回合写进
fish_turn_logs（一天只有几十行），全群消息只在 journal 里留心跳
（main.py 的「收到群消息」一行一条）。所以口径固定为：
  - 人类消息 = journal 里 "收到群消息 <群> <- <uid>：..." 的行（自己发的不在此列，
    NapCat 侧 reportSelfMessage=false）
  - bot 消息 = journal 里 "Prepare to send" 的行（一次发送动作一条，拆条的多段
    各算一条，和群里看到的一致）
两者都按本地时区落在 [day 00:00, day+1 00:00) 内计数。

六项指标（定义写死在这里，改动要同步改汇报口径）：
  M1 占比      = bot 条数 /（人类 + bot）
  M2 连发次数  = 时间线上「bot 连发 ≥2 条且中间没有任何人类消息」的次数
  M3 非点名回复 = 决定回的理由不属于 被@/引用我/手打前缀/裸@ 的次数（追问窗口单列）
  M4 图片/空消息回复 = 触发消息正文为 <非文本> 时仍然决定回的次数
  M5 24h 重复句子 = 出站文本归一化后出现 ≥2 次的句子数（含总次数）
  M6 接话率    = 每条出站后 120 秒内或之后 5 条人类消息内有人说话的比例；
                 「跟着玩」= 那条消息 @/引用 bot，或含出站句子里 ≥2 字的连续片段

用法：
  python3 daily_metrics.py --day 2026-11-27 [--until 16:30] [--json]
  python3 daily_metrics.py --day 2026-11-27 --group 1001 --db <fish_memory.db>
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
import time

ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")
IN_RE = re.compile(r"\[fish\] 收到群消息 (\d+) <- (\d+)：(.*)$")
OUT_RE = re.compile(r"Prepare to send - (.*?)/(\d+): ?(.*)$")
DEC_RE = re.compile(r"\[fish\] 群 (\d+) (.*?)\((\d+)\) 决定回（(.*?)）：")
ADDRESSED = ("被@", "引用我", "手打前缀", "裸@")
PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:\"'“”‘’()（）\[\]【】~～…—\-]+")


def read_journal(since: str, until: str, unit: str) -> list:
    """按 ISO 时间读一天的 journal。解析失败的行原样跳过。"""
    cmd = ["journalctl", "--user", "-u", unit, "-o", "short-iso",
           "--since", since, "--until", until, "--no-pager"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=180).stdout
    except Exception as e:  # noqa: BLE001
        print("读 journal 失败：%s" % e, file=sys.stderr)
        return []
    rows = []
    for line in out.splitlines():
        m = ISO_RE.match(line)
        if not m:
            continue
        ts = time.mktime(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
        rows.append((ts, line))
    return rows


def collect(rows, gid):
    """把日志行分成人类消息 / bot 消息 / 决定回。"""
    human, bot, dec = [], [], []
    for ts, line in rows:
        m = IN_RE.search(line)
        if m and m.group(1) == gid:
            human.append({"ts": ts, "uid": m.group(2), "text": m.group(3).strip()})
            continue
        m = OUT_RE.search(line)
        if m:
            bot.append({"ts": ts, "to": m.group(2), "text": m.group(3).strip()})
            continue
        m = DEC_RE.search(line)
        if m and m.group(1) == gid:
            dec.append({"ts": ts, "uid": m.group(3), "reason": m.group(4).strip()})
    human.sort(key=lambda x: x["ts"])
    bot.sort(key=lambda x: x["ts"])
    dec.sort(key=lambda x: x["ts"])
    return human, bot, dec


def norm(t: str) -> str:
    return PUNCT_RE.sub("", str(t or "")).lower()


def m1_share(human, bot):
    tot = len(human) + len(bot)
    return {"human": len(human), "bot": len(bot), "total": tot,
            "ratio": round(len(bot) / tot * 100, 1) if tot else 0.0}


def m2_bursts(human, bot, tight_win=13.0):
    """连发：bot 连发 ≥2 条且期间没有人类说话。"""
    events = [(e["ts"], "b") for e in human] + [(e["ts"], "m") for e in bot]
    events.sort()
    runs, cur, longest = [], 0, 0
    for _, kind in events:
        if kind == "m":
            cur += 1
            longest = max(longest, cur)
        else:
            if cur >= 2:
                runs.append(cur)
            cur = 0
    if cur >= 2:
        runs.append(cur)
    # 13 秒窗口内最多几条
    ts = [e["ts"] for e in bot]
    tight = 0
    for i, t in enumerate(ts):
        n = sum(1 for t2 in ts[i:] if t2 - t <= tight_win)
        tight = max(tight, n)
    return {"runs": len(runs), "run_sizes": runs, "longest": longest,
            "max_in_13s": tight, "bot_total": len(bot)}


def m3_unaddressed(dec):
    hit = [d for d in dec if not any(k in d["reason"] for k in ADDRESSED)]
    follow = [d for d in hit if "追问" in d["reason"]]
    return {"decisions": len(dec), "unaddressed": len(hit) - len(follow),
            "follow_window": len(follow), "addressed": len(dec) - len(hit)}


def m4_blind(human, bot, dec, window=20.0):
    """决定回的那条，触发消息是不是「非文本」/空。

    判定只看「同一个人的上一条消息」：拿全场最近一条会把别人刚发的图片
    算到这条头上（实测多算十几条）。
    """
    blind = 0
    kinds = []
    for d in dec:
        prev = [h for h in human if h["ts"] <= d["ts"] + 1 and h["uid"] == d["uid"]]
        if not prev:
            continue
        trig = prev[-1]
        if d["ts"] - trig["ts"] > window:
            continue
        if not norm(trig["text"]) or "<非文本>" in trig["text"]:
            blind += 1
            kinds.append(trig["text"] or "<空>")
    return {"blind_replies": blind, "kinds": kinds[:5]}


def m5_dupes(bot):
    seen, dup_sents, dup_msgs = {}, [], 0
    for b in bot:
        k = norm(b["text"])
        if not k:
            continue
        seen.setdefault(k, []).append(b)
    for k, items in seen.items():
        if len(items) >= 2:
            dup_sents.append({"text": items[0]["text"][:30], "n": len(items)})
            dup_msgs += len(items)
    dup_sents.sort(key=lambda x: -x["n"])
    return {"dup_sentences": len(dup_sents), "dup_messages": dup_msgs,
            "top": dup_sents[:8]}


def m6_follow(human, bot):
    """接话率：它说完之后有没有人接、有没有人跟着玩。

    分成三档，因为「120 秒内有人说话」在热群恒为真（实测 92%，没意义）：
      loose  = 60 秒内有下一条人类消息（只要有人说话就算）
      strict = 那条消息 60 秒内、且 @/引用它，或和它这句有 ≥2 字连续片段
      play   = 之后 3 条人类消息内有人用它说过的 2 字片段（跟着玩）
    """
    loose = strict = play = 0
    for b in bot:
        later = [h for h in human if h["ts"] > b["ts"]]
        if not later:
            continue
        nxt = later[0]
        if nxt["ts"] - b["ts"] > 60:
            continue
        loose += 1
        n = norm(b["text"])
        grams = {n[i:i + 2] for i in range(len(n) - 1)} if len(n) >= 2 else {n}
        hit = ("@" in nxt["text"] or "CQ:reply" in nxt["text"]
               or any(g and g in norm(nxt["text"]) for g in grams))
        if hit:
            strict += 1
        for h in later[:3]:
            if any(g and g in norm(h["text"]) for g in grams):
                play += 1
                break
    n = len(bot) or 1
    return {"sent": len(bot), "loose": loose, "strict": strict, "play": play,
            "loose_rate": round(loose / n * 100, 1),
            "strict_rate": round(strict / n * 100, 1),
            "play_rate": round(play / n * 100, 1),
            "window": "下一条 60 秒内 / 跟着玩看后 3 条"}


def turn_logs(db, t0, t1):
    """fish_turn_logs 侧的数，用来交叉核对（口径不同，只作参照）。"""
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        n = c.execute("SELECT COUNT(*) FROM fish_turn_logs WHERE ts>=? AND ts<?", (t0, t1)).fetchone()[0]
        empty = c.execute("SELECT COUNT(*) FROM fish_turn_logs WHERE ts>=? AND ts<? AND reply_text!='' AND user_text=''",
                          (t0, t1)).fetchone()[0]
        c.close()
        return {"turn_rows": n, "empty_user_with_reply": empty}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", required=True)
    ap.add_argument("--until", default="")
    ap.add_argument("--group", default=__import__("os").environ.get("FISH_GROUP_ID", ""))
    ap.add_argument("--unit", default="astrbot")
    ap.add_argument("--db", default=str(__import__("pathlib").Path.home() /
                                        "projects/astrbot/data/plugins/astrbot_plugin_fish/data/fish_memory.db"))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    y, m, d = (int(x) for x in args.day.split("-"))
    t0 = time.mktime((y, m, d, 0, 0, 0, 0, 0, -1))
    if args.until:
        hh, mm = (int(x) for x in args.until.split(":"))
        t1 = time.mktime((y, m, d, hh, mm, 0, 0, 0, -1))
    else:
        t1 = t0 + 86400

    rows = read_journal(args.day + " 00:00:00", args.day + " 23:59:59", args.unit)
    rows = [r for r in rows if t0 <= r[0] < t1]
    human, bot, dec = collect(rows, args.group)
    res = {
        "day": args.day, "until": args.until or "24:00", "group": args.group,
        "coverage": {
            "first_log": time.strftime("%H:%M:%S", time.localtime(rows[0][0])) if rows else "-",
            "last_log": time.strftime("%H:%M:%S", time.localtime(rows[-1][0])) if rows else "-",
        },
        "M1_share": m1_share(human, bot),
        "M2_burst": m2_bursts(human, bot),
        "M3_unaddressed": m3_unaddressed(dec),
        "M4_blind": m4_blind(human, bot, dec),
        "M5_dupes": m5_dupes(bot),
        "M6_follow": m6_follow(human, bot),
        "turn_logs": turn_logs(args.db, t0, t1),
    }
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    s = res["M1_share"]
    print("== %s %s 群 %s（日志覆盖 %s ~ %s）" % (args.day, res["until"], args.group,
                                                res["coverage"]["first_log"], res["coverage"]["last_log"]))
    print("M1 占比        %d / %d = %.1f%%（bot %d 条，人类 %d 条）"
          % (s["bot"], s["total"], s["ratio"], s["bot"], s["human"]))
    b = res["M2_burst"]
    print("M2 连发        %d 次（最长 %d 条，13 秒内最多 %d 条）%s"
          % (b["runs"], b["longest"], b["max_in_13s"], b["run_sizes"][:10] or ""))
    u = res["M3_unaddressed"]
    print("M3 非点名回复  %d / %d 次（追问窗口 %d；被点名 %d）"
          % (u["unaddressed"], u["decisions"], u["follow_window"], u["addressed"]))
    print("M4 图片/空消息 %d 次" % res["M4_blind"]["blind_replies"])
    dp = res["M5_dupes"]
    print("M5 24h 重复句  %d 句 / %d 条" % (dp["dup_sentences"], dp["dup_messages"]))
    for it in dp["top"]:
        print("               x%d  %s" % (it["n"], it["text"]))
    f = res["M6_follow"]
    print("M6 接话率      有人说话 %.1f%% / 真接上 %.1f%% / 跟着玩 %.1f%%（%s，%d 条）"
          % (f["loose_rate"], f["strict_rate"], f["play_rate"], f["window"], f["sent"]))
    print("参照 fish_turn_logs：%s" % res["turn_logs"])


if __name__ == "__main__":
    main()
