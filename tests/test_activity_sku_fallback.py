# -*- coding: utf-8 -*-
"""团长活动「商品效果」数据源兜底。

京东数据看板 targetCompare 在次日凌晨对未结算的昨天会返回全 0 行（早上约 09:40
补抓才有数），此时本地订单明细已经有完整数据。看板「有行但全 0」不能当成已结算的
0，必须回退到订单明细，否则「商品效果」整表显示 0 / 0 / 0.00 / —。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMPROOT = ROOT / "tmp"
_TMPROOT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="jdroi_actsku_", dir=str(_TMPROOT)))

os.environ["JD_DATA_DIR"] = str(TMP / "data")
os.environ["JD_COSTS_URL"] = ""
os.environ["JD_AUTH_DIR"] = str(TMP / "auth")
os.environ["JD_CONFIG_DIR"] = str(TMP / "config")
os.environ["JD_ACCOUNTS"] = json.dumps([{"key": "main", "label": "梓云茶", "account_id": 111}])
os.environ["JD_ENABLE_SCHEDULER"] = "0"
os.environ["JD_RUN_ON_START"] = "0"
os.environ["JD_KEEPALIVE"] = "0"
sys.path.insert(0, str(ROOT))

from jd_roi import activity, activity_ui, settings  # noqa: E402

FAILS = []


def check(name, got, want):
    ok = str(got) == str(want)
    print("  [" + ("PASS" if ok else "FAIL") + "] " + name + ": got=" + str(got) + " want=" + str(want))
    if not ok:
        FAILS.append(name)


DB_ZERO = {"clicks": 0, "uv": 0, "orderCnt": 0, "orderGmv": 0.0, "preCommAmount": 0.0,
           "fiOrderCnt": 0, "fiOrderGmv": 0.0, "payCommAmount": 0.0}


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _signup(sid: str, name: str) -> dict:
    return {"key": f"main|{sid}", "account": "main", "skuId": sid, "skuName": name,
            "cpUnionId": "u1", "cpUnionName": "牧羊人", "activityId": "a1",
            "activityName": "测试活动", "commission": 12, "serviceFee": 3,
            "startDate": "2026-12-01", "endDate": "2026-12-31",
            "optTime": "2026-11-30 10:00:00", "official": False}


def _orders(day: str, skus: dict) -> dict:
    return {"date": day, "schema": 3, "fetchedAt": f"{day}T23:00:00",
            "total": 9, "expected": 9, "complete": True,
            "acts": {"a1": {"actName": "测试活动", "skus": skus}}, "regular": {}}


def _setup_unit() -> None:
    base = activity.acct_dir("main")
    _write(base / "signups.json", {"rows": [
        _signup("1001", "测试商品A"), _signup("1002", "测试商品B"),
    ]})
    _write(base / "db_sku.json", {"schema": 1, "skus": {
        "1001": {"name": "测试商品A", "days": {
            "2026-12-23": {"clicks": 30, "uv": 20, "orderCnt": 3, "orderGmv": 60.0,
                           "preCommAmount": 8.0, "fiOrderCnt": 1, "fiOrderGmv": 10.0,
                           "payCommAmount": 2.0},
            "2026-12-24": dict(DB_ZERO),
        }},
        "1002": {"name": "测试商品B", "days": {
            "2026-12-23": dict(DB_ZERO), "2026-12-24": dict(DB_ZERO),
        }},
    }})
    _write(base / "orders" / "2026-12-23.json", _orders("2026-12-23", {
        "1001": {"name": "测试商品A", "orders": 3, "gmv": 60.0,
                 "cosFee": 6.0, "cpFee": 1.0, "platformFee": 1.0},
        "1002": {"name": "测试商品B", "orders": 1, "gmv": 20.0,
                 "cosFee": 2.0, "cpFee": 0.5, "platformFee": 0.5},
    }))
    _write(base / "orders" / "2026-12-24.json", _orders("2026-12-24", {
        "1001": {"name": "测试商品A", "orders": 2, "gmv": 100.0,
                 "cosFee": 10.0, "cpFee": 2.0, "platformFee": 1.0},
        "1002": {"name": "测试商品B", "orders": 1, "gmv": 50.0,
                 "cosFee": 5.0, "cpFee": 1.0, "platformFee": 0.5},
    }))


def _render(start: str, end: str):
    html = activity_ui._render_diag_tab(
        acc_keys=["main"], labels={"main": "梓云茶"}, unions={},
        signups=[_signup("1001", "测试商品A"), _signup("1002", "测试商品B")],
        sku_names={"1001": "测试商品A", "1002": "测试商品B"}, union_sel="",
        start=start, end=end, single_day=(start == end), is_today=False,
        today_iso="2026-12-25", yday_iso="2026-12-24", kq="", kacc="", sku_imgs={},
    )
    rows: dict = {}
    for tr in re.findall(r'<tr data-sku-row="1"[^>]*>.*?</tr>', html, re.S):
        m_sid = re.search(r"item\.jd\.com/(\d+)\.html", tr)
        sid = m_sid.group(1) if m_sid else "?"
        attrs = {k: re.search(rf'data-{k}="([^"]*)"', tr).group(1)
                 for k in ("clicks", "orders", "gmv", "fee")}
        attrs["text"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", tr))
        rows[sid] = attrs
    return html, rows


def main() -> int:
    settings.ensure_dirs()
    _setup_unit()

    print("[1] 单日昨天：看板全 0 + 订单明细有数 → 回退订单明细，不显示全 0")
    html, rows = _render("2026-12-24", "2026-12-24")
    check("1001 订单量来自订单明细", rows["1001"]["orders"], "2")
    check("1001 GMV 来自订单明细", rows["1001"]["gmv"], "100.00")
    check("1001 费用来自订单明细", rows["1001"]["fee"], "13.00")
    check("1002 订单量来自订单明细", rows["1002"]["orders"], "1")
    check("1002 GMV 来自订单明细", rows["1002"]["gmv"], "50.00")
    check("点击量不冒充真实 0（显示 —）", rows["1001"]["text"].count("—") >= 1, True)
    check("说明提示走本地订单明细兜底", "本地订单明细兜底" in html, True)

    print("")
    print("[2] 多日区间含未结算的昨天：整体回退订单明细（不漏掉昨天）")
    html2, rows2 = _render("2026-12-23", "2026-12-24")
    check("1001 两日订单量 = 3+2", rows2["1001"]["orders"], "5")
    check("1001 两日 GMV = 60+100", rows2["1001"]["gmv"], "160.00")
    check("1001 两日费用 = 8+13", rows2["1001"]["fee"], "21.00")
    check("1002 两日订单量 = 1+1", rows2["1002"]["orders"], "2")
    check("1002 两日 GMV = 20+50", rows2["1002"]["gmv"], "70.00")

    print("")
    print("[3] 已结算：看板有数时用看板；看板全 0 且无订单明细的 SKU 按 0 展示")
    dbp = activity.acct_dir("main") / "db_sku.json"
    doc = json.loads(dbp.read_text(encoding="utf-8"))
    doc["skus"]["1001"]["days"]["2026-12-24"] = {
        "clicks": 40, "uv": 25, "orderCnt": 2, "orderGmv": 100.0,
        "preCommAmount": 13.0, "fiOrderCnt": 1, "fiOrderGmv": 20.0, "payCommAmount": 3.0,
    }
    _write(dbp, doc)
    _write(activity.acct_dir("main") / "orders" / "2026-12-24.json",
           _orders("2026-12-24", {"1001": {
               "name": "测试商品A", "orders": 2, "gmv": 100.0,
               "cosFee": 10.0, "cpFee": 2.0, "platformFee": 1.0,
           }}))
    html3, rows3 = _render("2026-12-24", "2026-12-24")
    check("1001 用看板点击量", rows3["1001"]["clicks"], "40")
    check("1001 用看板费用", rows3["1001"]["fee"], "13.00")
    check("1002 看板全 0 且无订单 → 0", rows3["1002"]["orders"], "0")
    check("说明为数据看板口径", "京东数据看板" in html3, True)

    print("")
    print("[4] 未结算账号判定：昨天全 SKU 全 0 才算未结算")
    check("全 0 → 未结算", activity_ui._db_unsettled_accounts(
        {"main": {"1001": {"days": {"2026-12-24": dict(DB_ZERO)}}}},
        ["main"], "2026-12-24", "2026-12-24", "2026-12-24"), "{'main'}")
    check("有非 0 → 已结算", activity_ui._db_unsettled_accounts(
        {"main": {"1001": {"days": {"2026-12-24": {"clicks": 1}}}}},
        ["main"], "2026-12-24", "2026-12-24", "2026-12-24"), "set()")
    check("看板昨天全 0 日 → 无数据（触发重抓）", activity._db_day_has_data(
        {"skus": {"1001": {"days": {"2026-12-24": dict(DB_ZERO)}}}}, "2026-12-24"), False)
    check("看板昨天有数 → 已结算", activity._db_day_has_data(
        {"skus": {"1001": {"days": {"2026-12-24": {"orderCnt": 1}}}}}, "2026-12-24"), True)

    print("")
    if FAILS:
        print("FAILED:", len(FAILS), FAILS)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
