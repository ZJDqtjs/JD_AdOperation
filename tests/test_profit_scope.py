# -*- coding: utf-8 -*-
"""月度利润「全部商品 / 仅投放 SKU」双视图（LOGIC_VERSION=8）。

要求：
  - 每个账号块同时带 rows/totals（仅投放，旧口径）与 allRows/allTotals（全部商品，默认）；
  - 全部商品 = 商智全店成交 + 本账号有花费的 SKU，多段拼接、总览合并、成本重算、导出都要按口径分开；
  - 老缓存没有 allRows 时退回 rows，不报错。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jd_roi import profit, settings  # noqa: E402


def _row(sid, qty, gross, jzt=0.0, cps=0.0, supply=5.0, gpo=None):
    r = {"skuId": sid, "itemName": f"SKU{sid}", "category": "蔬菜",
         "qty": qty, "szAmt": qty * 10.0, "frontPrice": 10.0, "supply": supply,
         "arrival": qty * supply, "grossPerOrder": gpo if gpo is not None else round(gross / qty, 2) if qty else 0.0,
         "gross": gross, "cpsCost": cps, "jztCost": jzt, "costSource": "ERP",
         "accts": ["main"], "spendAccts": ["main"] if (jzt or cps) else []}
    r["net"] = round(gross - jzt - cps, 2)
    return r


def _payload(rows, all_rows):
    return {"byAccount": {"main": {"label": "梓云茶", "rows": rows,
                                   "allRows": all_rows,
                                   "totals": profit.totals_of(rows),
                                   "allTotals": profit.totals_of(all_rows)}}}


def main() -> int:
    # ---------- 1) 取数辅助：默认全部商品，老缓存兜底
    blk = {"rows": [_row(1, 10, 100.0)], "totals": {"qty": 10},
           "allRows": [_row(1, 10, 100.0), _row(2, 4, 40.0)], "allTotals": {"qty": 14}}
    assert len(profit.block_rows(blk)) == 2
    assert len(profit.block_rows(blk, "spend")) == 1
    assert profit.block_totals(blk)["qty"] == 14
    assert profit.block_totals(blk, "spend")["qty"] == 10
    old = {"rows": [_row(1, 10, 100.0)], "totals": {"qty": 10}}
    assert profit.block_rows(old, "all") == old["rows"]
    assert profit.block_totals(old, "spend")["qty"] == 10
    # 老缓存 totals 没存商智成交金额：兜底用行数据补算
    assert profit.block_totals(old, "spend")["szAmt"] == 100.0
    assert "szAmt" in profit.SUM_KEYS and ("szAmt", "商智成交金额(元)", "money") in profit.FIELDS
    # 缺成本只算「有成交但没到手结算价」的 SKU：零成交/未归因行不算
    mix = [_row(1, 10, 100.0), _row(2, 5, 50.0, supply=0.0),
           {"skuId": -9101, "itemName": "快车-已删", "qty": 0, "szAmt": 0.0, "arrival": None}]
    assert profit.totals_of(mix)["noSupply"] == 1, profit.totals_of(mix)
    stale = {"rows": mix, "totals": {"noSupply": 3, "szAmt": 0}}
    assert profit.block_totals(stale, "spend")["noSupply"] == 1

    # ---------- 2) 「全部账号」总览：两种口径分开合
    by = {
        "main": {"rows": [_row(1001, 10, 100.0, jzt=5.0)],
                 "allRows": [_row(1001, 10, 100.0, jzt=5.0), _row(1002, 4, 40.0)],
                 "totals": {}, "label": "梓云茶"},
        "b": {"rows": [_row(1001, 10, 100.0, jzt=7.0)],
              "allRows": [_row(1001, 10, 100.0, jzt=7.0), _row(1002, 4, 40.0, jzt=3.0)],
              "totals": {}, "label": "雨润禾"},
    }
    got = profit.merge_all_accounts(by)
    rows = {r["skuId"]: r for r in got["rows"]}
    assert rows[1001]["qty"] == 10 and rows[1001]["jztCost"] == 12.0, rows[1001]
    all_rows = {r["skuId"]: r for r in got["allRows"]}
    assert all_rows[1001]["qty"] == 10 and all_rows[1001]["jztCost"] == 12.0, all_rows[1001]
    assert all_rows[1002]["qty"] == 4 and all_rows[1002]["jztCost"] == 3.0, all_rows[1002]
    assert got["totals"]["qty"] == 10 and got["allTotals"]["qty"] == 14, got["totals"]
    assert got["allTotals"]["jztCost"] == 15.0, got["allTotals"]

    # ---------- 3) 多段拼接：rows 与 allRows 各自合并
    p1 = _payload([_row(1001, 10, 100.0, jzt=5.0)],
                  [_row(1001, 10, 100.0, jzt=5.0), _row(1002, 4, 40.0)])
    p2 = _payload([_row(1001, 4, 40.0, jzt=2.0)],
                  [_row(1001, 4, 40.0, jzt=2.0), _row(1002, 2, 20.0, jzt=1.0)])
    merged = profit.merge_parts_rows([(p1, "t1"), (p2, "t2")])["main"]
    mrows = {r["skuId"]: r for r in merged["rows"]}
    mall = {r["skuId"]: r for r in merged["allRows"]}
    assert mrows[1001]["qty"] == 14 and len(mrows) == 1, mrows
    assert mall[1001]["qty"] == 14 and mall[1002]["qty"] == 6, mall
    assert merged["allTotals"]["qty"] == 20, merged["allTotals"]

    # ---------- 4) 成本重算：两个口径都重算，按唯一 SKU 计数
    orig_cost = profit.analyze2.sku_cost_of
    profit.analyze2.sku_cost_of = lambda *a, **k: {
        "supply": 8.0, "grossPerOrder": 3.0, "costSource": "测试"}
    try:
        data = {"account": "main", "start": "2026-11-01", "end": "2026-11-30",
                "byAccount": {"main": {
                    "rows": [_row(1001, 10, 100.0, supply=1.0, gpo=1.0)],
                    "allRows": [_row(1001, 10, 100.0, supply=1.0, gpo=1.0),
                                _row(1002, 4, 40.0, supply=1.0, gpo=1.0)],
                    "totals": {}, "allTotals": {}}},
                "rows": [], "totals": {}, "notes": []}
        changed = profit.reprice_payload(data, {"updatedAt": "t", "skus": {}}, model={}, units={})
        assert changed == 2, changed
        b = data["byAccount"]["main"]
        assert b["rows"][0]["supply"] == 8.0 and b["rows"][0]["gross"] == 30.0, b["rows"][0]
        all_map = {r["skuId"]: r for r in b["allRows"]}
        assert all_map[1002]["supply"] == 8.0 and all_map[1002]["gross"] == 12.0, all_map[1002]
        assert data["allRows"] and len(data["allRows"]) == 2, data.get("allRows")
        assert data["allTotals"]["gross"] == 42.0, data["allTotals"]
    finally:
        profit.analyze2.sku_cost_of = orig_cost

    # ---------- 5) 缓存读取与 _payload 的口径选择
    old_dir = settings.DATA_DIR
    old_get = settings.get_account
    tmp = Path(tempfile.mkdtemp(prefix="jdroi_profit_scope_"))
    settings.DATA_DIR = tmp
    settings.get_account = lambda a: {"key": a, "label": a}
    try:
        rep = tmp / "reports"
        rep.mkdir(parents=True, exist_ok=True)
        rows_s = [_row(1001, 10, 100.0, jzt=5.0)]
        rows_a = rows_s + [_row(1002, 4, 40.0)]
        payload = {"logicVersion": profit.LOGIC_VERSION, "accounts": ["main"],
                   "account": "main", "jobId": "t", "start": "2026-10-01", "end": "2026-10-31",
                   "byAccount": {"main": {"label": "梓云茶", "rows": rows_s,
                                          "totals": profit.totals_of(rows_s),
                                          "allRows": rows_a,
                                          "allTotals": profit.totals_of(rows_a)}},
                   "rows": rows_s, "totals": profit.totals_of(rows_s),
                   "owner": {}, "perAccount": {}, "notes": []}
        (rep / "profit_2026-10-01_2026-10-31.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        runner = profit.ProfitRunner()
        data = runner.load_cached("main", "2026-10-01", "2026-10-31")
        assert data and len(data["rows"]) == 1 and len(data["allRows"]) == 2, data and (
            len(data["rows"]), len(data["allRows"]))
        pa = runner._payload(None, "main", "2026-10-01", "2026-10-31", scope="all")
        ps = runner._payload(None, "main", "2026-10-01", "2026-10-31", scope="spend")
        assert len(pa["rows"]) == 2 and pa["totals"]["qty"] == 14, pa["totals"]
        assert len(ps["rows"]) == 1 and ps["totals"]["qty"] == 10, ps["totals"]

        # ---------- 6) 移动端接口同样按口径取数，默认全部商品
        from jd_roi import mobile_api  # noqa: PLC0415
        m_all = mobile_api._profit_payload("main", "2026-10-01", "2026-10-31", 300)
        m_sp = mobile_api._profit_payload("main", "2026-10-01", "2026-10-31", 300,
                                          scope="spend")
        assert m_all["scope"] == "all" and len(m_all["rows"]) == 2, m_all.get("scope")
        assert m_all["totals"]["qty"] == 14, m_all["totals"]
        assert m_all["totals"]["szAmt"] == 140.0, m_all["totals"]
        assert m_all["totals"]["arrival"] == 70.0, m_all["totals"]
        assert all("szAmt" in r and "arrival" in r for r in m_all["rows"])
        assert m_sp["scope"] == "spend" and len(m_sp["rows"]) == 1, m_sp.get("scope")
        assert m_sp["totals"]["qty"] == 10, m_sp["totals"]
    finally:
        settings.DATA_DIR = old_dir
        settings.get_account = old_get
        shutil.rmtree(tmp, ignore_errors=True)

    print("PASS 利润双视图：全部商品(默认)/仅投放 SKU 两套行集独立合并、重算与导出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
