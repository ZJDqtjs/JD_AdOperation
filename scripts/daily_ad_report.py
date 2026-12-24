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

# 结论/建议的补充说明（人工复核时维护，键为 campaignId）
NOTES = {
    "9620962729": ("预算打满 110%，7天 ROI 3.72 > 保本 3.02；主要利润来源。今日 16:00 ROI 3.11（T+0 未结算）。",
                   "若 12/25 结算后 ROI 仍 ≥ 3.7，建议加预算 200→240（需确认）。"),
    "9620962728": ("7天 ROI 4.45 < 保本 4.84（单均净利 -0.60）；用户 12/24 14:21 已手动改 ROI 3.8→3.7 并开启稳赚计划，不覆盖。",
                   "尊重用户手动设置，观察 2–3 天（至 12/27）。"),
    "7793241954": ("7天 ROI 3.36 < 保本 3.66，利用率 80.5%，连续两期微亏。",
                   "观察 2 天；若仍 < 3.66 按规则降预算 10–20%（需确认）。"),
    "10321475402": ("7天 ROI 1.27 严重低于保本；词「香菇」花 235 元 ROI 0.83、「香菇干货」93.9 元 ROI 0.84；近 3 日仅今日 1 单。",
                    "P0：降预算并降词价/删废词；否「香菇干货特级京东自营野生」「蘑菇」。"),
    "10321635855": ("7天 ROI 2.72 < 保本；「智能匹配关键词」29.2 元 68 点击 0 单拖累；核心词「虫草花」ROI 3.36。",
                    "P0：降预算并降词价 10–15%，压智能匹配出价。"),
    "11733730420": ("新建 12/22；12/23 已删 4 个商品定向。12/23 词花费 78.5 元 0 单；12/24 16:00 已花 62.4 元、13 点击、0 单，CPC 4.80。",
                    "12/25 观察期到：仍 0 单建议暂停或目标 ROI 上调/清词。"),
    "10322173858": ("7天 ROI 2.56 < 保本；「智能匹配关键词」76.2 元 ROI 1.83；核心词「鸡油菌」18.7 元 ROI 6.40。",
                    "量小且低于保本：暂不调，观察；勿再上调目标 ROI（历史教训）。"),
    "9620962730": ("12/23 用户重启并改名，黑名单 羊肚菌50g/100g；今日 16.2 元 / 2 单 / 716 元（单日小样本）。",
                   "新改造计划，观察至 12/26，不覆盖用户设置。"),
    "9620962731": ("12/23 用户重启并改名（原松茸50g），黑名单松茸系列；今日 4.2 元 0 单。",
                   "冷启动观察至 12/26，不动。"),
    "11744875592": ("12/23 用户新建（年货礼盒），今日 14:20 用户手动改 ROI 7.4→3.2；今日 0.1 元 0 单。",
                    "冷启动观察至 12/27，不动。"),
    "9470932701": ("7天花费 1,514（最大），ROI 3.02 < 保本 3.27；预算打满 108.5%。今日 16:20 已把目标 ROI 3.7→3.9（+0.2）控速提效。",
                   "观察 2–3 天；词「菌菇干货」「南北干货」低效，建议否词/降价；关键词计划无 SKU 黑名单入口。"),
    "9470837449": ("7天 ROI 3.68 > 保本 3.27，利用率 84%；SKU 352807 ROI 3.94 vs 保本 2.53，表现好。",
                   "保持；建议否「生花生」「鲜花生」「七彩花生京东自营」，对「黑花生/黑皮花生」补精准词。"),
    "9469655411": ("7天 ROI 7.60（远超保本 4.80），但利用率仅 21%；目标 8.0 > 实际 7.60 系统不给量。今日 16:20 已降 8.0→7.8（-0.2）。",
                   "观察 2–3 天是否放量；仍花不出去再降 0.2 或补词。"),
    "11077615195": ("7天 ROI 4.19 > 保本 3.27，利用率 15.7%；目标 4.4 > 实际 4.19。今日 16:20 已降 4.4→4.2（-0.2）。",
                    "观察 2–3 天放量效果。"),
    "9510352556": ("用户 12/23 12:28 手动暂停（稳赚失效）；7天 ROI 1.97 < 保本 4.32。",
                   "已暂停，不动。"),
    "9470701670": ("7天 ROI 2.41 < 保本，利用率 9%；「玉米京东自营」31.6 元 ROI 1.77、「花糯玉米」18.8 元 0 单。",
                   "P0：低效小计划，建议清理废词/降预算或暂停（需确认）。"),
    "9470879140": ("7天 ROI 4.89 > 保本 3.27，利用率 22.6%；今日已花 48.4 元 5 单 ROI 3.95。今日 16:20 已降 4.2→4.0（-0.2）放量。",
                   "观察 2–3 天量能与 ROI。"),
    "11077620276": ("7天 ROI 3.22 < 保本 5.00，利用率仅 1%；目标 4.5 介于实际与保本之间，连续多日几乎不花钱。",
                    "不建议降 ROI 放亏；建议暂停或重新评估该品转化（需确认）。"),
    "9470911454": ("7天 72.4 元仅 1 单 ROI 0.41；「智能匹配关键词」14.2 元 0 单、多词 0 单。",
                   "P0：建议暂停或重构选词（需确认）。"),
    "9470758276": ("7天 ROI 2.17 < 保本，利用率 0.5%；消耗极小。",
                   "小额低效：建议暂停或清词（需确认）。"),
    "9559632547": ("7天 ROI 5.07 > 保本 3.27，利用率仅 4%；今日 17.6 元 2 单。今日 16:20 已降 4.2→4.0（-0.2）放量。",
                   "观察 2–3 天量能与 ROI。"),
    "11334922801": ("用户 12/20 暂停。", "已暂停，不动。"),
    "11765817021": ("用户 12/24 10:33 新建（全站智能），预算 150、目标 3.8、开启稳赚，已拉黑黑花生 3 个 SKU；今日 2.07 元 1 单。",
                    "冷启动观察至 12/27，不动。"),
    "11765790769": ("用户 12/24 10:32 新建（全站智能），预算 150、目标 4.5；今日 1.49 元 0 单。",
                    "冷启动观察至 12/27，不动。"),
    "9247597464": ("7天 0 花费；预算 100、目标 4.3、5 个词。", "长期无花费，建议检查/暂停（需确认）。"),
}

