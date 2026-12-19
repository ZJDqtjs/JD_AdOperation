# -*- coding: utf-8 -*-
"""花费一览：按 SKU 同时抓「CPS 花费（付款佣金）」与「京准通广告花费」。

一、CPS 花费（京准通 → 数据看板 → 商品数据）：
    POST https://atoms-api.jd.com/union/dataBoard/chooseGoods    商品列表（该区间有数据的 SKU）
    POST https://atoms-api.jd.com/union/dataBoard/orderData      单个 SKU 的 CPS 收支（payCommAmount）
    POST https://atoms-api.jd.com/union/dataBoard/targetCompare  账户级分日趋势（合计校验用）

二、京准通广告花费（按 SKU）—— 复用现有的两个抓取模块（同一套接口/口径）：
    jst 商品报表  jzt-api.jd.com/reweb/jst/account/sku/list       智能投放（campaignType 61，按 skuId 直接有 cost）
    快车计划列表  atoms-api.jd.com/dspad/msa/promolist/overview/campaign
                  → campaignType 153（全站智能推广）计划上带 spuId，可按 SKU 归因
                  → campaignType 2（关键词计划）只有计划/单元维度，无法归到 SKU，单列「未归因」

设计要点：
  - 单 SKU 串行请求，每次之间 0.8~1.6 秒随机抖动，避免请求过快触发风控（掉登录态要重扫码）
  - 整段抓取持有浏览器 Profile 锁（与登录 / 保活互斥），同一时刻只允许一个任务
  - **本地缓存优先**：一次抓取落一份 data/reports/<mode>_<account>_<start>_<end>.json，
    同一账号+同一区间再查直接读文件、不发请求；只有显式 force（页面上的「重新抓取」）才重新抓
  - 缓存**不做自动过期、不做自动清理**，删除只能由用户手动触发；取消/中断的抓取不落盘
"""
from __future__ import annotations

import datetime as dt
import io
import json
import random
import re
import threading
import time
from pathlib import Path

from . import catalog, settings, store
from .browser import launch_persistent, session_ok

BOARD_PAGE = "https://jzt.jd.com/jtk/#/data-board"
JST_PAGE = "https://jzt.jd.com/jst/#/report/account"
BASE = "https://atoms-api.jd.com/union/dataBoard"

# 限速：单次请求之间留随机间隔（风控优先，宁可慢）
DELAY_SKU = (0.8, 1.6)
DELAY_PAGE = (0.6, 1.2)

# (接口字段, Excel 列名, 类型)
FIELDS = [
    ("payCommAmount", "付款佣金金额(元)", "money"),
    ("payCommRate", "付款佣金比例(%)", "num"),
    ("preCommAmount", "预估佣金金额(元)", "money"),
    ("preCommRate", "预估佣金比例(%)", "num"),
    ("clicks", "点击数", "int"),
    ("uv", "引入UV", "int"),
    ("orderCnt", "下单订单量", "int"),
    ("orderCvr", "下单流量转化率(%)", "num"),
    ("orderGmv", "下单订单金额(元)", "money"),
    ("payOrderCnt", "付款订单量", "int"),
    ("fiOrderCnt", "完成订单量", "int"),
    ("fiOrderGmv", "完成订单金额(元)", "money"),
    ("orderUserCnt", "下单用户数", "int"),
    ("roi", "ROI", "num"),
]

# 京准通广告花费列（按 SKU）
SPEND_FIELDS = [
    ("jztCost", "京准通花费合计(元)", "money"),
    ("jztJstCost", "智能投放花费(元)", "money"),
    ("jztShopCost", "全站智能推广花费(元)", "money"),
    ("jztKwCost", "关键词计划花费(元)", "money"),
    ("jztSwaCost", "全站营销花费(元)", "money"),
]

# 花费缓存结构版本：+1 表示口径变了，旧 json 当缓存未命中（文件保留，不删）
#   1 = 智能投放 + 关键词 + 全站智能推广（漏已删计划、没有全站营销）
#   2 = 快车金额以报表中心计划级为准（含已删），新增全站营销(swa)，分不到的单独列「未归因」
#   3 = 关键词改为推广管理创意的 skuId；全站营销按「实际投放 SKU」(deliverySkuIds) 平分
#   4 = 全站智能推广也按 SPU 下「生效 SKU」（全部 SKU − 黑名单）平分，不再整笔记 spuId
#   5 = 全站智能推广改为按**计划行 skuIdList**（拉黑之后真正在投的 SKU）平分：
#       forbidden/list 的 spuEffectiveSkuMap 只是建计划选品池，blackSkuNum 恒 0，读不到黑名单
SPEND_SCHEMA = 5

# 「未归因」行的固定 SKU 编号（负数是给跨区间拼接用的稳定 key，不是真实商品）
UNATTR_IDS = {"shop": -9101, "kw": -9102, "swa": -9103, "other": -9104}

_JS_FETCH = """
async ({url, payload}) => {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 30000);
  try {
    const r = await fetch(url, {method:'POST', credentials:'include', signal: ctl.signal,
      headers:{'Content-Type':'application/json',
               'accept':'application/json, text/plain, */*',
               'referer':'https://jzt.jd.com/jtk/',
               'language':'zh_CN','siteid':'0','loginmode':'0'},
      body: JSON.stringify(payload)});
    return {status: r.status, text: await r.text()};
  } finally {
    clearTimeout(timer);
  }
}
"""


def _sleep(rng: tuple) -> None:
    time.sleep(random.uniform(*rng))


_NAME_PREFIXES = ("商品_常规推广_智能化_", "商品_常规推广_", "商品_",
                  "AI_快车-关键词_", "快车-关键词-", "快车-关键词_",
                  "全站智能推广_", "快车-投产比-", "快车-关键词")


def _clean_name(name) -> str:
    """从计划名里剥出商品名（如「商品_常规推广_智能化_牛奶芋头/智能」→「牛奶芋头」）。"""
    s = str(name or "").strip()
    if not s:
        return ""
    for p in _NAME_PREFIXES:
        if s.startswith(p):
            s = s[len(p):]
            break
    return s.replace("/智能", "").strip(" _-/")[:60]


def norm_range(start: str, end: str) -> tuple[str, str]:
    """校验并归一化日期区间（ISO 字符串）。"""
    try:
        s = dt.date.fromisoformat(str(start).strip())
        e = dt.date.fromisoformat(str(end).strip())
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"日期格式不对（要 YYYY-MM-DD）：{exc}") from exc
    if s > e:
        s, e = e, s
    if (e - s).days > 366:
        raise ValueError("区间最长 366 天")
    return s.isoformat(), e.isoformat()


def _post(page, path: str, payload: dict, retries: int = 2) -> dict:
    url = f"{BASE}/{path}?requestFrom=0"
    last = ""
    for _ in range(retries + 1):
        try:
            res = page.evaluate(_JS_FETCH, {"url": url, "payload": payload})
            if res["status"] != 200:
                last = f"HTTP {res['status']}"
            else:
                data = json.loads(res["text"])
                if str(data.get("code")) == "1":
                    return data
                last = json.dumps(data, ensure_ascii=False)[:200]
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1.5)
    raise RuntimeError(f"{path} 失败：{last}")


# ---------------------------------------------------------------- 报表中心（创意报表）
# 关键词计划的花费落在「创意」维度：每条创意绑定一个商品，落地页里就是 SKU。
# 该报表还包含「已删除/已下线」的计划，比计划列表更全（8 月多出一个已删计划 6,012 元）。
REPORT_BASE = "https://jzt-api.jd.com/reweb/msa"
AD_LIST_API = f"{REPORT_BASE}/base/ad/list"
# 快车计划级花费（含已删除计划），合计 = 京准通「快车花费」
MSA_PLAN_API = f"{REPORT_BASE}/base/campaign/list"
# 全站营销（101 单品推广 / 118 全店推广 / 117 新品推广），单品推广行上带 sxuId
SWA_PLAN_API = "https://jzt-api.jd.com/reweb/swa/account/campaign/list"
SWA_TYPES = {101: "单品推广", 118: "全店推广", 117: "新品推广"}
# 全站营销推广管理：计划列表 + 计划下的「实际投放 SKU」（deliverySkuIds）
SWA_AD_API = "https://jzt-api.jd.com/swa/ad/list"
SWA_FORBID_API = "https://jzt-api.jd.com/swa/forbidden/list"
# 全站营销「计划二级页」：生效投放商品（deliverySkuDetailList）与 SPU 全量 SKU
SWA_DELIVERY_API = "https://jzt-api.jd.com/swa/delivery/ad/list"
# 快车推广管理：创意列表直接带 skuId（关键词计划推的是哪个商品）
MSA_AD_API = "https://atoms-api.jd.com/dspad/msa/promolist/item/keyword/ad"
MSA_PAGE = "https://jzt.jd.com/msa/index.html#/list/tab/plan?objective=overview"
MSA_SMART_PAGE = ("https://jzt.jd.com/msa/#/list/shopSmart?objective=item"
                  "&scenario=normal&targetingType=shopSmart")
# 全站智能推广：建计划时的选品池（**不含**已有计划的黑名单，别拿它当生效名单）
MSA_FORBID_API = "https://atoms-api.jd.com/dspad/smartmax/forbidden/list"
# 全站智能推广计划列表：每行带 skuIdList = 拉黑之后**真正在投**的 SKU
MSA_SMART_AD_API = "https://atoms-api.jd.com/dspad/smartmax/ad/list"
# 计划级 SKU 黑名单（推广管理 → 更多 → 设置SKU黑名单）：返回 blackSkuList
MSA_SKUBLACK_API = "https://atoms-api.jd.com/dspad/smartmax/skublack/query"
MSA_MAX_BUSINESS = 600000013

_JS_REPORT = """
async ({url, payload}) => {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 30000);
  try {
    const r = await fetch(url, {method:'POST', credentials:'include', signal: ctl.signal,
      headers:{'Content-Type':'application/json',
               'accept':'application/json, text/plain, */*',
               'referer':'https://jzt.jd.com/report/index.html/',
               'language':'zh_CN','siteid':'0','loginmode':'0'},
      body: JSON.stringify(payload)});
    return {status: r.status, text: await r.text()};
  } finally {
    clearTimeout(timer);
  }
}
"""


def _post_report(page, url: str, payload: dict, retries: int = 2) -> dict:
    last = ""
    for _ in range(retries + 1):
        try:
            res = page.evaluate(_JS_REPORT, {"url": url, "payload": payload})
            if res["status"] != 200:
                last = f"HTTP {res['status']}"
            else:
                data = json.loads(res["text"])
                if str(data.get("code")) == "1":
                    return data
                last = json.dumps(data, ensure_ascii=False)[:200]
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1.5)
    raise RuntimeError(f"报表中心 {url.rsplit('/', 1)[-1]} 失败：{last}")


_JS_SWA = """
async ({url, payload}) => {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 30000);
  try {
    const r = await fetch(url, {method:'POST', credentials:'include', signal: ctl.signal,
      headers:{'Content-Type':'application/json',
               'accept':'application/json, text/plain, */*',
               'referer':'https://jzt.jd.com/swa/index.html/',
               'language':'zh_CN','siteid':'0','loginmode':'0'},
      body: JSON.stringify(payload)});
    return {status: r.status, text: await r.text()};
  } finally {
    clearTimeout(timer);
  }
}
"""

_JS_ATOMS = """
async ({url, payload}) => {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 30000);
  try {
    const r = await fetch(url, {method:'POST', credentials:'include', signal: ctl.signal,
      headers:{'Content-Type':'application/json',
               'accept':'application/json, text/plain, */*',
               'referer':'https://jzt.jd.com/msa/',
               'language':'zh_CN','siteid':'0','loginmode':'0'},
      body: JSON.stringify(payload)});
    return {status: r.status, text: await r.text()};
  } finally {
    clearTimeout(timer);
  }
}
"""


def _post_swa(page, url: str, payload: dict, retries: int = 2) -> dict:
    """全站营销接口（jzt-api /swa/...）。"""
    last = ""
    for _ in range(retries + 1):
        try:
            res = page.evaluate(_JS_SWA, {"url": url, "payload": payload})
            if res["status"] != 200:
                last = f"HTTP {res['status']}"
            else:
                data = json.loads(res["text"])
                if str(data.get("code")) == "1":
                    return data
                last = json.dumps(data, ensure_ascii=False)[:200]
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1.5)
    raise RuntimeError(f"全站营销 {url.rsplit('/', 2)[-2]}/{url.rsplit('/', 1)[-1]} 失败：{last}")


def _post_atoms(page, url: str, payload: dict, retries: int = 2) -> dict:
    """推广管理（atoms-api /dspad/msa/...）。"""
    last = ""
    for _ in range(retries + 1):
        try:
            res = page.evaluate(_JS_ATOMS, {"url": url, "payload": payload})
            if res["status"] != 200:
                last = f"HTTP {res['status']}"
            else:
                data = json.loads(res["text"])
                if str(data.get("code")) == "1":
                    return data
                last = json.dumps(data, ensure_ascii=False)[:200]
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1.5)
    raise RuntimeError(f"推广管理 {url.rsplit('/', 1)[-1]} 失败：{last}")


