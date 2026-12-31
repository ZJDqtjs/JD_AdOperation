# -*- coding: utf-8 -*-
"""单元测试：jd_roi.mobile_api 竞品销量精简接口。"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jd_roi import mc_compete, mobile_api, settings


class TestMobileCompeteAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mob_mc_test_"))
        self.p_data = mock.patch.object(settings, "DATA_DIR", self.tmp)
        self.p_data.start()
        self.p_own = mock.patch.object(mc_compete, "list_own_skus", self._fake_own)
        self.p_own.start()

    def tearDown(self):
        self.p_own.stop()
        self.p_data.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _fake_own(pool_items=None):
        pm = {str(it["skuId"]): it for it in (pool_items or [])}
        rows = [
            {
                "skuId": "1001", "skuName": "京鲜生 山东普罗旺斯番茄净重3斤", "shortName": "京鲜生 普罗旺斯番茄 3斤",
                "img": "", "accountKey": "main", "accountLabel": "梓云茶", "accounts": ["梓云茶"],
                "ownQty7d": 120, "ownAmt7d": 1800.0, "ownQty30d": 400, "ownAmt30d": 6000.0,
                "ownPrice": 15.0, "specG": 1500, "terms": ["普罗旺斯番茄", "番茄"],
            },
            {
                "skuId": "1002", "skuName": "沛沛佳 云南土豆5斤", "shortName": "沛沛佳 土豆 5斤",
                "img": "", "accountKey": "acct2", "accountLabel": "沛沛佳", "accounts": ["沛沛佳"],
                "ownQty7d": 45, "ownAmt7d": 450.0, "ownQty30d": 150, "ownAmt30d": 1500.0,
                "ownPrice": 10.0, "specG": 2500, "terms": ["土豆"],
            },
        ]
        for r in rows:
            pi = pm.get(r["skuId"])
            r["inPool"] = bool(pi)
            r["poolSales7d"] = pi["sales7d"] if pi else None
            r["poolPrice"] = pi["pPrice"] if pi else None
            r["poolCate3"] = pi["cate3"] if pi else ""
            r["unitPrice500g"] = pi["unitPrice500g"] if pi else 5.0
        return rows

    def _seed_snapshot(self):
        def _it(sid, name, price, sales, cate3="茄果瓜类", brand="京鲜生", opp=False, erp="erp1"):
            return mc_compete.normalize_item({
                "itemSkuId": sid, "spuId": sid, "skuName": name, "mainBarndnameFull": brand,
                "pPrice": str(price), "opennessMinPrice": price, "stockQtty": 1000 + sales,
                "skuD7DealSaleQtty": sales, "erp": erp, "l2Invite35271": "1" if opp else "",
                "itemFirstCateName": "生鲜", "itemSecondCateName": "蔬菜", "itemThirdCateName": cate3,
            })

        items = [_it("1001", "京鲜生 普罗旺斯番茄净重3斤", 15.0, 150, opp=True)]
        for i in range(1, 70):
            br = "京觅" if i % 2 == 0 else "京鲜生"
            items.append(_it(
                str(2000 + i),
                f"{br} 西红柿净重3斤 第{i}款" if i <= 15 else f"{br} 其他蔬菜净重2斤 第{i}款",
                round(8.0 + (i % 12) * 1.5, 2),
                i * 5,
                cate3="茄果瓜类" if i <= 25 else "根茎类",
                brand=br,
                opp=(i % 5 == 0),
                erp="erpa" if i % 3 == 0 else "erpb",
            ))
        snap = {
            "schema": mc_compete.SCHEMA, "account": "main", "accountLabel": "梓云茶",
            "areaId": 357902, "day": "2026-12-29", "fetchedAt": "2026-12-29T14:47:44",
            "shopName": "蔬菜源头直发京东自营专区", "items": items,
        }
        mc_compete._atomic_write_gz(mc_compete._snapshot_path("main", 357902, "2026-12-29"), snap)

    def test_empty_state_safe_degradation(self):
        blk = mobile_api._compete_summary_block("all")
        self.assertFalse(blk["available"])
        ov = mobile_api._compete_overview_payload(account="all", pool_account="main")
        self.assertTrue(ov["ok"])
        self.assertNotIn("items", ov)
        self.assertEqual(ov["summary"]["total"], 0)
        pl = mobile_api._compete_pool_payload(pool_account="main")
        self.assertTrue(pl["ok"])
        self.assertEqual(pl["rows"], [])
        self.assertFalse(pl["hasMore"])

    def test_overview_match_and_pool_pagination(self):
        self._seed_snapshot()

        # 1. overview 摘要与精简载荷（不含全量 items）
        blk = mobile_api._compete_summary_block("all")
        self.assertTrue(blk["available"])
        self.assertEqual(blk["total"], 70)
        ov = mobile_api._compete_overview_payload(account="main", pool_account="main")
        self.assertTrue(ov["ok"])
        self.assertNotIn("items", ov)
        self.assertEqual(len(ov["ownSkus"]), 1)  # 已按 account=main 过滤
        self.assertEqual(ov["ownSkus"][0]["skuId"], "1001")

        # 2. match 精简载荷：scatter <= 60，topBar <= 9
        mt = mobile_api._compete_match_payload("1001", pool_account="main", limit=10)
        self.assertTrue(mt["ok"])
        self.assertLessEqual(len(mt["scatter"]), 60)
        self.assertLessEqual(len(mt["topBar"]), 9)
        self.assertEqual(len(mt["items"]), 10)
        self.assertGreaterEqual(mt["totalItems"], 15)

        # 3. pool 过滤 / 排序 / 分页
        p1 = mobile_api._compete_pool_payload(pool_account="main", flt="all", sort="sales7d", offset=0, limit=25)
        self.assertEqual(p1["total"], 70)
        self.assertEqual(len(p1["rows"]), 25)
        self.assertTrue(p1["hasMore"])
        self.assertGreaterEqual(p1["rows"][0]["sales7d"], p1["rows"][1]["sales7d"])

        p_hot = mobile_api._compete_pool_payload(pool_account="main", flt="hot", sort="price_asc", offset=0, limit=50)
        self.assertTrue(all(r["sales7d"] >= 100 for r in p_hot["rows"]))
        self.assertLessEqual(p_hot["rows"][0]["pPrice"], p_hot["rows"][1]["pPrice"])

        p_q = mobile_api._compete_pool_payload(pool_account="main", q="西红柿：京觅", cate3="茄果瓜类")
        self.assertGreater(p_q["total"], 0)
        self.assertTrue(all("西红柿" in r["skuName"] and r["brand"] == "京觅" for r in p_q["rows"]))

        p_own = mobile_api._compete_pool_payload(pool_account="main", flt="own")
        self.assertEqual(p_own["total"], 1)
        self.assertEqual(p_own["rows"][0]["skuId"], "1001")

        p_missing = mobile_api._compete_match_payload("999999999", pool_account="main")
        self.assertFalse(p_missing["ok"])


if __name__ == "__main__":
    unittest.main()