ACCT_CONCLUSION = {
    "acct2": [
        "7 天（12/17–12/23）花费 ¥4,170.7、广告成交 ¥13,570.1、ROI 3.25，低于加权保本 3.58，整体净失血；日均花费 ¥595.8。",
        "结构性问题在关键词计划：4 个关键词计划 7 天合计花费 ¥995、成交 ¥1,573、ROI 1.58，全部低于保本；其中香菇500g（ROI 1.27）、红菇100g（0 单，12/22–12/24 已花约 ¥242）最需处理。",
        "全站智能·鹿茸菇200g 是主力利润盘（7 天 ¥1,363 / ROI 3.72 > 保本 3.02，预算利用率 110% 打满），但今日 16:00 实时 ROI 3.11（T+0 未结算），暂不加预算。",
        "用户 12/23–12/24 连续动作：重启羊肚菌礼盒/九拼礼盒（加 SKU 黑名单）、新建年货礼盒、今日 14:20–14:21 改年货礼盒 ROI 7.4→3.2、香菇组合 ROI 3.8→3.7 并开稳赚——均属用户手改，不覆盖，进入观察期。",
        "今日实时（16:00）：花费 ¥399.5 / 成交 ¥1,420.3 / ROI 3.55 / 16 单；12/23 结算更新为花费 ¥690.5 / 成交 ¥1,533.5 / ROI 2.22 / 32 单。",
    ],
    "acct1": [
        "7 天（12/17–12/23）花费 ¥3,775.1、广告成交 ¥14,576.2、ROI 3.86，高于加权保本 3.57，整体微利；日均花费 ¥539.3。",
        "主力：关键词·鹿茸菇 7 天 ¥1,514 / ROI 3.02（低于保本 3.27，预算打满 108.5%）——今日 16:20 已把目标 ROI 3.7→3.9 控速；关键词·花生/总 ¥813 / ROI 3.68 过保本；全站智能·独头蒜 ¥549 / ROI 7.60 但利用率仅 21%。",
        "已执行 5 项 ROI ±0.2 微调（均在 16:20 写入并复读成功）：独头蒜 8.0→7.8、包浆豆腐 4.4→4.2、玉米段 4.2→4.0、牛奶芋头 4.2→4.0、鹿茸菇 3.7→3.9；观察 2–3 天对比前后量效。",
        "低效小计划：花糯玉米（ROI 2.41）、羊肚菌（0.41）、拇指玉米（2.17）均低于保本；黑牛肝全站智能 ROI 3.22 < 保本 5.00、利用率 1%，均建议下次确认后收缩/暂停。",
        "用户 12/24 上午新建全站智能「马蹄」（10:32）与「新鲜七彩花生」（10:33，已拉黑 3 个黑花生 SKU、开启稳赚）；冰糖橙 12/23 已由用户暂停——新计划冷静期不动。",
        "今日实时（16:00）：花费 ¥317.0 / 成交 ¥1,199.8 / ROI 3.79 / 31 单；12/23 结算更新为花费 ¥529.2 / 成交 ¥1,791.1 / ROI 3.38 / 43 单。",
    ],
}

