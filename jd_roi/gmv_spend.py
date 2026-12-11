# -*- coding: utf-8 -*-
"""成交额与花费：入仓品 · 常温/冷冻 · 两区间对比。

页面口径（与“月度利润/毛保诊断”共用同一套商智 + 京准通 + ERP 数据）：
    * 入仓品 = ERP 成本表里 _source=warehouse 的 SKU；
    * 成交额 = 商智商品明细（同 SKU 跨账号取件数大的那次，不相加）；
    * 广告费 = 全站营销(swa_campaign) + 快车/智能(jst_sku + kw_ad) + 全站智能153；
    * 毛利   = 件数 × ERP 单件贡献（到手结算价 − 货款 − 运费 − 包材 − 人工）；
    * 净利   = 毛利 − 广告费 − CPS 佣金；
    * 费比   = 广告费 ÷ 商智成交额。

全站营销只有 SPU 级花费，温层汇总按 SPU 所属温层归集；SKU 级按投放 SKU 平分，
仅用于结构观察。雨润禾 11/17 前全站营销实际投毛豆/青豆（用户确认），这里做了历史修正。
"""
from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict

from . import dailystore, settings
from .indicators import SZ_AMT, SZ_QTY
from .maobao import TEMP_LABEL, temp_of
from .report2 import CSS, JS, _e, _echarts_src, _money, navtop

PRESETS = {
    # 名 称: (A 起, A 止, B 起, B 止)
    "steady": ("2026-11-14", "2026-11-17", "2026-11-21", "2026-11-27"),
    "full": ("2026-11-06", "2026-11-17", "2026-11-19", "2026-11-27"),
}
DEFAULT_PRESET = "steady"

# 雨润禾全站营销的历史投放 SKU（用户 2026-11-28 确认）。
# 只影响 SKU 级结构；温层汇总不受影响（两边都是冷冻品）。
SWA_HISTORY = {
    "b": [
        ("2026-11-01", "2026-11-17", ("100066081615", "100063434620")),  # 毛豆、青豆
        ("2026-11-18", "2026-11-30",
         ("100006799721", "100234746567", "100304983034", "100012397626")),  # 11/18-11/30：什锦/薯条/纳豆/冻甜玉米粒
    ],
}

TEMP_KEYS = ("normal", "frozen")
TEMP_BADGE = {"normal": "b-info", "frozen": "b-vio"}


# ---------------------------------------------------------------- 小工具
def _f(v, d: float = 0.0) -> float:
    try:
        if v is None or v == "":
            return d
        return float(v)
    except (TypeError, ValueError):
        return d


def _sid(v) -> str:
    s = str(v or "").strip()
    return str(int(s)) if s.isdigit() else s


