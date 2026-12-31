# -*- coding: utf-8 -*-
"""商智(jdsz.jd.com)数据抓取：商品明细 + 流量概况。

商智网关(szgateway.jd.com)要求动态签名头 user-mnp/user-mup/uuid。
做法：先打开商智页面，捕获其自身请求的头与维度(getDims)，再复用这些头发起指定日期的请求。

用法:
    python -m jd_roi.scrape_sz product 2026-09-22 2026-09-26 cur
    python -m jd_roi.scrape_sz flow    2026-09-22 2026-09-26 cur
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import config, settings, store
from .browser import launch_profile

SZ = "https://szgateway.jd.com/api"
URL_PRODUCT = f"{SZ}/lowcode/productDetail/table/productTable.ajax"
URL_CORE = f"{SZ}/lowcode/flowSummary/getCoreSummary.ajax"
URL_FLOWSRC = f"{SZ}/lowcode/flowSummary/productFlow/getFlowSrcTop.ajax"
URL_ADVERT = f"{SZ}/lowcode/flow/payFlow/advertSummary/getSummaryData.ajax"

INDICATORS = [
    "jdr_sch_trade_deal_ord_ord_amt_sz_trade_deal_snapshot",
    "jdr_sch_trade_deal_ord_sku_qtty_sz_trade_deal_snapshot",
    "jdr_sch_trade_deal_ord_ord_qtty_sz_trade_deal_snapshot",
    "fo_jdr_sch_industry_deal_rate",
    "jdr_sch_traffic_brow_sku__page_qtty_traffic_plat_item_di_sz_bsg",
    "jdr_sch_traffic_brow_sku__page_cnt_traffic_plat_item_di_sz_bsg",
]

_JS_POST = """
async ({url, payload, headers, referer}) => {
  const r = await fetch(url, {method:'POST', credentials:'include',
    headers: Object.assign({'Content-Type':'application/json',
      'accept':'application/json, text/plain, */*',
      'referer': referer || 'https://jdsz.jd.com/'}, headers || {}),
    body: JSON.stringify(payload)});
  return {status: r.status, text: await r.text()};
}
"""


def _leaves(nodes, out):
    for n in nodes or []:
        if n.get("children"):
            _leaves(n["children"], out)
        elif n.get("value"):
            out.append(n["value"])


def _merge_uniq(dst: list, vals) -> None:
    for v in vals or []:
        if v and v not in dst:
            dst.append(v)


def _dims_cache_path() -> Path:
    return Path(settings.DATA_DIR) / "sz_dims.json"


def load_known_dims(account: str | None) -> dict:
    """该账号历史上见过的商智品牌/类目维度（按账号存，防某次页面只返回半截）。"""
    if not account:
        return {"brands": [], "cates": []}
    try:
        raw = json.loads(_dims_cache_path().read_text(encoding="utf-8")) or {}
        v = raw.get(str(account)) or {}
        return {"brands": list(v.get("brands") or []),
                "cates": list(v.get("cates") or [])}
    except Exception:  # noqa: BLE001
        return {"brands": [], "cates": []}


def remember_dims(account: str | None, brands: list, cates: list) -> None:
    if not account:
        return
    try:
        p = _dims_cache_path()
        try:
            raw = json.loads(p.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001
            raw = {}
        cur = raw.get(str(account)) or {}
        nb, nc = [], []
        _merge_uniq(nb, cur.get("brands") or [])
        _merge_uniq(nb, brands or [])
        _merge_uniq(nc, cur.get("cates") or [])
        _merge_uniq(nc, cates or [])
        raw[str(account)] = {"brands": nb, "cates": nc}
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass


class SzSession:
    """持有页面、动态头与维度。"""

    def __init__(self, page: "object", kind: str = "product", account: str | None = None):
        self.page = page
        self.kind = kind
        self.account = str(account or "") or None
        self.headers: dict = {}
        self.brands: list = []
        self.cates: list = []
        self.page_url = ("https://jdsz.jd.com/szweb/view/flow/flow-summary.html"
                         if kind == "flow" else
                         "https://jdsz.jd.com/szweb/view/market/advert-summary.html"
                         if kind == "ad" else
                         "https://jdsz.jd.com/szweb/view/product/productDetail.html")
        self.trigger = ("getCoreSummary.ajax" if kind == "flow" else
                        "advertSummary" if kind == "ad" else "productTable.ajax")

    def capture(self, wait_ms: int = 14000) -> None:
        def on_request(req):
            try:
                if self.trigger in req.url and not self.headers:
                    h = req.headers
                    for k in ("user-mnp", "user-mup", "uuid", "x-requested-with"):
                        if k in h:
                            self.headers[k] = h[k]
            except Exception:
                pass

        def on_response(resp):
            try:
                if "getDims.ajax" in resp.url:
                    d = json.loads(resp.text())
                    for dim in (d.get("body") or {}).get("data") or []:
                        if dim.get("dimCode") == "bsBrand":
                            _merge_uniq(self.brands,
                                        [v["value"] for v in dim.get("dimVals") or []
                                         if v.get("value")])
                        if dim.get("dimCode") == "bsCate":
                            got: list = []
                            _leaves(dim.get("dimVals"), got)
                            _merge_uniq(self.cates, got)
            except Exception:
                pass

        self.page.on("request", on_request)
        self.page.on("response", on_response)
        self.page.goto(self.page_url, wait_until="domcontentloaded", timeout=90000)
        self.page.wait_for_timeout(wait_ms)
        if self.account:
            # 和该账号历史上见过的维度取并集：某次 getDims 只回了半个类目树时，
            # 也不会漏掉整个类目下的 SKU（雨润禾纳豆 473 件就是这么丢的）
            known = load_known_dims(self.account)
            _merge_uniq(self.brands, known.get("brands") or [])
            _merge_uniq(self.cates, known.get("cates") or [])
            if self.brands or self.cates:
                remember_dims(self.account, self.brands, self.cates)

    def post(self, url: str, payload: dict) -> dict:
        res = self.page.evaluate(_JS_POST, {
            "url": url, "payload": payload, "headers": self.headers, "referer": self.page_url})
        return json.loads(res["text"])


def _base(start, end, cstart, cend, brands, cates, extra=None):
    p = {
        "realtime": False, "interval": "DAY", "dateType": "day",
        "startDate": start, "endDate": end,
        "compareStartDate": cstart, "compareEndDate": cend, "compareType": "hb",
        "bsBrand": brands, "bsCate3": cates, "channel": "all",
    }
    if extra:
        p.update(extra)
    return p


def realtime_payload(brands, cates, now=None):
    """商智「商品明细 → 实时」的参数：今天 00:00 到此刻，对比昨天同一时刻。

    页面上的「实时」就是这个口径（dateType=todayRealtime / interval=SECOND），
    返回的每行还带 `##compareValue`（昨天同刻的值），可以算同刻价格对比。
    """
    import datetime as _dt

    now = now or _dt.datetime.now()
    d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    y0 = d0 - _dt.timedelta(days=1)
    ynow = now - _dt.timedelta(days=1)
    fmt = "%Y-%m-%d %H:%M:%S"
    return {
        "realtime": True, "interval": "SECOND", "dateType": "todayRealtime",
        "startDate": d0.strftime(fmt), "endDate": now.strftime(fmt),
        "compareStartDate": y0.strftime(fmt), "compareEndDate": ynow.strftime(fmt),
        "compareType": "hb", "bsBrand": brands, "bsCate3": cates, "channel": "all",
    }


def main() -> int:
    account, args = config.parse_account(sys.argv[1:])
    kind = args[0] if len(args) > 0 else "product"
    start = args[1] if len(args) > 1 else config.DATE_START
    end = args[2] if len(args) > 2 else config.DATE_END
    tag = args[3] if len(args) > 3 else "cur"
    cstart, cend = config.DATE_CMP_START, config.DATE_CMP_END

    pw, context = launch_profile(headless=True, account=account)
    page = context.new_page()
    try:
        sz = SzSession(page, kind)
        sz.capture()
        print("headers:", {k: str(v)[:24] for k, v in sz.headers.items()}, "brands=", sz.brands, "cates=", sz.cates)
        if not sz.brands:
            print("[WARN] 未捕获到维度，接口可能失败")

        if kind == "ad":
            d = sz.post(URL_ADVERT, _base(start, end, cstart, cend, sz.brands, sz.cates))
            result = {"raw": d, "rows": ((d.get("body") or {}).get("data") or {}),
                      "dateStart": start, "dateEnd": end}
            name = f"sz_ad_{tag}"
            store.save(name, result, account)
            print(f"[OK] ad {start}~{end} -> {store._path(name, account)}")
            print(json.dumps(result["rows"], ensure_ascii=False)[:1500])
            return 0
        if kind == "flow":
            core = sz.post(URL_CORE, _base(start, end, cstart, cend, sz.brands, sz.cates))
            src = sz.post(URL_FLOWSRC, _base(start, end, cstart, cend, sz.brands, sz.cates, {
                "referIndicator": "jdr_sch_traffic_brow_sku_cnt_jd_unified_attribution_sz",
                "sort": "top", "attentionType": "",
                "groups": ["jdr_sch_traffic_cha_last_field_src_rmad_sz_2"],
                "attributes": ["jdr_sch_traffic_cha_last_field_src_rmad_sz_2"],
            }))
            result = {"core": (core.get("body") or {}).get("data") or [],
                      "source": (src.get("body") or {}).get("data") or [],
                      "rawCode": (core.get("header") or {}).get("code"),
                      "dateStart": start, "dateEnd": end}
            name = f"sz_flow_{tag}"
        else:
            d = sz.post(URL_PRODUCT, _base(start, end, cstart, cend, sz.brands, sz.cates, {
                "proType": "sku", "indicators": INDICATORS, "onlyAttention": False}))
            code = (d.get("header") or {}).get("code")
            if code != 0:
                raise RuntimeError(f"商品明细异常 code={code}: {json.dumps(d, ensure_ascii=False)[:300]}")
            result = {"rows": (d.get("body") or {}).get("data") or [], "dateStart": start, "dateEnd": end}
            name = f"sz_product_{tag}"

        store.save(name, result, account)
        n = len(result.get("rows") or result.get("core") or [])
        print(f"[OK] {kind} {start}~{end}: {n} 行 -> {store._path(name, account)}")
        return 0
    finally:
        context.close()
        pw.stop()


if __name__ == "__main__":
    sys.exit(main())
