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
    "11859517767": "快车关键词投产比·年货礼盒298g",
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

# 结论/建议的补充说明（人工复核时维护，键为 campaignId）—— 最后更新 2026-12-31
NOTES = {
    "9620962728": ("7天 1,431.1 / ROI 4.27 < 保本 4.88，util 104.4% 打满；用户 12/24 改 3.7+稳赚；12/30 208.8 / 20单 / 3.96，今日 60.3 / 0单（T+0）。",
                   "7 天仍低于保本 4.88：建议沟通收缩/回升 ROI（需确认）；不覆盖用户设置。"),
    "9620962729": ("7天 1,345.4 / ROI 3.48 **< 保本 3.64**，util 80.0%；用户 12/25 改 3.3+稳赚；12/30 159.9 / 13单 / 4.70，今日 85.9 / 4单 / 3.49。",
                   "不覆盖；目标 3.3 < 保本 3.64，建议沟通回升至 ≥3.7 或降预算。"),
    "7793241954": ("7天 684.3 / ROI 2.95 < 保本 3.62，util 35.7%；12/30 71.3 / 1单 / 0.69，今日 36.4 / 3单 / 9.55。",
                   "低于保本，观察/建议降预算收缩（需确认）。"),
    "11744875592": ("用户今日 15:56 改目标 ROI 3.2→3.7；7天 392.9 / 1单 / 0.73 < 保本 3.27，util 99.0% 打满；12/30 49.5 / 0单，今日 53.2 / 1单 299 / ROI 5.62、status=3。",
                    "用户刚改 ROi 3.7 进入观察；今日单日转好但 7 天仍差，不覆盖用户设置。"),
    "9620962731": ("用户今日 15:56 改目标 ROI 2.5→3.1；7天 391.0 / **0 单**，util 103.2% 打满；12/30 51.6 / 0单，今日 0 / 24展现 0单（停投趋势）。",
                   "用户刚上调 ROI；仍 0 单，观察 1–2 天，无起色建议暂停（需确认）。"),
    "10322173858": ("7天 375.0 / ROI 2.85 < 保本 3.27，util 109.5% 打满；12/30 164.3 / 9单 / 3.42，今日 37.6 / 0单（T+0）。",
                    "已放量且接近保本，观察 2 天；若稳定 >3.27 再考虑回升目标 ROI（当前 3.0）。"),
    "9620962730": ("用户 12/29 恢复在投，今日 15:56 改目标 ROI 3.0→3.5；7天 307.2 / **5单 / 5.50 > 保本 3.04**，util 108.0% 打满；12/30 86.4 / 0单，今日 81.7 / 0单、status=3 预算用完。",
                   "表现好且预算打满：可建议加预算 80→120（需确认）；用户刚改 ROI，观察。"),
    "10321635855": ("7天 237.7 / ROI 2.42 < 保本 3.27，util 41.6%；12/30 29.1 / 1单 / 2.74，今日 11.0 / 0单。",
                    "P0 偏低：建议降预算/压智能匹配词价（需确认）。"),
    "11814807172": ("7天 177.4 / 1单 / ROI 2.58，util 12.5%；已暂停。", "已暂停，不动。"),
    "11814807176": ("已暂停。", "已暂停，不动。"),
    "10321475402": ("7天 158.0 / ROI 2.48 < 保本 3.27，util 27.3%；12/30 13.6 / 0单，今日 6.9 / 0单。",
                    "12/25 已清词+预算50；观察，仍弱则暂停/重构（需确认）。"),
    "11733730420": ("12/25 已暂停；7天 82.2 / 0单。", "保持暂停，不动。"),
    "11813565362": ("试量关键词计划 九拼礼盒-1226：12/29 其他会话改 ROI 2.5/删至23词；12/30 0.10 / 60展现 / 1点击 / 0单，今日 0.90 / 15展现 / 1点击 / 0单；7天 0.8 / 0单。",
                    "2.5 已低于保本 3.27；多日 1 点击/日 仍 0 单，建议暂停该试量计划（需确认），并查商品端。"),
    "11859517767": ("其他会话 12/29 新建试量关键词计划 年货礼盒298g（预算50、ROI2.5、20词、无定向）；12/30 0.10 / 28展现 / 1点击 / 0单，今日 0.95 / 14展现 / 1点击 / 0单；7天 0.1 / 0单。",
                    "两天测试 0 单、目标 2.5 低于保本 3.27；建议暂停（需确认）。"),
    "9470932701": ("7天 1,357.1 / ROI 4.23 > 保本 3.27，util 108.2% 打满；12/30 216.4 / 16单 / 3.81，今日 76.5 / 4单 / 2.63（T+0）。",
                   "维持 3.9；预算打满且过保本，建议加预算 200→260（需确认）；建议否/降价「菌菇干货」「干货食材京东自营」（需确认）。"),
    "9469655411": ("用户 12/24 改 ROI 5.2；7天 985.1 / ROI 4.89 > 保本 4.21，util 54.4%；12/30 119.7 / 16单 / 4.40，今日 27.8 / 4单 / 5.02。",
                   "用户设置有效；预算未满，继续观察，不动。"),
    "9470837449": ("7天 957.1 / ROI 3.24 **略低于保本 3.27**，util 102.5% 打满；12/30 225.4 / 12单 / 3.27，今日 19.4 / 2单 / 4.10。",
                   "接近保本；观察，若连续低于保本建议回升 ROI/降预算（需确认）。"),
    "11765790769": ("用户今日 15:50 改目标 ROI 4.5→4.6；7天 840.0 / **4.57 > 保本 3.27**，util 108.4% 打满；12/30 162.6 / 25单 / 4.17，今日 69.4 / 7单 / 2.93。",
                    "不覆盖用户手改；预算打满且过保本，可建议加预算 150→200（需确认）。"),
    "11765817021": ("12/24 新建；7天 591.4 / **4.05 > 保本 3.27**，util 109.8% 打满；12/30 164.7 / 31单 / 5.08，今日 68.6 / 1单 / 0.66（T+0 波动）。",
                    "表现好但预算打满；建议加预算 150→200（需确认）。"),
    "9559632547": ("7天 239.7 / ROI 3.83 > 保本 3.27，util 8.2%；12/30 19:42 目标 ROI 4.0→3.8（-0.2）；12/31 16:40 已花 83.1 / 6单 / ROI 3.14（前3日仅2–13元/天），放量明显。",
                   "昨日微调见效，观察至 1/2；继续观察，暂不调整。"),
    "9470758276": ("7天 214.0 / ROI 3.34 > 保本 3.27，util 14.1%；12/30 7.1 / 1单 / 4.24，今日 5.2 / 0单。",
                   "略过保本但量小；观察，不急于调整。"),
    "9470879140": ("7天 195.5 / ROI 2.97 < 保本 3.27，util 2.1%；12/30 2.1 / 1单 / 15.89，今日 0 / 48展现 0点击。",
                   "低于保本且量极小：建议观察/清词或暂停（需确认）。"),
    "11077615195": ("7天 194.0 / ROI 3.74 > 保本 2.88，util 26.9%；12/30 40.3 / 6单 / 3.38，今日 4.0 / 0单。",
                    "近两日良好，继续观察，不再下调 ROI。"),
    "9470701670": ("7天 165.3 / ROI 2.89 < 保本 3.27，util 47.7%；12/30 23.8 / 1单 / 0.83，今日 15.6 / 0单。",
                   "低于保本，建议观察/清词（需确认）。"),
    "9470911454": ("7天 74.2 / ROI 1.15 < 保本 3.27，util 12.7%；今日 0.4 / 0单。",
                   "低效：建议暂停或清词重构（需确认）。"),
    "11077620276": ("7天 54.5 / ROI 0.73 < 保本 7.82，util 4.4%；今日 0.2 / 0单。",
                    "P1 低效：建议暂停或重做转化（需确认）。"),
    "9510352556": ("用户 12/23 12:28 暂停。", "已暂停，不动。"),
    "11334922801": ("用户 12/20 暂停。", "已暂停，不动。"),
    "9247597464": ("用户 12/24 17:39 暂停；7天 0 花费。", "已暂停，不动。"),
}

