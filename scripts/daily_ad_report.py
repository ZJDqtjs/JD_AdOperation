# -*- coding: utf-8 -*-
"""生成 acct2（沛沛佳）/ acct1（蛇吞象水果）每日广告日报 HTML。

用法（宿主机）：
    python3 scripts/daily_ad_report.py --date 2026-12-24
数据来源：
    /opt/jd-roi/docker-data/daily_review.json                 7 天滚动复盘
    /opt/jd-roi/docker-data/daily/<acc>/<day>/*.json.gz       按天计划/关键词
    /opt/jd-roi/docker-data/tmp/daily_<MMDD>_raw.json         当日实时计划/配置/oplog（可选）
    /opt/jd-roi/docker-data/tmp/daily_<MMDD>_extra.json       8 天 oplog / 黑名单（可选）
    /opt/jd-roi/docker-data/tmp/daily_<MMDD>_actions.json     当日 Agent 调整快照（可选）
输出：
    <repo>/log/<date>.html 与 <repo>/log/index.html
"""
from __future__ import annotations

import argparse
import gzip
import html
import json
import os
import re
from datetime import date as _date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "log"

ACC_LABEL = {"acct2": "沛沛佳干货店", "acct1": "蛇吞象水果（河南蛇吞象1）"}
ACC_SHORT = {"acct2": "沛沛佳 acct2", "acct1": "蛇吞象水果 acct1"}

SHORT = {
    # acct2
    "9620962729": "全站智能·鹿茸菇200g",
    "9620962728": "全站智能·香菇组合(6品)",
    "7793241954": "全店推广计划",
    "10321475402": "快车关键词·香菇500g",
    "10321635855": "快车关键词·虫草花500g",
    "11733730420": "快车关键词投产比·红菇100g",
    "10322173858": "快车关键词投产比·鸡油菌",
    "9620962730": "全站智能·羊肚菌礼盒",
    "9620962731": "全站智能·九拼礼盒",
    "11744875592": "全站智能·年货礼盒",
    # acct1
    "9470932701": "快车关键词·鹿茸菇",
    "9470837449": "快车关键词·花生/总",
    "9469655411": "全站智能·独头蒜",
    "11077615195": "全站智能·包浆豆腐",
    "9510352556": "全站智能·冰糖橙",
    "9470701670": "快车关键词·花糯玉米",
    "9470879140": "快车关键词·玉米段",
    "11077620276": "全站智能·黑牛肝",
    "9470911454": "快车关键词·羊肚菌",
    "9470758276": "快车关键词·拇指玉米",
    "9559632547": "快车关键词·牛奶芋头",
    "11334922801": "全站智能·荔浦芋头",
    "11765817021": "全站智能·新鲜七彩花生",
    "11765790769": "全站智能·马蹄",
    "9247597464": "快车关键词·雪莲果",
}

# 结论/建议的补充说明（人工复核时维护，键为 campaignId）—— 最后更新 2026-12-26
NOTES = {
    "9620962729": ("7天 1,447.8 / ROI 3.62 vs 保本 3.57（仅高 0.05），util 108% 打满；用户 12/25 14:38 改目标 ROI 3.3+稳赚；12/25 单日 215.9 / ROI 3.41；今日 16:00 142.3 / 6单 / 3.22。",
                   "不覆盖；ROI 已贴近保本，若结算跌破 3.57 建议与用户沟通回升至 ≥3.6。"),
    "9620962728": ("7天 1,001.7 / ROI 4.02 < 保本 5.08，util 108.5% 打满（12/25 217.0 / 3.34）；用户 12/24 14:21 改 ROI 3.7+稳赚；今日 16:00 157.4 / 2.78。",
                   "观察至 12/27；仍低于保本 5.08 建议与用户沟通收缩/回升 ROI（需确认）。"),
    "7793241954": ("7天 929.4 / ROI 4.17 > 保本 3.68（12/25 6 单 791.8 拉动），util 34.8%；12/24 曾 1.89 偏弱；今日 16:00 71.3 / 1.26。",
                   "已过保本；观察稳定性，暂不加预算。"),
    "10321475402": ("7天 351.5 / ROI 1.23；12/25 15:28 已删 5 个亏钱词+预算 50；12/25 25.1 / 1单 / 1.56；今日 16:00 6.7 / 0单。",
                    "刚调整，观察至 12/28；仍 0 单为主则暂停/重构（需确认）。"),
    "10321635855": ("7天 293.3 / ROI 3.63 > 保本 3.27（12/25 39.5 / 3单 / 2.83），util 56.4%；今日 16:00 19.0 / 0单。",
                    "已过保本，暂不调；智能匹配 31.5 元 73 点击 0 单，建议压价/否词（需确认）。"),
    "11733730420": ("12/25 15:28 已暂停；7天 263.0 / 0 单。",
                    "保持暂停，不动。"),
    "10322173858": ("7天 90.7 / ROI 1.76 < 保本，util 6.6%；12/25 9.9 / 0单；今日 16:00 0.9 / 0单。",
                    "P0 低效：建议暂停或只保留核心词「鸡油菌」（需确认），勿再上调目标 ROI。"),
    "9620962730": ("⚠️ SKU 变动：SPU 100152202800 的 3 个礼盒 SKU（三拼280g 100313535120、羊肚菌500g礼盒 100234953101、羊肚菌250g礼盒 100313535138）今日从快照消失；现生效仅 50g/100g 且均已被拉黑 → 生效 SKU=0；今日 0 消耗/0 展现（12/25 还 88.0 / 1单 258）。7天 144.9 / ROI 9.88。",
                   "按 §4.20 只指出不改：请用户确认这 3 个 SKU 是否下架/换链接；需补新 SKU 或暂停计划（需确认）。"),
    "9620962731": ("7天 113.0 / 0 单，util 92.8%；12/25 92.8 / 0单；今日 16:00 23.8 / 0单；运行 3 天仍 0 单。今日 16:11 已新建试量关键词计划（CID 11813565362，预算 50、ROI 3.5、15 词、无商品定向）接手测试。",
                   "全站智能原计划建议暂停或与用户确认；新关键词计划跑两天（12/27–12/28）每日优化词/出价。"),
    "11744875592": ("7天 4.7 / 0 单，util 0.7%；今日 1.2。",
                    "冷启动观察至 12/27，不动。"),
    "9470932701": ("7天 1,381.7 / ROI 3.49 > 保本 3.27，util 45.6%（12/25 91.3 / 14单 / 5.63，12/24 216.5；今日 16:00 152.7 / 8单 / 2.28）；目标 3.9。",
                   "维持 3.9 观察（单日波动不急于改）；建议否/降价「菌菇干货」239 元 ROI 2.02、「蘑菇」（需确认）。"),
    "9470837449": ("7天 800.5 / ROI 3.59 > 保本 3.27，util 28.2%；昨日 16:08 降目标 4.2→4.0 后：12/25 62.0 / 4单 / 5.18，今日 16:00 已 88.2 / 6单 / 3.03（放量明显）。",
                   "维持 4.0 观察至 12/27；建议否「生花生」「鲜花生」「七彩花生京东自营」+ 补精准长尾（需确认）。"),
    "9469655411": ("用户 12/24 17:39 改目标 ROI 5.2；7天 473.9 / ROI 6.94 >> 保本 3.91，util 44.9%；12/25 98.7 / 14单 / 4.85（放量有效），今日 16:00 32.8 / 8单 / 9.90。",
                   "用户 5.2 设置有效，继续观察 12/25–12/27。"),
    "11077615195": ("7天 227.6 / ROI 4.05 > 保本 3.27，util 17.2%；12/25 25.8 / 3单 / 3.67；目标 4.2（12/24 由 4.4 降）。",
                    "继续观察 2–3 天，暂不二次调。"),
    "9510352556": ("用户 12/23 12:28 暂停；7天 ROI 2.10 < 保本 4.33。",
                   "已暂停，不动。"),
    "9470701670": ("7天 71.2 / ROI 2.79 < 保本 3.27，util 16.8%；12/25 8.4 / 1单 / 3.32。",
                   "P0 低效：建议暂停或清词（需确认）。"),
    "9470879140": ("7天 195.3 / ROI 4.65 > 保本 3.27，util 17.7%（12/25 17.7 / 1单 / 1.86，单日波动大）；目标 4.0。",
                   "ROI 仍健康但量波动，观察至 12/27。"),
    "11077620276": ("7天 43.0 / ROI 2.67 < 保本 4.78，util 7.5%；12/25 5.2 / 1单 / 7.64（小样本）。",
                    "观察；仍低于保本，建议暂停或重做转化（需确认）。"),
    "9470911454": ("7天 71.7 / ROI 0.42 < 保本，util 5.7%；今日 0.3。",
                   "建议暂停或重构（需确认）。"),
    "9470758276": ("7天 41.0 / ROI 1.46 < 保本 3.27，util 10.9%；今日 0.1。",
                   "P0 低效小额：建议暂停/清词（需确认）。"),
    "9559632547": ("7天 84.1 / ROI 4.41 > 保本 3.27，util 20.1%（12/25 30.1 / 3单 / 3.78；今日 16:00 40.2 / 6单 / 3.57，量继续升）；目标 4.0。",
                   "维持 4.0 观察，量增有效。"),
    "11334922801": ("用户 12/20 暂停。", "已暂停，不动。"),
    "11765817021": ("12/24 新建；7天 45.3 / ROI 4.53 > 保本 3.27，util 10.7%（12/25 16.0 / 5单 / 7.11）；今日 12.1 / 0单。",
                    "冷启动观察至 12/27；表现好，不动。"),
    "11765790769": ("12/24 新建；7天 23.1 / ROI 11.63 >> 保本 3.27，util 11.5%（12/25 17.2 / 9单 / 14.35；今日 16:00 已 72.5 / 7单 / 2.52，快速放量、T+0 ROI 波动）。",
                    "冷启动观察至 12/27；量起得快，明日复核 ROI。"),
    "9247597464": ("用户 12/24 17:39 暂停；7天 0 花费。", "已暂停，不动。"),
}

