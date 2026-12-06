# -*- coding: utf-8 -*-
"""四道闸门修复后的行为测试。纯字符串，不连网络。

跑法：python3 scripts/test_gates_fix.py

覆盖：
1. 报障闸：纯文字放行、图片场景拦截
2. 复读闸：短词接梗放行、长句原样复读拦截
3. 上下文太薄闸：@Bot 短词调模型、无锚点指代仍追问
4. 抱怨豁免 + 同一轮追问
5. 被拦后的本地改写与复检（不改写就兜底，不静默）
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "astrbot_plugin"))

from astrbot_plugin_fish.fish_core import safety_guard as sg  # noqa: E402
from astrbot_plugin_fish.fish_core import repeat_guard as rg  # noqa: E402
from astrbot_plugin_fish.fish_core import composer as cp  # noqa: E402
from astrbot_plugin_fish.fish_core import complaint as cm  # noqa: E402
from astrbot_plugin_fish.fish_core import rewrite as rw  # noqa: E402

CFG = {"repeat_guard_enabled": True, "self_repeat_sim": 0.8, "self_repeat_short_chars": 8}
fail = 0
total = 0


def check(name, cond, detail=""):
    global fail, total
    total += 1
    if cond:
        print("PASS %-40s %s" % (name, detail))
    else:
        fail += 1
        print("FAIL %-40s %s" % (name, detail))


print("—— 1. 报障闸 ——")
# 纯文字场景必须放行（早前误杀的那句）
check("纯文字·本机配置放行",
      not sg.reports_blind("我这看不到本机配置，得你那边敲 #状态 才有", image_context=False))
check("纯文字·看不到文件放行",
      not sg.reports_blind("我看不到你发的那个文件", image_context=False))
check("纯文字·一片空白放行",
      not sg.reports_blind("我这脑子里一片空白", image_context=False))
# 图片场景必须拦
check("图片·我看不到图拦截",
      bool(sg.reports_blind("我看不到图", image_context=True)))
check("图片·这图我看不到拦截",
      bool(sg.reports_blind("这图我看不到", image_context=True)))
check("图片·一片空白拦截",
      bool(sg.reports_blind("一片空白", image_context=True)))
# 回复自己提到图：即使纯文字场景也拦
check("提到图·纯文字也拦",
      bool(sg.reports_blind("我看不到图", image_context=False)))
# 前四条正则（要求句中真有图）不受门控影响
check("图呢我这边空的·无门控也拦",
      bool(sg.reports_blind("图呢，我这边空的", image_context=False)))

print("\n—— 2. 复读闸 ——")
check("cpdd 接梗放行",
      not rg.check("催什么，cpdd先报身高体重", trigger="cpdd", recent=[], cfg=CFG)[0])
check("4 字黑话接梗放行",
      not rg.check("兄弟，yyds了", trigger="yyds", recent=[], cfg=CFG)[0])
check("长句原样复读拦截",
      rg.check("我电脑开机咋这么慢", trigger="我电脑开机咋这么慢", recent=[], cfg=CFG)[0])
check("长句原样搬回拦截",
      rg.check("我电脑开机咋这么慢啊", trigger="我电脑开机咋这么慢", recent=[], cfg=CFG)[0])
check("长句占主要部分拦截",
      rg.check("我电脑开机咋这么慢，是不是硬盘问题", trigger="我电脑开机咋这么慢",
               recent=[], cfg=CFG)[0])
check("长句只提一小部分放行",
      not rg.check("电脑开机慢一般是硬盘或者启动项，你查下任务管理器",
                   trigger="我电脑开机咋这么慢", recent=[], cfg=CFG)[0])
check("短句原样复读仍拦",
      rg.check("来了", trigger="来了", recent=[], cfg=CFG)[0])

print("\n—— 3. 上下文太薄闸 ——")
check("@Bot cpdd 调模型", cp.timeline_is_thin([], "[At:3778339604] cpdd") == "")
check("cpdd 调模型", cp.timeline_is_thin([], "cpdd") == "")
check("现在时间 调模型", cp.timeline_is_thin([], "现在时间") == "")
check("本机配置 调模型", cp.timeline_is_thin([], "本机配置") == "")
check("无锚点指代 仍 empty", cp.timeline_is_thin([], "那个呢") == "empty")
check("刚才那个 仍 empty", cp.timeline_is_thin([], "刚才那个") == "empty")
check("纯标点 仍 empty", cp.timeline_is_thin([], "。。。") == "empty")
check("纯 @ 无文字 仍 empty", cp.timeline_is_thin([], "[At:3778339604]") == "empty")
check("纯表情 仍 empty", cp.timeline_is_thin([], "😂") == "empty")
check("单条接不上 仍 thin", cp.timeline_is_thin(["甲：明天考试"], "这个显卡多少钱") == "thin")

print("\n—— 4. 抱怨豁免 ——")
check("真受不了了 豁免", cm.is_complaint("真受不了了"))
check("换个模型又能改出问题 豁免", cm.is_complaint("换个模型又能改出问题"))
check("你又不说话 豁免", cm.is_complaint("你又不说话"))
check("你跟个傻子一样 豁免", cm.is_complaint("你跟个傻子一样"))
check("怎么不理人 豁免", cm.is_complaint("怎么不理人"))
check("纯脏话无指向 不豁免", not cm.is_complaint("奶奶个勾八腿的"))
check("今天真累 不豁免", not cm.is_complaint("今天真累"))
check("这游戏真垃圾 不豁免", not cm.is_complaint("这游戏真垃圾"))
check("无意义连发 不豁免", not cm.is_complaint("111"))
check("cpdd 不豁免", not cm.is_complaint("cpdd"))
check("空串 不豁免", not cm.is_complaint(""))

print("\n—— 5. 被拦后改写与复检 ——")
# 报障闸：改写后必须复检通过
_hit = sg.reports_blind("我看不到图，你重发一下", image_context=True)
_new = rw.drop_hit("我看不到图，你重发一下", _hit) if _hit else ""
check("报障改写有结果", bool(_new), repr(_new))
check("报障改写后复检通过",
      bool(_new) and not sg.reports_blind(_new, image_context=True))
# 残句必须放弃（返回空串，调用方发兜底）
check("整句自曝 放弃改写", rw.drop_hit("这图我看不到", "图我看不到") == "")
check("只剩自曝 放弃改写", rw.drop_hit("我看不到", "我看不到") == "")
check("一片空白 放弃改写", rw.drop_hit("一片空白", "一片空白") == "")
# 复读闸：摘掉原句后要通顺
_new2 = rw.de_echo("我电脑开机咋这么慢，是不是硬盘问题", "我电脑开机咋这么慢")
check("复读改写有结果", bool(_new2), repr(_new2))
check("复读改写后复检通过",
      bool(_new2) and not rg.check(_new2, trigger="我电脑开机咋这么慢", recent=[], cfg=CFG)[0])
check("整句复读 放弃改写", rw.de_echo("我电脑开机咋这么慢", "我电脑开机咋这么慢") == "")
check("短句复读 放弃改写", rw.de_echo("来了", "来了") == "")
# 改写结果不许是残句
check("改写不留标点壳", rw.drop_hit("我看不到图，", "我看不到图") == "")
check("改写不留逗号开头", rw.de_echo("我电脑开机咋这么慢，", "我电脑开机咋这么慢") == "")

print("\n%d 个用例，失败 %d" % (total, fail))
sys.exit(1 if fail else 0)