def sku_from_creative(row: dict) -> int:
    """从创意行解析 SKU：优先落地页 item.jd.com/<sku>.html，其次创意名里的数字。"""
    for src in (row.get("landingPageUrl"), row.get("adName")):
        s = str(src or "")
        m = re.search(r"item\.jd\.com/(\d{6,})", s) or re.search(r"(\d{9,})", s)
        if m:
            return int(m.group(1))
    return 0


def fetch_creative_rows(page, start: str, end: str, account_id: int,
                        page_size: int = 200) -> list[dict]:
    """快车「创意」报表（含已删除计划），每行带 cost 与落地页 SKU。"""
    rows: list[dict] = []
    pno = 1
    while pno <= 30:
        payload = {
            "isDaily": False, "startDay": start, "endDay": end,
            "clickOrOrderCaliber": 0, "clickOrOrderDay": 30, "giftFlag": 0,
            "orderStatusCategory": 1, "filters": [], "pinIds": [int(account_id)],
            "creativeTypes": [], "deliveryType": 0,
            "columns": ["cost", "clicks", "impressions", "totalOrderCnt", "totalOrderSum"],
            "obys": "cost|desc", "page": pno, "pageSize": page_size,
        }
        d = _post_report(page, AD_LIST_API, payload)
        batch = ((d.get("data") or {}).get("datas") or [])
        rows.extend(batch)
        if len(batch) < page_size:
            break
        pno += 1
        _sleep(DELAY_PAGE)
    return rows


def fetch_kw_creative_sku_by_ad(page, page_size: int = 200) -> dict:
    """推广管理创意列表 → {adId: skuId}。

    创意报表（base/ad/list）部分创意的落地页是店铺页/活动页，解析不出 SKU；
    推广管理这边每条创意直接带 skuId，用 adId 对回去就能补齐（已删计划补不了）。
    """
    out: dict[int, int] = {}
    pno = 1
    while pno <= 10:
        payload = {"page": pno, "pageSize": page_size, "status": "", "filters": [],
                   "creativeType": [], "obys": "",
                   "startDay": settings.today().isoformat(),
                   "endDay": settings.today().isoformat(), "clickOrOrderCaliber": 0,
                   "clickOrOrderDay": 15, "giftFlag": 0, "orderStatusCategory": 1,
                   "customColumns": ["campaignName", "skuId", "url"],
                   "campaignId": "", "groupId": "", "putType": "", "requestFrom": 0}
        try:
            d = _post_atoms(page, MSA_AD_API, payload)
        except Exception:  # noqa: BLE001
            break
        data = d.get("data") or {}
        rows: list[dict] = []
        for key in ("msaNormalAdReport", "msaSmartAdReport"):
            rows.extend(((data.get(key) or {}).get("data") or []))
        for r in rows:
            try:
                ad, sku = int(r.get("adId") or 0), int(r.get("skuId") or 0)
            except (TypeError, ValueError):
                continue
            if ad and sku > 0:
                out[ad] = sku
        if len(rows) < page_size:
            break
        pno += 1
        _sleep(DELAY_PAGE)
    return out


def fetch_creative_daily(page, start: str, end: str, account_id: int,
                         page_size: int = 200) -> list[dict]:
    """快车创意报表**按天**取：一次请求覆盖整个区间，每行带 date + cost + 落地页 SKU。

    关键词计划的花费只有创意维度才分得开（一个计划推多个 SKU）；isDaily=True 时
    响应行里带 `date`（如 20261105），可以本地按天拆开存进按天库。
    行上的 `skuId` 由 sku_from_creative 从落地页补（报表本身没有 skuId 字段）。
    """
    rows: list[dict] = []
    pno = 1
    while pno <= 30:
        payload = {
            "isDaily": True, "startDay": start, "endDay": end,
            "clickOrOrderCaliber": 0, "clickOrOrderDay": 30, "giftFlag": 0,
            "orderStatusCategory": 1, "filters": [], "pinIds": [int(account_id)],
            "creativeTypes": [], "deliveryType": 0,
            "columns": ["cost", "clicks", "impressions", "totalOrderCnt", "totalOrderSum"],
            "obys": "cost|desc", "page": pno, "pageSize": page_size,
        }
        d = _post_report(page, AD_LIST_API, payload)
        batch = ((d.get("data") or {}).get("datas") or [])
        for r in batch:
            # 关键词创意（campaignType=2）和同一批计划里的「商品定向」创意（如 28）都要解析：
            # 后者的花费在账号总额里、却不在关键词报表里，不解析就只能永远算未归因
            if not r.get("skuId"):
                r["skuId"] = sku_from_creative(r)
        rows.extend(batch)
        if len(batch) < page_size:
            break
        pno += 1
        _sleep(DELAY_PAGE)
    return rows


def list_goods(page, start: str, end: str, page_size: int = 100) -> list[dict]:
    rows: list[dict] = []
    idx = 1
    while True:
        d = _post(page, "chooseGoods", {"displayType": 1, "itemId": "", "pageIndex": idx,
                                       "pageSize": page_size, "startDate": start, "endDate": end})
        data = d.get("data") or {}
        batch = data.get("data") or []
        rows.extend(batch)
        total = int(data.get("total") or 0)
        if not batch or len(rows) >= total or idx > 50:
            break
        idx += 1
        _sleep(DELAY_PAGE)
    return rows


def sku_metrics(page, sku: int, start: str, end: str) -> dict:
    d = _post(page, "orderData", {"startDate": start, "endDate": end, "realTime": False,
                                  "skuId": sku, "spuId": None})
    return d.get("data") or {}


def daily_total(page, start: str, end: str) -> list[dict]:
    d = _post(page, "targetCompare", {"startDate": start, "endDate": end,
                                      "realTime": False, "skuId": None, "spuId": None})
    return d.get("data") or []


def fetch_msa_plans(page, start: str, end: str, account_id: int,
                    page_size: int = 200) -> list[dict]:
    """快车计划级花费（报表中心 base/campaign/list，**含已删除计划**）。

    合计与京准通「快车花费」完全一致，用来兜住 promolist 里看不到的已删计划。
    """
    rows: list[dict] = []
    pno = 1
    while pno <= 20:
        payload = {
            "isDaily": False, "startDay": start, "endDay": end,
            "clickOrOrderCaliber": 0, "clickOrOrderDay": 30, "giftFlag": 0,
            "orderStatusCategory": 1, "filters": [], "pinIds": [int(account_id)],
            "creativeTypes": [], "deliveryType": 0,
            "columns": ["cost", "clicks", "impressions"],
            "obys": "cost|desc", "page": pno, "pageSize": page_size,
        }
        d = _post_report(page, MSA_PLAN_API, payload)
        batch = ((d.get("data") or {}).get("datas") or [])
        rows.extend(batch)
        if len(batch) < page_size:
            break
        pno += 1
        _sleep(DELAY_PAGE)
    return rows


def fetch_swa_plans(page, start: str, end: str, page_size: int = 200) -> list[dict]:
    """全站营销花费（单品推广 101 / 全店推广 118 / 新品推广 117）。

    单品推广报表一行只给到 SPU（sxuId），真正投放的 SKU 见 fetch_swa_delivery()。
    """
    rows: list[dict] = []
    for ctype in SWA_TYPES:
        pno = 1
        while pno <= 20:
            payload = {
                "platform": "", "campaignTypes": [ctype], "province": "",
                "startDay": start, "endDay": end, "orderStatus": "",
                "giftFlag": "", "clickOrOrderDay": 15, "clickOrOrderCaliber": 0,
                "sxuId": "", "obys": "", "isDaily": False, "orderStatusCategory": 1,
                "dateValues": [{"startDay": start, "endDay": end}],
                "pageNum": pno, "pageSize": page_size, "requestFrom": 0,
            }
            d = _post_report(page, SWA_PLAN_API, payload)
            batch = ((d.get("data") or {}).get("rows") or [])
            for r in batch:
                r["_swaType"] = ctype
            rows.extend(batch)
            if len(batch) < page_size:
                break
            pno += 1
            _sleep(DELAY_PAGE)
        _sleep(DELAY_PAGE)
    return rows


def fetch_swa_delivery(page, start: str, end: str) -> dict:
    """全站营销单品推广：SPU → 实际生效投放的 SKU 列表。

    单品推广是「按 SPU 投」，计划里可以把 SPU 下部分 SKU 拉黑/因供应商简码不一致而不生效，
    报表只给 SPU 汇总，**计划不等于一个商品**。必须查计划二级页
    `/swa/delivery/ad/list` 的 `deliverySkuDetailList`（生效投放商品），
    拿不到时退回 `/swa/forbidden/list` 的 deliverySkuIds。
    返回 {spuId: {"skus": [skuId...], "names": {skuId: 商品名}, "inactive": [skuId...]}}。
    """
    out: dict[int, dict] = {}
    try:
        d = _post_swa(page, SWA_AD_API, {
            "page": 1, "pageSize": 200, "platform": "", "status": "", "sxuType": "",
            "sxuId": "", "filters": [], "obys": None, "product": "swa_dsp",
            "startDay": start, "endDay": end, "conversionCategory": 15,
            "campaignType": 101, "sureWinStatus": "", "requestFrom": 0,
        })
        rows = ((d.get("data") or {}).get("data") or [])
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows:
        try:
            spu = int(r.get("spuId") or r.get("sxuId") or 0)
            cid = int(r.get("campaignId") or 0)
            gid = int(r.get("groupId") or r.get("adGroupId") or 0)
        except (TypeError, ValueError):
            continue
        if not spu:
            continue
        skus: list[int] = []
        names: dict[int, str] = {}
        inactive: list[int] = []
        # ① 计划二级页：生效投放商品（这才是「这个计划到底在投哪几个商品」）
        try:
            dd = _post_swa(page, SWA_DELIVERY_API, {
                "campaignId": cid, "campaignType": 101, "startDay": start,
                "endDay": end, "page": 1, "pageSize": 200, "requestFrom": 0,
            }).get("data") or {}
            for s in dd.get("deliverySkuDetailList") or []:
                try:
                    sid = int(s.get("skuId") or 0)
                except (TypeError, ValueError):
                    continue
                if not sid:
                    continue
                if sid not in skus:
                    skus.append(sid)
                nm = str(s.get("skuName") or s.get("name") or "")
                if nm:
                    names.setdefault(sid, nm)
            for s in dd.get("skuDetailList") or []:
                try:
                    sid = int(s.get("skuId") or 0)
                except (TypeError, ValueError):
                    continue
                nm = str(s.get("skuName") or s.get("name") or "")
                if nm:
                    names.setdefault(sid, nm)
                if sid and sid not in skus and sid not in inactive:
                    inactive.append(sid)
        except Exception:  # noqa: BLE001
            pass
        # ② 兜底：forbidden/list 的 deliverySkuIds（老接口，仍会排除黑名单）
        if not skus:
            payload = {"spuIds": [spu], "businessType": 600000004, "campaignType": 101,
                       "searchType": 2,
                       "campaignInfoList": [{"campaignId": cid, "adGroupId": gid, "spuId": spu,
                                             "jointActivityId": 0, "activityType": 0}],
                       "requestFrom": 0}
            try:
                data = _post_swa(page, SWA_FORBID_API, payload).get("data") or {}
                for x in data.get("deliverySkuIds") or []:
                    try:
                        skus.append(int(x))
                    except (TypeError, ValueError):
                        pass
                for sid, v in (data.get("skuDetailMap") or {}).items():
                    try:
                        names.setdefault(int(sid), str((v or {}).get("skuName")
                                                       or (v or {}).get("name") or ""))
                    except (TypeError, ValueError):
                        pass
            except Exception:  # noqa: BLE001
                pass
        if skus:
            slot = out.setdefault(spu, {"skus": [], "names": {}, "inactive": []})
            for sku in skus:
                if sku not in slot["skus"]:
                    slot["skus"].append(sku)
            for sid, nm in names.items():
                if nm:
                    slot["names"].setdefault(sid, nm)
            for sid in inactive:
                if sid not in slot["inactive"]:
                    slot["inactive"].append(sid)
        _sleep(DELAY_PAGE)
    return out


