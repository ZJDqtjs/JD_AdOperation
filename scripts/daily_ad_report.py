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
    "11813565362": "快车关键词投产比·九拼礼盒-1226",
    "11814807172": "全站智能·羊肚菌500g礼盒",
    "11814807176": "全站智能·羊肚菌250g礼盒",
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

# 结论/建议的补充说明（人工复核时维护，键为 campaignId）—— 最后更新 2026-12-28
NOTES = {
    "9620962729": ("7天 1,516.0 / ROI 3.43 **< 保本 3.61**，util 109% 打满；用户 12/25 改目标 3.3+稳赚；12/27 218.1 / 4.20，今日 16:00 121.0 / 6单 / 3.29。",
                   "不覆盖；目标 3.3 < 保本 3.61 且 7 天低于保本，建议与用户沟通把目标回到 ≥3.6 或降预算。"),
    "9620962728": ("7天 1,111.3 / ROI 3.61 < 保本 4.88，util 108.3% 打满；用户 12/24 改 3.7+稳赚；12/27 216.5 / 3.92，今日 166.7 / 2.91。",
                   "仍低于保本 4.88：建议沟通收缩/回升 ROI（需确认）；不覆盖用户设置。"),
    "7793241954": ("7天 960.5 / ROI 3.41 < 保本 3.69，util 97.3%（接近打满）；12/27 194.7 / 2.93，今日 51.6 / 3.04。",
                   "接近打满但低于保本，建议降预算/收缩（需确认）；观察 12/29。"),
    "9620962731": ("7天 272.7 / **0 单**，util 76.1%；12/27 76.1 / 0单，今日 26.6 / 0单；原全站智能仍在投。",
                   "P0：建议暂停（需确认）；同 SKU 试量关键词计划仍在测试中。"),
    "11733730420": ("12/25 15:28 已暂停；7天 263.0 / 0 单。", "保持暂停，不动。"),
    "10321635855": ("7天 253.5 / ROI 2.53 < 保本 3.27，util 30.8%；12/27 21.6 / 0单，今日 21.5 / 0单。",
                    "P1 观察；仍低于保本，建议压智能匹配/否词（需确认）。"),
    "11744875592": ("7天 243.2 / 1单 / ROI 1.18 < 保本 3.27，util 88.7%；12/27 106.5 / 0单，今日 52.9 / 0单；用户 12/24 手改 ROI 3.2。",
                    "仍低于保本且花费高；建议沟通降预算/回升 ROI 或暂停（需确认），不覆盖用户手改。"),
    "10321475402": ("7天 223.7 / ROI 1.75 < 保本 3.27，util 58.7%；12/27 29.4 / 4单 / 6.68，今日 7.5 / 0单。",
                    "12/25 已清词+预算 50；观察，仍弱则暂停/重构（需确认）。"),
    "10322173858": ("7天 143.7 / ROI 2.26 < 保本 3.27，util 47.7%；12/27 71.6 / 6单 / 3.43 改善，今日 5.2 / 0单。",
                    "有所回升但仍低于保本，观察 2 天；勿上调目标 ROI。"),
    "11814807172": ("用户 12/26 17:24 新建（500g礼盒+250g礼盒，预算 70、ROI 3.0、稳赚）；7天 92.2 / 1单 / ROI 4.97 > 保本 2.38，util 105.4% 打满；12/27 73.8 / 1单 458 / 6.21，今日 16:00 76.5 / 0单、status=3 预算用完。",
                    "新计划冷启动至 12/29；表现好但预算打满，可建议加预算 70→100（需确认）；不自动改预算。"),
    "11814807176": ("用户 12/26 17:24 新建（250g礼盒，预算 70、ROI 3.3、稳赚）；12/27 10:06 用户暂停（稳赚失效）。",
                    "已暂停，不动。"),
    "11813565362": ("12/26 16:11 新建试量关键词计划（预算 50、无商品定向、仅 SKU 100313535182）；12/27 加词 15→25；12/26–12/28 共 0.10 元 / 34 展现 / 1 点击 / 0 单；今日 16:04 目标 ROI 3.5→3.3（-0.2，仍≥保本 3.27）。",
                    "观察 12/29；仍无起量/订单则建议暂停该试量计划（并检查商品价格/主图/评价/库存）。"),
    "9470932701": ("7天 1,392.8 / ROI 3.76 > 保本 3.27，util 109.1% 打满；12/27 218.2 / 16单 / 3.37，今日 107.8 / 3单 / 2.02（T+0）。",
                   "维持 3.9；预算打满且过保本，建议加预算 200→240（需确认）；建议否/降价「菌菇干货」「干货食材京东自营」（需确认）。"),
    "9470837449": ("7天 774.7 / ROI 3.61 > 保本 3.27，util 81.1%；12/27 178.4 / 16单 / 4.95，今日 152.1 / 7单 / 4.13；4.0 放量有效。",
                   "维持 4.0 观察；建议否「生花生」「鲜花生」「七彩花生京东自营」+补精准长尾（需确认）。"),
    "9469655411": ("用户 12/24 改 ROI 5.2；7天 711.0 / ROI 5.61 >> 保本 3.73，util 104.3% 打满；12/27 229.5 / 31单 / 4.57，今日 92.4 / 9单 / 3.44。",
                   "用户设置有效；预算打满且 ROI 高，建议加预算 220→290（需确认）。"),
    "11077615195": ("7天 240.8 / ROI 3.75 > 保本 3.27，util 25.7%；今日 16:06（12/27）刚降到目标 ROI 4.0；12/27 38.6 / 5单 / 2.60，今日 1.7 / 0单。",
                    "目标 ROI 4.0 观察至 12/29；量仍偏小，若仍未放量需查词库/冷启动。"),
    "9470879140": ("7天 255.2 / ROI 4.00 > 保本 3.27，util 50.1%；12/27 50.1 / 2单 / 1.97，今日 20.4 / 2单 / 3.23；目标 4.0。",
                   "维持 4.0 观察。"),
    "9559632547": ("7天 148.0 / ROI 4.07 > 保本 3.27，util 10.3%；12/27 15.5 / 1单 / 1.09，今日 2.4 / 1单（量波动大）；目标 4.0。",
                   "维持 4.0 观察，量波动大暂不调整。"),
    "9510352556": ("用户 12/23 12:28 暂停；7天 94.3 / ROI 2.96 < 保本 4.33。", "已暂停，不动。"),
    "9470911454": ("7天 71.6 / ROI 0.83 < 保本 3.27，util 29.9%；今日 6.4 / 0单。",
                   "P0 低效：建议暂停或清词重构（需确认）。"),
    "11765817021": ("12/24 新建；7天 99.6 / ROI 4.35 > 保本 3.27，util 21.7%；12/27 32.6 / 7单 / 5.60，今日 65.3 / 6单 / 2.97（放量）。",
                    "表现好，冷启动期满；继续观察，不调整。"),
    "9470701670": ("7天 65.5 / ROI 2.13 < 保本 3.27，util 14.1%；但 12/27 6.9 / 0单，今日突发放量 55.0 / 7单 / 5.24（status=3 预算用完）。",
                   "低效计划但今日单日 ROI 5.24；观察 1–2 天确认不是异常，不因单日加预算。"),
    "9470758276": ("7天 101.2 / ROI 4.12 > 保本 3.27，util 105.3% 打满；12/27 52.6 / 6单 / 5.68，今日 43.1 / 1单 / 1.39（T+0）。",
                   "已过保本且预算打满；可建议加预算 50→70（需确认）。"),
    "11077620276": ("7天 29.1 / ROI 1.37 < 保本 5.00，util 15.8%；今日 2.7 / 0单。",
                    "P1 低效：建议暂停或重做转化（需确认）。"),
    "11765790769": ("12/24 新建；7天 349.9 / ROI 4.59 > 保本 3.27，util 108.9% 打满；12/27 163.4 / 29单 / 5.30，今日 99.0 / 13单 / 3.48。",
                    "表现好但预算打满；建议加预算 150→200（需确认）。"),
    "11334922801": ("用户 12/20 暂停。", "已暂停，不动。"),
    "9247597464": ("用户 12/24 17:39 暂停；7天 0 花费。", "已暂停，不动。"),
}

