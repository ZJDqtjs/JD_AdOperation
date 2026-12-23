# -*- coding: utf-8 -*-
"""按 SKU 真实成本算保本线（口径测试）。

关键口径（供货方 ERP 接口 /api/open/sku-costs）：
  到手结算价 supply = 京东结算给我们的每件金额（**收入**，已扣点）
  _goodsCost = 我方买货成本（货款）
  单件贡献 = 到手结算价 − 货款 − 运费 − 包材 − 人工
  毛利率   = 单件贡献 ÷ 前台件单价；  保本 ROI = 1 ÷ 毛利率
旧文档把 supply 当成本、又乘一遍 platformRate，会算出负毛利与 999 的保本线 —— 本测试把正确口径钉住。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="jdroi_sku_costs_", dir=str(ROOT / "tmp")))
os.environ["JD_DATA_DIR"] = str(TMP / "data")
os.environ.setdefault("JD_COSTS_URL", "")   # 离线：测试不连供货方成本接口
os.environ["JD_CONFIG_DIR"] = str(TMP / "config")
os.environ["JD_EXCEL_PATH"] = str(TMP / "config" / "missing.xlsx")
os.environ["JD_ENABLE_SCHEDULER"] = "0"
sys.path.insert(0, str(ROOT))

from jd_roi import analyze2 as a  # noqa: E402

FAILS = []


def check(name, got, want, tol=0.011):
    ok = (abs(got - want) <= tol) if isinstance(want, (int, float)) and isinstance(got, (int, float)) \
        else str(got) == str(want)
    print("  [" + ("PASS" if ok else "FAIL") + f"] {name}: got={got} want={want}")
    if not ok:
        FAILS.append(name)


# 全店兜底口径（等价于 Excel 缺失时的内置 COST_MODEL）
M = {"refPrice": 30.0, "product": 18.0, "platform": 1.2, "package": 0.6,
     "shipping": 3.0, "labor": 0.0, "returnRate": 0.05}

COSTS = {
    "default": {"shipping": 5.0, "platformRate": 0.0, "package": 0.0, "labor": 0.0, "returnRate": 0.05},
    "skus": {
        "1001": {"supply": 20.0, "supplyGross": 21.0, "price": None, "shipping": 2.0,
                 "package": 0.5, "labor": 0.5, "platformRate": 0.0476, "returnRate": None,
                 "_goodsCost": 10.0, "_qty": 100.0, "_source": "sale", "_name": "样例A"},
        "1002": {"supply": 12.0, "supplyGross": 12.0, "shipping": 2.0,
                 "_goodsCost": 10.5, "_source": "sale", "_name": "样例B"},
        "1003": {"supply": 8.0, "supplyGross": 8.0, "shipping": 1.0,
                 "_goodsCost": 3.0, "unitsPerSale": 2.0, "_source": "warehouse", "_name": "样例C"},
    },
}


def main() -> int:
    print("[1] supply 是「收入」：贡献 = 到手结算价 − 货款 − 运费 − 包材 − 人工")
    c = a.sku_cost_of("1001", 25.0, M, COSTS, {})
    check("单件贡献 20-10-2-0.5-0.5", c["grossPerOrder"], 7.0)
    check("毛利率 7/25", c["margin"], 0.28)
    check("保本 ROI 25/7", c["breakeven"], 3.57)
    check("放量线 保本×1.25", c["growLine"], 4.46)
    check("前台件单价优先于 ERP price(null)", c["aov"], 25.0)
    check("成本来源", c["costSource"], "erp")
    check("扣点只展示、不再进成本", c["platform"], 1.0)
    # 旧公式（把 supply 当成本 + 再扣 price×platformRate）会得到什么：
    old_cost = 20.0 + 25.0 * 0.0476 + 2.0 + 0.5 + 0.5
    old_margin = (25.0 - old_cost) / 25.0
    check("旧公式毛利率被压到 3%", round(old_margin, 4), 0.0324)
    check("旧公式保本线荒谬（>20，真实 3.57）", round(1 / old_margin, 2) > 20, True)

    print("[2] 未命中接口 → 回落全店口径，报表据此标 *")
    f = a.sku_cost_of("9999", 25.0, M, COSTS, {})
    check("成本来源", f["costSource"], "store")
    check("回落毛利率", f["margin"], a.global_margin(M))
    check("回落保本线", f["breakeven"], round(1 / a.global_margin(M), 2))

    print("[3] 到手结算价低于成本 = 卖一件亏一件：保本线 0 是「有意义」，不能被当成空值回落")
    # 1002 只有 supply/shipping/_goodsCost，包材按「全店模型 0.6 → default 0」的顺序回落
    z = a.sku_cost_of("1002", 20.0, M, COSTS, {})
    check("贡献为负 12-10.5-2-0.6", z["grossPerOrder"], -1.1)
    check("包材回落全店模型", z["package"], 0.6)
    check("保本线为 0", z["breakeven"], 0.0)
    row = {"skuId": "1002", "costSource": "erp", "costParams": z, "breakeven": 0.0, "growLine": 0.0,
           "wins": {k: {"cost": 100.0, "roi": 5.0, "amt": 500.0} for k in a.WKEYS},
           "est": {k: {"netProfit": 100.0} for k in a.WKEYS}}
    check("分层 = 严重亏损", a._verdict(row)["tier"], "严重亏损")
    row2 = dict(row, costSource="store", breakeven=a.BREAKEVEN_FLAT, growLine=a.BREAKEVEN_FLAT * 1.25)
    check("同一条数据按全店线则不算结构性亏损", a._verdict(row2)["tier"], "放大")

    print("[4] 单位换算：接口 unitsPerSale 优先于手工表，两者都没有按 1:1")
    u = a.sku_cost_of("1003", 20.0, M, COSTS, {"1003": 3.0})
    check("到手结算价 ×2（接口值优先）", u["supply"], 16.0)
    check("货款 ×2", u["productCost"], 6.0)
    check("贡献 ×2 = 16-6-2-1.2（包材回落全店 0.6）", u["grossPerOrder"], 6.8)
    check("换算来源", u["unitFactorSource"], "erp")
    m = a.sku_cost_of("1001", 25.0, M, COSTS, {"1001": 2.0})
    check("手工表生效", m["unitFactor"], 2.0)
    check("手工来源", m["unitFactorSource"], "manual")
    n = a.sku_cost_of("1001", 25.0, M, COSTS, {})
    check("默认 1:1", n["unitFactor"], 1.0)
    check("默认来源", n["unitFactorSource"], "assumed")

    print("[5] 整店一条线用「成交额加权」，不是算术平均")
    be, mg = a.blended_breakeven([{"amt": 1000.0, "margin": 0.5}, {"amt": 1000.0, "margin": 0.1}])
    check("加权毛利率", mg, 0.3)
    check("加权保本线", be, 3.33)
    be2, _ = a.blended_breakeven([{"amt": 3000.0, "margin": 0.5}, {"amt": 100.0, "margin": 0.1}])
    check("高毛利占大头时接近 2.00", be2, 2.05)
    check("空篮子退回全店线", a.blended_breakeven([])[0], round(1 / a.global_margin(a.COST_MODEL), 2))

    print("[6] 覆盖率统计：报表必须说清「多少钱是按真实成本判的」，以及成交额里我们真正到手多少")
    def mk(sid, cost, src, be, warn=None):
        cp = {"unitWarn": warn} if warn else {}
        if src == "erp":
            cp.update({"settleRate": 0.8, "margin": 0.28})
        return {"skuId": sid, "name": sid, "costSource": src, "breakeven": be,
                "grossPerOrder": be, "costParams": cp,
                "wins": {k: {"cost": 0.0, "roi": 0.0, "amt": 0.0, "szAmt": 0.0} for k in a.WKEYS},
                "est": {k: {"netProfit": 0.0} for k in a.WKEYS}}
    s = [mk("1001", 200.0, "erp", 3.5), mk("1002", 50.0, "erp", 0.0),
         mk("9999", 100.0, "store", 3.3), mk("1004", 50.0, "erp", 2.0, warn="到手结算价≥前台件单价")]
    for x, c, g in zip(s, (200.0, 50.0, 100.0, 50.0), (1000.0, 250.0, 500.0, 250.0)):
        x["wins"]["w2"]["cost"] = c
        x["wins"]["w2"]["szAmt"] = g        # 前台成交额（商智）
    cov = a._cost_coverage(s, COSTS)
    check("命中数", cov["skuErp"], 3)
    check("真实成本花费", cov["costErp"], 300.0)
    check("本期总花费", cov["costTotal"], 400.0)
    check("覆盖率", cov["costShare"], 75.0)
    check("前台成交额（只算命中 ERP 的）", cov["gmvErp"], 1500.0)
    check("到手结算价合计 = ×0.8", cov["settleAmt"], 1200.0)
    check("到手率", cov["settleRate"], 0.8)
    check("到手结算口径保本 = 1200/(1500×0.28)", cov["breakevenSettle"], 2.86)
    check("结构性亏损 1 个", len(cov["negativeMargin"]), 1)
    check("口径待确认 1 个", len(cov["unitWarn"]), 1)
    check("未接入清单只 1 个", [x["skuId"] for x in cov["missing"]], ["9999"])
    check("ERP 内 SKU 总数", cov["skusInErp"], 3)

    print("[8] 前台件单价 ≠ 到手结算价：两个口径分开算，判定只用前者")
    c8 = a.sku_cost_of("1001", 25.0, M, COSTS, {})      # 前台件单价 25 元，到手结算价 20 元，贡献 7 元
    check("到手率 = 20/25", c8["settleRate"], 0.8)
    check("占到手结算价毛利率 = 7/20（ERP 里那个 _marginRate 口径）", c8["marginSettle"], 0.35)
    check("到手结算口径保本 = 20/7", c8["breakevenSettle"], 2.86)
    check("两条线只差一个到手率", round(c8["breakeven"] * c8["settleRate"], 2), c8["breakevenSettle"])
    # 广告 ROI = 3.0：按到手结算口径(2.86)像打平，按前台口径(3.57)其实在亏。
    # 京准通报的 ROI 分子是前台成交额 ⇒ 绝不能判成「达标」，只能落到止损/严重亏损。
    def mkrow(net):
        return {"skuId": "1001", "costSource": "erp", "costParams": c8,
                "breakeven": c8["breakeven"], "growLine": c8["growLine"],
                "wins": {k: {"cost": 100.0 if k == "w2" else 0.0, "roi": 3.0, "amt": 300.0} for k in a.WKEYS},
                "est": {k: {"netProfit": net} for k in a.WKEYS}}
    check("ROI 3.0 + 净利为负 → 严重亏损（不是「已达标」）", a._verdict(mkrow(-16.0))["tier"], "严重亏损")
    check("ROI 3.0 + 净利为正 → 止损（仍低于前台口径保本 3.57）", a._verdict(mkrow(20.0))["tier"], "止损")
    check("回落口径没到手结算价（不误显示 0 到手率）",
          a.sku_cost_of("9999", 25.0, M, COSTS, {})["settleRate"], 0.0)

    # [9] 成本行规格校验：ERP 商品编码挂错时不能拿别人的成本算保本
    print("\n[9] 成本行按规格校验（ERP 编码挂错 / 同名不同写法）")
    costs2 = {"default": {"shipping": 5.0, "package": 0.0, "labor": 0.0, "returnRate": 0.05},
              "skus": {
                  # 2斤黑牛肝菌的编码被挂成 250g 香蕈菌（真实事故）
                  "2001": {"supply": 19.81, "supplyGross": 20.34, "shipping": 3.23,
                           "package": 3.03, "labor": 0.8, "_goodsCost": 9.92,
                           "_qty": 0.0, "_source": "sale", "_name": "新鲜香蕈菌250g"},
                  # 同商品的 1000g 行，应被按规格找回来
                  "2002": {"supply": 54.52, "supplyGross": 56.0, "shipping": 3.83,
                           "package": 2.2, "labor": 0.8, "_goodsCost": 38.0,
                           "_qty": 113.0, "_source": "sale", "_name": "新鲜黑牛肝菌1000g"},
                  # 同一商品、名称写法不同（比名称会误伤，必须能用）
                  "2003": {"supply": 33.12, "supplyGross": 34.0, "shipping": 3.41,
                           "package": 1.85, "labor": 0.7, "_goodsCost": 19.0,
                           "_qty": 296.0, "_source": "sale", "_name": "京鲜生七彩花生2斤"},
              }}
    c9 = a.sku_cost_of("2001", 59.9, M, costs2, {}, "京鲜生精选 黑牛肝菌 净重2斤")
    check("挂错行 → 按规格改用 1000g 行", c9["costMatch"], "2002")
    check("改用后保本 = 59.9/(54.52−38−3.83−2.2−0.8)", c9["breakeven"], 6.18)
    check("挂错行有 costWarn", "规格不符" in (c9["costWarn"] or ""), True)
    c9b = a.sku_cost_of("2003", 38.15, M, costs2, {}, "京鲜生云南干七彩花生净重2斤")
    check("同规格、名称写法不同 → 照常采用", c9b["costMatch"], "2003")
    check("同规格不产生提示", c9b["costWarn"], "")
    c9c = a.sku_cost_of("2002", 40.0, M, costs2, {}, "京鲜生天麻 单果60g+ 净重3斤")
    check("规格不符且无同规格行 → 回落全店口径", c9c["costSource"], "store")
    check("回落时保留原因", "规格不符" in (c9c["costWarn"] or ""), True)

    # [10] ERP 新接口：直接返回单件毛利 unitProfit / 区间毛利 periodProfit / _period / _priceDate
    print("\n[10] ERP 新接口 unitProfit 优先（压过脏运费/包材的旧公式）")
    costs_up = {"default": {"shipping": 5.0, "package": 0.0, "labor": 0.0, "returnRate": 0.05},
                "skus": {
                    "3001": {"supply": 18.47, "supplyGross": 19.0, "shipping": 90.82,
                             "package": 0.6, "labor": 0.4, "_goodsCost": 10.0,
                             "unitProfit": 6.6, "periodProfit": 1026.0, "_period": "range",
                             "_qty": 300.0, "_priceDate": "2026-12-30",
                             "_source": "sale", "_name": "样例UP"},
                    "3002": {"supply": 20.0, "supplyGross": 21.0, "shipping": 1.0,
                             "_goodsCost": 10.0, "unitProfit": 0.0, "_period": "spec",
                             "_source": "warehouse", "_name": "样例ZERO"},
                    "3003": {"supply": 20.0, "supplyGross": 21.0, "shipping": 1.0,
                             "_goodsCost": 10.0, "unitProfit": 6.6, "unitsPerSale": 2.0,
                             "_period": "range", "_source": "sale", "_name": "样例UNIT"},
                }}
    cu1 = a.sku_cost_of("3001", 25.0, M, costs_up, {})
    check("单件毛利 = unitProfit 6.6（不被 shipping=90.8 带成负数）", cu1["grossPerOrder"], 6.6)
    check("unitProfit 透传", cu1["unitProfit"], 6.6)
    check("profitSource", cu1["profitSource"], "erp-unitProfit")
    check("periodProfit 透传", cu1["periodProfit"], 1026.0)
    check("costPeriod 透传", cu1["costPeriod"], "range")
    check("priceDate 透传", cu1["priceDate"], "2026-12-30")
    check("保本 = 25/6.6", cu1["breakeven"], round(25 / 6.6, 2))
    cu0 = a.sku_cost_of("3002", 25.0, M, costs_up, {})
    check("unitProfit=0 有效（不当作缺失回退旧公式）", cu0["grossPerOrder"], 0.0)
    check("unitProfit=0 → 保本 0", cu0["breakeven"], 0.0)
    check("spec 口径透传", cu0["costPeriod"], "spec")
    cuz = a.sku_cost_of("3003", 50.0, M, costs_up, {})
    check("unitProfit 随单位换算 ×2", cuz["grossPerOrder"], 13.2)

    print("\n[11] 新接口口径统计（unitProfitCount / _period 分布 / sku_missing）与 settings 辅助")
    s11 = [mk("1001", 100.0, "erp", 3.5), mk("1002", 50.0, "erp", 4.0)]
    s11[0]["costParams"].update({"profitSource": "erp-unitProfit", "costPeriod": "range"})
    s11[1]["costParams"].update({"profitSource": "erp-formula", "costPeriod": "all"})
    cov11 = a._cost_coverage(
        s11, {"skus": {"1001": {}, "1002": {}}, "meta": {"sku_missing": ["8888"]}})
    check("unitProfit 计数", cov11["unitProfitCount"], 1)
    check("_period range 计数", cov11["periodCounts"]["range"], 1)
    check("_period all 计数", cov11["periodCounts"]["all"], 1)
    check("skuMissing 透传", cov11["skuMissing"], ["8888"])
    from jd_roi import settings as st
    check("_norm_cost_skus 逗号/空格/中文逗号", st._norm_cost_skus("a, b，c  a"), ["a", "b", "c"])
    check("costs_missing_skus 读 meta.sku_missing",
          st.costs_missing_skus({"meta": {"sku_missing": ["9"]}}), ["9"])

    print("\n[12] _verdict 证据带 CPA vs 单均毛利")
    row_cpa = {"skuId": "1001", "costSource": "erp", "costParams": c8,
               "breakeven": c8["breakeven"], "growLine": c8["growLine"],
               "wins": {**{k: {"cost": 0.0, "roi": 0.0, "amt": 0.0} for k in a.WKEYS},
                        "w2": {"cost": 100.0, "roi": 3.0, "amt": 300.0, "cpa": 12.5}},
               "est": {**{k: {"netProfit": 0.0} for k in a.WKEYS},
                       "w2": {"netProfit": -16.0, "grossPerOrder": 9.0}}}
    check("reason 含 CPA 对比", "CPA ¥12.50 vs 单均毛利 ¥9.00" in a._verdict(row_cpa)["reason"], True)

    print("\n" + ("ALL GREEN" if not FAILS else "FAILURES: " + ", ".join(FAILS)))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    _code = main()
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(_code)
