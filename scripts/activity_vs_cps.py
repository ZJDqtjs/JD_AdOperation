# -*- coding: utf-8 -*-
"""一次性对账：某月「团长活动」数据 vs「CPS 花费」。

两个口径必须分开看：
  * 团长活动（下单口径）：订单明细按【下单日】取，只保留 cpActId != 0，
    费用 = cosFee + cpFee（佣金 + 团长服务费），来自 daily/<账号>/orders 缓存；
  * CPS 花费（完成日口径）：订单明细按【完成日】取，全部 isValid=1 的联盟订单，
    费用 = totalCosFee（佣金 + 团长服务费 + 平台技术服务费），本次现抓，按 cpActId
    拆开，才能知道「多少 CPS 钱是团长活动带来的、多少是官方活动/其他渠道」。

用法（容器内，DATA_DIR=/data）：
    python activity_vs_cps.py --start 2026-11-01 --end 2026-11-30 \
        --accounts main,b,acct1 --out /data/reports/activity_vs_cps_2026-11.json
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from jd_roi import activity, browser, scrape_day, settings  # noqa: E402

PAGE_WAIT = (0.8, 1.5)


def fetch_finish_day(page, day: str, max_pages: int = 60) -> dict:
    """按【完成日】拉一天的全部联盟订单，按 cpActId → SKU 汇总。"""
    rows, page_no, total, retry = [], 1, None, 0
    seen: set = set()
    complete = False
    while page_no <= max_pages:
        payload = dict(activity._ORDER_BASE, startDate=None, endDate=None,
                       startCptDay=day, endCptDay=day, orderTimeFlag=0,
                       cptTimeFlag=1, isValid=1, pageIndex=page_no)
        d = activity._post(page, activity.ORDER_URL, payload)
        body = d.get("content") or d.get("data") or {}
        batch = body.get("data") or []
        if body.get("total") is not None:
            total = int(body.get("total") or 0)
        if not batch:
            if retry < 3:
                retry += 1
                time.sleep(2)
                continue
            if total == 0 and page_no == 1:
                complete = True
            break
        retry = 0
        for r in batch:
            k = (r.get("orderId"), r.get("skuId"))
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
        if total and len(rows) >= total:
            complete = True
            break
        if len(batch) < 100:
            complete = True
            break
        page_no += 1
        time.sleep(random.uniform(*PAGE_WAIT))

    acts: dict = {}
    for r in rows:
        try:
            if int(r.get("isValid") or 1) != 1:
                continue
            aid = str(int(r.get("cpActId") or 0))
            sid = str(r.get("skuId") or "")
            fee = float(activity._fee_of(r))
            cos = float(r.get("cosFee") or 0)
            cp = float(r.get("cpFee") or 0)
            gmv = float(r.get("cosPrice") or 0) if r.get("cosPrice") is not None else 0.0
        except (TypeError, ValueError):
            continue
        e = acts.setdefault(aid, {"name": str(r.get("cpActName") or ""),
                                  "orders": 0, "fee": 0.0, "cosFee": 0.0,
                                  "cpFee": 0.0, "gmv": 0.0, "skus": {}})
        e["orders"] += 1
        e["fee"] += fee
        e["cosFee"] += cos
        e["cpFee"] += cp
        e["gmv"] += gmv
        sk = e["skus"].setdefault(sid, {"name": str(r.get("skuName") or ""),
                                        "orders": 0, "fee": 0.0})
        sk["orders"] += 1
        sk["fee"] += fee
        if not e["name"] and r.get("cpActName"):
            e["name"] = str(r.get("cpActName"))
    for a in acts.values():
        a["fee"] = round(a["fee"], 2)
        a["cosFee"] = round(a["cosFee"], 2)
        a["cpFee"] = round(a["cpFee"], 2)
        a["gmv"] = round(a["gmv"], 2)
        for sk in a["skus"].values():
            sk["fee"] = round(sk["fee"], 2)
    return {"date": day, "complete": complete, "orders": len(rows),
            "expected": total, "acts": acts,
            "fee": round(sum(float(a["fee"]) for a in acts.values()), 2)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-11-01")
    ap.add_argument("--end", default="2026-11-30")
    ap.add_argument("--accounts", default="main,b,acct1")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    keys = [x.strip() for x in args.accounts.split(",") if x.strip()]
    days = list(activity._days(args.start, args.end))
    out = {"start": args.start, "end": args.end, "days": len(days),
           "fetchedAt": settings.now_iso(), "accounts": {}}

    if not scrape_day.acquire(timeout=3600, name="activity-vs-cps"):
        print("抓取锁被占用，稍后再试")
        return 2
    try:
        for key in keys:
            label = (settings.get_account(key) or {}).get("label") or key
            print(f"[{label}] 开始 {args.start}~{args.end} 完成日订单明细…", flush=True)
            rec = {"label": label, "days": [], "acts": {}}
            pw = ctx = None
            try:
                pw, ctx = browser.launch_profile(headless=settings.HEADLESS, account=key)
                page = ctx.new_page()
                page.goto(activity.JZT_HOME, wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(5000)
                if not (browser.has_login(ctx) and browser.session_ok(page)):
                    rec["error"] = "登录态失效"
                    print(f"[{label}] 登录态失效，跳过", flush=True)
                    out["accounts"][key] = rec
                    continue
                page.goto(activity.ORDER_PAGE, wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(12000)
                for i, day in enumerate(days, 1):
                    got = fetch_finish_day(page, day)
                    tries = 0
                    while (not got["complete"]) and tries < 3:
                        tries += 1
                        try:
                            page.reload()
                            page.wait_for_timeout(9000)
                        except Exception:  # noqa: BLE001
                            pass
                        again = fetch_finish_day(page, day)
                        if again["orders"] >= got["orders"] or again["complete"]:
                            got = again
                        if got["complete"]:
                            break
                    rec["days"].append({"date": day, "complete": got["complete"],
                                        "orders": got["orders"],
                                        "expected": got["expected"], "fee": got["fee"],
                                        "byAct": {a: {"fee": v["fee"], "orders": v["orders"]}
                                                  for a, v in got["acts"].items()}})
                    for aid, a in got["acts"].items():
                        t = rec["acts"].setdefault(aid, {"name": a["name"], "orders": 0,
                                                         "fee": 0.0, "gmv": 0.0,
                                                         "skus": {}})
                        t["orders"] += a["orders"]
                        t["fee"] += a["fee"]
                        t["gmv"] += a["gmv"]
                        if not t["name"]:
                            t["name"] = a["name"]
                        for sid, sk in a["skus"].items():
                            s = t["skus"].setdefault(sid, {"name": sk["name"],
                                                           "orders": 0, "fee": 0.0})
                            s["orders"] += sk["orders"]
                            s["fee"] += sk["fee"]
                    print(f"  {day} 完成单 {got['orders']} 费用 {got['fee']:.2f} "
                          f"{'完整' if got['complete'] else '不完整'}", flush=True)
                    time.sleep(random.uniform(1.0, 1.6))
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {exc}"
                print(f"[{label}] 失败：{rec['error']}", flush=True)
            finally:
                try:
                    if ctx is not None:
                        ctx.close()
                    if pw is not None:
                        pw.stop()
                except Exception:  # noqa: BLE001
                    pass
            for a in rec["acts"].values():
                a["fee"] = round(a["fee"], 2)
                a["gmv"] = round(a["gmv"], 2)
                for s in a["skus"].values():
                    s["fee"] = round(s["fee"], 2)
            rec["total"] = round(sum(d["fee"] for d in rec["days"]), 2)
            rec["orders"] = sum(d["orders"] for d in rec["days"])
            rec["completeDays"] = sum(1 for d in rec["days"] if d["complete"])
            out["accounts"][key] = rec
            print(f"[{label}] 合计 {rec['total']:.2f}，完成单 {rec['orders']}，"
                  f"完整天 {rec['completeDays']}/{len(rec['days'])}", flush=True)
            time.sleep(3)
    finally:
        scrape_day.release()

    # 下单口径的团长活动（只读已有缓存）
    out["orderBasis"] = {}
    for key in keys:
        od = activity.load_orders([key], args.start, args.end)
        acts: dict = {}
        missing = []
        for d in od.get("days") or []:
            day = str(d.get("date") or "")
            if not d.get("complete") and int(d.get("total") or 0) == 0:
                missing.append(day)
            for aid, a in (d.get("acts") or {}).items():
                t = acts.setdefault(str(aid), {"name": a.get("actName") or "",
                                               "orders": 0, "gmv": 0.0, "fee": 0.0})
                t["orders"] += int(a.get("orders") or 0)
                t["gmv"] += float(a.get("gmv") or 0)
                t["fee"] += float(a.get("cosFee") or 0) + float(a.get("cpFee") or 0)
        for a in acts.values():
            a["fee"] = round(a["fee"], 2)
            a["gmv"] = round(a["gmv"], 2)
        out["orderBasis"][key] = {"acts": acts, "missingDays": missing,
                                  "total": round(sum(a["fee"] for a in acts.values()), 2)}

    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print("写出", p)
    print(json.dumps({"完成日": {k: {"total": v.get("total"),
                                    "orders": v.get("orders"),
                                    "completeDays": v.get("completeDays"),
                                    "error": v.get("error")}
                                for k, v in out["accounts"].items()},
                      "下单日": {k: {"total": v.get("total"),
                                    "missingDays": v.get("missingDays")}
                                for k, v in out["orderBasis"].items()}},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