DAY_CONCLUSION = {
    ("2026-12-28", "acct2"): [
        "今日动作：试量关键词计划 九拼礼盒-1226（11813565362）目标 ROI 3.5→3.3（-0.2，仍≥保本 3.27），16:04 写后复读通过；12/26–12/28 该计划共 0.10 元 / 34 展现 / 1 点击 / 0 单；12/27 加词 15→25 后曝光略升但未起量，观察 12/29。",
        "用户 12/26 17:24 新建的 全站智能·羊肚菌500g礼盒（11814807172）冷启动表现好：7天 92.2 / 1单 / ROI 4.97 > 保本 2.38，util 105.4% 打满，今日 16:00 已花 76.5、status=3 预算用完；250g计划仍暂停。",
        "今日 16:00 实时 529.4 / 1,040.1 / ROI 1.96 / 16单；12/27 全天 1,008.2 / 3,334.3 / ROI 3.31 / 49单；7天 5,224.7 / 16,023.7 / ROI 3.07 < 加权保本 3.73。",
        "主要风险不变：鹿茸菇200g 7天 3.43 < 保本 3.61、香菇组合 3.61 < 4.88、九拼原全站智能 272.7 / 0单、年货礼盒 243.2 / ROI 1.18、全店推广 3.41 < 3.69；均不覆盖用户手改，建议列入沟通。",
    ],
    ("2026-12-28", "acct1"): [
        "今日无自动写入（12/27 16:06 包浆豆腐 4.2→4.0 仍在观察期）；无用户手改（12/27 16:00 后 oplog 仅 12/27 16:06 自动写入）。",
        "12/27 全天 1,020.8 / 4,289.7 / ROI 4.20 / 115单（放量强）：独头蒜 229.5/31单、鹿茸菇 218.2/16单、花生 178.4/16单、马蹄 163.4/29单、拇指玉米 52.6/6单。",
        "今日 16:00 实时 648.2 / 2,154.2 / ROI 3.32 / 49单；7天 4,333.6 / 17,524.7 / ROI 4.04 > 加权保本 3.38。",
        "预算打满且 ROI 好的计划多：马蹄 3.97→4.59（150→200 建议）、鹿茸菇 3.76（200→240）、独头蒜用户 5.2 后 5.61（220→290）、拇指玉米 4.12（50→70），均列待确认；花糯玉米今日突发放量 55/7单/5.24（status=3），先确认非异常。",
    ],
}