def _days(start: str, end: str) -> int:
    return max((dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days + 1, 1)


def _span(start: str, end: str) -> list[str]:
    return dailystore.day_span(start, end)


def _gpo(row: dict) -> float | None:
    """ERP 单件贡献：到手结算价 − 货款 − 运费 − 包材 − 人工。"""
    if not row:
        return None
    supply = _f(row.get("supply"))
    goods = _f(row.get("_goodsCost") if row.get("_goodsCost") is not None else row.get("goodsCost"))
    if supply <= 0 or goods <= 0:
        return None
    return supply - goods - _f(row.get("shipping")) - _f(row.get("package")) - _f(row.get("labor"))


def _temp(sid: str, wh: dict) -> str:
    return temp_of(sid, (wh.get(sid) or {}).get("_name") or "")


# ---------------------------------------------------------------- 取数
def _load_costs(b_start: str, b_end: str):
    costs = settings.load_costs(b_start, b_end) or {}
    skus = costs.get("skus") or {}
    wh = {str(k): v for k, v in skus.items() if v.get("_source") == "warehouse"}
    fallback = False
    if not wh:
        # ERP 没标记来源时，至少把所有有结算价 + 货款的 SKU 当成入仓品，页面会提示口径
        wh = {str(k): v for k, v in skus.items()
              if _f(v.get("supply")) > 0 and _f(v.get("_goodsCost")) > 0}
        fallback = bool(wh)
    return costs, wh, fallback


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _load_swa_maps(accounts) -> dict:
    """账号 → SPU → 当前投放 SKU（swa_skus.json）。"""
    maps = {}
    paths = [("main", settings.DATA_DIR / "swa_skus.json")]
    paths += [(a["key"], settings.DATA_DIR / a["key"] / "swa_skus.json") for a in accounts]
    for key, p in paths:
        if p.exists():
            got = _read_json(p).get("map") or {}
            if got:
                maps[key] = got
    return maps


def _load_spu_maps(accounts) -> dict:
    """账号 → SPU → **全部**成员 SKU（spu_skus.json，建计划选品池，不含已有计划的黑名单）。"""
    maps = {}
    paths = [("main", settings.DATA_DIR / "spu_skus.json")]
    paths += [(a["key"], settings.DATA_DIR / a["key"] / "spu_skus.json") for a in accounts]
    for key, p in paths:
        if p.exists():
            got = _read_json(p).get("map") or {}
            if got:
                maps[key] = got
    return maps


def _load_plan_maps(accounts) -> dict:
    """账号 → campaignId → 拉黑之后在投的 SKU（spu_plan_skus.json，抓花费时落盘）。"""
    maps = {}
    paths = [("main", settings.DATA_DIR / "spu_plan_skus.json")]
    paths += [(a["key"], settings.DATA_DIR / a["key"] / "spu_plan_skus.json") for a in accounts]
    for key, p in paths:
        if p.exists():
            got = _read_json(p).get("map") or {}
            if got:
                maps[key] = got
    return maps


def _swa_targets(acc_key: str, day: str, spu: str, swa_maps: dict, wh: dict) -> set[str]:
    """某天某个全站营销 SPU 实际投放的 SKU。"""
    for start, end, sids in SWA_HISTORY.get(acc_key) or []:
        if start <= day <= end:
            return {s for s in sids if s in wh}
    info = ((swa_maps.get(acc_key) or {}).get(str(spu))) or {}
    skus = {str(s) for s in info.get("skus") or []}
    inactive = {str(s) for s in info.get("inactive") or []}
    cand = (skus - inactive) or skus
    if cand:
        return {s for s in cand if s in wh}
    # 兜底：用所有账号的同类 SPU 映射
    for mp in swa_maps.values():
        info = mp.get(str(spu)) or {}
        cand = {str(s) for s in info.get("skus") or []}
        cand -= {str(s) for s in info.get("inactive") or []}
        cand = {s for s in cand if s in wh}
        if cand:
            return cand
    return set()


def _spu_members(spu: str, spu_maps: dict, wh: dict) -> set[str]:
    members = set()
    for mp in spu_maps.values():
        info = mp.get(str(spu)) or {}
        members |= {str(s) for s in info.get("skus") or []}
    return {s for s in members if s in wh}


def _spu_is_warehouse(spu: str, spu_maps: dict, swa_maps: dict, wh: dict) -> bool:
    """SPU 是否至少有一个入仓 SKU；用来把非入仓商品的广告费直接排除，而不是记成“未归集”。"""
    if _spu_members(spu, spu_maps, wh):
        return True
    for mp in swa_maps.values():
        info = mp.get(str(spu)) or {}
        if any(str(s) in wh for s in info.get("skus") or []):
            return True
    return False


def _split_spu_cost(spu: str, cost: float, spu_maps: dict, wh: dict,
                    sz_day: dict[str, float], plan_skus: list | None = None) -> dict[str, float]:
    """全站智能 153 等 SPU 级花费 → SKU。同温层直接按成员平分；跨温层按当日成交占比。

    plan_skus 是计划行的在投 SKU（已扣「设置SKU黑名单」），优先用它；拿不到才退回 SPU 全量。
    """
    members = {str(s) for s in (plan_skus or [])} & set(wh)
    if not members:
        members = _spu_members(spu, spu_maps, wh)
    if not members or cost <= 0:
        return {}
    temps = {_temp(s, wh) for s in members}
    if len(temps) == 1:
        return {s: cost / len(members) for s in members}
    total = sum(sz_day.get(s, 0.0) for s in members)
    if total <= 0:
        return {s: cost / len(members) for s in members}
    return {s: cost * sz_day.get(s, 0.0) / total for s in members}


def _cps_day(acc_key: str, day: str) -> dict:
    p = settings.DATA_DIR / "activity" / acc_key / "cpsdays" / f"{day}.json"
    if not p.exists():
        return {}
    return _read_json(p).get("skus") or {}


def _collect(a_start: str, a_end: str, accounts, wh: dict,
             swa_maps: dict, spu_maps: dict, plan_maps: dict | None = None) -> tuple[list[dict], dict]:
    """一个区间的 SKU 明细。返回 (rows, extra)。"""
    accounts = list(accounts or [])
    sz = defaultdict(lambda: {"gmv": 0.0, "qty": 0.0, "name": ""})
    swa = defaultdict(float)
    other = defaultdict(float)
    cps = defaultdict(float)
    unallocated = 0.0

    for a in accounts:
        key = a["key"]
        for day in _span(a_start, a_end):
            sz_day: dict[str, float] = {}
            payload = dailystore.load_day(key, day, "sz_product") or {}
            for r in payload.get("rows") or []:
                if r.get("$summary"):
                    continue
                sid = _sid(r.get("sku_id"))
                if not sid or sid not in wh:
                    continue
                amt = _f(r.get(SZ_AMT))
                qty = _f(r.get(SZ_QTY))
                sz_day[sid] = sz_day.get(sid, 0.0) + amt
                cell = sz[(sid, key)]
                cell["gmv"] += amt
                cell["qty"] += qty
                if not cell["name"]:
                    cell["name"] = r.get("name") or (wh[sid].get("_name") or "")

            for kind in ("jst_sku", "kw_ad"):
                for r in (dailystore.load_day(key, day, kind) or {}).get("rows") or []:
                    sid = _sid(r.get("skuId"))
                    if sid in wh:
                        other[sid] += _f(r.get("cost"))

            for r in (dailystore.load_day(key, day, "jzt_campaign") or {}).get("rows") or []:
                if int(_f(r.get("campaignType"))) != 153:
                    continue
                spu = str(r.get("spuId") or "")
                cost = _f(r.get("cost"))
                if not _spu_members(spu, spu_maps, wh):
                    continue
                psk = ((plan_maps or {}).get(key) or {}).get(str(r.get("campaignId"))) or {}
                split = _split_spu_cost(spu, cost, spu_maps, wh, sz_day,
                                        plan_skus=psk.get("skus"))
                if split:
                    for sid, v in split.items():
                        other[sid] += v
                else:
                    unallocated += cost

            for r in (dailystore.load_day(key, day, "swa_campaign") or {}).get("rows") or []:
                spu = str(r.get("sxuId") or "")
                cost = _f(r.get("cost"))
                targets = _swa_targets(key, day, spu, swa_maps, wh)
                if targets:
                    for sid in targets:
                        swa[sid] += cost / len(targets)
                elif _spu_is_warehouse(spu, spu_maps, swa_maps, wh):
                    unallocated += cost

            for sid, v in _cps_day(key, day).items():
                sid = _sid(sid)
                if sid in wh:
                    cps[sid] += _f(v.get("fee"))

    rows = []
    for sid in wh:
        cand = [(a["key"], sz[(sid, a["key"])]) for a in accounts if (sid, a["key"]) in sz]
        if not cand:
            continue
        acc_key, cell = max(cand, key=lambda t: t[1]["qty"])
        if cell["qty"] <= 0:
            continue
        gpo = _gpo(wh[sid])
        rows.append({
            "skuId": sid,
            "name": cell["name"] or (wh[sid].get("_name") or sid),
            "temp": _temp(sid, wh),
            "account": acc_key,
            "qty": cell["qty"],
            "gmv": cell["gmv"],
            "swa": swa.get(sid, 0.0),
            "other": other.get(sid, 0.0),
            "spend": swa.get(sid, 0.0) + other.get(sid, 0.0),
            "cps": cps.get(sid, 0.0),
            "gpo": gpo,
            "gross": (cell["qty"] * gpo) if gpo is not None else None,
        })
    return rows, {"unallocated": round(unallocated, 2)}


def _summary(rows: list[dict]) -> dict:
    out = {}
    for key in ("normal", "frozen", "all"):
        rs = rows if key == "all" else [r for r in rows if r["temp"] == key]
        gmv = sum(r["gmv"] for r in rs)
        qty = sum(r["qty"] for r in rs)
        swa = sum(r["swa"] for r in rs)
        other = sum(r["other"] for r in rs)
        spend = swa + other
        cps = sum(r["cps"] for r in rs)
        gross = sum(r["gross"] for r in rs if r["gross"] is not None)
        gross_skus = sum(1 for r in rs if r["gross"] is not None)
        net = gross - spend - cps
        out[key] = {
            "gmv": gmv, "qty": qty, "swa": swa, "other": other, "spend": spend,
            "cps": cps, "gross": gross, "net": net, "skus": len(rs),
            "grossSkus": gross_skus,
            "fee": (spend / gmv) if gmv else 0.0,
            "grossMargin": (gross / gmv) if gmv else 0.0,
            "netMargin": (net / gmv) if gmv else 0.0,
            "roi": (gmv / spend) if spend else 0.0,
        }
    return out


def _daily_series(start: str, end: str, accounts, wh: dict,
                  swa_maps: dict, spu_maps: dict, plan_maps: dict | None = None) -> dict:
    """按天：常温/冷冻的商智成交额与总广告花费（跨账号，成交按 SKU 去重）。"""
    dates, gmv_n, gmv_f, spend_n, spend_f = [], [], [], [], []
    for day in _span(start, end):
        dates.append(day)
        by_sku: dict[str, tuple[float, float]] = {}
        spend = defaultdict(float)
        for a in accounts:
            key = a["key"]
            sz_day: dict[str, float] = {}
            for r in (dailystore.load_day(key, day, "sz_product") or {}).get("rows") or []:
                if r.get("$summary"):
                    continue
                sid = _sid(r.get("sku_id"))
                if not sid or sid not in wh:
                    continue
                amt = _f(r.get(SZ_AMT))
                qty = _f(r.get(SZ_QTY))
                sz_day[sid] = sz_day.get(sid, 0.0) + amt
                old = by_sku.get(sid)
                if old is None or qty > old[1]:
                    by_sku[sid] = (amt, qty)
            for kind in ("jst_sku", "kw_ad"):
                for r in (dailystore.load_day(key, day, kind) or {}).get("rows") or []:
                    sid = _sid(r.get("skuId"))
                    if sid in wh:
                        spend[_temp(sid, wh)] += _f(r.get("cost"))
            for r in (dailystore.load_day(key, day, "jzt_campaign") or {}).get("rows") or []:
                if int(_f(r.get("campaignType"))) != 153:
                    continue
                spu = str(r.get("spuId") or "")
                cost = _f(r.get("cost"))
                if not _spu_members(spu, spu_maps, wh):
                    continue
                psk = ((plan_maps or {}).get(key) or {}).get(str(r.get("campaignId"))) or {}
                split = _split_spu_cost(spu, cost, spu_maps, wh, sz_day,
                                        plan_skus=psk.get("skus"))
                if split:
                    for sid, v in split.items():
                        spend[_temp(sid, wh)] += v
            for r in (dailystore.load_day(key, day, "swa_campaign") or {}).get("rows") or []:
                spu = str(r.get("sxuId") or "")
                cost = _f(r.get("cost"))
                targets = _swa_targets(key, day, spu, swa_maps, wh)
                if targets:
                    for sid in targets:
                        spend[_temp(sid, wh)] += cost / len(targets)

        gn = gf = 0.0
        for sid, (amt, _qty) in by_sku.items():
            if _temp(sid, wh) == "normal":
                gn += amt
            else:
                gf += amt
        gmv_n.append(round(gn, 2))
        gmv_f.append(round(gf, 2))
        spend_n.append(round(spend.get("normal", 0.0), 2))
        spend_f.append(round(spend.get("frozen", 0.0), 2))
    return {"dates": dates, "gmvNormal": gmv_n, "gmvFrozen": gmv_f,
            "spendNormal": spend_n, "spendFrozen": spend_f}


def build(a_start: str, a_end: str, b_start: str, b_end: str, accounts: list) -> dict:
    a_start, a_end = dailystore.norm_day(a_start), dailystore.norm_day(a_end)
    b_start, b_end = dailystore.norm_day(b_start), dailystore.norm_day(b_end)
    if a_start > a_end:
        a_start, a_end = a_end, a_start
    if b_start > b_end:
        b_start, b_end = b_end, b_start

    costs, wh, fallback = _load_costs(b_start, b_end)
    if not wh:
        raise ValueError("ERP 成本表里没有可用的入仓品 SKU，请先检查成本接口/缓存。")
    swa_maps = _load_swa_maps(accounts)
    spu_maps = _load_spu_maps(accounts)
    plan_maps = _load_plan_maps(accounts)

    a_rows, a_extra = _collect(a_start, a_end, accounts, wh, swa_maps, spu_maps, plan_maps)
    b_rows, b_extra = _collect(b_start, b_end, accounts, wh, swa_maps, spu_maps, plan_maps)
    a_tot = _summary(a_rows)
    b_tot = _summary(b_rows)
    days_a, days_b = _days(a_start, a_end), _days(b_start, b_end)

    start = min(a_start, b_start)
    end = max(a_end, b_end)
    series = _daily_series(start, end, accounts, wh, swa_maps, spu_maps, plan_maps)
    series["bStart"] = b_start

    amap = {r["skuId"]: r for r in a_rows}
    bmap = {r["skuId"]: r for r in b_rows}
    sku_rows = []
    for sid in set(amap) | set(bmap):
        base = bmap.get(sid) or amap.get(sid) or {}
        sku_rows.append({
            "skuId": sid,
            "name": base.get("name") or sid,
            "temp": base.get("temp") or "normal",
            "account": base.get("account") or "",
            "a": amap.get(sid),
            "b": bmap.get(sid),
        })
    sku_rows.sort(key=lambda x: -((x["b"] or {}).get("gmv") or (x["a"] or {}).get("gmv") or 0))

    return {
        "meta": {
            "a": {"start": a_start, "end": a_end, "days": days_a},
            "b": {"start": b_start, "end": b_end, "days": days_b},
            "accounts": accounts,
            "generatedAt": settings.now_iso(),
            "costSource": dict(settings.COSTS_SOURCE or {}),
            "costFallback": fallback,
            "warehouseSkus": len(wh),
            "dataStart": start,
            "dataEnd": end,
            "unallocated": {"a": a_extra["unallocated"], "b": b_extra["unallocated"]},
        },
        "a": {"rows": a_rows, "totals": a_tot, "days": days_a},
        "b": {"rows": b_rows, "totals": b_tot, "days": days_b},
        "series": series,
        "skuRows": sku_rows,
    }


# ---------------------------------------------------------------- 渲染
GS_CSS = """
.gs-controls{display:flex;gap:12px;flex-wrap:wrap;align-items:center;font-size:12.5px}
.gs-controls label{display:inline-flex;align-items:center;gap:6px;color:var(--muted)}
.gs-controls input[type=date]{border:1px solid var(--hair);border-radius:8px;padding:6px 9px;
  font:inherit;color:var(--ink);background:var(--canvas)}
.gs-controls input[type=checkbox]{accent-color:var(--primary)}
.gs-controls button{border:0;border-radius:8px;background:var(--primary);color:var(--on-primary);
  padding:8px 16px;font:600 13px var(--sans);cursor:pointer}
.gs-controls button:hover{background:var(--primary-a)}
.gs-seg{font-weight:600;color:var(--ink);letter-spacing:.2px}
.gs-presets{display:flex;gap:8px;flex-wrap:wrap;margin-left:auto}
.gs-preset{padding:6px 12px;border-radius:9999px;border:1px solid var(--hair);
  color:var(--muted);text-decoration:none;font-size:12.5px;background:var(--canvas)}
.gs-preset:hover{border-color:var(--primary);color:var(--ink)}
.gs-preset.on{background:var(--surface-card);color:var(--ink);border-color:var(--cream);font-weight:600}
.gs-verdict{border-left:4px solid var(--primary);padding:16px 20px;background:var(--surface-card);
  border-radius:var(--r-md);margin:18px 0}
.gs-verdict.good{border-left-color:var(--green)}
.gs-verdict.warn{border-left-color:var(--amber)}
.gs-verdict.bad{border-left-color:var(--red)}
.gs-verdict .t{font:400 20px/1.4 var(--serif);letter-spacing:-.3px;color:var(--ink)}
.gs-verdict .s{font-size:13px;color:var(--muted);margin-top:4px;line-height:1.8}
.gs-chart{height:340px;width:100%}
.gs-arrow{color:var(--muted2);margin:0 2px}
.gs-table td{white-space:nowrap}
.gs-table td.l{white-space:normal}
.gs-name{max-width:360px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:block}
.gs-num{font-variant-numeric:tabular-nums;font-family:var(--mono)}
.gs-pp{font-variant-numeric:tabular-nums}
@media(max-width:760px){.gs-chart{height:260px}.gs-presets{margin-left:0}}
"""


def _delta(cur: float, pre: float) -> float | None:
    if not pre:
        return None
    return cur / pre - 1


def _delta_html(cur: float, pre: float, lower_better: bool = False) -> str:
    d = _delta(cur, pre)
    if d is None:
        return '<span class="flat">—</span>'
    good = (d < 0) if lower_better else (d > 0)
    cls = "up" if good else ("down" if d < 0 else "flat")
    return f'<span class="{cls}">{d * 100:+.1f}%</span>'


def _pp_html(cur: float, pre: float, lower_better: bool = True) -> str:
    d = (cur - pre) * 100
    good = (d < 0) if lower_better else (d > 0)
    cls = "up" if good else ("down" if d < 0 else "flat")
    return f'<span class="gs-pp {cls}">{d:+.2f}pp</span>'


def _ab(a: float, b: float, fmt, lower_better: bool = False, pct: bool = True) -> str:
    if a is None and b is None:
        return "—"
    if a is None:
        return f"<b>{fmt(b)}</b>"
    if b is None:
        return f"{fmt(a)} <span class='gs-arrow'>→</span> —"
    delta = _delta_html(b, a, lower_better) if pct else _pp_html(b, a, lower_better)
    return f"{fmt(a)} <span class='gs-arrow'>→</span> <b>{fmt(b)}</b> {delta}"


def _ab_fee(a: float, b: float) -> str:
    return f"{a * 100:.2f}% <span class='gs-arrow'>→</span> <b>{b * 100:.2f}%</b> {_pp_html(b, a)}"


def _money_v(v: float) -> str:
    return "—" if v is None else "¥" + _money(v)


def _chart_opt(dates: list[str], normal: list[float], frozen: list[float],
               b_start: str, unit: str = "元") -> dict:
    labels = [x[5:] for x in dates]
    return {
        "animationDuration": 180,
        "grid": {"left": 62, "right": 26, "top": 42, "bottom": 36},
        "tooltip": {
            "trigger": "axis",
            "backgroundColor": "#181715",
            "borderWidth": 0,
            "padding": [10, 14],
            "textStyle": {"color": "#faf9f5", "fontSize": 12},
            "formatter": "{b}<br/>{a0}：¥{c0}<br/>{a1}：¥{c1}",
        },
        "legend": {
            "data": ["常温品", "冷冻品"], "right": 0, "top": 0, "icon": "roundRect",
            "itemWidth": 12, "itemHeight": 8, "itemGap": 16,
            "textStyle": {"color": "#6c6a64", "fontSize": 12},
        },
        "xAxis": {
            "type": "category", "data": labels, "boundaryGap": False,
            "axisLine": {"lineStyle": {"color": "#e6dfd8"}},
            "axisTick": {"show": False},
            "axisLabel": {"color": "#6c6a64", "fontSize": 11, "interval": "auto"},
        },
        "yAxis": {
            "type": "value",
            "splitLine": {"lineStyle": {"color": "#f0ebe4"}},
            "axisLabel": {"color": "#6c6a64", "fontSize": 11},
            "axisLine": {"show": False},
        },
        "series": [
            {
                "name": "常温品", "type": "line", "smooth": True, "showSymbol": False,
                "symbol": "circle", "symbolSize": 6, "data": normal,
                "lineStyle": {"width": 2.6, "color": "#cc785c"},
                "itemStyle": {"color": "#cc785c"},
                "emphasis": {"focus": "series"},
                "markLine": {
                    "silent": True, "symbol": "none",
                    "lineStyle": {"color": "#b45309", "type": "dashed", "width": 1.2},
                    "label": {"color": "#b45309", "fontSize": 11, "formatter": "B 开始"},
                    "data": [{"xAxis": b_start[5:]}],
                },
            },
            {
                "name": "冷冻品", "type": "line", "smooth": True, "showSymbol": False,
                "symbol": "circle", "symbolSize": 6, "data": frozen,
                "lineStyle": {"width": 2.6, "color": "#5db8a6", "type": "dashed"},
                "itemStyle": {"color": "#5db8a6"},
                "emphasis": {"focus": "series"},
            },
        ],
    }


def _sku_table(d: dict) -> str:
    labels = {a["key"]: (a.get("label") or a["key"]) for a in d["meta"]["accounts"]}
    da, db = d["meta"]["a"]["days"], d["meta"]["b"]["days"]
    rows = []
    for r in d["skuRows"][:24]:
        a, b = r.get("a") or {}, r.get("b") or {}
        av = lambda k: ((a.get(k) or 0) / da) if a else 0.0
        bv = lambda k: ((b.get(k) or 0) / db) if b else 0.0
        name = _e(r["name"])
        if len(name) > 38:
            name = name[:38] + "…"
        rows.append(
            "<tr>"
            f"<td class='l'><span class='gs-name' title='{_e(r['name'])}'>{name}</span>"
            f"<span class='hint' style='margin:0'>{_e(r['skuId'])}</span></td>"
            f"<td class='l'><span class='badge {TEMP_BADGE.get(r['temp'], 'b-idle')}'>"
            f"{_e(TEMP_LABEL.get(r['temp'], r['temp']))}</span></td>"
            f"<td class='l'>{_e(labels.get(r.get('account'), r.get('account') or '—'))}</td>"
            f"<td class='gs-num'>{_ab(av('gmv'), bv('gmv'), _money_v)}</td>"
            f"<td class='gs-num'>{_ab(av('spend'), bv('spend'), _money_v, True)}</td>"
            f"<td class='gs-num'>{_ab(av('other'), bv('other'), _money_v, True)}</td>"
            f"<td class='gs-num'>{_ab(av('gross'), bv('gross'), _money_v)}</td>"
            f"<td class='gs-num'>{_ab(av('gross') - av('spend') - av('cps'), bv('gross') - bv('spend') - bv('cps'), _money_v)}</td>"
            "</tr>"
        )
    if not rows:
        return "<p class='hint'>两个区间都没有入仓品成交。</p>"
    more = ""
    if len(d["skuRows"]) > 24:
        more = f"<p class='hint'>只显示成交前 24 个 SKU（共 {len(d['skuRows'])} 个）。</p>"
    return f"""<div class="tblwrap short"><table class="gs-table">
<thead><tr><th class="l noSort">商品</th><th class="l noSort">温层</th><th class="l noSort">店铺</th>
<th class="noSort">日均成交</th><th class="noSort">日均总广告</th><th class="noSort">其中直接广告</th>
<th class="noSort">日均毛利</th><th class="noSort">日均净利</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>{more}"""


def render(d: dict, accounts_all=None, preset: str = "") -> str:
    meta = d["meta"]
    a, b = meta["a"], meta["b"]
    da, db = a["days"], b["days"]
    ta, tb = d["a"]["totals"], d["b"]["totals"]
    ta_all, tb_all = ta["all"], tb["all"]

    def daily(tot, days, key):
        return (tot.get(key) or 0.0) / max(days, 1)

    gmv_a, gmv_b = daily(ta_all, da, "gmv"), daily(tb_all, db, "gmv")
    sp_a, sp_b = daily(ta_all, da, "spend"), daily(tb_all, db, "spend")
    net_a, net_b = daily(ta_all, da, "net"), daily(tb_all, db, "net")
    fee_a, fee_b = ta_all["fee"], tb_all["fee"]
    gross_a, gross_b = daily(ta_all, da, "gross"), daily(tb_all, db, "gross")

    g_d = _delta(gmv_b, gmv_a)
    s_d = _delta(sp_b, sp_a)
    n_d = _delta(net_b, net_a)
    verdict_cls = "good" if (n_d or 0) >= 0 and (g_d or 0) >= -0.05 else (
        "warn" if (n_d or 0) < 0 and (g_d or 0) < 0 else "info")
    verdict_title = (f"B 期相比 A 期：日均成交额 {g_d * 100:+.1f}%，"
                     f"日均广告费 {s_d * 100:+.1f}%，费比 {fee_a * 100:.2f}% → {fee_b * 100:.2f}%，"
                     f"日均净利 {n_d * 100:+.1f}%。" if None not in (g_d, s_d, n_d)
                     else "B 期与 A 期的数据不足以计算完整变化。")

    def temp_line(key: str) -> str:
        xa, xb = ta[key], tb[key]
        g = _delta(daily(xb, db, "gmv"), daily(xa, da, "gmv"))
        s = _delta(daily(xb, db, "spend"), daily(xa, da, "spend"))
        n = _delta(daily(xb, db, "net"), daily(xa, da, "net"))
        if None in (g, s, n):
            return ""
        return (f"{_e(TEMP_LABEL[key])}：成交 {g * 100:+.1f}%，广告费 {s * 100:+.1f}%，"
                f"净利 {n * 100:+.1f}%（日均净利 ¥{_money(daily(xb, db, 'net'))}）。")

    verdict_sub = " ｜ ".join(x for x in (temp_line("normal"), temp_line("frozen")) if x)

    def kpi(label: str, value: str, delta: str, note: str) -> str:
        return (f'<div class="kpi"><div class="lbl">{label}</div>'
                f'<div class="val">{value}</div>'
                f'<div class="sub">{delta} <span style="color:var(--muted)">{note}</span></div></div>')

    kpis = "".join([
        kpi("B 期日均成交额", _money_v(gmv_b), _delta_html(gmv_b, gmv_a),
            f"A 期 ¥{_money(gmv_a)}/天"),
        kpi("B 期日均广告费", _money_v(sp_b), _delta_html(sp_b, sp_a, True),
            f"A 期 ¥{_money(sp_a)}/天"),
        kpi("B 期费比", f"{fee_b * 100:.2f}%", _pp_html(fee_b, fee_a),
            f"A 期 {fee_a * 100:.2f}%"),
        kpi("B 期日均净利", _money_v(net_b), _delta_html(net_b, net_a),
            f"A 期 ¥{_money(net_a)}/天"),
    ])

    def row_main(key: str, label: str) -> str:
        xa, xb = ta[key], tb[key]
        gmv = _ab(daily(xa, da, "gmv"), daily(xb, db, "gmv"), _money_v)
        spend = _ab(daily(xa, da, "spend"), daily(xb, db, "spend"), _money_v, True)
        fee = _ab_fee(xa["fee"], xb["fee"])
        gross = _ab(daily(xa, da, "gross"), daily(xb, db, "gross"), _money_v)
        net = _ab(daily(xa, da, "net"), daily(xb, db, "net"), _money_v)
        return (f"<tr><td class='l'><b>{_e(label)}</b></td>"
                f"<td class='gs-num'>{gmv}</td><td class='gs-num'>{spend}</td>"
                f"<td class='gs-num'>{fee}</td><td class='gs-num'>{gross}</td>"
                f"<td class='gs-num'>{net}</td></tr>")

    def row_struct(key: str, label: str) -> str:
        xa, xb = ta[key], tb[key]
        swa = _ab(daily(xa, da, "swa"), daily(xb, db, "swa"), _money_v)
        other = _ab(daily(xa, da, "other"), daily(xb, db, "other"), _money_v)
        spend = _ab(daily(xa, da, "spend"), daily(xb, db, "spend"), _money_v, True)
        return (f"<tr><td class='l'><b>{_e(label)}</b></td>"
                f"<td class='gs-num'>{swa}</td><td class='gs-num'>{other}</td>"
                f"<td class='gs-num'>{spend}</td></tr>")

    summary_main = "".join(
        [row_main("normal", "常温品"), row_main("frozen", "冷冻品"), row_main("all", "合计")])
    summary_struct = "".join(
        [row_struct("normal", "常温品"), row_struct("frozen", "冷冻品"), row_struct("all", "合计")])

    charts = [
        {"id": "gs-gmv", "option": _chart_opt(d["series"]["dates"], d["series"]["gmvNormal"],
                                              d["series"]["gmvFrozen"], d["series"]["bStart"])},
        {"id": "gs-spend", "option": _chart_opt(d["series"]["dates"], d["series"]["spendNormal"],
                                                d["series"]["spendFrozen"], d["series"]["bStart"])},
    ]

    selected = {x["key"] for x in meta["accounts"]}
    acc_boxes = "".join(
        f'<label><input type="checkbox" name="accounts" value="{_e(x["key"])}"'
        f'{" checked" if x["key"] in selected else ""}>{_e(x.get("label") or x["key"])}</label>'
        for x in (accounts_all or meta["accounts"])
    )
    presets = [("steady", "稳态对比"), ("full", "含双11全窗口"), ("week", "近7天 vs 前7天")]
    preset_html = "".join(
        f'<a class="gs-preset{" on" if preset == k else ""}" href="/gmv-spend?preset={k}">{t}</a>'
        for k, t in presets)

    cost = meta.get("costSource") or {}
    cost_txt = f"{_e(cost.get('kind') or '—')}：{_e(cost.get('detail') or '—')}"
    notes = [
        f"入仓品：ERP 成本表 <code>_source=warehouse</code> 的 {meta['warehouseSkus']} 个 SKU"
        + ("（未标记来源，暂按全部有成本的 SKU 统计）" if meta.get("costFallback") else "") + "。",
        "成交额/件数来自商智；广告费 = 全站营销 + 快车/智能 + 全站智能153；"
        "净利 = 毛利 − 广告费 − CPS；费比 = 广告费 ÷ 商智成交额。",
        f"成本口径：{cost_txt}",
        "全站营销只有 SPU 级花费，温层汇总按 SPU 所属温层归集；SKU 级按投放 SKU 平分，仅用于结构观察。"
        "雨润禾 11/17 前的全站营销按毛豆/青豆归集（用户确认），11/18 起按当前投放 SKU。",
        "商智 T+1，最近 1~2 天可能仍在回补；缺失日期按 0 计，页面会显示为低点。",
    ]
    un_a, un_b = meta["unallocated"]["a"], meta["unallocated"]["b"]
    if un_a or un_b:
        notes.append(f"有未归集到 SKU 的广告费：A 期 ¥{_money(un_a)}，B 期 ¥{_money(un_b)}"
                     "（多为 SPU 映射缺失，已计入总额但不进 SKU 行）。")
    missing_cost = ((ta_all["skus"] - ta_all["grossSkus"])
                    + (tb_all["skus"] - tb_all["grossSkus"]))
    if missing_cost:
        notes.append(f"有 {missing_cost} 个 SKU 缺 ERP 成本，毛利/净利按 0 计；"
                     "这类 SKU 的结论请以成交额和费比为主。")

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>成交额与花费 · 入仓品</title>
<style>{CSS}{GS_CSS}</style>{_echarts_src()}</head>
<body>
{navtop("/gmv-spend")}
<div class="wrap">
<header class="pagehead">
  <div class="eyebrow">广告情况 · 入仓品</div>
  <h1>成交额与花费</h1>
  <div class="metaline">
    <span>常温品 / 冷冻品</span><span class="dot"></span>
    <span>A 对比期 {_e(a['start'])} ~ {_e(a['end'])}（{da}天）</span><span class="dot"></span>
    <span>B 本期 {_e(b['start'])} ~ {_e(b['end'])}（{db}天）</span><span class="dot"></span>
    <span>账号 {' / '.join(_e(x.get('label') or x['key']) for x in meta['accounts'])}</span>
    <span class="dot"></span><span>生成 {_e(meta['generatedAt'])}</span>
  </div>
</header>

<div class="card tight">
  <form class="gs-controls" method="get" action="/gmv-spend">
    <span class="gs-seg">A 对比期</span>
    <label>起 <input type="date" name="a_start" value="{_e(a['start'])}"></label>
    <label>止 <input type="date" name="a_end" value="{_e(a['end'])}"></label>
    <span class="gs-seg">B 本期</span>
    <label>起 <input type="date" name="b_start" value="{_e(b['start'])}"></label>
    <label>止 <input type="date" name="b_end" value="{_e(b['end'])}"></label>
    <span class="gs-seg">账号</span>{acc_boxes}
    <button type="submit">更新</button>
    <div class="gs-presets">{preset_html}</div>
  </form>
</div>

<div class="grid g4" style="margin-top:18px">{kpis}</div>

<div class="gs-verdict {verdict_cls}">
  <div class="t">{_e(verdict_title)}</div>
  <div class="s">{verdict_sub}</div>
</div>

<div class="card">
  <h2>每天卖多少 <span class="tagline">入仓品日成交额 · 元/天</span></h2>
  <div class="hint">实线 = 常温品，虚线 = 冷冻品；竖虚线 = B 期开始（{_e(b['start'])}）。</div>
  <div class="chart gs-chart" id="gs-gmv"></div>
</div>

<div class="card">
  <h2>每天花多少 <span class="tagline">入仓品日广告花费 · 元/天</span></h2>
  <div class="hint">包含全站营销 + 快车/智能 + 全站智能153；竖虚线 = B 期开始。</div>
  <div class="chart gs-chart" id="gs-spend"></div>
</div>

<div class="card">
  <h2>温层对比 <span class="tagline">A → B · 日均值</span></h2>
  <div class="hint">金额为日均值；费比 = 广告费 ÷ 商智成交额；净利 = 毛利 − 广告费 − CPS。</div>
  <div class="tblwrap"><table class="gs-table">
    <thead><tr><th class="l noSort">温层</th><th class="noSort">日均成交额</th>
    <th class="noSort">日均广告费</th><th class="noSort">费比</th>
    <th class="noSort">日均毛利</th><th class="noSort">日均净利</th></tr></thead>
    <tbody>{summary_main}</tbody></table></div>
  <h3 style="margin:18px 0 6px;font-size:15px;color:var(--strong)">花费结构</h3>
  <div class="tblwrap short"><table class="gs-table">
    <thead><tr><th class="l noSort">温层</th><th class="noSort">日均全站营销</th>
    <th class="noSort">日均快车/智能/153</th><th class="noSort">日均总广告</th></tr></thead>
    <tbody>{summary_struct}</tbody></table></div>
</div>

<div class="card">
  <h2>单品结构 <span class="tagline">SKU · A → B · 日均值</span></h2>
  <div class="hint">按 B 期成交额排序。『日均总广告』含全站营销按 SPU 均摊；『其中直接广告』才是该 SKU 自己的快车/智能/153 花费。温层汇总不受分摊方式影响。</div>
  {_sku_table(d)}
</div>

<div class="card">
  <h2>口径与提醒</h2>
  <ul class="hint" style="margin:0;padding-left:20px">
    {''.join(f'<li>{x}</li>' for x in notes)}
  </ul>
</div>

<div class="hint" style="margin-top:20px">数据来源：京准通（全站营销 / 全站智能 / 智能投放 / 快车关键词）+ 商智商品明细 + ERP 成本表。金额单位：元。</div>
</div>
<script>window.__CHARTS = {json.dumps(charts, ensure_ascii=False)};</script>
<script>{JS}</script>
</body></html>"""


def error_page(msg: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>成交额与花费</title>
<style>{CSS}{GS_CSS}</style></head><body>
{navtop("/gmv-spend")}
<div class="wrap"><div class="card" style="margin-top:32px">
<h2>暂时无法生成</h2><div class="hint">{_e(msg)}</div>
<p class="hint">请检查成本表/本地数据是否有该区间，或换一个日期范围。</p>
<p><a class="gs-preset" href="/gmv-spend?preset=steady">回到默认区间</a></p>
</div></div></body></html>"""