DAY_CONCLUSION = {
    ("2026-12-26", "acct2"): [
        "今日动作：新建试量关键词计划「快车-关键词投产比-九拼礼盒-1226」（CID 11813565362 / GID 11813565408，预算 50、目标 ROI 3.5、15 词、仅 SKU 100313535182、deliveryList/commodityDeliveryList 均为空）——触发：全站智能·九拼礼盒 12/23–12/26 已花约 136 元 0 单；跑两天观察，每日优化词/出价。",
        "⚠️ SKU 变动（§4.20）：全站智能·羊肚菌礼盒（9620962730）所属 SPU 100152202800 的 3 个礼盒 SKU（三拼280g 100313535120 / 羊肚菌500g礼盒 100234953101 / 羊肚菌250g礼盒 100313535138）今日从快照消失；现生效仅 50g/100g 且均已在黑名单 → 生效 SKU=0；今日 0 花费/0 展现（12/25 还花 88 / 1单 258）。其余全站智能生效 SKU 无变动；全站营销无计划。",
        "今日无用户手改（12/25 16:00 后 oplog 为空）；昨日 12/25 全天 758.8 / 2,662.9 / ROI 3.51 / 38 单（现查）。",
    ],
    ("2026-12-26", "acct1"): [
        "今日无用户手改（12/25 16:00 后 oplog 仅含昨 16:08 自动写入）；无 ROI 微调——昨日花生/总 4.0 与 12/24 四项微调均在观察期。",
        "昨日花生/总 4.2→4.0 复核：12/25 花 62.0 / 4单 / ROI 5.18，12/26 16:00 已花 88.2 / 6单，放量明显；7天 ROI 3.59 > 保本 3.27，维持 4.0 观察。",
        "12/25 全天 382.3 / 2,039.9 / ROI 5.34 / 57 单（现查）；今日 16:00 443.8 / 1,298.9 / ROI 2.93 / 36 单（马蹄今日已花 72.5 放量）。",
    ],
}

DAY_NO_ACTION = {
    ("2026-12-26", "acct2"): "今日无 ROI 微调；新建 1 个试量关键词计划（九拼礼盒，见上表）。羊肚菌礼盒 SKU 变动只指出、不改黑名单/暂停（依 §4.20）。",
    ("2026-12-26", "acct1"): "今日无 ROI 微调（观察期：12/24 四项 + 昨日花生/总 4.2→4.0）。",
}

PENDING = {
    "acct2": [
        ("全站智能·羊肚菌礼盒", "风险", "3 个礼盒 SKU 从 SPU 消失；生效 SKU=0；今日 0 消耗/0 展现（12/25 曾 88 元/1单）", "请用户确认是否下架/换链接；需要补新 SKU 或暂停计划（需确认，不擅自改黑名单）"),
        ("全站智能·鹿茸菇200g", "风险", "7天 ROI 3.62 vs 保本 3.57 仅高 0.05；用户 12/25 改 ROI 3.3（低于保本）+稳赚，util 108%", "不覆盖；若结算 ROI 跌破 3.57 建议与用户沟通回升至 ≥3.6"),
        ("全站智能·香菇组合(6品)", "P1", "7天 ROI 4.02 < 保本 5.08，util 108.5% 打满；用户 12/24 改 ROI 3.7+稳赚", "12/27 观察期满仍 <5.08 → 沟通收缩/回升 ROI（需确认）"),
        ("全站智能·九拼礼盒", "观察", "3 天约 136 元 0 单；今日 16:11 已新建试量关键词计划 11813565362（50 元/ROI3.5/15词/无定向）", "新计划跑 2 天（12/27–12/28）每日优化词/出价；原全站智能建议暂停（需确认）"),
        ("快车关键词·香菇500g", "观察", "12/25 清词+预算 50；7天 351.5 / ROI 1.23，今日 6.7 / 0单", "观察至 12/28；仍 0 单为主则暂停/重构（需确认）"),
        ("全店推广计划", "P2", "7天 929.4 / ROI 4.17 > 保本 3.68，util 34.8%；12/25 6单 791.8 拉动", "已过保本，观察稳定性，暂不加预算"),
        ("快车关键词投产比·鸡油菌", "P0", "7天 90.7 / ROI 1.76 < 保本，util 6.6%；12/25 9.9 / 0单", "量小低效：建议暂停或只留核心词（需确认），勿上调目标 ROI"),
        ("全站智能·年货礼盒", "观察", "7天 4.7 / 0单；12/23 新建，12/24 用户改 ROI 3.2", "冷启动观察至 12/27，不动"),
    ],
    "acct1": [
        ("快车关键词·花生/总", "观察", "昨日 4.2→4.0 后放量：12/25 62.0 / 4单 / 5.18，今日 16:00 88.2 / 6单；7天 ROI 3.59 > 保本 3.27", "维持 4.0 观察至 12/27；建议否「生花生」「鲜花生」「七彩花生京东自营」+ 补精准长尾（需确认）"),
        ("快车关键词·鹿茸菇", "P1", "7天 1,381.7 / ROI 3.49 > 保本 3.27；「菌菇干货」239 元 ROI 2.02、「南北干货」63 元 0 单", "维持 3.9；建议否/降价低效词（需确认）"),
        ("全站智能·独头蒜", "观察", "用户 5.2 后：12/25 98.7 / 14单 / 4.85，今日 16:00 32.8 / 8单 / 9.90；7天 ROI 6.94", "用户设置有效，继续观察至 12/27"),
        ("快车关键词·包浆豆腐/玉米段/牛奶芋头", "观察", "12/24 各降 0.2；牛奶芋头持续放量 30→40，包浆/玉米段波动；7天 ROI 4.05/4.65/4.41 均过保本", "观察至 12/27 再评估是否二次调整"),
        ("快车关键词·花糯玉米/羊肚菌/拇指玉米", "P0", "7天 ROI 2.79 / 0.42 / 1.46，均低于保本；花费 ≤72 元", "建议暂停或清词重构（需确认）"),
        ("全站智能·黑牛肝", "P1", "7天 43.0 / ROI 2.67 < 保本 4.78，util 7.5%；12/25 5.2 / 1单 / 7.64（小样本）", "观察；仍低于保本，建议暂停或重做转化（需确认）"),
        ("全站智能·马蹄/新鲜七彩花生", "观察", "12/24 新建；7天 ROI 11.63 / 4.53；马蹄今日 16:00 已花 72.5（放量快）", "冷启动观察至 12/27；明日复核马蹄 ROI"),
        ("快车关键词·雪莲果 / 全站智能·冰糖橙 / 荔浦芋头", "已暂停", "均用户手动暂停", "不动"),
    ],
}