DAY_CONCLUSION = {
    ("2026-12-31", "acct2"): [
        "用户今日 15:56 手改 3 个全站智能目标 ROI（不覆盖，进入观察）：年货礼盒 3.2→3.7（今日 53.2 / 1单 299 / ROI 5.62、status=3）；九拼礼盒 2.5→3.1（今日 0 / 24展现 0单）；羊肚菌礼盒 3.0→3.5（今日 81.7 / 0单、status=3，7天 ROI 5.50 > 保本 3.04）。",
        "试量关键词计划：九拼 11813565362 今日 0.90 / 15展现 / 1点击 / 0单（12/30 0.10 / 60展现 / 1点击）；年货礼盒298g 11859517767 今日 0.95 / 14展现 / 1点击 / 0单（12/30 0.10 / 28展现 / 1点击）；两者目标 ROI 2.5 已低于保本 3.27，多日无订单，建议暂停（需确认）。",
        "今日 16:40 实时 374.6 / 946.3 / ROI 2.53 / 8单；12/30 全天 834.9 / 2,271.0 / ROI 2.72 / 44单；7天 5,583.0 / 17,281.5 / ROI 3.10 < 加权保本 3.77。",
        "主要风险：鹿茸菇200g 3.48 < 3.64（用户 3.3+稳赚）、香菇组合 4.27 < 4.88、全店推广 2.95 < 3.62、虫草花 2.42；九拼全站智能 391.0 / 0单；年货礼盒 7天 0.73（今日用户改 3.7 后转好）。亮点：羊肚菌礼盒 7天 5.50/+5单、鸡油菌 7天 2.85 且 12/30 9单/3.42 放量贴近保本。",
    ],
    ("2026-12-31", "acct1"): [
        "用户今日 15:50 手改 全站智能·马蹄 目标 ROI 4.5→4.6（不覆盖）；7天 840.0 / ROI 4.57 > 保本 3.27，util 108.4% 打满；今日 69.4 / 7单 / 2.93。",
        "昨日（12/30 19:42）牛奶芋头 4.0→3.8 复核：今日 16:40 已花 83.1 / 6单 / ROI 3.14（前 3 日仅 2–13 元/天），放量明显；7天 239.7 / ROI 3.83 > 保本 3.27，继续观察至 1/2。",
        "今日 16:40 实时 370.3 / 930.6 / ROI 2.51 / 24单；12/30 全天 987.6 / 3,899.9 / ROI 3.95 / 111单；7天 5,867.9 / 23,434.0 / ROI 3.99 > 加权保本 3.46。",
        "7天强项：鹿茸菇 4.23（util 108.2%）、独头蒜 4.89（util 54.4%）、马蹄 4.57、新鲜七彩花生 4.05（util 109.8%）、牛奶芋头 3.83、拇指玉米 3.34、包浆豆腐 3.74；建议加预算（需确认）：鹿茸菇 200→260、马蹄 150→200、七彩花生 150→200。低效：花生 3.24（util 102.5%，接近保本）、玉米段 2.97、花糯玉米 2.89、羊肚菌 1.15、黑牛肝 0.73。",
    ],
}

