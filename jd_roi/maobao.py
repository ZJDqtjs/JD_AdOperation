# -*- coding: utf-8 -*-
"""京东毛保（毛利保证）测算。

2026-12 修正口径（用返利单 250860006 对账后）：
    京东毛保 = 毛保线 × 收入 − (收入 − 成本)
    收入     返利单里的「收入」= 消费者券后实付/京东实际销售金额；
             商智成交额通常是券前/含补贴价，只能当预估，用 revenueFactor 折算。
    成本     返利单里的「成本」≈ 扣点前供货价 supplyGross；
             旧的「扣点后 supply」会系统性低估成本约 6%。
    范围     按温层对应不同返利单（雨润禾常温 10%、冷冻 18%）；
             整张返利单汇总后判定，高毛利 SKU 可以抵低毛利 SKU。

毛保表次月才下传，所以页面默认显示「预估毛保」；导入返利单后显示
「实际毛保」并把每张 SKU 的 收入/商智成交额 比例写进校准表，
下个月起预估会自动用上个月的校准系数。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import settings

# 雨润禾的毛保线：低于该毛利率，京东会要求补到这条线
ACCOUNT_RULES = {
    "b": {"normal": 0.10, "frozen": 0.18},   # 账号 key
}
LABEL_RULES = {
    "雨润禾": {"normal": 0.10, "frozen": 0.18},
}
DEFAULT_RATES = {"normal": 0.10, "frozen": 0.18}

# 商智成交额 → 京东毛保收入 的默认折算系数。
# 2026-11 雨润禾返利单实测：13 个 SKU 的收入比商智成交额低约 13%，
# 双11 低价期单 SKU 可低 16%+。没有校准表时先按 0.94 保守预估。
REVENUE_FACTORS = {
    "b": 0.94,
    "雨润禾": 0.94,
}
DEFAULT_REVENUE_FACTOR = 1.0
PLATFORM_RATE = 0.06          # supply = supplyGross × (1 - 扣点)
CALIB_MIN, CALIB_MAX = 0.60, 1.40   # 校准系数范围，防止异常单把系数带飞
CALIB_MAX_BULK = 12.0               # 商智只覆盖到一小部分件数时（如纳豆 101/650）允许的放大上限

TEMP_LABEL = {"frozen": "冷冻品", "normal": "常温品"}

# 图片里已登记的两个温层（SKU 是精确身份，商品名里可能同时出现「玉米粒」等词）
SKU_TEMP = {
    # 半加工 · 郑晓静 → 冷冻
    "100012397626": "frozen",   # 玉米粒1000g（速冻）
    "100006799721": "frozen",   # 欧式杂菜1000g
    "100066081615": "frozen",   # 毛豆粒1000g
    "100063434620": "frozen",   # 甜青豆粒1000g
    "100063434664": "frozen",   # 脱皮玉米粒500g
    "100304983034": "frozen",   # 纳豆167.1g
    "100234746567": "frozen",   # 冷冻细薯条
    # 半加工 · 叶梅 → 常温
    "100024877397": "normal",   # 白拇指玉米
    "100024227294": "normal",   # 紫拇指玉米
    "100051680966": "normal",   # 玉米段1.2kg
    "100012495050": "normal",   # 甜玉米粒1000g
    "100244806952": "normal",   # 花糯玉米3斤礼盒装
    "100296324589": "normal",   # 白拇指玉米2斤礼盒
    "100172098848": "normal",   # 七彩冻干花生228g
    "100306607178": "normal",   # 冻干黑花生228g
}

# 未登记 SKU 的兜底：先看「冻干」（常温），再看冷冻词，都没有按常温
NORMAL_WORDS = ("冻干",)
FROZEN_WORDS = ("冷冻", "速冻", "解冻", "薯条", "什锦蔬菜", "欧式杂菜",
                "毛豆", "青豆", "纳豆")


def rules_for(account_key: str | None = None, account_label: str | None = None) -> dict | None:
    """该账号的毛保线；没配置返回 None（只出毛利，不判定触发）。"""
    key = str(account_key or "")
    if key in ACCOUNT_RULES:
        return dict(ACCOUNT_RULES[key])
    label = str(account_label or "")
    if label in LABEL_RULES:
        return dict(LABEL_RULES[label])
    return None


def temp_of(sku_id, item_name: str = "") -> str:
    sid = str(sku_id if sku_id is not None else "")
    if sid in SKU_TEMP:
        return SKU_TEMP[sid]
    name = str(item_name or "")
    if any(w in name for w in NORMAL_WORDS):
        return "normal"
    if any(w in name for w in FROZEN_WORDS):
        return "frozen"
    return "normal"


def page_rules(accounts: list[dict]) -> dict:
    """传给页面的规则（账号 key → 毛保线），以及温层判定表。"""
    rules = {}
    factors = {}
    for a in accounts or []:
        key = str(a.get("key"))
        r = rules_for(a.get("key"), a.get("label"))
        if r:
            rules[key] = r
        f = factor_for(a.get("key"), a.get("label"))
        if f != DEFAULT_REVENUE_FACTOR:
            factors[key] = f
    return {
        "rules": rules,
        "factors": factors,
        "skuTypes": dict(SKU_TEMP),
        "normalWords": list(NORMAL_WORDS),
        "frozenWords": list(FROZEN_WORDS),
        "tempLabels": dict(TEMP_LABEL),
    }


def factor_for(account_key=None, account_label=None) -> float:
    key = str(account_key or "")
    if key in REVENUE_FACTORS:
        return float(REVENUE_FACTORS[key])
    label = str(account_label or "")
    if label in REVENUE_FACTORS:
        return float(REVENUE_FACTORS[label])
    return DEFAULT_REVENUE_FACTOR


def _calib_path() -> Path:
    return settings.DATA_DIR / "maobao_calib.json"


def _bills_path() -> Path:
    return settings.DATA_DIR / "maobao_bills.json"


def _calib_meta_path() -> Path:
    return settings.DATA_DIR / "maobao_calib_meta.json"


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_calib() -> dict:
    """{accountKey: {skuId: 收入/商智成交额}}"""
    return _read_json(_calib_path())


def load_calib_meta() -> dict:
    """{accountKey: {billNo, start, end, pinned, source}}：当前校准基准返利单。"""
    return _read_json(_calib_meta_path())


def save_calib_meta(meta: dict) -> None:
    _write_json(_calib_meta_path(), meta)


def calib_basis(account_key) -> dict | None:
    return load_calib_meta().get(str(account_key or ""))


def calib_factor(account_key, sku_id, fallback: float) -> float:
    v = (load_calib().get(str(account_key or "")) or {}).get(str(sku_id))
    if isinstance(v, dict):
        v = v.get("rev")
    try:
        f = float(v)
    except (TypeError, ValueError):
        return fallback
    return f if CALIB_MIN <= f <= CALIB_MAX else fallback


def bill_key(account_key: str, start: str, end: str) -> str:
    return f"{account_key}|{start}|{end}"


def load_bill(account_key: str, start: str, end: str) -> dict | None:
    return _read_json(_bills_path()).get(bill_key(account_key, start, end))


def rows_sig(rows: list[dict] | None) -> str:
    """利润行件数签名：缓存重算后用它判断校准是否过期。"""
    parts = []
    for r in rows or []:
        try:
            q = int(float(r.get("qty") or 0))
        except (TypeError, ValueError):
            q = 0
        parts.append(f"{r.get('skuId')}:{q}")
    parts.sort()
    return hashlib.md5("|".join(parts).encode()).hexdigest()[:12]


def build_calib(items: list[dict], rows: list[dict] | None) -> dict:
    """按返利单 items 与当前利润行算出逐 SKU 的 rev/qty/cost 系数。"""
    sale_by_sku: dict[str, float] = {}
    qty_by_sku: dict[str, float] = {}
    for r in rows or []:
        try:
            q = float(r.get("qty") or 0)
            f = float(r.get("frontPrice") or 0)
        except (TypeError, ValueError):
            continue
        sid = str(r.get("skuId"))
        if q > 0:
            qty_by_sku[sid] = qty_by_sku.get(sid, 0) + q
            if f > 0:
                sale_by_sku[sid] = sale_by_sku.get(sid, 0) + q * f
    out: dict[str, dict] = {}
    for it in items or []:
        sale = sale_by_sku.get(it.get("skuId")) or 0
        if sale <= 0:
            continue
        ratio = float(it.get("revenue") or 0) / sale
        q0 = qty_by_sku.get(it.get("skuId")) or 0
        bq = float(it.get("qty") or 0)
        qty_ratio = (bq / q0) if q0 > 0 and bq > 0 else 1.0
        bulk = (ratio > CALIB_MAX and qty_ratio > 1.4
                and 0.75 <= ratio / qty_ratio <= 1.25)
        if CALIB_MIN <= ratio <= CALIB_MAX or bulk:
            entry = {"rev": round(ratio, 6)}
            if q0 > 0 and bq > 0:
                entry["qty"] = round(qty_ratio, 6)
                entry["cost"] = round(float(it.get("cost") or 0) / bq, 4)
            out[str(it.get("skuId"))] = entry
    return out


def calibrate_from_items(account_key: str, items: list[dict],
                         rows: list[dict] | None, bill_no: str = "",
                         replace: bool = False) -> None:
    """用返利单的 SKU 收入/件数/成本 校准当前利润行。

    校准基准锁定（pinned）到另一张返利单时，不覆盖当前校准——例如把
    2026-10 的 243849664 锁定为「正常月」基准后，11 月/12 月的预估都
    继续用 10 月系数，不会被双11 的 250860006 冲掉。
    """
    meta = load_calib_meta().get(str(account_key or ""))
    if meta and meta.get("pinned") and bill_no and meta.get("billNo") != bill_no:
        return
    calib = load_calib()
    if replace:
        calib[str(account_key)] = {}
    bucket = calib.setdefault(str(account_key), {})
    bucket.update(build_calib(items, rows))
    _write_json(_calib_path(), calib)


def ensure_calibration(account_key: str, rows: list[dict] | None,
                       start: str, end: str) -> None:
    """利润缓存变了（件数签名不同）就按已存返利单重算校准，不用重新上传。"""
    bill = load_bill(account_key, start, end)
    if not bill:
        return
    meta = load_calib_meta().get(str(account_key or ""))
    if meta and meta.get("pinned") and meta.get("billNo") != bill.get("billNo"):
        return
    sig = rows_sig(rows)
    if bill.get("rowsSig") == sig:
        return
    calibrate_from_items(account_key, bill.get("items") or [], rows,
                         bill_no=bill.get("billNo") or "",
                         replace=bool(meta and meta.get("pinned")
                                      and meta.get("billNo") == bill.get("billNo")))
    bill["rowsSig"] = sig
    bills = _read_json(_bills_path())
    bills[bill_key(account_key, start, end)] = bill
    _write_json(_bills_path(), bills)


def import_bill(path: str | Path, rows: list[dict] | None = None,
                account_key: str = "", rate: float | None = None,
                costs: dict | None = None,
                set_active: bool = True, pinned: bool = False) -> dict:
    """读取返利单明细 xlsx，汇总收入/成本；有利润行时顺便校准收入系数。

    返利单的「业务时间」决定它归属的区间，返回 total.start/end。
    """
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb["返利单明细"] if "返利单明细" in wb.sheetnames else wb.worksheets[0]
    agg: dict[str, dict] = {}
    bill_nos: set[str] = set()
    dmin = dmax = ""
    for r in ws.iter_rows(min_row=2, values_only=True):
        if not r or not r[0]:
            continue
        sku = str(r[0]).strip()
        try:
            rev = float(r[1] or 0)
            cost = float(r[2] or 0)
            qty = float(r[5] or 0)
        except (TypeError, ValueError):
            continue
        a = agg.setdefault(sku, {"qty": 0.0, "revenue": 0.0, "cost": 0.0,
                                  "itemName": r[9] or ""})
        a["qty"] += qty
        a["revenue"] += rev
        a["cost"] += cost
        day = str(r[4] or "")[:10]
        if len(day) == 10:
            dmin = day if not dmin or day < dmin else dmin
            dmax = day if not dmax or day > dmax else dmax
        if r[19]:
            bill_nos.add(str(r[19]).strip())
    wb.close()

    rate = float(rate if rate is not None else (DEFAULT_RATES.get("normal") or 0.10))
    items = []
    for sku, a in agg.items():
        profit = a["revenue"] - a["cost"]
        sf = rate * a["revenue"] - profit
        c = (costs or {}).get(sku) or {}
        items.append({"skuId": sku, "itemName": a["itemName"], "qty": int(a["qty"]),
                      "revenue": round(a["revenue"], 2), "cost": round(a["cost"], 2),
                      "profit": round(profit, 2),
                      "margin": (profit / a["revenue"]) if a["revenue"] else None,
                      "shortfall": round(sf, 2),
                      "channel": c.get("_source") or "warehouse"})
    items.sort(key=lambda x: -x["shortfall"])
    rev = sum(a["revenue"] for a in agg.values())
    cost = sum(a["cost"] for a in agg.values())

    def _sub(xs):
        r0 = sum(x["revenue"] for x in xs)
        c0 = sum(x["cost"] for x in xs)
        return {"qty": int(sum(x["qty"] for x in xs)),
                "revenue": round(r0, 2), "cost": round(c0, 2),
                "profit": round(r0 - c0, 2),
                "margin": ((r0 - c0) / r0) if r0 else None,
                "threshold": rate,
                "shortfall": round(max(0.0, rate * r0 - (r0 - c0)), 2)}

    total = _sub(items)
    total_wh = _sub([x for x in items if x["channel"] == "warehouse"])
    total_nw = _sub([x for x in items if x["channel"] != "warehouse"])
    out = {"ok": True, "billNo": "/".join(sorted(bill_nos)) or "—",
           "start": dmin, "end": dmax, "items": items, "total": total,
           "totalWarehouse": total_wh, "totalNonWarehouse": total_nw,
           "source": Path(path).name}

    # 校准：收入 / 件数 / 结算单价
    if rows and account_key:
        bno = out["billNo"]
        calibrate_from_items(account_key, items, rows, bill_no=bno,
                             replace=bool(set_active))
        out["rowsSig"] = rows_sig(rows)
        if set_active:
            meta = load_calib_meta()
            cur = meta.get(str(account_key))
            if pinned or not (cur and cur.get("pinned") and cur.get("billNo") != bno):
                meta[str(account_key)] = {
                    "billNo": bno, "start": dmin, "end": dmax,
                    "pinned": bool(pinned), "source": Path(path).name,
                }
                save_calib_meta(meta)

    bills = _read_json(_bills_path())
    bills[bill_key(str(account_key), dmin, dmax)] = out
    _write_json(_bills_path(), bills)
    return out


def scan_docs_bills(account_key: str = "", rate: float | None = None,
                    rows: list[dict] | None = None,
                    costs: dict | None = None) -> list[dict]:
    """自动导入 docs/ 与数据目录里还没导入过的「毛保-返利单号」明细表。"""
    done = {(x.get("source") or "") for x in _read_json(_bills_path()).values()}
    out = []
    folders = [Path(settings.BASE_DIR) / "docs", Path(settings.DATA_DIR)]
    seen: set[str] = set()
    for folder in folders:
        if not folder.exists():
            continue
        for p in sorted(folder.glob("*毛保*返利单号*.xlsx")):
            if p.name in done or p.name in seen or p.name.startswith("~$"):
                continue
            seen.add(p.name)
            try:
                out.append(import_bill(p, rows=rows, account_key=account_key,
                                       rate=rate, costs=costs))
            except Exception:  # noqa: BLE001  坏文件不阻断页面
                continue
    return out


def diagnose(rows: list[dict], account_key: str | None = None,
             account_label: str | None = None, costs: dict | None = None,
             start: str = "", end: str = "") -> dict:
    """按温层汇总毛利并判定毛保；返回可直接渲染的字典。

    收入 = 商智成交额 × 收入系数（校准表优先）；
    成本 = 扣点前供货价 supplyGross（缺失时按 supply / 0.94 反推）。
    """
    # 没配置毛保线的账号（如沛沛佳干货）不能套默认 10%/18%：那会把正常毛利
    # 算成「补差」。保留空规则，页面只展示毛利，threshold=None 不判定触发。
    rules = rules_for(account_key, account_label) or {}
    key = str(account_key or account_label or "")
    default_factor = factor_for(account_key, account_label)
    skus = (costs or {}).get("skus") or {}
    calib = load_calib().get(key) or {}
    actual = load_bill(key, start, end)
    if actual:
        # 本月返利单已下传：本月预估直接用本月的收入/件数/成本反推，避免拿
        # 10 月基准去套 11 月（双11）时把预估抬高；后续无单月份才用锁定基准。
        calib = build_calib(actual.get("items") or [], rows)
    basis_meta = calib_basis(key)
    basis_bill = None
    if basis_meta and basis_meta.get("start") and basis_meta.get("end"):
        basis_bill = load_bill(key, basis_meta["start"], basis_meta["end"])
    # 本月返利单已下传就用本的；还没下传（如 12 月）就用锁定的基准返利单
    # （2026-10 的 243849664）的 SKU 清单和点位，后续月份统一按 10 月系数测。
    scope_bill = actual or basis_bill
    is_basis_scope = bool(scope_bill and not actual)
    bill_scope = {x["skuId"]: x for x in ((scope_bill or {}).get("items") or [])}
    bill_rate = ((scope_bill or {}).get("total") or {}).get("threshold")
    groups = {
        "frozen": {"temp": "frozen", "label": TEMP_LABEL["frozen"], "qty": 0,
                   "sale": 0.0, "revenue": 0.0, "cost": 0.0, "profit": 0.0, "items": []},
        "normal": {"temp": "normal", "label": TEMP_LABEL["normal"], "qty": 0,
                   "sale": 0.0, "revenue": 0.0, "cost": 0.0, "profit": 0.0, "items": []},
    }
    if bill_scope:
        # 返利单已经下传：以它的 SKU 清单和点位为准。纳豆在 250860006 里是 10%，
        # 不能按「冷冻 18%」那张单算；否则它的 3,466 元溢出会被漏掉。
        rules = dict(rules)
        rules["bill"] = float(bill_rate or 0.10)
        bill_label = (f"按 {basis_meta['start'][:7]} 返利单范围"
                      if is_basis_scope and basis_meta else "返利单 10% 范围")
        groups["bill"] = {"temp": "bill", "label": bill_label, "qty": 0,
                          "sale": 0.0, "revenue": 0.0, "cost": 0.0, "profit": 0.0, "items": []}
    skipped: list[dict] = []
    non_warehouse: list[dict] = []
    for r in rows or []:
        try:
            qty = int(r.get("qty") or 0)
            front = float(r.get("frontPrice") or 0)
            supply = float(r.get("supply") or 0)
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        sid = str(r.get("skuId"))
        entry = calib.get(sid)
        qty_f = 1.0
        unit_cost = None
        if isinstance(entry, dict):
            rev_f = entry.get("rev", default_factor)
            qty_f = entry.get("qty", 1.0)
            unit_cost = entry.get("cost")
        else:
            rev_f = entry if entry is not None else default_factor
        try:
            rev_f = float(rev_f)
            qty_f = float(qty_f)
        except (TypeError, ValueError):
            rev_f, qty_f = default_factor, 1.0
        bulk = (rev_f > CALIB_MAX and qty_f > 1.4 and 0.75 <= rev_f / qty_f <= 1.25)
        if not (CALIB_MIN <= rev_f <= CALIB_MAX or bulk):
            rev_f = default_factor
        if not 0.5 <= qty_f <= (CALIB_MAX_BULK if bulk else 2.0):
            qty_f = 1.0
        c = skus.get(sid) or {}
        channel = c.get("_source") or "warehouse"
        try:
            gross = float(c.get("supplyGross") or 0)
        except (TypeError, ValueError):
            gross = 0.0
        if gross <= 0:
            gross = supply / (1 - PLATFORM_RATE) if supply > 0 else 0.0
        try:
            unit_cost = float(unit_cost) if unit_cost else gross
        except (TypeError, ValueError):
            unit_cost = gross

        temp_kind = temp_of(r.get("skuId"), r.get("itemName") or "")
        item = {"skuId": r.get("skuId"), "itemName": r.get("itemName") or "",
                "erpName": c.get("_name") or "",
                "qty": qty, "qtyEst": round(qty * qty_f, 1),
                "frontPrice": round(front, 2),
                "supply": round(supply, 2), "supplyGross": round(gross, 2),
                "unitCost": round(unit_cost, 2), "channel": channel,
                "tempKind": temp_kind,
                "factor": round(rev_f, 4), "qtyFactor": round(qty_f, 4)}
        if front <= 0 or gross <= 0:
            item["reason"] = "缺平均前台价" if front <= 0 else "缺扣点前供货价"
            skipped.append(item)
            continue
        if sid in bill_scope:
            temp = "bill"
            raw_thr = rules.get("bill")
        else:
            temp = temp_kind
            raw_thr = rules.get(temp)
        sale = qty * front
        revenue = sale * rev_f
        qty_est = qty * qty_f
        cost = qty_est * unit_cost
        profit = revenue - cost
        threshold = float(raw_thr) if raw_thr is not None else None
        sf = (threshold * revenue - profit) if threshold is not None else 0.0
        item.update({
            "temp": temp, "unitProfit": round(profit / qty_est, 2) if qty_est else None,
            "sale": round(sale, 2), "revenue": round(revenue, 2),
            "cost": round(cost, 2), "settle": round(cost, 2),
            "profit": round(profit, 2),
            "margin": (profit / revenue) if revenue else None,
            "threshold": threshold, "shortfall": round(sf, 2),
        })
        if channel != "warehouse":
            non_warehouse.append(item)
            continue
        g = groups[temp]
        g["qty"] += qty
        g["sale"] += sale
        g["revenue"] += revenue
        g["cost"] += cost
        g["profit"] += profit
        g["items"].append(item)

    out_groups = []
    order = ("frozen", "normal", "bill") if bill_scope else ("frozen", "normal")
    for t in order:
        g = groups[t]
        margin = (g["profit"] / g["revenue"]) if g["revenue"] else None
        raw_thr = rules.get(t)
        threshold = float(raw_thr) if raw_thr is not None else None
        if threshold is None or margin is None:
            shortfall, triggered = 0.0, False
        else:
            shortfall = max(0.0, threshold * g["revenue"] - g["profit"])
            triggered = margin < threshold
        g.update({
            "qty": g["qty"], "sale": round(g["sale"], 2),
            "revenue": round(g["revenue"], 2), "cost": round(g["cost"], 2),
            "settle": round(g["cost"], 2), "profit": round(g["profit"], 2),
            "margin": margin, "threshold": threshold,
            "triggered": triggered, "shortfall": round(shortfall, 2),
        })
        g["items"].sort(key=lambda x: -(x.get("shortfall") or 0))
        if g["items"]:
            out_groups.append(g)

    total = {
        "qty": sum(g["qty"] for g in out_groups),
        "sale": round(sum(g["sale"] for g in out_groups), 2),
        "revenue": round(sum(g["revenue"] for g in out_groups), 2),
        "cost": round(sum(g["cost"] for g in out_groups), 2),
        "settle": round(sum(g["cost"] for g in out_groups), 2),
        "profit": round(sum(g["profit"] for g in out_groups), 2),
    }
    total["margin"] = (total["profit"] / total["revenue"]) if total["revenue"] else None
    nw_rev = sum(float(x.get("revenue") or 0) for x in non_warehouse)
    nw_cost = sum(float(x.get("cost") or 0) for x in non_warehouse)
    nw_rate = float(rules.get("normal") or 0.10)
    non_warehouse_total = {
        "qty": sum(int(x.get("qty") or 0) for x in non_warehouse),
        "revenue": round(nw_rev, 2), "cost": round(nw_cost, 2),
        "profit": round(nw_rev - nw_cost, 2),
        "margin": ((nw_rev - nw_cost) / nw_rev) if nw_rev else None,
        "threshold": nw_rate,
        "shortfall": round(nw_rate * nw_rev - (nw_rev - nw_cost), 2) if nw_rev else 0.0,
    }
    return {"ok": True, "rules": rules, "groups": out_groups,
            "total": total, "skipped": skipped,
            "nonWarehouse": non_warehouse, "nonWarehouseTotal": non_warehouse_total,
            "factors": {k: (v.get("rev", default_factor) if isinstance(v, dict) else v)
                        for k, v in calib.items()},
            "defaultFactor": default_factor, "actual": actual,
            "basis": basis_meta, "scopeBasis": is_basis_scope,
            "estimated": True}
