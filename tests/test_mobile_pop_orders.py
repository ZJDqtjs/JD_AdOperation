# -*- coding: utf-8 -*-
"""移动端 POP 订单查询使用虚构缓存，不访问商家后台。"""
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
        self.day = "2026-12-01"
        for key, oid, status in (("a", "101", "待出库"), ("b", "102", "已完成")):
            ds.save_day(key, self.day, pop_orders.KIND, {"rows": [{
                "orderId": oid, "orderTime": self.day + " 12:00:00",
                "status": status, "amount": 12.5, "skuTotalNum": 2,
                "consName": "私密姓名", "consPhone": "私密电话",
                "consAddress": "私密地址", "userPin": "私密账号",
                "items": [{"skuId": "500", "name": "番茄", "num": 2}],
            }]})
        app = FastAPI()
        mobile_api.register(app)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def query(self, **kwargs):
        return self.client.get("/api/mobile/pop/orders", params={
            "start": self.day, "end": self.day, **kwargs})

    def test_pagination_and_privacy(self):
        res = self.query(limit=1)
        self.assertEqual(res.headers["cache-control"], "no-store")
        data = res.json()
        self.assertEqual(data["total"], 2)
        self.assertTrue(data["hasMore"])
        self.assertEqual(data["totals"]["amount"], 25)
        self.assertNotIn("私密", res.text)
        self.assertNotIn("consPhone", res.text)
        second = self.query(limit=1, offset=1).json()
        self.assertNotEqual(data["rows"][0]["orderId"], second["rows"][0]["orderId"])
        self.assertFalse(second["hasMore"])

    def test_filters_and_missing_days(self):
        data = self.query(account="a", keyword="番茄", status="待出库",
                          end="2026-12-02").json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["rows"][0]["accountLabel"], "测试甲")
        self.assertEqual(data["missingDays"], ["2026-12-02"])
        self.assertEqual(data["missingAccounts"][0]["key"], "a")
        self.assertEqual(self.query(keyword="私密姓名").json()["total"], 0)
        self.assertEqual(self.query(keyword="500").json()["total"], 2)
        self.assertEqual(self.query(status="待出库").json()["statuses"].__len__(), 2)

    def test_invalid_queries(self):
        for args in ({"start": "bad"}, {"end": "2025-01-01"},
                     {"end": "2028-01-01"}, {"account": "unknown"}):
            self.assertEqual(self.query(**args).status_code, 400)

    def test_no_accounts(self):
        with patch.object(settings, "order_accounts", return_value=[]):
            data = self.query().json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["accounts"], [])
        self.assertEqual(data["rows"], [])

    def test_status_excludes_job_log(self):
        with patch.object(pop_orders, "status", return_value={
                "running": True, "message": "抓取中", "log": ["私密日志"]}):
            res = self.client.get("/api/mobile/pop/status")
        self.assertTrue(res.json()["running"])
        self.assertNotIn("私密日志", res.text)
        self.assertEqual(res.headers["cache-control"], "no-store")


if __name__ == "__main__":
    unittest.main()