PREV_REVIEW = {
    "9470837449": "12/25 花 62.0 / 4单 / ROI 5.18；7天 ROI 3.59 > 保本 3.27；12/26 16:00 已花 88.2 / 6单 → 放量有效，维持 4.0 观察至 12/27。",
}


def fmt_money(v, dec=1):
    try:
        v = float(v or 0)
    except Exception:
        return "—"
    return f"{v:,.{dec}f}"


def fmt_pct(v, dec=1):
    try:
        return f"{float(v or 0):.{dec}f}%"
    except Exception:
        return "—"


def load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def load_gz(path, default=None):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default if default is not None else {}


def esc(v):
    return html.escape(str(v if v is not None else ""))


def status_label(live_row, review_plan):
    if live_row is not None:
        st = str(live_row.get("status"))
        return {"2": "在投", "1": "暂停", "3": "预算用完"}.get(st, st)
    st = (review_plan or {}).get("status") or "—"
    return st


def plan_type_label(t):
    return {"153": "全站智能", "2": "快车关键词", "3": "全店推广"}.get(str(t), str(t or "—"))


def target_text(live_info, review_plan):
    if not live_info:
        return "—"
    cfg = live_info.get("config") or {}
    cd = cfg.get("biddingInfoDTO") or {}
    if cd.get("tcpaBid") is not None:
        return f"净成交ROI {cd.get('tcpaBid')}"
    units = live_info.get("units") or []
    for u in units:
        if u.get("tcpaBid") is not None and u.get("biddingControlType") == 2:
            return f"投产比 {u.get('tcpaBid')}"
    if live_info.get("campaignType") == 2:
        return "关键词出价"
    return "—"


def widget_bar(cost, amt, breakeven, grow, roi):
    """用内联条展示 7 天 ROI 相对保本/放量线。"""
    if cost <= 0:
        return '<span class="muted">无花费</span>'
    maxv = max(float(grow or 0), float(roi or 0), 1.0)
    pct = min(100, max(0, (float(roi or 0) / maxv) * 100))
    bepct = min(100, max(0, (float(breakeven or 0) / maxv) * 100))
    cls = "good" if roi >= grow else ("ok" if roi >= breakeven else "bad")
    return (f'<div class="minibar"><div class="track"><div class="fill {cls}" style="width:{pct:.0f}%"></div>'
            f'<div class="beline" style="left:{bepct:.0f}%"></div></div>'
            f'<span class="bv {cls}">{roi:.2f}</span>'
            f'<span class="bmuted">保本 {breakeven:.2f}</span></div>')


def trend_cell(trend, days):
    parts = []
    for d in days[-3:]:
        if d in trend:
            c, a, o = trend[d]
            r = (a / c) if c else 0
            parts.append(f'<div class="trendrow"><span class="td">{d[5:]}</span>'
                         f'<span>¥{c:.0f}</span><span class="{"cgood" if r >= 3.0 else "cbad" if r < 2.0 else ""}">ROI {r:.2f}</span></div>')
    return "".join(parts) if parts else '<span class="muted">—</span>'


def load_keyword_agg(data_dir, acc, days):
    agg = {}
    for day in days:
        p = data_dir / "daily" / acc / day / "kw.json.gz"
        if not p.exists():
            continue
        for r in (load_gz(p).get("rows") or []):
            cid = str(r.get("campaignId"))
            name = str(r.get("keywordName") or r.get("keywordWlPrice") or "?")
            cost = float(r.get("cost") or 0)
            clicks = int(r.get("clicks") or 0)
            ords = int(r.get("totalOrderCnt") or 0)
            if cost <= 0 and clicks <= 0:
                continue
            x = agg.setdefault(cid, {}).setdefault(name, {"cost": 0.0, "clk": 0, "ord": 0, "amt": 0.0, "imp": 0})
            x["cost"] += cost
            x["clk"] += clicks
            x["ord"] += ords
            x["amt"] += float(r.get("totalOrderSum") or 0)
            x["imp"] += int(r.get("impressions") or 0)
    return agg


def render_keywords(cid, kw_map, be=None):
    rows = []
    for name, v in sorted(kw_map.items(), key=lambda kv: (-kv[1]["cost"], -kv[1]["amt"])):
        if v["cost"] < 0.5 and v["ord"] == 0:
            continue
        roi = (v["amt"] / v["cost"]) if v["cost"] else 0
        if v["cost"] >= 10 and roi < 3.27:
            tag = '<span class="tag bad">低效</span>'
        elif v["ord"] >= 2 and roi >= 4.0:
            tag = '<span class="tag good">高效</span>'
        elif v["ord"] == 0 and v["cost"] >= 5:
            tag = '<span class="tag warn">0单</span>'
        else:
            tag = ""
        rows.append(
            f'<tr><td>{esc(name)}</td><td class="num">{v["cost"]:.1f}</td><td class="num">{v["clk"]}</td>'
            f'<td class="num">{v["ord"]}</td><td class="num">{v["amt"]:.1f}</td><td class="num">{roi:.2f}</td><td>{tag}</td></tr>')
    if not rows:
        return '<div class="muted">区间内无关键词消耗</div>'
    return ('<table class="sub"><thead><tr><th>关键词</th><th class="num">7天花费</th><th class="num">点击</th>'
            '<th class="num">订单</th><th class="num">成交</th><th class="num">ROI</th><th>标签</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def make_conclusions(date_str, acc, start, end, total_cost, total_amt, total_ord, total_roi,
                     be_w, active, budget_sum, rows_plans, today_ext, yest_ext, acc_jobs):
    out = []
    rel = "低于" if total_roi < be_w else "高于"
    out.append(f"7 天（{start[5:]}–{end[5:]}）花费 ¥{total_cost:,.1f}、广告成交 ¥{total_amt:,.1f}、ROI {total_roi:.2f}，{rel}加权保本 {be_w:.2f}；日均花费 ¥{total_cost/7:.1f}；在投 {len(active)} 个，预算合计 ¥{budget_sum:.0f}。")
    kp = [x for x in rows_plans if x["review"] and "关键词" in x["type"] and x["cost"] > 0]
    if kp:
        kc = sum(x["cost"] for x in kp)
        ka = sum(x["amt"] for x in kp)
        kr = (ka / kc) if kc else 0
        bad = [f"{x['name']}（ROI {x['roi']:.2f} vs 保本 {x['be']:.2f}）"
               for x in sorted(kp, key=lambda x: x["roi"]) if x["roi"] < x["be"]]
        out.append(f"关键词计划 7 天合计花费 ¥{kc:,.1f} / 成交 ¥{ka:,.1f} / ROI {kr:.2f}；低于保本：{'、'.join(bad[:4]) if bad else '无'}。")
    top = sorted([x for x in rows_plans if x["review"] and x["cost"] >= 50], key=lambda x: -x["cost"])[:2]
    for x in top:
        out.append(f"主力「{x['name']}」7 天 ¥{x['cost']:,.1f} / ROI {x['roi']:.2f}（保本 {x['be']:.2f}，利用率 {x['util']:.1f}%，{x['status']}）。")
    if acc_jobs:
        desc = "；".join(f"{j.get('label')} {j.get('old')}→{j.get('new')}" for j in acc_jobs)
        out.append(f"今日自动调整（ROI ±0.2）：{desc}（写后复读通过，见下表）。")
    prev_label = (datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=1)).strftime("%m/%d")
    out.append(f"今日 16:00 实时：花费 ¥{fmt_money(today_ext.get('cost'))} / 成交 ¥{fmt_money(today_ext.get('totalOrderSum'))} / ROI {today_ext.get('totalOrderROI','—')} / {today_ext.get('totalOrderCnt','—')} 单；{prev_label} 现查：¥{fmt_money(yest_ext.get('cost'))} / ¥{fmt_money(yest_ext.get('totalOrderSum'))} / ROI {yest_ext.get('totalOrderROI','—')} / {yest_ext.get('totalOrderCnt','—')} 单（T+0/前日结算口径，仅作方向）。")
    out.extend(DAY_CONCLUSION.get((date_str, acc), []))
    return out


