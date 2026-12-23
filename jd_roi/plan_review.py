# -*- coding: utf-8 -*-
"""每日调计划：把「操盘经验」写成确定性规则，每天给出可执行的调整清单。

为什么单独一层
--------------
AI 会解释、会归因，但**不该由它决定算数与阈值**。这一层只做三件事：
  1. 用规则层的数字（保本 ROI / 放量线 / 花费 / 订单 / 分时）算出**该不该动**；
  2. 把判断落成结构化动作（暂停 / 调预算 / 调目标投产比 / 降价 / 加否定词 / 拉黑 SKU）；
  3. 每条动作都带证据数字与预期效果，供人工复核后再执行。

口径（不可动摇）
----------------
- 保本 ROI = 前台件单价 ÷ 单件贡献，直接用分析层每个计划/SKU 自己的 `breakeven`；
- 广告净利 ≈ 广告成交额 × 毛利率 − 花费，所以 ROI < 保本 = 净失血，不看平台 ROI；
- 预算利用率取京准通计划行的 `costProgress`（%），预算额取 `budget` 字段；
- 只给建议，不执行；待人工确认后才改计划。
- 成本口径异常（单件成本 > 售价）先标「先核对成本」，不直接判死刑。

每天怎么跑
----------
Web 服务内 APScheduler 每天 16:00（settings.DAILY_REVIEW_*）：
  1) 规则层 `build()` → data/daily_review.json/.md；
  2) 轻量 AI（analyze_ai.run_daily）按清单写成可执行动作 → data/daily_tips.json/.md；
  3) /ai 分析台顶部「今日调计划」卡片展示，可点「重新生成 AI 调计划」。

用法
----
  python -m jd_roi.plan_review                 # 本地最近 AI_RANGE_DAYS 天，打印清单
  python -m jd_roi.plan_review --days=3        # 指定天数
  python -m jd_roi.plan_review --start=... --end=...
  python -m jd_roi.plan_review --json          # 输出完整 JSON
  python -m jd_roi.plan_review --ai            # 规则清单 + 轻量 AI 调计划（约 1 分钟）
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import re
import sys
from pathlib import Path

from . import dailystore as ds, settings

# ---------------------------------------------------------------- 阈值
# 都按「区间天数」缩放：7 天和 3 天不能用同一把尺子。
_MIN_PLAN_COST_PER_DAY = 4.0      # 计划级：日均花费低于此值，不给强动作
_MIN_SKU_COST_PER_DAY = 4.0       # SKU 级：小额 SKU 的动作会淹没真正重要的计划，门槛抬高
_MIN_WORD_COST_PER_DAY = 1.5      # 词级
_ZERO_ORDER_COST_PER_DAY = 5.0    # 0 单但日均花费超过此值 = 吸血
_LOW_UTIL = 60.0                  # 预算利用率低于此值 = 花不出去
_HIGH_UTIL = 92.0                 # 高于此值 = 预算打满
_OVER_UTIL = 108.0                # 高于此值 = 超投
_OBSERVE_DAYS = 3                 # 人工调整后至少观察 3 天再动手（课程：至少跑 3~4 天）
_OP_KIND_LABEL = {
    "bid": "调出价/目标投产比", "budget": "改预算", "status": "改计划状态",
    "negative": "加否定词", "blacklist": "改商品黑名单", "keyword": "改关键词",
    "creative": "改创意/商品", "create": "新建计划", "delete": "删除计划", "other": "调整",
}

# 动作代码 → 中文（展示与 AI 共用，避免两套词）
ACTION_LABEL = {
    "pause_plan": "暂停计划",
    "cut_budget": "下调预算",
    "raise_budget": "上调预算",
    "raise_target_roi": "调高目标投产比",
    "lower_target_roi": "调低目标投产比",
    "lower_bid": "降低出价",
    "raise_bid": "提高出价",
    "negate_words": "加否定词",
    "blacklist_sku": "拉黑商品",
    "restructure": "改计划结构",
    "observe": "继续观察",
    "fix_data": "补齐数据映射",
}
PRIORITY_LABEL = {"P0": "今天处理", "P1": "本周处理", "P2": "有空再优化"}


def _f(v, d=0.0) -> float:
    try:
        if v is None or v == "":
            return d
        return float(v)
    except (TypeError, ValueError):
        return d


def _money(v) -> str:
    return f"{_f(v):,.0f}"


def _days_of(data: dict) -> int:
    rng = (data.get("meta") or {}).get("range") or {}
    try:
        return max((_dt.date.fromisoformat(str(rng["end"]))
                    - _dt.date.fromisoformat(str(rng["start"]))).days + 1, 1)
    except Exception:  # noqa: BLE001
        return 7


# ---------------------------------------------------------------- 预算利用率
def budget_usage(account: str, start: str, end: str) -> dict:
    """从按天计划行还原「每个计划的日预算 / 利用率 / 在投状态 / 连续无花费天数」。

    京准通计划行的 `costProgress` 就是预算消耗百分比；`budget` 是日预算。
    - `day`：该计划在区间内最后一天有行的日期（含 0 花费的行）；
    - `status`：该天京准通给的计划状态（"2"=在投，其它=暂停/预算用完等）；
    - `trailingZeroDays`：从区间最后一天往回数，连续没有花费的天数
      （用来识别「早就停投 / 已止血」的计划，别再对它下动作）。
    """
    days = ds.day_span(start, end)
    out: dict[str, dict] = {}
    for day in days:
        payload = ds.load_day(account, day, "jzt_campaign")
        for r in ((payload or {}).get("rows") or []):
            cid = str(r.get("campaignId") or "")
            if not cid:
                continue
            cost = _f(r.get("cost"))
            prog = _f(r.get("costProgress"))
            budget = _f(r.get("budget")) or (_f(r.get("dayBudget")))
            if not budget and cost > 0 and prog > 0:
                budget = cost / (prog / 100.0)
            e = out.setdefault(cid, {"costs": {}})
            e["costs"][day] = cost
            if day >= e.get("day", ""):
                e.update({"day": day, "cost": cost, "progress": prog,
                          "budget": round(budget, 2) if budget else 0.0,
                          "status": r.get("status"),
                          "statusLabel": "在投" if str(r.get("status")) == "2" else "已暂停",
                          "name": r.get("campaignName") or ""})
    for cid, e in out.items():
        costs = e.pop("costs", {})
        last_spend = max([d for d, c in costs.items() if c > 0], default="")
        zero = 0
        for d in reversed(days):
            if d > (e.get("day") or ""):        # 计划行已消失的天，也算没花钱
                zero += 1
                continue
            if costs.get(d, 0) > 0:
                break
            zero += 1
        e["lastSpendDay"] = last_spend
        e["trailingZeroDays"] = zero
    return out


# ---------------------------------------------------------------- 人工操作核对
def _parse_rename(detail: str) -> tuple[str, str]:
    """从「修改计划名称」日志里取 (旧名, 新名)。"""
    s = str(detail or "")
    m = re.search(r"由[“\"']?(.+?)[”\"']?修改为[“\"']?(.+?)[”\"']?\s*$", s)
    if not m:
        return "", ""
    return m.group(1).strip(" 【】“”\"'"), m.group(2).strip(" 【】“”\"'")


def rename_aliases(data: dict) -> dict:
    """计划改名历史：{旧名: 新名}。用来把 SKU 表/词表里的旧计划名对齐到当前名。"""
    alias: dict[str, str] = {}
    for op in (data.get("ops") or []):
        c = str(op.get("content") or "")
        if "修改计划名称" not in c and "计划名称" not in c:
            continue
        old, new = _parse_rename(op.get("detail") or "")
        if old and new and old != new:
            alias[old] = new
    return alias


def _alias_resolve(name: str, alias: dict) -> str:
    seen = set()
    cur = str(name or "")
    while cur in alias and cur not in seen:
        seen.add(cur)
        cur = alias[cur]
    return cur


def recent_plan_ops(data: dict, end: str, observe_days: int = _OBSERVE_DAYS) -> dict:
    """{(账号, campaignId): 观察期内最近一次人工操作}。

    口径：end 前 observe_days 天内、人工做的、会影响投放效果的操作（改出价/目标投产比、
    改预算、改状态、拉黑 SKU、否定词、新建计划…）。这类计划刚动过，按方法论
    「至少跑 3~4 天再调」→ 应进入「先观察」，不再重复给动作。
    """
    out: dict = {}
    try:
        end_d = _dt.date.fromisoformat(str(end))
    except (TypeError, ValueError):
        return out
    useful = {"bid", "budget", "status", "negative", "blacklist", "keyword", "creative", "create"}
    for op in (data.get("adjustments") or []):
        if not op.get("manual") or op.get("kind") not in useful:
            continue
        day = str(op.get("day") or "")
        if not day:
            continue
        try:
            gap = (end_d - _dt.date.fromisoformat(day)).days
        except ValueError:
            continue
        if gap < 0 or gap >= observe_days:
            continue
        cid = str(op.get("campaignId") or "")
        if not cid:
            continue
        key = (op.get("account"), cid)
        prev = out.get(key)
        if not prev or day >= str(prev.get("day") or ""):
            out[key] = op
    return out


def _short_val(s: str) -> str:
    v = str(s or "").strip().strip("｜|").strip("“”\"' ")
    v = re.sub(r"^(?:期望成交投产比|目标成交投产比|目标投产比|统一日预算|每日预算|日预算)[：:]\s*", "", v)
    return v.strip("｜| ")


def _op_desc(op: dict) -> str:
    """把操作压成一句短话：「调出价/目标投产比 4.80→5.10」。"""
    kind = str(op.get("kind") or "")
    label = _OP_KIND_LABEL.get(kind, "调整")
    content = str(op.get("content") or "")
    detail = str(op.get("detail") or "")
    if kind == "status" and "创意" in content:
        label = "改创意状态"
    m = re.search(r"由[“\"']?(.+?)[”\"']?修改为[“\"']?(.+?)[”\"']?\s*$", detail)
    if m:
        a, b = _short_val(m.group(1)), _short_val(m.group(2))
        # 只保留简短取值（如 4.80→5.10）；「自动提升预算」这类长配置串退回只报类别
        if a and b and len(a) <= 16 and len(b) <= 16:
            return f"{label} {a}→{b}"
    if kind == "blacklist":
        return f"{label}（已拉黑部分 SKU）"
    if kind == "status":
        mm = re.search(r"(暂停|有效|启动|预算用完)", detail)
        if mm and "暂停" in mm.group(1):
            return f"{label}（已暂停）"
    return label


# ---------------------------------------------------------------- 主流程
def build(data: dict, account: str | None = None, today: str | None = None) -> dict:
    """根据 analyze2 的结构生成每日调计划清单（纯本地、无网络）。"""
    meta = data.get("meta") or {}
    rng = meta.get("range") or {}
    start, end = str(rng.get("start") or ""), str(rng.get("end") or "")
    days = _days_of(data)
    be_blend = _f(meta.get("breakevenBlend")) or _f(meta.get("breakevenFlat"))
    be_flat = _f(meta.get("breakevenFlat"))

    min_plan = max(_MIN_PLAN_COST_PER_DAY * days, 20.0)
    min_sku = max(_MIN_SKU_COST_PER_DAY * days, 10.0)
    min_word = max(_MIN_WORD_COST_PER_DAY * days, 8.0)
    zero_cost = max(_ZERO_ORDER_COST_PER_DAY * days, 25.0)

    acct_labels = {a.get("key"): a.get("label") or a.get("key")
                   for a in (data.get("accounts") or [])}
    keys = {account} if account else None
    usage = {}
    for k in acct_labels:
        if keys and k not in keys:
            continue
        if start and end:
            usage[k] = budget_usage(k, start, end)

    actions: list[dict] = []
    plan_rows: list[dict] = []
    sku_rows: list[dict] = []
    hold_list: list[dict] = []          # 规则层已核对：刚调过/观察期内，先不动
    stopped_list: list[dict] = []       # 已暂停 / 连续多天无花费 = 已止血，不再下动作
    notes: list[str] = []
    seen_plan_action: set[tuple[str, str]] = set()
    alias = rename_aliases(data)
    recent_map = recent_plan_ops(data, end) if end else {}
    if meta.get("costUnranged"):
        notes.append("成本口径异常：本轮成本表未按所选区间（用了整表历史均价），保本 ROI 可能有偏差——"
                     "先别按它下止损动作，等成本表按区间刷新后再看。")
    # ERP 新接口口径（2026-12）：unitProfit 优先；_period 区分区间真实成交/全量兜底/入仓资料价；
    # meta.sku_missing 是请求了但上游没找到的 SKU。把影响判断的口径异常先提示出来。
    cov_cost = meta.get("costCoverage") or {}
    pc = cov_cost.get("periodCounts") or {}
    if pc.get("all") or pc.get("spec"):
        notes.append(
            f"成本口径：{pc.get('all', 0)} 个 SKU 所选区间无成交（_period=all，成本/毛利用全量历史兜底，"
            f"_qty=0、periodProfit=0，不代表区间真实成交成本）；{pc.get('spec', 0)} 个为入仓品仅资料价"
            f"（_period=spec）；对这类 SKU 的毛利判断要留余地。")
    missing_cost = cov_cost.get("skuMissing") or []
    if missing_cost:
        notes.append(
            "ERP 未找到这些 SKU 的成本（meta.sku_missing）："
            + "、".join(str(x) for x in missing_cost[:8])
            + ("…" if len(missing_cost) > 8 else "")
            + "；请核对商品编码/店铺，改完可用 refresh=1 立即刷新。")

    # 成本口径异常：单件成本明显高于售价（gross 低于售价一半或毛利率 < -50%）。
    # 这类 SKU 的「保本线」是错的，不能据此让用户拉黑/暂停，只能先让他核对成本。
    suspect_skus: dict[str, str] = {}
    suspect_plan_cost: dict[str, float] = {}
    suspect_plan_reasons: dict[str, list[str]] = {}
    for s in (data.get("skus") or []):
        cp = s.get("costParams") or {}
        aov = _f(cp.get("aov"))
        gross = _f(cp.get("grossPerOrder"))
        margin = _f(cp.get("margin"))
        if aov > 0 and (gross < -0.5 * aov or margin < -0.5):
            sid = str(s.get("skuId") or "")
            why = (f"{sid} 件单价 ¥{aov:.2f}，单件成本却让毛利变成 ¥{gross:.2f}"
                   f"（毛利率 {margin * 100:.0f}%），大概率是 ERP 规格/单位没对上")
            suspect_skus[sid] = why
            w2 = (s.get("wins") or {}).get("w2") or {}
            for pn in (s.get("plans") or []):
                suspect_plan_cost[pn] = suspect_plan_cost.get(pn, 0.0) + _f(w2.get("cost"))
                suspect_plan_reasons.setdefault(pn, []).append(why)
    if suspect_skus:
        notes.append(f"有 {len(suspect_skus)} 个 SKU 的成本明显高于售价，保本线不可信；"
                     f"相关计划先核对 ERP 规格/单位，再决定是否止损。")

    def add(action: dict, impact: float) -> None:
        action.setdefault("confirm", True)
        action.setdefault("priorityLabel", PRIORITY_LABEL.get(action.get("priority"), ""))
        action["_impact"] = round(impact, 2)
        actions.append(action)

    # ---------- 计划级 ----------
    for p in (data.get("plans") or []):
        acct = p.get("account")
        if keys and acct not in keys:
            continue
        wins = p.get("wins") or {}
        w2 = wins.get("w2") or {}
        w1 = wins.get("w1") or {}
        w0 = wins.get("w0") or {}
        cost = _f(w2.get("cost"))
        roi = _f(w2.get("roi"))
        ord_ = int(_f(w2.get("ord")))
        if cost <= 0:
            continue
        be = _f(p.get("breakeven"))
        grow = _f(p.get("growLine")) or (be * 1.25 if be > 0 else 0.0)
        cid = str(p.get("campaignId") or "")
        name = p.get("name") or cid
        u = (usage.get(acct) or {}).get(cid) or {}
        util = _f(u.get("progress"))
        budget = _f(u.get("budget"))
        status = u.get("statusLabel") or ""
        daily_cost = cost / days
        roi1 = _f(w1.get("roi"))
        cost1 = _f(w1.get("cost"))
        roi0 = _f(w0.get("roi"))
        plan_type = p.get("typeLabel") or ""
        sus_cost = suspect_plan_cost.get(name, 0.0)
        plan_suspect = bool(sus_cost >= cost * 0.3)

        plan_rows.append({
            "campaignId": cid, "name": name, "account": acct,
            "accountLabel": acct_labels.get(acct, acct), "type": plan_type,
            "status": status, "cost": round(cost, 1), "dailyCost": round(daily_cost, 1),
            "ord": ord_, "roi": round(roi, 2), "roiW1": round(roi1, 2),
            "roiW0": round(roi0, 2), "breakeven": be, "growLine": grow,
            # 单件毛利（元/件）· 单均毛利（单件毛利 × 件/单）· CPA（花费÷订单）· 单均净利
            "unitProfit": p.get("unitProfit"), "itemsPerOrder": p.get("itemsPerOrder"),
            "profitPerOrder": p.get("profitPerOrder"), "breakevenCpa": p.get("breakevenCpa"),
            "cpa": p.get("cpa"), "netPerOrder": p.get("netPerOrder"),
            "budget": budget, "budgetUtil": round(util, 1) if util else None,
            "costMapped": bool(p.get("costMapped")), "costSuspect": plan_suspect,
        })
        row = plan_rows[-1]

        # 0) 先核对现实：
        #    a) 最新状态不是「在投」（已暂停/预算用完…）→ 已经止血，不再给动作；
        #    b) 连续 3 天以上没花费 → 视为已停投。
        zero_days = int(u.get("trailingZeroDays") or 0)
        paused = bool(u) and str(u.get("status")) != "2"
        if paused or zero_days >= 3:
            why = (f"最新状态：{status or '已暂停'}（{u.get('day') or '—'}）" if paused
                   else f"近 {zero_days} 天无花费（已停投）")
            stopped_list.append({
                "campaignId": cid, "planName": name, "account": acct,
                "accountLabel": acct_labels.get(acct, acct), "type": plan_type,
                "reason": why, "cost": round(cost, 1), "roi": round(roi, 2),
            })
            row["stopped"] = why
            continue

        # 0.5) 观察期内刚人工调过（改目标投产比/预算/出价/拉黑 SKU/新建…）：
        #      按「至少跑 3~4 天再调」，列入先观察，不重复下动作（避免把止血动作再说一遍）
        op = recent_map.get((acct, cid))
        if op:
            op_day = str(op.get("day") or "")
            hold_until = (_dt.date.fromisoformat(op_day)
                          + _dt.timedelta(days=_OBSERVE_DAYS)).isoformat()
            desc = _op_desc(op)
            reason = (f"{op_day[5:]} 已{desc}，先观察满 {_OBSERVE_DAYS} 天"
                      f"（至 {hold_until[5:]}）")
            hold_list.append({
                "campaignId": cid, "planName": name, "account": acct,
                "accountLabel": acct_labels.get(acct, acct), "type": plan_type,
                "opDay": op_day, "opKind": op.get("kind"), "opDesc": desc,
                "holdUntil": hold_until, "reason": reason,
                "cost": round(cost, 1), "roi": round(roi, 2),
            })
            row["hold"] = reason
            continue

        base = {"account": acct, "accountLabel": acct_labels.get(acct, acct),
                "campaignId": cid, "planName": name, "targetType": "计划",
                "target": name}
        cpa_v, gpo_v = _f(p.get("cpa")), _f(p.get("profitPerOrder"))
        cpa_seg = (f"，CPA ¥{cpa_v:.2f} vs 单均毛利 ¥{gpo_v:.2f}"
                   f"（单均净利 ¥{_f(p.get('netPerOrder')):+.2f}）"
                   if (cpa_v > 0 and gpo_v > 0) else "")
        ev = (f"{days} 天花费 ¥{_money(cost)}（日均 ¥{_money(daily_cost)}），"
              f"ROI {roi:.2f} vs 保本 {be:.2f} / 放量线 {grow:.2f}，{ord_} 单"
              + cpa_seg
              + (f"，预算利用率 {util:.0f}%" if util else "")
              + (f"，状态{status}" if status else ""))

        # 1) 卖一件亏一件：毛利率 <= 0，广告只是放大亏损
        #    但若成本口径本身可疑（成本远高于售价），先让用户核对，不直接判死刑。
        if be <= 0 and cost >= min_plan:
            if plan_suspect:
                add({**base, "priority": "P1", "code": "fix_data",
                     "action": "先核对成本口径，再决定是否停投",
                     "params": {"note": "该计划花费主要来自成本异常的 SKU"},
                     "evidence": ev + "；" + "；".join(suspect_plan_reasons.get(name) or []),
                     "reason": ("保本线为 0 是因为单件成本算出来高于售价，这更像 ERP 规格/单位没对上，"
                                "而不是货真的亏；先核对成本，避免把好货误杀。"),
                     "expected": "成本修正后重新判断是否止损"}, daily_cost * 0.5)
                seen_plan_action.add((cid, "fix_data"))
                continue
            add({**base, "priority": "P0", "code": "pause_plan", "action": "暂停计划",
                 "params": {"mode": "暂停"},
                 "evidence": ev + "；该计划内商品毛利率≤0（卖一件亏一件）",
                 "reason": "保本 ROI 不存在说明单件贡献≤0，继续投放只会按花费等比放大亏损。",
                 "expected": f"止血约 ¥{_money(daily_cost)}/天"}, daily_cost)
            seen_plan_action.add((cid, "pause_plan"))
            continue

        # 2) 高花费 0 单 = 吸血计划
        if ord_ == 0 and cost >= zero_cost:
            add({**base, "priority": "P0", "code": "pause_plan", "action": "暂停计划",
                 "params": {"mode": "暂停", "after": "复盘搜索词与商品匹配后再开"},
                 "evidence": ev + "；0 单",
                 "reason": "有花费无成交属于吸血计划：先停掉，再查词是否跑偏、商品/价格是否有竞争力。",
                 "expected": f"止血约 ¥{_money(daily_cost)}/天"}, daily_cost)
            seen_plan_action.add((cid, "pause_plan"))
            continue

        if be <= 0:
            continue

        below = roi < be
        below_before = cost1 > 0 and roi1 < be
        # 3) 低于保本：按「是否连续 / 是否恶化」分层处理
        if below and cost >= min_plan:
            if plan_suspect:
                add({**base, "priority": "P1", "code": "fix_data",
                     "action": "先核对成本口径，再决定止损幅度",
                     "params": {"note": "该计划花费主要来自成本异常的 SKU"},
                     "evidence": ev + "（保本线疑似被异常成本拉低）；"
                                 + "；".join(suspect_plan_reasons.get(name) or []),
                     "reason": ("ROI 低于保本线，但这条保本线主要由成本口径异常的 SKU 撑出来；"
                                "先核对 ERP 规格/单位，避免按错误的保本线误杀计划。"),
                     "expected": "成本修正后重新跑一次判断"}, daily_cost * 0.5)
                seen_plan_action.add((cid, "fix_data"))
                continue
            worse = below_before and roi < roi1
            if worse:
                pri, code, act = "P0", "cut_budget", "下调预算并收缩"
                params = {"budget_pct": -50 if plan_type in ("智能化", "全站智能") else -30,
                          "target_roi": round(max(be * 1.05, roi * 1.05), 2)
                          if plan_type in ("智能化", "全站智能") else None,
                          "bid_pct": -15 if plan_type == "快车-关键词" else None}
                reason = ("连续两期低于保本且本期更差：说明不是短期波动，继续按原价投就是净失血；"
                          "先把预算砍半、把目标投产比抬到保本线之上，观察 3 天。")
                expected = f"预计减少失血 ¥{_money(daily_cost * 0.5)}/天"
                impact = daily_cost
            elif below_before and roi1 > 0 and roi > roi1:
                pri, code, act = "P1", "observe", "继续观察（ROI 环比回升）"
                params = {"days": 3, "note": "ROI 环比回升但仍低于保本，先观察 2~3 天；不回升再收缩"}
                reason = ("上一期也低于保本，但本期 ROI 环比回升：说明调整在起效，"
                          "按「至少跑 3~4 天再调」先观察，避免来回折腾把数据打断。")
                expected = "3 天内 ROI 回到保本线以上"
                impact = daily_cost * 0.3
            elif below_before:
                pri, code, act = "P0", "pause_plan", "暂停或重构"
                params = {"mode": "暂停", "rebuild": "保留高效词/人群，新建小预算计划重跑"}
                reason = "连续两期低于保本线，属于结构性亏损；先停掉，用高效词/高转化人群重构后再投。"
                expected = f"止血约 ¥{_money(daily_cost)}/天"
                impact = daily_cost
            else:
                pri, code, act = "P1", "cut_budget", "下调预算"
                params = {"budget_pct": -30,
                          "target_roi": round(be * 1.05, 2) if plan_type in ("智能化", "全站智能") else None,
                          "bid_pct": -10 if plan_type == "快车-关键词" else None}
                reason = ("本期跌破保本线但上一期还达标：先按 -30% 预算/-10% 出价收缩，"
                          "同时查是不是新增了低效词或人群，给 3 天观察期。")
                expected = f"预计减少失血 ¥{_money(daily_cost * 0.3)}/天"
                impact = daily_cost * 0.6
            add({**base, "priority": pri, "code": code, "action": act,
                 "params": {k: v for k, v in params.items() if v is not None},
                 "evidence": ev, "reason": reason, "expected": expected}, impact)
            seen_plan_action.add((cid, code))
            continue

        # 4) 达到放量线：加预算 / 放量
        if roi >= grow and cost >= min_plan:
            if util >= _HIGH_UTIL or not util:
                new_budget = int(math.ceil((budget or daily_cost * 1.2) * 1.3 / 10.0) * 10)
                add({**base, "priority": "P1", "code": "raise_budget", "action": "上调预算",
                     "params": {"budget_new": new_budget, "budget_pct": 30},
                     "evidence": ev + "；已达放量线"
                                 + (f"，预算已用 {util:.0f}%" if util else ""),
                     "reason": "ROI 达到放量线（保本×1.25）且预算已打满，说明是预算卡住了规模，不是货不行。",
                     "expected": f"预算 {budget:.0f} → {new_budget}，按当前 ROI 预计多成交 ¥{_money(daily_cost * 0.3 * roi)}/天"
                                 if budget else "预算 +30%，按当前 ROI 放量"},
                    daily_cost)
            else:
                add({**base, "priority": "P2", "code": "raise_bid", "action": "提高出价 / 扩词放量",
                     "params": {"bid_pct": 10, "note": "先加 10% 出价或补 5~10 个精准长尾词"},
                     "evidence": ev + "；已达放量线但预算没用满",
                     "reason": "ROI 够高但拿不到量，瓶颈在出价/词量，不在预算；先小步提价测试。",
                     "expected": "目标把日点击提升 20%~30%，同时 ROI 不低于保本"},
                    daily_cost * 0.5)
            continue

        # 5) 达标但花不出去：提价 / 放宽
        if be <= roi < grow and util and util < _LOW_UTIL and cost >= min_plan * 0.5:
            if plan_type in ("智能化", "全站智能"):
                code, act = "lower_target_roi", "调低目标投产比（放宽投放）"
                params = {"target_roi": round(be * 1.02, 2),
                          "note": "目标压到保本线附近，让系统敢花钱"}
            else:
                code, act = "raise_bid", "提高出价 / 扩词"
                params = {"bid_pct": 10, "note": "加 10% 出价并补精准长尾词"}
            add({**base, "priority": "P1", "code": code, "action": act,
                 "params": params, "evidence": ev + f"；预算只用 {util:.0f}%",
                 "reason": ("ROI 在保本线上但预算花不出去：要么出价太低拿不到展现，"
                            "要么词/人群太小；先提价/放宽目标，观察 3 天点击是否上来。"),
                 "expected": "日点击 +20% 左右，ROI 守住保本线"}, daily_cost * 0.4)
            continue

        # 6) 超投且不达标：把预算收回实际花费
        if util > _OVER_UTIL and roi < be and cost >= min_plan:
            add({**base, "priority": "P1", "code": "cut_budget", "action": "下调预算",
                 "params": {"budget_new": int(math.ceil(daily_cost / 10.0) * 10)},
                 "evidence": ev + f"；超预算投放（{util:.0f}%）",
                 "reason": "已经超投且 ROI 低于保本，先把日预算收回到实际日均花费，避免继续放大亏损。",
                 "expected": f"预算收回到约 ¥{_money(daily_cost)}/天"}, daily_cost * 0.5)
            continue

        # 7) ROI 突然腰斩但仍在保本线上：观察 + 查词
        if roi1 > 0 and roi < roi1 * 0.65 and roi >= be and cost >= min_plan:
            add({**base, "priority": "P2", "code": "observe", "action": "观察并查词",
                 "params": {"days": 3, "note": "对比近 3 天搜索词，排除跑偏大词"},
                 "evidence": ev + f"；上一期 ROI {roi1:.2f}",
                 "reason": "ROI 环比腰斩但仍在保本线之上，先别急着降价；优先查是不是新增了低效词/泛人群。",
                 "expected": "3 天内恢复到上一期 ROI 的 80% 以上"}, daily_cost * 0.3)
            continue

        # 8) 有花费但成本没映射：结论不可信，先补数据
        if not p.get("costMapped") and cost >= min_plan:
            add({**base, "priority": "P2", "code": "fix_data", "action": "补齐成本映射",
                 "params": {"note": "该计划内 SKU 未匹配到 ERP 成本，保本线退回了全店口径"},
                 "evidence": ev + "；成本未映射",
                 "reason": "保本线不准时，所有 ROI 判断都会失真；先核对 SKU 与成本表/ERP 的对应关系。",
                 "expected": "让该计划用上 SKU 自己的保本线"}, 0)

    # ---------- SKU 级 ----------
    hold_stop_names = {x.get("planName") for x in (hold_list + stopped_list) if x.get("planName")}
    active_names = {r["name"] for r in plan_rows if not r.get("hold") and not r.get("stopped")}
    seen_sku = set()
    sku_candidates = [s for s in (data.get("skus") or [])
                      if not str(s.get("skuId") or "").startswith("spu:")]
    for s in sku_candidates:
        accts = s.get("adAccounts") or []
        if keys and not (set(accts) & keys):
            continue
        w2 = (s.get("wins") or {}).get("w2") or {}
        cost = _f(w2.get("cost"))
        ord_ = int(_f(w2.get("ord")))
        if cost <= 0:
            continue
        be = _f(s.get("breakeven"))
        grow = _f(s.get("growLine")) or (be * 1.25 if be > 0 else 0.0)
        roi = _f(w2.get("roi"))
        sid = str(s.get("skuId") or "")
        if sid in seen_sku:
            continue
        acct = accts[0] if accts else ""
        name = (s.get("name") or sid)[:40]
        # SKU 表里的计划名可能是改名前旧名（娃娃菜→四合一+西兰苔）：先对齐到当前名
        rel_plans = [_alias_resolve(str(x), alias) for x in (s.get("plans") or [])]
        # 关联计划全部已暂停/在观察期 → 不对这个 SKU 下动作（计划层面已处理/已止血）
        if rel_plans and all(x in hold_stop_names for x in rel_plans):
            continue
        plan_name = (next((x for x in rel_plans if x in active_names), "")
                     or (rel_plans[0] if rel_plans else ""))
        est2 = (s.get("est") or {}).get("w2") or {}
        sku_rows.append({"skuId": sid, "name": name, "account": acct,
                         "accountLabel": acct_labels.get(acct, acct),
                         "cost": round(cost, 1), "ord": ord_, "roi": round(roi, 2),
                         "breakeven": be, "growLine": grow,
                         "unitProfit": s.get("unitProfit"), "profitPerOrder": est2.get("grossPerOrder"),
                         "cpa": est2.get("cpa"), "netPerOrder": est2.get("netPerOrder"),
                         "costPeriod": s.get("costPeriod"),
                         "plan": plan_name, "costSource": s.get("costSource")})
        base = {"account": acct, "accountLabel": acct_labels.get(acct, acct),
                "campaignId": "", "planName": plan_name or "（跨计划）",
                "targetType": "商品", "target": name, "skuId": sid}
        s_cpa, s_gpo = _f(est2.get("cpa")), _f(est2.get("grossPerOrder"))
        s_seg = (f"，单件毛利 ¥{_f(s.get('unitProfit')):.2f} × {_f(est2.get('itemsPerOrder')):.2f} 件/单"
                 f" = 单均毛利 ¥{s_gpo:.2f}，CPA ¥{s_cpa:.2f}（单均净利 ¥{s_gpo - s_cpa:+.2f}）"
                 if (s_cpa > 0 and s_gpo > 0) else "")
        s_per = {"all": "，成本为区间无成交的全量兜底", "spec": "，入仓品仅资料价"}.get(
            str(s.get("costPeriod") or ""), "")
        ev = (f"SKU {sid} 本期花费 ¥{_money(cost)}，ROI {roi:.2f} vs 保本 {be:.2f}，"
              f"{ord_} 单（成本来源 {s.get('costSource') or '全店口径'}{s_per}）" + s_seg)
        if be <= 0 and cost >= min_sku:
            if sid in suspect_skus:
                add({**base, "priority": "P1", "code": "fix_data",
                     "action": "先核对该 SKU 的成本/规格",
                     "params": {"skuId": sid},
                     "evidence": ev + "；" + suspect_skus[sid],
                     "reason": ("保本线为 0 是因为成本算出来高于售价，更像 ERP 规格/单位没对上，"
                                "不是货真的亏；先核对成本，避免误拉黑。"),
                     "expected": "成本修正后再判断是否拉黑"}, cost * 0.5)
                seen_sku.add(sid)
                continue
            add({**base, "priority": "P0", "code": "blacklist_sku", "action": "拉黑商品 / 停投",
                 "params": {"skuId": sid, "note": "毛利率≤0，卖一件亏一件"},
                 "evidence": ev, "reason": "该 SKU 单件贡献≤0，广告成交越多亏越多，必须先停投。",
                 "expected": f"止血约 ¥{_money(cost / days)}/天"}, cost)
            seen_sku.add(sid)
            continue
        if be > 0 and roi < be * 0.9 and cost >= min_sku:
            add({**base, "priority": "P1", "code": "blacklist_sku", "action": "拉黑商品 / 降权",
                 "params": {"skuId": sid, "note": "先拉黑 3~5 天，改价/改内功后再放出来"},
                 "evidence": ev,
                 "reason": ("SKU 级 ROI 明显低于自己的保本线：不是计划的问题，是这个货的转化/价格"
                            "撑不起点击成本；先拉黑止损，改内功后再试。"),
                 "expected": f"预计减少失血 ¥{_money(cost / days * 0.7)}/天"}, cost * 0.7)
            seen_sku.add(sid)
            continue
        if ord_ == 0 and cost >= max(zero_cost / 2, min_sku):
            add({**base, "priority": "P1", "code": "blacklist_sku", "action": "拉黑商品",
                 "params": {"skuId": sid},
                 "evidence": ev + "；0 单",
                 "reason": "有花费 0 单，先拉黑排查详情页/价格/评价，别让它继续吃预算。",
                 "expected": f"止血约 ¥{_money(cost / days)}/天"}, cost * 0.6)
            seen_sku.add(sid)
            continue
        if roi >= grow and cost >= min_sku * 1.5:
            add({**base, "priority": "P2", "code": "raise_budget", "action": "给高 ROI 商品加量",
                 "params": {"skuId": sid, "note": "单独建计划或提高该商品在计划内的权重"},
                 "evidence": ev + "；已达放量线",
                 "reason": "SKU 自身 ROI 超过放量线，值得单独给预算/单独建计划，别被低效 SKU 摊薄。",
                 "expected": "按当前 ROI 放量，贡献更多净利"}, cost * 0.4)
            seen_sku.add(sid)

    # ---------- 词级：只对快车关键词计划给否定/降价 ----------
    plan_type_by_name = {p.get("name"): p.get("typeLabel") for p in (data.get("plans") or [])}
    plan_id_by_name = {p.get("name"): str(p.get("campaignId") or "")
                       for p in (data.get("plans") or [])}
    words_root = data.get("words") or {}
    for acct, by_win in words_root.items():
        if keys and acct not in keys:
            continue
        for raw_name, pv in ((by_win or {}).get("w2") or {}).items():
            # words 的键是计划名（搜索词接口只返回 campaignName），要换回真实 campaignId
            pname = _alias_resolve(str(raw_name), alias)
            if pname in hold_stop_names:
                continue                      # 计划已暂停/在观察期，不再给词级动作
            plan_type = plan_type_by_name.get(pname) or ""
            cid = plan_id_by_name.get(pname) or ""
            bank = (pv or {}).get("sw") or (pv or {}).get("kw") or []
            # 「智能匹配关键词」是平台自动匹配的占位词，不是可否定/降价的真实词
            bank = [w for w in bank
                    if "智能匹配" not in str(w.get("word") or "")]
            if not bank:
                continue
            waste = sorted([w for w in bank if w.get("kind") == "waste"
                            and _f(w.get("cost")) >= min_word], key=lambda x: -_f(x.get("cost")))
            low = sorted([w for w in bank if w.get("kind") == "low"
                          and _f(w.get("cost")) >= min_word], key=lambda x: -_f(x.get("cost")))
            if not waste and not low:
                continue
            plan_name = pname
            if "关键词" in plan_type or plan_type == "快车-关键词":
                if waste:
                    top = waste[:3]
                    wsum = sum(_f(w.get("cost")) for w in top)
                    add({"account": acct, "accountLabel": acct_labels.get(acct, acct),
                         "campaignId": cid, "planName": plan_name, "targetType": "关键词",
                         "target": "、".join(str(w.get("word")) for w in top),
                         "priority": "P1", "code": "negate_words", "action": "加否定词（精确匹配）",
                         "params": {"words": [str(w.get("word")) for w in top], "match": "exact"},
                         "evidence": (f"这些词本期共花 ¥{_money(wsum)}、0 单："
                                      + "；".join(f"{w.get('word')}(¥{_money(w.get('cost'))})"
                                                 for w in top)),
                         "reason": "关键词计划有否定词入口；高花费 0 单的吸血词必须否掉，"
                                   "否则会持续吃掉预算。",
                         "expected": f"止损约 ¥{_money(wsum / days)}/天"}, wsum)
                if low:
                    top = low[:2]
                    add({"account": acct, "accountLabel": acct_labels.get(acct, acct),
                         "campaignId": cid, "planName": plan_name, "targetType": "关键词",
                         "target": "、".join(str(w.get("word")) for w in top),
                         "priority": "P2", "code": "lower_bid", "action": "降价或否定低效词",
                         "params": {"words": [str(w.get("word")) for w in top], "bid_pct": -20},
                         "evidence": "；".join(
                             f"{w.get('word')} 花 ¥{_money(w.get('cost'))} / {w.get('ord')} 单 / ROI {_f(w.get('roi')):.2f}（保本 {_f(w.get('be')):.2f}）"
                             for w in top),
                         "reason": "有成交但 ROI 低于保本：先降价 20% 或改精确匹配，仍不达标再否定。",
                         "expected": "把词 ROI 拉回保本线附近"}, 0)
            else:
                wsum = sum(_f(w.get("cost")) for w in (waste + low))
                if wsum >= min_plan:
                    add({"account": acct, "accountLabel": acct_labels.get(acct, acct),
                         "campaignId": cid, "planName": plan_name, "targetType": "计划",
                         "target": plan_name,
                         "priority": "P2", "code": "restructure", "action": "无否定入口：调目标/拉黑商品",
                         "params": {"note": "智能化/全站智能没有否定词入口，只能调目标投产比或拉黑商品"},
                         "evidence": f"低效/0 单词本期共花 ¥{_money(wsum)}",
                         "reason": "智能类计划没有否定词入口，只能从目标投产比和商品黑名单下手。",
                         "expected": "把低效流量挤掉"}, wsum)

    # ---------- SPU 级未归集 ----------
    spu_cost: dict[str, float] = {}
    for s in (data.get("skus") or []):
        sid = str(s.get("skuId") or "")
        if not sid.startswith("spu:"):
            continue
        accts = s.get("adAccounts") or []
        if keys and not (set(accts) & keys):
            continue
        w2 = (s.get("wins") or {}).get("w2") or {}
        spu_cost[sid[4:]] = spu_cost.get(sid[4:], 0.0) + _f(w2.get("cost"))
    for spu, c in sorted(spu_cost.items(), key=lambda x: -x[1]):
        if c <= 0:
            continue
        notes.append(f"SPU {spu} 有 ¥{_money(c)} 花费取不到在投 SKU（平台 ad/list 未返回），"
                     f"只能按 SPU 记账，不参与 SKU 级利润结论。")

    # ---------- 汇总 ----------
    be_show = be_blend
    if be_blend and be_flat and (be_blend > be_flat * 1.8 or be_blend < be_flat * 0.55):
        notes.append(f"整店加权保本 ROI {be_blend:.2f} 与全店口径 {be_flat:.2f} 差距过大，"
                     f"说明有高成交低毛利的 SKU 在拉低整体保本线；总览改用全店口径 {be_flat:.2f}，"
                     f"重点仍看每个计划/SKU 自己的保本线。")
        be_show = be_flat
    cost_sum = sum(_f((p.get("wins") or {}).get("w2", {}).get("cost")) for p in (data.get("plans") or [])
                   if not keys or p.get("account") in keys)
    amt_sum = sum(_f((p.get("wins") or {}).get("w2", {}).get("amt")) for p in (data.get("plans") or [])
                  if not keys or p.get("account") in keys)
    roi_sum = round(amt_sum / cost_sum, 2) if cost_sum else 0.0
    # 整店平均订单成本 CPA（花费÷订单）对比单均毛利（按订单数加权的计划单均毛利）
    ord_sum = sum(int(_f(r.get("ord"))) for r in plan_rows)
    kpi_cpa = round(cost_sum / ord_sum, 2) if ord_sum else None
    kpi_gpo = (round(sum(_f(r.get("profitPerOrder")) * int(_f(r.get("ord")))
                         for r in plan_rows) / ord_sum, 2) if ord_sum else None)
    kpi_net = (round(kpi_gpo - kpi_cpa, 2)
               if (kpi_cpa is not None and kpi_gpo is not None) else None)
    bleed = sum(_f(a.get("_impact")) for a in actions
                if a.get("priority") in ("P0", "P1") and a.get("code") in
                ("pause_plan", "cut_budget", "blacklist_sku", "negate_words", "lower_bid"))
    sorted_actions = sorted(actions, key=lambda a: ({"P0": 0, "P1": 1, "P2": 2}.get(a.get("priority"), 3),
                                                    -_f(a.get("_impact"))))
    # 同类小额动作只保留最关键的几条：日报要能落地，不是把所有 SKU 都列一遍。
    caps = {("P1", "blacklist_sku"): 10, ("P2", "lower_bid"): 6, ("P2", "raise_bid"): 6,
            ("P2", "raise_budget"): 6, ("P2", "restructure"): 5, ("P2", "fix_data"): 3}
    kept, dropped = [], {}
    count: dict[tuple, int] = {}
    for a in sorted_actions:
        key = (a.get("priority"), a.get("code"))
        limit = caps.get(key)
        if limit is not None and count.get(key, 0) >= limit:
            dropped[key] = dropped.get(key, 0) + 1
            continue
        count[key] = count.get(key, 0) + 1
        kept.append(a)
    sorted_actions = kept
    if dropped:
        n_drop = sum(dropped.values())
        notes.append(f"另有 {n_drop} 条同类型的小额动作未列出（多为低花费 SKU/词），"
                     f"先把上面花费大的处理完再看。")
    for i, a in enumerate(sorted_actions, 1):
        a["id"] = f"A{i}"
        a.pop("_impact", None)

    review = {
        "generatedAt": settings.now_str("%Y-%m-%d %H:%M"),
        "range": {"start": start, "end": end, "days": days},
        "account": account or "all",
        "accounts": [{"key": k, "label": acct_labels.get(k, k)}
                     for k in acct_labels if not keys or k in keys],
        "kpis": {
            "plans": len(plan_rows),
            "cost": round(cost_sum, 1),
            "amt": round(amt_sum, 1),
            "roi": roi_sum,
            "breakeven": be_show,
            "breakevenBlend": be_blend,
            "breakevenFlat": be_flat,
            "roi_gap": round(roi_sum - be_show, 2) if be_show else None,
            "p0": sum(1 for a in sorted_actions if a.get("priority") == "P0"),
            "p1": sum(1 for a in sorted_actions if a.get("priority") == "P1"),
            "p2": sum(1 for a in sorted_actions if a.get("priority") == "P2"),
            "bleedPerDay": round(bleed, 1),
            "costPerDay": round(cost_sum / days, 1) if days else 0,
            "orders": ord_sum,
            "cpa": kpi_cpa,
            "profitPerOrder": kpi_gpo,
            "netPerOrder": kpi_net,
            "hold": len(hold_list),
            "stopped": len(stopped_list),
        },
        "actions": sorted_actions,
        "hold": hold_list,
        "stopped": stopped_list,
        "plans": sorted(plan_rows, key=lambda x: -x["cost"]),
        "skus": sorted(sku_rows, key=lambda x: -x["cost"])[:30],
        "notes": notes,
        "caliber": ("保本 ROI=前台件单价÷单件毛利（优先 ERP unitProfit）；ROI<保本=净失血。"
                    "单均毛利=单件毛利×件/单；CPA（平均订单成本）=花费÷订单，"
                    "CPA>单均毛利 ⇔ 每成交一单净亏。"
                    "预算利用率取京准通计划行 costProgress，预算额取 budget。"
                    "只给建议，执行前必须人工确认。"),
    }
    return review


# ---------------------------------------------------------------- 给 AI 的紧凑版
def _pick_actions(actions: list, p0_cap: int, p1_cap: int) -> list:
    """按优先级配额挑动作：P0 优先、其余按优先级顺序补齐，保证提示词不爆。"""
    out, n0, n1 = [], 0, 0
    for a in actions:
        pr = a.get("priority")
        if pr == "P0":
            if n0 >= p0_cap:
                continue
            n0 += 1
        elif pr == "P1":
            if n1 >= p1_cap:
                continue
            n1 += 1
        else:
            continue
        out.append(a)
    return out


def compact(review: dict, max_actions: int = 10, max_plans: int = 12) -> dict:
    """压成给模型看的骨架：动作清单 + 计划状态，不含长表格。

    全量报告（analyze_ai）用：只给 ≤7 条 P0 + ≤3 条 P1，避免模型输出被截断。
    """
    if not review:
        return {}
    picked = _pick_actions(review.get("actions") or [], 7, 3)[:max_actions]
    acts = [{
        "priority": a.get("priority"), "action": a.get("action"),
        "targetType": a.get("targetType"), "account": a.get("account"),
        "campaignId": a.get("campaignId") or None, "target": a.get("target"),
        "skuId": a.get("skuId") or None, "params": a.get("params") or {},
        "evidence": a.get("evidence"), "reason": a.get("reason"),
        "expected": a.get("expected"),
    } for a in picked]
    flags = []
    for p in (review.get("plans") or [])[:max_plans]:
        flags.append({
            "campaignId": p.get("campaignId"), "name": p.get("name"),
            "account": p.get("account"), "type": p.get("type"), "status": p.get("status"),
            "cost": p.get("cost"), "dailyCost": p.get("dailyCost"), "roi": p.get("roi"),
            "breakeven": p.get("breakeven"), "budget": p.get("budget"),
            "budgetUtil": p.get("budgetUtil"), "ord": p.get("ord"),
            "unitProfit": p.get("unitProfit"), "itemsPerOrder": p.get("itemsPerOrder"),
            "profitPerOrder": p.get("profitPerOrder"), "cpa": p.get("cpa"),
            "netPerOrder": p.get("netPerOrder"),
        })
    return {"range": review.get("range"), "kpis": review.get("kpis"),
            "actions": acts, "plan_flags": flags, "notes": review.get("notes") or [],
            "hold": [{"campaignId": h.get("campaignId"), "name": h.get("planName"),
                      "reason": h.get("reason")} for h in (review.get("hold") or [])[:12]],
            "stopped": [{"campaignId": x.get("campaignId"), "name": x.get("planName"),
                         "reason": x.get("reason")} for x in (review.get("stopped") or [])[:12]],
            "caliber": review.get("caliber")}


def ai_context(review: dict, data: dict | None = None, *, p0_cap: int = 12,
               p1_cap: int = 5) -> dict:
    """每天 16:00 的「轻量 AI 调计划」上下文：只带动作与计划状态，不带全文表格。

    与 compact() 的区别：这里的 action 是给 AI 重写成可执行指令用的，数量稍多
    （P0 最多 12 条 + P1 最多 5 条），并附上近期人工操作，便于 AI 判断「刚调过先别动」。
    """
    if not review:
        return {}
    picked = _pick_actions(review.get("actions") or [], p0_cap, p1_cap)
    acts = [{
        "priority": a.get("priority"), "action": a.get("action"),
        "targetType": a.get("targetType"), "account": a.get("account"),
        "campaignId": a.get("campaignId") or None, "planName": a.get("planName"),
        "skuId": a.get("skuId") or None, "target": a.get("target"),
        "params": a.get("params") or {}, "evidence": a.get("evidence"),
        "reason": a.get("reason"), "expected": a.get("expected"),
    } for a in picked]
    flags = []
    held = {h.get("campaignId"): h.get("reason") for h in (review.get("hold") or [])}
    stopped = {x.get("campaignId"): x.get("reason") for x in (review.get("stopped") or [])}
    for p in (review.get("plans") or [])[:15]:
        cid = p.get("campaignId")
        flags.append({
            "campaignId": cid, "name": p.get("name"),
            "account": p.get("account"), "type": p.get("type"), "status": p.get("status"),
            "cost": p.get("cost"), "dailyCost": p.get("dailyCost"), "roi": p.get("roi"),
            "breakeven": p.get("breakeven"), "budget": p.get("budget"),
            "budgetUtil": p.get("budgetUtil"), "ord": p.get("ord"),
            "unitProfit": p.get("unitProfit"), "itemsPerOrder": p.get("itemsPerOrder"),
            "profitPerOrder": p.get("profitPerOrder"), "cpa": p.get("cpa"),
            "netPerOrder": p.get("netPerOrder"),
            **({"hold": held[cid]} if cid in held else {}),
            **({"stopped": stopped[cid]} if cid in stopped else {}),
        })
    ops = []
    for op in ((data or {}).get("adjustments") or [])[-8:]:
        ops.append({"day": op.get("day"), "plan": op.get("plan"), "kind": op.get("kind"),
                    "before_roi": (op.get("before") or {}).get("roi"),
                    "after_roi": (op.get("after") or {}).get("roi")})
    return {"range": review.get("range"), "kpis": review.get("kpis"),
            "actions": acts, "plan_flags": flags, "recent_ops": ops,
            "hold": [{"campaignId": h.get("campaignId"), "planName": h.get("planName"),
                      "opDay": h.get("opDay"), "reason": h.get("reason")}
                     for h in (review.get("hold") or [])],
            "stopped": [{"campaignId": x.get("campaignId"), "planName": x.get("planName"),
                         "reason": x.get("reason")}
                        for x in (review.get("stopped") or [])],
            "notes": review.get("notes") or [], "caliber": review.get("caliber")}


# ---------------------------------------------------------------- 落盘 / 输出
def default_path() -> Path:
    return settings.DATA_DIR / "daily_review.json"


def save(review: dict, path: Path | None = None) -> tuple[Path, Path]:
    p = path or default_path()
    settings.ensure_dirs()
    p.write_text(json.dumps(review, ensure_ascii=False, indent=1), encoding="utf-8")
    md = p.with_suffix(".md")
    md.write_text(to_markdown(review), encoding="utf-8")
    return p, md


def load_latest(path: Path | None = None) -> dict | None:
    p = path or default_path()
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def to_markdown(review: dict) -> str:
    k = review.get("kpis") or {}
    L = [f"# 每日调计划清单（{review.get('account')}）", "",
         f"- 生成：{review.get('generatedAt')}　区间：{(review.get('range') or {}).get('start')}"
         f" ~ {(review.get('range') or {}).get('end')}"
         f"（{(review.get('range') or {}).get('days')} 天）",
         f"- 花费 ¥{_money(k.get('cost'))}　成交 ¥{_money(k.get('amt'))}　"
         f"ROI {k.get('roi')} vs 保本 {k.get('breakeven')}",
         f"- 待确认动作：P0 {k.get('p0', 0)} 条 / P1 {k.get('p1', 0)} 条 / P2 {k.get('p2', 0)} 条"
         f"　预计止损约 ¥{_money(k.get('bleedPerDay'))}/天", ""]
    for a in (review.get("actions") or []):
        L.append(f"## [{a.get('priority')}·{a.get('priorityLabel')}] {a.get('action')} —— "
                 f"{a.get('planName')}（{a.get('campaignId') or a.get('skuId') or ''}）")
        if a.get("target") and a.get("target") != a.get("planName"):
            L.append(f"- 对象：{a.get('targetType')} {a.get('target')}")
        if a.get("params"):
            L.append(f"- 参数：{json.dumps(a.get('params'), ensure_ascii=False)}")
        L.append(f"- 证据：{a.get('evidence')}")
        L.append(f"- 依据：{a.get('reason')}")
        if a.get("expected"):
            L.append(f"- 预期：{a.get('expected')}")
        L.append("")
    if review.get("hold"):
        L += ["## 先观察（刚调过 / 观察期内，不重复下动作）", ""]
        for h in review["hold"]:
            L.append(f"- {h.get('planName')}（{h.get('campaignId')}）：{h.get('reason')}")
        L.append("")
    if review.get("stopped"):
        L += ["## 已止血 / 已暂停（不再给动作）", ""]
        for x in review["stopped"]:
            L.append(f"- {x.get('planName')}（{x.get('campaignId')}）：{x.get('reason')}")
        L.append("")
    if review.get("notes"):
        L += ["## 数据提示", ""] + [f"- {x}" for x in review["notes"]] + [""]
    L += ["---", f"> {review.get('caliber')}"]
    return "\n".join(L)


def main() -> int:
    from . import analyze_ai, analyze2

    def arg(name, default=None):
        for a in sys.argv[1:]:
            if a.startswith(f"--{name}="):
                return a.split("=", 1)[1] or None
        return default

    account = arg("account")
    start, end = arg("start"), arg("end")
    days = int(arg("days") or 0) or None
    if not (start and end):
        accs = [a for a in settings.ad_accounts() if a["key"] == account] if account else None
        rng = analyze_ai.local_range(accs, days)
        if not rng:
            print("[缺少数据] 本地没有已抓取的数据，请先运行 python -m jd_roi.scrape_day")
            return 1
        start, end = rng
    data = analyze2.build(start=start, end=end, accounts=None)
    review = build(data, account=account)
    if "--json" in sys.argv:
        print(json.dumps(review, ensure_ascii=False, indent=1))
        return 0
    p, md = save(review)
    print(to_markdown(review))
    print(f"\n已写出：{p}\n        {md}")
    if "--ai" in sys.argv:
        # 轻量 AI 调计划（约 1 分钟）；要全量报告用 python -m jd_roi.analyze_ai
        out = analyze_ai.run_daily(review, data)
        tp, tmd = analyze_ai.save_tips(out)
        v = out.get("validation") or {}
        print(f"AI 调计划已写出：{tp}\n        {tmd}")
        print(f"校验：{'通过' if v.get('ok') else '有问题'}　"
              f"动作 {v.get('n_plan_changes', 0)} 条　告警 {len(v.get('warnings', []))} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
