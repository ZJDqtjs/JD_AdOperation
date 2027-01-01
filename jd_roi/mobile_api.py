# -*- coding: utf-8 -*-
"""移动端（PWA）专用接口。

桌面端的 ``/api/analysis`` 一次返回 1.4MB，手机端吃不消：首屏慢、流量贵、
宽表在窄屏上没法看。这里另做一套**面向手机**的精简接口：

- 只给手机要看的字段，不复刻桌面端所有页签；
- 用 ``dailystore`` 的按天聚合直接算，不走 ``analyze2.build``（全量分析 1.7s /
  1.4MB），口径与桌面端报表一致 —— 同一套 dailystore 聚合，两边数字对得上；
- **只读**：任何接口都不会触发抓取/爬虫。要重算（例如月度利润）由前端显式调
  桌面端已有的 ``/api/profit/run``，界面上会说明这一步会跑浏览器抓数。

返回体统一 ``{"ok": true, ...}``；出错时 ``{"ok": false, "error": ...}`` +
合适的 HTTP 状态码。手机端弱网，所以每份载荷都尽量小（列表都截断到 limit 行）。
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from fastapi.responses import JSONResponse

from . import (activity, analyze_ai, analyze2, catalog, dailystore as ds, indicators,
               itemprobe, mc_compete, pop_orders, pricewatch, profit, report2, settings, unionprice)

# 列表类接口默认返回多少行（手机一屏能看 10 行上下，翻页再说）
DEFAULT_LIMIT = 60
MAX_LIMIT = 300

# 只读的利润缓存读取器：load_cached 只碰磁盘，不起线程、不碰 profile 锁，
# 所以可以另开一个实例，避免和 webapp 里那个跑任务的实例抢状态。
_profit_reader = profit.ProfitRunner()


# ================================================================ 小工具
def _f(v, d: float = 0.0) -> float:
    try:
        if v is None or v == "":
            return d
        return float(v)
    except (TypeError, ValueError):
        return d


def _n(v):
    """可空数值：没值返回 None（区别于 0）。价格/费率这类字段要用，
    否则「没有价」会被当成「价是 0」。"""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _r2(v) -> float:
    return round(_f(v), 2)


def _pct(cur: float, prev: float) -> float | None:
    """环比百分比：上期为 0 时没有意义，返回 None（前端显示「—」而不是 +∞）。"""
    if not prev:
        return None
    return round((cur - prev) / abs(prev) * 100, 2)


def _today() -> dt.date:
    """走 settings 的目标时区，不能用裸 datetime.now()（容器时区可能被污染）。"""
    return settings.today()


def _keys_of(account: str | None) -> list[str]:
    """把 account 参数解析成账号 key 列表。

    ``all`` / 空 → 全部账号；单个 key → 就它；不认识的 key → 回主账号
    （手机端 URL 传错了也别白屏）。
    """
    all_keys = [a["key"] for a in settings.ad_accounts()]
    if not all_keys:
        return []
    acc = (account or "").strip()
    if not acc or acc == "all":
        return all_keys
    if acc in all_keys:
        return [acc]
    main = settings.MAIN_ACCOUNT
    return [main if main in all_keys else all_keys[0]]


def _account_meta() -> list[dict]:
    out = []
    for a in settings.ad_accounts():
        out.append({"key": a["key"], "label": a.get("label") or a["key"],
                    "accountId": a.get("account_id")})
    return out


def _resolve_range(start: str | None, end: str | None, days: int | None,
                   default_days: int = 7) -> tuple[str, str]:
    """默认区间贴着本地已抓的数据（和桌面端 ui_range 一样），
    否则手机端打开会看到一片「没有数据」的跨期区间。"""
    if start and end:
        try:
            return ds.norm_day(start), ds.norm_day(end)
        except Exception:  # noqa: BLE001
            pass
    n = int(days) if days else default_days
    rng = analyze_ai.local_range(settings.ad_accounts(), max(n, 1))
    if rng:
        return rng
    e = _today()
    s = e - dt.timedelta(days=max(n, 1) - 1)
    return s.isoformat(), e.isoformat()


def _prev_range(start: str, end: str) -> tuple[str, str]:
    """上一期同长区间（环比用）。"""
    try:
        d0 = dt.date.fromisoformat(start)
        d1 = dt.date.fromisoformat(end)
    except ValueError:
        return "", ""
    n = (d1 - d0).days + 1
    return (d1 - dt.timedelta(days=n)).isoformat(), (d1 - dt.timedelta(days=1)).isoformat()


# ================================================================ 广告口径
def _derive(raw: dict) -> dict:
    """派生指标。

    入参用 dailystore 的**原始字段名**（cost / impressions / clicks /
    totalOrderCnt / totalOrderSum / totalCartCnt），出参用对外的短名
    （cost / imp / clk / ord / amt / cart）。

    口径与桌面端报表一致（ROI = 成交额 ÷ 花费，CVR = 订单 ÷ 点击）。
    之前按位置传参（cost, amt, ord, clk, imp）容易把 impressions 传到 cost
    槽位上 —— 一次就够，位多了以后每次都要数，改成按名字取。
    """
    cost = _f(raw.get("cost"))
    amt = _f(raw.get("totalOrderSum"))
    ord_ = _f(raw.get("totalOrderCnt"))
    clk = _f(raw.get("clicks"))
    imp = _f(raw.get("impressions"))
    cart = _f(raw.get("totalCartCnt"))
    return {
        "cost": _r2(cost),
        "amt": _r2(amt),
        "ord": int(ord_),
        "clk": int(clk),
        "imp": int(imp),
        "cart": int(cart),
        "roi": round(amt / cost, 2) if cost else 0.0,
        "ctr": round(clk / imp * 100, 2) if imp else 0.0,
        "cvr": round(ord_ / clk * 100, 2) if clk else 0.0,
        "cpc": round(cost / clk, 2) if clk else 0.0,
        "cpa": round(cost / ord_, 2) if ord_ else 0.0,
        "aov": round(amt / ord_, 2) if ord_ else 0.0,
        # 加购率 = 加购数 ÷ 点击数（和桌面端 analyze2._metrics 同口径，
        # 别写成 加购÷订单 —— 那是另一个量级，数字会差好几倍）
        "cartRate": round(cart / clk * 100, 2) if clk else 0.0,
    }


def _ad_window(keys: list[str], start: str, end: str) -> dict:
    """区间内各账号的「京准通概览-计划」汇总（与桌面端 accounts[].totals 同源同数）。

    全站营销（swa）是**独立口径**，平台只给到 SPU 汇总，不能和上面的花费/订单
    相加 —— 这里单列一个 swa 块，界面上也单独标注。
    """
    tot = {"impressions": 0.0, "clicks": 0.0, "cost": 0.0,
           "totalOrderCnt": 0.0, "totalOrderSum": 0.0, "totalCartCnt": 0.0}
    per_account = []
    for k in keys:
        w = ds.load_window(k, "jzt_campaign", start, end)
        ext = dict((w or {}).get("ext") or {})
        rows = (w or {}).get("rows") or []
        # dailystore 的 ext 只给 5 个字段（没有加购数），加购要从行里自己加
        ext["totalCartCnt"] = sum(_f(r.get("totalCartCnt")) for r in rows)
        days = (w or {}).get("days") or []
        per_account.append({
            "key": k,
            "label": settings.get_account(k).get("label") or k,
            "days": len(days),
            "hasData": bool(days),
            **_derive(ext),
        })
        for fld in tot:
            tot[fld] += _f(ext.get(fld))

    out = _derive(tot)
    out["accounts"] = per_account
    out["days"] = len(set().union(*[set(ds.days_for(k, "jzt_campaign")) for k in keys])
                      & set(ds.day_span(start, end))) if keys else 0
    out["swa"] = _swa_window(keys, start, end)
    return out


def _swa_window(keys: list[str], start: str, end: str) -> dict:
    """全站营销（单品/新品推广）汇总 —— 独立口径，只作结构参考。"""
    cost = amt = ord_ = 0.0
    got = False
    for k in keys:
        w = ds.load_window(k, "swa_campaign", start, end)
        for r in ((w or {}).get("rows") or []):
            got = True
            cost += _f(r.get("cost"))
            amt += _f(r.get("totalOrderSum"))
            ord_ += _f(r.get("totalOrderCnt"))
    if not got:
        return {"available": False}
    return {"available": True, "cost": _r2(cost), "amt": _r2(amt),
            "ord": int(ord_), "roi": round(amt / cost, 2) if cost else 0.0}


def _ad_daily(keys: list[str], start: str, end: str) -> list[dict]:
    """逐日花费/成交/订单/ROI —— 手机端折线图用。

    一天一行（多账号取并集：某天只有 B 账号有数据也画出来，值取有数据的那边）。
    """
    out = []
    for day in ds.day_span(start, end):
        agg = {"impressions": 0.0, "clicks": 0.0, "cost": 0.0,
               "totalOrderCnt": 0.0, "totalOrderSum": 0.0, "totalCartCnt": 0.0}
        hit = False
        for k in keys:
            w = ds.load_window(k, "jzt_campaign", day, day)
            if not w:
                continue
            ext = w.get("ext") or {}
            if not (ext.get("days") or w.get("days")):
                continue
            hit = True
            for fld in agg:
                agg[fld] += _f(ext.get(fld))
            # 同上：加购数不在 ext 里，从当天行里加
            agg["totalCartCnt"] += sum(_f(r.get("totalCartCnt"))
                                       for r in (w.get("rows") or []))
        if not hit:
            continue
        d = _derive(agg)
        out.append({"day": day, **d})
    return out


def _ad_plans(keys: list[str], start: str, end: str, limit: int) -> list[dict]:
    """计划榜（京准通概览-计划，按 campaignId 聚合）。"""
    rows: dict = {}
    for k in keys:
        w = ds.load_window(k, "jzt_campaign", start, end)
        for r in ((w or {}).get("rows") or []):
            cid = str(r.get("campaignId") or "")
            if not cid:
                continue
            e = rows.setdefault(cid, {"campaignId": cid,
                                      "name": r.get("campaignName") or cid,
                                      "account": k,
                                      "impressions": 0.0, "clicks": 0.0, "cost": 0.0,
                                      "totalOrderCnt": 0.0, "totalOrderSum": 0.0,
                                      "totalCartCnt": 0.0})
            for fld in ("impressions", "clicks", "cost", "totalOrderCnt",
                        "totalOrderSum", "totalCartCnt"):
                e[fld] += _f(r.get(fld))
    out = []
    for e in rows.values():
        out.append({"campaignId": e["campaignId"], "name": e["name"],
                    "account": e["account"], **_derive(e)})
    out.sort(key=lambda x: x["cost"], reverse=True)
    return out[:limit]


def _sku_costs(keys: list[str], start: str, end: str) -> dict:
    """每个 SKU 的成本/毛利/保本 ROI。

    口径完全复用桌面端 ``analyze2.sku_cost_of``：
      - 前台件单价 = 商智成交额 ÷ 商智件数（消费者实付）
      - 贡献 = ERP 单件毛利（优先）或 供货-货品-运费-包材-人工
      - 毛利率 = 贡献 ÷ 前台件单价，**保本 ROI = 1 ÷ 毛利率**
      - 放量线 = 保本线 × 1.25

    有了保本线，广告的 ROI 才有意义：ROI 低于保本 = 花钱买亏，
    高于放量线 = 可以加投。这是「数据有没有意义」的关键。
    """
    try:
        costs = settings.load_costs(start, end) or {}
    except Exception:  # noqa: BLE001
        costs = {}
    try:
        model = analyze2.load_cost_model()
        units = settings.costs_unit_map()
    except Exception:  # noqa: BLE001
        model, units = {}, {}
    # 商智逐 SKU 的成交额与件数 → 前台件单价
    unit_price: dict = {}
    names: dict = {}
    for k in keys:
        w = ds.load_window(k, "sz_product", start, end)
        for r in ((w or {}).get("rows") or []):
            sid = str(r.get("sku_id") or "")
            if not sid:
                continue
            amt = _f(r.get(indicators.SZ_AMT))
            qty = _f(r.get(indicators.SZ_QTY))
            if qty > 0:
                unit_price[sid] = round(amt / qty, 2)
            nm = str(r.get("name") or "").strip()
            if nm and not names.get(sid):
                names[sid] = nm
    out: dict = {}
    for sid, price in unit_price.items():
        try:
            cost = analyze2.sku_cost_of(sid, price, model, costs, units,
                                        names.get(sid, ""))
        except Exception:  # noqa: BLE001
            continue
        out[sid] = {
            "unitPrice": price,
            "margin": cost.get("margin"),
            "breakeven": cost.get("breakeven"),
            "growLine": cost.get("growLine"),
            "grossPerOrder": cost.get("grossPerOrder"),
            "supply": cost.get("supply"),
            "supplyGross": cost.get("supplyGross"),
            "costSource": cost.get("costSource"),
            "costWarn": cost.get("costWarn") or "",
        }
    return out


def _blended_breakeven(costs_map: dict, rows: list) -> tuple:
    """一篮子 SKU 的加权保本线（按成交额加权毛利率 → 1/加权毛利率）。

    和桌面端 ``analyze2.blended_breakeven`` 同口径。
    """
    amt = 0.0
    profit = 0.0
    for r in rows:
        sid = str(r.get("skuId") or "")
        c = costs_map.get(sid)
        if not c:
            continue
        a = _f(r.get("amt"))
        mg = _f(c.get("margin"))
        if a <= 0 or mg <= 0:
            continue
        amt += a
        profit += a * mg
    if amt <= 0 or profit <= 0:
        return 0.0, 0.0
    mg = profit / amt
    return round(1 / mg, 2), round(mg, 4)


def _ad_skus(keys: list[str], start: str, end: str, limit: int,
             costs_map: dict | None = None) -> list[dict]:
    """SKU 榜（智能投放-商品，按 skuId 合并同 SKU 的多个计划）。

    商品名取**商智口径的真名**（sz_product.name），不是 jst_sku 里的 campaignName ——
    那个是计划名，显示出来会变成「商品_常规推广_智能化_薯条」这种，不是商品。
    """
    rows: dict = {}
    for k in keys:
        w = ds.load_window(k, "jst_sku", start, end)
        for r in ((w or {}).get("rows") or []):
            sid = str(r.get("skuId") or "")
            if not sid:
                continue
            e = rows.setdefault(sid, {"skuId": sid, "name": "", "account": k,
                                      "impressions": 0.0, "clicks": 0.0, "cost": 0.0,
                                      "totalOrderCnt": 0.0, "totalOrderSum": 0.0,
                                      "totalCartCnt": 0.0})
            for fld in ("impressions", "clicks", "cost", "totalOrderCnt",
                        "totalOrderSum", "totalCartCnt"):
                e[fld] += _f(r.get(fld))
    # 真名 + 短名（商智口径）
    for k in keys:
        w = ds.load_window(k, "sz_product", start, end)
        for r in ((w or {}).get("rows") or []):
            sid = str(r.get("sku_id") or "")
            nm = str(r.get("name") or "").strip()
            if sid and nm and not rows.get(sid, {}).get("name"):
                if sid in rows:
                    rows[sid]["name"] = nm
    out = []
    for e in rows.values():
        item = {"skuId": e["skuId"], "name": e["name"], "account": e["account"],
                **_derive(e)}
        try:
            item["shortName"] = report2._short_name(e["name"]) or e["name"][:12]
        except Exception:  # noqa: BLE001
            item["shortName"] = e["name"][:12]
        c = (costs_map or {}).get(e["skuId"]) or {}
        item["breakeven"] = c.get("breakeven")
        item["growLine"] = c.get("growLine")
        item["margin"] = c.get("margin")
        item["grossPerOrder"] = c.get("grossPerOrder")
        item["costWarn"] = c.get("costWarn") or ""
        out.append(item)
    out.sort(key=lambda x: x["cost"], reverse=True)
    return out[:limit]


# ================================================================ 价格
def _latest_price_day(keys: list) -> str:
    """最近一天真正有成交价数据的日期（今天实时还没抓、昨天 T+1 还没出数时回退用）。"""
    best = ""
    for k in keys:
        try:
            snap = pricewatch.latest_snapshot(k) or {}
        except Exception:  # noqa: BLE001
            snap = {}
        day = str(snap.get("day") or "")
        if day > best:
            best = day
    if best:
        return best
    for k in keys:
        try:
            for day in reversed(ds.days_for(k, "sz_product")[-15:]):
                if ds.payload_rows(ds.load_day(k, day, "sz_product")) > 0:
                    if day > best:
                        best = day
                    break
        except Exception:  # noqa: BLE001
            continue
    return best


def _price_payload(account: str, start: str, end: str, limit: int) -> dict:
    """SKU 前台价（逐日价 + 涨跌 + 商品页实测价 / 联盟券后价）。

    复用桌面端 /api/price 的同一套数据源，但只回手机要用的字段，
    并把 spark 压成「天 → 价」的稀疏数组（缺价那天是 null，不是 0）。
    """
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = account or settings.MAIN_ACCOUNT
    if acc != "all" and acc not in keys:
        acc = settings.MAIN_ACCOUNT
    span = ds.day_span(start, end)
    if len(span) > 400:
        return {"ok": False, "error": "区间最长 400 天，请缩小范围"}
    data = pricewatch.build(acc, span[0], span[-1])
    days = list(data.get("days") or [])
    rows_all = data.get("rows") or []

    today_iso = ds.today().isoformat()
    anchor = max((str(r.get("latestDay") or "") for r in rows_all), default=today_iso)
    stale_cutoff = ((dt.date.fromisoformat(anchor) - dt.timedelta(days=1)).isoformat()
                    if anchor else "")

    probe = {"available": False}
    union = {"available": False}
    try:
        wl = unionprice.load_watchlist().get("skus") or []
    except Exception:  # noqa: BLE001
        wl = []

    # 供货价（扣点前）：前台价旁边摆着成本，才看得出还有多少毛利空间
    cost_skus: dict = {}
    try:
        cost_skus = (settings.load_costs(start, end) or {}).get("skus") or {}
    except Exception:  # noqa: BLE001
        cost_skus = {}

    try:
        probe = itemprobe.attach(rows_all, span[-1], active_cutoff=stale_cutoff,
                                 keep_skus=wl)
    except Exception as exc:  # noqa: BLE001
        probe = {"available": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    try:
        union = unionprice.attach(rows_all, span[-1], active_cutoff=stale_cutoff,
                                  keep_skus=wl)
    except Exception as exc:  # noqa: BLE001
        union = {"available": False, "error": f"{type(exc).__name__}: {exc}"[:200]}

    rows = []
    for r in rows_all:
        spark = r.get("spark") or []
        name = r.get("itemName") or ""
        # 短名称：复用桌面端 report2._short_name（品牌+品名+规格），
        # 手机一行放不下全名，列表里显示短名、搜索时两个名字都能命中
        try:
            short = report2._short_name(name)
        except Exception:  # noqa: BLE001
            short = ""
        if not short:
            short = name[:12]
        sec = r.get("unionSeckill") or {}
        probe_sec = r.get("probeSeckill") or {}
        crow = cost_skus.get(str(r.get("skuId") or "")) or {}
        # 券：联盟到手价实际计入的券（unionCoupon）优先，商品页实测券（probeCoupon）兜底
        coupon = r.get("unionCoupon") or r.get("probeCoupon") or ""
        # 展示价优先级与桌面端 webapp.realPriceOf() 完全一致：
        #   联盟/浏览器真实含券到手价 > 商品页探寻价 > 商智成交均价
        # 只显示商智成交均价会看不出实际到手多少（券后差几元很常见）。
        _up = _n(r.get("unionPrice"))
        _pp = _n(r.get("probePrice"))
        _lp = _n(r.get("priceLatest"))
        if _up is not None:
            _real, _src = _up, "union"
        elif _pp is not None:
            _real, _src = _pp, "probe"
        else:
            _real, _src = _lp, "sz"
        rows.append({
            "skuId": r.get("skuId"),
            "name": name,
            "shortName": short,
            "img": r.get("img") or "",
            "url": ("https:" + r["url"]) if str(r.get("url") or "").startswith("//")
                    else (r.get("url") or ""),
            "priceLatest": r.get("priceLatest"),
            "realPrice": _real,
            "priceSource": _src,
            "latestDay": r.get("latestDay"),
            "pricePrev": r.get("pricePrev"),
            "changeDod": r.get("changeDod"),
            "changeDodPct": r.get("changeDodPct"),
            "priceAvg": r.get("priceAvg"),
            "priceMin": r.get("priceMin"),
            "priceMax": r.get("priceMax"),
            "swingPct": r.get("swingPct"),
            "amt": r.get("amt"),
            "qty": r.get("qty"),
            "orders": r.get("orders"),
            "uv": r.get("uv"),
            "probePrice": r.get("probePrice"),
            "probePriceText": r.get("probePriceText"),
            "probeBadges": r.get("probeBadges") or [],
            "probeReason": r.get("probeReason") or "",
            "probeCoupon": r.get("probeCoupon") or "",
            "probeSeckill": probe_sec,
            "unionPrice": r.get("unionPrice"),
            "unionListPrice": r.get("unionListPrice"),
            "unionCoupon": r.get("unionCoupon") or "",
            "coupon": coupon,
            # 秒杀要带全：现价、原价、是否在抢、剩多久、预告时间 —— 手机上一眼要能判断
            "unionSeckill": sec,
            "unionSource": r.get("unionSource") or "",
            # 两个成本口径别混：
            #   supply      = 到手结算价（已扣平台点位，我们真正拿到的）
            #   supplyGross = 扣点前金额（平台点位之前）
            "supply": crow.get("supply"),
            "supplyGross": r.get("supplyGross") or crow.get("supplyGross"),
            "spark": spark[:400],
            "sparkReal": (r.get("sparkReal") or [])[:400],
        })
    rows.sort(key=lambda x: _f(x.get("amt")), reverse=True)

    up = sum(1 for r in rows if _f(r.get("changeDodPct")) > 0.5)
    down = sum(1 for r in rows if _f(r.get("changeDodPct")) < -0.5)
    latest_day = _latest_price_day(keys if acc == "all" else [acc])
    return {
        "ok": True,
        "account": acc,
        "label": (data.get("label") or acc),
        "start": start, "end": end,
        "days": days,
        "staleCutoff": stale_cutoff,
        "latestDataDay": latest_day,
        "realtimeDay": data.get("realtimeDay"),
        "totals": data.get("totals") or {},
        "probe": probe,
        "union": union,
        "watchlist": wl,
        "summary": {"skuCount": len(rows), "up": up, "down": down,
                    "flat": max(len(rows) - up - down, 0)},
        "rows": rows[:limit],
        "truncated": len(rows) > limit,
    }


# ================================================================ 团长活动
def _activity_payload(account: str, start: str, end: str, limit: int) -> dict:
    """团长活动：团长榜 + 今日实时 + 报名清单 + 即将结束的活动。

    数据源都是本地缓存（perf / orders / signups / activities），只读不抓。
    """
    keys = _keys_of(account)
    labels = {a["key"]: (a.get("label") or a["key"]) for a in settings.ad_accounts()}
    today_iso = _today().isoformat()

    # ---- 团长榜：把每天的 cp 榜按团长累加
    perf = activity.load_perf(keys, start, end)
    leaders: dict = {}
    day_rows = []
    for d in (perf.get("days") or []):
        day = str(d.get("date") or "")
        summ = d.get("summary") or {}
        day_rows.append({"day": day, "orders": int(_f(summ.get("inOrderCnt"))),
                         "leaders": int(_f(summ.get("inOrderCpUnionCnt"))),
                         "clicks": int(_f(summ.get("clickCnt"))),
                         "skus": int(_f(summ.get("inOrderSkuCnt")))})
        for cp in (d.get("cp") or []):
            uid = str(cp.get("cpUnionId") or "")
            if not uid:
                continue
            e = leaders.setdefault(uid, {"cpUnionId": uid,
                                         "name": cp.get("cpUnionName") or uid,
                                         "gmv": 0.0, "fee": 0.0, "orders": 0.0,
                                         "clicks": 0.0, "skuCnt": 0.0, "days": 0})
            e["gmv"] += _f(cp.get("estimateGMV"))
            e["fee"] += _f(cp.get("estimateFee"))
            e["orders"] += _f(cp.get("estimateOrderCnt"))
            e["clicks"] += _f(cp.get("clickCnt"))
            e["skuCnt"] += _f(cp.get("inOrderSkuCnt"))
            e["days"] += 1
            if cp.get("tags"):
                e["tags"] = list(cp.get("tags") or [])
    leader_rows = []
    for e in leaders.values():
        leader_rows.append({
            "cpUnionId": e["cpUnionId"], "name": e["name"],
            "gmv": _r2(e["gmv"]), "fee": _r2(e["fee"]),
            "orders": int(e["orders"]), "clicks": int(e["clicks"]),
            "skuCnt": int(e["skuCnt"]), "days": e["days"],
            "roi": round(e["gmv"] / e["fee"], 2) if e["fee"] else 0.0,
            "tags": e.get("tags") or [],
        })
    leader_rows.sort(key=lambda x: x["gmv"], reverse=True)

    # ---- 今日实时：今天的 perf 汇总 + 订单明细里的 GMV/费用
    rt = {"available": False, "day": today_iso}
    perf_today = activity.load_perf(keys, today_iso, today_iso)
    for d in (perf_today.get("days") or []):
        summ = d.get("summary") or {}
        rt = {"available": True, "day": today_iso,
              "orders": int(_f(summ.get("inOrderCnt"))),
              "leaders": int(_f(summ.get("inOrderCpUnionCnt"))),
              "clicks": int(_f(summ.get("clickCnt"))),
              "skus": int(_f(summ.get("inOrderSkuCnt"))),
              "fetchedAt": d.get("fetchedAt") or ""}
        break
    # 预估 GMV / 预估费用：与桌面端 today_perf_meta 同源（perf 的 sku 预估），
    # 这样「今日实时」卡里的 GMV 和桌面端是同一个数，别混用订单明细口径。
    try:
        pmeta = activity.today_perf_meta(keys)
        rt["gmv"] = pmeta.get("gmv")
        rt["fee"] = pmeta.get("fee")
        rt["orders"] = int(_f(pmeta.get("order")))
        rt["clicks"] = int(_f(pmeta.get("click")))
        if pmeta.get("fetchedAt"):
            rt["fetchedAt"] = pmeta.get("fetchedAt")
    except Exception:  # noqa: BLE001
        pass
    # 订单明细是 T+1 落的：今天多半还没抓到，退到最近有明细的那天，
    # 并把日期标出来（别让人以为这是今天的 GMV）。
    orders_day = today_iso
    ord_data = activity.load_orders(keys, today_iso, today_iso)
    if not (ord_data.get("days") or []):
        d0 = dt.date.fromisoformat(today_iso)
        for back in range(1, 8):
            day = (d0 - dt.timedelta(days=back)).isoformat()
            got = activity.load_orders(keys, day, day)
            if got.get("days"):
                ord_data = got
                orders_day = day
                break
    # 一个账号一天 = 一条记录，多账号要**累加**：
    # 之前写成覆盖，b 账号当天没活动就把 main 的 GMV 抹成 0 了。
    gmv = fee = 0.0
    activities = 0
    order_day = ""
    fetched = ""
    for d in (ord_data.get("days") or []):
        acts = d.get("acts") or {}
        activities += len(acts)
        for a in acts.values():
            gmv += _f((a or {}).get("gmv"))
            fee += (_f((a or {}).get("cosFee")) + _f((a or {}).get("cpFee"))
                    + _f((a or {}).get("platformFee")))
        order_day = order_day or str(d.get("date") or "")
        fetched = fetched or str(d.get("fetchedAt") or "")
    if order_day:
        # 订单明细是**完成/付款口径**且 T+1 落，跟 perf 的「下单预估」不是一个数，
        # 单独放字段，界面上标清日期，别和上面的预估 GMV 混在一张卡里。
        rt["paidGmv"] = _r2(gmv)
        rt["paidFee"] = _r2(fee)
        rt["paidActivities"] = activities
        rt["ordersDay"] = order_day
        rt["paidFetchedAt"] = fetched
        rt["available"] = True

    # ---- 报名清单（区间内报名 / 区间内生效）
    since = (dt.date.fromisoformat(start) - dt.timedelta(days=90)).isoformat()
    signups = activity.load_signups(keys, since=since)
    acts_doc = activity.load_activities(keys)
    items = acts_doc.get("items") or {}
    unions = acts_doc.get("unions") or {}

    def _covers(r: dict, day: str) -> bool:
        s = str(r.get("startDate") or "") or str(r.get("actStart") or "")
        e = str(r.get("endDate") or "") or str(r.get("actEnd") or "")
        if not s and not e:
            return False
        return (not s or day >= s) and (not e or day <= e)

    signup_rows = []
    for r in signups:
        opt_day = str(r.get("optTime") or "")[:10]
        in_range = (opt_day >= start and opt_day <= end)
        effective = _covers(r, start) or (opt_day >= start and opt_day <= end)
        if not (in_range or effective):
            continue
        aid = str(r.get("activityId") or "")
        info = items.get(aid) or {}
        signup_rows.append({
            "key": r.get("key"),
            "account": r.get("account"),
            "accountLabel": r.get("accountLabel") or labels.get(r.get("account"), ""),
            "optTime": r.get("optTime"),
            "activityId": aid,
            "activityName": r.get("activityName") or info.get("title") or "",
            "skuId": r.get("skuId"),
            "commission": r.get("commission"),
            "serviceFee": r.get("serviceFee"),
            "startDate": r.get("startDate") or r.get("actStart") or "",
            "endDate": r.get("endDate") or r.get("actEnd") or "",
            "cpUnionId": r.get("cpUnionId"),
            "cpUnionName": r.get("cpUnionName")
            or (unions.get(str(r.get("cpUnionId")) or "") or {}).get("name") or "",
            "official": bool(r.get("official")),
            "effective": effective,
            "activityActive": bool(info.get("active")),
            "activityEnd": info.get("endTime") or r.get("actEnd") or "",
        })
    signup_rows.sort(key=lambda x: str(x.get("optTime") or ""), reverse=True)

    # ---- 即将结束 / 已结束的活动
    ending = []
    for aid, info in items.items():
        et = str(info.get("endTime") or "")
        if not et:
            continue
        if et < start:
            continue
        ending.append({"activityId": aid, "title": info.get("title") or "",
                       "endTime": et, "startTime": info.get("startTime") or "",
                       "active": bool(info.get("active")),
                       "goodsCnt": info.get("appliedGoodsCnt") or 0,
                       "commissionRateMax": info.get("commissionRateMax"),
                       "cpUnionId": info.get("cpUnionId") or "",
                       "cpUnionName": (unions.get(str(info.get("cpUnionId") or "")) or {})
                       .get("name") or ""})
    ending.sort(key=lambda x: x["endTime"])

    sku_rows, rt_fetched_at = _activity_skus(keys, start, end, limit)
    # 今日实时卡片要标「数据是什么时候刷的」：
    # 实时 SKU 数据来自数据看板的 realtime 缓存，抓取时间取它自己的 fetchedAt；
    # 拿不到就退回团长诊断的 fetchedAt。
    if rt_fetched_at:
        rt["skuFetchedAt"] = rt_fetched_at
    return {
        "ok": True,
        "range": {"start": start, "end": end},
        # 这一段到底是不是「今天」——只有今天才显示今日实时面板。
        # 前端之前用 start===end 判断，于是切到「昨天」也把今天的实时面板挂着。
        "isToday": (start == end == today_iso),
        "accounts": [{"key": k, "label": labels.get(k, k)} for k in keys],
        "realtime": rt,
        "daily": day_rows,
        "leaders": leader_rows[:limit],
        "leaderTotal": len(leader_rows),
        "signups": signup_rows[:limit],
        "signupTotal": len(signup_rows),
        "ending": ending[:limit],
        "unionCount": len(unions),
        "skus": sku_rows,
    }


def _price_history(account: str, sku_id: str, days: int = 30) -> dict:
    """单个 SKU 最近 N 天的前台价走势（给价格详情抽屉用）。

    价格页默认看「今天」，那时列表里的走势只有一个点、看不出趋势。
    抽屉里单独拉一段历史当参照 —— 按需拉，不给列表页加负担。
    """
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = account or settings.MAIN_ACCOUNT
    if acc != "all" and acc not in keys:
        acc = settings.MAIN_ACCOUNT
    end = ds.today()
    start = end - dt.timedelta(days=max(int(days or 30), 2) - 1)
    try:
        data = pricewatch.build(acc, start.isoformat(), end.isoformat())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    row = None
    for r in (data.get("rows") or []):
        if str(r.get("skuId")) == str(sku_id):
            row = r
            break
    if not row:
        return {"ok": True, "found": False, "days": [], "spark": []}
    return {
        "ok": True,
        "found": True,
        "skuId": str(sku_id),
        "name": row.get("itemName") or "",
        "days": list(data.get("days") or []),
        "spark": list(row.get("spark") or []),
        "priceAvg": row.get("priceAvg"),
        "priceMin": row.get("priceMin"),
        "priceMax": row.get("priceMax"),
        "changePct": row.get("changePct"),
        "change": row.get("change"),
    }


# ================================================================ 常规推广
# 全店推广(planType=1) + 单品计划(planType=12)：非团长的常规低佣金渠道。
# 与桌面端 activity_ui 的「常规推广」页签同源同口径 —— 但**不并入**团长招商
# 活动口径，也不参与团长 ROI / 优化规则，只作记录与筛选查看。
_REG_TYPES = ("1", "12")
_REG_LABELS = {"1": "全店推广", "12": "单品计划"}
_REG_SUM_KEYS = ("clicks", "uv", "orderCnt", "orderGmv", "preCommAmount",
                 "fiOrderCnt", "fiGmv", "payCommAmount")
# 看板的完成金额字段叫 fiOrderGmv，这里统一成 fiGmv 跟订单明细口径对齐
_REG_FIELD_ALIAS = {"fiOrderGmv": "fiGmv"}


def _reg_metrics(rows) -> dict:
    """按日行汇总，字段名与桌面端 _sum_metrics_rows 一致。"""
    out = {k: 0.0 for k in _REG_SUM_KEYS}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for k in _REG_SUM_KEYS:
            out[k] += _f(row.get(k))
        out["fiGmv"] += _f(row.get("fiOrderGmv"))
    return out


def _reg_ratios(m: dict) -> dict:
    """三个比率，口径与桌面端一致。"""
    return {
        "cvr": round(m.get("orderCnt", 0) / m["clicks"] * 100, 2) if m.get("clicks") else 0.0,
        "preCommRate": round(m.get("preCommAmount", 0) / m["orderGmv"] * 100, 2)
        if m.get("orderGmv") else 0.0,
        "payCommRate": round(m.get("payCommAmount", 0) / m.get("fiGmv", 0) * 100, 2)
        if m.get("fiGmv") else 0.0,
    }


def _reg_short_name(name: str) -> str:
    """商品短名（品牌+品名+规格），与桌面端 report2._short_name 同一套规则。"""
    try:
        return report2._short_name(name) or ""
    except Exception:  # noqa: BLE001
        return ""


def _regular_payload(account: str, start: str, end: str, limit: int) -> dict:
    """常规推广（全店推广 / 单品计划）的渠道拆分 + SKU 明细。

    数据源（都是本地缓存，只读）：
      - ``db_regular.json``  数据看板常规渠道的分日汇总 + 今日实时
      - ``orders/``          订单明细里的 regular 段（SKU 级，全店/单品）
    """
    keys = _keys_of(account)
    labels = {a["key"]: (a.get("label") or a["key"]) for a in settings.ad_accounts()}
    today_iso = _today().isoformat()
    is_today = (start == end == today_iso)

    reg = activity.load_db_regular(keys, start, end)
    reg_orders = (activity.load_regular_orders(keys, start, end)
                  if not is_today else {"accounts": {}, "coverage": {}})

    # ---- 渠道拆分（计划类型）
    plan_days: dict = {pt: {} for pt in _REG_TYPES}
    rt_plans: dict = {pt: {k: 0.0 for k in _REG_SUM_KEYS} for pt in _REG_TYPES}
    rt_rows: list = []
    rt_ready = False
    rt_at = ""
    sum_at = ""
    for ak in keys:
        adoc = reg.get(ak) or {}
        fa = str(adoc.get("updatedAt") or "")
        if fa > sum_at:
            sum_at = fa
        for pt in _REG_TYPES:
            for day, row in ((adoc.get("plans") or {}).get(pt) or {}).items():
                cur = plan_days[pt].setdefault(day, {k: 0.0 for k in _REG_SUM_KEYS})
                for k in _REG_SUM_KEYS:
                    cur[k] += _f((row or {}).get(k))
                cur["fiGmv"] += _f((row or {}).get("fiOrderGmv"))
        rt = adoc.get("realtime") or {}
        if str(rt.get("date") or "") == today_iso:
            rt_ready = True
            fa = str(rt.get("fetchedAt") or "")
            if fa > rt_at:
                rt_at = fa
            for pt in _REG_TYPES:
                rp = (rt.get("plans") or {}).get(pt) or {}
                for k in _REG_SUM_KEYS:
                    rt_plans[pt][k] += _f(rp.get(k))
                rt_plans[pt]["fiGmv"] += _f(rp.get("fiOrderGmv"))
            for rr in rt.get("rows") or []:
                rt_rows.append((ak, str(rr.get("planType") or ""), rr))

    if is_today:
        total_by_pt = {pt: dict(rt_plans[pt]) for pt in _REG_TYPES}
    else:
        total_by_pt = {pt: _reg_metrics(plan_days[pt].values()) for pt in _REG_TYPES}
    total = _reg_metrics(total_by_pt.values())

    channels = []
    for pt in _REG_TYPES:
        m = total_by_pt[pt]
        channels.append({"pt": pt, "label": _REG_LABELS.get(pt, pt), **m,
                         **_reg_ratios(m), "hasData": bool(m.get("clicks") or m.get("orderCnt"))})
    channels.append({"pt": "all", "label": "合计", **total, **_reg_ratios(total),
                     "hasData": bool(total.get("clicks") or total.get("orderCnt"))})

    # ---- SKU 明细
    sku_names: dict = {}
    sku_imgs: dict = {}
    try:
        from . import activity_ui
        meta = activity_ui._act_sku_meta(keys)
        sku_names = meta.get("names") or {}
        sku_imgs = meta.get("imgs") or {}
    except Exception:  # noqa: BLE001
        pass

    sku_items: list = []
    if is_today:
        for ak, pt, rr in rt_rows:
            sid = str(rr.get("skuId") or "").strip()
            if not sid:
                continue
            sku_items.append({
                "account": ak, "accountLabel": labels.get(ak, ak),
                "skuId": sid, "pt": pt, "ptLabel": _REG_LABELS.get(pt, pt),
                "name": str(rr.get("skuName") or sku_names.get(sid) or sid),
                # 短名与桌面端 report2._short_name 一致（桌面端商品单元格：
                # 缩略图 + 精简短名称），别用整截长名
                "shortName": _reg_short_name(rr.get("skuName") or sku_names.get(sid) or sid),
                "img": sku_imgs.get(sid) or "",
                "orders": int(_f(rr.get("orderCnt"))),
                "qty": None,
                "gmv": _r2(rr.get("orderGmv")),
                "fee": None, "feeNA": True,
            })
    else:
        for ak in keys:
            adoc = (reg_orders.get("accounts") or {}).get(ak) or {}
            for pt in _REG_TYPES:
                for sid, info in (adoc.get(pt) or {}).items():
                    orders = int(_f(info.get("orders")))
                    if orders <= 0:
                        continue
                    sku_items.append({
                        "account": ak, "accountLabel": labels.get(ak, ak),
                        "skuId": str(sid), "pt": pt, "ptLabel": _REG_LABELS.get(pt, pt),
                        "name": info.get("name") or sku_names.get(str(sid)) or str(sid),
                        "shortName": _reg_short_name(info.get("name")
                                                    or sku_names.get(str(sid)) or str(sid)),
                        "img": sku_imgs.get(str(sid)) or "",
                        "orders": orders,
                        "qty": int(_f(info.get("qty"))),
                        "gmv": _r2(info.get("gmv")),
                        "fee": _r2(info.get("fee")),
                        "feeNA": False,
                    })
    sku_items.sort(key=lambda e: (-(e.get("gmv") or 0), -(e.get("orders") or 0), e.get("name") or ""))

    return {
        "ok": True,
        "range": {"start": start, "end": end},
        "isToday": is_today,
        "accounts": [{"key": k, "label": labels.get(k, k)} for k in keys],
        "updatedAt": sum_at,
        "rtFetchedAt": rt_at,
        "rtReady": rt_ready,
        "coverage": reg_orders.get("coverage") or {},
        "channels": channels,
        "total": {**total, **_reg_ratios(total)},
        "skus": sku_items[:limit],
        "skuTotal": len(sku_items),
    }


# ================================================================ 团长活动 · SKU 级
_DB_SUM_KEYS = ("clicks", "uv", "orderCnt", "orderGmv", "preCommAmount",
                "fiOrderCnt", "fiOrderGmv", "payCommAmount")


def _sum_db_days(days: dict) -> dict:
    out = {k: 0.0 for k in _DB_SUM_KEYS}
    n = 0
    for row in (days or {}).values():
        if not isinstance(row, dict):
            continue
        n += 1
        for k in _DB_SUM_KEYS:
            out[k] += _f(row.get(k))
    out["_n"] = n
    return out


def _rec_covers(r: dict, day: str) -> bool:
    s0 = str(r.get("startDate") or r.get("actStart") or "")
    e0 = str(r.get("endDate") or r.get("actEnd") or "")
    if not (s0 or e0):
        return False
    return (not s0 or s0 <= day) and (not e0 or e0 >= day)


def _rec_covers_day(rec: dict, day: str) -> bool:
    """报名是否在这一天生效。

    与桌面端 ``activity_ui._rec_covers_day`` 同口径：只看报名记录自己的
    startDate/endDate（官方活动这两个字段是空的，桌面端也不进「推广团长」列）。
    """
    s0 = str(rec.get("startDate") or "")
    e0 = str(rec.get("endDate") or "")
    if not (s0 or e0):
        return False
    return (not s0 or s0 <= day) and (not e0 or e0 >= day)


def _rec_rank(rec: dict) -> tuple:
    """同一天多个团长覆盖一个 SKU 时谁生效。

    与桌面端 ``activity_ui._rec_rank`` 完全一致：佣金 + 服务费最高者生效
    （商品被切给该团长）；费率相同取报名操作时间最新的。
    """
    comm = _f(rec.get("commission"))
    sf = _f(rec.get("serviceFee"))
    return (comm + sf, comm, sf, str(rec.get("optTime") or ""), str(rec.get("startDate") or ""))


def _days_between(start: str, end: str) -> list[str]:
    try:
        d0 = dt.date.fromisoformat(start)
        d1 = dt.date.fromisoformat(end)
    except ValueError:
        return []
    if d1 < d0:
        return []
    return [(d0 + dt.timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]


def _activity_skus(keys: list[str], start: str, end: str, limit: int
                   ) -> tuple[list[dict], str]:
    """返回 (SKU 列表, 实时数据抓取时间)。

    抓取时间要给页面显示「数据是什么时候刷的」，否则用户不知道看到的
    今日实时是几分钟前的还是早上的。
    """
    """SKU 维度的团长活动效果：出单量、成交额、团长、佣金、服务费、生效期。

    数据源（都是本地缓存，只读）：
      - ``db_sku.json``  数据看板 SKU 级逐日：下单/成交/点击/佣金（权威口径）
      - ``orders/``      订单明细（活动 × SKU）：活动维度的订单与费用（T+1 落）
      - ``signups.json`` 报名记录：哪个 SKU 报了哪个团长、佣金率、服务费、生效期

    一个 SKU 可能同时被多个团长报名（甚至同一天被不同团长切过去），
    所以「团长」是**列表**不是单值 —— 单值会误导。
    """
    since = (dt.date.fromisoformat(start) - dt.timedelta(days=120)).isoformat()
    signups = activity.load_signups(keys, since=since)
    acts_doc = activity.load_activities(keys)
    items = acts_doc.get("items") or {}
    unions = acts_doc.get("unions") or {}
    db_doc = activity.load_db_sku(keys, start, end)
    db_days = db_doc.get("days") or {}
    db_rt = db_doc.get("realtime") or {}
    ord_doc = activity.load_orders(keys, start, end)

    # 订单明细：SKU → 活动维度的订单/GMV/费用
    ord_sku: dict = {}
    for d in (ord_doc.get("days") or []):
        ak = str(d.get("account") or "")
        for aid, act in (d.get("acts") or {}).items():
            for sid, sk in ((act or {}).get("skus") or {}).items():
                e = ord_sku.setdefault((ak, str(sid)), {"orders": 0.0, "gmv": 0.0,
                                                        "fee": 0.0, "name": "",
                                                        "acts": {}})
                e["orders"] += _f((sk or {}).get("orders"))
                e["gmv"] += _f((sk or {}).get("gmv"))
                e["fee"] += (_f((sk or {}).get("cosFee")) + _f((sk or {}).get("cpFee"))
                             + _f((sk or {}).get("platformFee")))
                nm = str((sk or {}).get("name") or "").strip()
                if nm and not e["name"]:
                    e["name"] = nm
                a = e["acts"].setdefault(str(aid), {"name": (act or {}).get("actName") or "",
                                                    "orders": 0.0, "gmv": 0.0, "fee": 0.0})
                a["orders"] += _f((sk or {}).get("orders"))
                a["gmv"] += _f((sk or {}).get("gmv"))
                a["fee"] += (_f((sk or {}).get("cosFee")) + _f((sk or {}).get("cpFee"))
                             + _f((sk or {}).get("platformFee")))

    # 报名：SKU → 团长/活动/佣金/服务费/生效期
    sku_signups: dict = {}
    names: dict = {}
    for r in signups:
        sid = str(r.get("skuId") or "")
        if not sid:
            continue
        opt_day = str(r.get("optTime") or "")[:10]
        # 报名生效期与所选区间**相交**就算数。
        # 不能只判 start/end 两天 —— 活动期整个落在区间内、但报名发生在区间之前的
        # 记录会被漏掉（活动期内它在跑，只是报名早）。
        s0 = str(r.get("startDate") or r.get("actStart") or "")
        e0 = str(r.get("endDate") or r.get("actEnd") or "")
        overlaps = (not s0 or s0 <= end) and ((e0 or "9999-12-31") >= start)
        in_range = opt_day >= start and opt_day <= end
        if not (in_range or overlaps):
            continue
        ak = str(r.get("account") or "")
        uid = str(r.get("cpUnionId") or "")
        uname = (r.get("cpUnionName") or (unions.get(uid) or {}).get("name") or uid or "")
        aid = str(r.get("activityId") or "")
        info = items.get(aid) or {}
        rec = {
            "key": str(r.get("key") or ""),
            "account": ak,
            "accountLabel": r.get("accountLabel") or "",
            "cpUnionId": uid,
            "cpUnionName": uname,
            "activityId": aid,
            "activityName": str(r.get("activityName") or info.get("title") or ""),
            "commission": r.get("commission"),
            "serviceFee": r.get("serviceFee"),
            "startDate": str(r.get("startDate") or r.get("actStart") or ""),
            "endDate": str(r.get("endDate") or r.get("actEnd") or ""),
            "optTime": str(r.get("optTime") or ""),
            "official": bool(r.get("official")),
            "active": bool(info.get("active")),
        }
        sku_signups.setdefault((ak, sid), []).append(rec)

    # 商品名只能来自商品侧的数据（订单明细 / 数据看板 / 实时），
    # 报名记录里带的是**活动名**，拿来当商品名会显示成「年货节主推提报3」
    for (ak, sid), e in ord_sku.items():
        if e.get("name") and not names.get(sid):
            names[sid] = e["name"]

    # db_sku 逐日汇总
    db_sum: dict = {}
    for ak, skus_d in db_days.items():
        for sid, info in (skus_d or {}).items():
            s = _sum_db_days((info or {}).get("days") or {})
            if s["_n"]:
                db_sum[(ak, str(sid))] = s
                nm = str((info or {}).get("name") or "").strip()
                if nm and not names.get(str(sid)):
                    names[str(sid)] = nm

    # 看板 targetCompare 对未结算的昨天会返回全 0 行（次日约 09:40 才结算）；
    # 某账号昨天所有 SKU 的看板行全为 0 时视为未结算，别让全 0 挡住订单明细兜底。
    yday_iso = (_today() - dt.timedelta(days=1)).isoformat()
    db_unsettled: set = set()
    if start <= yday_iso <= end:
        for ak, skus_d in db_days.items():
            rows_y = [((info or {}).get("days") or {}).get(yday_iso)
                      for info in (skus_d or {}).values()]
            rows_y = [r for r in rows_y if isinstance(r, dict)]
            if rows_y and not any(_f(r.get(k)) for r in rows_y for k in _DB_SUM_KEYS):
                db_unsettled.add(ak)

    # 今日实时（数据看板 realtime）
    rt_map: dict = {}
    rt_fetched_at = ""
    for ak in keys:
        rt = db_rt.get(ak) or {}
        if str(rt.get("date") or "") != end:
            continue
        # 实时数据的抓取时间：页面上要标「数据是什么时候刷的」
        fa = str(rt.get("fetchedAt") or "")
        if fa and fa > rt_fetched_at:
            rt_fetched_at = fa
        for row in (rt.get("rows") or []):
            sid = str(row.get("skuId") or "")
            if not sid:
                continue
            rt_map[(ak, sid)] = row
            nm = str(row.get("skuName") or "").strip()
            if nm and not names.get(sid):
                names[sid] = nm

    # 汇总成 SKU 列表
    cands: dict = {}
    for key in set(list(sku_signups.keys()) + list(db_sum.keys())
                   + list(ord_sku.keys()) + list(rt_map.keys())):
        cands[key] = key

    out: list[dict] = []
    today_iso = _today().isoformat()
    is_today = (start == end == today_iso)
    # 商品缩略图（桌面端 _prod_cell 同样用这份）—— 列表里跟常规推广保持一致，
    # 有图有短名，手机上一眼能认出是哪个商品
    sku_imgs: dict = {}
    try:
        from . import activity_ui
        sku_imgs = (activity_ui._act_sku_meta(keys).get("imgs") or {})
    except Exception:  # noqa: BLE001
        pass
    for (ak, sid) in cands:
        recs = sku_signups.get((ak, sid)) or []
        dbm = db_sum.get((ak, sid))
        rt = rt_map.get((ak, sid))
        om = ord_sku.get((ak, sid))
        # 今日实时：只展示数据看板「实时 TOP 商品」里的 SKU。
        # 桌面端同理（activity_ui：is_today 时 rtrow 为空就 continue）——
        # 报着名但没进实时 TOP 的商品，两端口径要一致。
        if is_today and (ak, sid) not in rt_map:
            continue

        # 「今日」优先走实时：数据看板的逐日库里今天还没落，
        # 用 db 会把今天的数当成 0。
        pay_comm = None
        if rt is not None:
            src = "realtime"
            clicks = int(_f(rt.get("clicks")))
            order_cnt = int(_f(rt.get("orderCnt")))
            order_gmv = _r2(rt.get("orderGmv"))
            fi_order = int(_f(rt.get("fiOrderCnt")))
            fi_gmv = _r2(rt.get("fiOrderGmv"))
            # 实时不返回预估费用（要次日结算），桌面端这里也是留空显示「—」，
            # 写 0 会被读成「不花钱」，是误导。
            fee = None
            days_n = 1
        elif dbm and not ((not any(dbm.get(k) for k in _DB_SUM_KEYS) or ak in db_unsettled)
                          and om and (om["orders"] or om["gmv"])):
            src = "db"
            clicks = int(dbm["clicks"])
            order_cnt = int(dbm["orderCnt"])
            order_gmv = _r2(dbm["orderGmv"])
            fi_order = int(dbm["fiOrderCnt"])
            fi_gmv = _r2(dbm["fiOrderGmv"])
            fee = _r2(dbm["preCommAmount"])
            pay_comm = _r2(dbm["payCommAmount"])
            days_n = int(dbm["_n"])
        elif om and (om["orders"] or om["gmv"]):
            src = "ord"
            clicks = 0
            order_cnt = int(om["orders"])
            order_gmv = _r2(om["gmv"])
            fi_order = int(om["orders"])
            fi_gmv = _r2(om["gmv"])
            fee = _r2(om["fee"])
            days_n = 0
        else:
            src = "signup"
            clicks = order_cnt = fi_order = 0
            order_gmv = fi_gmv = fee = 0.0
            days_n = 0
        if not (order_cnt or fi_order or recs):
            continue

        # ── 当期生效的团长/活动：按天裁定（与桌面端 activity_ui 同口径）
        # 桌面端的做法（见 activity_ui.py「按所选日期逐天裁定生效团长」）：
        #   逐日看当天被哪些报名覆盖，其中佣金+服务费最高的那条当天生效；
        #   只有**真的抢到过某一天**的报名才会进「推广团长」列。
        # 所以被切走、已过期的团长不会出现在列表里 —— 移动端之前把所有
        # 「报名过」的记录都列出来，用户会误以为那个团长还在跑。
        win_by_rec: dict = {}
        win_order: list = []
        for day in _days_between(start, end):
            day_recs = [r for r in recs if _rec_covers_day(r, day)]
            if not day_recs:
                continue
            win = max(day_recs, key=_rec_rank)
            rk = str(win.get("key") or "|".join(str(win.get(x) or "") for x in
                     ("activityId", "cpUnionId", "skuId", "startDate", "endDate", "optTime")))
            w = win_by_rec.get(rk)
            if w is None:
                w = {"rec": win, "days": []}
                win_by_rec[rk] = w
                win_order.append(rk)
            w["days"].append(day)

        # 只有**当期真正生效过团长**的 SKU 才展示 —— 与桌面端一致
        # （桌面端 activity_ui：「所选日期不在任何团长活动报名生效区间内
        #   → 不展示该 SKU」）。今日实时里那些没报名/报名已过期的商品
        #   桌面端不列，移动端也不能列，否则两端口径对不上。
        if not win_order:
            continue

        leaders: list[dict] = []
        cap_names: list[str] = []
        act_meta: dict = {}
        eff_s: list[str] = []
        eff_e: list[str] = []
        sign_s: list[str] = []
        sign_e: list[str] = []
        for rk in win_order:
            w = win_by_rec[rk]
            r = w["rec"]
            days = sorted(w.get("days") or [])
            if not days:
                continue
            rs0, re0 = days[0], days[-1]
            eff_s.append(rs0)
            eff_e.append(re0)
            # 报名区间：报名记录自己的生效期，不被所选区间截断
            if r.get("startDate"):
                sign_s.append(str(r["startDate"]))
            if r.get("endDate"):
                sign_e.append(str(r["endDate"]))
            uid = str(r.get("cpUnionId") or "")
            uname = r.get("cpUnionName") or uid
            if uid and uname not in cap_names:
                cap_names.append(uname)
            aid = str(r.get("activityId") or "")
            if aid:
                am = act_meta.get(aid)
                if am is None:
                    act_meta[aid] = {
                        "activityId": aid,
                        "name": r.get("activityName") or aid,
                        "commission": r.get("commission"),
                        "serviceFee": r.get("serviceFee"),
                        "start": rs0, "end": re0,
                        "opt": r.get("optTime") or "",
                        "cpUnionName": uname,
                    }
                else:
                    if rs0 and (not am["start"] or rs0 < am["start"]):
                        am["start"] = rs0
                    if re0 and (not am["end"] or re0 > am["end"]):
                        am["end"] = re0
                    # 同一活动若被重新报过，取最新那次报名（桌面端同逻辑）
                    if (r.get("optTime") or "") > str(am.get("opt") or ""):
                        am["name"] = r.get("activityName") or am["name"]
                        am["commission"] = r.get("commission")
                        am["serviceFee"] = r.get("serviceFee")
                        am["opt"] = r.get("optTime") or ""
            leaders.append({
                "cpUnionId": uid,
                "cpUnionName": uname,
                "activityId": aid,
                "activityName": r.get("activityName") or "",
                "commission": r.get("commission"),
                "serviceFee": r.get("serviceFee"),
                "startDate": rs0,
                "endDate": re0,
                "optTime": r.get("optTime") or "",
                "official": bool(r.get("official")),
                "active": bool(r.get("active")),
                "days": len(days),
            })

        # 最后一天（也就是「现在」）生效的团长
        active_leader = ""
        last_days = _days_between(start, end)
        if last_days:
            day = last_days[-1]
            day_recs = [r for r in recs if _rec_covers_day(r, day)]
            if day_recs:
                win = max(day_recs, key=_rec_rank)
                active_leader = win.get("cpUnionName") or ""

        name = names.get(sid) or ""
        try:
            short = report2._short_name(name)
        except Exception:  # noqa: BLE001
            short = ""
        out.append({
            "account": ak,
            "skuId": sid,
            "name": name,
            "shortName": short or name[:12],
            "img": sku_imgs.get(str(sid)) or "",
            "src": src,
            "days": days_n,
            "clicks": clicks,
            "orderCnt": order_cnt,
            "orderGmv": order_gmv,
            "fiOrderCnt": fi_order,
            "fiGmv": fi_gmv,
            "fee": fee,
            "payComm": pay_comm,
            # ROI 与桌面端一致：下单订单金额 ÷ 预估费用
            # （桌面端 activity_ui：roi_html = order_gmv / fee，不是完成金额）
            # 没有费用（今日实时要次日结算）时给 None，界面显示「—」，
            # 不要给 0 —— 0 会被读成「白送」。
            "roi": round(order_gmv / fee, 2) if fee else None,
            # leaders：只有当期真正生效过的团长（列表用）
            "leaders": leaders,
            # signups：全部报名（明细抽屉用）——「报名过」≠「现在在跑」
            "signups": recs,
            "leaderCount": len(cap_names),
            "leaderNames": cap_names,
            "activeLeader": active_leader,
            "effectiveStart": min(eff_s) if eff_s else "",
            "effectiveEnd": max(eff_e) if eff_e else "",
            # 报名区间（报名记录自己的 startDate~endDate），列表上展示这个，
            # 否则选「今日实时」时所有 SKU 都显示同一天（今天），没有意义
            "signupStart": min(sign_s) if sign_s else "",
            "signupEnd": max(sign_e) if sign_e else "",
            "acts": list(((om or {}).get("acts") or {}).values()),
            # 生效活动（含费率），对齐桌面端「活动名 · 佣金% + 服务费%」
            "actMeta": sorted(act_meta.values(),
                              key=lambda a: str(a.get("opt") or ""), reverse=True),
        })

    # 排序：按下单订单量降序（与移动端默认大字口径一致），再按成交件数与下单金额
    out.sort(key=lambda x: (x["orderCnt"] or 0, x["fiOrderCnt"] or 0,
                            x["orderGmv"] or 0), reverse=True)
    return out[:limit], rt_fetched_at


# ================================================================ 利润（只读缓存）
def _profit_payload(account: str, start: str, end: str, limit: int,
                    scope: str = "all") -> dict:
    """月度利润：**只读本地缓存**，绝不触发抓取。

    没有缓存时返回 needRun=True，前端显式点「计算」才调 /api/profit/run
    （那一步会跑浏览器抓商智，必须让用户自己决定）。
    scope: "all"（默认，全部商品：商智全店成交 + 本账号有花费的 SKU）/
           "spend"（仅投放 SKU，旧口径）。两套行集都在同一份利润缓存里。
    """
    acc = account or "all"
    scope = profit.norm_scope(scope)
    cached = None
    try:
        cached = _profit_reader.load_cached(acc, start, end)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"读取利润缓存失败：{exc}"[:200]}
    if not cached:
        # 没有整段缓存时，看看能不能用相邻的月表拼出这一段（同样是只读，不抓取）。
        # 上月/上上月这种自然月区间常常就是这样才拿得到数。
        try:
            keys = _keys_of(acc) if acc != "all" else [a["key"] for a in settings.ad_accounts()]
            stitched = _profit_reader.use_stitched(start, end, keys)
        except Exception:  # noqa: BLE001
            stitched = None
        if stitched:
            cached = stitched
            cached["stitched"] = True
    if not cached:
        # 再退一步：找一段「已算好的」来顶。
        #   - 有缓存区间完整覆盖请求区间 → 取最贴的那段
        #   - 同起点的更短区间（本月至今，只算到 12/17）→ 取它，并标明只算到哪天
        # 返回值带 partial/actualRange，前端必须把实际区间显示出来。
        try:
            spans = _profit_reader._spans()
        except Exception:  # noqa: BLE001
            spans = []
        cover = [s for s in spans if s[0] <= start and s[1] >= end]
        pref = [s for s in spans if s[0] == start and s[1] <= end]
        pick = None
        if cover:
            # spans 是 ISO 字符串，字典序即日期序；取跨度最小的那段（最贴）
            pick = min(cover, key=lambda s: (dt.date.fromisoformat(s[1])
                                             - dt.date.fromisoformat(s[0])).days)
        elif pref:
            pick = max(pref, key=lambda s: s[1])
        if pick:
            try:
                got = _profit_reader.load_cached(acc, pick[0], pick[1])
            except Exception:  # noqa: BLE001
                got = None
            if got:
                cached = got
                cached["partial"] = True
                cached["actualStart"] = pick[0]
                cached["actualEnd"] = pick[1]
    if not cached:
        return {"ok": True, "needRun": True, "account": acc, "scope": scope,
                "range": {"start": start, "end": end},
                "rows": [], "totals": {}, "accounts": []}
    blk = (cached.get("byAccount") or {}).get(acc)
    if blk:
        rows = profit.block_rows(blk, scope)
        totals = profit.block_totals(blk, scope)
    else:
        # 老结构/单账号顶层兜底：没有 allRows 时退回 rows，不报错
        rows = profit.block_rows(cached, scope)
        totals = profit.block_totals(cached, scope)
    out_rows = []
    for r in rows:
        sid = r.get("skuId")
        # 有些 SKU 在利润表里没有商品名，直接显示空行很难看 —— 用 SKU 号兜底
        name = r.get("itemName") or ""
        if not name:
            name = f"SKU {sid}"
        out_rows.append({
            "skuId": sid,
            "itemName": name,
            "itemNameMissing": not r.get("itemName"),
            "category": r.get("category") or "",
            "qty": r.get("qty"),
            "szAmt": r.get("szAmt"),
            "frontPrice": r.get("frontPrice"),
            "supply": r.get("supply"),
            "arrival": r.get("arrival"),
            "grossPerOrder": r.get("grossPerOrder"),
            "gross": r.get("gross"),
            "cpsCost": r.get("cpsCost"),
            "jztCost": r.get("jztCost"),
            "net": r.get("net"),
            "netRate": r.get("netRate"),
            "accts": r.get("accts") or [],
        })
    return {
        "ok": True,
        "needRun": False,
        "cached": True,
        "stitched": bool(cached.get("stitched")),
        "pieces": cached.get("pieces") or [],
        "account": cached.get("account") or acc,
        "accountLabel": cached.get("accountLabel") or "",
        "accounts": cached.get("accounts") or [],
        "scope": scope,
        "range": {"start": cached.get("actualStart") or cached.get("start") or start,
                  "end": cached.get("actualEnd") or cached.get("end") or end},
        "wantRange": {"start": start, "end": end},
        "partial": bool(cached.get("partial")),
        "savedAt": cached.get("savedAt") or "",
        "costSource": cached.get("costSource") or "",
        "totals": {
            "skuCount": totals.get("skuCount") or len(rows),
            "qty": totals.get("qty"),
            "szAmt": totals.get("szAmt"),
            "arrival": totals.get("arrival"),
            "gross": totals.get("gross"),
            "cpsCost": totals.get("cpsCost"),
            "jztCost": totals.get("jztCost"),
            "net": totals.get("net"),
            "netRate": totals.get("netRate"),
            "noSupply": totals.get("noSupply"),
        },
        "rows": out_rows[:limit],
        "truncated": len(out_rows) > limit,
    }


# ================================================================ 概览（首页）
def _overview_payload(account: str, start: str, end: str, limit: int) -> dict:
    """首页一屏：广告 KPI + 环比 + 逐日走势 + 利润 / 价格 / 活动摘要 + 待处理预警。"""
    keys = _keys_of(account)
    cur = _ad_window(keys, start, end)
    ps, pe = _prev_range(start, end)
    prev = _ad_window(keys, ps, pe) if ps and pe else {}
    daily = _ad_daily(keys, start, end)

    delta = {}
    for fld in ("cost", "amt", "ord", "roi", "ctr", "cvr", "cpc", "aov"):
        delta[fld] = _pct(cur.get(fld, 0), prev.get(fld, 0)) if prev else None

    # 保本线：ROI 有保本线做参照才有意义
    try:
        cm = _sku_costs(keys, start, end)
        all_skus = _ad_skus(keys, start, end, 100000, cm)
        be, mg = _blended_breakeven(cm, all_skus)
        cur["breakeven"] = be
        cur["margin"] = mg
        cur["growLine"] = round(be * 1.25, 2) if be else 0.0
    except Exception:  # noqa: BLE001
        pass

    # 利润：同区间的本地缓存（走和利润页同一套命中逻辑，否则概览永远显示「—」）
    profit_block = {"available": False}
    try:
        pc = _profit_payload("all", start, end, 1000)
        # 本期没算过就退到「本月至今」——月度利润本来就是按月算的，
        # 近 7 天这种区间基本不可能单独算过一份
        if pc and pc.get("needRun"):
            ms = end[:8] + "01"
            pc2 = _profit_payload("all", ms, end, 1000)
            if pc2 and not pc2.get("needRun"):
                pc = pc2
        if pc and not pc.get("needRun"):
            t = pc.get("totals") or {}
            rows_all = pc.get("rows") or []
            loss_rows = [r for r in rows_all if _f(r.get("net")) < 0]
            profit_block = {
                "available": True,
                "scope": pc.get("scope") or "all",
                "net": t.get("net"), "netRate": t.get("netRate"),
                "gross": t.get("gross"), "jztCost": t.get("jztCost"),
                "cpsCost": t.get("cpsCost"), "skuCount": t.get("skuCount"),
                "savedAt": pc.get("savedAt") or "",
                "range": pc.get("range") or {},
                "partial": pc.get("partial"),
                "lossSkuCount": len(loss_rows),
                "lossNet": round(sum(_f(r.get("net")) for r in loss_rows), 2),
            }
    except Exception:  # noqa: BLE001
        profit_block = {"available": False}

    # 价格：涨跌家数 + 最大的两个降价/涨价
    price_block = {"available": False}
    try:
        pk = _keys_of(account)[0] if keys else settings.MAIN_ACCOUNT
        pspan = ds.day_span(start, end)
        if len(pspan) > 400:
            pspan = pspan[-400:]
        pdata = pricewatch.build(pk, pspan[0], pspan[-1])
        prows = pdata.get("rows") or []
        up = sum(1 for r in prows if _f(r.get("changeDodPct")) > 0.5)
        down = sum(1 for r in prows if _f(r.get("changeDodPct")) < -0.5)
        movers = sorted(prows, key=lambda r: _f(r.get("changeDodPct")))
        price_block = {
            "available": True,
            "skuCount": len(prows),
            "up": up, "down": down,
            "avgPrice": (pdata.get("totals") or {}).get("avgPrice"),
            "drops": [{"skuId": r.get("skuId"), "name": r.get("itemName") or "",
                       "priceLatest": r.get("priceLatest"),
                       "changeDodPct": r.get("changeDodPct")} for r in movers[:3]],
            "rises": [{"skuId": r.get("skuId"), "name": r.get("itemName") or "",
                       "priceLatest": r.get("priceLatest"),
                       "changeDodPct": r.get("changeDodPct")}
                      for r in reversed(movers[-3:])],
        }
    except Exception:  # noqa: BLE001
        price_block = {"available": False}

    # 活动：今日实时 + 即将结束
    activity_block = {"available": False}
    try:
        today_iso = _today().isoformat()
        pt = activity.load_perf(keys, today_iso, today_iso)
        for d in (pt.get("days") or []):
            s = d.get("summary") or {}
            activity_block = {"available": True, "day": today_iso,
                              "orders": int(_f(s.get("inOrderCnt"))),
                              "leaders": int(_f(s.get("inOrderCpUnionCnt"))),
                              "fetchedAt": d.get("fetchedAt") or ""}
            break
        acts_doc = activity.load_activities(keys)
        soon = [i for i in (acts_doc.get("items") or {}).values()
                if str(i.get("endTime") or "") and today_iso <= str(i.get("endTime")) <=
                (dt.date.fromisoformat(today_iso) + dt.timedelta(days=3)).isoformat()]
        activity_block["endingSoon"] = len(soon)
        activity_block["leaderTotal"] = len(acts_doc.get("unions") or {})
    except Exception:  # noqa: BLE001
        activity_block = {"available": False}

    # ---- 待处理预警（把「该看的地方」直接指出来，而不是让用户自己翻）
    alerts = []
    roi = cur.get("roi") or 0
    be = cur.get("breakeven") or 0
    if be:
        if roi < be:
            alerts.append({"level": "bad", "type": "roi",
                          "title": f"ROI {roi} 低于保本线 {be}",
                          "desc": "这一篮广告整体在花钱买亏，先停亏得多的品",
                          "tab": "ads"})
        elif cur.get("growLine") and roi >= cur.get("growLine"):
            alerts.append({"level": "info", "type": "roi",
                          "title": f"ROI {roi} 已过放量线 {cur.get('growLine')}",
                          "desc": "毛利为正，可以考虑加投", "tab": "ads"})
    if profit_block.get("available"):
        loss = profit_block.get("lossSkuCount") or 0
        if loss:
            alerts.append({"level": "bad", "type": "loss",
                          "title": f"{loss} 个 SKU 本期净利为负",
                          "desc": "去「利润」页点「只看亏损」，按亏损额从大到小处理",
                          "tab": "profit"})
    if price_block.get("available"):
        drops = [d for d in (price_block.get("drops") or [])
                 if _f(d.get("changeDodPct")) <= -3]
        if drops:
            alerts.append({"level": "warn", "type": "price",
                          "title": f"{len(drops)} 个 SKU 前台价跌超 3%",
                          "desc": drops[0]["name"][:18] + "…", "tab": "price"})
    if activity_block.get("available") and activity_block.get("endingSoon"):
        alerts.append({"level": "info", "type": "activity",
                      "title": f"{activity_block['endingSoon']} 个团长活动 3 天内到期",
                      "desc": "到期后报名失效，注意排期", "tab": "activity"})

    # 竞品销量：收品池最新快照轻量摘要（零爬虫、零阻塞）
    compete_block = _compete_summary_block(account)

    return {
        "ok": True,
        "range": {"start": start, "end": end, "days": len(ds.day_span(start, end))},
        "prevRange": {"start": ps, "end": pe},
        "account": account or "all",
        "accounts": _account_meta(),
        "ads": cur,
        "delta": delta,
        "daily": daily,
        "profit": profit_block,
        "price": price_block,
        "activity": activity_block,
        "compete": compete_block,
        "alerts": alerts,
    }


# ================================================================ 竞品销量精简接口
def _resolve_pool_account(pool_account: str | None, fallback_account: str | None = None) -> str:
    cfg = mc_compete.get_config()
    raw = str(pool_account or "").strip()
    if raw:
        return raw
    fb = str(fallback_account or "").strip()
    if fb and fb != "all":
        if mc_compete.list_snapshot_days(fb, cfg["areaId"]):
            return fb
    return str(cfg.get("defaultAccount") or "main")


def _compete_summary_block(account: str | None = None) -> dict:
    """概览首页卡片用的极轻量收品池摘要（只读最新快照，不扫 30 天商智明细）。"""
    try:
        cfg = mc_compete.get_config()
        area_id = int(cfg["areaId"])
        p_acc = _resolve_pool_account(None, account)
        snap = mc_compete.load_snapshot(p_acc, area_id)
        if not snap:
            avail = mc_compete.list_available_pools(area_id)
            if not avail:
                return {"available": False}
            p_acc = avail[0]["account"]
            snap = mc_compete.load_snapshot(p_acc, area_id)
        if not snap:
            return {"available": False}
        items = snap.get("items") or []
        pool_ids = {str(it.get("skuId") or "") for it in items if it.get("skuId")}
        own_ids: set[str] = set()
        for a in settings.ad_accounts():
            k = a["key"]
            if account and account != "all" and k != account:
                continue
            try:
                days = ds.days_for(k, "sz_product")[-30:]
            except Exception:  # noqa: BLE001
                days = []
            for d in days:
                doc = ds.load_day(k, d, "sz_product") or {}
                for r in doc.get("rows") or []:
                    if r.get("$summary"):
                        continue
                    if _f(r.get(indicators.SZ_QTY)) <= 0 or _f(r.get(indicators.SZ_AMT)) <= 0:
                        continue
                    sid = str(r.get("sku_id") or "").strip()
                    if sid and sid != "合计":
                        own_ids.add(sid)
        active = sum(1 for it in items if _f(it.get("sales7d")) > 0)
        sales7d = int(sum(_f(it.get("sales7d")) for it in items))
        opp_cnt = sum(1 for it in items if it.get("opportunity"))
        return {
            "available": True,
            "account": p_acc,
            "areaId": area_id,
            "total": len(items),
            "active": active,
            "sales7d": sales7d,
            "opportunity": opp_cnt,
            "ownInPool": len(own_ids & pool_ids),
            "day": snap.get("day") or "",
            "fetchedAt": snap.get("fetchedAt") or "",
            "shopName": snap.get("shopName") or "",
        }
    except Exception:  # noqa: BLE001
        return {"available": False}


def _multi_match_text(hay: str, query: str) -> bool:
    """多词匹配：「；」分隔 OR，「：」分隔 AND（与桌面端口径一致）。"""
    q = str(query or "").strip().lower()
    if not q:
        return True
    h = str(hay or "").lower()
    or_groups = [g.strip() for g in re.split(r"[；;]+", q) if g.strip()]
    if not or_groups:
        return True
    for grp in or_groups:
        and_parts = [p.strip() for p in re.split(r"[：:\s]+", grp) if p.strip()]
        if and_parts and all(tok in h for tok in and_parts):
            return True
    return False


def _slim_pool_item(r: dict) -> dict:
    return {
        "skuId": r.get("skuId") or "",
        "spuId": r.get("spuId") or "",
        "skuName": r.get("skuName") or "",
        "shortName": r.get("shortName") or "",
        "img": r.get("img") or "",
        "brand": r.get("brand") or "",
        "cate3": r.get("cate3") or "",
        "erp": r.get("erp") or "",
        "pPrice": r.get("pPrice"),
        "minPrice": r.get("minPrice"),
        "lowPrice30d": r.get("lowPrice30d"),
        "sales7d": int(_f(r.get("sales7d"))),
        "salesDelta": r.get("salesDelta"),
        "priceDelta": r.get("priceDelta"),
        "estGmv7d": _r2(r.get("estGmv7d")),
        "stock": int(_f(r.get("stock"))),
        "stockDays": r.get("stockDays"),
        "specG": r.get("specG"),
        "unitPrice500g": r.get("unitPrice500g"),
        "opportunity": bool(r.get("opportunity")),
        "appliedStatus": int(_f(r.get("appliedStatus"))),
        "appliedSupplier": r.get("appliedSupplier") or "",
        "appliedReason": r.get("appliedReason") or "",
        "isOwn": bool(r.get("isOwn")),
        "ownAccount": r.get("ownAccount") or "",
    }


def _slim_match_item(r: dict) -> dict:
    out = _slim_pool_item(r)
    out.update({
        "isOwnOther": bool(r.get("isOwnOther")),
        "isPinned": bool(r.get("isPinned")),
        "matchedTerms": list(r.get("matchedTerms") or [])[:4],
        "priceDiff": r.get("priceDiff"),
        "priceDiffPct": r.get("priceDiffPct"),
        "unitPriceDiffPct": r.get("unitPriceDiffPct"),
        "history": list(r.get("history") or [])[-14:],
    })
    return out


def _compete_overview_payload(account: str = "", pool_account: str = "",
                              day: str = "", area_id: int = 0) -> dict:
    p_acc = _resolve_pool_account(pool_account, account)
    view = mc_compete.load_pool_view(
        account=p_acc,
        day=day or None,
        area_id=area_id or None,
    )
    own_raw = view.get("ownSkus") or []
    if account and account != "all":
        own_filtered = [x for x in own_raw if x.get("accountKey") == account]
    else:
        own_filtered = own_raw
    own_slim = [
        {
            "skuId": x.get("skuId") or "",
            "shortName": x.get("shortName") or "",
            "skuName": x.get("skuName") or "",
            "img": x.get("img") or "",
            "accountKey": x.get("accountKey") or "",
            "accountLabel": x.get("accountLabel") or "",
            "ownQty7d": int(_f(x.get("ownQty7d"))),
            "ownAmt7d": _r2(x.get("ownAmt7d")),
            "ownPrice": x.get("ownPrice"),
            "inPool": bool(x.get("inPool")),
            "poolSales7d": x.get("poolSales7d"),
            "poolPrice": x.get("poolPrice"),
            "poolCate3": x.get("poolCate3") or "",
            "specG": x.get("specG"),
            "unitPrice500g": x.get("unitPrice500g"),
            "pinnedCount": int(_f(x.get("pinnedCount"))),
            "hasCustomKw": bool(x.get("hasCustomKw")),
        }
        for x in own_filtered
    ]
    return {
        "ok": True,
        "meta": {
            "account": view.get("account") or p_acc,
            "accountLabel": view.get("accountLabel") or "",
            "areaId": view.get("areaId"),
            "activityId": view.get("activityId"),
            "activityTitle": view.get("activityTitle") or "",
            "shopName": view.get("shopName") or "",
            "day": view.get("day") or "",
            "prevDay": view.get("prevDay") or "",
            "days": view.get("days") or [],
            "fetchedAt": view.get("fetchedAt") or "",
            "accountOptions": view.get("accountOptions") or [],
        },
        "summary": view.get("summary") or {},
        "categories": (view.get("categories") or [])[:15],
        "ownSkus": own_slim,
        "job": view.get("job") or {},
    }


def _compete_match_payload(own_sku: str, pool_account: str = "", day: str = "",
                           area_id: int = 0, keywords: str | None = None,
                           scope: str = "smart", same_spec: bool = False,
                           only_sales: bool = False, only_opp: bool = False,
                           include_own_other: bool = False, limit: int = 80) -> dict:
    p_acc = _resolve_pool_account(pool_account)
    kw_list = None
    if keywords is not None:
        kw_list = [x.strip() for x in re.split(r"[,，；;]+", keywords) if x.strip()]
    res = mc_compete.match_competitors(
        str(own_sku).strip(),
        account=p_acc,
        day=day or None,
        area_id=area_id or None,
        keywords=kw_list,
        scope=scope or "smart",
        include_own_other=include_own_other,
        same_spec=same_spec,
        only_sales=only_sales,
        only_opp=only_opp,
    )
    if not res.get("ok"):
        return res
    items_all = res.get("items") or []
    lim = _clamp(limit)
    # 手机端 SVG 条形图：最多前 8 竞品 + 本店 SKU（若本店不在前 8 内仍保留）
    raw_bars = res.get("topBar") or []
    self_bar = [b for b in raw_bars if b.get("isSelf")]
    other_bars = [b for b in raw_bars if not b.get("isSelf")][:8]
    top_bar = sorted(other_bars + self_bar, key=lambda x: (-_f(x.get("sales7d")), 0 if x.get("isSelf") else 1))
    # 手机端 SVG 散点图：保留本店 + 前 59 竞品点，避免密集重叠
    raw_scat = res.get("scatter") or []
    self_sc = [s for s in raw_scat if s.get("isSelf")]
    other_sc = [s for s in raw_scat if not s.get("isSelf")][:59]
    scatter = self_sc + other_sc
    return {
        "ok": True,
        "own": res.get("own") or {},
        "poolMeta": res.get("poolMeta") or {},
        "matching": res.get("matching") or {},
        "kpi": res.get("kpi") or {},
        "topBar": top_bar,
        "scatter": scatter,
        "totalItems": len(items_all),
        "items": [_slim_match_item(r) for r in items_all[:lim]],
    }


def _compete_pool_payload(pool_account: str = "", day: str = "", area_id: int = 0,
                          q: str = "", cate3: str = "", flt: str = "all",
                          sort: str = "sales7d", offset: int = 0, limit: int = 50) -> dict:
    p_acc = _resolve_pool_account(pool_account)
    view = mc_compete.load_pool_view(
        account=p_acc,
        day=day or None,
        area_id=area_id or None,
    )
    items = view.get("items") or []
    f_norm = (flt or "all").strip().lower()
    c_norm = (cate3 or "").strip()
    out = []
    for r in items:
        if c_norm and (r.get("cate3") or "未分类") != c_norm:
            continue
        s7 = _f(r.get("sales7d"))
        if f_norm == "sales" and s7 <= 0:
            continue
        if f_norm == "hot" and s7 < 100:
            continue
        if f_norm == "opp" and not r.get("opportunity"):
            continue
        if f_norm == "own" and not r.get("isOwn"):
            continue
        if f_norm == "comp" and r.get("isOwn"):
            continue
        if q:
            hay = " ".join(str(r.get(k) or "") for k in (
                "skuId", "spuId", "skuName", "shortName", "brand", "cate3", "erp", "appliedSupplier"
            ))
            if not _multi_match_text(hay, q):
                continue
        out.append(r)

    s_norm = (sort or "sales7d").strip().lower()
    if s_norm == "estgmv7d":
        out.sort(key=lambda x: (-_f(x.get("estGmv7d")), -_f(x.get("sales7d"))))
    elif s_norm == "price_asc":
        out.sort(key=lambda x: (_f(x.get("pPrice"), 1e9), -_f(x.get("sales7d"))))
    elif s_norm == "price_desc":
        out.sort(key=lambda x: (-_f(x.get("pPrice"), -1), -_f(x.get("sales7d"))))
    elif s_norm == "unit_asc":
        out.sort(key=lambda x: (1 if x.get("unitPrice500g") is None else 0,
                                _f(x.get("unitPrice500g"), 1e9), -_f(x.get("sales7d"))))
    elif s_norm == "stock":
        out.sort(key=lambda x: (-_f(x.get("stock")), -_f(x.get("sales7d"))))
    else:
        out.sort(key=lambda x: (-_f(x.get("sales7d")), -_f(x.get("estGmv7d"))))

    total = len(out)
    off = max(0, int(offset or 0))
    lim = max(1, min(int(limit or 50), 100))
    page_rows = [_slim_pool_item(r) for r in out[off:off + lim]]
    return {
        "ok": True,
        "meta": {
            "account": view.get("account") or p_acc,
            "accountLabel": view.get("accountLabel") or "",
            "areaId": view.get("areaId"),
            "day": view.get("day") or "",
            "prevDay": view.get("prevDay") or "",
        },
        "total": total,
        "offset": off,
        "limit": lim,
        "hasMore": (off + lim) < total,
        "rows": page_rows,
    }


# ================================================================ 路由
def _pop_orders_payload(start: str, end: str, account: str = "all", keyword: str = "",
                        status: str = "", offset: int = 0, limit: int = 30) -> dict:
    """移动订单列表只返回查看所需字段，收件人信息不进入响应。"""
    try:
        first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    except (TypeError, ValueError):
        return {"ok": False, "error": "日期格式应为 YYYY-MM-DD"}
    count = (last - first).days + 1
    if count < 1 or count > 200:
        return {"ok": False, "error": "请选择有效区间，最长 200 天"}
    start, end = first.isoformat(), last.isoformat()
    accounts = [{"key": a["key"], "label": a.get("label") or a["key"]}
                for a in settings.order_accounts()]
    keys = {a["key"] for a in accounts}
    if account and account != "all" and account not in keys:
        return {"ok": False, "error": "未找到 POP 订单账号"}
    selected = [a for a in accounts if not account or account == "all" or a["key"] == account]
    if not selected:
        return {"ok": True, "accounts": accounts, "rows": [], "statuses": [],
                "totals": {"orders": 0, "items": 0, "amount": 0},
                "missingDays": [], "missingAccounts": [], "hasMore": False, "total": 0}
    days = [(first + dt.timedelta(days=i)).isoformat() for i in range(count)]
    # 直接读取按天缓存，移动查询无需加载收件人明文缓存或商品汇总。
    q = (keyword or "").strip().casefold()
    rows = []
    seen = set()
    missing_accounts = []
    missing_days = set()
    for acc in selected:
        missing = []
        for day in days:
            payload = ds.load_day(acc["key"], day, pop_orders.KIND)
            if payload is None:
                missing.append(day)
                continue
            for row in payload.get("rows") or []:
                oid = str(row.get("orderId") or "")
                if oid in seen:
                    continue
                seen.add(oid)
                created = row.get("orderTime") or ""
                if not (start + " 00:00:00" <= created <= end + " 23:59:59"):
                    continue
                items = [{"skuId": str(it.get("skuId") or ""), "name": it.get("name") or "",
                          "num": _int_order_qty(it.get("num"))} for it in (row.get("items") or [])]
                safe = {"orderId": oid, "orderTime": created, "status": row.get("status") or "",
                        "amount": _f(row.get("amount")), "skuTotalNum": _int_order_qty(row.get("skuTotalNum")),
                        "accountKey": acc["key"], "accountLabel": acc["label"], "items": items}
                # 搜索范围与展示字段一致。
                hay = " ".join(str(safe[k]) for k in ("orderId", "status", "accountLabel"))
                hay += " " + " ".join(it["name"] + " " + it["skuId"] for it in items)
                if not q or q in hay.casefold():
                    rows.append(safe)
        if missing:
            missing_days.update(missing)
            missing_accounts.append({"key": acc["key"], "label": acc["label"], "days": len(missing)})
    rows.sort(key=lambda r: (r["orderTime"], r["orderId"]), reverse=True)
    statuses = {}
    for row in rows:
        name = row.get("status") or "其他"
        statuses[name] = statuses.get(name, 0) + 1
    if status:
        rows = [r for r in rows if (r.get("status") or "其他") == status]
    total = len(rows)
    offset, limit = max(0, offset), max(1, min(limit, 100))
    return {"ok": True, "accounts": accounts, "rows": rows[offset:offset + limit],
            "statuses": [{"status": k, "orders": v} for k, v in
                         sorted(statuses.items(), key=lambda x: (-x[1], x[0]))],
            "totals": {"orders": total, "items": sum(_int_order_qty(r.get("skuTotalNum")) for r in rows),
                       "amount": round(sum(_f(r.get("amount")) for r in rows), 2)},
            "missingDays": sorted(missing_days), "missingAccounts": missing_accounts,
            "total": total, "hasMore": offset + limit < total}


def _int_order_qty(value) -> int:
    try:
        return int(value or 0)
    except (ValueError, TypeError):
        return 0


def register(app) -> None:
    """把移动端接口挂到 FastAPI app 上。"""
    from fastapi import Query

    @app.get("/api/mobile/pop/orders")
    def mobile_pop_orders(start: str = "", end: str = "", account: str = "all",
                          keyword: str = "", status: str = "", offset: int = 0,
                          limit: int = 30):
        data = _pop_orders_payload(start, end, account, keyword, status, offset, limit)
        return JSONResponse(data, status_code=200 if data["ok"] else 400,
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/pop/status")
    def mobile_pop_status():
        job = pop_orders.status()
        return JSONResponse({"ok": True, "running": bool(job.get("running")),
                             "message": job.get("message") or "", "error": job.get("error")},
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/overview")
    def mobile_overview(account: str = "", days: int = 7, start: str = "",
                        end: str = "", limit: int = DEFAULT_LIMIT):
        s, e = _resolve_range(start, end, days)
        try:
            data = _overview_payload(account or "all", s, e, _clamp(limit))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]},
                                status_code=500)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/ads")
    def mobile_ads(account: str = "", days: int = 7, start: str = "", end: str = "",
                   limit: int = DEFAULT_LIMIT):
        s, e = _resolve_range(start, end, days)
        keys = _keys_of(account)
        if not keys:
            return JSONResponse({"ok": False, "error": "没有可用的账号"}, status_code=404)
        ps, pe = _prev_range(s, e)
        cur = _ad_window(keys, s, e)
        prev = _ad_window(keys, ps, pe) if ps and pe else {}
        delta = {f: (_pct(cur.get(f, 0), prev.get(f, 0)) if prev else None)
                 for f in ("cost", "amt", "ord", "roi", "ctr", "cvr", "cpc", "aov")}
        # 保本线：这一篮广告投入的「不亏钱」ROI 门槛
        costs_map = _sku_costs(keys, s, e)
        all_skus = _ad_skus(keys, s, e, 100000, costs_map)
        be, mg = _blended_breakeven(costs_map, all_skus)
        skus = all_skus[:_clamp(limit)]
        cur["breakeven"] = be
        cur["margin"] = mg
        cur["growLine"] = round(be * 1.25, 2) if be else 0.0
        # 只看 SKU 数（用于覆盖率）
        cur["costSkuCount"] = len(costs_map)
        return JSONResponse({
            "ok": True,
            "range": {"start": s, "end": e},
            "prevRange": {"start": ps, "end": pe},
            "account": account or "all",
            "accounts": _account_meta(),
            "totals": cur,
            "delta": delta,
            "daily": _ad_daily(keys, s, e),
            "plans": _ad_plans(keys, s, e, _clamp(limit)),
            "skus": skus,
        }, headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/profit")
    def mobile_profit(account: str = "all", start: str = "", end: str = "",
                      days: int = 30, limit: int = DEFAULT_LIMIT, scope: str = "all"):
        s, e = _resolve_range(start, end, days, default_days=30)
        return JSONResponse(_profit_payload(account or "all", s, e, _clamp(limit), scope=scope),
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/price")
    def mobile_price(account: str = "", start: str = "", end: str = "",
                     days: int = 30, limit: int = DEFAULT_LIMIT):
        s, e = _resolve_range(start, end, days, default_days=30)
        data = _price_payload(account, s, e, _clamp(limit))
        if not data.get("ok"):
            return JSONResponse(data, status_code=400)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/price/history")
    def mobile_price_history(account: str = "", skuId: str = "", days: int = 30):
        """单个 SKU 最近 N 天前台价（价格详情抽屉按需拉）。"""
        if not skuId:
            return JSONResponse({"ok": False, "error": "缺少 skuId"}, status_code=400)
        data = _price_history(account, skuId, days)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/activity")
    def mobile_activity(account: str = "", start: str = "", end: str = "",
                        days: int = 7, limit: int = DEFAULT_LIMIT):
        s, e = _resolve_range(start, end, days)
        data = _activity_payload(account or "all", s, e, _clamp(limit))
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/regular")
    def mobile_regular(account: str = "", start: str = "", end: str = "",
                       days: int = 7, limit: int = DEFAULT_LIMIT):
        """常规推广（全店推广 + 单品计划）：与桌面端「常规推广」页签同源同口径。"""
        s, e = _resolve_range(start, end, days)
        data = _regular_payload(account or "all", s, e, _clamp(limit))
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/compete/overview")
    def mobile_compete_overview(account: str = "", pool_account: str = "",
                                day: str = "", area_id: int = 0):
        data = _compete_overview_payload(
            account=account or "",
            pool_account=pool_account or "",
            day=day or "",
            area_id=area_id or 0,
        )
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/compete/match")
    def mobile_compete_match(own_sku: str = "", pool_account: str = "", day: str = "",
                             area_id: int = 0, keywords: str | None = None,
                             scope: str = "smart", same_spec: int = 0,
                             only_sales: int = 0, only_opp: int = 0,
                             include_own_other: int = 0, limit: int = 80):
        if not own_sku.strip():
            return JSONResponse({"ok": False, "error": "缺少 own_sku"}, status_code=400)
        data = _compete_match_payload(
            own_sku.strip(),
            pool_account=pool_account or "",
            day=day or "",
            area_id=area_id or 0,
            keywords=keywords,
            scope=scope or "smart",
            same_spec=bool(same_spec),
            only_sales=bool(only_sales),
            only_opp=bool(only_opp),
            include_own_other=bool(include_own_other),
            limit=limit,
        )
        if not data.get("ok"):
            return JSONResponse(data, status_code=404)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/compete/pool")
    def mobile_compete_pool(pool_account: str = "", day: str = "", area_id: int = 0,
                            q: str = "", cate3: str = "", filter: str = "all",
                            sort: str = "sales7d", offset: int = 0, limit: int = 50):
        data = _compete_pool_payload(
            pool_account=pool_account or "",
            day=day or "",
            area_id=area_id or 0,
            q=q or "",
            cate3=cate3 or "",
            flt=filter or "all",
            sort=sort or "sales7d",
            offset=offset,
            limit=limit,
        )
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/mobile/meta")
    def mobile_meta():
        """账号列表 + 可选区间 + 数据新鲜度 + 已有的利润缓存区间（前端启动时拉一次）。"""
        days = sorted({d for a in settings.ad_accounts()
                       for d in ds.days_for(a["key"], "jzt_campaign")})
        newest = days[-1] if days else ""
        # 每个账号的入库情况：切换账号时告诉用户「这个店有没有数据、数据到哪天」，
        # 光列店名没有参考价值
        accounts = []
        for a in settings.ad_accounts():
            k = a["key"]
            own = ds.days_for(k, "jzt_campaign")
            accounts.append({"key": k, "label": a.get("label") or k,
                             "accountId": a.get("account_id"),
                             "days": len(own), "latest": own[-1] if own else ""})
        # 本地已有的利润表区间：利润页命中不了缓存时，给用户几个能直接点的旧区间
        spans = []
        try:
            spans = _profit_reader._spans()
        except Exception:  # noqa: BLE001
            spans = []
        return JSONResponse({
            "ok": True,
            "accounts": accounts,
            "newest": newest,
            "days": days[-60:],
            "profitSpans": [list(s) for s in spans[-24:]],
            "serverTime": settings.now_iso(),
        }, headers={"Cache-Control": "no-store"})


def _clamp(limit: int) -> int:
    try:
        n = int(limit)
    except (TypeError, ValueError):
        n = DEFAULT_LIMIT
    return max(1, min(n, MAX_LIMIT))