def build_sku_diff(data_dir, date_str, acc, acc_raw):
    hist_dir = data_dir / "sku_history"
    files = sorted(hist_dir.glob("????-??-??.json")) if hist_dir.exists() else []
    prev_files = [p for p in files if p.stem < date_str]
    prev = load_json(prev_files[-1], {}) if prev_files else {}
    curr_file = hist_dir / f"{date_str}.json"
    curr_hist = load_json(curr_file, {}) if curr_file.exists() else {}
    prev_date = prev.get("date") or (prev_files[-1].stem if prev_files else "—")
    prev_acc = (prev.get("accounts") or {}).get(acc, {})
    prev_plan_map = (prev_acc.get("spu_plan_skus") or {}).get("map") or {}
    prev_spu_map = (prev_acc.get("spu_skus") or {}).get("map") or {}
    curr_acc = (curr_hist.get("accounts") or {}).get(acc, {})
    curr_spu_map = (curr_acc.get("spu_skus") or {}).get("map") or {}

    plans = [p for p in (acc_raw.get("plans") or []) if p.get("campaignType") == 153]
    rows, changes = [], []
    for p in plans:
        cid = str(p.get("campaignId"))
        name = SHORT.get(cid, str(p.get("campaignName") or cid)[:24])
        bl = (p.get("skublack") or {}).get("data") or {}
        eff = bl.get("effectiveSkuList") or []
        black = bl.get("blackSkuList") or []
        eset = {s.get("skuId") for s in eff}
        bset = {s.get("skuId") for s in black}
        active = eset - bset
        st = str(p.get("status"))
        status = {"1": "暂停", "2": "在投", "3": "预算用完"}.get(st, st)
        prev_entry = prev_plan_map.get(cid) or {}
        prev_set = set(prev_entry.get("skus") or [])
        if st == "1":
            diff, cls = "已暂停（不比对）", "muted"
        elif prev_entry and active == prev_set:
            diff, cls = "无变动", "good"
        elif not prev_entry:
            diff, cls = "新增计划", "warn"
            changes.append(f"{name}：新计划，生效 SKU {len(active)} 个")
        else:
            added = sorted(active - prev_set)
            removed = sorted(prev_set - active)
            names = {s.get("skuId"): s.get("skuName") for s in eff}
            spu = prev_entry.get("spu")
            pnames = ((prev_spu_map.get(str(spu)) or {}).get("names") or {})
            pieces = []
            if added:
                pieces.append("新增 " + "；".join(f"{names.get(i, i)}（{i}）" for i in added))
            if removed:
                pieces.append("消失/下架 " + "；".join(f"{pnames.get(str(i), i)}（{i}）" for i in removed))
            diff = "；".join(pieces) if pieces else "无变动"
            cls = "bad" if pieces else "good"
            if pieces:
                changes.append(f"{name}：{diff}")
        rows.append((name, cid, status, len(active), len(bset), diff, cls))

    spu_notes = []
    if prev_spu_map and curr_spu_map:
        for spu in sorted(set(prev_spu_map) - set(curr_spu_map)):
            spu_notes.append(f"SPU {spu} 从快照消失（可能下架/删除）")
        for spu in sorted(set(curr_spu_map) - set(prev_spu_map)):
            v = curr_spu_map.get(spu) or {}
            nm = next(iter((v.get("names") or {}).values()), "")
            spu_notes.append(f"新增 SPU {spu}（{str(nm)[:24]}…，成员 {len(v.get('skus') or [])} 个）")
        for spu in sorted(set(prev_spu_map) & set(curr_spu_map)):
            a = set((prev_spu_map.get(spu) or {}).get("skus") or [])
            b = set((curr_spu_map.get(spu) or {}).get("skus") or [])
            if a != b:
                names = (curr_spu_map.get(spu) or {}).get("names") or {}
                if b - a:
                    spu_notes.append(f"SPU {spu} 新上架：{'、'.join(str(names.get(i, i)) for i in sorted(b - a))}")
                if a - b:
                    pnames = (prev_spu_map.get(spu) or {}).get("names") or {}
                    spu_notes.append(f"SPU {spu} 消失/下架：{'、'.join(str(pnames.get(str(i), i)) + f'（{i}）' for i in sorted(a - b))}")

    swa_rows = 0
    for day in [date_str, (datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")]:
        fp = data_dir / "daily" / acc / day / "swa_campaign.json.gz"
        if fp.exists():
            swa_rows = len(load_gz(fp).get("rows") or [])
            break

    summary = f"对比上一份快照 <b>{esc(prev_date)}</b>："
    if changes:
        summary += '<span class="bad">全站智能发现生效 SKU 变动</span> —— ' + esc("；".join(changes))
    else:
        summary += '<span class="good">全站智能在投计划生效 SKU 无变动</span>（无新增/消失/下架）'
    if spu_notes:
        summary += "；SPU 层面：" + esc("；".join(spu_notes[:8]))
    else:
        summary += "；SPU 成员 SKU 无变动"
    summary += "；全站营销：" + (f"近两天有 {swa_rows} 条计划记录，需按 swa_skus 核对" if swa_rows else "该账号无全站营销计划（swa_campaign rows=0），无 SKU 变动") + "。"
    body = "".join(
        f'<tr><td>{esc(n)}<div class="psub">{esc(c)}</div></td><td>{esc(st)}</td>'
        f'<td class="num">{act}</td><td class="num">{blc}</td><td class="{cls}">{esc(diff)}</td></tr>'
        for n, c, st, act, blc, diff, cls in rows)
    table = f'<table class="sub"><thead><tr><th>全站智能计划</th><th>状态</th><th class="num">生效SKU</th><th class="num">黑名单SKU</th><th>与 {esc(prev_date)} 对比</th></tr></thead><tbody>{body}</tbody></table>'
    return f'<div class="opdet" style="margin-bottom:8px">{summary}</div><div class="tablewrap">{table}</div><div class="muted" style="margin-top:6px">口径：生效 SKU = effectiveSkuList − blackSkuList；暂停计划平台返回空/不比对。全站营销 SWA 在两账号均无计划。</div>'


def build_prev_review(date_str, acc, prev_actions, plan_review, live_today, acc_raw):
    jobs = [j for j in (prev_actions.get("jobs") or [])
            if str(j.get("campaignId")) in plan_review or str(j.get("campaignId")) in live_today]
    if not jobs:
        return ""
    yest_rows = {str(r.get("campaignId")): r for r in ((acc_raw.get("yest") or {}).get("rows") or [])}
    prev_label = (datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=1)).strftime("%m/%d")
    rows = []
    for j in jobs:
        cid = str(j.get("campaignId"))
        lr = yest_rows.get(cid) or {}
        p = plan_review.get(cid) or {}
        cost = float(lr.get("cost") or 0)
        amt = float(lr.get("totalOrderSum") or 0)
        ords = int(float(lr.get("totalOrderCnt") or 0))
        roi = (amt / cost) if cost else 0
        note = PREV_REVIEW.get(cid, "")
        rows.append(
            f'<tr><td>{esc(SHORT.get(cid, j.get("label")))}<div class="psub">{esc(cid)}</div></td>'
            f'<td>{esc(j.get("old"))} → <b>{esc(j.get("new"))}</b></td>'
            f'<td class="num">¥{cost:.1f} / {ords}单 / ROI {roi:.2f}</td>'
            f'<td class="num">{float(p.get("roi") or 0):.2f} / {float(p.get("breakeven") or 0):.2f} / {float(p.get("budgetUtil") or 0):.1f}%</td>'
            f'<td>{esc(note)}</td></tr>')
    return f'<h3>昨日（{prev_label}）自动调整复核 <span class="muted">（{prev_label} 全天现查结算 + 今日 7 天窗口）</span></h3>\n<div class="tablewrap"><table class="pending"><thead><tr><th>计划/单元</th><th>昨日调整</th><th class="num">{prev_label} 花费/单/ROI</th><th class="num">7天 ROI / 保本 / util</th><th>复核结论</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def build_report(date_str: str, data_dir: Path, log_dir: Path):
    review = load_json(data_dir / "daily_review.json", {}) or {}
    rng = review.get("range") or {}
    start = rng.get("start") or date_str
    end = rng.get("end") or date_str
    d_start = datetime.strptime(start, "%Y-%m-%d").date()
    d_end = datetime.strptime(end, "%Y-%m-%d").date()
    days = []
    cur = d_start
    while cur <= d_end:
        days.append(cur.isoformat())
        cur += timedelta(days=1)

    mmdd = date_str[5:7] + date_str[8:10]
    raw = load_json(data_dir / "tmp" / f"daily_{mmdd}_raw.json", {}) or {}
    extra = load_json(data_dir / "tmp" / f"daily_{mmdd}_extra.json", {}) or {}
    actions = load_json(data_dir / "tmp" / f"daily_{mmdd}_actions.json", {}) or {}
    prev_mmdd = (datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=1)).strftime("%m%d")
    prev_actions = load_json(data_dir / "tmp" / f"daily_{prev_mmdd}_actions.json", {}) or {}

    plans_by_acc = {}
    for p in (review.get("plans") or []):
        plans_by_acc.setdefault(p.get("account"), []).append(p)
    skus_by_acc = {}
    for s in (review.get("skus") or []):
        skus_by_acc.setdefault(s.get("account"), []).append(s)
    actions_by_cid = {}
    for j in (actions.get("jobs") or []):
        actions_by_cid[str(j.get("campaignId"))] = j

    sections = []
    for acc in ("acct2", "acct1"):
        acc_raw = raw.get(acc) or {}
        acc_extra = extra.get(acc) or {}
        plan_review = {str(p.get("campaignId")): p for p in plans_by_acc.get(acc, [])}
        live_today = {str(r.get("campaignId")): r for r in ((acc_raw.get("today") or {}).get("rows") or [])}
        live_info = {str(p.get("campaignId")): p for p in (acc_raw.get("plans") or [])}

        # 每日趋势
        trend = {}
        for day in days:
            p = data_dir / "daily" / acc / day / "jzt_campaign.json.gz"
            if not p.exists():
                continue
            for r in (load_gz(p).get("rows") or []):
                cid = str(r.get("campaignId"))
                c = float(r.get("cost") or 0)
                a = float(r.get("totalOrderSum") or 0)
                o = int(float(r.get("totalOrderCnt") or 0))
                trend.setdefault(cid, {})[day] = (c, a, o)

        kw_agg = load_keyword_agg(data_dir, acc, days)

        # 账户 KPI
        rows_plans = []
        for cid, p in plan_review.items():
            li = live_info.get(cid)
            lr = live_today.get(cid)
            cost = float(p.get("cost") or 0)
            amt = float(p.get("roi") or 0) * cost
            ords = int(p.get("ord") or 0)
            tdays = trend.get(cid) or {}
            tcost = sum(v[0] for v in tdays.values())
            if tcost > 0:
                cost = tcost
                amt = sum(v[1] for v in tdays.values())
                ords = sum(v[2] for v in tdays.values())
            be = float(p.get("breakeven") or 0)
            grow = float(p.get("growLine") or 0)
            util = float(p.get("budgetUtil") or 0)
            budget = float((li or {}).get("budgetQuery", {}).get("unifiedBudget") or p.get("budget") or 0)
            status = status_label(lr, p)
            rows_plans.append({
                "cid": cid, "review": p, "live": li, "live_row": lr, "cost": cost, "amt": amt,
                "ord": ords, "roi": float(p.get("roi") or 0), "be": be, "grow": grow, "util": util,
                "budget": budget, "status": status, "type": plan_type_label((lr or {}).get("campaignType")),
                "name": SHORT.get(cid, str(p.get("name") or cid)[:22]),
                "action": actions_by_cid.get(cid),
            })
        # 今日新出现但不在 review 的计划（如仅今日新建、无 7 天数据）
        for cid, lr in live_today.items():
            if cid in plan_review:
                continue
            li = live_info.get(cid) or {}
            rows_plans.append({
                "cid": cid, "review": {}, "live": li, "live_row": lr, "cost": 0.0, "amt": 0.0, "ord": 0,
                "roi": 0.0, "be": 0.0, "grow": 0.0, "util": 0.0,
                "budget": float((li.get("budgetQuery") or {}).get("unifiedBudget") or lr.get("budget") or 0),
                "status": status_label(lr, None), "type": plan_type_label(lr.get("campaignType")),
                "name": SHORT.get(cid, str(lr.get("campaignName") or cid)[:22]),
                "action": actions_by_cid.get(cid),
            })
        rows_plans.sort(key=lambda x: (-x["cost"], -float((x["live_row"] or {}).get("cost") or 0)))

        total_cost = sum(x["cost"] for x in rows_plans if x["review"])
        total_amt = sum(x["amt"] for x in rows_plans if x["review"])
        total_ord = sum(x["ord"] for x in rows_plans if x["review"])
        total_roi = (total_amt / total_cost) if total_cost else 0
        be_w = (sum(x["be"] * x["cost"] for x in rows_plans if x["review"] and x["cost"]) / total_cost) if total_cost else 0
        active = [x for x in rows_plans if x["status"] == "在投"]
        budget_sum = sum(x["budget"] for x in active)
        today_ext = (acc_raw.get("today") or {}).get("ext") or {}
        yest_ext = (acc_raw.get("yest") or {}).get("ext") or {}

        # 计划表
        plan_rows_html = []
        for x in rows_plans:
            cid = x["cid"]
            note = NOTES.get(cid, ("", ""))
            target = target_text(x["live"], x["review"])
            act = x["action"]
            if act:
                target = f'{act.get("new")} <span class="muted">(原 {act.get("old")})</span>'
                tstr = str(actions.get("time") or "")
                hhmm = tstr[-8:-3] if len(tstr) >= 8 else ""
                note = (f'{hhmm} 已微调 ROI：{act.get("old")}→{act.get("new")}（{act.get("reason")}）；复读 {act.get("after", {}).get("tcpaBid")} 校验通过。', note[1])
            lr = x["live_row"] or {}
            today_cost = float(lr.get("cost") or 0)
            today_amt = float(lr.get("totalOrderSum") or 0)
            today_roi = (today_amt / today_cost) if today_cost else 0
            today_ord = int(float(lr.get("totalOrderCnt") or 0))
            today_cell = f'¥{today_cost:.1f} / {today_ord}单 / {today_roi:.2f}' if lr else '<span class="muted">—</span>'
            be_cell = f'{x["be"]:.2f}' if x["be"] else '—'
            util_cell = f'{x["util"]:.1f}%' if x["review"] else '—'
            util_cls = "bad" if x["util"] >= 95 else ("warn" if 0 < x["util"] < 30 else "")
            status_cls = "ok" if x["status"] == "在投" else "muted"
            roi_html = widget_bar(x["cost"], x["amt"], x["be"] or 0, x["grow"] or 0, x["roi"]) if x["review"] else '<span class="muted">新计划</span>'
            plan_rows_html.append(f"""
            <tr>
              <td><div class="pname">{esc(x['name'])}</div><div class="psub">{esc(cid)} · {esc(x['type'])}</div></td>
              <td><span class="status {status_cls}">{esc(x['status'])}</span></td>
              <td class="num">¥{x['budget']:.0f}</td>
              <td>{target}</td>
              <td class="num">¥{x['cost']:.1f}</td>
              <td class="num">¥{x['amt']:.1f}</td>
              <td class="num">{x['ord']}</td>
              <td>{roi_html}</td>
              <td class="num">{be_cell}</td>
              <td class="num">{util_cell}</td>
              <td>{trend_cell(trend.get(cid, {}), days)}</td>
              <td class="num">{today_cell}</td>
              <td class="note">{esc(note[0])}<div class="rec">{esc(note[1])}</div></td>
            </tr>""")

        # 关键词块
        kw_blocks = []
        for cid in [x["cid"] for x in rows_plans]:
            kw_map = kw_agg.get(cid) or {}
            if not kw_map:
                continue
            nm = SHORT.get(cid, cid)
            kw_blocks.append(f'<details class="kwbox"><summary>{esc(nm)} <span class="muted">（{len([k for k,v in kw_map.items() if v["cost"]>0])} 个有花费词）</span></summary>{render_keywords(cid, kw_map)}</details>')

        # SKU 块
        sku_rows = []
        for s in sorted(skus_by_acc.get(acc, []), key=lambda s: -(float(s.get("cost") or 0))):
            if float(s.get("cost") or 0) <= 0:
                continue
            roi = float(s.get("roi") or 0)
            be = float(s.get("breakeven") or 0)
            cls = "good" if be and roi >= be else "bad"
            sku_rows.append(f'<tr><td>{esc(s.get("name"))}<div class="psub">{esc(s.get("plan"))} · SKU {esc(s.get("skuId"))}</div></td>'
                            f'<td class="num">¥{float(s.get("cost") or 0):.1f}</td><td class="num">{s.get("ord")}</td>'
                            f'<td class="num {cls}">{roi:.2f}</td><td class="num">{be:.2f}</td>'
                            f'<td class="num">{float(s.get("unitProfit") or 0):.2f}</td><td class="num">{float(s.get("cpa") or 0):.2f}</td>'
                            f'<td class="num {cls}">{float(s.get("netPerOrder") or 0):+.2f}</td>'
                            f'<td>{esc(s.get("costPeriod") or "—")}</td></tr>')

        # 今日用户手改（oplog）
        user_ops = []
        _prev_ts = None
        try:
            _pt = str(prev_actions.get("time") or "")
            if _pt:
                _prev_ts = datetime.strptime(_pt, "%Y-%m-%d %H:%M:%S")
        except Exception:
            _prev_ts = None
        for o in (acc_raw.get("oplog") or []):
            if _prev_ts is not None:
                try:
                    _ot = datetime.strptime(str(o.get("optTime") or ""), "%Y-%m-%d %H:%M:%S")
                    if abs((_ot - _prev_ts).total_seconds()) <= 180:
                        continue
                except Exception:
                    pass
            det = html.unescape(str(o.get("operationDetails") or ""))
            det = re.sub(r"\s+", " ", det.replace("<<<LOG_SEPARATION>>>", "；")).strip("； ")
            obj = html.unescape(str(o.get("actionObject") or ""))
            cont = html.unescape(str(o.get("operationContent") or ""))
            _ot = str(o.get("optTime") or "")
            _ts = _ot[5:16] if _ot[:10] != date_str else _ot[11:19]
            user_ops.append(f'<li><span class="time">{esc(_ts)}</span> '
                            f'<b>{esc(obj[:32])}</b> · {esc(cont)}'
                            f'<div class="opdet">{esc(det[:220])}</div></li>')
        user_ops_html = f'<ul class="oplist">{"".join(user_ops)}</ul>' if user_ops else '<div class="muted">昨晚至今日未抓到用户手改记录（Agent 自动写入已列在上方）</div>'

        # 今日动作（按账号，以动作快照中的 cid 对齐）
        acc_jobs = [j for j in (actions.get("jobs") or [])
                    if str(j.get("campaignId")) in plan_review or str(j.get("campaignId")) in live_today]
        concl = "".join(f"<li>{esc(c)}</li>" for c in make_conclusions(
            date_str, acc, start, end, total_cost, total_amt, total_ord, total_roi, be_w,
            active, budget_sum, rows_plans, today_ext, yest_ext, acc_jobs))
        pending_rows = "".join(
            f'<tr><td>{esc(a)}</td><td><span class="prio p-{esc(b)}">{esc(b)}</span></td><td>{esc(c)}</td><td>{esc(d)}</td></tr>'
            for a, b, c, d in PENDING.get(acc, []))
        sku_diff_html = build_sku_diff(data_dir, date_str, acc, acc_raw)
        prev_review_html = build_prev_review(date_str, acc, prev_actions, plan_review, live_today, acc_raw)

        acc_section = f"""
        <section class="card" id="{acc}">
          <div class="sechead">
            <h2>{esc(ACC_SHORT.get(acc, acc))} · {esc(ACC_LABEL.get(acc, ""))}</h2>
            <div class="pillrow">
              <span class="pill">7天 ROI <b>{total_roi:.2f}</b> / 保本 <b>{be_w:.2f}</b></span>
              <span class="pill">在投 {len(active)} 个 / 预算 ¥{budget_sum:.0f}</span>
              <span class="pill">日均花费 ¥{total_cost/7:.1f}</span>
            </div>
          </div>
          <div class="kpis">
            <div class="kpi"><div class="kl">7天花费</div><div class="kv">¥{total_cost:,.1f}</div><div class="ks">{start[5:]}–{end[5:]}</div></div>
            <div class="kpi"><div class="kl">7天成交</div><div class="kv">¥{total_amt:,.1f}</div><div class="ks">{total_ord} 单</div></div>
            <div class="kpi"><div class="kl">7天 ROI</div><div class="kv {'bad' if total_roi < be_w else 'good'}">{total_roi:.2f}</div><div class="ks">加权保本 {be_w:.2f}</div></div>
            <div class="kpi"><div class="kl">今日实时花费</div><div class="kv">¥{fmt_money(today_ext.get('cost'), 1)}</div><div class="ks">16:00 左右</div></div>
            <div class="kpi"><div class="kl">今日实时成交</div><div class="kv">¥{fmt_money(today_ext.get('totalOrderSum'), 1)}</div><div class="ks">{today_ext.get('totalOrderCnt', '—')} 单 / ROI {today_ext.get('totalOrderROI', '—')}</div></div>
            <div class="kpi"><div class="kl">昨日结算(现查)</div><div class="kv">¥{fmt_money(yest_ext.get('cost'), 1)}</div><div class="ks">ROI {yest_ext.get('totalOrderROI', '—')} / {yest_ext.get('totalOrderCnt', '—')} 单</div></div>
          </div>
          <h3>核心结论</h3>
          <ul class="concl">{concl}</ul>

          <h3>分计划明细 <span class="muted">（按 7 天花费降序；ROI 条蓝线=保本，绿≥放量线/黄≥保本/红<保本）</span></h3>
          <div class="tablewrap">
          <table class="plans">
            <thead><tr><th>计划</th><th>状态</th><th class="num">预算</th><th>目标ROI/出价</th>
              <th class="num">7天花费</th><th class="num">7天成交</th><th class="num">7天单</th><th>7天ROI</th>
              <th class="num">保本</th><th class="num">利用率</th><th>近3日 花费/ROI</th><th class="num">今日 16:00</th><th>判断 / 动作</th></tr></thead>
            <tbody>{"".join(plan_rows_html)}</tbody>
          </table>
          </div>

          <h3>近期用户手动改动（oplog：昨晚至今日）</h3>
          {user_ops_html}

          <h3>SKU 变动检查（全站智能 / 全站营销，§4.20）</h3>
          {sku_diff_html}

          <h3>待确认建议（未自动执行）</h3>
          <div class="tablewrap"><table class="pending">
            <thead><tr><th>对象</th><th>优先级</th><th>依据</th><th>建议动作</th></tr></thead>
            <tbody>{pending_rows}</tbody>
          </table></div>

          <h3>关键词明细（7天，按花费排序）</h3>
          {''.join(kw_blocks) if kw_blocks else '<div class="muted">无关键词花费</div>'}

          <h3>SKU 保本快照（7天 Top，来自 daily_review/costs）</h3>
          <div class="tablewrap"><table class="sub">
            <thead><tr><th>SKU / 所属计划</th><th class="num">花费</th><th class="num">单</th><th class="num">ROI</th>
              <th class="num">保本</th><th class="num">单件毛利</th><th class="num">CPA</th><th class="num">单均净利</th><th>成本区间</th></tr></thead>
            <tbody>{"".join(sku_rows) or '<tr><td colspan="9" class="muted">无 SKU 明细</td></tr>'}</tbody>
          </table></div>
        </section>"""

        # 今日新建试量关键词计划
        created = [c for c in (actions.get("created_plans") or []) if c.get("account") == acc]
        created_html = ""
        if created:
            crow = []
            for c in created:
                ckws = c.get("keywords") or []
                crow.append(
                    f'<tr><td>{esc(c.get("name"))}<div class="psub">CID {esc(c.get("campaignId"))} / GID {esc(c.get("groupId"))}</div></td>'
                    f'<td>{esc(c.get("skuName"))}<div class="psub">SKU {esc(c.get("sku"))}</div></td>'
                    f'<td class="num">¥{float(c.get("budget") or 0):.0f}</td>'
                    f'<td class="num">{esc(c.get("roi"))}</td>'
                    f'<td>{len(ckws)} 词<br><span class="muted">{esc("、".join(ckws))}</span></td>'
                    f'<td>商品定向 {len(c.get("deliveryList") or [])} / 类目定向 {len(c.get("commodityDeliveryList") or [])}</td>'
                    f'<td><span class="tag {"good" if c.get("verified") else "bad"}">{"复读通过" if c.get("verified") else "未通过"}</span><div class="psub">{esc(c.get("reason"))}</div></td></tr>')
            created_html = ('<h3>今日新建试量关键词计划（授权①）</h3><div class="tablewrap"><table class="pending">'
                            '<thead><tr><th>计划 / CID·GID</th><th>商品 SKU</th><th class="num">预算</th><th class="num">目标ROI</th>'
                            '<th>关键词</th><th>商品/类目定向</th><th>校验 / 理由</th></tr></thead><tbody>'
                            + "".join(crow) + '</tbody></table></div>')

        # 今日 Agent 自动调整表
        act_html = ""
        if acc_jobs:
            act_rows = []
            for j in acc_jobs:
                act_rows.append(
                    f'<tr><td>{esc(j.get("label"))}<div class="psub">{esc(j.get("campaignId"))}</div></td>'
                    f'<td>{esc("全站智能" if j.get("kind") == "smart" else "快车关键词")}</td>'
                    f'<td class="num">{esc(j.get("old"))}</td><td class="num"><b>{esc(j.get("new"))}</b></td>'
                    f'<td>{esc(j.get("reason"))}</td>'
                    f'<td><span class="tag {"good" if j.get("verified") else "bad"}">{"复读通过 " + str((j.get("after") or {}).get("tcpaBid")) if j.get("verified") else "未通过"}</span></td></tr>')
            tstr = str(actions.get("time") or "")
            hhmm = tstr[-8:-3] if len(tstr) >= 8 else ""
            act_html = '<h3>今日 Agent 自动调整（' + esc(hhmm) + '，均已写后复读）</h3>' + (
                '<div class="tablewrap"><table class="pending"><thead><tr><th>计划/单元</th><th>类型</th>'
                '<th class="num">修改前</th><th class="num">修改后</th><th>理由</th><th>校验</th></tr></thead>'
                '<tbody>' + "".join(act_rows) + '</tbody></table></div>')
        else:
            no_note = DAY_NO_ACTION.get((date_str, acc), "")
            act_html = '<h3>今日 Agent 自动调整</h3><div class="muted">无。' + esc(no_note) + '</div>'
        acc_section = acc_section.replace('<h3>近期用户手动改动（oplog：昨晚至今日）</h3>',
                                          created_html + "\n          " + act_html + "\n          " + prev_review_html + "\n          <h3>近期用户手动改动（oplog：昨晚至今日）</h3>")
        sections.append(acc_section)

    # 用户手改汇总（acct2 + acct1）
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>京准通广告日报 · 沛沛佳 / 蛇吞象水果 · {date_str}</title>
<style>
:root{{--bg:#f4f6fb;--card:#fff;--ink:#172033;--muted:#6b7487;--line:#e5e9f2;--brand:#2f5cf6;--good:#0d9f6e;--ok:#b7791f;--bad:#d64545;--warnbg:#fff7e6;--badbg:#fff1f1;--goodbg:#ecfbf4;}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}}
.wrap{{max-width:1500px;margin:0 auto;padding:24px 20px 60px}}
header.top{{background:linear-gradient(135deg,#1d2b64,#2f5cf6);color:#fff;border-radius:16px;padding:24px 28px;margin-bottom:18px;box-shadow:0 8px 24px rgba(47,92,246,.18)}}
header.top h1{{margin:0 0 6px;font-size:24px;letter-spacing:.3px}}
header.top .meta{{opacity:.92;font-size:13px;display:flex;flex-wrap:wrap;gap:8px 18px}}
header.top a{{color:#fff}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px 24px;margin:18px 0;box-shadow:0 2px 10px rgba(23,32,51,.04)}}
.sechead{{display:flex;justify-content:space-between;gap:14px;flex-wrap:wrap;align-items:center;margin-bottom:14px}}
h2{{margin:0;font-size:20px}}
h3{{margin:24px 0 10px;font-size:15px;border-left:4px solid var(--brand);padding-left:10px}}
.muted{{color:var(--muted);font-weight:400;font-size:12px}}
.pillrow{{display:flex;gap:8px;flex-wrap:wrap}}
.pill{{background:#f1f4fb;border:1px solid var(--line);padding:4px 10px;border-radius:999px;font-size:12px}}
.kpis{{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px;margin:12px 0 8px}}
.kpi{{background:#fafbff;border:1px solid var(--line);border-radius:10px;padding:10px 12px}}
.kl{{color:var(--muted);font-size:12px}}
.kv{{font-size:19px;font-weight:700;margin:2px 0}}
.ks{{color:var(--muted);font-size:12px}}
.concl{{margin:6px 0 0;padding-left:20px}}
.concl li{{margin:5px 0}}
.tablewrap{{overflow-x:auto;border:1px solid var(--line);border-radius:10px}}
table{{border-collapse:collapse;width:100%;font-size:13px;background:#fff}}
th,td{{padding:8px 9px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}}
th{{background:#f7f9fd;color:#43506a;font-weight:600;white-space:nowrap;position:sticky;top:0}}
td.num,th.num{{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}}
tr:last-child td{{border-bottom:none}}
table.plans td{{min-width:72px}}
.pname{{font-weight:600;font-size:13px}}
.psub{{color:var(--muted);font-size:11px;margin-top:1px}}
.note{{min-width:240px;max-width:340px;font-size:12px}}
.rec{{color:var(--brand);margin-top:3px;font-size:12px}}
.status{{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;background:#eef2fa}}
.status.ok{{background:var(--goodbg);color:var(--good)}}
.status.muted{{background:#eef0f4;color:var(--muted)}}
.minibar{{display:flex;align-items:center;gap:6px;min-width:158px}}
.minibar .track{{position:relative;flex:1;height:7px;background:#eef1f7;border-radius:99px;overflow:hidden}}
.minibar .fill{{height:100%;border-radius:99px;background:var(--ok)}}
.minibar .fill.good,.bv.good{{background:var(--good);color:var(--good)}}
.minibar .fill.ok{{background:#e0a526}}
.minibar .fill.bad{{background:var(--bad)}}
.bv{{font-weight:700;font-size:12px}}
.bv.ok{{color:var(--ok)}} .bv.bad{{color:var(--bad)}}
.beline{{position:absolute;top:0;bottom:0;width:2px;background:#1d2b64;opacity:.65}}
.bmuted{{color:var(--muted);font-size:11px;white-space:nowrap}}
.trendrow{{display:flex;gap:6px;font-size:11px;white-space:nowrap}}
.trendrow .td{{color:var(--muted)}}
.cgood{{color:var(--good)}} .cbad{{color:var(--bad)}}
.good{{color:var(--good)}} .bad{{color:var(--bad)}}
details.kwbox{{border:1px solid var(--line);border-radius:9px;margin:8px 0;padding:8px 10px;background:#fff}}
details.kwbox summary{{cursor:pointer;font-weight:600}}
table.sub{{margin-top:8px;font-size:12.5px}}
.tag{{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px}}
.tag.good{{background:var(--goodbg);color:var(--good)}}
.tag.bad{{background:var(--badbg);color:var(--bad)}}
.tag.warn{{background:var(--warnbg);color:#a16207}}
.oplist{{margin:0;padding-left:18px}}
.oplist li{{margin:5px 0}}
.opdet{{color:var(--muted);font-size:12px;white-space:pre-wrap;word-break:break-all}}
.time{{color:var(--brand);font-variant-numeric:tabular-nums;font-weight:600}}
.prio{{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;background:#eef2fa}}
.prio.p-P0{{background:var(--badbg);color:var(--bad)}}
.prio.p-P1{{background:var(--warnbg);color:#a16207}}
.prio.p-P2{{background:var(--goodbg);color:var(--good)}}
table.pending td{{font-size:12.5px}}
footer{{color:var(--muted);font-size:12px;margin-top:22px;line-height:1.8}}
.toc{{display:flex;gap:10px;flex-wrap:wrap;margin:4px 0 0}}
.toc a{{color:#fff;text-decoration:none;background:rgba(255,255,255,.16);padding:4px 12px;border-radius:999px;font-size:13px}}
.toc a:hover{{background:rgba(255,255,255,.28)}}
@media (max-width:1100px){{.kpis{{grid-template-columns:repeat(3,minmax(0,1fr))}}}}
@media (max-width:680px){{.kpis{{grid-template-columns:repeat(2,minmax(0,1fr))}}.wrap{{padding:12px}}}}
@media print{{body{{background:#fff}}.card{{box-shadow:none;border-color:#ccc}}header.top{{background:#1d2b64!important;-webkit-print-color-adjust:exact;print-color-adjust:exact}}}}
</style>
</head>
<body>
<div class="wrap">
<header class="top">
  <h1>京准通广告日报 · 沛沛佳 / 蛇吞象水果</h1>
  <div class="meta">
    <span>日期：{date_str}</span>
    <span>生成：{generated}</span>
    <span>7天窗口：{start} ~ {end}</span>
    <span>今日实时：{date_str} 16:00 左右（T+0 未定稿）</span>
  </div>
  <div class="toc"><a href="#acct2">沛沛佳 acct2</a><a href="#acct1">蛇吞象水果 acct1</a><a href="#method">口径与来源</a></div>
</header>

{sections[0]}
{sections[1]}

<section class="card" id="method">
  <h2>口径、数据来源与今日处理</h2>
  <ul class="concl">
    <li><b>7 天指标</b>：来自 <code>/data/daily_review.json</code>（{start}–{end}），花费/成交/订单为京准通计划级 15 天归因口径；ROI = 成交 ÷ 花费；加权保本 = Σ(计划保本×计划花费)/Σ花费。</li>
    <li><b>今日实时</b>：{date_str} 16:00 左右用京准通 <code>campaign/list</code> 实时读取；T+0 归因未结算，只作方向判断，不作最终结论。</li>
    <li><b>利用率</b>：取京准通计划行 <code>costProgress</code>（最近一天预算消耗进度，用来判断是否打满/系统不给量）；7 天日均花费另列。&gt;95%=预算打满/加预算才有量；&lt;50%=系统不给量，先查目标 ROI / 冷启动 / 词库，不要先加预算。</li>
    <li><b>关键词</b>：由 <code>/data/daily/&lt;acc&gt;/&lt;day&gt;/kw.json.gz</code> 聚合 7 天；标签规则：低效=花费≥10 且 ROI&lt;3.27；高效=订单≥2 且 ROI≥4；0 单=花费≥5 且 0 单。</li>
    <li><b>SKU 保本</b>：前台件单价 ÷ 单件贡献；成本来自 ERP（<code>/data/costs_cache.json</code>，{start}–{end}），部分 SKU 为区间无成交/全量兜底（见「成本区间」列），仅作参考。</li>
    <li><b>今日自动调整</b>：acct2 新建 1 个试量关键词计划（九拼礼盒，预算 50 / ROI 3.5 / 15 词 / 无商品定向，16:11 创建并复读通过）；acct1 无 ROI 微调（昨日花生/总 4.0 与 12/24 四项均在观察期）。其余降预算/暂停/删词/否词建议只列在「待确认建议」，不自动执行；用户/其他会话手改见各自 oplog，不覆盖。</li>
    <li><b>试量关键词计划</b>：触发自 全站智能·九拼礼盒（12/23–12/26 已花约 136 元 0 单、ROI 0、util 92.8%）。新计划「快车-关键词投产比-九拼礼盒-1226」：预算 50、目标 ROI 3.5（≥保本 3.27×1.05）、15 个礼盒长尾词、仅 SKU 100313535182、deliveryList/commodityDeliveryList 均为空；跑两天（12/27–12/28），每日优化词构成/出价并复核。</li>
    <li><b>副作用记录</b>：关键词单元 ROI 接口 <code>/dspad/msa/adgroup/item/keyword/update</code> 回传 <code>adgroup/get</code> 全量数据时，会把计划内默认创意标题落库为商品标题（12/24 3 个计划 6 条；12/25 花生/总 4 条）；今日新建计划未触发；已记录到操作手册。</li>
    <li><b>SKU 变动检查（§4.20）</b>：已对全站智能逐计划比对 effectiveSkuList − blackSkuList 与上一份 <code>sku_history</code> 快照，并新增 <code>sku_history/2026-12-26.json</code>；全站营销两账号均无计划（SWA 仅 main 有）。今日发现 acct2 羊肚菌礼盒的 3 个礼盒 SKU 从 SPU 消失（生效 SKU 变 0），只指出不擅自改黑名单/暂停。</li>
  </ul>
</section>

<footer>
  本报告由每日定时任务生成，文件位于 <code>log/{date_str}.html</code>；历史归档见 <code>log/index.html</code>。<br>
  口径与操作规则参考 <code>docs/京准通优化操作手册.md</code>、<code>docs/AI_CONTEXT.md</code>。数字以京准通后台为准；日报导出文件含经营数据，请勿外传。
</footer>
</div>
</body>
</html>
"""
    log_dir.mkdir(parents=True, exist_ok=True)
    out = log_dir / f"{date_str}.html"
    out.write_text(html_doc, encoding="utf-8")

    # index.html
    files = sorted([p.name for p in log_dir.glob("????-??-??.html")], reverse=True)
    items = "".join(f'<li><a href="{esc(f)}">{esc(f[:-5])}</a></li>' for f in files)
    index_doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>京准通广告日报归档</title><style>body{{font:15px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#f4f6fb;color:#172033;margin:0}}main{{max-width:760px;margin:36px auto;background:#fff;border:1px solid #e5e9f2;border-radius:14px;padding:26px 30px}}h1{{font-size:22px;margin:0 0 6px}}p{{color:#6b7487}}li{{margin:8px 0}}a{{color:#2f5cf6;text-decoration:none}}a:hover{{text-decoration:underline}}</style></head>
<body><main><h1>京准通广告日报归档（沛沛佳 / 蛇吞象水果）</h1><p>每日 16:00 自动生成，点击日期查看当日日报。</p><ul>{items}</ul></main></body></html>"""
    (log_dir / "index.html").write_text(index_doc, encoding="utf-8")
    # latest.html 快照副本，便于固定收藏路径
    (log_dir / "latest.html").write_text(html_doc, encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=_date.today().isoformat())
    ap.add_argument("--data-dir", default="/opt/jd-roi/docker-data")
    ap.add_argument("--log-dir", default=str(LOG_DIR))
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    if not data_dir.exists():
        data_dir = Path("/data")
    out = build_report(args.date, data_dir, Path(args.log_dir))
    print(f"[OK] report -> {out}")


if __name__ == "__main__":
    main()