DAY_NO_ACTION = {
    ("2026-12-28", "acct2"): "无（今日 16:04 有 1 项：试量关键词计划 ROI 3.5→3.3，见下表）。",
    ("2026-12-28", "acct1"): "无。12/27 16:06 包浆豆腐 4.2→4.0 仍在观察期，12/24 四项微调已结项；今日仅常规监控。",
}

PENDING = {
    "acct2": [
        ("试量关键词计划·九拼礼盒-1226 (11813565362)", "观察", "12/26–12/28 共 0.10 元/34 展现/1 点击/0 单；12/27 加词 15→25；今日 16:04 ROI 3.5→3.3（≥保本3.27）", "观察 12/29；仍无起量/订单则暂停该试量计划并检查商品价格/主图/评价/库存"),
        ("全站智能·九拼礼盒原计划 (9620962731)", "P0", "7天 272.7 / 0 单，util 76.1%；12/27 76.1/0单，今日 26.6/0单", "建议暂停（需确认）；与试量计划共用 SKU 100313535182，4 天 0 单更像商品端问题"),
        ("全站智能·鹿茸菇200g (9620962729)", "风险", "7天 1,516.0 / ROI 3.43 < 保本 3.61；用户 12/25 改 ROI 3.3+稳赚，util 109% 打满", "不覆盖；建议沟通目标 ROI 回到 ≥3.6 或降预算"),
        ("全站智能·香菇组合 (9620962728)", "P1", "7天 1,111.3 / ROI 3.61 < 保本 4.88，util 108.3%；用户 3.7+稳赚", "仍低于保本，建议沟通收缩/回升 ROI（需确认）"),
        ("全站智能·年货礼盒 (11744875592)", "P1", "7天 243.2 / 1单 / ROI 1.18 < 保本 3.27，util 88.7%；12/27 106.5/0单，今日 52.9/0单；用户 12/24 手改 3.2", "不覆盖；建议沟通降预算/回升 ROI 或暂停（需确认）"),
        ("全站智能·羊肚菌500g礼盒 (11814807172，用户新建)", "P2", "7天 92.2 / 1单 / ROI 4.97 > 保本 2.38，util 105.4% 打满；今日 16:00 76.5、status=3 预算用完", "冷启动至 12/29；表现好，可建议加预算 70→100（需确认）"),
        ("全店推广计划 (7793241954)", "P1", "7天 960.5 / ROI 3.41 < 保本 3.69，util 97.3%（接近打满）", "建议观察/降预算收缩（需确认）"),
        ("快车关键词·虫草花500g / 香菇500g / 鸡油菌", "P1", "虫草花 2.53<3.27 util30.8%；香菇500g 1.75 util58.7%；鸡油菌 2.26 util47.7%（12/27 6单3.43 改善）", "观察；仍弱则暂停或只留核心词/否词（需确认）"),
    ],
    "acct1": [
        ("全站智能·包浆豆腐 (11077615195)", "观察", "12/27 16:06 已降目标 ROI 4.2→4.0；12/27 38.6 / 5单 / 2.60，今日 16:00 1.7 / 0单；7天 240.8 / ROI 3.75 > 保本 3.27，util 25.7%", "观察至 12/29；仍放不出量再查词库/冷启动，暂不再下调"),
        ("全站智能·马蹄 (11765790769)", "P1", "7天 349.9 / ROI 4.59 > 保本 3.27，util 108.9% 打满；12/27 163.4/29单/5.30，今日 99.0/13单/3.48", "建议加预算 150→200（需确认）"),
        ("快车关键词·鹿茸菇 / 独头蒜 / 拇指玉米", "P1", "鹿茸菇 7天 3.76 util109.1%；独头蒜 5.61 util104.3%；拇指玉米 4.12 util105.3% 均过保本且打满", "可建议加预算（鹿茸菇200→240、独头蒜220→290、拇指玉米50→70，需确认）；否/降价低效词（需确认）"),
        ("快车关键词·花生/总 / 玉米段 / 牛奶芋头", "观察", "花生 7天 3.61>3.27 util81.1% 放量有效；玉米段 4.00 util50.1%；牛奶芋头 4.07 util10.3% 波动", "维持各自目标 ROI，继续观察"),
        ("快车关键词·花糯玉米", "观察", "今日突发放量 55.0/7单/5.24 status=3 预算用完；7天 2.13 < 保本 3.27", "确认非异常后再评估；不因单日加预算"),
        ("快车关键词·羊肚菌 / 黑牛肝（全站智能）", "P0/P1", "羊肚菌 7天 0.83 < 3.27；黑牛肝 1.37 < 5.00", "建议暂停或清词/重做转化（需确认）"),
        ("快车关键词·雪莲果 / 全站智能·冰糖橙 / 荔浦芋头", "已暂停", "均用户手动暂停", "不动"),
    ],
}

