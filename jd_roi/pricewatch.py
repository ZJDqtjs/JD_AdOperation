# -*- coding: utf-8 -*-
"""SKU 前台价（商智成交件单价）按天走势。

口径：前台件单价 = 商智「商品明细」成交金额 ÷ 成交件数
      （indicators.SZ_AMT / SZ_QTY，消费者实付，与月度利润页 frontPrice 同一口径）。

数据只读本地按天入库的 sz_product（data/daily/<账号>/<日期>/sz_product.json.gz），
本模块不发任何请求。缺文件的天、文件在但 0 行的天（商智抓早了）都会在返回里点名，
页面据此提示，避免把「没数据」误读成「没成交」。

为什么不用商品页标价：商智不提供标价字段；成交额 ÷ 件数已经含了优惠券/满减后的
真实成交价，能反映前台价变化。代价是「有成交才有价」——某天 0 件就是那天没有价，
曲线在那天断开（前端画成缺口，不做插值）。
"""
from __future__ import annotations

import json
from datetime import date as _date, timedelta as _timedelta
from pathlib import Path

from . import dailystore as ds, settings
from .indicators import SZ_AMT, SZ_ORDN, SZ_QTY, SZ_UV


def _f(v) -> float:
    try:
        if v is None or v == "":
            return 0.0
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _price(amt: float, qty: float):
    """成交金额 ÷ 成交件数；件数为 0（或金额为 0）时没有价，返回 None。"""
    if qty <= 0 or amt <= 0:
        return None
    return round(amt / qty, 2)


def _pct(cur, base):
    if not base or cur is None:
        return None
    return round((cur - base) / base * 100, 2)


def _keys(account: str) -> list:
    """account='all' 表示全部账号（按 SKU 相加）；否则就是单个账号 key。"""
    if str(account).lower() == "all":
        return [a["key"] for a in settings.ACCOUNTS]
    return [str(account)]


def _label(account: str) -> str:
    if str(account).lower() == "all":
        return "全部账号（总览）"
    return settings.get_account(account).get("label") or account


