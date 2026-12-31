# -*- coding: utf-8 -*-
"""单元测试：jd_roi.mc_compete（URL 解析 / 规格解析 / 同义词匹配 / 快照差值 / 锁定排除 / Excel 导出）。"""
from __future__ import annotations

import io
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl

from jd_roi import mc_compete, settings


class TestMcCompete(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mc_compete_test_"))
        self.p_data = mock.patch.object(settings, "DATA_DIR", self.tmp)
        self.p_data.start()
        self.p_own = mock.patch.object(mc_compete, "list_own_skus", self._fake_own_skus)
        self.p_own.start()

    def tearDown(self):
        self.p_own.stop()
        self.p_data.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _fake_own_skus(pool_items=None):
        pool_map = {str(it.get("skuId")): it for it in (pool_items or [])}
        own_base = [
            {
                "skuId": "1001", "skuName": "京鲜生 山东普罗旺斯番茄净重3斤中大果125g+ 沙瓤水果西红柿源头直发",
                "shortName": "京鲜生 普罗旺斯番茄 3斤", "img": "", "accountKey": "main",
                "accountLabel": "梓云茶", "accounts": ["梓云茶"], "ownQty7d": 120,
                "ownAmt7d": 1800.0, "ownQty30d": 500, "ownAmt30d": 7500.0, "ownPrice": 15.0,
                "specG": 1500, "terms": mc_compete.extract_product_terms(
                    "京鲜生 山东普罗旺斯番茄净重3斤中大果125g+ 沙瓤水果西红柿源头直发"
                ),
            },
            {
                "skuId": "1002", "skuName": "京鲜生 山东黄萝卜 净重3斤 单果100g+ 源头直发",
                "shortName": "京鲜生 黄萝卜 3斤", "img": "", "accountKey": "acct3",
                "accountLabel": "蛇吞象蔬菜", "accounts": ["蛇吞象蔬菜"], "ownQty7d": 30,
                "ownAmt7d": 297.0, "ownQty30d": 90, "ownAmt30d": 891.0, "ownPrice": 9.9,
                "specG": 1500, "terms": mc_compete.extract_product_terms(
                    "京鲜生 山东黄萝卜 净重3斤 单果100g+ 源头直发"
                ),
            },
        ]
        for item in own_base:
            pi = pool_map.get(item["skuId"])
            if pi:
                item.update({
                    "inPool": True, "poolSales7d": pi["sales7d"], "poolPrice": pi["pPrice"],
                    "poolMinPrice": pi["minPrice"], "poolLow30d": pi["lowPrice30d"],
                    "poolStock": pi["stock"], "poolCate3": pi["cate3"], "poolBrand": pi["brand"],
                    "poolErp": pi["erp"], "poolOpportunity": pi["opportunity"],
                    "unitPrice500g": pi["unitPrice500g"],
                })
            else:
                item.update({
                    "inPool": False, "poolSales7d": None, "poolPrice": None,
                    "poolCate3": "", "unitPrice500g": 5.0,
                })
        return own_base

    def test_parse_mc_url_and_config(self):
        url = ("https://mc.jd.com/shopAdmin/industry/detail/101682440"
               "?areaId=357902&activityId=101682440&tabType=2&venderId=1000475162")
        parsed = mc_compete.parse_mc_url(url)
        self.assertEqual(parsed["activityId"], 101682440)
        self.assertEqual(parsed["areaId"], 357902)
        self.assertEqual(parsed["venderId"], "1000475162")

        cfg = mc_compete.save_config({
            "sourceUrl": "https://mc.jd.com/shopAdmin/industry/detail/999?areaId=88888&tabType=2",
            "duration": "15天",
            "startTime": "10:00:00",
        })
        self.assertEqual(cfg["activityId"], 999)
        self.assertEqual(cfg["areaId"], 88888)
        self.assertEqual(cfg["duration"], "15天")
        self.assertEqual(cfg["startTime"], "10:00:00")
        loaded = mc_compete.get_config()
        self.assertEqual(loaded["areaId"], 88888)

    def test_parse_spec_grams(self):
        self.assertEqual(mc_compete.parse_spec_grams("京鲜生山东黄萝卜 净重3斤 单果100g+ 源头直发"), 1500)
        self.assertEqual(mc_compete.parse_spec_grams("云南新鲜西兰苔 加冰净重2.5斤"), 1250)
        self.assertEqual(mc_compete.parse_spec_grams("冷冻细薯条 2kg/袋 空气炸锅"), 2000)
        self.assertEqual(mc_compete.parse_spec_grams("甜玉米粒 500g*2 沙拉轻食"), 1000)
        self.assertEqual(mc_compete.parse_spec_grams("黑牛肝菌 2袋*250克 礼盒"), 500)
        self.assertIsNone(mc_compete.parse_spec_grams("单果100g+ 新鲜水果"))

    def test_parse_applied_supplier_and_normalize(self):
        reason = ("您的商品:100444181796 在当前收品池下，已由报名人：1000475162:成都嘉木丰盈"
                  "进行过报名（报名id：3014601299），报名的时间不能重叠。")
        self.assertEqual(mc_compete.parse_applied_supplier(reason), "成都嘉木丰盈")
        raw = {
            "itemSkuId": "100442783104", "spuId": "100442783104",
            "skuName": "京鲜生 山东普罗旺斯番茄净重3斤中大果125g+ 源头直发",
            "mainBarndnameFull": "京鲜生", "pPrice": "12.90", "opennessMinPrice": 12.9,
            "table_l02MinPrice3031430": 11.9, "stockQtty": 2100, "skuD7DealSaleQtty": 350,
            "erp": "lichen179", "l2Invite35271": "1",
            "itemFirstCateName": "生鲜", "itemSecondCateName": "蔬菜", "itemThirdCateName": "根茎类",
            "pictureUrl": "jfs/t1/123/abc.jpg", "appliedStatus": 1, "appliedReason": reason,
        }
        it = mc_compete.normalize_item(raw)
        self.assertEqual(it["skuId"], "100442783104")
        self.assertEqual(it["specG"], 1500)
        self.assertAlmostEqual(it["unitPrice500g"], 4.30, places=2)
        self.assertAlmostEqual(it["estGmv7d"], 4515.0, places=1)
        self.assertAlmostEqual(it["stockDays"], 42.0, places=1)
        self.assertTrue(it["opportunity"])
        self.assertEqual(it["appliedSupplier"], "成都嘉木丰盈")
        self.assertTrue(it["img"].startswith("https://img10.360buyimg.com/n7/jfs/"))

    def test_extract_terms_and_synonyms(self):
        t_tomato = mc_compete.extract_product_terms("京鲜生 山东普罗旺斯番茄净重3斤")
        self.assertEqual(t_tomato, ["普罗旺斯番茄"])
        t_yam = mc_compete.extract_product_terms("京觅精选云南红薯榴莲蜜薯净重5斤")
        self.assertEqual(t_yam, ["红薯"])
        t_thumb = mc_compete.extract_product_terms("京鲜生精选西双版纳拇指玉米净重2斤")
        self.assertEqual(t_thumb, ["拇指玉米"])
        t_broc = mc_compete.extract_product_terms("云南新鲜西兰苔 加冰净重2.5斤")
        self.assertEqual(t_broc, ["西兰苔"])
        # 非品名垃圾词不得再被抽出
        self.assertEqual(mc_compete.extract_product_terms("京鲜生精选磨皮去芯莲子 一级500g 软糯易煮煲汤食材"), ["莲子"])
        self.assertEqual(mc_compete.extract_product_terms("京鲜生精选云南五指毛桃250g 干货煲汤五爪龙根汤料"), ["五指毛桃"])
        self.assertEqual(mc_compete.extract_product_terms("京鲜生精选云南昭通小草坝天麻 净重2斤大果现挖滋补煲汤"), ["天麻"])
        self.assertEqual(mc_compete.extract_product_terms("京鲜生·精选 广西荔浦马蹄净重5斤特大果13-18个/斤"), ["马蹄"])
        self.assertIn("西红柿", mc_compete.expand_synonyms("番茄"))
        self.assertIn("地瓜", mc_compete.expand_synonyms("蜜薯"))

    def test_gift_clause_head_isolation_and_tier_ranking(self):
        # 1) 赠品子句剥离（保留送礼/送长辈）
        self.assertNotIn("花生", mc_compete._strip_gift_clauses(
            "京鲜生精选 广东沙地贝贝南瓜 净5斤 随单送花生米(共10小包)源头直发"
        ))
        self.assertIn("送长辈", mc_compete._strip_gift_clauses(
            "京觅精选鸣门金时富硒沙地瓜礼盒装送长辈 净重5斤"
        ))
        self.assertEqual(
            mc_compete.classify_product("京鲜生云南串收番茄送进口白拇指黄瓜到手400g*2盒")["canonical"],
            "圣女果",
        )
        # 2) 主体区与用途/搭配后缀隔离
        self.assertEqual(
            mc_compete.classify_product("京鲜生·甄选 麦门同款土豆净重5斤单果100g+ 炸薯条薯片")["canonical"],
            "土豆",
        )
        self.assertEqual(
            mc_compete.classify_product("京鲜生精选 椴木小银耳1斤 干货易泡发煮银耳莲子桂圆百合羹")["canonical"],
            "银耳",
        )
        self.assertEqual(
            mc_compete.classify_product("京鲜生精选七彩菌汤包净重80g云南特产菌菇干货羊肚菌牛肝菌")["canonical"],
            "菌汤包",
        )
        self.assertEqual(
            mc_compete.classify_product("京鲜生精选云南新鲜金耳菌净重500g 刺身山珍银耳木耳煲汤食材")["canonical"],
            "金耳菌",
        )
        self.assertEqual(
            mc_compete.classify_product("京鲜生精选四神汤200g茯苓莲子山药芡实呵护脾胃")["canonical"],
            "四神汤",
        )
        # 3) 独立品类隔离与板栗薯修正
        self.assertEqual(mc_compete.classify_product("京鲜生精选文玩小南瓜2个装")["canonical"], "文玩南瓜")
        self.assertEqual(mc_compete.classify_product("京鲜生云南树番茄净重1.8斤")["canonical"], "树番茄")
        self.assertEqual(mc_compete.classify_product("京鲜生精选云南红菜苔1.5斤")["canonical"], "红菜苔")
        self.assertEqual(mc_compete.classify_product("京鲜生甄选 云南版纳紫拇指小玉米净重500g 甜糯玉米棒")["canonical"], "拇指玉米")
        self.assertEqual(mc_compete.classify_product("京鲜生精选山东金乡新鲜即食蒜米净重100g")["canonical"], "蒜米")
        self.assertEqual(mc_compete.classify_product("沛沛佳云南姬松茸250g")["canonical"], "姬松茸")
        self.assertEqual(mc_compete.classify_product("京鲜生&好手指海南沙地板栗薯净重4.5斤")["canonical"], "红薯")

        # 4) 双向匹配：花生绝不命中贝贝南瓜（自动 + 手动），生花生 Tier 2 排在熟花生 Tier 1 前面
        def _it(sid, name, price, sales, cate3="根茎类"):
            return mc_compete.normalize_item({
                "itemSkuId": sid, "spuId": sid, "skuName": name, "mainBarndnameFull": "京鲜生",
                "pPrice": str(price), "opennessMinPrice": price, "stockQtty": 500,
                "skuD7DealSaleQtty": sales, "erp": "erp1", "l2Invite35271": "",
                "itemFirstCateName": "生鲜", "itemSecondCateName": "蔬菜", "itemThirdCateName": cate3,
            })

        snap = {
            "schema": mc_compete.SCHEMA, "account": "main", "accountLabel": "梓云茶",
            "areaId": 357902, "day": "2026-12-29", "fetchedAt": "2026-12-29T10:00:00",
            "items": [
                _it("3001", "京鲜生精选云南新鲜七彩花生 净重2斤 新鲜现挖带泥湿花生", 19.9, 100),
                _it("3002", "京鲜生精选 广东沙地贝贝南瓜 净5斤 随单送花生米(共10小包)源头直发", 24.9, 999, "茄果瓜类"),
                _it("3003", "京鲜生精选云南七彩咸干花生500g*2袋下酒菜炒货", 29.9, 500, "半加工蔬菜"),
                _it("3004", "京觅精选山东生花生米 净重2斤 生食花生仁", 16.9, 80),
            ],
        }
        mc_compete._atomic_write_gz(mc_compete._snapshot_path("main", 357902, "2026-12-29"), snap)
        res_auto = mc_compete.match_competitors("3001", account="main", day="2026-12-29", area_id=357902)
        ids_auto = [x["skuId"] for x in res_auto["items"]]
        self.assertNotIn("3002", ids_auto)
        self.assertEqual(ids_auto, ["3004", "3003"])  # 生花生(Tier 2,80件) 必须排在 熟花生(Tier 1,500件) 前面
        self.assertEqual(res_auto["items"][0]["matchTier"], 2)
        self.assertEqual(res_auto["items"][1]["matchTier"], 1)
        # 手动输入「花生」仍不得命中赠品花生米的贝贝南瓜
        res_man = mc_compete.match_competitors("3001", account="main", day="2026-12-29", area_id=357902, keywords=["花生"])
        self.assertNotIn("3002", [x["skuId"] for x in res_man["items"]])
        # 5) 细薯条绝不命中生土豆
        snap2 = {
            "schema": mc_compete.SCHEMA, "account": "main", "accountLabel": "梓云茶",
            "areaId": 357902, "day": "2026-12-29", "fetchedAt": "2026-12-29T10:00:00",
            "items": [
                _it("4001", "京鲜生精选1/4冷冻细薯条油炸半成品 2kg/袋 空气炸锅", 29.9, 200),
                _it("4002", "京鲜生·甄选 麦门同款土豆净重5斤单果100g+ 炸薯条薯片", 15.9, 800),
            ],
        }
        mc_compete._atomic_write_gz(mc_compete._snapshot_path("main", 357902, "2026-12-29"), snap2)
        res_fry = mc_compete.match_competitors("4001", account="main", day="2026-12-29", area_id=357902)
        self.assertEqual(res_fry["items"], [])
        res_fry_man = mc_compete.match_competitors("4001", account="main", day="2026-12-29", area_id=357902, keywords=["薯条"])
        self.assertEqual(res_fry_man["items"], [])

    def test_snapshot_delta_match_and_custom(self):
        # 写入两天快照：2026-12-28 与 2026-12-29
        def _item(sid, name, price, sales, cate3="茄果类", brand="京鲜生", opp=False):
            return mc_compete.normalize_item({
                "itemSkuId": sid, "spuId": sid, "skuName": name, "mainBarndnameFull": brand,
                "pPrice": str(price), "opennessMinPrice": price, "stockQtty": 1000,
                "skuD7DealSaleQtty": sales, "erp": "erptest", "l2Invite35271": "1" if opp else "",
                "itemFirstCateName": "生鲜", "itemSecondCateName": "蔬菜", "itemThirdCateName": cate3,
            })

        prev_snap = {
            "schema": mc_compete.SCHEMA, "account": "main", "accountLabel": "梓云茶",
            "areaId": 357902, "day": "2026-12-28", "fetchedAt": "2026-12-28T10:00:00",
            "items": [
                _item("1001", "京鲜生 普罗旺斯番茄净重3斤", 15.0, 100),
                _item("2001", "京觅 沙瓤西红柿净重3斤 山东产地", 12.0, 200, brand="京觅", opp=True),
                _item("2002", "普通大番茄净重5斤", 20.0, 80, brand="其他"),
                _item("1002", "京鲜生 山东黄萝卜 净重3斤", 9.9, 50, cate3="根茎类"),
            ],
        }
        cur_snap = {
            "schema": mc_compete.SCHEMA, "account": "main", "accountLabel": "梓云茶",
            "areaId": 357902, "day": "2026-12-29", "fetchedAt": "2026-12-29T10:00:00",
            "items": [
                _item("1001", "京鲜生 普罗旺斯番茄净重3斤", 15.0, 130),
                _item("2001", "京觅 沙瓤西红柿净重3斤 山东产地", 11.5, 260, brand="京觅", opp=True),
                _item("2002", "普通大番茄净重5斤", 20.0, 90, brand="其他"),
                _item("1002", "京鲜生 山东黄萝卜 净重3斤", 9.9, 60, cate3="根茎类"),
            ],
        }
        mc_compete._atomic_write_gz(mc_compete._snapshot_path("main", 357902, "2026-12-28"), prev_snap)
        mc_compete._atomic_write_gz(mc_compete._snapshot_path("main", 357902, "2026-12-29"), cur_snap)

        res = mc_compete.match_competitors("1001", account="main", day="2026-12-29", area_id=357902)
        self.assertTrue(res["ok"])
        comp_ids = [x["skuId"] for x in res["items"]]
        # 2001 通过同义词 西红柿 命中番茄，2002 直接命中番茄，1002 黄萝卜不应混入
        self.assertIn("2001", comp_ids)
        self.assertIn("2002", comp_ids)
        self.assertNotIn("1002", comp_ids)
        # 2001 销量变化应为 +60，价格变化 -0.5
        c2001 = next(x for x in res["items"] if x["skuId"] == "2001")
        self.assertEqual(c2001["salesDelta"], 60)
        self.assertAlmostEqual(c2001["priceDelta"], -0.5, places=2)
        # 排名：2001(260) > 1001(130) > 2002(90) -> ownRank = 2
        self.assertEqual(res["kpi"]["ownRank"], 2)
        self.assertEqual(res["kpi"]["compTotalSales"], 350)
        self.assertEqual(len(c2001["history"]), 2)

        # 测试锁定 1002 & 排除 2002
        mc_compete.update_custom_match("1001", action="pin", comp_sku="1002")
        mc_compete.update_custom_match("1001", action="exclude", comp_sku="2002")
        res2 = mc_compete.match_competitors("1001", account="main", day="2026-12-29", area_id=357902)
        ids2 = [x["skuId"] for x in res2["items"]]
        self.assertEqual(ids2[0], "1002")  # 锁定置顶
        self.assertNotIn("2002", ids2)     # 已排除

        # 测试 Excel 导出
        xlsx_bytes = mc_compete.export_xlsx(res2["items"], title="对标导出", mode="match")
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True)
        ws = wb[wb.sheetnames[0]]
        rows = list(ws.iter_rows(values_only=True))
        self.assertEqual(len(rows), 1 + len(res2["items"]))
        wb.close()

        # 测试缓存清单与删除
        entries = mc_compete.cache_entries()
        self.assertEqual(len(entries), 2)
        del_res = mc_compete.delete_cache("main", "2026-12-28", "2026-12-28")
        self.assertTrue(del_res["ok"])
        self.assertEqual(len(mc_compete.cache_entries()), 1)


if __name__ == "__main__":
    unittest.main()