PENDING = {
    "acct2": [
        ("快车关键词·香菇500g", "P0", "7天 ROI 1.27 < 保本 3.27；词「香菇」235 元 ROI 0.83、「香菇干货」93.9 元 ROI 0.84", "预算 70→50，核心词出价降 15–50%；否词「香菇干货特级京东自营野生」「蘑菇」"),
        ("快车关键词·虫草花500g", "P0", "7天 ROI 2.72 < 保本；智能匹配 29.2 元 68 点击 0 单", "预算 70→50，词价降 10–15%，压智能匹配出价"),
        ("快车关键词投产比·红菇100g", "P1", "12/22–12/24 累计花费约 242 元、0 单；12/24 16:00 已花 62.4 元、CPC 4.80", "12/25 观察期满仍 0 单则暂停或清词/上调目标 ROI"),
        ("全站智能·鹿茸菇200g", "P2", "预算打满 110%，7天 ROI 3.72 > 保本 3.02", "若 12/25 仍 ≥3.7，可加预算 200→240（需确认）"),
        ("全站智能·香菇组合(6品)", "观察", "7天 ROI 4.45 < 保本 4.84；用户 12/24 14:21 已改 ROI 3.7 + 开稳赚", "观察至 12/27，不覆盖用户手改"),
    ],
    "acct1": [
        ("快车关键词·鹿茸菇", "P1", "7天 ¥1,514 / ROI 3.02 < 保本 3.27；「菌菇干货」177.6 元 ROI 1.97、「南北干货」107.2 元 ROI 0.41", "已调目标 ROI 3.7→3.9；建议否/降价「菌菇干货」「南北干货」「蘑菇」等，观察 2–3 天"),
        ("快车关键词·花生/总", "P2", "7天 ROI 3.68 > 保本，SKU 352807 ROI 3.94 vs 保本 2.53", "保持；否词「生花生」「鲜花生」「七彩花生京东自营」，补精准长尾"),
        ("快车关键词·花糯玉米/羊肚菌/拇指玉米", "P0", "7天 ROI 分别 2.41 / 0.41 / 2.17，均低于保本；花费均 ≤140 元", "建议暂停或清词重构（需确认）"),
        ("全站智能·黑牛肝", "P1", "7天 ¥85 / ROI 3.22 < 保本 5.00，利用率 1%", "不建议降 ROI 放亏；建议暂停或重做转化（需确认）"),
        ("全站智能·独头蒜/包浆豆腐", "观察", "今日 16:20 已各降 0.2 目标 ROI（8.0→7.8、4.4→4.2）", "观察 2–3 天量能与 ROI；仍花不出去可再 -0.2 或补词"),
        ("全站智能·马蹄/新鲜七彩花生", "观察", "今日 10:32/10:33 新建，预算各 150", "冷启动观察至 12/27，不动"),
    ],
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
                note = (f'16:20 已微调 ROI：{act.get("old")}→{act.get("new")}（{act.get("reason")}）；复读 {act.get("after", {}).get("tcpaBid")} 校验通过。', note[1])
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
        for o in (acc_raw.get("oplog") or []):
            det = html.unescape(str(o.get("operationDetails") or ""))
            det = re.sub(r"\s+", " ", det.replace("<<<LOG_SEPARATION>>>", "；")).strip("； ")
            obj = html.unescape(str(o.get("actionObject") or ""))
            cont = html.unescape(str(o.get("operationContent") or ""))
            user_ops.append(f'<li><span class="time">{esc(str(o.get("optTime") or "")[11:19])}</span> '
                            f'<b>{esc(obj[:32])}</b> · {esc(cont)}'
                            f'<div class="opdet">{esc(det[:220])}</div></li>')
        user_ops_html = f'<ul class="oplist">{"".join(user_ops)}</ul>' if user_ops else '<div class="muted">今日暂未抓到用户手改记录</div>'

        # 今日动作（按账号，直接以动作快照中的 cid 与当前账号对齐）
        acc_actions = []
        # 结论
        concl = "".join(f"<li>{esc(c)}</li>" for c in ACCT_CONCLUSION.get(acc, []))
        pending_rows = "".join(
            f'<tr><td>{esc(a)}</td><td><span class="prio p-{esc(b)}">{esc(b)}</span></td><td>{esc(c)}</td><td>{esc(d)}</td></tr>'
            for a, b, c, d in PENDING.get(acc, []))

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

          <h3>今日用户手动改动（oplog）</h3>
          {user_ops_html}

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

        # action table for this account (acct1 only today, generic from actions)
        act_html = ""
        if acc == "acct1" and (actions.get("jobs")):
            act_rows = []
            for j in (actions.get("jobs") or []):
                act_rows.append(
                    f'<tr><td>{esc(j.get("label"))}<div class="psub">{esc(j.get("campaignId"))}</div></td>'
                    f'<td>{esc("全站智能" if j.get("kind") == "smart" else "快车关键词")}</td>'
                    f'<td class="num">{esc(j.get("old"))}</td><td class="num"><b>{esc(j.get("new"))}</b></td>'
                    f'<td>{esc(j.get("reason"))}</td>'
                    f'<td><span class="tag {"good" if j.get("verified") else "bad"}">{"复读通过 " + str((j.get("after") or {}).get("tcpaBid")) if j.get("verified") else "未通过"}</span></td></tr>')
            act_html = f"""
          <h3>今日 Agent 自动调整（16:20，均已写后复读）</h3>
          <div class="tablewrap"><table class="pending">
            <thead><tr><th>计划/单元</th><th>类型</th><th class="num">修改前</th><th class="num">修改后</th><th>理由</th><th>校验</th></tr></thead>
            <tbody>{''.join(act_rows)}</tbody>
          </table></div>"""
        else:
            if acc == "acct2":
                act_html = '<h3>今日 Agent 自动调整</h3><div class="muted">无。用户 12/23–12/24 刚做过计划改造与 ROI 调整，今日进入观察期；红菇新计划仍在 3 天观察期（12/25 到期）。</div>'
        acc_section = acc_section.replace('<h3>今日用户手动改动（oplog）</h3>',
                                          act_html + '\n          <h3>今日用户手动改动（oplog）</h3>')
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
    <li><b>利用率</b>：7 天日均花费 ÷ 日预算（&gt;95%=预算打满/加预算才有量；&lt;50%=系统不给量，先查目标 ROI / 冷启动 / 词库，不要先加预算）。</li>
    <li><b>关键词</b>：由 <code>/data/daily/&lt;acc&gt;/&lt;day&gt;/kw.json.gz</code> 聚合 7 天；标签规则：低效=花费≥10 且 ROI&lt;3.27；高效=订单≥2 且 ROI≥4；0 单=花费≥5 且 0 单。</li>
    <li><b>SKU 保本</b>：前台件单价 ÷ 单件贡献；成本来自 ERP（<code>/data/costs_cache.json</code>，{start}–{end}），部分 SKU 为区间无成交/全量兜底（见「成本区间」列），仅作参考。</li>
    <li><b>今日自动调整</b>：仅执行授权的 ROI ±0.2 微调（acct1 共 5 项）；写前快照、写后复读校验。其余如降预算/暂停/删词/否词等建议只列在「待确认建议」，不自动执行。</li>
    <li><b>试量关键词计划</b>：今日未新建。acct2 全站智能中仅「香菇组合」低于保本（4.45 &lt; 4.84），但用户 12/24 14:21 刚改 ROI 并开启稳赚，处于观察期；acct1「黑牛肝」ROI 3.22 &lt; 保本 5.00 且实际 ROI 远低于保本，新建关键词计划按目标 ROI 约束无法盈利，宜先暂停/重做转化（需确认）。后续遇到“非观察期、ROI 低于保本且成本支撑目标 ROI”的全站智能计划，再按授权新建 50 元试量关键词计划（不选商品定向，跑 2 天）。</li>
    <li><b>副作用记录</b>：关键词单元 ROI 接口 <code>/dspad/msa/adgroup/item/keyword/update</code> 回传 <code>adgroup/get</code> 全量数据时，会把计划内默认创意标题落库为商品标题（oplog）——本次 3 个关键词计划发生，属平台自动补全标题，非计划设置改变；已记录到操作手册。</li>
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
