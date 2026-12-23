# -*- coding: utf-8 -*-
"""跨账号 · 按 SKU 交叉统计 + 调整操作复盘。

与旧 analyze.py 的区别：
1. **两个账号都参与广告口径**（旧版默认只算账号B，却把主账号商智成交算进渗透率分母，口径错位）
2. **三期对比** w0(前两期) / w1(前一期) / w2(用户所选区间)，区间长度任意
3. **每个 SKU 单独的成本/毛利/保本ROI**（用商智真实客单价 × Excel 成本结构推算）
4. **把京准通「操作日志」与效果变化对齐**，判定每次调整正确/有问题
5. 计划、SKU、搜索词都保留三窗口趋势

输出 data/analysis2.json
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from . import config, industry, settings, store

# ---------------- 窗口定义 ----------------
# 报表固定展示 3 期：w2 = 用户所选区间，w1/w0 = 等长的前两期（用于环比与趋势）
WKEYS = ["w0", "w1", "w2"]
WINDOW_ROLE = {0: "前两期", 1: "前一期", 2: "所选区间"}

# 兼容旧脚本的固定窗口
WINDOWS = [
    ("w0", "2026-09-13", "2026-09-19", "调整前 9/13-9/19"),
    ("w1", "2026-09-20", "2026-09-26", "第一轮调整 9/20-9/26"),
    ("w2", "2026-09-27", "2026-10-03", "9/29大调整后 9/27-10/3"),
]


def windows_for(start: str, end: str) -> list:
    """以 [start,end] 为最后一期，向前生成两个等长窗口。

    返回 [(key, start, end, label), ...]，顺序为 w0(最早) → w2(所选区间)。
    """
    d0 = _dt.date.fromisoformat(start)
    d1 = _dt.date.fromisoformat(end)
    if d1 < d0:
        d0, d1 = d1, d0
    n = (d1 - d0).days + 1
    out = []
    for idx, back in enumerate((2, 1, 0)):
        s = d0 - _dt.timedelta(days=n * back)
        e = d1 - _dt.timedelta(days=n * back)
        label = f"{WINDOW_ROLE[idx]} {s.strftime('%m/%d')}~{e.strftime('%m/%d')}"
        if back == 0:
            label = f"所选区间 {s.strftime('%m/%d')}~{e.strftime('%m/%d')}（{n}天）"
        out.append((WKEYS[idx], s.isoformat(), e.isoformat(), label))
    return out

# ---------------- 成本结构（来自 Excel「计算公式」，可被 load_cost_model 覆盖）----------------
# 下面是「成本表缺失」时的兜底示例口径（非真实经营数据）：客单价 100 / 成本 70 / 运费 5
# → 毛利率 25% → 保本 ROI 4.00。真实成本请放进 config/ 下的成本表（不入库）或 config/costs.json。
COST_MODEL = {
    "refPrice": 100.0,      # H2 参考客单价
    "product": 70.0,        # H3 参考产品成本
    "platform": 0.0,        # H4 京东扣点（绝对值）
    "package": 0.0,         # H5 礼物及包装
    "shipping": 5.0,        # H6 运费
    "returnRate": 0.05,     # I14 退货率
}
BREAKEVEN_FLAT = 4.00       # 兜底口径下的保本ROI（真实值由成本表算出）

TYPE_LABEL = {61: "智能化", 2: "快车-关键词", 153: "全站智能", 0: "其他",
              101: "全站营销-单品", 117: "全站营销-新品"}
SZ_UV = "jdr_sch_traffic_brow_sku__page_cnt_traffic_plat_item_di_sz_bsg"
SZ_PV = "jdr_sch_traffic_brow_sku__page_qtty_traffic_plat_item_di_sz_bsg"
SZ_AMT = "jdr_sch_trade_deal_ord_ord_amt_sz_trade_deal_snapshot"
SZ_ORDN = "jdr_sch_trade_deal_ord_ord_qtty_sz_trade_deal_snapshot"
SZ_QTY = "jdr_sch_trade_deal_ord_sku_qtty_sz_trade_deal_snapshot"
SZ_CVR = "fo_jdr_sch_industry_deal_rate"

WASTE_MIN = 3.0     # 废词：花费≥3 且 0 单
LOW_MIN = 10.0      # 低效词：花费≥10 且 ROI<保本
GOOD_MIN_ORD = 2    # 高效词：订单≥2 且 ROI>保本


def _f(x, d=0.0):
    try:
        if x is None:
            return d
        return float(x)
    except (TypeError, ValueError):
        return d


def _i(x, d=0):
    return int(_f(x, d))


# ---------------- 成本 / 保本 ROI ----------------
def load_cost_model():
    p = dict(COST_MODEL)
    try:
        import openpyxl
        from . import settings as _settings
        wb = openpyxl.load_workbook(_settings.excel_path(), data_only=True)
        ws = wb["计算公式"]
        for k, cell in (("refPrice", "H2"), ("product", "H3"), ("platform", "H4"),
                        ("package", "H5"), ("shipping", "H6")):
            v = ws[cell].value
            if v is not None:
                p[k] = _f(v, p[k])
        v = ws["I14"].value
        if v is not None:
            p["returnRate"] = _f(v, p["returnRate"])
    except Exception:  # noqa: BLE001
        pass
    return p


def global_margin(m: dict) -> float:
    """Excel「计算公式」H8 的口径：毛利率 = (客单价 - 产品成本 - 扣点 - 包装 - 运费) / 客单价。

    注意：Excel 里退货成本（J14 = 产出笔数 × 退货率 × 运费）是**单独一行**，
    不计入 H8，所以这里也不减 —— 否则会与成本表 H8 的口径打架（报表数字对不上模板）。
    """
    price = _f(m.get("refPrice")) or 1.0
    profit = (price - _f(m.get("product")) - _f(m.get("platform"))
              - _f(m.get("package")) - _f(m.get("shipping")))
    return round(profit / price, 4) if price else 0.0


def margin_ladder(m: dict):
    """毛利率敏感性：不同毛利率下对应的保本 ROI。"""
    out = []
    for mg in (0.15, 0.20, 0.25, 0.30, 0.35, 0.40):
        out.append({"margin": mg, "breakeven": round(1 / mg, 2)})
    return out


def sku_margin(aov: float, m: dict) -> dict:
    """用 Excel 的全店毛利率作为统一成本口径（不做无依据的等比缩放）。

    低客单价商品若强行按「成本=客单价×成本率 + 固定运费」推算，会算出 20~60 的荒谬保本线，
    因此这里统一采用 Excel 给出的毛利率，并把「毛利率敏感性」交给用户自行判断。
    """
    price = aov if aov > 0 else _f(m.get("refPrice"))
    margin = global_margin(m)
    be = round(1 / margin, 2) if margin > 0 else 0.0
    return {
        "aov": round(price, 2),
        "productCost": None,
        "shipping": round(_f(m.get("shipping")), 2),
        "platform": round(_f(m.get("platform")), 2),
        "package": round(_f(m.get("package")), 2),
        "returnCost": round(_f(m.get("returnRate")) * _f(m.get("shipping")), 2),
        "grossPerOrder": round(price * margin, 2),
        "margin": round(margin, 4),
        "breakeven": be,
        "frontPrice": round(price, 2),
        "settleRate": 0.0, "marginSettle": 0.0, "breakevenSettle": 0.0,   # 全店口径没有到手结算价
        "growLine": round(be * GROW_FACTOR, 2) if be else 0.0,
        "costSource": "store",
    }


# ---------------- 按 SKU 的真实成本 ----------------
# 供货方 ERP 接口（/api/open/sku-costs）的口径与 Excel 全店口径不同，必须按「收入 − 成本」算：
#   到手结算价 supply = 京东**结算给我们**的每件金额（已扣点，含我方利润）→ 这是收入，不是成本
#   货款 _goodsCost   = 我方买货成本 → 这才是成本
# 因此：单件贡献 = 到手结算价 − 货款 − 运费 − 包材 − 人工。
#
# 分母有两个候选，只有一个能用：
#   前台件单价 price  = 商智成交额 ÷ 件数 = **消费者实付**（入仓品 24 元这类）
#   到手结算价 supply = 真正进我们账户的钱（同一件 18 元，差额是京东扣点+入仓差价）
# 京准通 ROI 的分子是**前台成交额**（实测约 20 个 SKU 广告客单价 ÷ 商智客单价 中位数 ≈ 1.05），
# 所以保本线 = 前台件单价 ÷ 贡献；若改用到手结算价做分母，线会低 ~25%，把亏的判成赚。
# 同时保留 marginSettle / breakevenSettle（贡献 ÷ 到手结算价，与 ERP 里 _marginRate 同口径）供对照展示。
# 注意别把 platformRate 再乘一遍：supply 已经是扣点后的到手结算价（platformRate 仅供核对）。
GROW_FACTOR = 1.25        # 放量线 = 保本线 × 1.25（例：全店口径 4.00 → 5.00）


# ---------------- 成本行 ↔ SKU 的规格校验 ----------------
# 供货方按 skuId 返回成本行，但 ERP 里商品编码有可能挂在别的商品上：
# 实测 100152947174（精选黑牛肝菌2斤）在成本表里叫「新鲜香蕈菌250g」，
# 只按 skuId 取行就会拿 250g 香蕈菌的成本去算 2斤 的保本（算出 21.14，真实 6.18）。
# 所以取到行之后必须校验「规格 + 名称主干」，对不上就拒绝，再按规格找回正确的行。
_SPEC_UNITS = (("kg", 1000.0), ("公斤", 1000.0), ("千克", 1000.0),
               ("斤", 500.0), ("g", 1.0), ("克", 1.0))
# 主干归一化要去掉的词：包装/修饰 + **单位本身**。
# 单位必须删（「精选黑牛肝菌2斤」主干应是「黑牛肝菌」，而不是「黑牛肝菌斤」），
# 否则「黑牛肝菌斤」和「黑牛肝菌g」会被判成名称不符，把本来正确的成本行也拒掉。
# 顺序上 kg 要排在 g 前面，避免 "1.2kg" 先被 g 吃掉留下 "1.2k"。
_SPEC_NOISE = ("净重", "礼盒装", "礼盒", "特级", "精选", "新鲜", "有机", "冷冻", "速冻", "干货",
               "公斤", "千克", "kg", "斤", "克", "g",
               "袋", "包", "盒", "箱", "个", "件", "份", "装", "＋", "+")


def _spec_grams(text: str) -> float:
    """取名称里的规格克重：净重2斤→1000、1000g→1000、1.2kg→1200、3斤→1500；取不到返回 0。

    优先取「净重」后面的数字（商品名常写成「单果60g+ 净重3斤」，第一个数字是单果不是规格）；
    没有「净重」再取**第一个**命中的规格（「4.5斤50g＋」是「4.5斤装、单果50g+」，取 4.5斤）。
    """
    s = str(text or "").lower().replace(" ", "")
    m = re.search(r"净重(\d+(?:\.\d+)?)(kg|公斤|千克|斤|g|克)", s)
    if not m:
        m = re.search(r"(\d+(?:\.\d+)?)(kg|公斤|千克|斤|g|克)", s)
    if not m:
        return 0.0
    v = float(m.group(1))
    for unit, mul in _SPEC_UNITS:
        if m.group(2) == unit:
            return round(v * mul, 1)
    return 0.0


def _spec_core(text: str) -> str:
    """去规格数字、空格与包装/修饰词后的商品主干：精选黑牛肝菌2斤 → 黑牛肝菌。"""
    s = re.sub(r"[\d.]+", "", str(text or "").lower()).replace(" ", "")
    for w in _SPEC_NOISE:
        s = s.replace(w, "")
    return s.strip()


def _name_comparable(name: str) -> bool:
    """名字里得真有中文才值得比：上游没有真实名时会用「SKU 123456」占位，比了全是假不符。"""
    return bool(name) and re.search(r"[\u4e00-\u9fa5]", str(name)) is not None


def _row_matches_sku(sku_name: str, row: dict) -> tuple[bool, str]:
    """成本行是否属于这个 SKU：**只认规格**，规格取不到时不做判断。

    为什么不比名称：同一商品在 ERP 与京东的叫法经常不同
    （「京鲜生云南干七彩花生净重2斤」vs「京鲜生七彩花生2斤」、
    「文玩小南瓜8个装·墨西哥彩葫芦」vs「墨西哥葫芦8个」），
    拿名称当拒绝条件一上线就误伤 36 个正确成本行，全部回落全店口径。
    实际遇到的两次错行（黑牛肝菌2斤、天麻3斤）都是**规格对不上**，规格判据已覆盖。
    """
    nm = str(sku_name or "").strip()
    rn = str((row or {}).get("_name") or "").strip()
    if not (_name_comparable(nm) and _name_comparable(rn)):
        return True, ""                       # 名字缺失/是占位符 → 不做判断，保持原行为
    g_sku, g_row = _spec_grams(nm), _spec_grams(rn)
    if g_sku and g_row and abs(g_sku - g_row) > 1:
        return False, f"规格不符（SKU「{nm}」{g_sku:g}g ≠ 成本行「{rn}」{g_row:g}g）"
    return True, ""


def _find_row_by_spec(costs: dict, sku_name: str, exclude_sid: str) -> tuple[dict, str]:
    """按「规格 + 主干词」在成本表里找回正确的那行（同一商品换了链接时用）。

    多个命中分两种：全是同名（同一商品的多个链接）→ 取销量最大的那条；
    名字不同（多个商品都叫这个规格）→ 不猜，宁可回落全店口径。
    """
    c = _spec_core(sku_name)
    if not c:
        return {}, ""
    g = _spec_grams(sku_name)
    hits: list = []
    for code, r in ((costs or {}).get("skus") or {}).items():
        if str(code) == str(exclude_sid) or not isinstance(r, dict):
            continue
        rn = str(r.get("_name") or "").strip()
        if not _name_comparable(rn) or _f(r.get("supply")) <= 0:
            continue
        g_row = _spec_grams(rn)
        if g and g_row and abs(g_row - g) > 1:
            continue
        rc = _spec_core(rn)
        if not (rc == c or c in rc or rc in c):
            continue
        hits.append((str(code), r))
    if not hits:
        return {}, ""
    if len({str(r.get("_name") or "") for _, r in hits}) > 1:
        return {}, ""                          # 多个不同商品都命中，不猜
    hits.sort(key=lambda x: -_f(x[1].get("_qty")))
    return hits[0][1], hits[0][0]


def sku_cost_of(sid: str, unit_price: float, m: dict, costs: dict, units: dict | None = None,
                sku_name: str = "") -> dict:
    """取某个 SKU 的真实保本线；ERP 里查不到就回落全店口径（Excel / COST_MODEL）。

    unit_price 用「**前台件单价**」（商智成交额÷件数 = 消费者实付），没有件数就退回客单价：
    京准通 ROI 的分子就是这个前台成交额，分母必须与它同口径；
    到手结算价 supply 只是我们从中真正拿到的那部分（到手率一般 70%~95%），不能拿来当分母。

    sku_name：该 SKU 的名称（商智口径）。**必须传** —— 用来校验成本行的规格/品名是否真的
    属于这个 SKU：ERP 里商品编码可能挂错（实测 2斤黑牛肝菌的成本行叫「新鲜香蕈菌250g」），
    只按 skuId 取行会把保本线算成 21.14（真实 6.18）。校验不过会按规格找回正确的行，
    找不到则回落全店口径并在 costWarn 里说明，报表据此标 ⚠。

    units：每 1 个「京东售卖件」等于几个 ERP 计量单位（袋/盒）。默认 1；
    实测 1 才成立（按 ERP÷商智 的件数比换算会让到手结算价高于消费者实付），
    那个比值差的是 ERP 里含了其他渠道销量。真有换算需求时用接口返回的
    unitsPerSale，或写 config/costs_units.json，两者都没有就按 1 并做口径体检。
    """
    units = units if units is not None else settings.costs_unit_map()
    d = (costs or {}).get("default") or {}
    row = ((costs or {}).get("skus") or {}).get(str(sid)) or {}
    # 取到行先做「规格 + 品名」校验：对不上就拒绝，再按规格找回正确的行
    cost_warn, cost_match = "", ""
    if row:
        ok, why = _row_matches_sku(sku_name, row)
        if ok:
            cost_match = str(sid)
        else:
            fb, fb_sid = _find_row_by_spec(costs, sku_name, str(sid))
            if fb:
                row = fb
                cost_match = fb_sid
                cost_warn = f"{why}，已按规格改用成本行 {fb_sid}「{fb.get('_name')}」"
            else:
                row = {}
                cost_warn = f"{why}，且找不到同规格成本行，暂用全店口径"
    price = _f(unit_price)
    if price <= 0:
        price = _f(row.get("price")) or _f(m.get("refPrice")) or 1.0
    supply = _f(row.get("supply"))
    goods = _f(row.get("_goodsCost"), _f(row.get("goodsCost"), _f(d.get("goodsCost"))))
    # 上游新接口直接给「单件毛利」unitProfit（元/件，已含收入+客户代收−货款/包材/人工/快递），
    # 比旧公式「supply − 货款 − 运费 − 包材 − 人工」可靠：运费的区间/历史均值波动极大
    # （实测牛奶芋头 shipping=90.8，旧公式算出单件亏 78.9，而 ERP 单件毛利是 +6.60）。
    up_raw = row.get("unitProfit")
    unit_profit = None
    if isinstance(up_raw, (int, float)) and not isinstance(up_raw, bool):
        unit_profit = float(up_raw)
    elif isinstance(up_raw, str) and up_raw.strip():
        try:
            unit_profit = float(up_raw)
        except ValueError:
            unit_profit = None
    if unit_profit is None and (supply <= 0 or goods <= 0):   # 没接入该 SKU（或被规格校验拒掉）→ 全店口径
        out = sku_margin(_f(unit_price) or _f(m.get("refPrice")), m)
        out["priceBasis"] = "store"
        out["unitFactor"] = 1.0
        out["unitFactorSource"] = "n/a"
        out["costWarn"] = cost_warn
        out["costMatch"] = ""
        out["erpName"] = (row or {}).get("_name") or ""
        out["unitProfit"] = None
        out["profitSource"] = ""
        out["periodProfit"] = None
        out["costPeriod"] = ""
        out["priceDate"] = ""
        return out
    k = _f(row.get("unitsPerSale"))
    kf = "erp"
    if k <= 0:
        k = _f(units.get(str(sid)), 1.0)
        kf = "manual" if str(sid) in units else "assumed"
    if k <= 0:
        k = 1.0
    shipping = _f(row.get("shipping"), _f(m.get("shipping"), _f(d.get("shipping")))) * k
    package = _f(row.get("package"), _f(m.get("package"), _f(d.get("package")))) * k
    labor = _f(row.get("labor"), _f(d.get("labor"))) * k
    supply, goods = supply * k, goods * k
    ret_rate = _f(row.get("returnRate"), _f(d.get("returnRate"), _f(m.get("returnRate"))))
    if unit_profit is not None:
        # ERP 直接给的单件毛利，优先用它（入仓品的 package 已并入 fixed，不要重复加）
        contrib = unit_profit * k
        profit_src = "erp-unitProfit"
    else:
        contrib = supply - goods - shipping - package - labor
        profit_src = "erp-formula"
    # 两个口径别混：price 是**前台件单价**（消费者实付），supply 是**到手结算价**。
    # 京准通 ROI 的分子是前台成交额（实测：广告客单价 ÷ 商智客单价 ≈ 1.0），
    # 所以保本线只能除以 price；除以 supply 会把线算低约 25%，把亏的判成赚。
    margin = round(contrib / price, 4) if price > 0 else 0.0
    be = round(1 / margin, 2) if margin > 0 else 0.0
    settle_rate = round(supply / price, 4) if price > 0 else 0.0        # 到手结算价 ÷ 前台件单价
    margin_settle = round(contrib / supply, 4) if supply > 0 else 0.0   # ERP 口径毛利率（对到手结算价）
    be_settle = round(supply / contrib, 2) if contrib > 0 else 0.0      # 到手结算口径保本线，仅展示
    return {
        "aov": round(price, 2),
        "supply": round(supply, 2),
        "supplyGross": round(_f(row.get("supplyGross")) * k, 2),
        "productCost": round(goods, 2),
        "shipping": round(shipping, 2),
        "package": round(package, 2),
        "labor": round(labor, 2),
        "platform": round((_f(row.get("supplyGross")) - supply) * k, 4),   # 已含在到手结算价里，仅展示
        "platformRate": _f(row.get("platformRate"), _f(d.get("platformRate"))),
        "returnCost": round(ret_rate * (shipping + package), 2),      # 单独一行，不进毛利率
        "grossPerOrder": round(contrib, 2),
        "unitProfit": round(contrib, 2),               # 单件毛利（元/件），优先取 ERP unitProfit
        "periodProfit": row.get("periodProfit"),       # ERP 区间毛利合计（元）
        "profitSource": profit_src,                    # erp-unitProfit / erp-formula
        "costPeriod": row.get("_period") or "",        # range=区间有成交 / all=全量兜底 / spec=仅资料价
        "priceDate": row.get("_priceDate") or "",      # 结算价/成本取价的最近有效日期
        "margin": margin,
        "breakeven": be,
        "frontPrice": round(price, 2),                 # = aov，前台件单价（消费者实付）
        "settleRate": settle_rate,                     # 到手结算价 ÷ 前台件单价
        "marginSettle": margin_settle,                 # 贡献 ÷ 到手结算价（与 ERP 毛利率同口径）
        "breakevenSettle": be_settle,                  # 到手结算口径保本线（展示用）
        "growLine": round(be * GROW_FACTOR, 2) if be else 0.0,
        "costSource": "erp",
        "erpName": row.get("_name") or "",
        "erpSource": row.get("_source") or "",
        "erpQty": _f(row.get("_qty")),
        "costWarn": cost_warn,      # 成本行被规格校验拒掉的说明（报表标 ⚠）
        "costMatch": cost_match,    # 实际采用的成本行 skuId（可能不等于本 SKU，见 costWarn）
        "unitFactor": round(k, 2),
        "unitFactorSource": kf,
        "priceBasis": "unit" if _f(unit_price) > 0 else "fallback",
    }


def blended_breakeven(rows: list) -> tuple:
    """一篮子 SKU 的加权保本线：按成交额加权毛利率 → 1/加权毛利率。

    计划级、词级、以及整页文案都需要一条「这堆东西的保本线」，
    用加权而不是算术平均，才与「花费转移到高毛利商品」这类结论一致。
    """
    amt = sum(_f(r.get("amt")) for r in rows)
    profit = sum(_f(r.get("amt")) * _f(r.get("margin")) for r in rows)
    if amt <= 0 or profit <= 0:
        return round(1 / global_margin(COST_MODEL), 2) if global_margin(COST_MODEL) > 0 else BREAKEVEN_FLAT, 0.0
    mg = profit / amt
    return round(1 / mg, 2), round(mg, 4)



def _metrics(imp, clk, cost, ord_, amt, cart):
    imp, clk, cost, ord_, amt, cart = _i(imp), _i(clk), _f(cost), _i(ord_), _f(amt), _i(cart)
    return {
        "imp": imp, "clk": clk, "cost": round(cost, 2), "ord": ord_, "amt": round(amt, 2),
        "cart": cart,
        "roi": round(amt / cost, 2) if cost else 0.0,
        "ctr": round(clk / imp * 100, 2) if imp else 0.0,
        "cpc": round(cost / clk, 2) if clk else 0.0,
        "cvr": round(ord_ / clk * 100, 2) if clk else 0.0,
        "cpa": round(cost / ord_, 2) if ord_ else 0.0,
        "cartRate": round(cart / clk * 100, 2) if clk else 0.0,
        "aov": round(amt / ord_, 2) if ord_ else 0.0,
    }


def _sum_metrics(dicts):
    a = {"imp": 0, "clk": 0, "cost": 0.0, "ord": 0, "amt": 0.0, "cart": 0}
    for d in dicts:
        a["imp"] += _i(d.get("imp") or d.get("impressions"))
        a["clk"] += _i(d.get("clk") or d.get("clicks"))
        a["cost"] += _f(d.get("cost"))
        a["ord"] += _i(d.get("ord") or d.get("totalOrderCnt"))
        a["amt"] += _f(d.get("amt") or d.get("totalOrderSum"))
        a["cart"] += _i(d.get("cart") or d.get("totalCartCnt"))
    return _metrics(a["imp"], a["clk"], a["cost"], a["ord"], a["amt"], a["cart"])


def _empty():
    return _metrics(0, 0, 0, 0, 0, 0)


# ---------------- 载入 ----------------
def _load(name, account):
    return store.load(name, account)


def _sz_rows(df):
    out = []
    for r in (df or {}).get("rows", []):
        if r.get("$summary"):
            out.append({"__summary__": True, "skuId": "合计",
                        "amt": _f(r.get(SZ_AMT)), "orders": _f(r.get(SZ_ORDN)),
                        "visitors": _i(r.get(SZ_UV)), "views": _i(r.get(SZ_PV))})
            continue
        out.append({
            "skuId": str(r.get("sku_id")), "name": r.get("name"),
            "img": r.get("img_src"), "url": r.get("pro_url"),
            "amt": _f(r.get(SZ_AMT)), "orders": _f(r.get(SZ_ORDN)), "qty": _f(r.get(SZ_QTY)),
            "visitors": _i(r.get(SZ_UV)), "views": _i(r.get(SZ_PV)),
            "cvr": round(_f(r.get(SZ_CVR)) * 100, 2),
        })
    return out


def _flow_block(df):
    if not df:
        return None
    core = df.get("core") or []
    c = core[0] if core else {}
    return {
        "visitors": _i(c.get(SZ_UV)), "views": _i(c.get(SZ_PV)),
        "amt": round(_f(c.get(SZ_AMT)), 2), "orders": _i(c.get(SZ_ORDN)),
        "cvr": round(_f(c.get(SZ_CVR)) * 100, 2),
        "aov": round(_f(c.get(SZ_AMT)) / _f(c.get(SZ_ORDN)), 2) if _f(c.get(SZ_ORDN)) else 0.0,
    }


def _load_accounts(windows=None, accounts=None):
    """从「按天库」聚合出每个窗口的数据。"""
    from . import dailystore as dstore
    windows = windows or WINDOWS
    accounts = accounts if accounts is not None else settings.ad_accounts()
    accts = []
    for a in accounts:
        k, label = a["key"], a.get("label") or a["key"]
        d = {"wins": {}}
        empty = True
        for wk, s, e, _lab in windows:
            win = {
                "jzt": dstore.load_window(k, "jzt_campaign", s, e),
                "camp": dstore.load_window(k, "jst_campaign", s, e),
                "sku": dstore.load_window(k, "jst_sku", s, e),
                "sw": dstore.load_window(k, "jst_searchword", s, e),
                "kw": dstore.load_window(k, "kw", s, e),
                # 关键词创意按天（报表中心创意报表，带落地页 SKU）：SKU 表按它归因关键词花费
                "kwad": dstore.load_window(k, "kw_ad", s, e),
                # 全站营销（单品/新品推广）：概览接口没有，按天单独抓（sxuId 为 SPU 级）
                "swa": dstore.load_window(k, "swa_campaign", s, e),
                "sz": _sz_rows(dstore.load_window(k, "sz_product", s, e)),
                "flow": dstore.load_window(k, "sz_flow", s, e),
                # 分时（列表行「趋势」）：只有夜间抓取时抓的「昨天」那天有数据
                "hourly": dstore.load_window(k, "hourly", s, e),
                "range": [s, e],
            }
            d["wins"][wk] = win
            if win["jzt"] or win["camp"] or win["sku"] or win["swa"]:
                empty = False
        accts.append({"key": k, "label": label, "accountId": a.get("account_id"),
                      "ds": d, "hasData": not empty})
    return accts


# ---------------- 账号级总览 ----------------
def account_totals(acct):
    out = {}
    for wk in WKEYS:
        w = acct["ds"]["wins"][wk]
        jzt = w["jzt"] or {}
        ext = jzt.get("ext") or {}
        # 概览缺失时退化为智能投放口径，避免整份报表变成 0（区间数据不全时很常见）
        if jzt.get("rows"):
            m = _sum_metrics(jzt["rows"])
            m["source"] = "概览"
        elif (w["camp"] or {}).get("rows"):
            m = _sum_metrics(w["camp"]["rows"])
            m["source"] = "智能投放(概览缺失)"
        else:
            m = _empty()
            m["source"] = "无数据"
        # 全站营销（单品/新品推广）**不并入**上面这套 ROI：它的「全站投产比/全站订单行」
        # 与快车/智能投放的「点击后15天成交订单」不是同一口径，硬加会让 ROI 和订单数失真。
        # 这里只单独挂一份，供总结页提示和「全站营销」独立页签使用。
        swa_rows = (w.get("swa") or {}).get("rows") or []
        if swa_rows:
            m["swa"] = _sum_metrics(swa_rows)
            m["swaCost"] = m["swa"]["cost"]
            m["swaAmt"] = m["swa"]["amt"]
        m["extCost"] = round(_f(ext.get("cost")), 2)
        m["extAmt"] = round(_f(ext.get("totalOrderSum")), 2)
        m["extRoi"] = round(_f(ext.get("totalOrderROI")), 2)
        # 智能投放口径
        m["jst"] = _sum_metrics((w["camp"] or {}).get("rows", [])) if w["camp"] else _empty()
        # 商智店铺口径（合计行）
        sz = w["sz"]
        summ = next((r for r in sz if r.get("__summary__")), None)
        if summ is None and sz:
            # 商智没给「合计」行时（按天聚合也会丢掉汇总行）用各 SKU 加总兜底
            summ = {"amt": sum(_f(r.get("amt")) for r in sz),
                    "orders": sum(_i(r.get("orders")) for r in sz),
                    "visitors": sum(_i(r.get("visitors")) for r in sz),
                    "views": sum(_i(r.get("views")) for r in sz)}
        m["sz"] = ({"amt": round(_f(summ["amt"]), 2), "orders": _i(summ["orders"]),
                    "visitors": _i(summ["visitors"]), "views": _i(summ["views"])}
                   if summ else None)
        m["flow"] = _flow_block(w["flow"])
        if m["sz"] and m["sz"].get("amt"):
            m["adShare"] = round(m["amt"] / m["sz"]["amt"] * 100, 1)
        else:
            m["adShare"] = None
        m["plans"] = len(jzt.get("rows") or [])
        out[wk] = m
    return out


def type_split(accts):
    """按计划类型（智能化/关键词/全站智能）拆三窗口的 花费 与 ROI。"""
    out = {}
    for a in accts:
        per = {}
        for wk in WKEYS:
            by = {}
            for r in (a["ds"]["wins"][wk]["jzt"] or {}).get("rows", []):
                t = TYPE_LABEL.get(_i(r.get("campaignType")), "其他")
                e = by.setdefault(t, {"cost": 0.0, "amt": 0.0, "ord": 0, "n": 0})
                e["cost"] += _f(r.get("cost"))
                e["amt"] += _f(r.get("totalOrderSum"))
                e["ord"] += _i(r.get("totalOrderCnt"))
                e["n"] += 1

            for t, e in by.items():
                e["cost"] = round(e["cost"], 2)
                e["amt"] = round(e["amt"], 2)
                e["roi"] = round(e["amt"] / e["cost"], 2) if e["cost"] else 0.0
            per[wk] = by
        out[a["key"]] = per
    return out


# ---------------- 按 SKU 交叉（跨账号合并广告 + 分店铺商智）----------------
_SPU_MAP_CACHE: dict = {}


def spu_sku_maps(accts) -> dict:
    """{账号: {spuId: {"skus": [...], "names": {...}}}}：全站智能推广 SPU 下的**全部** SKU。

    ⚠️ 这是 `/dspad/smartmax/forbidden/list` 的建计划选品池，**不含已有计划的 SKU 黑名单**
    （blackSkuNum 恒 0）。分摊 153 花费请优先用 plan_sku_maps（计划行 skuIdList），
    只有在拿不到计划级名单时才退回这份全量成员。
    """
    out = {}
    for a in accts:
        k = a["key"]
        if k not in _SPU_MAP_CACHE:
            blob = _load("spu_skus", k) or {}
            _SPU_MAP_CACHE[k] = {
                str(spu): {"skus": [str(x) for x in (v.get("skus") or [])],
                           "names": {str(x): nm for x, nm in (v.get("names") or {}).items()}}
                for spu, v in (blob.get("map") or {}).items()}
        out[k] = _SPU_MAP_CACHE[k]
    return out


_PLAN_SKU_CACHE: dict = {}


def plan_sku_maps(accts) -> dict:
    """{账号: {campaignId: {"skus": [...]}}}：153 计划**拉黑之后在投**的 SKU。

    由抓取时调 /dspad/smartmax/ad/list 的计划行 skuIdList 落盘
    （data/<账号>/spu_plan_skus.json）；账本上没有这份文件的账号返回空，调用方退回 SPU 全量。
    """
    out = {}
    for a in accts:
        k = a["key"]
        if k not in _PLAN_SKU_CACHE:
            blob = _load("spu_plan_skus", k) or {}
            _PLAN_SKU_CACHE[k] = {
                str(cid): {"skus": [str(x) for x in (v.get("skus") or [])]}
                for cid, v in (blob.get("map") or {}).items() if v.get("skus")}
        out[k] = _PLAN_SKU_CACHE[k]
    return out


_SWA_MAP_CACHE: dict = {}


def swa_sku_maps(accts) -> dict:
    """{账号: {sxuId: {"skus": [...], "names": {...}}}}：全站营销计划实际投放的 SKU。

    全站营销报表一行只到 sxuId（SPU），计划里被拉黑的 SKU 不参与投放；
    按天抓取时用 /swa/forbidden/list 的 deliverySkuIds 落盘（data/<账号>/swa_skus.json），
    这里按 sxuId 平分花费/成交即可。
    """
    out = {}
    for a in accts:
        k = a["key"]
        if k not in _SWA_MAP_CACHE:
            blob = _load("swa_skus", k) or {}
            _SWA_MAP_CACHE[k] = {
                str(spu): {"skus": [str(x) for x in (v.get("skus") or [])],
                           "names": {str(x): nm for x, nm in (v.get("names") or {}).items()},
                           "inactive": [str(x) for x in (v.get("inactive") or [])]}
                for spu, v in (blob.get("map") or {}).items()}
        out[k] = _SWA_MAP_CACHE[k]
    return out


def _swa_split(plan_cost, plan_amt, plan_ord, members, sz_rows) -> dict:
    """把一个 SPU 级全站营销计划的 花费/成交/订单 拆到生效投放 SKU。

    平台报表只到 SPU，没有 SKU 级花费；但商智有每个 SKU 的成交额/订单，
    而且实测计划成交额 ≈ 这些生效 SKU 的商智成交额之和（11-20 雨润禾 11,234.63 vs 11,453.11）。
    所以：**成交/订单按各 SKU 商智成交占比拆**（没有成交的 SKU 拿 0，不再平白分到成交）；
    **花费没有 SKU 级依据，按生效 SKU 均分**（报表里写明口径）。
    """
    n = max(len(members), 1)
    sz_amt: dict = {}
    sz_ord: dict = {}
    for s in sz_rows or []:
        if s.get("__summary__"):
            continue
        sid = str(s.get("skuId") or "")
        if sid in members:
            sz_amt[sid] = _f(s.get("amt"))
            sz_ord[sid] = _f(s.get("orders"))
    tot_amt = sum(sz_amt.values())
    tot_ord = sum(sz_ord.values())
    out = {}
    acc_c = acc_a = acc_o = 0.0
    for i, sid in enumerate(members):
        last = (i == n - 1)
        cc = round(plan_cost - acc_c, 2) if last else round(plan_cost / n, 2)
        if tot_amt > 0:
            aa = (round(plan_amt - acc_a, 2) if last
                  else round(plan_amt * sz_amt.get(sid, 0.0) / tot_amt, 2))
        else:
            aa = round(plan_amt - acc_a, 2) if last else round(plan_amt / n, 2)
        if tot_ord > 0:
            oo = (int(plan_ord - acc_o) if last
                  else int(plan_ord * sz_ord.get(sid, 0.0) / tot_ord))
        else:
            oo = int(plan_ord - acc_o) if last else int(plan_ord / n)
        out[sid] = (cc, aa, oo)
        acc_c += cc
        acc_a += aa
        acc_o += oo
    return out


def sku_rows(accts, model, costs=None):
    costs = costs or {}
    units = settings.costs_unit_map()
    spumap = spu_sku_maps(accts)
    planmap = plan_sku_maps(accts)
    unresolved: set = set()   # 拿不到计划级/SPU 成员、只能按 SPU 记账的 SPU
    kwCost = {wk: defaultdict(float) for wk in WKEYS}   # 已归因的关键词花费（按 SKU）
    aggAd = {wk: defaultdict(lambda: {"cost": 0.0, "amt": 0.0, "ord": 0, "imp": 0,
                                      "clk": 0, "cart": 0, "byAcct": {}, "plans": set()})
             for wk in WKEYS}
    szMap = {wk: {} for wk in WKEYS}

    for a in accts:
        k = a["key"]
        for wk in WKEYS:
            w = a["ds"]["wins"][wk]
            for r in (w["sku"] or {}).get("rows", []):
                sid = str(r.get("skuId") or "")
                if not sid:
                    continue
                t = aggAd[wk][sid]
                c, am, o = _f(r.get("cost")), _f(r.get("totalOrderSum")), _i(r.get("totalOrderCnt"))
                t["cost"] += c
                t["amt"] += am
                t["ord"] += o
                t["imp"] += _i(r.get("impressions"))
                t["clk"] += _i(r.get("clicks"))
                t["cart"] += _i(r.get("totalCartCnt"))
                ac = t["byAcct"].setdefault(k, {"cost": 0.0, "amt": 0.0, "ord": 0, "plans": set()})
                ac["cost"] += c
                ac["amt"] += am
                ac["ord"] += o
                if r.get("campaignName"):
                    ac["plans"].add(r["campaignName"])
                    t["plans"].add(r["campaignName"])
                    t["fromJst"] = True
            # 全站智能推广（campaignType=153）是按 **SPU** 投的：计划行上的 spuId 不是 skuId。
            # 以前直接把它当 skuId 记账，等于把整个 SPU 的钱都算到「id 恰好等于 spuId」的那一个
            # SKU 上（葫芦 SPU 只算了中果）。现在优先按**计划行在投 SKU**（已扣黑名单），
            # 拿不到计划级名单才退回 SPU 全量成员；两者都拿不到时**不再冒充 SKU**，
            # 而是记成 `spu:<id>` 的 SPU 级行并打标，页面会标注「按 SPU 记账」。
            # 花费没有 SKU 级依据 → 平分；成交/订单按各 SKU 商智成交占比拆（同为 SPU 口径）。
            sz_amt = {}
            sz_ord = {}
            for s in w.get("sz") or []:
                if s.get("__summary__"):
                    continue
                sid0 = str(s.get("skuId") or "")
                sz_amt[sid0] = _f(s.get("amt"))
                sz_ord[sid0] = _i(s.get("orders"))
            for r in (w["jzt"] or {}).get("rows", []):
                if _i(r.get("campaignType")) != 153:
                    continue
                spu = str(r.get("spuId") or r.get("childProNo") or "").strip()
                if not spu or spu == "0":
                    continue
                psk = ((planmap.get(k) or {}).get(str(r.get("campaignId"))) or {}).get("skus") or []
                info = (spumap.get(k) or {}).get(spu) or {}
                skus = [str(x) for x in (psk or info.get("skus") or [])]
                spu_level = not skus
                if spu_level:
                    skus = [f"spu:{spu}"]
                    unresolved.add(spu)
                c, am, o = _f(r.get("cost")), _f(r.get("totalOrderSum")), _i(r.get("totalOrderCnt"))
                imp, clk, cart = (_i(r.get("impressions")), _i(r.get("clicks")),
                                  _i(r.get("totalCartCnt")))
                n = len(skus)
                tot_amt = 0.0 if spu_level else sum(sz_amt.get(x, 0.0) for x in skus)
                tot_ord = 0 if spu_level else sum(sz_ord.get(x, 0) for x in skus)
                acc_c = acc_a = acc_o = 0.0
                for i, sid in enumerate(skus):
                    last = (i == n - 1)
                    cc = round(c - acc_c, 2) if last else round(c / n, 2)
                    if tot_amt > 0:
                        aa = (round(am - acc_a, 2) if last
                              else round(am * sz_amt.get(sid, 0.0) / tot_amt, 2))
                    else:
                        aa = round(am - acc_a, 2) if last else round(am / n, 2)
                    if tot_ord > 0:
                        oo = (int(o - acc_o) if last
                              else int(o * sz_ord.get(sid, 0) / tot_ord))
                    else:
                        oo = int(o - acc_o) if last else int(o / n)
                    t = aggAd[wk][sid]
                    t["cost"] += cc
                    t["amt"] += aa
                    t["ord"] += oo
                    t["imp"] += int(imp / n)
                    t["clk"] += int(clk / n)
                    t["cart"] += int(cart / n)
                    t["fromPlan"] = True
                    if spu_level:
                        t["spuLevel"] = spu
                    ac = t["byAcct"].setdefault(k, {"cost": 0.0, "amt": 0.0, "ord": 0, "plans": set()})
                    acc_c += cc
                    acc_a += aa
                    acc_o += oo
                    ac["cost"] += cc
                    ac["amt"] += aa
                    ac["ord"] += oo
                    if r.get("campaignName"):
                        ac["plans"].add(r["campaignName"])
                        t["plans"].add(r["campaignName"])
            # 关键词计划：kw 报表只有「计划 + 词」，行里没有 skuId；创意报表（kw_ad）按创意
            # 带落地页 SKU 和花费，这里直接按 SKU 加总。一个计划推多个 SKU 也能分开算；
            # 解析不到 SKU 的创意不摊分，留在 meta.kwSpend「未归因」。
            for r in (w["kwad"] or {}).get("rows", []):
                sid = str(r.get("skuId") or "").strip()
                if not sid or sid in ("0", "None") or not _f(r.get("cost")):
                    continue
                t = aggAd[wk][sid]
                c, am, o = _f(r.get("cost")), _f(r.get("totalOrderSum")), _i(r.get("totalOrderCnt"))
                t["cost"] += c
                t["amt"] += am
                t["ord"] += o
                t["fromKw"] = True
                kwCost[wk][sid] += c
                ac = t["byAcct"].setdefault(k, {"cost": 0.0, "amt": 0.0, "ord": 0, "plans": set()})
                ac["cost"] += c
                ac["amt"] += am
                ac["ord"] += o
                if r.get("campaignName"):
                    ac["plans"].add(r["campaignName"])
                    t["plans"].add(r["campaignName"])
            for s in w["sz"]:
                if s.get("__summary__"):
                    continue
                sid = s["skuId"]
                e = szMap[wk].setdefault(sid, {"name": s["name"], "img": s.get("img"),
                                               "url": s.get("url"), "amt": 0.0, "orders": 0,
                                               "qty": 0.0,
                                               "visitors": 0, "views": 0, "shops": {}})
                e["amt"] += s["amt"]
                e["orders"] += s["orders"]
                e["qty"] += _f(s.get("qty"))
                e["visitors"] += s["visitors"]
                e["views"] += s["views"]
                e["shops"][k] = e["shops"].get(k, 0.0) + s["amt"]
                if not e["name"] and s.get("name"):
                    e["name"] = s["name"]

    # 主表只保留「有广告花费」的 SKU —— 商智里上百个 SKU 大多没投广告，全列出来没有决策价值
    ids = set()
    for wk in WKEYS:
        for sid, v in aggAd[wk].items():
            if _f(v["cost"]) > 0:
                ids.add(sid)
    labelOf = {a["key"]: a["label"] for a in accts}

    rows = []
    for sid in ids:
        per = {}
        for wk in WKEYS:
            ad = aggAd[wk].get(sid)
            m = _metrics(ad["imp"], ad["clk"], ad["cost"], ad["ord"], ad["amt"], ad["cart"]) if ad else _empty()
            if ad and ad.get("spuLevel"):
                m["spuLevel"] = ad["spuLevel"]
            sz = szMap[wk].get(sid)
            if sz:
                m["szAmt"] = round(sz["amt"], 2)
                m["szVisitors"] = sz["visitors"]
                m["szViews"] = sz["views"]
                m["szOrders"] = sz["orders"]
                m["szQty"] = round(_f(sz.get("qty")), 1)
                m["szCvr"] = round(sz["orders"] / sz["visitors"] * 100, 2) if sz["visitors"] else 0.0
            else:
                m["szAmt"] = 0.0
                m["szVisitors"] = m["szViews"] = m["szOrders"] = m["szQty"] = 0
                m["szCvr"] = 0.0
            share = round(m["amt"] / m["szAmt"] * 100, 1) if m["szAmt"] else None
            # 广告成交 > 店铺成交 说明两个口径期间不一致（归因跨期/商智无该SKU），此时渗透率不可比
            m["adShare"] = share if (share is not None and share <= 110) else None
            m["adShareRaw"] = share
            m["naturalAmt"] = round(max(m["szAmt"] - m["amt"], 0.0), 2)
            per[wk] = m

        cur = per["w1"]
        szInfo = szMap["w1"].get(sid) or szMap["w2"].get(sid) or szMap["w0"].get(sid) or {}
        plans_any = (aggAd["w1"].get(sid, {}).get("plans") or aggAd["w2"].get(sid, {}).get("plans")
                     or aggAd["w0"].get(sid, {}).get("plans") or [])
        campaign = sorted(plans_any)[0] if plans_any else ""
        name = szInfo.get("name") or (f"{campaign} · {sid[-6:]}" if campaign else f"SKU {sid}")
        if sid.startswith("spu:"):
            spu_id = sid.split(":", 1)[1]
            name = f"{campaign or '全站智能'} · SPU {spu_id}（未取到在投SKU，按SPU记账）"
        aovRef = 0.0
        for wk in ("w2", "w1", "w0"):
            if per[wk]["szAmt"] and per[wk]["szOrders"]:
                aovRef = per[wk]["szAmt"] / per[wk]["szOrders"]
                break
        if not aovRef:
            for wk in ("w2", "w1", "w0"):
                if per[wk]["amt"] and per[wk]["ord"]:
                    aovRef = per[wk]["amt"] / per[wk]["ord"]
                    break
        # 商智件数（qty）才是 ERP 成本项的分母；一件 multi-pack 的 2~3 倍很常见。
        # 取「所选区间」(w2) 的件单价——用 w1（上一期）会让保本线停在旧价上
        # （实测黑紫土豆5斤 w2 件单价 28.35 vs w1 29.70，保本 4.04 vs 4.23）
        unit_price = 0.0
        for e in (szMap["w2"].get(sid), szMap["w1"].get(sid), szMap["w0"].get(sid)):
            if e and _f(e.get("qty")) > 0:
                unit_price = round(_f(e["amt"]) / _f(e["qty"]), 2)
                break
        cost = sku_cost_of(sid, unit_price or aovRef, model, costs, units, name)
        if not unit_price:
            # 商智该 SKU 在区间内没有成交件数：退到「广告客单价」，样本小时会很飘
            # （例：3 单 230 元 → 76.5，而商智真实前台件单价 56）。页面要标出来。
            cost["priceFallback"] = "ad" if aovRef else ""
        # 两条自动体检：
        #   ① 到手结算价 ≥ 前台件单价：不可能成立（到手结算价是消费者实付里的一部分），多半是促销价/期间口径不一致
        #   ② ERP 件数 ÷ 商智件数 偏离 1：仅作参考。实测换算系数取 1 才成立
        #      （若按倍数换算，到手结算价会超过消费者实付），说明 ERP 的 _qty 含了其他渠道，不动成本
        if cost.get("costSource") == "erp":
            erp_q = _f(cost.get("erpQty"))
            # 接口是按「所选区间」要的均值（= w2），所以件数也只能跟 w2 比，跨三期比会得到 0.3 这种假异常
            sz_q = _f((szMap["w2"].get(sid) or {}).get("qty"))
            ratio = round(erp_q / sz_q, 2) if (erp_q > 0 and sz_q > 0) else 0.0
            if ratio:
                cost["qtyRatio"] = ratio
            warn = []
            if _f(cost.get("supply")) >= _f(cost.get("aov")) > 0:
                cost["supplyOverPrice"] = True
                warn.append(f"到手结算价 ¥{_f(cost.get('supply'))} ≥ 前台件单价 ¥{_f(cost.get('aov'))}："
                            f"若有平台补贴属正常（利润按到手结算价算），否则成本/售价口径待确认")
            # 入仓品的 _qty 是「全部记录」汇总（接口不吃 date_from/date_to），
            # 跟本区间的商智件数没有可比性，只对出库口径做这个体检
            if ratio >= 1.3 and _f(cost.get("unitFactor")) <= 1 and cost.get("erpSource") == "sale":
                warn.append(f"ERP 出库件数为该区间商智京东件数的 {ratio} 倍（已按 1:1 计，疑含其他渠道销量）")
            cost["unitWarn"] = "；".join(warn)
        est = {}
        for wk in WKEYS:
            m = per[wk]
            # 商智口径不可比时，至少用广告成交额兜底，避免把净利算成纯负数
            gmv = max(_f(m["szAmt"]), _f(m["amt"]))
            # 单均毛利 = 单件毛利 × 件/单；件/单取商智件数÷商智订单数（缺件数时按 1 件/单）
            qty = _f(m.get("szQty"))
            if qty <= 0 and m.get("ord"):
                qty = _f(m["ord"])
            ipo = (qty / _f(m["ord"])) if _f(m["ord"]) > 0 else 1.0
            ipo = ipo if ipo > 0 else 1.0
            gpo = _f(cost.get("grossPerOrder")) * ipo
            est[wk] = {
                "grossProfit": round(gmv * cost["margin"], 2),
                "adCost": round(m["cost"], 2),
                "gmv": round(gmv, 2),
                "netProfit": round(gmv * cost["margin"] - m["cost"], 2),
                # 平均订单成本（CPA）对比单均毛利：CPA > 单均毛利 = 每成交一单净亏
                "itemsPerOrder": round(ipo, 2),
                "grossPerOrder": round(gpo, 2),
                "breakevenCpa": round(gpo, 2),
                "cpa": m["cpa"],
                "netPerOrder": round(gpo - _f(m["cpa"]), 2) if m["ord"] else 0.0,
            }
        byAcct = {}
        for ak, v in (aggAd["w1"].get(sid, {}).get("byAcct") or {}).items():
            byAcct[ak] = {"label": labelOf.get(ak, ak), "cost": round(v["cost"], 2),
                          "amt": round(v["amt"], 2), "ord": v["ord"],
                          "roi": round(v["amt"] / v["cost"], 2) if v["cost"] else 0.0,
                          "plans": sorted(v["plans"])}
        # 分账号 × 分窗口明细：SKU 图要能在卡片里切账号（而不是只能看服务器端
        # 预先切好的「前 15 个」），所以把每个账号每个窗口的花费/成交/商智成交一起下发。
        # shops 是该 SKU 在各店铺（账号）的商智成交额，渗透率按账号算时才分得开。
        byAcctWins = {}
        for wk in WKEYS:
            shops = ((szMap[wk].get(sid) or {}).get("shops") or {})
            for ak, v in ((aggAd[wk].get(sid) or {}).get("byAcct") or {}).items():
                ac_cost, ac_amt = _f(v.get("cost")), _f(v.get("amt"))
                ac_sz = _f(shops.get(ak))
                ac_share = round(ac_amt / ac_sz * 100, 1) if ac_sz else None
                byAcctWins.setdefault(ak, {})[wk] = {
                    "cost": round(ac_cost, 2), "amt": round(ac_amt, 2),
                    "ord": int(v.get("ord") or 0),
                    "roi": round(ac_amt / ac_cost, 2) if ac_cost else 0.0,
                    "szAmt": round(ac_sz, 2),
                    "adShare": ac_share if (ac_share is not None and ac_share <= 110) else None,
                }
        rows.append({
            "skuId": sid, "name": name, "img": szInfo.get("img"), "url": szInfo.get("url"),
            "aov": round(aovRef, 2), "margin": cost["margin"], "breakeven": cost["breakeven"],
            "grossPerOrder": cost["grossPerOrder"],
            "unitProfit": cost.get("grossPerOrder"),          # 单件毛利（元/件，优先 ERP unitProfit）
            "periodProfit": cost.get("periodProfit"),         # ERP 区间毛利合计
            "costPeriod": cost.get("costPeriod") or "",       # range / all / spec
            "priceDate": cost.get("priceDate") or "",
            "profitSource": cost.get("profitSource") or "",
            "unitPrice": unit_price or round(aovRef, 2), "growLine": cost.get("growLine") or 0.0,
            "costSource": cost.get("costSource") or "store", "costParams": cost,
            "wins": per, "est": est, "byAccount": byAcct, "byAcctWins": byAcctWins,
            # 已归因的关键词花费（快车关键词计划按创意 SKU 归到本商品的那部分）
            "kwCost": {wk: round(kwCost[wk].get(sid, 0.0), 2) for wk in WKEYS},
            "shops": {labelOf.get(k2, k2): round(v, 2) for k2, v in (szInfo.get("shops") or {}).items()},
            "adAccounts": sorted((aggAd["w1"].get(sid, {}).get("byAcct") or {}).keys()),
            "fromPlan": bool((aggAd["w1"].get(sid) or aggAd["w2"].get(sid) or aggAd["w0"].get(sid) or {}).get("fromPlan")),
            "fromJst": bool(((aggAd["w1"].get(sid) or {}).get("fromJst"))),
            "plans": sorted(aggAd["w1"].get(sid, {}).get("plans", [])) if aggAd["w1"].get(sid) else
                     sorted(aggAd["w2"].get(sid, {}).get("plans", [])) if aggAd["w2"].get(sid) else
                     sorted(aggAd["w0"].get(sid, {}).get("plans", [])),
        })
    for r in rows:
        r["verdict"] = _verdict(r)
    rows.sort(key=lambda r: -max(r["wins"][wk]["cost"] for wk in WKEYS))

    # 高成交但完全没投广告的商品（机会清单）
    no_ad = []
    for sid, v in (szMap["w2"] or szMap["w1"]).items():
        if sid in ids:
            continue
        e = {"skuId": sid, "name": v["name"], "img": v.get("img"), "url": v.get("url"),
             "szAmt": round(v["amt"], 2), "szOrders": v["orders"], "szVisitors": v["visitors"],
             "cvr": round(v["orders"] / v["visitors"] * 100, 2) if v["visitors"] else 0.0}
        if e["szAmt"] > 0:
            no_ad.append(e)
    no_ad.sort(key=lambda x: -x["szAmt"])
    for r in rows:
        if r["skuId"].startswith("spu:"):
            r["spuLevel"] = r["skuId"].split(":", 1)[1]
    return rows, no_ad[:20]


def _kw_spend_block(accts, skus) -> dict:
    """关键词花费的归因体检：账号里关键词花了多少 / SKU 表认领了多少 / 差多少。

    差额 = 未归因，通常是：一个关键词计划推多个 SKU（不摊分）、计划已删或已下线
    （创意接口里查不到）、或该账号还没跑过抓取（没有 kw_sku_map）。
    """
    out = {}
    for wk in WKEYS:
        tot = 0.0
        for a in accts:
            for r in ((a["ds"]["wins"][wk].get("kw") or {}).get("rows") or []):
                tot += _f(r.get("cost"))
        attr = sum(_f((s.get("kwCost") or {}).get(wk)) for s in skus)
        # 创意报表含已删除计划，可能比「关键词」报表略大；口径上取两者较大值，
        # 否则会出现「已归因 > 总额」这种自相矛盾的展示
        tot = max(tot, attr)
        out[wk] = {"total": round(tot, 2), "attributed": round(attr, 2),
                   "unattr": round(max(tot - attr, 0.0), 2)}
    return out


def _cost_coverage(skus: list, costs: dict) -> dict:
    """报表要回答「真实成本覆盖了多少花费」，否则读者会把回落全店口径的 SKU 也当成真实结论。"""
    def _own(s):
        w = s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"]
        return _f(w["cost"])
    tot = sum(_own(s) for s in skus)
    erp = [s for s in skus if s.get("costSource") == "erp"]
    erp_cost = sum(_own(s) for s in erp)
    zero = [s for s in erp if _f(s.get("breakeven")) <= 0]

    def _warns(s):
        """该 SKU 的成本口径提示：先报「成本行与本 SKU 不符」，再报单位/件数体检。"""
        cp = s.get("costParams") or {}
        return "；".join(x for x in (cp.get("costWarn"), cp.get("unitWarn")) if x)

    warn = [{"skuId": s["skuId"], "name": s["name"], "warn": _warns(s)}
            for s in skus if _warns(s)]
    missing = [{"skuId": s["skuId"], "name": s["name"], "cost": _own(s)}
               for s in skus if s.get("costSource") != "erp" and _own(s) > 0]
    missing.sort(key=lambda x: -x["cost"])
    # 「前台成交额 → 到手结算价」的比例：京准通 ROI 的分子是前者，我们赚的是后者差额，
    # 报表必须把这层差价摊开，否则读者会把 24 元的前台件单价当成我们的收入。
    gmv = settle = contrib = 0.0
    for s in erp:
        w = s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"]
        g = _f(w.get("szAmt")) or _f(w["amt"])
        cp = s.get("costParams") or {}
        if g > 0 and _f(cp.get("settleRate")) > 0:
            gmv += g
            settle += g * _f(cp.get("settleRate"))
            contrib += g * _f(cp.get("margin"))
    return {
        "skuTotal": len(skus), "skuErp": len(erp), "skuStore": len(skus) - len(erp),
        "costErp": round(erp_cost, 2), "costTotal": round(tot, 2),
        "costShare": round(erp_cost / tot * 100, 1) if tot else 0.0,
        "gmvErp": round(gmv, 2), "settleAmt": round(settle, 2),
        "settleRate": round(settle / gmv, 4) if gmv else 0.0,
        "breakevenSettle": round(settle / contrib, 2) if contrib > 0 else 0.0,
        "negativeMargin": [{"skuId": s["skuId"], "name": s["name"],
                            "cost": _own(s), "grossPerOrder": s.get("grossPerOrder")}
                           for s in zero],
        "unitWarn": warn, "missing": missing[:40],
        "missingCost": round(sum(x["cost"] for x in missing), 2),
        "skusInErp": len((costs or {}).get("skus") or {}),
        # 新接口口径：多少 SKU 用的是 ERP 直接给的 unitProfit；_period 分布（range=区间有成交，
        # all=区间无成交按全量兜底，spec=入仓品仅资料价）；以及请求了但上游找不到的 SKU
        "unitProfitCount": sum(1 for s in erp
                               if (s.get("costParams") or {}).get("profitSource") == "erp-unitProfit"),
        "periodCounts": {p: sum(1 for s in erp
                                if (s.get("costParams") or {}).get("costPeriod") == p)
                         for p in ("range", "all", "spec")},
        "skuMissing": settings.costs_missing_skus(costs),
    }


def _verdict(r):
    w0, w1, w2 = r["wins"]["w0"], r["wins"]["w1"], r["wins"]["w2"]
    # 每个 SKU 用自己那条保本线；没接入真实成本的，sku_cost_of 已回落成全店保本线。
    # 注意 be==0 是有意义的（到手结算价低于成本 → 保本线不存在），不能当成「没值」
    be = _f(r.get("breakeven"))
    if (r.get("costSource") == "erp") and be <= 0:
        cp = r.get("costParams") or {}
        w_cur = w2 if w2["cost"] > 0 else w1
        est_cur = (r.get("est") or {}).get("w2" if w2["cost"] > 0 else "w1") or {}
        cpa_s, gpo_s = _f(w_cur.get("cpa")), _f(est_cur.get("grossPerOrder"))
        cpa_seg = (f"；CPA ¥{cpa_s:.2f} vs 单均毛利 ¥{gpo_s:.2f}" if cpa_s > 0 and gpo_s > 0 else "")
        return {"tier": "严重亏损", "score": 4,
                "reason": (f"ERP 到手结算价 ¥{_f(cp.get('supply'))} 低于单件成本"
                           f"（货款 {_f(cp.get('productCost'))}+运费 {_f(cp.get('shipping'))}"
                           f"+包材 {_f(cp.get('package'))}+人工 {_f(cp.get('labor'))}），"
                           f"卖一件亏一件，ROI {w_cur['roi']} 无意义{cpa_seg}")}
    be = be or BREAKEVEN_FLAT
    grow = _f(r.get("growLine")) or round(be * GROW_FACTOR, 2)
    latest = w2 if w2["cost"] > 0 else w1
    roi = latest["roi"]
    adCost = latest["cost"]
    est_latest = r["est"]["w2" if w2["cost"] > 0 else "w1"]
    net = est_latest["netProfit"]
    # 平均订单成本（CPA）对比单均毛利：CPA > 单均毛利 ⇔ 每成交一单净亏
    cpa_txt = ""
    _cpa, _gpo = _f(latest.get("cpa")), _f(est_latest.get("grossPerOrder"))
    if _cpa > 0 and _gpo > 0:
        cpa_txt = f"；CPA ¥{_cpa:.2f} vs 单均毛利 ¥{_gpo:.2f}"
    if adCost <= 0:
        return {"tier": "未投放", "score": 9, "reason": "本周无广告花费"}
    if roi >= grow:
        if net <= 0:
            return {"tier": "优化", "score": 1,
                    "reason": f"ROI {roi} 已达放量线 {grow}，但按本 SKU 真实毛利扣广告费后仍为负，先压 CPC 再放量{cpa_txt}"}
        return {"tier": "放大", "score": 0,
                "reason": f"ROI {roi} 高于本 SKU 放量线 {grow}（保本 {be}），且扣广告费后为正{cpa_txt}"}
    if roi >= be:
        return {"tier": "优化", "score": 1,
                "reason": f"ROI {roi} 在本 SKU 保本 {be} 之上、未到放量线 {grow}，仍有抠词/提效空间{cpa_txt}"}
    if net > 0:
        return {"tier": "止损", "score": 2,
                "reason": f"ROI {roi} < 本 SKU 保本 {be}，广告在亏，但自然成交兜住了整体利润{cpa_txt}"}
    return {"tier": "严重亏损", "score": 3,
            "reason": f"ROI {roi} < 本 SKU 保本 {be}，且扣掉广告费后整体估算为负{cpa_txt}"}


# ---------------- 全站营销（独立口径） ----------------
SWA_CALIBER = (
    "全站营销（单品/新品推广）是独立口径：全站投产比 = 全站交易额 ÷ 花费；"
    "全站订单行 = 全站归因订单行，与快车/智能投放的「点击后15天成交订单」不是同一套统计，"
    "所以不与其它页的花费/订单/ROI 相加或直接对比。平台只给到 SPU 汇总；"
    "「生效商品」来自计划二级页，成交/订单按各商品商智成交占比拆、花费按生效商品均分，"
    "仅用于看结构，不能当成平台 SKU 级花费。"
)


def swa_rows(accts):
    """全站营销独立页数据：SPU 计划 + 生效商品 + 未生效商品。

    不进入 `plans` / `skus`（那两页是快车/智能投放口径），避免两种 ROI 混在一张表里。
    """
    swamap = swa_sku_maps(accts)
    out = []
    for a in accts:
        k, label = a["key"], a["label"]
        ids = {}
        for wk in WKEYS:
            w = a["ds"]["wins"][wk]
            for r in (w.get("swa") or {}).get("rows", []):
                spu = str(r.get("sxuId") or "").strip()
                if not spu:
                    continue
                ctype = _i(r.get("_swaType")) or 101
                cid = f"swa:{ctype}:{spu}"
                e = ids.setdefault(cid, {
                    "campaignId": cid, "spu": spu, "type": ctype,
                    "name": r.get("adName") or f"全站营销-{spu}", "wins": {}})
                e["wins"][wk] = _metrics(r.get("impressions"), r.get("clicks"), r.get("cost"),
                                         r.get("totalOrderCnt"), r.get("totalOrderSum"),
                                         r.get("totalCartCnt"))
                e["wins"][wk]["newCustomers"] = _i(r.get("newCustomer180Days"))
        for cid, e in ids.items():
            for wk in WKEYS:
                e["wins"].setdefault(wk, _empty())
            pick = "w2" if e["wins"]["w2"]["cost"] > 0 else "w1"
            latest = e["wins"][pick]
            info = (swamap.get(k) or {}).get(e["spu"]) or {}
            members = [str(x) for x in (info.get("skus") or [])]
            spu_level = not members
            if spu_level:
                # 抓不到 /swa/forbidden/list 的历史 SPU：保留花费，但标注「按 SPU 记账」，
                # 不能伪装成一个 SKU（旧逻辑会悄悄把 SPU 当 SKU 出现在商品表里）
                members = [e["spu"]]
            w = a["ds"]["wins"][pick] or {}
            sz = {}
            for s in w.get("sz") or []:
                if s.get("__summary__"):
                    continue
                sz[str(s.get("skuId") or "")] = s
            alloc = _swa_split(latest["cost"], latest["amt"], latest["ord"], members, w.get("sz"))
            names = info.get("names") or {}
            mem = []
            for sid in members:
                cc, aa, oo = alloc.get(sid, (0.0, 0.0, 0))
                s = sz.get(sid) or {}
                mem.append({"skuId": "" if spu_level else sid,
                            "name": (f"SPU {e['spu']}（未取到投放SKU，按SPU记账）" if spu_level
                                     else (names.get(sid) or (e["name"] if sid == e["spu"]
                                                              else f"SKU {sid}"))),
                            "spuLevel": spu_level,
                            "cost": round(cc, 2), "amt": round(aa, 2), "ord": int(oo),
                            "roi": round(aa / cc, 2) if cc else 0.0,
                            "szAmt": round(_f(s.get("amt")), 2), "szOrders": _i(s.get("orders")),
                            "szQty": round(_f(s.get("qty")), 1),
                            "szVisitors": _i(s.get("visitors"))})
            mem.sort(key=lambda x: -_f(x.get("szAmt")))
            inactive = []
            for sid in info.get("inactive") or []:
                inactive.append({"skuId": sid, "name": names.get(sid) or f"SKU {sid}"})
            e.update({"account": k, "accountLabel": label,
                      "typeLabel": TYPE_LABEL.get(e["type"], "全站营销"),
                      "skuCount": len(members), "members": mem, "inactive": inactive,
                      "newCustomers": _i(latest.get("newCustomers"))})
            out.append(e)
    out.sort(key=lambda p: (-_f(p["wins"]["w2"]["cost"]), -_f(p["wins"]["w1"]["cost"])))
    totals = {}
    for p in out:
        if p["wins"]["w2"]["cost"] <= 0:
            continue
        t = totals.setdefault(p["account"], {"key": p["account"], "label": p["accountLabel"],
                                             "cost": 0.0, "amt": 0.0, "ord": 0,
                                             "newCustomers": 0, "plans": 0})
        m = p["wins"]["w2"]
        t["cost"] += _f(m["cost"])
        t["amt"] += _f(m["amt"])
        t["ord"] += _i(m["ord"])
        t["newCustomers"] += _i(p.get("newCustomers"))
        t["plans"] += 1
    for t in totals.values():
        t["cost"] = round(t["cost"], 2)
        t["amt"] = round(t["amt"], 2)
        t["roi"] = round(t["amt"] / t["cost"], 2) if t["cost"] else 0.0
    return {"caliber": SWA_CALIBER, "plans": out,
            "accounts": sorted(totals.values(), key=lambda x: -x["cost"])}


# ---------------- 计划级 ----------------
def _latest_plan_names(accts, end=None) -> dict:
    """{(账号, campaignId): 最新计划名}：从 end 往前找最近一天有数据的计划行。

    窗口按天聚合时会把同一计划多天的行合成一条、名字取窗口第一天——
    计划中途改过名（如 娃娃菜→娃娃菜+西兰苔→四合一+西兰苔）就会显示旧名，
    所以这里用最后一天的行覆盖成最新名字。
    """
    from . import dailystore as dstore
    out: dict = {}
    if not end:
        return out
    day = str(end)
    for _ in range(7):
        hit = False
        for a in accts:
            payload = dstore.load_day(a["key"], day, "jzt_campaign")
            for r in ((payload or {}).get("rows") or []):
                cid = str(r.get("campaignId") or "")
                if cid and r.get("campaignName"):
                    out[(a["key"], cid)] = r.get("campaignName")
                    hit = True
        if hit:
            break
        day = (_dt.date.fromisoformat(day) - _dt.timedelta(days=1)).isoformat()
    return out


def plan_rows(accts, model, skus=None, end=None):
    """计划级分层。计划可能同时投多个 SKU，所以保本线用「该计划内各 SKU 按成交额加权的毛利率」，
    而不是全店一条线；SKU 里查不到的部分才落回全店毛利率。返回 (out, beOfPlan)。"""
    marginOf = {s["skuId"]: _f(s.get("margin")) for s in (skus or [])}
    srcOf = {s["skuId"]: (s.get("costSource") or "store") for s in (skus or [])}
    upOf = {s["skuId"]: _f(s.get("unitProfit")) for s in (skus or [])}
    priceOf = {s["skuId"]: _f(s.get("unitPrice")) for s in (skus or [])}
    spumap = spu_sku_maps(accts)
    planmap = plan_sku_maps(accts)
    latestNames = _latest_plan_names(accts, end)
    skuAmt = defaultdict(dict)        # (account, campaignId) -> {skuId: 成交额}
    planBe = {}
    out = []
    for a in accts:
        k, label = a["key"], a["label"]
        ids = {}
        for wk in WKEYS:
            w = a["ds"]["wins"][wk]
            for r in (w["sku"] or {}).get("rows", []):
                cid, sid = str(r.get("campaignId")), str(r.get("skuId") or "")
                if sid:
                    e = skuAmt[(k, cid)].setdefault(sid, 0.0)
                    skuAmt[(k, cid)][sid] = e + _f(r.get("totalOrderSum"))
            for r in (w["jzt"] or {}).get("rows", []):
                if _i(r.get("campaignType")) != 153:
                    continue
                cid = str(r.get("campaignId"))
                spu = str(r.get("spuId") or r.get("childProNo") or "").strip()
                if not spu or spu == "0":
                    continue
                # 与 sku_rows 一致：优先按计划行在投 SKU（已扣黑名单）平分，否则计划保本线
                # 会按 SPU 全量成员（含被拉黑的）摊
                psk = ((planmap.get(k) or {}).get(cid) or {}).get("skus") or []
                info = (spumap.get(k) or {}).get(spu) or {}
                members = [str(x) for x in (psk or info.get("skus") or [])] or [spu]
                amt = _f(r.get("totalOrderSum")) / len(members)
                for sid in members:
                    e = skuAmt[(k, cid)].setdefault(sid, 0.0)
                    skuAmt[(k, cid)][sid] = e + amt
            for r in (w["jzt"] or {}).get("rows", []):
                cid = str(r.get("campaignId"))
                e = ids.setdefault(cid, {"campaignId": cid, "name": r.get("campaignName"),
                                         "type": _i(r.get("campaignType")), "wins": {}})
                # 计划改过名（如 娃娃菜→娃娃菜+西兰苔→四合一+西兰苔）时取**最新**的名字：
                # 窗口按 w0→w2 遍历，后面的覆盖前面的
                if r.get("campaignName"):
                    e["name"] = r.get("campaignName")
                if r.get("campaignType") is not None:
                    e["type"] = _i(r.get("campaignType"))
                e["wins"][wk] = _metrics(r.get("impressions"), r.get("clicks"), r.get("cost"),
                                         r.get("totalOrderCnt"), r.get("totalOrderSum"),
                                         r.get("totalCartCnt"))
            for r in (w["camp"] or {}).get("rows", []):
                cid = str(r.get("campaignId"))
                e = ids.setdefault(cid, {"campaignId": cid, "name": r.get("campaignName"),
                                         "type": None, "wins": {}})
                if r.get("campaignName"):
                    e["name"] = r.get("campaignName")
                e["jstWins"] = e.get("jstWins") or {}
                e["jstWins"][wk] = _metrics(r.get("impressions"), r.get("clicks"), r.get("cost"),
                                            r.get("totalOrderCnt"), r.get("totalOrderSum"),
                                            r.get("totalCartCnt"))
            for r in (w["kw"] or {}).get("rows", []):
                cid = str(r.get("campaignId"))
                e = ids.setdefault(cid, {"campaignId": cid, "name": r.get("campaignName"),
                                         "type": None, "wins": {}})
                if r.get("campaignName"):
                    e["name"] = r.get("campaignName")
                # 快车关键词计划兜底认类型（targetingType=2=关键词），
                # 免得概览(jzt) 缺 campaignType 时被归进「其他」
                if e.get("type") is None and _i(r.get("targetingType")) == 2:
                    e["type"] = 2
        for cid, e in ids.items():
            if latestNames.get((k, cid)):
                e["name"] = latestNames[(k, cid)]
            for wk in WKEYS:
                e["wins"].setdefault(wk, _empty())
                if e.get("jstWins"):
                    e["jstWins"].setdefault(wk, _empty())
            latest = e["wins"]["w2"] if e["wins"]["w2"]["cost"] > 0 else e["wins"]["w1"]
            # 该计划的保本线 = 计划内各 SKU 按成交额加权的毛利率的倒数
            pairs = skuAmt.get((k, cid)) or {}
            sm = global_margin(model)
            amt_tot = sum(pairs.values())
            prof = sum(a * _f(marginOf.get(s), sm) for s, a in pairs.items())
            pmargin = round(prof / amt_tot, 4) if amt_tot > 0 else round(sm, 4)
            be = round(1 / pmargin, 2) if pmargin > 0 else 0.0
            planBe[(k, cid)] = be
            grow = round(be * GROW_FACTOR, 2) if be else 0.0
            roi = latest["roi"]
            # 计划级「单件毛利 / 平均订单成本 CPA」：单件毛利按计划内 SKU 成交额加权；
            # 单均毛利 = 单件毛利 × 件/单（件/单 = 客单价 ÷ 加权件单价）；
            # CPA > 单均毛利 ⇔ 每成交一单净亏（与 ROI < 保本同义，但更直观）。
            unit_profit = (sum(a * _f(upOf.get(s)) for s, a in pairs.items()) / amt_tot
                           if amt_tot > 0 else 0.0)
            unit_profit = round(unit_profit, 2)
            uprice = (sum(a * _f(priceOf.get(s)) for s, a in pairs.items()) / amt_tot
                      if amt_tot > 0 else 0.0)
            aov_cur = _f(latest.get("aov"))
            ipo = (aov_cur / uprice) if (uprice > 0 and aov_cur > 0) else 1.0
            ipo = ipo if ipo > 0 else 1.0
            gpo = round(unit_profit * ipo, 2)
            cpa = _f(latest.get("cpa"))
            net_order = round(gpo - cpa, 2) if latest.get("ord") else 0.0
            if latest["cost"] <= 0:
                tier = "未投放"
            elif be <= 0:
                tier = "严重亏损"          # 计划内的货卖一件亏一件，广告只是放大亏损
            elif roi >= grow:
                tier = "放大"
            elif roi >= be:
                tier = "优化"
            else:
                tier = "止损"
            e.update({"account": k, "accountLabel": label, "typeLabel": TYPE_LABEL.get(e["type"], "其他"),
                      "tier": tier, "breakeven": be, "growLine": grow, "planMargin": pmargin,
                      # 单件毛利（元/件）· 平均订单成本 CPA（元/单）· 单均净利（单均毛利 − CPA）
                      "unitProfit": unit_profit, "itemsPerOrder": round(ipo, 2),
                      "profitPerOrder": gpo, "breakevenCpa": gpo,
                      "cpa": cpa, "netPerOrder": net_order, "orders": int(latest.get("ord") or 0),
                      "costMapped": bool(pairs) and any(srcOf.get(s) == "erp" for s in pairs),
                      "deltaRoi": round(e["wins"]["w1"]["roi"] - e["wins"]["w0"]["roi"], 2),
                      "deltaCost": round(e["wins"]["w1"]["cost"] - e["wins"]["w0"]["cost"], 2)})
            out.append(e)
    out.sort(key=lambda p: (-p["wins"]["w1"]["cost"] - p["wins"]["w2"]["cost"],))
    return out, planBe


# ---------------- 搜索词 / 关键词 ----------------
def _terms(df, key):
    out = defaultdict(lambda: {"imp": 0, "clk": 0, "cost": 0.0, "ord": 0, "amt": 0.0, "cart": 0})
    for r in (df or {}).get("rows", []):
        w = r.get(key)
        if w is None:
            continue
        # 搜索词接口不返回 campaignId，只有 campaignName，因此统一用计划名做键
        cid = str(r.get("campaignName") or r.get("campaignId") or "未命名计划")
        t = out[(cid, w)]
        t["imp"] += _i(r.get("impressions"))
        t["clk"] += _i(r.get("clicks"))
        t["cost"] += _f(r.get("cost"))
        t["ord"] += _i(r.get("totalOrderCnt"))
        t["amt"] += _f(r.get("totalOrderSum"))
        t["cart"] += _i(r.get("totalCartCnt"))
    return out


def word_rows(accts, model, beByName=None):
    """词级分层。词报表只有计划名，所以保本线按「该计划内 SKU 加权保本线」取；
    计划里没匹配到任何真实成本 SKU 时退回全店线。"""
    beByName = beByName or {}
    per_account = {}
    for a in accts:
        k = a["key"]
        res = {}
        for wk in WKEYS:
            w = a["ds"]["wins"][wk]
            sw = _terms(w["sw"], "searchTerm")
            kw = _terms(w["kw"], "keywordName")
            byPlan = defaultdict(lambda: {"sw": [], "kw": [], "totCost": 0.0})
            for (cid, word), t in sw.items():
                be = _f(beByName.get((k, cid))) or BREAKEVEN_FLAT
                byPlan[cid]["sw"].append(_word_dict(word, t, be))
                byPlan[cid]["totCost"] += t["cost"]
            for (cid, word), t in kw.items():
                be = _f(beByName.get((k, cid))) or BREAKEVEN_FLAT
                byPlan[cid]["kw"].append(_word_dict(word, t, be))
            for cid, v in byPlan.items():
                for key in ("sw", "kw"):
                    v[key].sort(key=lambda x: -x["cost"])
            res[wk] = byPlan
        per_account[k] = res
    return per_account


def _word_dict(word, t, be):
    roi = t["amt"] / t["cost"] if t["cost"] else 0.0
    kind = "other"
    if t["ord"] >= GOOD_MIN_ORD and t["cost"] > 0 and roi > be:
        kind = "good"
    if t["cost"] >= WASTE_MIN and t["ord"] == 0:
        kind = "waste"
    if t["cost"] >= LOW_MIN and t["ord"] > 0 and roi < be:
        kind = "low"
    return {"word": word, "cost": round(t["cost"], 2), "amt": round(t["amt"], 2),
            "ord": t["ord"], "clk": t["clk"], "imp": t["imp"],
            "roi": round(roi, 2), "kind": kind, "be": round(be, 2)}


# ---------------- 操作日志 ----------------
_SYS = ("系统操作", "自动提升预算")
# 这些操作偏"文案/配置"，对投产比影响很小，不进入复盘时间线（仍计入操作总数）
LOW_VALUE_OPS = ("修改计划名称", "推广计划名称修改", "推广单元名称修改", "开启稳赚计划",
                 "关闭稳赚计划", "添加创意", "创建单元", "添加商品", "编辑黑名单SKU",
                 "更新补贴券状态", "修改创意")


def _decode(s):
    return (str(s or "").replace("&ldquo;", '"').replace("&rdquo;", '"').replace("&quot;", '"')
            .replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&nbsp;", " ")
            .replace("<<<LOG_SEPARATION>>>", " ｜ ").replace("&lsquo;", "'").replace("&rsquo;", "'"))


def _clean(s):
    return re.sub(r"\s+", " ", _decode(s)).strip()


def op_rows(accts, start=None, end=None):
    """操作日志：优先从按天库读区间内的记录（读不到再退回老的 data/oplog.json）。"""
    from . import dailystore as dstore
    out = []
    for a in accts:
        k, label = a["key"], a["label"]
        rows, seen = [], set()
        if start and end:
            for day in dstore.day_span(start, end):
                payload = dstore.load_day(k, day, "oplog")
                for r in (payload or {}).get("rows", []):
                    key = "|".join(str(r.get(x)) for x in
                                   ("optTime", "actionObjectId", "operationContent", "operationDetails"))
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append(r)
        if not rows:
            d = store.load("oplog", k)
            rows = (d or {}).get("rows", [])
        for r in rows:
            t = str(r.get("optTime") or "")
            content = r.get("operationContent") or ""
            operator = r.get("operator") or ""
            manual = operator not in _SYS
            out.append({
                "account": k, "accountLabel": label, "time": t, "day": t[:10],
                "level": r.get("_level"), "content": content,
                "target": r.get("actionObject"), "targetId": str(r.get("actionObjectId") or ""),
                "operator": operator, "manual": manual,
                "detail": _clean(r.get("operationDetails"))[:600],
                "from": r.get("requestFrom"),
                "kind": _op_kind(content, r.get("operationDetails") or ""),
            })
    out.sort(key=lambda x: x["time"])
    return out


def _op_kind(content, detail):
    c = content or ""
    d = detail or ""
    if "自动提升预算" in c:
        return "autoBudget"
    if "删除计划" in c:
        return "delete"
    if "创建计划" in c:
        return "create"
    if "黑名单" in c or "黑名单" in d:
        return "blacklist"
    if "暂停" in d or "状态修改" in c:
        return "status"
    if "否定词" in c or "否定" in d:
        return "negative"
    if "出价" in c or "投产比" in d or "成本控制" in d or "溢价" in d:
        return "bid"
    if "预算" in c:
        return "budget"
    if "创意" in c or "商品" in c:
        return "creative"
    if "关键词" in c:
        return "keyword"
    return "other"


# ---------------- 调整复盘（日粒度前后对比）----------------
def _daily_series(account: str, cid, start: str, end: str) -> dict:
    """从按天库取某个计划在 [start,end] 的逐日表现。"""
    from . import dailystore as dstore
    out = {}
    for day in dstore.day_span(start, end):
        payload = dstore.load_day(account, day, "jst_campaign")
        if not payload:
            continue
        cost = amt = 0.0
        ordv = clk = imp = 0
        found = False
        for r in payload.get("rows", []):
            if str(r.get("campaignId")) != str(cid):
                continue
            found = True
            cost += _f(r.get("cost"))
            amt += _f(r.get("totalOrderSum"))
            ordv += _i(r.get("totalOrderCnt"))
            clk += _i(r.get("clicks"))
            imp += _i(r.get("impressions"))
        if found:
            out[day] = {"cost": cost, "amt": amt, "ord": ordv, "clk": clk, "imp": imp}
    return out


def _slice(series, start, end):
    days = [d for d in series if start <= d <= end]
    v = {"cost": 0.0, "amt": 0.0, "ord": 0, "clk": 0, "imp": 0}
    for d in days:
        for k2 in v:
            v[k2] += series[d][k2]
    n = max(len(days), 1)
    return {"days": len(days), "cost": round(v["cost"], 2), "amt": round(v["amt"], 2),
            "ord": v["ord"], "clk": v["clk"], "imp": v["imp"],
            "roi": round(v["amt"] / v["cost"], 2) if v["cost"] else 0.0,
            "dailyCost": round(v["cost"] / n, 2), "dailyAmt": round(v["amt"] / n, 2),
            "dailyOrd": round(v["ord"] / n, 2)}


def _wk_slice(p, wk):
    m = p["wins"][wk]
    return {"days": 7, "cost": round(_f(m["cost"]), 2), "amt": round(_f(m["amt"]), 2),
            "ord": _i(m["ord"]), "clk": _i(m["clk"]), "imp": _i(m["imp"]),
            "roi": round(_f(m["roi"]), 2),
            "dailyCost": round(_f(m["cost"]) / 7, 2), "dailyAmt": round(_f(m["amt"]) / 7, 2),
            "dailyOrd": round(_i(m["ord"]) / 7, 2)}


def adjustments(accts, ops, plans, windows=None, span_from=None, span_to=None):
    """把人工调整与「调整前7天 / 调整后7天」效果对齐，给出判定。"""
    windows = windows or WINDOWS
    planIdx = {}
    for p in plans:
        planIdx[(p["account"], p["campaignId"])] = p
    # 全站智能（153）的操作日志里 actionObjectId 是 **SPU id**，不是 campaignId；
    # 用「计划→SPU」映射把它对回计划，否则调目标投产比/拉黑 SKU 会挂不到计划上
    planBySpu = {}
    for a in accts:
        blob = _load("spu_plan_skus", a["key"]) or {}
        for cid, v in (blob.get("map") or {}).items():
            spu = str((v or {}).get("spu") or "")
            if spu:
                planBySpu.setdefault((a["key"], spu), str(cid))

    out = []
    for op in ops:
        if not op["manual"]:
            continue
        if op["level"] != "campaign":
            continue
        if span_from and op["day"] < span_from:
            continue
        if span_to and op["day"] > span_to:
            continue
        if any(k in (op["content"] or "") for k in LOW_VALUE_OPS):
            continue
        acct = next((a for a in accts if a["key"] == op["account"]), None)
        if not acct:
            continue
        # 通过 campaignId 匹配；153 计划先按 SPU 映射对回；否则用名称匹配
        cid, pname = op["targetId"], op["target"]
        p = planIdx.get((op["account"], cid))
        if not p:
            alt = planBySpu.get((op["account"], cid))
            if alt:
                p = planIdx.get((op["account"], alt))
        if not p:
            p = next((x for x in plans if x["account"] == op["account"] and
                      (x["name"] == pname or (pname and pname in (x["name"] or ""))
                       or (x["name"] and x["name"] in (pname or "")))), None)
        day = op["day"]
        if day:
            dd = _dt.date.fromisoformat(day)
            s_lo = (dd - _dt.timedelta(days=8)).isoformat()
            s_hi = (dd + _dt.timedelta(days=8)).isoformat()
        else:
            s_lo = s_hi = ""
        series = {}
        if day:
            series = _daily_series(op["account"], (p or {}).get("campaignId") or cid, s_lo, s_hi)
        win = None
        if series and day:
            d0 = _dt.date.fromisoformat(day)
            before = _slice(series, (d0 - _dt.timedelta(days=7)).isoformat(), (d0 - _dt.timedelta(days=1)).isoformat())
            after = _slice(series, (d0 + _dt.timedelta(days=1)).isoformat(), (d0 + _dt.timedelta(days=7)).isoformat())
            win = "日粒度"
            if before["days"] < 3 or after["days"] < 3:
                before = after = None
        else:
            before = after = None
        # 没有日粒度数据（例如「全站智能推广」不在智能投放日报里）→ 退化为窗口前后对比
        if before is None and p is not None and day:
            idx = None
            for i, (wkey, ws, we, _l) in enumerate(windows):
                if ws <= day <= we:
                    idx = i
                    break
            if idx is None:
                idx = len(windows) - 1 if day > windows[-1][2] else 0
            before_i = max(idx - 1, 0)
            after_i = idx if idx == len(windows) - 1 else idx + 1
            before = _wk_slice(p, windows[before_i][0])
            after = _wk_slice(p, windows[after_i][0])
            win = f"窗口 {windows[before_i][0]}→{windows[after_i][0]}"
        verdict, note = _judge(op, before, after, p)
        out.append({**op, "plan": p["name"] if p else op["target"],
                    "campaignId": p["campaignId"] if p else cid,
                    "before": before, "after": after, "basis": win,
                    "verdict": verdict, "note": note,
                    "type": (p or {}).get("typeLabel")})
    out.sort(key=lambda x: x["time"])
    return out


def _judge(op, before, after, plan):
    if not before or not after or before["days"] < 3 or after["days"] < 3:
        return "无法评估", "该计划缺少足够的日粒度数据（新计划或被删除）"
    be = _f((plan or {}).get("breakeven")) or BREAKEVEN_FLAT
    dr = after["roi"] - before["roi"]
    dc = after["dailyCost"] - before["dailyCost"]
    da = after["dailyAmt"] - before["dailyAmt"]
    kind = op["kind"]
    if before["cost"] <= 0 and after["cost"] <= 0:
        return "无花费", "该计划在调整前后都没有广告花费，无法评估效果"
    # 调整前没有基线花费（新建计划 / 长期暂停）时，不能把「0 → X」当成提效
    if before["cost"] <= 1 and kind != "delete":
        m0 = re.search(r'由[“"\']?([^”"\']+)[”"\']?修改为[“"\']?([^”"\']+)[“"\']?', op["detail"] or "")
        revived = bool(m0 and "暂停" in m0.group(1) and ("有效" in m0.group(2) or "启动" in m0.group(2)))
        if revived:
            if after["roi"] >= be:
                return "正确", f"重启后 ROI {after['roi']} 已达保本 {be}（重启前处于暂停、无花费）"
            return "存疑", f"重启后 ROI {after['roi']} 仍低于保本 {be}，日均花费 ¥{after['dailyCost']:.0f}"
        return "无基线", "调整前 7 天该计划没有花费（新建或长期未投），无法与调整后对比"
    if kind == "delete":
        return "已止损", (f"删除前日均花费 ¥{before['dailyCost']:.0f}、ROI {before['roi']}；"
                          f"删除后不再产生费用")
    if kind == "status":
        m = re.search(r'由[“"\']?([^”"\']+)[”"\']?修改为[“"\']?([^”"\']+)[”"\']?', op["detail"] or "")
        to = m.group(2).strip() if m else ""
        frm = m.group(1).strip() if m else ""
        if "暂停" in to or "删除" in to:
            return "已止损", f"暂停前日均花费 ¥{before['dailyCost']:.0f}、ROI {before['roi']}"
        if "暂停" in frm and ("有效" in to or "启动" in to):
            if after["roi"] >= be or (after["roi"] > before["roi"] and after["dailyAmt"] > before["dailyAmt"]):
                return "正确", (f"重启后日均成交 ¥{before['dailyAmt']:.0f} → ¥{after['dailyAmt']:.0f}，"
                                f"ROI {before['roi']} → {after['roi']}")
            return "存疑", f"重启后 ROI {before['roi']} → {after['roi']}，尚未达到保本 {be}"
        return "待观察", f"状态变更后 ROI {before['roi']} → {after['roi']}"
    if kind == "blacklist":
        if after["roi"] >= be:
            return "正确", f"拉黑 SKU 后 ROI {before['roi']} → {after['roi']}，已达保本 {be}"
        if dr > 0:
            return "有效但不彻底", f"拉黑 SKU 后 ROI 提升 {dr:+.2f}（{before['roi']} → {after['roi']}），仍低于保本 {be}"
        return "待观察", f"拉黑 SKU 后 ROI {before['roi']} → {after['roi']}（保本 {be}）"
    if kind == "negative":
        if before["roi"] < be and after["roi"] >= be:
            return "正确", f"否定后 ROI {before['roi']} → {after['roi']}，由亏转平"
        if dr > 0:
            return "有效但不彻底", f"否定后 ROI 提升 {dr:+.2f}（{before['roi']} → {after['roi']}）"
        return "存疑", f"否定后 ROI 未改善（{before['roi']} → {after['roi']}）"
    if kind == "bid":
        low = "投产比" in op["detail"] and "下调" in op["detail"] or "由" in op["detail"]
        if dr >= 0.3 and da >= 0:
            return "正确", f"调价后 ROI {before['roi']} → {after['roi']}（{dr:+.2f}），日均成交 ¥{before['dailyAmt']:.0f} → ¥{after['dailyAmt']:.0f}"
        if dr <= -0.3:
            return "有问题", f"调价后 ROI 掉 {dr:+.2f}（{before['roi']} → {after['roi']}），日均花费 ¥{before['dailyCost']:.0f} → ¥{after['dailyCost']:.0f}"
        return "效果不明显", f"调价后 ROI {before['roi']} → {after['roi']}，变化不大"
    if kind == "budget":
        if after["roi"] >= be and da > 0:
            return "正确", f"加预算后日均成交 +¥{da:.0f}，ROI 仍 {after['roi']}（≥保本 {be}）"
        if after["roi"] < be:
            return "有问题", f"加预算后 ROI 掉到 {after['roi']}（<保本 {be}），日均花费 +¥{dc:.0f}"
        return "效果不明显", f"预算调整后 ROI {before['roi']} → {after['roi']}"
    if kind == "creative":
        if dr >= 0.3:
            return "正确", f"改创意后 ROI {before['roi']} → {after['roi']}"
        if dr <= -0.3:
            return "有问题", f"改创意后 ROI {before['roi']} → {after['roi']}"
        return "效果不明显", f"改创意后 ROI {before['roi']} → {after['roi']}"
    if kind == "create":
        return "观察中", "新建计划，待积累数据"
    return "待观察", f"调整后 ROI {before['roi']} → {after['roi']}"


# 覆盖检查要看的数据源：广告（京准通概览）决定花费/成交，商智决定店铺成交与净利。
# 以前只看 jzt_campaign，商智缺了半个月却不报警（雪莲果那类"商智总成交偏低"就是这么漏掉的）。
COV_SOURCES = [("广告", "jzt_campaign"), ("商智", "sz_product")]


def _compress_days(days: list[str]) -> str:
    """['2026-10-01'…'2026-10-16'] → '10-01~10-16'；零散天用顿号连。"""
    if not days:
        return ""
    ds = sorted(days)
    spans: list[list[str]] = []
    for d in ds:
        if spans and (_plus_day(spans[-1][1]) == d):
            spans[-1][1] = d
        else:
            spans.append([d, d])
    parts = []
    for a, b in spans:
        parts.append(f"{a[5:]}~{b[5:]}" if a != b else a[5:])
    return "、".join(parts)


def _plus_day(day: str) -> str:
    try:
        return (_dt.date.fromisoformat(day) + _dt.timedelta(days=1)).isoformat()
    except (TypeError, ValueError):
        return ""


def _coverage_block(active, wins):
    """每个窗口、每个数据源实际有几天数据 —— 用于提示「区间里有空洞」。"""
    from . import dailystore as dstore
    out = {}
    for a in active:
        per = {}
        for wk, s, e, _lab in wins:
            span = dstore.day_span(s, e)
            want = len(span)
            src = {}
            for name, kind in COV_SOURCES:
                w = dstore.load_window(a["key"], kind, s, e)
                days = set((w or {}).get("days") or [])
                miss = [d for d in span if d not in days]
                src[name] = {"want": want, "got": len(span) - len(miss),
                             "complete": not miss,
                             "missing": _compress_days(miss)}
            got = src["广告"]["got"]
            per[wk] = {"want": want, "got": got, "complete": got >= want,
                       "sources": src}
        out[a["key"]] = per
    return out


# ---------------- 定向类（人群 / 地域）----------------
def _num(v, d=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def targeting_rows(active, wins):
    """人群（DMP 人群包）与地域的按窗口聚合。

    返回 {"crowd": {account: {wk: [{...}]}}, "area": {account: {wk: [{...}]}}}。
    这两个维度是「有没有在用定向」的直接证据：
      * 人群包只有「默认浏览/购买人群」→ 说明没建自定义 DMP 人群；
      * 地域只有少数几个省有花费 → 说明没做地域屏蔽/分层。
    """
    from . import dailystore as dstore
    out = {"crowd": {}, "area": {}}
    for a in active:
        key = a["key"]
        out["crowd"][key] = {}
        out["area"][key] = {}
        for kind in ("crowd", "area"):
            for wk, s, e, _lab in wins:
                w = dstore.load_window(key, kind, s, e)
                rows = (w or {}).get("rows") or []
                items = []
                for r in rows:
                    cost = _num(r.get("cost"))
                    amt = _num(r.get("totalOrderSum"))
                    ordv = _num(r.get("totalOrderCnt"))
                    imp = _num(r.get("impressions"))
                    clk = _num(r.get("clicks"))
                    if cost <= 0 and imp <= 0:
                        continue
                    if kind == "crowd":
                        items.append({
                            "name": r.get("dmpName") or "—",
                            "crowdId": r.get("crowdId"),
                            "plan": r.get("campaignName"),
                            "cost": round(cost, 1), "amt": round(amt, 1), "ord": int(ordv),
                            "roi": round(amt / cost, 2) if cost else 0.0,
                            "ctr": round(clk / imp * 100, 2) if imp else 0.0,
                            "imp": int(imp), "clk": int(clk),
                            "newCustomers": int(_num(r.get("newCustomersCnt"))),
                            "newGmv": round(_num(r.get("newCustomersGMV")), 1),
                            "dealUsers": int(_num(r.get("dealUserCnt"))),
                        })
                    else:
                        items.append({
                            "name": r.get("mappedAreaName") or "其他",
                            "cost": round(cost, 1), "amt": round(amt, 1), "ord": int(ordv),
                            "roi": round(amt / cost, 2) if cost else 0.0,
                            "ctr": round(clk / imp * 100, 2) if imp else 0.0,
                            "imp": int(imp), "clk": int(clk),
                        })
                items.sort(key=lambda x: -x["cost"])
                out[kind][key][wk] = items
    return out


def targeting_gaps(targeting, accts):
    """由代码先算出「定向是否在用」的客观缺口，供 AI 引用（不臆测）。"""
    gaps = []
    for a in accts:
        key = a["key"]
        label = a.get("label") or key
        crowd_w2 = (targeting["crowd"].get(key) or {}).get("w2") or []
        names = {c["name"] for c in crowd_w2 if c.get("name") and c["name"] != "—"}
        custom = {n for n in names if "默认" not in n}
        if not crowd_w2:
            gaps.append({"account": key, "label": label, "type": "crowd",
                         "finding": "本期没有任何人群维度花费：说明未启用人群定向（或全部计划都没有人群包）。",
                         "suggest": "对吃人群的品（高客单/小众精准）加 DMP 人群定向并做低出高溢。"})
        elif not custom:
            gaps.append({"account": key, "label": label, "type": "crowd",
                         "finding": f"本期人群花费全部来自系统默认人群（{ '、'.join(sorted(names)) }），"
                                    "没有自定义 DMP 人群包。",
                         "suggest": "用 DMP 建「竞品人群 / 店铺行为人群 / 八大人群」并单开计划测试。"})
        area_w2 = (targeting["area"].get(key) or {}).get("w2") or []
        if area_w2:
            total_cost = sum(x["cost"] for x in area_w2) or 1.0
            bad = [x for x in area_w2 if x["cost"] >= 50 and x["roi"] <= 0]
            heavy = sorted(area_w2, key=lambda x: -x["cost"])[:5]
            gaps.append({"account": key, "label": label, "type": "area",
                         "finding": f"本期覆盖 {len(area_w2)} 个地域；花费前五："
                                    + "、".join(f"{x['name']}({x['cost']}元/ROI{x['roi']})" for x in heavy)
                                    + (f"；其中有 {len(bad)} 个地域花费≥50 且 0 成交。" if bad else "。"),
                         "suggest": "对高花费低投产的地域考虑降价或屏蔽；对高投产地域提高出价比例。"})
        else:
            gaps.append({"account": key, "label": label, "type": "area",
                         "finding": "本期没有地域维度数据（该账号本轮未抓到或该产品线不支持）。",
                         "suggest": "核对是否开启了只投目标地域的设置。"})
    return gaps


# ---------------- 分时（京准通列表行「趋势」）----------------
# 分时数据只在夜间抓取时抓「昨天」那一天，所以它描述的是「最近一天的小时分布」，
# 而不是所选区间的分布 —— 文案里必须写清日期，否则会被当成区间结论。
_HOUR_BAD_RATIO = 0.6      # 低于全天均值这个倍数 → 问题时段
_HOUR_MIN_SHARE = 3.0      # 且花费占比 ≥ 该百分比才值得动手
_SWEET_MIN_COST = 10.0     # 好时段至少要花到这个钱
_PLAN_BAD_MIN_COST = 20.0  # 计划内单时段问题的最小花费
_PLAN_MIN_TOTAL = 50.0     # 计划全天最小花费（太小没意义）


def _hour_metrics(rows: list) -> dict:
    cost = sum(_f(r.get("cost")) for r in rows)
    amt = sum(_f(r.get("totalOrderSum")) for r in rows)
    clk = sum(_i(r.get("clicks")) for r in rows)
    imp = sum(_i(r.get("impressions")) for r in rows)
    cnt = sum(_i(r.get("totalOrderCnt")) for r in rows)
    return {"cost": round(cost, 2), "amt": round(amt, 2),
            "roi": round(amt / cost, 2) if cost else 0.0,
            "cnt": cnt, "clicks": clk, "impressions": imp,
            "cpc": round(cost / clk, 2) if clk else 0.0,
            "cpm": round(cost / imp * 1000, 2) if imp else 0.0}


def hourly_rows(active, wins):
    """分时曲线：每账号 24 小时表 + 计划级 24 小时表。

    ROI / CPC 等派生指标在这里现算（库里只存原始可加指标），
    这样跨天聚合不会把「先算好的比率」再加一遍。
    """
    from . import dailystore as dstore
    out = {}
    wk = wins[-1]
    s, e = wk[1], wk[2]
    for a in active:
        key = a["key"]
        block = dstore.load_window(key, "hourly", s, e) or {}
        rows = block.get("rows") or []
        days = block.get("days") or []
        label = a.get("label") or key
        if not rows:
            out[key] = {"label": label, "available": False, "days": [], "range": [s, e],
                        "hours": [], "plans": [], "totals": _hour_metrics([])}
            continue
        acc_rows = [r for r in rows if r.get("level") == "account"]
        totals = _hour_metrics(acc_rows)
        hours = []
        for r in acc_rows:
            m = _hour_metrics([r])
            m["hour"] = _i(r.get("hour"))
            m["share"] = (round(m["cost"] / totals["cost"] * 100, 1)
                          if totals["cost"] else 0.0)
            hours.append(m)
        hours.sort(key=lambda x: x["hour"])

        by_plan: dict = {}
        order: list = []
        for r in rows:
            if r.get("level") != "plan":
                continue
            cid = r.get("campaignId")
            g = by_plan.get(cid)
            if g is None:
                g = {"campaignId": cid, "name": r.get("campaignName"), "rows": []}
                by_plan[cid] = g
                order.append(cid)
            g["rows"].append(r)
        plans = []
        for cid in order:
            g = by_plan[cid]
            t = _hour_metrics(g["rows"])
            if t["cost"] <= 0:
                continue
            hs = []
            for r in g["rows"]:
                m = _hour_metrics([r])
                m["hour"] = _i(r.get("hour"))
                hs.append(m)
            hs.sort(key=lambda x: x["hour"])
            plans.append({"campaignId": cid, "name": g["name"], "hours": hs, **t})
        plans.sort(key=lambda x: -x["cost"])
        out[key] = {"label": label, "available": True, "days": days, "range": [s, e],
                    "hours": hours, "totals": totals, "plans": plans[:30]}
    return out


def hourly_gaps(hourly, accts):
    """由代码算出「哪些时段在烧钱 / 哪些时段值得加」，供 AI 直接引用（不臆测）。"""
    gaps = []
    for a in accts:
        key = a["key"]
        b = hourly.get(key) or {}
        if not b.get("available"):
            continue
        label = b.get("label") or key
        tot = b.get("totals") or {}
        avg = _f(tot.get("roi"))
        if not tot.get("cost") or not avg:
            continue
        day_txt = "、".join(b.get("days") or []) or "最近一天"
        hours = b.get("hours") or []
        waste = [h for h in hours if h["cost"] > 0
                 and h["share"] >= _HOUR_MIN_SHARE and h["roi"] < avg * _HOUR_BAD_RATIO]
        waste.sort(key=lambda x: -x["cost"])
        sweet = [h for h in hours if h["cost"] >= _SWEET_MIN_COST and h["roi"] > avg * 1.3]
        sweet.sort(key=lambda x: -x["roi"])
        if waste:
            gaps.append({
                "account": key, "label": label, "type": "hour", "day": day_txt,
                "finding": (f"{day_txt} 分时：全天花费 ¥{tot['cost']:,.0f}、ROI {avg}；"
                            f"有 {len(waste)} 个时段花费占比≥{_HOUR_MIN_SHARE:.0f}% 且 ROI 低于全天均值的 "
                            f"{_HOUR_BAD_RATIO:.0%}：" + "、".join(
                                f"{h['hour']:02d}点(¥{h['cost']:.0f}/ROI{h['roi']}"
                                + (f"/CPC¥{h['cpc']:.2f}" if h["cpc"] else "") + ")"
                                for h in waste[:6])),
                "suggest": "对这些时段设分时折扣/降价（先 30%~50% 试），把预算挪到高 ROI 时段。",
            })
        if sweet:
            gaps.append({
                "account": key, "label": label, "type": "hour", "day": day_txt,
                "finding": (f"{day_txt} 高 ROI 时段：" + "、".join(
                    f"{h['hour']:02d}点(¥{h['cost']:.0f}/ROI{h['roi']})" for h in sweet[:6])),
                "suggest": "这些时段适当提价/放宽预算，抢更多高转化流量。",
            })
        for p in (b.get("plans") or [])[:12]:
            pr = _f(p.get("roi"))
            if _f(p.get("cost")) < _PLAN_MIN_TOTAL or not pr:
                continue
            bad = [h for h in p["hours"] if h["cost"] >= _PLAN_BAD_MIN_COST and h["roi"] < pr * 0.5]
            bad.sort(key=lambda x: -x["cost"])
            if bad:
                gaps.append({
                    "account": key, "label": label, "type": "hour_plan", "day": day_txt,
                    "plan": p.get("name"),
                    "finding": (f"{day_txt} 计划「{str(p.get('name') or '')[:18]}」全天花费 "
                                f"¥{p['cost']:,.0f}/ROI {pr}，但 " + "、".join(
                                    f"{h['hour']:02d}点(¥{h['cost']:.0f}/ROI{h['roi']})" for h in bad[:4])
                                + " 明显低于它自己的全天水平"),
                    "suggest": "只对这几个时段降价，不要整体关停该计划（它其它时段是赚的）。",
                })
    return gaps


# ---------------- 决策建议 ----------------
def _acct_label(accts) -> str:
    """按实际参与分析的账号生成措辞，避免只选一个账号时还写「两账号」。"""
    labels = [a.get("label") or a.get("key") for a in accts]
    if len(labels) == 2:
        return "两账号"
    if len(labels) == 1:
        return labels[0]
    return "、".join(labels)


def _op_span(ops) -> str:
    days = sorted({o["day"] for o in ops if o["day"]})
    return f"{days[0]} ~ {days[-1]}" if days else "窗口内"


def build_advice(accts, totals, skus, plans, ops, words, adj):
    combined = {}
    for wk in WKEYS:
        ms = [totals[a["key"]][wk] for a in accts if a["hasData"]]
        combined[wk] = _metrics(sum(m["imp"] for m in ms), sum(m["clk"] for m in ms),
                                sum(m["cost"] for m in ms), sum(m["ord"] for m in ms),
                                sum(m["amt"] for m in ms), sum(m["cart"] for m in ms))
        jst = [m["jst"] for m in ms]
        combined[wk]["jst"] = _metrics(sum(m["imp"] for m in jst), sum(m["clk"] for m in jst),
                                       sum(m["cost"] for m in jst), sum(m["ord"] for m in jst),
                                       sum(m["amt"] for m in jst), sum(m["cart"] for m in jst))
        szAmt = sum((m["sz"] or {}).get("amt", 0.0) for m in ms)
        combined[wk]["szAmt"] = round(szAmt, 2)
        combined[wk]["adShare"] = round(combined[wk]["amt"] / szAmt * 100, 1) if szAmt else None

    c0, c1, c2 = combined["w0"], combined["w1"], combined["w2"]
    manual = [o for o in ops if o["manual"]]
    right = [o for o in adj if o["verdict"] == "正确"]
    wrong = [o for o in adj if o["verdict"] == "有问题"]
    stop = [s for s in skus if s["verdict"]["tier"] in ("止损", "严重亏损") and
            (s["wins"]["w2"]["cost"] > 0 or s["wins"]["w1"]["cost"] > 0)]
    grow = [s for s in skus if s["verdict"]["tier"] == "放大"]

    def _own(s):
        """该 SKU 的「本期花费」：与 stop/grow 的取数口径保持一致。"""
        w = s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"]
        return w["cost"]
    erpS = [s for s in skus if s.get("costSource") == "erp"]
    _all = sum(_own(s) for s in skus)
    erpShare = round(sum(_own(s) for s in erpS) / _all * 100, 1) if _all else 0.0
    negMargin = [s for s in erpS if _f(s.get("breakeven")) <= 0]
    negNames = "、".join((s["name"] or s["skuId"])[:16] for s in negMargin[:6])
    if len(negMargin) > 6:
        negNames += " 等"

    stopCost = sum((s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"])["cost"] for s in stop)
    stopAmt = sum((s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"])["amt"] for s in stop)
    growCost = sum((s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"])["cost"] for s in grow)
    growAmt = sum((s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"])["amt"] for s in grow)
    last = c2 if c2["cost"] > 0 else c1
    targetRoi = round(growAmt / growCost, 2) if growCost else 4.0
    estGain = round(stopCost * (targetRoi - (stopAmt / stopCost if stopCost else 0)), 2)
    roiAfter = round((last["amt"] + estGain) / last["cost"], 2) if last["cost"] else 0.0

    autoBudget = sum(1 for o in ops if o["kind"] == "autoBudget")
    _ev = {"正确", "有问题", "效果不明显", "存疑", "有效但不彻底", "已止损"}
    evaluable = [o for o in adj if o["verdict"] in _ev]
    unevaluable = len(adj) - len(evaluable)
    # 平均订单成本（CPA）视角：CPA > 单均毛利 = 每成交一单净亏，比 ROI 更直观
    over_cpa = [p for p in plans
                if _f((p.get("wins") or {}).get("w2", {}).get("cost")) > 0
                and _f(p.get("cpa")) > 0 and _f(p.get("profitPerOrder")) > 0
                and _f(p.get("netPerOrder")) < 0]
    over_cost = sum(_f((p.get("wins") or {}).get("w2", {}).get("cost")) for p in over_cpa)
    over_names = "、".join((p.get("name") or str(p.get("campaignId") or ""))[:16]
                          for p in sorted(over_cpa,
                                          key=lambda x: -_f((x.get("wins") or {}).get("w2", {}).get("cost")))[:4])
    summary = [
        (f"{_acct_label(accts)}合计：花费 ¥{c0['cost']:,.0f} → ¥{c1['cost']:,.0f} → ¥{c2['cost']:,.0f}；"
         f"成交 ¥{c0['amt']:,.0f} → ¥{c1['amt']:,.0f} → ¥{c2['amt']:,.0f}；"
         f"ROI {c0['roi']} → {c1['roi']} → {c2['roi']}"),
        (f"所选区间{_acct_label(accts)}商智总成交 ¥{(c2['szAmt']):,.0f}，广告贡献 "
         + (f"{c2['adShare']}%" if c2.get("adShare") is not None else "缺失（该区间无商智数据）")
         + "（广告成交/店铺总成交）"),
        (f"{_op_span(ops)} 共 {len(ops)} 条快车操作日志：人工操作 {len(manual)} 条、"
         f"系统「自动提升预算」{autoBudget} 条。真正能对比前后 7 天效果的 {len(evaluable)} 条里，"
         f"{len(right)} 条正确、{len(wrong)} 条有问题、"
         f"{len([o for o in adj if o['verdict'] == '效果不明显'])} 条效果不明显、"
         f"{len([o for o in adj if o['verdict'] == '存疑'])} 条存疑；"
         f"另有 {unevaluable} 条因新建/删除/无花费无法对比"),
        (f"按平均订单成本看：{len(over_cpa)} 个计划 CPA 已高于单均毛利"
         f"（每成交一单净亏），合计花费 ¥{over_cost:,.0f}：{over_names}"
         + (" 等" if len(over_cpa) > 4 else "") if over_cpa else ""),
        (f"所选区间仍有 {len(stop)} 个 SKU 的广告 ROI 低于「各自」的保本线"
         f"（真实成本覆盖 {erpShare:.0f}% 的花费），合计花费 ¥{stopCost:,.0f}"
         f"（占 {stopCost / last['cost'] * 100:.0f}%），这部分是主要失血点" if last["cost"] else ""),
        (f"其中 {len(negMargin)} 个 SKU 按 ERP 到手结算价算出「卖一件亏一件」"
         f"（到手结算价 < 货款+运费+包材+人工），不投广告也在亏：{negNames}" if negMargin else ""),
        (f"若把上述花费转移到 ROI≈{targetRoi} 的高效 SKU，预计多产出 ¥{estGain:,.0f}，"
         f"整体 ROI 可由 {last['roi']} 提升到约 {roiAfter}"),
    ]
    return {"summary": [s for s in summary if s], "combined": combined,
            "right": [o for o in right], "wrong": [o for o in wrong],
            "stop": [{"skuId": s["skuId"], "name": s["name"],
                      "cost": (s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"])["cost"],
                      "roi": (s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"])["roi"],
                      "breakeven": s["breakeven"], "costSource": s.get("costSource") or "store",
                      "unitPrice": s.get("unitPrice"), "grossPerOrder": s.get("grossPerOrder"),
                      "netProfit": s["est"]["w2"]["netProfit"]}
                     for s in sorted(stop, key=lambda x: -(x["wins"]["w2"] if x["wins"]["w2"]["cost"] > 0 else x["wins"]["w1"])["cost"])],
            "grow": [{"skuId": s["skuId"], "name": s["name"],
                      "cost": (s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"])["cost"],
                      "roi": (s["wins"]["w2"] if s["wins"]["w2"]["cost"] > 0 else s["wins"]["w1"])["roi"],
                      "breakeven": s["breakeven"], "growLine": s.get("growLine"),
                      "costSource": s.get("costSource") or "store",
                      "unitPrice": s.get("unitPrice"), "grossPerOrder": s.get("grossPerOrder")}
                     for s in sorted(grow, key=lambda x: -x["wins"]["w2"]["roi"])],
            "upside": {"stopCost": round(stopCost, 2), "targetRoi": targetRoi,
                       "estGain": estGain, "roiAfter": roiAfter, "lastCost": last["cost"]}}


def build(start=None, end=None, windows=None, accounts=None):
    if windows is None:
        windows = windows_for(start, end) if (start and end) else WINDOWS
    global BREAKEVEN_FLAT
    wins = list(windows)
    win2 = wins[-1]
    model = load_cost_model()
    # 让「全店保本 ROI」由成本表实际算出，而不是写死 4.00；
    # 这样 SKU 表里的保本线与结论里的保本线永远一致
    _gm = global_margin(model)
    if _gm > 0:
        BREAKEVEN_FLAT = round(1 / _gm, 2)
    accts = _load_accounts(wins, accounts)
    active = [a for a in accts if a["hasData"]]
    if not active:
        raise FileNotFoundError(
            f"没有找到 {win2[1]} ~ {win2[2]} 的数据，请先运行 python -m jd_roi.scrape_day")
    # 每个 SKU 的真实成本：接口优先（按所选区间要均值），断网退回缓存/costs.json/全店口径
    costs = {}
    if settings.COSTS_FOLLOW_WINDOW:
        costs = settings.load_costs(win2[1], win2[2])
    else:
        costs = settings.load_costs()
    totals = {a["key"]: account_totals(a) for a in active}
    skus, no_ad = sku_rows(active, model, costs)
    plans, planBe = plan_rows(active, model, skus, end=win2[2])
    beByName = {(p["account"], p["name"]): _f(p.get("breakeven")) for p in plans}
    ops = op_rows(active, wins[0][1], win2[2])
    words = word_rows(active, model, beByName)
    adj = adjustments(active, ops, plans, wins, span_from=win2[1], span_to=win2[2])
    advice = build_advice(active, totals, skus, plans, ops, words, adj)
    targeting = targeting_rows(active, wins)
    t_gaps = targeting_gaps(targeting, active)
    hourly = hourly_rows(active, wins)
    h_gaps = hourly_gaps(hourly, active)
    # 整店一条「加权保本线」：按本期各 SKU 成交额加权毛利率取倒数，
    # 用它替代「全店一条线」做汇总文案，才不会把高毛利 SKU 的花费算成打平
    beBlend, marginBlend = blended_breakeven(
        [{"amt": s["wins"]["w1"]["amt"], "margin": s["margin"]} for s in skus])
    kwSpend = _kw_spend_block(active, skus)

    out = {
        "meta": {
            "windows": [{"key": w[0], "start": w[1], "end": w[2], "label": w[3]} for w in wins],
            "range": {"start": win2[1], "end": win2[2]},
            "coverage": _coverage_block(active, wins),
            "costModel": model, "breakevenFlat": BREAKEVEN_FLAT,
            "breakevenBlend": beBlend, "marginBlend": marginBlend,
            "growFactor": GROW_FACTOR,
            "costSource": dict(settings.COSTS_SOURCE or {}),
            "costUnranged": bool(costs.get("_unranged")),
            "costCoverage": _cost_coverage(skus, costs),
            "kwSpend": kwSpend,
            "costUpdatedAt": costs.get("updatedAt") or "",
            "caliber": ("广告=京准通概览(点击15天/成交订单口径，不含全站营销)；智能投放=智能投放报表；"
                        "全站营销=单独页签(全站投产比/全站订单行，不与广告 ROI 混算)；"
                        "商智=各店铺成交口径；商智客单价为真实值，产品成本按 Excel 成本率等比推算"),
            "accounts": [{"key": a["key"], "label": a["label"], "accountId": a["accountId"]} for a in accts],
            "generatedAt": settings.now_str("%Y-%m-%d %H:%M"),
        },
        # 账号列表按「配置里的全部账号」给，不再只给有数据的：新增/新登录的账号在
        # 抓数之前不该从报表里整行消失（原来会，看着就像"只有两个号"）。
        # 无数据账号的 totals 用空结构，页面照常出一行 0，可一眼看出是没抓数。
        "accounts": [{"key": a["key"], "label": a["label"], "accountId": a["accountId"],
                      "hasData": a["hasData"],
                      "totals": totals.get(a["key"]) or account_totals(a)} for a in accts],
        "plans": plans,
        "skus": skus,
        # 全站营销单独一页：口径不同，绝不再混进 plans/skus/account_totals
        "swa": swa_rows(active),
        "noAd": no_ad,
        "typeSplit": type_split(active),
        "targeting": targeting,
        "targetingGaps": t_gaps,
        "hourly": hourly,
        "hourlyGaps": h_gaps,
        "ops": ops,
        "adjustments": adj,
        "words": {a["key"]: {wk: {cid: {"sw": v["sw"][:60], "kw": v["kw"][:40]}
                                   for cid, v in (words[a["key"]].get(wk) or {}).items()}
                            for wk in WKEYS} for a in active},
        "runtime": {"generatedAt": settings.now_str("%Y-%m-%d %H:%M:%S")},
        "advice": advice,
    }
    # 行业大盘只读本地缓存；自动补齐由 webapp 在渲染报表前起后台任务，
    # 这里绝不在分析过程中请求京东，保证 /api/analysis、夜间任务、测试都可离线跑。
    out["meta"]["caliber"] += "；行业大盘=京准通数据中心指数化口径（只对比率，不与金额相加）"
    out["industry"] = industry.collect(out)
    return out


def analyze(start=None, end=None, accounts=None, out_path=None):
    """对外主入口：给定区间返回分析 dict，并可落地 JSON。"""
    data = build(start=start, end=end, accounts=accounts)
    if out_path is None:
        out_path = config.DATA_DIR / "analysis2.json"
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data, out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    start = args[0] if len(args) > 0 else None
    end = args[1] if len(args) > 1 else None
    data, out = analyze(start, end)
    print(f"[OK] -> {out}  区间 {data['meta']['range']['start']} ~ {data['meta']['range']['end']}")
    adv = data["advice"]
    print(f"账号={[a['label'] for a in data['meta']['accounts']]} "
          f"SKU={len(data['skus'])} 计划={len(data['plans'])} 操作={len(data['ops'])} "
          f"可评估调整={len([o for o in data['adjustments']])}")
    for s in adv["summary"]:
        print("  ·", s)


if __name__ == "__main__":
    main()