def build(account: str, start: str, end: str) -> dict:
    """区间内每个 SKU 的逐日前台价 + 区间汇总。

    account 传 "all" 时按 SKU 合并全部账号：成交金额/件数相加，价格仍是 Σ金额÷Σ件数。
    """
    start, end = ds.norm_day(start), ds.norm_day(end)
    days = ds.day_span(start, end)
    keys = _keys(account)

    missing: list = []       # 这天没文件（从未抓过）
    empty: list = []         # 文件在但 0 行（抓早了 / 接口成功但空）
    data_days: list = []     # 真正有商品明细的天
    per: dict = {}
    # 今天还没结算：区间包含今天时，用「实时」快照（sz_product_rt）顶上，
    # 这样表格里能直接看到今天到现在为止的前台价；拿不到就当「今天还没数据」，
    # 不算「缺天」（那会让人以为漏抓）。
    today = ds.today().isoformat()
    realtime_day = ""

    def _merge(rows, day, is_rt=False):
        for r in rows:
            if r.get("$summary"):
                continue
            sid = str(r.get("sku_id") or "").strip()
            if not sid or sid == "合计":
                continue
            e = per.get(sid)
            if e is None:
                e = {"skuId": sid, "itemName": "", "img": "", "url": "", "byDay": {}}
                per[sid] = e
            if r.get("name"):
                e["itemName"] = r.get("name")
            if not e["img"] and r.get("img_src"):
                e["img"] = r.get("img_src")
            if not e["url"] and r.get("pro_url"):
                e["url"] = r.get("pro_url")
            cur = e["byDay"].get(day) or {"amt": 0.0, "qty": 0.0, "uv": 0.0, "ord": 0.0}
            cur["amt"] += _f(r.get(SZ_AMT))
            cur["qty"] += _f(r.get(SZ_QTY))
            cur["uv"] += _f(r.get(SZ_UV))
            cur["ord"] += _f(r.get(SZ_ORDN))
            e["byDay"][day] = cur
            if is_rt:
                # 昨天的同一时刻（商智 realtime 每行带回的 ##compareValue），
                # 今天只过了一半，拿它跟昨天全天比会失真
                cmp_ = e.get("rtCmp") or {"amt": 0.0, "qty": 0.0}
                cmp_["amt"] += _f(r.get(SZ_AMT + "##compareValue"))
                cmp_["qty"] += _f(r.get(SZ_QTY + "##compareValue"))
                e["rtCmp"] = cmp_

    for day in days:
        kind = "sz_product_rt" if day == today else "sz_product"
        any_file = any_rows = False
        for key in keys:
            payload = ds.load_day(key, day, kind)
            if payload is None:
                continue
            any_file = True
            rows = payload.get("rows") or []
            if not rows:
                continue
            any_rows = True
            _merge(rows, day, day == today)
        if any_rows:
            data_days.append(day)
            if day == today:
                realtime_day = day
        elif any_file:
            if day != today:      # 今天文件在但 0 行：只是还没出数，不算空天
                empty.append(day)
        elif day != today:
            missing.append(day)

    rows_out: list = []
    tot_amt = tot_qty = tot_uv = 0.0
    for e in per.values():
        spark, spark_qty, valid = [], [], []
        amt = qty = uv = orders = 0.0
        for day in days:
            v = e["byDay"].get(day)
            if v:
                amt += v["amt"]
                qty += v["qty"]
                uv += v["uv"]
                orders += v["ord"]
            p = _price(v["amt"], v["qty"]) if v else None
            spark.append(p)
            spark_qty.append(int(v["qty"]) if v else 0)
            if p is not None:
                valid.append((day, p))
        if not valid:
            continue          # 区间内一天都没成交：没有价，也不该出现在价格表里

        prices = [p for _d, p in valid]
        last_day, last_price = valid[-1]
        first_day, first_price = valid[0]
        # 「较上日」必须真的是上一天：
        #  · 最新是今天（实时）→ 用商智给的同刻价（昨天 00:00~此刻），
        #    今天只过了一半，跟昨天全天比会失真
        #  · 否则 → 只有紧邻的上一天也有价才算；中间断档（那天 0 件）就不给涨跌幅，
        #    只标注「上次有价 X」，避免把几天前的价格说成「上日」
        prev_price, prev_day, prev_same_time = None, "", False
        yday = (_date.fromisoformat(last_day) - _timedelta(days=1)).isoformat()
        if last_day == realtime_day and e.get("rtCmp"):
            cmp_price = _price(e["rtCmp"]["amt"], e["rtCmp"]["qty"])
            if cmp_price is not None:
                prev_price, prev_day, prev_same_time = cmp_price, yday, True
        if prev_price is None and len(valid) > 1:
            back_day, back_price = valid[-2]
            prev_day = back_day
            if back_day == yday:
                prev_price = back_price
        row = {
            "skuId": e["skuId"], "itemName": e["itemName"],
            "img": e["img"], "url": e["url"],
            "priceLatest": last_price, "latestDay": last_day,
            "pricePrev": prev_price, "prevDay": prev_day,
            "prevSameTime": prev_same_time,
            "changeDod": (round(last_price - prev_price, 2)
                          if prev_price is not None else None),
            "changeDodPct": _pct(last_price, prev_price),
            "priceFirst": first_price, "firstDay": first_day,
            "change": round(last_price - first_price, 2),
            "changePct": _pct(last_price, first_price),
            "priceAvg": round(amt / qty, 2),
            "priceMin": min(prices), "priceMax": max(prices),
            "swingPct": _pct(max(prices), min(prices)),
            "amt": round(amt, 2), "qty": int(qty), "orders": int(orders),
            "uv": int(uv), "priceDays": len(prices),
            "spark": spark, "sparkQty": spark_qty,
            # 这个 SKU 的「最新价」是不是今天还没结算的实时值
            "realtime": bool(realtime_day) and last_day == realtime_day,
        }
        rows_out.append(row)
        tot_amt += amt
        tot_qty += qty
        tot_uv += uv

    rows_out.sort(key=lambda r: r["amt"], reverse=True)
    return {
        "ok": True,
        "account": account,
        "label": _label(account),
        "accounts": keys,
        "start": start, "end": end,
        "days": days,
        "daysWithData": data_days,
        "missingDays": missing,
        "emptyDays": empty,
        "realtimeDay": realtime_day,
        "rows": rows_out,
        "totals": {
            "skuCount": len(rows_out),
            "dataDays": len(data_days),
            "rangeDays": len(days),
            "missing": len(missing),
            "empty": len(empty),
            "amt": round(tot_amt, 2),
            "qty": int(tot_qty),
            "uv": int(tot_uv),
            # 全店加权均价：Σ成交金额 ÷ Σ成交件数（不是各 SKU 均价的平均）
            "avgPrice": round(tot_amt / tot_qty, 2) if tot_qty else None,
        },
    }