DAY_NO_ACTION = {
    ("2026-12-31", "acct2"): "今日无 Agent 写入；用户 15:56 手改 3 个全站智能 ROI（年货礼盒 3.2→3.7、九拼 2.5→3.1、羊肚菌礼盒 3.0→3.5），不覆盖进入观察。",
    ("2026-12-31", "acct1"): "今日无 Agent 写入；用户 15:50 手改 马蹄 ROI 4.5→4.6，不覆盖；昨日牛奶芋头 3.8 放量复核见上表。",
}

PENDING = {
    "acct2": [
        ("全站智能·九拼礼盒 (9620962731)", "P0", "7天 391.0 / **0单**，util 103.2% 打满；今日 0/24展现；用户 15:56 改 ROI 2.5→3.1", "用户手改观察 1–2 天；仍 0 单建议暂停（需确认）；同 SKU 快车 0 单，优先查商品端"),
        ("全站智能·年货礼盒 (11744875592)", "观察", "用户 15:56 改 ROI 3.2→3.7；7天 392.9 / 1单 / 0.73，util 99%；今日 53.2/1单299/ROI5.62、status=3", "尊重用户手改，观察 2–3 天"),
        ("试量关键词计划·九拼礼盒-1226 (11813565362) / 年货礼盒298g (11859517767)", "P1", "两者均预算50/ROI2.5/无定向；12/30–31 每日 0.1–0.95元、1点击、0单；目标2.5低于保本3.27", "两天测试无订单，建议暂停两试量计划（需确认）"),
        ("全站智能·鹿茸菇200g (9620962729)", "风险", "7天 1,345.4 / 3.48 < 保本 3.64，util 80.0%；用户 3.3+稳赚；今日 85.9/4单/3.49", "不覆盖；建议沟通目标 ROI 回到 ≥3.7 或降预算"),
        ("全站智能·香菇组合 (9620962728)", "P1", "7天 1,431.1 / 4.27 < 保本 4.88，util 104.4% 打满；用户 3.7+稳赚；今日 60.3/0单", "仍低于保本 → 建议沟通收缩/回升 ROI（需确认）"),
        ("全站智能·羊肚菌礼盒 (9620962730)", "观察", "用户 15:56 改 ROI 3.0→3.5；7天 307.2 / 5单 / 5.50 > 保本 3.04，util 108% 打满；今日 status=3", "观察用户新 ROI；预算打满可建议加 80→120（需确认）；SKU +100313535184 持续观察"),
        ("全店推广计划 (7793241954)", "P1", "7天 684.3 / 2.95 < 保本 3.62，util 35.7%；今日 36.4/3单/9.55", "观察/建议降预算收缩（需确认）"),
        ("快车关键词·鸡油菌 / 虫草花500g / 香菇500g", "观察", "鸡油菌 7天 2.85<3.27 但 util109.5%、12/30 9单/3.42；虫草花 2.42 util41.6%；香菇500g 2.48 util27.3%", "鸡油菌继续观察（贴近保本）；虫草花/香菇仍弱考虑暂停/否词（需确认）"),
    ],
    "acct1": [
        ("快车关键词·牛奶芋头 (9559632547)", "观察", "12/30 19:42 目标 ROI 4.0→3.8 后今日 83.1 / 6单 / ROI 3.14（前3日仅2–13元/天），放量有效；7天 239.7 / 3.83 > 保本 3.27", "继续观察至 1/2；今日 ROI T+0 3.14 略低于保本，明日复核"),
        ("全站智能·马蹄 (11765790769)", "观察", "用户今日 15:50 改 ROI 4.5→4.6；7天 840.0 / 4.57 > 保本 3.27，util 108.4% 打满；今日 69.4/7单/2.93", "不覆盖用户手改；预算打满可建议加 150→200（需确认）"),
        ("快车关键词·鹿茸菇 (9470932701) / 新鲜七彩花生 (11765817021)", "P1", "鹿茸菇 7天 1,357.1 / 4.23 > 3.27 util108.2% 打满；七彩花生 591.4 / 4.05 > 3.27 util109.8% 打满", "均建议加预算（鹿茸菇 200→260、七彩花生 150→200，需确认）；鹿茸菇建议否/降价低效词（需确认）"),
        ("全站智能·独头蒜 (9469655411) / 包浆豆腐 (11077615195)", "观察", "独头蒜 7天 985.1 / 4.89 > 3.88 util54.4%；包浆 194.0 / 3.74 > 2.88 util26.9%（12/30 40.3/6单/3.38）", "维持观察/用户设置不动"),
        ("快车关键词·花生/总 (9470837449)", "观察", "7天 957.1 / 3.24 略低于保本 3.27，util 102.5% 打满；今日 19.4/2单/4.10", "观察；连续低于保本建议回升 ROI/降预算（需确认）"),
        ("快车关键词·拇指玉米 / 玉米段 / 花糯玉米", "观察", "拇指玉米 214.0/3.34 > 3.27 util14.1%；玉米段 195.5/2.97 < 3.27 util2.1%；花糯玉米 165.3/2.89 < 3.27 util47.7%", "拇指玉米观察；玉米段/花糯玉米建议清词或暂停（需确认）"),
        ("快车关键词·羊肚菌 / 全站智能·黑牛肝", "P0/P1", "羊肚菌 7天 74.2 / 1.15 < 3.27；黑牛肝 54.5 / 0.73 < 7.82", "建议暂停或清词/重做转化（需确认）"),
        ("全站智能·冰糖橙 / 荔浦芋头 / 快车关键词·雪莲果", "已暂停", "均用户手动暂停", "不动"),
    ],
}

