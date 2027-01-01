# -*- coding: utf-8 -*-
"""移动端 POP 订单与 Web 统计口径对账，使用虚构缓存。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jd_roi import dailystore as ds, mobile_api, pop_orders, settings


class MobilePopOrdersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.accounts = [{"key": "a", "label": "测试甲", "purposes": ["pop"]},
                         {"key": "b", "label": "测试乙", "purposes": ["pop"]}]
        for p in (patch.object(settings, "DAILY_DIR", Path(self.tmp.name)),
                  patch.object(settings, "ACCOUNTS", self.accounts),
                  patch.object(settings, "order_accounts", return_value=self.accounts),
                  patch.object(pop_orders, "load_consignees", return_value={})):
            p.start()
            self.addCleanup(p.stop)
        def order(oid, when, status, items):
            return {"orderId": oid, "orderTime": when, "status": status, "amount": 12.5,
                    "skuTotalNum": len(items), "consName": "私密姓名", "consPhone": "私密电话",
                    "consAddress": "私密地址", "userPin": "私密账号", "items": [
                        {"skuId": sku, "name": name, "num": 1, "jdPrice": 5} for sku, name in items]}
        tomato, potato = ("500", "番茄3斤"), ("600", "土豆5斤")
        ds.save_day("a", "2026-12-01", pop_orders.KIND, {"rows": [
            order("100", "2026-12-01 15:59:59", "已取消", [tomato]),
            order("101", "2026-12-01 16:00:00", "待出库", [tomato, potato])]})
        ds.save_day("a", "2026-12-02", pop_orders.KIND, {"rows": [
            order("102", "2026-12-02 15:59:59", "已完成", [tomato]),
            order("103", "2026-12-02 16:00:01", "待出库", [potato])]})
        ds.save_day("b", "2026-12-02", pop_orders.KIND, {"rows": [
            order("201", "2026-12-02 12:00:00", "待出库", [potato])]})
        app = FastAPI()
        mobile_api.register(app)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def query(self, **kwargs):
        return self.client.get("/api/mobile/pop/orders", params={
            "start": "2026-12-01", "end": "2026-12-02", **kwargs})

    def test_web_parity_and_default_account(self):
        web = pop_orders.summary("2026-12-01", "2026-12-02", key="a",
                                 start_time="16:00:00", end_time="16:00:00")
        res = self.query(details=True, limit=1)
        data = res.json()
        self.assertEqual(res.headers["cache-control"], "no-store")
        self.assertEqual(data["account"], "a")
        self.assertEqual(data["totals"]["orders"], 2)
        self.assertEqual(data["totals"]["orders"], web["totals"]["orders"])
        self.assertEqual(data["products"], web["byProduct"])
        self.assertEqual(data["statuses"], web["byStatus"])
        self.assertTrue(data["hasMore"])
        second = self.query(details=True, limit=1, offset=1).json()
        self.assertNotEqual(data["rows"][0]["orderId"], second["rows"][0]["orderId"])
        self.assertFalse(second["hasMore"])
        self.assertEqual(self.query().json()["rows"], [])
        self.assertNotIn("私密", res.text)

    def test_filters_and_privacy(self):
        with patch.object(pop_orders, "load_consignees", side_effect=AssertionError("private read")):
            data = self.query(account="a", sku="600", details=True).json()
            self.assertEqual(data["total"], 1)
            self.assertEqual(data["rows"][0]["orderId"], "101")
            self.assertEqual(len(data["products"]), 2)
            self.assertEqual(self.query(keyword="私密姓名").json()["total"], 0)
            self.assertEqual(self.query(keyword="500").json()["total"], 2)
            self.assertEqual(self.query(status="已完成").json()["total"], 1)
            self.assertEqual(self.query(account="b").json()["total"], 1)

    def test_invalid_queries_and_empty_accounts(self):
        for args in ({"start": "bad"}, {"end": "2025-01-01"}, {"end": "2028-01-01"},
                     {"account": "unknown"}, {"start_time": "25:00"}):
            self.assertEqual(self.query(**args).status_code, 400)
        with patch.object(settings, "order_accounts", return_value=[]):
            self.assertEqual(self.query().json()["products"], [])

    def test_status_excludes_job_log(self):
        with patch.object(pop_orders, "status", return_value={
                "running": True, "message": "抓取中", "log": ["私密日志"]}):
            res = self.client.get("/api/mobile/pop/status")
        self.assertTrue(res.json()["running"])
        self.assertNotIn("私密日志", res.text)
        self.assertEqual(res.headers["cache-control"], "no-store")


if __name__ == "__main__":
    unittest.main()