# ---------------------------------------------------------------- 夜间自动核算
# 凌晨抓完昨天数据后，把「这一天」的逐 SKU 前台价和相对上一个有价日的变动算好落盘，
# 第二天打开价格页就能直接看到摘要，不用再自己挑区间、也不会因为商智回补而看不出来。
# 为什么存文件而不是每次现算：抓取进程和 Web 进程是两个进程，页面需要能看到
# 「夜间到底核算过没有、核的是哪一天」，文件本身就是这条记录（也方便回看）。
SNAP_SUBDIR = "price"
_SNAP_KEYS = ("skuId", "itemName", "priceLatest", "pricePrev", "changeDod",
              "changeDodPct")


def _snap_dir() -> Path:
    d = settings.DATA_DIR / SNAP_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def snap_path(account: str, day: str) -> Path:
    return _snap_dir() / f"{account}_{ds.norm_day(day)}.json"


def snapshot(account: str, day: str, lookback: int = 30) -> dict:
    """核算某一天：当日有成交的 SKU，以及每个 SKU 相对自己上一个有价日的变动。"""
    day = ds.norm_day(day)
    start = (_date.fromisoformat(day)
             - _timedelta(days=max(int(lookback), 2) - 1)).isoformat()
    data = build(account, start, day)
    # build() 里的 amt/qty 是**整个区间**的合计，摘要要的是「那一天」的量，单独读一次当天文件
    day_amt: dict = {}
    day_qty: dict = {}
    for r in (ds.load_day(account, day, "sz_product") or {}).get("rows") or []:
        if r.get("$summary"):
            continue
        sid = str(r.get("sku_id") or "").strip()
        if not sid or sid == "合计":
            continue
        day_amt[sid] = day_amt.get(sid, 0.0) + _f(r.get(SZ_AMT))
        day_qty[sid] = day_qty.get(sid, 0.0) + _f(r.get(SZ_QTY))

    rows = []
    for r in data["rows"]:
        if r["latestDay"] != day:
            continue
        item = {k: r[k] for k in _SNAP_KEYS}
        item["amt"] = round(day_amt.get(r["skuId"], 0.0), 2)
        item["qty"] = int(day_qty.get(r["skuId"], 0.0))
        rows.append(item)
    amt = sum(day_amt.values())
    qty = sum(day_qty.values())
    up = sum(1 for r in rows if (r["changeDodPct"] or 0) > 0.5)
    down = sum(1 for r in rows if (r["changeDodPct"] or 0) < -0.5)
    return {
        "account": account,
        "label": settings.get_account(account).get("label") or account,
        "day": day,
        "generatedAt": settings.now_iso(),
        "skuCount": len(rows),
        "up": up,
        "down": down,
        "amt": round(amt, 2),
        "qty": int(qty),
        "avgPrice": round(amt / qty, 2) if qty else None,
        "rows": rows,
    }


def save_snapshot(snap: dict) -> Path:
    p = snap_path(snap["account"], snap["day"])
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    return p


def latest_snapshot(account: str):
    """该账号最近一次核算（按日期取最新，不按文件时间，避免历史重算抢镜）。"""
    d = settings.DATA_DIR / SNAP_SUBDIR
    if not d.exists():
        return None
    files = sorted(d.glob(f"{account}_*.json"))
    if not files:
        return None
    try:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- 今日实时