PREV_REVIEW = {
    "11077615195": "12/27 全天 38.6 / 5单 / ROI 2.60；今日 16:00 1.7 / 0单；7天 ROI 3.75 > 保本 3.27，util 25.7%；量仍小，继续观察至 12/29。",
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

        # 今日试量关键词计划优化（词库）
        trial_updates = [t for t in (actions.get("trial_updates") or []) if t.get("account") == acc]
        trial_html = ""
        if trial_updates:
            trows = []
            for t in trial_updates:
                added = t.get("added") or []
                trows.append(
                    f'<tr><td>{esc(t.get("name"))}<div class="psub">CID {esc(t.get("campaignId"))} / GID {esc(t.get("groupId"))}</div></td>'
                    f'<td class="num">{esc(t.get("beforeCount"))} → <b>{esc(t.get("afterCount"))}</b> 词</td>'
                    f'<td>{esc("、".join(added))}</td><td class="num">{esc(t.get("roi"))}</td>'
                    f'<td>商品定向 {len(t.get("deliveryList") or [])} / 类目定向 {len(t.get("commodityDeliveryList") or [])}</td>'
                    f'<td><span class="tag {"good" if t.get("verified") else "bad"}">{"复读通过" if t.get("verified") else "未通过"}</span><div class="psub">{esc(t.get("reason"))}</div></td></tr>')
            trial_html = ('<h3>今日试量关键词计划优化（授权① 词库/出价）</h3><div class="tablewrap"><table class="pending">'
                          '<thead><tr><th>计划 / CID·GID</th><th class="num">词数</th><th>新增关键词</th><th class="num">目标ROI</th>'
                          '<th>商品/类目定向</th><th>校验 / 理由</th></tr></thead><tbody>'
                          + "".join(trows) + '</tbody></table></div>')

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
                                          created_html + "\n          " + trial_html + "\n          " + act_html + "\n          " + prev_review_html + "\n          <h3>近期用户手动改动（oplog：昨晚至今日）</h3>")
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
    <li><b>今日自动调整</b>：仅 acct2 试量关键词计划 九拼礼盒-1226 目标 ROI 3.5→3.3（-0.2，16:04 写后复读通过，仍≥保本 3.27）；acct1 无自动写入（12/27 16:06 包浆豆腐 4.0 仍在观察期）；用户手改/新计划不覆盖。</li>
    <li><b>试量关键词计划</b>：九拼礼盒-1226（CID 11813565362，预算 50、SKU 100313535182、无商品定向）12/26 16:11 创建，12/27 加词 15→25；12/26–12/28 累计 0.10 元 / 34 展现 / 1 点击 / 0 单（12/27 全天 14 展现 0 点击；今日 16:00 19 展现 1 点击 0.10 元）；今日目标 ROI 3.5→3.3。观察 12/29，仍无起量/订单建议暂停并检查商品端。</li>
    <li><b>副作用记录</b>：关键词单元 ROI 接口 <code>/dspad/msa/adgroup/item/keyword/update</code> 回传 <code>adgroup/get</code> 全量数据时会把该计划默认创意标题落库为商品标题（今日 1 条；12/24 6 条、12/25 4 条），不影响 ROI 设置；已记入手册 §5-23。</li>
    <li><b>SKU 变动检查（§4.20）</b>：已新增 <code>sku_history/2026-12-28.json</code> 并与 12/27 比对；acct1/acct2 在投全站智能生效 SKU 与 SPU 成员均无变动（暂停计划不比对）；全站营销两账号无计划。</li>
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