def fetch_msa_spu_skus(page, spu_ids: list[int]) -> dict:
    """全站智能推广（campaignType=153）：SPU → 该 SPU 下的 **全部** SKU（建计划选品池）。

    ⚠️ 这个接口（`/dspad/smartmax/forbidden/list`）是「新建计划时可选哪些商品」，
    **不返回已有计划设置的黑名单**：实测 2026-12 番茄 SPU 后台已加黑 10/12，
    这里仍是 `blackSkuNum: 0`、`spuEffectiveSkuMap` 给全部 12 个。
    拿它分摊花费会把已拉黑的 SKU 也算上（历史事故：12 个 SKU 各背 293.6 元）。
    真正在投的 SKU 必须用 `fetch_msa_plan_skus()`（计划行 `skuIdList`）。
    返回 {spuId: {"skus": [...], "names": {...}, "black": n}}，仅作为无计划级数据时的兜底。
    """
    spus = sorted({int(x) for x in (spu_ids or []) if int(x or 0) > 0})
    if not spus:
        return {}
    out: dict[int, dict] = {}
    for i in range(0, len(spus), 40):          # 一次别塞太多，分批
        batch = spus[i:i + 40]
        payload = {
            "spuIds": batch, "businessType": MSA_MAX_BUSINESS, "campaignType": 153,
            "searchType": 2,
            "campaignInfoList": [{"campaignId": 0, "adGroupId": 0, "spuId": spu,
                                  "jointActivityId": None, "activityType": None}
                                 for spu in batch],
            "requestFrom": 0,
        }
        try:
            data = _post_atoms(page, MSA_FORBID_API, payload).get("data") or {}
        except Exception:  # noqa: BLE001
            continue
        eff = data.get("spuEffectiveSkuMap") or {}
        nums = data.get("spuSkuNumMap") or {}
        details = data.get("skuDetailMap") or {}
        for spu in batch:
            skus = []
            for x in eff.get(str(spu)) or eff.get(spu) or []:
                try:
                    skus.append(int(x))
                except (TypeError, ValueError):
                    pass
            if not skus:
                continue
            names: dict[int, str] = {}
            for sid in skus:
                v = details.get(str(sid)) or details.get(sid) or {}
                nm = str(v.get("skuName") or v.get("name") or "")
                if nm:
                    names[sid] = nm
            black = int((nums.get(str(spu)) or {}).get("blackSkuNum") or 0)
            out[int(spu)] = {"skus": skus, "names": names, "black": black}
        _sleep(DELAY_PAGE)
    return out


def fetch_msa_plan_skus(page, page_size: int = 50) -> dict:
    """全站智能推广（campaignType=153）：**计划 → 拉黑之后真正在投的 SKU**。

    推广管理计划列表 `/dspad/smartmax/ad/list` 每行带 `skuIdList`，就是扣掉
    「设置SKU黑名单」之后的在投商品（实测番茄 SPU：全量 12 个、黑名单 10 个、
    skuIdList 只剩 2 个）。计划按 SPU 建，但黑名单是计划级的，所以必须按计划归因。

    返回 {campaignId: {"skus": [...], "spu": spuId, "gid": groupId}}。
    """
    out: dict[int, dict] = {}
    pno = 1
    while pno <= 20:
        payload = {
            "page": pno, "pageSize": page_size, "status": "", "sxuType": "",
            "sxuIdListStr": "", "spuName": "", "filters": [], "obys": "",
            "product": "swa_dsp", "startDay": settings.today().isoformat(),
            "endDay": settings.today().isoformat(), "conversionCategory": 15,
            "campaignType": 153, "sureWinStatus": "", "customColumns": [],
            "businessType": MSA_MAX_BUSINESS, "requestFrom": 0,
        }
        try:
            data = _post_atoms(page, MSA_SMART_AD_API, payload).get("data") or {}
        except Exception:  # noqa: BLE001
            break
        rows = data.get("data") or data.get("list") or []
        if not rows:
            break
        for r in rows:
            try:
                cid = int(r.get("campaignId") or 0)
            except (TypeError, ValueError):
                cid = 0
            if not cid:
                continue
            skus: list[int] = []
            for x in r.get("skuIdList") or []:
                try:
                    sid = int(x)
                except (TypeError, ValueError):
                    continue
                if sid not in skus:
                    skus.append(sid)
            if not skus:
                continue
            spu = gid = 0
            for src, key in ((r, "spuId"), (r, "sxuId")):
                try:
                    spu = int(src.get(key) or 0)
                except (TypeError, ValueError):
                    spu = 0
                if spu:
                    break
            try:
                gid = int(r.get("groupId") or r.get("adGroupId") or 0)
            except (TypeError, ValueError):
                gid = 0
            cur = out.get(cid) or {"skus": [], "spu": spu, "gid": gid}
            for sid in skus:
                if sid not in cur["skus"]:
                    cur["skus"].append(sid)
            cur["spu"] = cur.get("spu") or spu
            cur["gid"] = cur.get("gid") or gid
            out[cid] = cur
        if len(rows) < page_size:
            break
        pno += 1
        _sleep(DELAY_PAGE)
    return out


def fetch_kw_creative_skus(page, page_size: int = 200) -> dict:
    """快车关键词创意 → 它推的是哪个 SKU（管理页接口直接返回 skuId）。

    报表中心的创意报表只有落地页 URL，遇到店铺页/活动页就取不到 SKU；
    这里按计划取准：返回 {campaignId: {skuId, ...}}。
    """
    out: dict[int, set] = {}
    pno = 1
    while pno <= 10:
        payload = {"page": pno, "pageSize": page_size, "status": "", "filters": [],
                   "creativeType": [], "obys": "", "startDay": settings.today().isoformat(),
                   "endDay": settings.today().isoformat(), "clickOrOrderCaliber": 0,
                   "clickOrOrderDay": 15, "giftFlag": 0, "orderStatusCategory": 1,
                   "customColumns": ["campaignName", "skuId", "url"],
                   "campaignId": "", "groupId": "", "putType": "", "requestFrom": 0}
        try:
            d = _post_atoms(page, MSA_AD_API, payload)
        except Exception:  # noqa: BLE001
            break
        data = d.get("data") or {}
        rows: list[dict] = []
        for key in ("msaNormalAdReport", "msaSmartAdReport"):
            rows.extend(((data.get(key) or {}).get("data") or []))
        for r in rows:
            try:
                cid = int(r.get("campaignId") or 0)
                sku = int(r.get("skuId") or 0)
            except (TypeError, ValueError):
                continue
            if cid and sku > 0:
                out.setdefault(cid, set()).add(sku)
        if len(rows) < page_size:
            break
        pno += 1
        _sleep(DELAY_PAGE)
    return out


def _norm_name(name) -> str:
    return re.sub(r"\s+", "", str(name or ""))[:40]


def _spu_maps(promolist_rows: list[dict]) -> tuple[dict, dict]:
    """从快车计划列表建 campaignId→spuId、计划名归一化→spuId 两张映射表。"""
    by_id: dict[int, int] = {}
    by_name: dict[str, set] = {}
    for c in promolist_rows or []:
        spu = int(c.get("spuId") or 0)
        if not spu:
            continue
        try:
            cid = int(c.get("campaignId") or 0)
        except (TypeError, ValueError):
            cid = 0
        if cid:
            by_id[cid] = spu
        key = _norm_name(c.get("campaignName"))
        if key:
            by_name.setdefault(key, set()).add(spu)
    return by_id, by_name


def _match_spu(name, by_name: dict) -> int:
    """已删/已下线计划拿不到 spuId 时，按计划名回找同一个商品（要求唯一命中）。"""
    key = _norm_name(name)
    if not key:
        return 0
    hit = by_name.get(key)
    if hit and len(hit) == 1:
        return next(iter(hit))
    if len(key) >= 20:
        cands = {spu for k, spus in by_name.items()
                 if k[:20] == key[:20] for spu in spus}
        if len(cands) == 1:
            return next(iter(cands))
    return 0


def allocate(jst_rows: list[dict], creative_rows: list[dict], msa_plans: list[dict],
             promolist_rows: list[dict], swa_rows: list[dict],
             kw_skus: dict | None = None, swa_delivery: dict | None = None,
             shop_delivery: dict | None = None, shop_plan_skus: dict | None = None) -> dict:
    """把四路口径按 SKU 归集；归不到的单独列出，**绝不按比例分摊**。

    1) 智能投放  jst 商品报表按 skuId（含已下线计划）
    2) 关键词    推广管理创意接口的 skuId（最准）；取不到退回创意落地页 URL（含已删计划）
    3) 全站智能推广  报表中心计划级金额（含已删计划）+ **计划行 skuIdList（黑名单之后在投的
       SKU）** 平分；计划查不到时退回 SPU 全量（会包含被拉黑的 SKU，uv 见 totals.shopPlanHit）
    4) 全站营销  单品推广按「实际投放 SKU」(deliverySkuIds) 平分；全店/新品推广没有 SKU → 未归因
    总额校验：快车已归集 + 未归因 必须等于计划级合计（= 京准通「快车花费」）。
    """
    by_sku: dict[int, dict] = {}
    hints: dict[int, str] = {}
    unattr = {"shop": 0.0, "kw": 0.0, "swa": 0.0, "other": 0.0}

    def bucket(sku: int) -> dict:
        return by_sku.setdefault(int(sku), {"jst": 0.0, "shop": 0.0, "kw": 0.0, "swa": 0.0})

    for r in jst_rows or []:
        sku = int(r.get("skuId") or 0)
        cost = float(r.get("cost") or 0)
        if not sku or not cost:
            continue
        bucket(sku)["jst"] += cost
        hints.setdefault(sku, _clean_name(r.get("campaignName")))

    kw_total = 0.0
    kw_rows: list[dict] = []
    for r in creative_rows or []:
        if r.get("campaignType") not in (2, None):
            continue
        cost = float(r.get("cost") or 0)
        if cost <= 0:
            continue
        kw_total += cost
        sku = 0
        try:
            cid = int(r.get("campaignId") or 0)
        except (TypeError, ValueError):
            cid = 0
        cands = (kw_skus or {}).get(cid) if cid else None
        if cands and len(cands) == 1:
            sku = next(iter(cands))     # 管理页直接给了 SKU，最准
        if not sku:
            sku = sku_from_creative(r)
        if sku:
            bucket(sku)["kw"] += cost
            hints.setdefault(sku, _clean_name(r.get("adName") or r.get("campaignName")))
        else:
            unattr["kw"] += cost
            kw_rows.append({"campaignId": r.get("campaignId"),
                            "campaignName": r.get("campaignName") or r.get("adName") or "",
                            "cost": round(cost, 2)})

    by_id, by_name = _spu_maps(promolist_rows)
    msa_total = 0.0
    shop_split = 0
    shop_plan_hit = 0
    for p in msa_plans or []:
        cost = float(p.get("cost") or 0)
        if not cost:
            continue
        msa_total += cost
        scen = str(p.get("fullMarketingScenarioTypeName") or "")
        if "全站智能推广" not in scen:
            continue    # 关键词/智能投放分别由创意报表、jst 商品报表覆盖
        try:
            cid = int(p.get("campaignId") or 0)
        except (TypeError, ValueError):
            cid = 0
        spu = by_id.get(cid) or _match_spu(p.get("campaignName"), by_name)
        # ① 计划行 skuIdList = 拉黑之后真正在投的 SKU（最准，且黑名单是计划级的）
        plan_skus = list(((shop_plan_skus or {}).get(cid) or {}).get("skus") or [])
        info: dict = {}
        if plan_skus:
            shop_plan_hit += 1
        else:
            # ② 计划已删（报表中心有、管理页没有）时退回 SPU 全量，会含被拉黑的 SKU
            if not spu:
                unattr["shop"] += cost
                continue
            info = (shop_delivery or {}).get(spu) or {}
            plan_skus = list(info.get("skus") or [spu])
        skus = plan_skus
        share = round(cost / len(skus), 2)
        last = round(cost - share * (len(skus) - 1), 2)
        if len(skus) > 1:
            shop_split += 1
        for i, sku in enumerate(skus):
            bucket(sku)["shop"] += last if i == len(skus) - 1 else share
            nm = (info.get("names") or {}).get(sku)
            if not nm:
                nm = _clean_name(p.get("campaignName")) if sku == spu else ""
            if nm:
                hints.setdefault(sku, nm)

    swa_total = 0.0
    swa_split = 0
    for r in swa_rows or []:
        cost = float(r.get("cost") or 0)
        if not cost:
            continue
        swa_total += cost
        try:
            spu = int(r.get("sxuId") or 0)
        except (TypeError, ValueError):
            spu = 0
        info = (swa_delivery or {}).get(spu) or {}
        skus = list(info.get("skus") or ([] if not spu else [spu]))
        if not skus:
            unattr["swa"] += cost
            continue
        # 一个计划投多个 SKU（SPU 下没被拉黑的那些）时平分，尾差给最后一个，合计不变
        share = round(cost / len(skus), 2)
        last = round(cost - share * (len(skus) - 1), 2)
        if len(skus) > 1:
            swa_split += 1
        for i, sku in enumerate(skus):
            bucket(sku)["swa"] += last if i == len(skus) - 1 else share
            nm = (info.get("names") or {}).get(sku)
            if not nm:
                nm = _clean_name(r.get("adName")) if sku == spu else ""
            if nm:
                hints.setdefault(sku, nm)

    jst_total = round(sum(v["jst"] for v in by_sku.values()), 2)
    shop_total = round(sum(v["shop"] for v in by_sku.values()), 2)
    kw_mapped = round(sum(v["kw"] for v in by_sku.values()), 2)
    swa_mapped = round(sum(v["swa"] for v in by_sku.values()), 2)

    # 对账：快车三路（含未归因）必须等于计划级合计，差额也进未归因，绝不丢钱
    # 关键词用 kw_total（已含无落地页那部分），否则会把未归因的关键词重复算一遍
    covered_msa = round(jst_total + shop_total + kw_total + unattr["shop"] + unattr["other"], 2)
    gap_msa = round(msa_total - covered_msa, 2)
    if abs(gap_msa) >= 0.01:
        unattr["other"] += gap_msa
    covered_swa = round(swa_mapped + unattr["swa"], 2)
    gap_swa = round(swa_total - covered_swa, 2)
    if abs(gap_swa) >= 0.01:
        unattr["swa"] += gap_swa

    out: dict[int, dict] = {}
    for sku, v in by_sku.items():
        jst_c, shop_c = round(v["jst"], 2), round(v["shop"], 2)
        kw_c, swa_c = round(v["kw"], 2), round(v["swa"], 2)
        out[sku] = {"jst": jst_c, "shop": shop_c, "kw": kw_c, "swa": swa_c,
                    "total": round(jst_c + shop_c + kw_c + swa_c, 2)}

    unattr_rows: list[dict] = []
    for key, label in (("shop", "快车-已删/找不到对应商品的全站智能推广"),
                       ("kw", "关键词-无落地页，归不到商品"),
                       ("swa", "全站营销-全店/新品推广或无 SKU"),
                       ("other", "快车-其他类型计划（与计划报表对账差额）")):
        val = round(unattr[key], 2)
        if abs(val) >= 0.01:
            unattr_rows.append({"key": key, "name": label, "cost": val})

    totals = {
        "jst": jst_total,
        "shopSmart": shop_total,
        "keywordTotal": round(kw_total, 2),
        "swa": swa_mapped,
        "keyword": round(unattr["kw"], 2),
        "other": round(unattr["other"], 2),
        "msaPlanTotal": round(msa_total, 2),
        "swaPlanTotal": round(swa_total, 2),
        "swaSplit": swa_split,
        "shopSplit": shop_split,
        "shopPlanHit": shop_plan_hit,
        "unattr": round(sum(r["cost"] for r in unattr_rows), 2),
        "skuCount": len(out),
    }
    totals["total"] = round(sum(v["total"] for v in out.values()) + totals["unattr"], 2)
    kw_rows.sort(key=lambda r: r["cost"], reverse=True)
    return {"bySku": out, "totals": totals, "keywordRows": kw_rows,
            "unattrRows": unattr_rows, "hints": {k: v for k, v in hints.items() if v}}