# 商智「商品明细 → 实时」能拿当天 00:00 到此刻、且每行带 `##compareValue`
# （昨天同一时刻的值）。用这两个数算前台价再对比，就是同刻口径 —— 不受
# 「今天才过了一半」影响，比拿今天的均价去比昨天全天要靠谱。
def realtime_snapshot(account: str, day: str | None = None):
    """读今天（或指定日）的 sz_product_rt 快照，算逐 SKU 前台价与昨日同刻对比。

    account="all" 时合并各账号：金额/件数相加，价格仍是 Σ金额÷Σ件数；
    `at` 取各账号里最新的那个抓取时刻。
    """
    day = ds.norm_day(day or ds.today())
    merged: dict = {}
    at = ""
    used = []
    for key in _keys(account):
        payload = ds.load_day(key, day, "sz_product_rt")
        if not payload:
            continue
        rows = payload.get("rows") or []
        if not rows:
            continue
        used.append(key)
        if (payload.get("at") or "") > at:
            at = payload.get("at") or at
        for r in rows:
            if r.get("$summary"):
                continue
            sid = str(r.get("sku_id") or "").strip()
            if not sid or sid == "合计":
                continue
            e = merged.get(sid)
            if e is None:
                e = {"skuId": sid, "itemName": r.get("name") or "",
                     "amt": 0.0, "qty": 0.0, "cmpAmt": 0.0, "cmpQty": 0.0}
                merged[sid] = e
            if r.get("name"):
                e["itemName"] = r.get("name")
            e["amt"] += _f(r.get(SZ_AMT))
            e["qty"] += _f(r.get(SZ_QTY))
            e["cmpAmt"] += _f(r.get(SZ_AMT + "##compareValue"))
            e["cmpQty"] += _f(r.get(SZ_QTY + "##compareValue"))
    if not merged:
        return None
    rows = []
    for e in merged.values():
        price = _price(e["amt"], e["qty"])
        if price is None:
            continue
        cmp_price = _price(e["cmpAmt"], e["cmpQty"])
        rows.append({
            "skuId": e["skuId"], "itemName": e["itemName"],
            "price": price, "cmpPrice": cmp_price,
            "changePct": _pct(price, cmp_price),
            "amt": round(e["amt"], 2), "qty": int(e["qty"]),
            "cmpAmt": round(e["cmpAmt"], 2), "cmpQty": int(e["cmpQty"]),
        })
    if not rows:
        return None
    amt = sum(x["amt"] for x in rows)
    qty = sum(x["qty"] for x in rows)
    camt = sum(x["cmpAmt"] for x in rows)
    cqty = sum(x["cmpQty"] for x in rows)
    up = sum(1 for x in rows if (x["changePct"] or 0) > 0.5)
    down = sum(1 for x in rows if (x["changePct"] or 0) < -0.5)
    return {
        "account": account,
        "label": _label(account),
        "accounts": used,
        "day": day,
        "at": at,
        "generatedAt": settings.now_iso(),
        "skuCount": len(rows),
        "up": up, "down": down,
        "amt": round(amt, 2), "qty": int(qty),
        "cmpAmt": round(camt, 2), "cmpQty": int(cqty),
        "avgPrice": _price(amt, qty),
        "cmpAvgPrice": _price(camt, cqty),
        "rows": rows,
    }


def run_nightly(accounts=None, days_back: int = 3, log=None) -> list:
    """夜间抓取成功后调用：核算最近几个「有商智数据」的日前台价并落盘。

    算的不只是最新一天：商智 T+1 只有一半、T+2~T+3 才定稿，夜里会回刷最近 15 天，
    所以把最近 3 个有数据的天一起重算覆盖，历史那两天会逐步修正成定稿值。
    单天失败只跳过那一天，不影响其它账号/其它天（返回值里带 error）。
    """
    out = []
    for acc in (accounts or settings.ACCOUNTS):
        key = acc.get("key") if isinstance(acc, dict) else str(acc)
        # 只回看最近 10 天：再往前不会在本轮回刷，没必要每天读一遍
        recent = ds.days_for(key, "sz_product")[-10:]
        days = [d for d in recent
                if ds.payload_rows(ds.load_day(key, d, "sz_product")) > 0][-max(days_back, 1):]
        for day in days:
            try:
                snap = snapshot(key, day)
                save_snapshot(snap)
            except Exception as exc:  # noqa: BLE001  单天失败别拖垮整轮
                if log:
                    log(f"[{key}] 前台价核算失败 {day}：{type(exc).__name__}: {exc}")
                out.append({"account": key, "label": key, "day": day,
                            "error": f"{type(exc).__name__}: {exc}"})
                continue
            if log:
                log(f"[{snap['label']}] 前台价已核算 {day}：{snap['skuCount']} 个 SKU"
                    f"（涨 {snap['up']} / 跌 {snap['down']}）")
            out.append({k: snap[k] for k in
                        ("account", "label", "day", "skuCount", "up", "down", "avgPrice")})
    return out