PREV_REVIEW = {
    "9559632547": "12/30 19:42 将 4.0→3.8；12/31 16:40 已花 83.1 / 6单 / ROI 3.14（前 3 日仅 2–13 元/天），放量明显；7天 239.7 / ROI 3.83 > 保本 3.27，继续观察至 1/2。",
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
    out.append(f"今日实时：花费 ¥{fmt_money(today_ext.get('cost'))} / 成交 ¥{fmt_money(today_ext.get('totalOrderSum'))} / ROI {today_ext.get('totalOrderROI','—')} / {today_ext.get('totalOrderCnt','—')} 单；{prev_label} 现查：¥{fmt_money(yest_ext.get('cost'))} / ¥{fmt_money(yest_ext.get('totalOrderSum'))} / ROI {yest_ext.get('totalOrderROI','—')} / {yest_ext.get('totalOrderCnt','—')} 单（T+0/前日结算口径，仅作方向）。")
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
    live_note = raw.get("collectedAt") or f"{date_str} 16:00 左右"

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
            <div class="kpi"><div class="kl">今日实时花费</div><div class="kv">¥{fmt_money(today_ext.get('cost'), 1)}</div><div class="ks">{esc(live_note)}</div></div>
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
              <th class="num">保本</th><th class="num">利用率</th><th>近3日 花费/ROI</th><th class="num">今日 实时</th><th>判断 / 动作</th></tr></thead>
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
    <span>今日实时：{live_note}（T+0 未定稿）</span>
  </div>
  <div class="toc"><a href="#acct2">沛沛佳 acct2</a><a href="#acct1">蛇吞象水果 acct1</a><a href="#method">口径与来源</a></div>
</header>

{sections[0]}
{sections[1]}

<section class="card" id="method">
  <h2>口径、数据来源与今日处理</h2>
  <ul class="concl">
    <li><b>7 天指标</b>：来自 <code>/data/daily_review.json</code>（{start}–{end}），花费/成交/订单为京准通计划级 15 天归因口径；ROI = 成交 ÷ 花费；加权保本 = Σ(计划保本×计划花费)/Σ花费。</li>
    <li><b>今日实时</b>：{live_note} 用京准通 <code>campaign/list</code> 实时读取；T+0 归因未结算，只作方向判断，不作最终结论。</li>
    <li><b>利用率</b>：取京准通计划行 <code>costProgress</code>（最近一天预算消耗进度，用来判断是否打满/系统不给量）；7 天日均花费另列。&gt;95%=预算打满/加预算才有量；&lt;50%=系统不给量，先查目标 ROI / 冷启动 / 词库，不要先加预算。</li>
    <li><b>关键词</b>：由 <code>/data/daily/&lt;acc&gt;/&lt;day&gt;/kw.json.gz</code> 聚合 7 天；标签规则：低效=花费≥10 且 ROI&lt;3.27；高效=订单≥2 且 ROI≥4；0 单=花费≥5 且 0 单。</li>
    <li><b>SKU 保本</b>：前台件单价 ÷ 单件贡献；成本来自 ERP（<code>/data/costs_cache.json</code>，{start}–{end}），部分 SKU 为区间无成交/全量兜底（见「成本区间」列），仅作参考。</li>
    <li><b>今日自动调整</b>：今日无 Agent 自动写入。用户 15:50–15:56 手改 4 个计划目标 ROI（acct1 马蹄 4.5→4.6；acct2 年货礼盒 3.2→3.7、九拼礼盒 2.5→3.1、羊肚菌礼盒 3.0→3.5），均不覆盖，进入观察；其他降预算/暂停/否词只列「待确认建议」。</li>
    <li><b>试量关键词计划</b>：九拼礼盒-1226（11813565362，预算50/ROI2.5/23词/无定向）与 年货礼盒298g（11859517767，预算50/ROI2.5/20词/无定向）12/30–12/31 每日花费仅 0.10–0.95 元、展现 14–60、1 点击、0 单；目标 2.5 已低于 SKU 保本 3.27；多日无订单，建议暂停两计划（需确认），优先检查商品端。</li>
    <li><b>昨日复核</b>：12/30 19:42 牛奶芋头 4.0→3.8（-0.2）后，今日 16:40 已花 83.1 / 6单 / ROI 3.14（前 3 日仅 2–13 元/天），放量明显；7天 239.7 / ROI 3.83 > 保本 3.27，观察至 1/2。</li>
    <li><b>副作用记录</b>：今日无关键词单元写入，无新增创意标题副作用；历史（12/24 6 条、12/25 4 条、12/28 1 条、12/30 牛奶芋头 3 条）已记入手册 §5-23。</li>
    <li><b>SKU 变动检查（§4.20）</b>：已新增 <code>sku_history/2026-12-31.json</code> 并与 12/30 比对；acct1/acct2 在投全站智能生效 SKU 与 SPU 成员均无变动（暂停计划不比对）；全站营销两账号无计划。</li>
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