def fetch_spend(page, start: str, end: str, account_id: int | None = None,
                on_progress=None) -> dict:
    """按 SKU 抓京准通花费：快车（智能投放/关键词/全站智能推广）+ 全站营销。

    四路数据源：
      jst 商品报表          /reweb/jst/account/sku/list      智能投放，按 SKU，含已下线
      报表中心创意报表      /reweb/msa/base/ad/list          关键词，落地页 SKU（含已删计划）
      快车推广管理创意      /dspad/msa/promolist/item/keyword/ad  关键词创意直接给 skuId（更准）
      报表中心计划报表      /reweb/msa/base/campaign/list    快车计划级金额（含已删），对账基准
      快车计划列表          /dspad/msa/promolist/...         计划上的 spuId（归因用）
      全站营销报表          /reweb/swa/account/campaign/list 单品推广只到 SPU（sxuId）
      全站营销推广管理      /swa/ad/list + /swa/forbidden/list  计划实际投放的 SKU（deliverySkuIds）
    实测 2026-08 主账号：33,750.20 + 8,325.87 + 11,432.90 + 9,558.13 = 63,067.10
    = 京准通「效果广告花费」（快车 53,508.97 + 全站营销 9,558.13）。
    """
    from .scrape_jst_report import fetch as jst_fetch
    from .scrape_jzt import fetch_campaigns

    def say(msg: str) -> None:
        """每跑完一路报一次进度：接口挂死时页面至少能看到卡在哪一路。"""
        if on_progress:
            try:
                on_progress(msg)
            except Exception:  # noqa: BLE001
                pass

    if not account_id:
        account_id = int(settings.get_account(None).get("account_id") or 0)

    # 快车计划列表：当前页面就在 msa 快车，直接取（spuId 映射）
    say("读取快车计划列表…")
    camps = fetch_campaigns(page, start, end)
    # 全站智能推广计划涉及的 SPU：计划级拿不到在投 SKU 时，用它退回 SPU 全量名单兜底
    shop_spus: list[int] = []
    for r in camps.get("rows") or []:
        try:
            if int(r.get("campaignType") or 0) == 153:
                spu = int(r.get("spuId") or 0)
                if spu and spu not in shop_spus:
                    shop_spus.append(spu)
        except (TypeError, ValueError):
            continue
    _sleep(DELAY_PAGE)
    # 智能投放商品报表：先切到 jst 报表页，保证接口上下文与现网一致
    try:
        page.goto(JST_PAGE, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(6000)
    except Exception:  # noqa: BLE001
        pass
    # 每一路都单独兜错：某个产品线没开通/没权限（-301/-203）时，其余几路照样要出数，
    # 不能因为一个报表没权限就把整次查询打挂（例：蛇吞象蔬菜只投全站智能推广，报表中心不可用）
    src_errors: dict[str, str] = {}
    jst: dict = {"rows": []}
    say("读取智能投放商品报表…")
    try:
        jst = jst_fetch(page, "sku", start, end)
    except Exception as exc:  # noqa: BLE001
        src_errors["智能投放"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    _sleep(DELAY_PAGE)

    creatives: list[dict] = []
    say("读取关键词创意报表…")
    try:
        creatives = fetch_creative_rows(page, start, end, account_id)
    except Exception as exc:  # noqa: BLE001
        src_errors["关键词"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    _sleep(DELAY_PAGE)

    plans: list[dict] = []
    say("读取快车计划级花费报表…")
    try:
        plans = fetch_msa_plans(page, start, end, account_id)
    except Exception as exc:  # noqa: BLE001
        src_errors["计划级报表"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    _sleep(DELAY_PAGE)

    swa: list[dict] = []
    say("读取全站营销报表…")
    try:
        swa = fetch_swa_plans(page, start, end)
    except Exception as exc:  # noqa: BLE001
        src_errors["全站营销"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    _sleep(DELAY_PAGE)

    # 推广管理页：关键词创意直接给 skuId；全站营销计划给「实际投放 SKU」
    say("读取推广管理创意与投放 SKU…")
    try:
        page.goto(MSA_PAGE, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(6000)
    except Exception:  # noqa: BLE001
        pass
    kw_skus: dict = {}
    try:
        kw_skus = fetch_kw_creative_skus(page)
    except Exception:  # noqa: BLE001
        kw_skus = {}
    _sleep(DELAY_PAGE)
    swa_delivery: dict = {}
    try:
        swa_delivery = fetch_swa_delivery(page, start, end)
    except Exception:  # noqa: BLE001
        swa_delivery = {}
    _sleep(DELAY_PAGE)
    # 全站智能推广：计划行 skuIdList（黑名单之后真正在投的 SKU）才是最准的归因依据
    shop_plan_skus: dict = {}
    say("读取全站智能推广计划在投 SKU…")
    try:
        page.goto(MSA_SMART_PAGE, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(6000)
    except Exception:  # noqa: BLE001
        pass
    try:
        shop_plan_skus = fetch_msa_plan_skus(page)
    except Exception as exc:  # noqa: BLE001
        shop_plan_skus = {}
        src_errors["全站智能推广在投SKU"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    _sleep(DELAY_PAGE)
    # 兜底：计划级拿不到（已删计划）时用 SPU 全量名单，会包含被拉黑的 SKU（totals.shopPlanHit 可查）
    shop_delivery: dict = {}
    try:
        shop_delivery = fetch_msa_spu_skus(page, shop_spus)
    except Exception:  # noqa: BLE001
        shop_delivery = {}

    say("按 SKU 归集花费…")
    out = allocate(jst.get("rows") or [], creatives, plans, camps.get("rows") or [],
                   swa, kw_skus=kw_skus, swa_delivery=swa_delivery,
                   shop_delivery=shop_delivery, shop_plan_skus=shop_plan_skus)
    ext = camps.get("ext") or {}
    try:
        out["totals"]["campaignTotal"] = round(float(ext.get("cost") or 0), 2)
    except (TypeError, ValueError):
        out["totals"]["campaignTotal"] = None
    # 「计划 → 在投 SKU」给利润页/SPU 归集复用（_collect 会落盘后从这里 pop 掉）
    if shop_plan_skus:
        out["planSkus"] = {str(k): {"skus": list(v.get("skus") or []),
                                    "spu": v.get("spu") or 0}
                           for k, v in shop_plan_skus.items() if v.get("skus")}
    if src_errors:
        out["totals"]["sourceErrors"] = src_errors
        out["sourceErrors"] = src_errors
    say(f"京准通花费已取到 {len(out.get('bySku') or {})} 个 SKU"
        + (f"（{len(src_errors)} 路接口失败，按 0 计）" if src_errors else ""))
    return out


# ================================================================ 全部账号
CPS_ADD = ("payCommAmount", "preCommAmount", "clicks", "uv", "orderCnt", "orderGmv",
           "payOrderCnt", "fiOrderCnt", "fiOrderGmv", "orderUserCnt")
SPEND_ADD = ("jztCost", "jztJstCost", "jztShopCost", "jztKwCost", "jztSwaCost")


def merge_all_blocks(blocks: dict[str, dict], mode: str, start: str, end: str) -> dict | None:
    """把各账号的本地缓存合成「全部账号（总览）」。

    - 花费/佣金等**可加字段相加**：一个 SKU 的花费只记在投放账号，不会重复；
    - CPS 的比率列：预估佣金比例、下单转化率按合并后的金额重算；
      付款佣金比例、ROI 各店口径不同（付款金额/花费分母拿不到），置空并在 warnings 里说明。
    """
    blocks = {k: v for k, v in (blocks or {}).items() if v}
    if not blocks:
        return None
    labels = [v.get("accountLabel") or k for k, v in blocks.items()]
    if mode == "spend":
        agg: dict[int, dict] = {}
        unattr: dict[str, dict] = {}
        warnings: list[str] = []
        for acc, d in blocks.items():
            for r in d.get("rows") or []:
                try:
                    sid = int(r.get("skuId"))
                except (TypeError, ValueError):
                    continue
                cur = agg.setdefault(sid, {"skuId": sid,
                                           "itemName": r.get("itemName") or "",
                                           "category": r.get("category") or "",
                                           "jztJstCost": 0.0, "jztShopCost": 0.0,
                                           "jztKwCost": 0.0, "jztSwaCost": 0.0,
                                           "jztCost": 0.0})
                for k in SPEND_ADD:
                    cur[k] += float(r.get(k) or 0)
                if not cur["itemName"]:
                    cur["itemName"] = r.get("itemName") or ""
                if not cur["category"]:
                    cur["category"] = r.get("category") or ""
            for u in (d.get("spend") or {}).get("unattrRows") or []:
                key = str(u.get("key") or "other")
                slot = unattr.setdefault(key, {"key": key, "name": u.get("name") or "未归因",
                                               "cost": 0.0})
                slot["cost"] += float(u.get("cost") or 0)
            for w in (d.get("spend") or {}).get("warnings") or []:
                if w not in warnings:
                    warnings.append(w)
        rows = []
        for r in agg.values():
            for k in SPEND_ADD:
                r[k] = round(r[k], 2)
            rows.append(r)
        rows.sort(key=lambda r: -float(r.get("jztCost") or 0))
        unattr_rows = sorted(({"key": k, "name": v["name"], "cost": round(v["cost"], 2)}
                              for k, v in unattr.items() if abs(v["cost"]) >= 0.01),
                             key=lambda x: -x["cost"])
        # 未归因行（负 SKU）在表里也占一行，但合计里只算一次：按正 SKU 求和 + 未归因
        pos = [r for r in rows if int(r.get("skuId") or 0) > 0]
        totals = {k: round(sum(float(r.get(k) or 0) for r in pos), 2) for k in SPEND_ADD}
        totals["unattr"] = round(sum(u["cost"] for u in unattr_rows), 2)
        totals["skuCount"] = len(pos)
        totals["total"] = round(totals["jztCost"] + totals["unattr"], 2)
        spend = {"totals": totals, "unattrRows": unattr_rows, "warnings": warnings,
                 "hints": {}}
    else:
        agg: dict[int, dict] = {}
        daily: dict[str, dict] = {}
        thin = [labels[i] for i, k in enumerate(blocks) if blocks[k].get("metricsMissing")]
        for acc, d in blocks.items():
            for r in d.get("rows") or []:
                try:
                    sid = int(r.get("skuId"))
                except (TypeError, ValueError):
                    continue
                cur = agg.setdefault(sid, {"skuId": sid, "itemName": r.get("itemName") or "",
                                           "category": r.get("category") or "",
                                           "__seen": set(),
                                           **{k: None for k in CPS_ADD}})
                for k in CPS_ADD:
                    v = r.get(k)
                    if v is None:
                        continue
                    cur[k] = float(cur[k] or 0) + float(v)
                    cur["__seen"].add(k)
                if not cur["itemName"]:
                    cur["itemName"] = r.get("itemName") or ""
            for day in d.get("daily") or []:
                key = str(day.get("date") or "")
                slot = daily.setdefault(key, {"date": key, "payCommAmount": 0.0,
                                              "preCommAmount": 0.0, "clicks": 0,
                                              "orderCnt": 0, "orderGmv": 0.0,
                                              "fiOrderCnt": 0, "fiOrderGmv": 0.0, "roi": None})
                for k in ("payCommAmount", "preCommAmount", "orderGmv", "fiOrderGmv"):
                    slot[k] += float(day.get(k) or 0)
                for k in ("clicks", "orderCnt", "fiOrderCnt"):
                    slot[k] += int(day.get(k) or 0)
        rows = []
        for r in agg.values():
            seen = r.pop("__seen")
            for k in CPS_ADD:
                # 没有任何账号提供这一列时保持 None（页面显示「—」），不能写成 0 冒充数据
                if k not in seen:
                    r[k] = None
                elif k in ("clicks", "uv", "orderCnt", "payOrderCnt",
                           "fiOrderCnt", "orderUserCnt"):
                    r[k] = int(round(r[k]))
                else:
                    r[k] = round(r[k], 2)
            gmv = float(r.get("orderGmv") or 0)
            # 口径明确的两个比率才重算，付款佣金比例 / ROI 各店算法不同 → 留空
            r["preCommRate"] = (round(r["preCommAmount"] / gmv * 100, 2)
                                if gmv and r.get("preCommAmount") is not None else None)
            r["orderCvr"] = (round(r["orderCnt"] / r["uv"] * 100, 2)
                             if r.get("uv") and r.get("orderCnt") is not None else None)
            r["payCommRate"] = None
            r["roi"] = None
            rows.append(r)
        rows.sort(key=lambda r: -float(r.get("payCommAmount") or 0))
        daily_rows = [v for v in daily.values() if v.get("date")]
        for v in daily_rows:
            for k in ("payCommAmount", "preCommAmount", "orderGmv", "fiOrderGmv"):
                v[k] = round(v[k], 2)
        daily_rows.sort(key=lambda d: d["date"])
    payload = {"jobId": f"all-{mode}-{start}_{end}", "mode": mode, "account": "all",
               "accountLabel": "全部账号", "start": start, "end": end, "rows": rows,
               "accounts": list(blocks.keys()), "accountLabels": labels,
               "finishedAt": settings.now_iso()}
    if mode == "spend":
        payload["spend"] = spend
    else:
        payload["daily"] = daily_rows
        warnings = ["「全部账号」视图里 付款佣金比例 / ROI 不合并"
                    "（各店分母口径不同），请看单个账号的表。"]
        if thin:
            warnings.append(f"以下账号只有「联盟订单明细」缓存（不含点击数/UV/下单/预估等"
                            f"看板指标），这些列只含已取到看板指标的账号：{'、'.join(thin)}")
        payload["warnings"] = warnings
    return payload


# ================================================================ Excel
def _bold():
    from openpyxl.styles import Font
    return Font(bold=True)


def _center():
    from openpyxl.styles import Alignment
    return Alignment(horizontal="center", vertical="center")


def _fill():
    from openpyxl.styles import PatternFill
    return PatternFill("solid", fgColor="DDEBF7")


def build_cps_xlsx(rows: list[dict], daily: list[dict], start: str, end: str,
                   account_label: str = "", dim: str = "sku", source: str = "") -> bytes:
    """CPS 花费（付款佣金）导出。"""
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "SKU付款佣金"
    fill = _fill()
    cols = FIELDS
    ws.append(["SKU", "商品名称"] + [name for _, name, _ in cols])
    for c in ws[1]:
        c.font = _bold()
        c.fill = fill
        c.alignment = _center()

    def _num(v, k):
        t = dict((f[0], f[2]) for f in cols)[k]
        try:
            f = float(v)
        except (TypeError, ValueError):
            return v
        return f if t in ("money", "num") else int(f)

    for r in rows:
        ws.append([r.get("skuId"), r.get("itemName")]
                  + [_num(r.get(k), k) for k, _, _ in cols])
    total_pay = round(sum((float(r.get("payCommAmount") or 0)) for r in rows), 2)
    ws.append([])
    ws.append(["合计", f"{len(rows)} 个 SKU", total_pay])
    ws.freeze_panes = "C2"
    for i, w in enumerate([15, 46] + [17] * len(cols), 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row[2:]:
            if isinstance(c.value, float):
                c.number_format = "#,##0.00"
            elif isinstance(c.value, int):
                c.number_format = "#,##0"

    # 品类汇总（忽略斤数/g数/个数等规格，按大类汇总）
    cps_keys = ["payCommAmount", "preCommAmount", "clicks", "uv", "orderCnt", "orderGmv",
                "payOrderCnt", "fiOrderCnt", "fiOrderGmv", "orderUserCnt"]
    labels = {k: lab for k, lab, _ in FIELDS}
    cats = sorted(catalog.aggregate(rows, cps_keys), key=lambda x: -x["payCommAmount"])
    ws_c = wb.create_sheet("品类汇总", 1)
    ws_c.append(["品类", "SKU数"] + [labels[k] for k in cps_keys])
    for c in ws_c[1]:
        c.font = _bold()
        c.fill = fill
        c.alignment = _center()
    for it in cats:
        ws_c.append([it["category"], it["skuCount"]] + [it[k] for k in cps_keys])
    ws_c.append([])
    ws_c.append(["合计", f"{len(rows)} 个 SKU"] + [
        round(sum(it[k] for it in cats), 2) if k == "payCommAmount" else None for k in cps_keys])
    ws_c.freeze_panes = "C2"
    for i, w in enumerate([20, 10] + [17] * len(cps_keys), 1):
        ws_c.column_dimensions[get_column_letter(i)].width = w
    for row in ws_c.iter_rows(min_row=2):
        for c in row[2:]:
            if isinstance(c.value, float):
                c.number_format = "#,##0.00"
            elif isinstance(c.value, int):
                c.number_format = "#,##0"

    ws2 = wb.create_sheet("分日合计")
    ws2.append(["日期", "付款佣金金额(元)", "预估佣金金额(元)", "点击数", "下单订单量",
                "下单订单金额(元)", "完成订单量", "完成订单金额(元)", "ROI"])
    for c in ws2[1]:
        c.font = _bold()
        c.fill = fill
    for d in daily:
        ws2.append([d.get("date"), d.get("payCommAmount"), d.get("preCommAmount"), d.get("clicks"),
                    d.get("orderCnt"), d.get("orderGmv"), d.get("fiOrderCnt"),
                    d.get("fiOrderGmv"), d.get("roi")])
    if daily:
        ws2.append([])
        ws2.append(["合计", round(sum((d.get("payCommAmount") or 0) for d in daily), 2),
                    round(sum((d.get("preCommAmount") or 0) for d in daily), 2),
                    sum((d.get("clicks") or 0) for d in daily),
                    sum((d.get("orderCnt") or 0) for d in daily),
                    round(sum((d.get("orderGmv") or 0) for d in daily), 2),
                    sum((d.get("fiOrderCnt") or 0) for d in daily),
                    round(sum((d.get("fiOrderGmv") or 0) for d in daily), 2), None])
    for i, w in enumerate([13, 18, 18, 12, 13, 18, 13, 18, 10], 1):
        ws2.column_dimensions[get_column_letter(i)].width = w
    ws2.freeze_panes = "B2"

    ws3 = wb.create_sheet("说明")
    ws3.append(["统计区间", f"{start} ~ {end}"])
    ws3.append(["账号", account_label or "-"])
    ws3.append(["导出时间", time.strftime("%Y-%m-%d %H:%M:%S")])
    if source == "activity_orders":
        ws3.append(["数据来源", "京东联盟 → 订单明细（按订单完成日查询，逐单 totalCosFee 汇总，全渠道 CPS）"])
        ws3.append(["口径", "总佣金=佣金+团长服务费+平台技术服务费；与数据看板付款佣金逐日核对一致"])
    else:
        ws3.append(["数据来源", "京准通 数据看板 → 商品数据（atoms-api /union/dataBoard）"])
        ws3.append(["口径", "每个 SKU 单独取 orderData；付款佣金金额=payCommAmount（与页面「商品数据」一致）"])
    ws3.column_dimensions["A"].width = 14
    ws3.column_dimensions["B"].width = 92

    if dim == "cat":
        # 「按品类」导出：去掉 SKU 明细，品类汇总成为首屏
        try:
            wb.remove(wb["SKU付款佣金"])
        except KeyError:
            pass

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_spend_xlsx(rows: list[dict], spend: dict, start: str, end: str,
                     account_label: str = "", dim: str = "sku") -> bytes:
    """京准通广告花费（按 SKU）导出。"""
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    totals = (spend or {}).get("totals") or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "SKU广告花费"
    fill = _fill()
    ws.append(["SKU", "商品名称"] + [name for _, name, _ in SPEND_FIELDS])
    for c in ws[1]:
        c.font = _bold()
        c.fill = fill
        c.alignment = _center()
    for r in rows:
        ws.append([r.get("skuId"), r.get("itemName")]
                  + [float(r.get(k) or 0) for k, _, _ in SPEND_FIELDS])
    ws.append([])
    ws.append(["合计", f"{len(rows)} 个 SKU"] + [
        round(sum((float(r.get(k) or 0)) for r in rows), 2) if k == "jztCost" else None
        for k, _, _ in SPEND_FIELDS])
    ws.freeze_panes = "C2"
    for i, w in enumerate([15, 46] + [17] * len(SPEND_FIELDS), 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row[2:]:
            if isinstance(c.value, float):
                c.number_format = "#,##0.00"
            elif isinstance(c.value, int):
                c.number_format = "#,##0"

    sp_keys = [k for k, _, _ in SPEND_FIELDS]
    sp_labels = {k: lab for k, lab, _ in SPEND_FIELDS}
    cats = sorted(catalog.aggregate(rows, sp_keys), key=lambda x: -x.get("jztCost", 0))
    ws_c = wb.create_sheet("品类汇总", 1)
    ws_c.append(["品类", "SKU数"] + [sp_labels[k] for k in sp_keys])
    for c in ws_c[1]:
        c.font = _bold()
        c.fill = fill
        c.alignment = _center()
    for it in cats:
        ws_c.append([it["category"], it["skuCount"]] + [it[k] for k in sp_keys])
    ws_c.append([])
    ws_c.append(["合计", f"{len(rows)} 个 SKU"] + [
        round(sum(it[k] for it in cats), 2) if k == "jztCost" else None for k in sp_keys])
    ws_c.freeze_panes = "C2"
    for i, w in enumerate([20, 10] + [17] * len(sp_keys), 1):
        ws_c.column_dimensions[get_column_letter(i)].width = w
    for row in ws_c.iter_rows(min_row=2):
        for c in row[2:]:
            if isinstance(c.value, float):
                c.number_format = "#,##0.00"
            elif isinstance(c.value, int):
                c.number_format = "#,##0"

    unattr_rows = (spend or {}).get("unattrRows") or []
    if unattr_rows:
        ws_u = wb.create_sheet("未归因花费")
        ws_u.append(["项目", "花费(元)"])
        for c in ws_u[1]:
            c.font = _bold()
            c.fill = fill
        for r in unattr_rows:
            ws_u.append([r.get("name"), r.get("cost")])
        ws_u.append([])
        ws_u.append(["合计", round(sum(float(r.get("cost") or 0) for r in unattr_rows), 2)])
        ws_u.column_dimensions["A"].width = 46
        ws_u.column_dimensions["B"].width = 14

    kw_rows = (spend or {}).get("keywordRows") or []
    if kw_rows:
        ws4 = wb.create_sheet("未归因关键词计划")
        ws4.append(["计划ID", "计划名称", "花费(元)"])
        for c in ws4[1]:
            c.font = _bold()
            c.fill = fill
        for r in kw_rows:
            ws4.append([r.get("campaignId"), r.get("campaignName"), r.get("cost")])
        ws4.append([])
        ws4.append(["合计", f"{len(kw_rows)} 个计划",
                    round(sum(r.get("cost") or 0 for r in kw_rows), 2)])
        ws4.column_dimensions["A"].width = 16
        ws4.column_dimensions["B"].width = 60
        ws4.column_dimensions["C"].width = 14

    ws3 = wb.create_sheet("说明")
    ws3.append(["统计区间", f"{start} ~ {end}"])
    ws3.append(["账号", account_label or "-"])
    ws3.append(["导出时间", time.strftime("%Y-%m-%d %H:%M:%S")])
    ws3.append(["数据来源", "智能投放 = jst 商品报表（按 skuId）；"
                          "关键词 = 报表中心创意报表（按创意落地页 SKU，含已删除计划）；"
                          "全站智能推广 = 报表中心计划级金额（含已删除计划）+ 计划行在投 SKU"
                          "（skuIdList，已扣 SKU 黑名单）；"
                          "全站营销 = 全站营销报表（单品推广的 sxuId）"])
    ws3.append(["花费合计", totals.get("total")])
    ws3.append(["  其中 智能投放", totals.get("jst")])
    ws3.append(["  其中 关键词计划", totals.get("keywordTotal")])
    ws3.append(["  其中 全站智能推广", totals.get("shopSmart")])
    ws3.append(["  其中 全站营销", totals.get("swa")])
    ws3.append(["快车计划报表合计", totals.get("msaPlanTotal")])
    ws3.append(["全站营销报表合计", totals.get("swaPlanTotal")])
    ws3.append(["未归因合计", totals.get("unattr")])
    ws3.append(["未归因说明", "只按能定位到的 SKU 归因（计划 spuId / 创意落地页 / sxuId），"
                              "定位不到的花费单列在「未归因花费」sheet，绝不按比例摊到商品上。"
                              "「快车计划报表合计」应与京准通快车花费一致。"])
    ws3.column_dimensions["A"].width = 22
    ws3.column_dimensions["B"].width = 95

    if dim == "cat":
        try:
            wb.remove(wb["SKU广告花费"])
        except KeyError:
            pass

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def read_cached(mode: str, account: str, start: str, end: str) -> dict | None:
    """只读本地缓存（精确命中 → 多段拼接），不启动浏览器、不发请求。

    给「月度利润分析」这类要复用花费数据的页面调用。
    """
    runner = PayCommRunner(mode)          # 仅用于读文件，不涉及 Profile 锁
    try:
        data = runner.cached_result(account, start, end)
        if data:
            return data
        got = runner.use_stitched(account, start, end)
        if got and got.get("jobId"):
            return runner._results.get(got["jobId"])
    except Exception:  # noqa: BLE001
        return None
    return None


# ================================================================ 任务
MODES = {
    # mode: (磁盘文件名前缀, 页面标题, 按钮文案)
    "cps": ("paycomm", "CPS 花费", "「CPS 花费」"),
    "spend": ("paycomm_spend", "京准通花费", "「京准通花费」"),
}


class PayCommRunner:
    """花费一览的后台任务（单线程串行 + 进度快照）。

    mode="cps"   → 只抓数据看板的 CPS 付款佣金（按 SKU 逐个 orderData，慢）
    mode="spend" → 只抓京准通广告花费（智能投放商品报表 + 快车计划，快）

    profile_lock 由调用方注入（webapp 的 LoginSession._profile_lock），
    与扫码登录 / 登录态检查 / 保活互斥，避免同一 Profile 被两个上下文打开。
    """

    def __init__(self, mode: str = "cps", profile_lock=None):
        if mode not in MODES:
            raise ValueError(f"未知 mode: {mode}")
        self.mode = mode
        self._lock = threading.Lock()
        self._profile_lock = profile_lock
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._results: dict[str, dict] = {}
        self._state = {
            "running": False, "jobId": None, "account": None, "range": None,
            "total": 0, "done": 0, "message": "", "error": None,
            "startedAt": None, "finishedAt": None, "cancelled": False, "cached": False,
        }

    # -------------------------------------------------- 对外
    def snapshot(self, with_rows: bool = False) -> dict:
        with self._lock:
            state = dict(self._state)
        job_id = state.get("jobId")
        data = self._results.get(job_id) if job_id else None
        if with_rows and data is None and not state.get("running"):
            # 进程重启 / 换了浏览器标签：把最近一次落盘结果恢复出来
            data = self._latest_from_disk()
            if data:
                state.update(jobId=data.get("jobId"), account=data.get("account"),
                             range=[data.get("start"), data.get("end")],
                             message=state.get("message") or "以上是最近一次保存的结果")
        if with_rows and data:
            state["rows"] = data.get("rows") or []
            state["mode"] = self.mode
            # 「全部账号」部分命中：结果里带 partial / 缺失账号，前端先照出已有部分，
            # 后台补抓继续跑，抓完再整体刷新一次
            if data.get("partial"):
                state["partial"] = True
                state["missing"] = data.get("missing") or []
            if data.get("warnings"):
                state["warnings"] = data["warnings"]
            if self.mode == "cps":
                state["daily"] = data.get("daily") or []
                state["totalPay"] = round(sum((float(r.get("payCommAmount") or 0))
                                              for r in state["rows"]), 2)
            else:
                state["spend"] = data.get("spend") or {}
        return state

    def all_payload(self, start: str, end: str, allow_missing: bool = False) -> dict | None:
        """只用本地缓存拼「全部账号」。

        allow_missing=False：所有账号都要有缓存，否则返回 None（交给 run_all 去补抓）；
        allow_missing=True：缺的账号跳过，并在 warnings 里点名（有的账号确实没有这块数据）。
        """
        blocks: dict[str, dict] = {}
        missing: list[str] = []
        for a in settings.ad_accounts():
            try:
                d = self.cached_result(a["key"], start, end)
            except Exception:  # noqa: BLE001
                d = None
            # 只有按天订单缓存（缺点击/UV/下单/预估）= 还没补齐看板指标，按「缺缓存」处理
            if d is None or (self.mode == "cps" and d.get("metricsMissing")):
                missing.append(a["key"])
            else:
                blocks[a["key"]] = d
        if missing and not allow_missing:
            return None
        payload = merge_all_blocks(blocks, self.mode, start, end)
        if payload:
            payload["missing"] = missing
            if missing:
                labels = [settings.get_account(k).get("label") or k for k in missing]
                payload.setdefault("warnings", []).append(
                    f"以下账号没有该区间的{MODES[self.mode][2]}缓存，已跳过："
                    f"{'、'.join(labels)}（可切到该账号单独抓一次）")
        return payload

    def run_all_background(self, start: str, end: str, note: str = "") -> dict:
        """「全部账号」：逐账号读缓存，缺的就抓，最后合并成一张总览。"""
        start, end = norm_range(start, end)
        with self._lock:
            if self._state.get("running"):
                return {"ok": False, "error": f"已有{MODES[self.mode][2]}任务在运行，请等它结束"}
            job_id = time.strftime("%Y%m%d%H%M%S") + "-" + self.mode + "-all"
            self._cancel.clear()
            self._state.update({
                "running": True, "jobId": job_id, "account": "all", "range": [start, end],
                "total": 0, "done": 0, "message": note or "正在检查各账号缓存…", "error": None,
                "startedAt": settings.now_iso(), "finishedAt": None, "cancelled": False,
                "cached": False,
            })
        t = threading.Thread(target=self._work_all, args=(job_id, start, end),
                             name=f"paycomm-{self.mode}-all", daemon=True)
        self._thread = t
        t.start()
        return {"ok": True, "jobId": job_id, "account": "all", "start": start, "end": end}

    def _work_all(self, job_id: str, start: str, end: str) -> None:
        try:
            accs = list(settings.ad_accounts())
            labels = {a["key"]: (a.get("label") or a["key"]) for a in accs}
            keys = [a["key"] for a in accs]
            for i, key in enumerate(keys, 1):
                if self._cancel.is_set():
                    break
                _cached = self.cached_result(key, start, end)
                _thin = bool(_cached and self.mode == "cps" and _cached.get("metricsMissing"))
                if _cached is not None and not _thin:
                    self._set(running=True, account="all", jobId=job_id,
                              message=f"[{i}/{len(keys)}] {labels.get(key, key)}：命中本地缓存")
                    continue
                if _thin:
                    self._set(running=True, account="all", jobId=job_id,
                              message=f"[{i}/{len(keys)}] {labels.get(key, key)}："
                                      f"按天缓存缺看板指标，补抓点击/UV/下单/预估…")
                else:
                    self._set(running=True, account="all", jobId=job_id,
                              message=f"[{i}/{len(keys)}] {labels.get(key, key)}："
                                      f"本地没有缓存，开始抓取…")
                try:
                    self._work(f"{job_id}-{key}", key, start, end)
                except Exception as exc:  # noqa: BLE001
                    self._set(running=True, account="all", jobId=job_id,
                              message=f"{labels.get(key, key)} 抓取失败（{type(exc).__name__}），"
                                      f"已跳过")
                self._set(running=True, account="all", jobId=job_id)
            if self._cancel.is_set():
                self._set(running=False, cancelled=True, jobId=job_id, account="all",
                          message="已取消，未生成总览", error=None)
                return
            payload = self.all_payload(start, end, allow_missing=True)
            if not payload:
                raise RuntimeError("各账号都没有该区间的可用缓存，无法合并总览")
            payload["jobId"] = job_id
            self._results[job_id] = payload
            skip = len(payload.get("missing") or [])
            self._set(running=False, cancelled=False, jobId=job_id, account="all",
                      range=[start, end], cached=False, error=None,
                      total=len(payload["rows"]), done=len(payload["rows"]),
                      finishedAt=settings.now_iso(),
                      message=(f"完成：全部账号 {len(payload['rows'])} 个 SKU，"
                               f"{len(payload.get('accounts') or [])} 个账号的缓存已合并"
                               + (f"（{skip} 个账号没有该区间数据，已跳过）" if skip else "")))
        except Exception as exc:  # noqa: BLE001
            self._set(running=False, error=f"{type(exc).__name__}: {exc}",
                      finishedAt=settings.now_iso(), message=f"失败：{exc}")

    def run_background(self, account: str, start: str, end: str, note: str = "") -> dict:
        if str(account).lower() == "all":
            return self.run_all_background(start, end, note=note)
        start, end = norm_range(start, end)
        key = settings.get_account(account)["key"]
        with self._lock:
            if self._state.get("running"):
                return {"ok": False, "error": f"已有{MODES[self.mode][2]}任务在运行，请等它结束"}
            job_id = time.strftime("%Y%m%d%H%M%S") + "-" + self.mode + "-" + key
            self._cancel.clear()
            self._state.update({
                "running": True, "jobId": job_id, "account": key, "range": [start, end],
                "total": 0, "done": 0, "message": note or "正在启动浏览器…", "error": None,
                "startedAt": settings.now_iso(), "finishedAt": None, "cancelled": False,
                "cached": False,
            })
        t = threading.Thread(target=self._work, args=(job_id, key, start, end),
                             name=f"paycomm-{self.mode}-{key}", daemon=True)
        self._thread = t
        t.start()
        return {"ok": True, "jobId": job_id, "account": key, "start": start, "end": end}

    def cancel(self) -> dict:
        with self._lock:
            running = bool(self._state.get("running"))
        if running:
            self._cancel.set()
        return {"ok": True, "cancelRequested": running}

    def export(self, job_id: str | None = None, account: str | None = None,
               start: str | None = None, end: str | None = None,
               dim: str = "sku") -> tuple[bytes, str] | None:
        """取结果的 Excel：优先按 (账号, 区间) 找缓存文件，其次内存 / jobId。"""
        data = None
        if str(account or "").lower() == "all" and start and end:
            data = self.all_payload(start, end)
        if account and start and end and data is None:
            try:
                data = self.cached_result(account, start, end)
            except Exception:  # noqa: BLE001
                data = None
        job_id = job_id or self.snapshot().get("jobId")
        if not data:
            data = self._results.get(job_id) if job_id else None
        if not data and job_id:
            data = self._load_from_disk(job_id)
        if not data and account and start and end:
            got = self.use_stitched(account, start, end)   # 拼接结果只在内存，重启后这里重建
            if got and got.get("jobId"):
                data = self._results.get(got["jobId"])
        if not data:
            data = self._latest_from_disk()   # 兜底：最近一次落盘结果
        if not data:
            return None
        label = data.get("accountLabel") or data.get("account")
        suffix = "_品类" if dim == "cat" else ""
        if self.mode == "spend":
            xlsx = build_spend_xlsx(data["rows"], data.get("spend") or {},
                                    data["start"], data["end"], label, dim=dim)
            fname = (f"京准通花费{suffix}_{data.get('account')}"
                     f"_{data['start']}_{data['end']}.xlsx")
        else:
            xlsx = build_cps_xlsx(data["rows"], data.get("daily") or [],
                                  data["start"], data["end"], label, dim=dim,
                                  source=data.get("source") or "")
            fname = (f"CPS花费{suffix}_{data.get('account')}"
                     f"_{data['start']}_{data['end']}.xlsx")
        return xlsx, fname

    # -------------------------------------------------- 本地缓存
    # 规则：一次抓取 = 一个 (账号 + 区间) 的落地文件，之后再看同一区间直接读文件，
    #       只有用户显式点「重新抓取」才会重新请求京准通。
    #       不做任何自动过期 / 自动清理，删除只能由用户手动触发。
    def cached_result(self, account: str, start: str, end: str) -> dict | None:
        key = settings.get_account(account)["key"]
        fp, _ = self._disk_paths(key, start, end)
        data = None
        if fp.exists():
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                data = None
        if data is not None:
            if not data.get("rows") and not data.get("noSpend"):
                data = None
            elif self.mode == "spend" and int(data.get("schema") or 1) < SPEND_SCHEMA:
                # 旧口径（无全站营销、漏已删计划）当缓存未命中：文件保留不删，重抓一次即可
                data = None
        if data is not None:
            for r in data.get("rows") or []:
                if not r.get("category"):
                    r["category"] = catalog.category_of(r.get("itemName") or "")
            st = fp.stat()
            data.setdefault("start", start)
            data.setdefault("end", end)
            data.setdefault("account", key)
            if not data.get("accountLabel"):
                data["accountLabel"] = settings.get_account(key).get("label") or key
            data["file"] = fp.name
            data["savedAt"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
            data["sizeKB"] = round(st.st_size / 1024, 1)
            return data

        # CPS 还有一份「按天」缓存（京东联盟订单明细，完成日口径）：
        # 整段文件没命中时，只要区间内每一天都有完整日缓存，就本地拼出来。
        # 注意：这份缓存只有付款佣金和完成订单量，**不含**数据看板的点击/UV/下单/预估，
        # 所以标 metricsMissing，调用方要补齐这些列时得走逐 SKU 的 `_work`。
        if self.mode == "cps":
            from . import activity
            try:
                got = activity.cps_payload(key, start, end)
            except Exception:  # noqa: BLE001
                got = None
            if got:
                got.setdefault("file", "cpsdays")
                got.setdefault("sizeKB", None)
                got["metricsMissing"] = True
                return got
        return None

    def use_cache(self, account: str, start: str, end: str) -> dict | None:
        """命中缓存时把结果直接摆到状态里（不启动浏览器、不请求接口）。"""
        start, end = norm_range(start, end)
        key = settings.get_account(account)["key"]
        with self._lock:
            if self._state.get("running"):
                return {"ok": False, "error": f"已有{MODES[self.mode][2]}任务在运行，请等它结束"}
        data = self.cached_result(key, start, end)
        if not data:
            return None
        job_id = data.get("jobId") or f"cache-{self.mode}-{key}-{start}_{end}"
        data["jobId"] = job_id
        self._results[job_id] = data
        rows = data.get("rows") or []
        src = ("（来自京东联盟订单明细的按天缓存，完成日口径，含团长活动与官方活动）"
               if data.get("source") == "activity_orders" else "")
        self._set(running=False, cancelled=False, cached=True, jobId=job_id,
                  account=key, range=[start, end], total=len(rows), done=len(rows),
                  error=None, finishedAt=settings.now_iso(),
                  message=(f"命中本地缓存{src}（{data.get('savedAt')} 抓取，本次未请求京准通）；"
                           f"需要最新数据请点「重新抓取」"))
        return {"ok": True, "cached": True, "jobId": job_id, "account": key,
                "start": start, "end": end, "savedAt": data.get("savedAt"),
                "rows": len(rows), "metricsMissing": bool(data.get("metricsMissing"))}

    def _parse_name(self, fp: Path) -> tuple[str, str, str] | None:
        """从文件名解析 (账号, 起, 止)；不符合 `<prefix>_<account>_<start>_<end>.json` 就返回 None。"""
        stem = fp.stem
        prefix = self._prefix() + "_"
        if not stem.startswith(prefix):
            return None
        parts = stem[len(prefix):].split("_")
        if len(parts) != 3:
            return None
        acc, s, e = parts
        try:
            dt.date.fromisoformat(s)
            dt.date.fromisoformat(e)
        except Exception:  # noqa: BLE001
            return None
        return acc, s, e

    def _spans(self, key: str) -> list[tuple[str, str]]:
        return sorted({(e["start"], e["end"]) for e in self.cache_entries()
                       if e.get("account") == key and e.get("start") and e.get("end")})

    def _cps_day_runs(self, key: str, start: str, end: str) -> list[tuple[str, str]]:
        """把连续的「CPS 日缓存」合并成段，用于和整段文件一起铺满区间。"""
        if self.mode != "cps":
            return []
        from . import activity
        runs: list[tuple[str, str]] = []
        run_start = prev = None
        cur, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
        while cur <= last:
            day = cur.isoformat()
            if activity.cps_day_good(key, day):
                if run_start is None:
                    run_start = day
                prev = day
            elif run_start is not None:
                runs.append((run_start, prev))
                run_start = None
            cur += dt.timedelta(days=1)
        if run_start is not None:
            runs.append((run_start, prev))
        return runs

    def use_stitched(self, account: str, start: str, end: str) -> dict | None:
        """用多段相邻缓存拼出完整区间（如 8 月 + 9 月 → 8/1~9/30），完全不请求京准通。

        只接受「首尾正好相接、完整覆盖且不外溢」的组合，避免把区间外的数据算进来。
        CPS 额外的按天缓存也当作可拼接的段：整段文件 + 日缓存混着铺满也行，
        这样 1/1~1/24 算过之后，再查 1/11~1/24 不必重新逐个 SKU 抓。
        """
        start, end = norm_range(start, end)
        key = settings.get_account(account)["key"]
        with self._lock:
            if self._state.get("running"):
                return {"ok": False, "error": f"已有{MODES[self.mode][2]}任务在运行，请等它结束"}
        spans = [(s, e, "file") for s, e in self._spans(key)]
        spans += [(s, e, "days") for s, e in self._cps_day_runs(key, start, end)]
        cur, picked = start, []
        while cur <= end:
            # 同一开始日可能有多段（如 9/1~9/3 与 9/1~9/30）：取「不越过 end 的最长一段」，
            # 既保证覆盖，又不会把区间外的数据带进来
            cands = [x for x in spans if x[0] == cur and x[1] <= end]
            if not cands:
                return None
            hit = max(cands, key=lambda x: x[1])
            picked.append(hit)
            cur = (dt.date.fromisoformat(hit[1]) + dt.timedelta(days=1)).isoformat()
        if len(picked) < 2:
            return None                      # 单段就是精确命中，交给 use_cache
        from . import activity
        parts = []
        for s, e, kind in picked:
            if kind == "days":
                data = activity.cps_payload(key, s, e)
            else:
                data = self.cached_result(key, s, e)
            if not data:
                return None
            parts.append(data)

        rows: dict[int, dict] = {}
        daily: list[dict] = []
        sums: dict[str, float] = {}
        kw_map: dict[str, dict] = {}
        unattr_map: dict[str, dict] = {}
        hints: dict[int, str] = {}
        num_keys = [k for k, _, _ in (FIELDS if self.mode == "cps" else SPEND_FIELDS)]
        ratio_keys = {"payCommRate", "preCommRate", "orderCvr", "roi"}
        for d in parts:
            for r in d.get("rows") or []:
                try:
                    sku = int(r.get("skuId") or 0)
                except (TypeError, ValueError):
                    sku = 0
                if not sku:
                    continue
                tgt = rows.get(sku)
                if tgt is None:
                    tgt = {"skuId": sku, "itemName": r.get("itemName") or "",
                           "category": r.get("category") or "", "__seen": set()}
                    for k in num_keys:
                        tgt[k] = 0.0
                    rows[sku] = tgt
                if not tgt["itemName"] and r.get("itemName"):
                    tgt["itemName"] = r["itemName"]
                for k in num_keys:
                    if k in ratio_keys:
                        continue
                    v = r.get(k)
                    if v is None:
                        continue
                    try:
                        tgt[k] += float(v)
                        tgt["__seen"].add(k)
                    except (TypeError, ValueError):
                        pass
            daily.extend(d.get("daily") or [])
            sp = d.get("spend") or {}
            for k, v in (sp.get("totals") or {}).items():
                if isinstance(v, (int, float)):
                    sums[k] = sums.get(k, 0.0) + float(v)
            for c in sp.get("keywordRows") or []:
                ck = f"{c.get('campaignId')}|{c.get('campaignName')}"
                item = kw_map.setdefault(ck, {"campaignId": c.get("campaignId"),
                                              "campaignName": c.get("campaignName") or "",
                                              "cost": 0.0})
                item["cost"] += float(c.get("cost") or 0)
            for u in sp.get("unattrRows") or []:
                kk = str(u.get("key") or "other")
                item = unattr_map.setdefault(kk, {"key": kk,
                                                  "name": u.get("name") or "未归因",
                                                  "cost": 0.0})
                item["cost"] += float(u.get("cost") or 0)
            for k2, v2 in (sp.get("hints") or {}).items():
                hints.setdefault(int(k2), v2)

        for r in rows.values():
            seen = r.pop("__seen")
            for k in num_keys:
                r[k] = (None if (k in ratio_keys or k not in seen)
                        else round(float(r[k]), 2))
        out_rows = sorted(rows.values(),
                          key=lambda x: (x.get("jztCost") if self.mode == "spend"
                                         else x.get("payCommAmount")) or -1, reverse=True)
        daily.sort(key=lambda x: str(x.get("date") or ""))
        kw_rows = sorted(kw_map.values(), key=lambda x: -x["cost"])

        job_id = f"stitch-{self.mode}-{key}-{start}_{end}"
        label = settings.get_account(key).get("label") or key
        used_days = any(kind == "days" for _s, _e, kind in picked)
        payload = {"jobId": job_id, "mode": self.mode, "account": key, "accountLabel": label,
                   "start": start, "end": end, "rows": out_rows,
                   "stitched": [f"{a}~{b}" for a, b, _k in picked],
                   "source": ("activity_orders" if used_days and all(
                       kind == "days" for _s, _e, kind in picked) else
                       ("mixed" if used_days else None)),
                   "finishedAt": settings.now_iso()}
        if self.mode == "cps":
            payload["daily"] = daily
            # 拼进来的「按天」段只有付款佣金/完成单，没有看板指标；标记出来让页面继续补全
            if used_days or any(p.get("metricsMissing") for p in parts):
                payload["metricsMissing"] = True
        else:
            unattr_rows = sorted((u for u in unattr_map.values() if abs(u["cost"]) >= 0.01),
                                 key=lambda x: -x["cost"])
            for u in unattr_rows:
                u["cost"] = round(u["cost"], 2)
            sums["unattr"] = round(sum(u["cost"] for u in unattr_rows), 2)
            sums["skuCount"] = len(out_rows)
            # 合计直接按行加总（含「未归因」行），避免漏掉新增的列
            sums["total"] = round(sum(float(r.get("jztCost") or 0) for r in out_rows), 2)
            payload["spend"] = {"totals": sums, "keywordRows": kw_rows,
                                "unattrRows": unattr_rows, "hints": hints}
        self._results[job_id] = payload
        pieces = " + ".join(f"{a}~{b}" for a, b, _k in picked)
        self._set(running=False, cancelled=False, cached=True, jobId=job_id,
                  account=key, range=[start, end], total=len(out_rows), done=len(out_rows),
                  error=None, finishedAt=settings.now_iso(),
                  message=f"命中本地缓存拼接（{pieces}），未请求京准通；需要最新数据请点「重新抓取」")
        return {"ok": True, "cached": True, "stitched": True, "jobId": job_id,
                "account": key, "start": start, "end": end,
                "pieces": [f"{a}~{b}" for a, b, _k in picked], "rows": len(out_rows),
                "metricsMissing": bool(payload.get("metricsMissing"))}

    def cache_entries(self) -> list[dict]:
        """已落地的缓存清单（按同账号+区间去重，按抓取时间倒序）。"""
        out: dict[tuple, dict] = {}
        for fp in self._disk_files():
            parsed = self._parse_name(fp)
            if not parsed:
                continue          # 旧命名 / 不认识的文件不参与（避免一个区间两条记录）
            acc, start, end = parsed
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            rows = data.get("rows") or []
            if not rows:
                continue
            if self.mode == "cps":
                total = sum(float(r.get("payCommAmount") or 0) for r in rows)
            else:
                total = sum(float(r.get("jztCost") or 0) for r in rows)
            st = fp.stat()
            out[(acc, start, end)] = {
                "mode": self.mode,
                "account": acc,
                # 以当前配置的名称为准：账号改名后缓存清单也显示新名字（key 不变，缓存照旧命中）
                "accountLabel": (settings.get_account(acc).get("label")
                                 or data.get("accountLabel") or acc),
                "start": start, "end": end,
                "rows": len(rows), "total": round(total, 2),
                "jobId": data.get("jobId"),
                "savedAt": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                "sizeKB": round(st.st_size / 1024, 1),
                "files": [fp.name],
            }
        items = list(out.values())
        items.sort(key=lambda x: x["savedAt"], reverse=True)
        return items

    def delete_cache(self, account: str, start: str, end: str) -> dict:
        """手动删除某账号某区间的缓存（json + 同名 xlsx；兼容旧命名）。"""
        key = settings.get_account(account)["key"]
        jf, xf = self._disk_paths(key, start, end)
        base = jf.parent
        legacy = [base / f"{self._prefix()}_{start}_{end}_{key}.json",
                  base / f"{self._prefix()}_{start}_{end}_{key}.xlsx"]
        deleted: list[str] = []
        for fp in (jf, xf, *legacy):
            if fp.exists():
                try:
                    fp.unlink()
                    deleted.append(fp.name)
                except Exception:  # noqa: BLE001
                    pass
        # 内存里同一份结果也丢掉
        for jid, data in list(self._results.items()):
            if data.get("account") == key and data.get("start") == start and data.get("end") == end:
                self._results.pop(jid, None)
        return {"ok": True, "deleted": deleted,
                "error": None if deleted else "没有找到对应的缓存文件"}

    # -------------------------------------------------- 内部
    def _prefix(self) -> str:
        return MODES[self.mode][0]

    def _disk_paths(self, account: str, start: str, end: str) -> tuple[Path, Path]:
        base = Path(settings.DATA_DIR) / "reports"
        base.mkdir(parents=True, exist_ok=True)
        stem = f"{self._prefix()}_{account}_{start}_{end}"
        return base / f"{stem}.json", base / f"{stem}.xlsx"

    def _disk_files(self) -> list[Path]:
        base = Path(settings.DATA_DIR) / "reports"
        files = list(base.glob(f"{self._prefix()}_*.json"))
        if self.mode == "cps":
            # paycomm_*.json 会把 paycomm_spend_*.json 也匹配进来，排除掉
            files = [p for p in files if not p.name.startswith("paycomm_spend_")]
        return files

    def _load_from_disk(self, job_id: str) -> dict | None:
        for fp in self._disk_files():
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if data.get("jobId") == job_id:
                return data
        return None

    def _latest_from_disk(self) -> dict | None:
        """最近一次落盘结果（进程重启后仍能把上次的表恢复出来）。"""
        files = sorted(self._disk_files(), key=lambda p: p.stat().st_mtime, reverse=True)
        for fp in files[:3]:
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if data.get("rows"):
                return data
        return None

    def _set(self, **kw) -> None:
        with self._lock:
            self._state.update(kw)

    def _collect(self, page, account: str, start: str, end: str,
                 on_progress=None) -> tuple[list[dict], dict]:
        """在已打开的京准通页面上抓一个 mode 的数据，返回 (rows, extra)。

        extra = {"spend": {...}}（spend 模式）或 {"daily": [...]}（cps 模式）。
        不写盘、不动运行态；「花费一览」的手动任务与「月度利润」自动补抓共用这一份逻辑。
        """
        def say(msg: str, **kw) -> None:
            if on_progress:
                on_progress(msg)
            else:
                self._set(message=msg, **kw)

        rows: list[dict] = []
        extra: dict = {}
        if self.mode == "spend":
            say("正在读取京准通广告花费（快车：智能投放 / 关键词 / 全站智能推广 + 全站营销）…")
            spend = fetch_spend(page, start, end,
                                settings.get_account(account).get("account_id"),
                                on_progress=say)
            names: dict = {}
            try:
                # 只借商品列表补商品名（取不到不影响花费数据）
                goods = list_goods(page, start, end)
                names = {int(g["itemId"]): (g.get("itemName") or "") for g in goods}
            except Exception:  # noqa: BLE001
                names = {}
            hints = spend.get("hints") or {}
            # 计划级在投 SKU 落一份盘（data/<账号>/spu_plan_skus.json）：
            # 利润页/SPU 归集按它分摊 153 花费，别再退回「SPU 全量 − 黑名单」的猜测
            plan_skus = spend.pop("planSkus", None) or {}
            if plan_skus:
                try:
                    store.save_merge_map("spu_plan_skus",
                               {"fetchedAt": settings.now_str("%Y-%m-%d %H:%M:%S"),
                                "map": plan_skus}, account)
                except Exception:  # noqa: BLE001
                    pass
            rows = [{"skuId": sku, "itemName": (nm := names.get(sku) or hints.get(sku, "")),
                     "category": catalog.category_of(nm),
                     "jztJstCost": v["jst"], "jztShopCost": v["shop"],
                     "jztKwCost": v["kw"], "jztSwaCost": v["swa"], "jztCost": v["total"]}
                    for sku, v in (spend.get("bySku") or {}).items()]
            # 归不到商品的花费：单独成行（固定的负 SKU 编号，跨区间拼接也能对上），
            # 绝不按比例摊到具体商品上
            for u in spend.get("unattrRows") or []:
                key2 = str(u.get("key") or "other")
                col = {"kw": "jztKwCost", "swa": "jztSwaCost"}.get(key2, "jztShopCost")
                rows.append({"skuId": UNATTR_IDS.get(key2, -9199),
                             "itemName": u.get("name") or "未归因",
                             "category": "未归因",
                             "jztJstCost": 0.0, "jztShopCost": 0.0,
                             "jztKwCost": 0.0, "jztSwaCost": 0.0,
                             col: u.get("cost") or 0.0,
                             "jztCost": u.get("cost") or 0.0})
            rows.sort(key=lambda r: (r.get("jztCost") or -1), reverse=True)
            errs = spend.get("sourceErrors") or {}
            if errs:
                spend["warnings"] = [
                    f"{name} 取数失败（{msg}）——这一路按 0 计，其余几路正常；"
                    f"常见原因：该账号没开通这个产品线/报表，或接口临时返回 -301"
                    for name, msg in errs.items()]
                say(f"京准通花费已取到 {len(rows)} 个 SKU"
                    f"（{len(errs)} 路接口失败，已按 0 计）", total=len(rows), done=len(rows))
            else:
                say(f"京准通花费已取到 {len(rows)} 个 SKU", total=len(rows), done=len(rows))
            extra["spend"] = spend
        else:
            say("正在读取商品列表…")
            goods = list_goods(page, start, end)
            if goods:
                say(f"共 {len(goods)} 个 SKU，正在逐个取数…", total=len(goods))

            for i, g in enumerate(goods, 1):
                if self._cancel.is_set():
                    break
                sku = int(g["itemId"])
                try:
                    od = sku_metrics(page, sku, start, end)
                except Exception as exc:  # noqa: BLE001
                    od = {}
                    say(f"{sku} 取数失败（{type(exc).__name__}），已跳过")
                rec = {"skuId": sku, "itemName": g.get("itemName"),
                       "category": catalog.category_of(g.get("itemName") or "")}
                for k, _, _ in FIELDS:
                    rec[k] = od.get(k)
                rows.append(rec)
                say(f"已完成 {i}/{len(goods)}：{sku} 付款佣金 "
                    f"{float(rec.get('payCommAmount') or 0):,.2f} 元", done=i)
                _sleep(DELAY_SKU)

            if not self._cancel.is_set():
                say("正在取账户分日合计…")
                try:
                    extra["daily"] = daily_total(page, start, end)
                except Exception:  # noqa: BLE001
                    extra["daily"] = []
        return rows, extra

    def _work(self, job_id: str, account: str, start: str, end: str) -> None:
        from . import profile_lock as plock

        pw = ctx = None
        rows: list[dict] = []
        extra: dict = {}
        try:
            self._set(message="等待浏览器 Profile 空闲…")
            with plock.hold_compat(self._profile_lock, account=account, timeout=600,
                                   name=f"paycomm-{self.mode}"):
                try:
                    self._set(message="正在启动浏览器…")
                    pw, ctx = launch_persistent(headless=True, account=account)
                    page = ctx.pages[0] if getattr(ctx, "pages", None) else ctx.new_page()
                    page.goto(BOARD_PAGE, wait_until="domcontentloaded", timeout=90000)
                    page.wait_for_timeout(10000)
                    if not session_ok(page):
                        raise RuntimeError("登录态失效：请先到「登录」页扫码，或点控制台的「立即续期」")
                    rows, extra = self._collect(page, account, start, end)
                finally:
                    try:
                        ctx and ctx.close()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        pw and pw.stop()
                    except Exception:  # noqa: BLE001
                        pass

            spend = extra.get("spend") or {}
            daily = extra.get("daily") or []
            cancelled = self._cancel.is_set()
            if cancelled:
                # 取消 / 进程被重启打断：**绝不落盘**，否则会污染缓存（留下不完整的区间数据）
                self._set(running=False, cancelled=True, finishedAt=settings.now_iso(),
                          message=f"已取消，未写入缓存（本次已取 {len(rows)} 个 SKU 作废）",
                          error=None)
                return
            # 0 花费不是错误：有些账号整月没投广告（例如只靠自然流量），
            # 这时也要写一份「空表」缓存，页面显示 0，而不是每次查询都报错重抓。
            no_spend = False
            if not rows:
                if self.mode == "spend":
                    zero = abs(float((spend.get("totals") or {}).get("total") or 0)) < 0.01
                else:
                    zero = abs(sum(float(d.get("payCommAmount") or 0) for d in daily)) < 0.01
                if zero:
                    no_spend = True        # 该账号本来就没有这块花费：写空表，不当错误
                else:
                    raise RuntimeError("没有抓到任何 SKU 数据")

            sort_key = "jztCost" if self.mode == "spend" else "payCommAmount"
            rows.sort(key=lambda r: (r.get(sort_key) if r.get(sort_key) is not None else -1),
                      reverse=True)
            label = settings.get_account(account).get("label") or account

            payload = {"jobId": job_id, "mode": self.mode, "account": account,
                       "schema": SPEND_SCHEMA, "noSpend": no_spend,
                       "accountLabel": label, "start": start, "end": end, "rows": rows,
                       "finishedAt": settings.now_iso()}
            if self.mode == "spend":
                payload["spend"] = spend
            else:
                payload["daily"] = daily
            self._results[job_id] = payload
            try:
                jf, _ = self._disk_paths(account, start, end)
                jf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass

            if self.mode == "spend":
                total_jzt = round(sum((float(r.get("jztCost") or 0)) for r in rows), 2)
                kw = float(((spend.get("totals") or {}).get("keyword")) or 0)
                detail = (f"京准通花费合计 {total_jzt:,.2f} 元"
                          + (f"（另有未归因关键词 {kw:,.2f} 元）" if kw else ""))
            else:
                total_pay = round(sum((float(r.get("payCommAmount") or 0)) for r in rows), 2)
                detail = f"付款佣金合计 {total_pay:,.2f} 元"
            done_msg = (f"完成：该区间没有任何花费数据（0 元），已写入本地缓存"
                        if no_spend else
                        f"完成：{len(rows)} 个 SKU，{detail}（已写入本地缓存）")
            self._set(running=False, cancelled=False, cached=False,
                      finishedAt=settings.now_iso(), total=len(rows), done=len(rows),
                      message=done_msg, error=None)
        except Exception as exc:  # noqa: BLE001
            self._set(running=False, error=f"{type(exc).__name__}: {exc}",
                      finishedAt=settings.now_iso(), message=f"失败：{exc}")


def fetch_into_cache(page, mode: str, account: str, start: str, end: str,
                     on_progress=None) -> dict | None:
    """借一个已打开的京准通页面，同步抓某区间花费并写成与「花费一览」相同的缓存文件。

    「月度利润分析」发现花费缓存缺失时直接调用它补齐，用户不必再去别的页面手动抓一次。
    返回落盘的 payload；京准通花费为 0 时写一份「空表」缓存（noSpend），
    CPS 一个 SKU 都没抓到则返回 None、不写盘。
    """
    start, end = norm_range(start, end)
    key = settings.get_account(account)["key"]
    if mode == "cps" and settings.CPS_DAYS_ENABLED:
        # 优先走「订单明细 → 按完成日」：一次分页就覆盖所有 SKU，金额与数据看板
        # 的付款佣金同口径，而且按天落盘后任意子区间都能复用；比逐个 SKU 抓更省请求。
        from . import activity
        try:
            got = activity.fetch_cps_into_cache(page, key, start, end, on_progress)
        except Exception as exc:  # noqa: BLE001
            if on_progress:
                on_progress(f"订单明细按天补齐失败（{type(exc).__name__}），改用逐 SKU 抓取…")
            got = None
        if got:
            return got
    runner = PayCommRunner(mode)
    rows, extra = runner._collect(page, key, start, end, on_progress)
    no_spend = False
    if not rows:
        spend = extra.get("spend") or {}
        totals = spend.get("totals") or {}
        errs = totals.get("sourceErrors") or {}
        # 网络类失败（连接挂死、页面被重新导航、请求超时）不能当成「零花费」落缓存：
        # 一旦写了 noSpend，这个区间以后都会按 0 元复用，只能人工删文件才能纠正。
        # -301/-203 这类「没开通报表」的业务错误仍然照手册当零花费处理。
        net_fail = any(
            any(k in str(v) for k in ("Failed to fetch", "Execution context was destroyed",
                                      "Timeout", "timeout", "Target closed", "aborted"))
            for v in errs.values())
        if mode == "spend" and abs(float(totals.get("total") or 0)) < 0.01 and not net_fail:
            no_spend = True
        else:
            return None
    job_id = time.strftime("%Y%m%d%H%M%S") + "-" + mode + "-" + key
    payload = {"jobId": job_id, "mode": mode, "account": key, "schema": SPEND_SCHEMA,
               "noSpend": no_spend,
               "accountLabel": settings.get_account(key).get("label") or key,
               "start": start, "end": end, "rows": rows,
               "finishedAt": settings.now_iso(), "autoFilled": True}
    payload.update(extra)
    try:
        fp, _ = runner._disk_paths(key, start, end)
        fp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return payload