# ---------------------------------------------------------------- 秒杀周期预测
_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _probe_seckill_history() -> dict[str, list[str]]:
    """扫描本地商品页探寻记录（data/price/probe_*.json），汇总被验证过「京东秒杀」的 SKU 日期。"""
    out: dict[str, list[str]] = {}
    root = settings.DATA_DIR / SNAP_SUBDIR
    if not root.exists():
        return out
    for p in sorted(root.glob("probe_*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        day = str(d.get("day") or p.stem[6:16])
        rows = d.get("rows")
        if not isinstance(rows, dict):
            continue
        for sid, info in rows.items():
            if not isinstance(info, dict):
                continue
            sk = info.get("seckill") or {}
            badges = info.get("badges") or []
            if sk.get("on") or any(isinstance(b, dict) and b.get("key") == "seckill" for b in badges):
                lst = out.setdefault(str(sid), [])
                if day not in lst:
                    lst.append(day)
    return out


def seckill_forecast(account: str = "all", lookback: int = 60, horizon: int = 7) -> dict:
    """基于近 60 天逐日前台价，自动识别周期性秒杀/降价规律并预测未来秒杀日期。

    算法思路：
    1. 对每个 SKU 取最近 45 个有价日，以 75 分位数作为常规价基准（对偶发降价鲁棒）；
    2. 识别「相对常规价跌幅 ≥ 3% 且跌额 ≥ ¥0.5，且相对前一日或后一日有明显下探」的局部低谷，
       连续 2 天的同一场活动合并为起始日；
    3. 在最近 6 次间隔中搜索主周期 P（2~14 天），要求至少 2 次精准命中且近半数落在 P±1 天内，
       且距最近一次低谷不超过 max(2P+2, 10) 天（过滤已结束的老活动）；
    4. 结合商品页探寻历史（probe_*.json）标注「秒杀已验证」，并输出未来 7 天预测日历。
    """
    today = ds.today()
    start = (today - _timedelta(days=max(lookback - 1, 29))).isoformat()
    end = today.isoformat()
    data = build(account, start, end)
    days = data.get("days") or []
    rows = data.get("rows") or []
    probe_hist = _probe_seckill_history()

    # 图表展示最近 35 天历史走势
    tail_n = min(35, len(days))
    chart_days = days[-tail_n:] if tail_n else []

    out_rows: list[dict] = []
    for r in rows:
        spark = r.get("spark") or []
        spark_qty = r.get("sparkQty") or []
        pts = [(d, p) for d, p in zip(days, spark) if p is not None and p > 0]
        recent = pts[-45:]
        if len(recent) < 10:
            continue
        prices = [p for _, p in recent]
        sp = sorted(prices)
        base = sp[int(len(sp) * 0.75)]
        if base <= 0:
            continue

        # 识别局部降价低谷（排除永久性调价：要求比前一天或后一天至少低 2.5%）
        dips: list[tuple[str, float, float]] = []
        for idx, (d_str, p) in enumerate(recent):
            drop_pct = (p - base) / base * 100.0
            if drop_pct <= -3.0 and (base - p) >= 0.5:
                prev_p = recent[idx - 1][1] if idx > 0 else base
                next_p = recent[idx + 1][1] if idx + 1 < len(recent) else base
                if (p <= prev_p * 0.975) or (p <= next_p * 0.975):
                    d_dt = _date.fromisoformat(d_str)
                    if dips and (d_dt - _date.fromisoformat(dips[-1][0])).days == 1:
                        if p < dips[-1][1]:
                            dips[-1] = (dips[-1][0], p, round(drop_pct, 1))
                        continue
                    dips.append((d_str, p, round(drop_pct, 1)))
        if len(dips) < 3:
            continue

        dip_dates = [_date.fromisoformat(x[0]) for x in dips]
        gaps = [(dip_dates[i] - dip_dates[i - 1]).days for i in range(1, len(dip_dates))]
        rec_gaps = gaps[-6:]

        best_p, best_score, best_exact, best_near = None, -1.0, 0, 0
        for cand in range(2, 15):
            exact = sum(1 for g in rec_gaps if g == cand)
            near = sum(1 for g in rec_gaps if abs(g - cand) <= 1)
            dbl = sum(1 for g in rec_gaps if g == cand * 2)
            if exact < 2:
                continue
            score = exact * 25 + near * 6 + dbl * 10 - cand * 0.1
            if score > best_score:
                best_score, best_p, best_exact, best_near = score, cand, exact, near
        if not best_p:
            continue
        if best_near / len(rec_gaps) < 0.5:
            continue

        last_dip = dip_dates[-1]
        days_since = (today - last_dip).days
        if days_since > max(best_p * 2 + 2, 10):
            continue

        on_today = (last_dip == today)
        next_after_today = last_dip + _timedelta(days=best_p)
        while next_after_today <= today:
            next_after_today += _timedelta(days=best_p)

        if on_today:
            target_dt = today
            eta = 0
            status = "active"
        else:
            cand_dt = last_dip + _timedelta(days=best_p)
            while cand_dt < today:
                cand_dt += _timedelta(days=best_p)
            target_dt = cand_dt
            eta = (target_dt - today).days
            status = "today" if eta == 0 else ("tomorrow" if eta == 1 else "upcoming")

        # 未来 14 天内的预测秒杀日列表（用于日历统计与图表标线）
        future_dates: list[str] = []
        cur_dt = target_dt
        limit_dt = today + _timedelta(days=13)
        while cur_dt <= limit_dt:
            future_dates.append(cur_dt.isoformat())
            cur_dt += _timedelta(days=best_p)

        ratio = best_exact / len(rec_gaps)
        conf = "高" if (best_exact >= 3 and ratio >= 0.6) else "中"
        recent_dips = dips[-4:]
        avg_dip = round(sum(x[1] for x in recent_dips) / len(recent_dips), 2)
        drop_yuan = round(base - avg_dip, 2)
        drop_pct = round((avg_dip - base) / base * 100.0, 1)

        sid = str(r.get("skuId") or "")
        p_dates = probe_hist.get(sid) or []

        out_rows.append({
            "skuId": sid,
            "itemName": r.get("itemName") or "",
            "img": r.get("img") or "",
            "amt": r.get("amt") or 0,
            "qty": r.get("qty") or 0,
            "latestPrice": r.get("priceLatest"),
            "latestDay": r.get("latestDay"),
            "period": best_p,
            "confidence": conf,
            "exactHits": best_exact,
            "totalGaps": len(rec_gaps),
            "status": status,
            "eta": eta,
            "targetDate": target_dt.isoformat(),
            "nextDate": next_after_today.isoformat(),
            "futureDates": future_dates,
            "normalPrice": round(base, 2),
            "estSeckillPrice": avg_dip,
            "dropYuan": drop_yuan,
            "dropPct": drop_pct,
            "historyDips": [{"day": x[0], "price": x[1], "dropPct": x[2]} for x in dips[-6:]],
            "probeVerified": bool(p_dates),
            "probeDates": p_dates[-5:],
            "spark": spark[-tail_n:] if tail_n else [],
            "sparkQty": spark_qty[-tail_n:] if tail_n else [],
        })

    out_rows.sort(key=lambda x: (
        x["eta"],
        0 if x["status"] == "active" else 1,
        0 if x["confidence"] == "高" else 1,
        -(x["amt"] or 0),
    ))

    # 未来 7 天预测日历
    calendar = []
    for offset in range(max(horizon, 7)):
        d_dt = today + _timedelta(days=offset)
        d_iso = d_dt.isoformat()
        lbl = "今天" if offset == 0 else ("明天" if offset == 1 else ("后天" if offset == 2 else _WEEKDAYS[d_dt.weekday()]))
        hit_cnt = sum(1 for x in out_rows if d_iso in x["futureDates"])
        active_cnt = sum(1 for x in out_rows if x["status"] == "active" and offset == 0)
        high_cnt = sum(1 for x in out_rows if d_iso in x["futureDates"] and x["confidence"] == "高")
        calendar.append({
            "day": d_iso,
            "md": d_iso[5:],
            "label": lbl,
            "weekday": _WEEKDAYS[d_dt.weekday()],
            "count": hit_cnt,
            "activeCount": active_cnt,
            "highCount": high_cnt,
        })

    return {
        "ok": True,
        "account": account,
        "label": _label(account),
        "today": end,
        "lookback": lookback,
        "days": chart_days,
        "calendar": calendar,
        "summary": {
            "total": len(out_rows),
            "high": sum(1 for x in out_rows if x["confidence"] == "高"),
            "active": sum(1 for x in out_rows if x["status"] == "active"),
            "today": sum(1 for x in out_rows if x["eta"] == 0),
            "tomorrow": sum(1 for x in out_rows if x["eta"] == 1),
            "verified": sum(1 for x in out_rows if x["probeVerified"]),
        },
        "rows": out_rows,
    }
