# -*- coding: utf-8 -*-
"""京东联盟实时「券后到手价 + 满减券 + 秒杀」批量同步模块。

为什么需要这一层
----------------
商智「商品明细」的成交均价（成交金额 ÷ 件数）不包含京东平台补贴券（超级补贴、
品类/跨店满减券，例如 西兰苔 2.5斤 商智 ¥23.52，实际前台叠加「满16减5」后
到手价 ¥18.8）。逐个打开商品页不仅慢，还容易触发风控。

本模块提供两条零风控通道，统一落盘到 ``<DATA_DIR>/price/union_<日期>.json``：
  1. **京东联盟官方 OpenAPI（主通道）**：调用 ``jd.union.open.goods.query``
     （按官方文档 ``sceneId=2`` 单次批量查 20 个 SKU，全店 195 个 SKU 仅需 10 次
     HTTP 请求、~3 秒完成，不占浏览器、零风控；注：该接口在京东联盟属于【需申请】
     接口，需企业账号具备对应业务资质申请开通）；若未开通则降级尝试
     ``jd.union.open.goods.promotiongoodsinfo.query``。
  2. **浏览器 / 购物车被动回传（补充通道）**：配套油猴脚本在日常打开京东商品页
     或购物车页面时，自动将页面上的真实含券到手价 + 满减券回传到
     ``POST /api/price/ingest``，可覆盖千人千面定向券，同样零风控。
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

from . import dailystore as ds, settings

UNION_SUBDIR = "price"
ROUTER_URL = "https://api.jd.com/routerjson"
_FILE_LOCK = threading.Lock()
_SYNC_LOCK = threading.Lock()
_SYNC_STATE: dict = {
    "active": False,
    "mode": "",
    "total": 0,
    "done": 0,
    "matched": 0,
    "startedAt": None,
    "finishedAt": None,
    "error": None,
    "message": "",
}
_WATCH_IDLE_KEEPALIVE = 30.0
_WATCH_LOCK = threading.Lock()
_WATCH_COND = threading.Condition(_WATCH_LOCK)
_WATCH_QUEUE: deque = deque()
_WATCH_QUEUED_SET: set = set()
_WATCH_FALLBACK_PENDING: set = set()
_WATCH_WORKER_ALIVE = False
_WATCH_WARM = False
_WATCH_STATE: dict = {
    "active": False,
    "total": 0,
    "done": 0,
    "ok": 0,
    "fail": 0,
    "current": "",
    "queue": [],
    "queueLen": 0,
    "warm": False,
    "loginExpired": False,
    "account": "",
    "startedAt": None,
    "finishedAt": None,
    "error": None,
    "message": "",
    "results": {},
}


def _f(v):
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _fmt_num(v) -> str:
    n = _f(v)
    if n is None:
        return ""
    return str(int(n)) if n == int(n) else f"{n:.2f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------- 配置读写
def config_path() -> Path:
    settings.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    return settings.CONFIG_DIR / "union.json"


def load_config() -> dict:
    """读取联盟配置（优先 config/union.json，缺失字段回退环境变量）。"""
    cfg: dict = {}
    fp = config_path()
    if fp.exists():
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except (OSError, ValueError):
            pass
    app_key = str(cfg.get("appKey") or os.environ.get("JD_UNION_APP_KEY") or "").strip()
    app_secret = str(cfg.get("appSecret") or os.environ.get("JD_UNION_APP_SECRET") or "").strip()
    return {
        "appKey": app_key,
        "appSecret": app_secret,
        "account": str(cfg.get("account") or "").strip(),
        "enabled": bool(cfg.get("enabled", True)),
        "updatedAt": cfg.get("updatedAt") or "",
    }


def public_config() -> dict:
    """返回前端展示用的安全配置（脱敏 appSecret）。"""
    cfg = load_config()
    sec = cfg["appSecret"]
    masked = (sec[:4] + "****" + sec[-4:]) if len(sec) >= 10 else ("****" if sec else "")
    return {
        "configured": bool(cfg["appKey"] and cfg["appSecret"]),
        "appKey": cfg["appKey"],
        "appSecretMasked": masked,
        "hasSecret": bool(sec),
        "account": cfg["account"],
        "enabled": cfg["enabled"],
        "updatedAt": cfg["updatedAt"],
    }


def save_config(app_key: str, app_secret: str = "", account: str = "",
                enabled: bool = True) -> dict:
    cur = load_config()
    ak = str(app_key or "").strip()
    sec = str(app_secret or "").strip()
    # 前端留空或传脱敏掩码时保留原有 secret
    if not sec or "****" in sec:
        sec = cur.get("appSecret") or ""
    data = {
        "appKey": ak,
        "appSecret": sec,
        "account": str(account or cur.get("account") or "").strip(),
        "enabled": bool(enabled),
        "updatedAt": settings.now_iso(),
    }
    fp = config_path()
    tmp = fp.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(fp)
    return public_config()


def has_openapi() -> bool:
    cfg = load_config()
    return bool(cfg["enabled"] and cfg["appKey"] and cfg["appSecret"])


# ---------------------------------------------------------------- 京东联盟 OpenAPI 调用
def _jd_sign(params: dict, app_secret: str) -> str:
    """京东开放平台标准 MD5 签名：secret + 排序拼接的 key+value + secret，32位大写。"""
    parts = [app_secret]
    for k in sorted(params.keys()):
        v = params[k]
        if v is None or v == "":
            continue
        parts.append(f"{k}{v}")
    parts.append(app_secret)
    return hashlib.md5("".join(parts).encode("utf-8")).hexdigest().upper()


def call_openapi(method: str, param_obj: dict,
                 app_key: str | None = None, app_secret: str | None = None,
                 timeout: int = 15) -> dict:
    """调用京东联盟 OpenAPI 路由（https://api.jd.com/routerjson）。"""
    cfg = load_config()
    ak = (app_key or cfg["appKey"]).strip()
    sec = (app_secret or cfg["appSecret"]).strip()
    if not ak or not sec:
        raise RuntimeError("尚未配置京东联盟 AppKey / AppSecret")
    ts = settings.now().strftime("%Y-%m-%d %H:%M:%S")
    params = {
        "method": method,
        "app_key": ak,
        "timestamp": ts,
        "format": "json",
        "v": "1.0",
        "sign_method": "md5",
        "360buy_param_json": json.dumps(param_obj, ensure_ascii=False, separators=(",", ":")),
    }
    params["sign"] = _jd_sign(params, sec)
    body = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        ROUTER_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded;charset=utf-8",
                 "User-Agent": "jd-roi/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"请求京东联盟 API 失败：{exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"京东联盟 API 返回非 JSON：{raw[:200]}") from exc

    if "error_response" in data:
        er = data["error_response"] or {}
        code = er.get("code")
        zh = er.get("zh_desc") or er.get("en_desc") or str(er)
        raise RuntimeError(f"联盟 API 错误 [{code}]：{zh}")

    # 京东路由把实际 JSON 包在 <method_with_underscores>_responce.queryResult 里
    resp_key = method.replace(".", "_") + "_responce"
    alt_key = method.replace(".", "_") + "_response"
    wrap = data.get(resp_key) or data.get(alt_key)
    if not isinstance(wrap, dict):
        # 兜底取第一个 dict value
        for v in data.values():
            if isinstance(v, dict):
                wrap = v
                break
    if not isinstance(wrap, dict):
        raise RuntimeError(f"联盟 API 返回格式异常：{raw[:240]}")

    inner = wrap.get("queryResult")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError as exc:
            raise RuntimeError(f"解析 queryResult 失败：{inner[:200]}") from exc
    if not isinstance(inner, dict):
        return wrap
    code = inner.get("code")
    if code not in (200, "200", None):
        raise RuntimeError(f"联盟业务错误 [{code}]：{inner.get('message') or ''}")
    return inner


def _parse_goods_query_item(g: dict) -> dict | None:
    """解析 jd.union.open.goods.query 返回的单条商品信息。"""
    sid = str(g.get("skuId") or "").strip()
    if not sid:
        return None
    pi = g.get("priceInfo") or {}
    list_price = _f(pi.get("price"))
    lowest_coupon = _f(pi.get("lowestCouponPrice"))
    lowest_price = _f(pi.get("lowestPrice"))

    # 提取最优可用券
    ci = g.get("couponInfo") or {}
    clist = ci.get("couponList") or []
    coupons = []
    now_ms = int(time.time() * 1000)
    for c in clist:
        if not isinstance(c, dict):
            continue
        disc = _f(c.get("discount"))
        quota = _f(c.get("quota"))
        end_t = c.get("useEndTime") or c.get("getEndTime")
        if end_t and isinstance(end_t, (int, float)) and end_t < now_ms:
            continue
        if disc and disc > 0:
            lbl = f"满{_fmt_num(quota)}减{_fmt_num(disc)}" if (quota and quota > 0) else f"立减{_fmt_num(disc)}"
            coupons.append({
                "quota": quota or 0,
                "discount": disc,
                "label": lbl,
                "isBest": bool(c.get("isBest")),
            })
    coupons.sort(key=lambda x: (0 if x["isBest"] else 1, -x["discount"]))

    # 秒杀信息
    sk_raw = g.get("seckillInfo") or {}
    sk_price = _f(sk_raw.get("seckillPrice"))
    sk_start = sk_raw.get("seckillStartTime")
    sk_end = sk_raw.get("seckillEndTime")
    sk_on = bool(sk_price and sk_price > 0 and (not sk_end or sk_end >= now_ms))
    seckill = {
        "on": sk_on,
        "price": round(sk_price, 2) if sk_price else None,
        "originPrice": _f(sk_raw.get("seckillOriPrice")),
        "startTime": sk_start,
        "endTime": sk_end,
    }

    # 确定真实到手价：优先 lowestCouponPrice，其次 lowestPrice / seckillPrice，最后 listPrice
    final_price = lowest_coupon
    if final_price is None or final_price <= 0:
        final_price = lowest_price
    if sk_on and sk_price and (final_price is None or sk_price < final_price):
        final_price = sk_price
    if final_price is None or final_price <= 0:
        final_price = list_price
    if final_price is None or final_price <= 0:
        return None

    # 筛选真正对当前价格生效的券标签（门槛 <= 原价）
    best_coupon = ""
    for c in coupons:
        if not list_price or not c["quota"] or list_price >= c["quota"] - 0.01:
            best_coupon = c["label"]
            break
    if not best_coupon and coupons and list_price and final_price < list_price - 0.01:
        best_coupon = coupons[0]["label"]

    comm = g.get("commissionInfo") or {}
    return {
        "skuId": sid,
        "name": str(g.get("skuName") or "")[:200],
        "finalPrice": round(final_price, 2),
        "listPrice": round(list_price, 2) if list_price else round(final_price, 2),
        "lowestPrice": round(lowest_price, 2) if lowest_price else None,
        "coupons": coupons[:4],
        "couponLabel": best_coupon,
        "seckill": seckill,
        "commissionShare": _f(comm.get("commissionShare")),
        "shopName": str((g.get("shopInfo") or {}).get("shopName") or ""),
        "source": "openapi",
        "at": settings.now_iso(),
    }


def _parse_promo_info_item(g: dict) -> dict | None:
    """解析 jd.union.open.goods.promotiongoodsinfo.query 返回的单条精简商品信息。"""
    sid = str(g.get("skuId") or "").strip()
    if not sid:
        return None
    wl = _f(g.get("wlUnitPrice"))
    up = _f(g.get("unitPrice"))
    price = wl if (wl and wl > 0) else up
    if not price or price <= 0:
        return None
    sk_on = bool(g.get("isSeckill"))
    return {
        "skuId": sid,
        "name": str(g.get("goodsName") or "")[:200],
        "finalPrice": round(price, 2),
        "listPrice": round(up, 2) if up else round(price, 2),
        "lowestPrice": round(price, 2),
        "coupons": [],
        "couponLabel": "",
        "seckill": {"on": sk_on, "price": round(price, 2) if sk_on else None},
        "commissionShare": _f(g.get("commisionRatioWl")) or _f(g.get("commisionRatioPc")),
        "shopName": "",
        "source": "openapi_basic",
        "at": settings.now_iso(),
    }


def fetch_openapi_batch(skus: list[str], app_key: str | None = None,
                        app_secret: str | None = None,
                        on_progress=None) -> tuple[dict[str, dict], str]:
    """批量通过京东联盟 OpenAPI 拉取一批 SKU 的券后到手价与券信息。

    先用 ``jd.union.open.goods.query``（含完整 couponInfo + lowestCouponPrice + seckillInfo），
    若无权限则自动降级到 ``jd.union.open.goods.promotiongoodsinfo.query``。
    返回 (records_by_sku, used_method)。
    """
    clean = []
    seen = set()
    for s in skus or []:
        sid = str(s or "").strip()
        if sid.isdigit() and sid not in seen:
            seen.add(sid)
            clean.append(sid)
    if not clean:
        return {}, "none"

    out: dict[str, dict] = {}
    used_method = "jd.union.open.goods.query"
    use_basic = False

    # 1. 尝试 goods.query（官方文档：传入数字 skuIds 需 sceneId=2，单次上限 20 个 SKU）
    chunk_size = 20
    for idx in range(0, len(clean), chunk_size):
        batch = clean[idx:idx + chunk_size]
        if not use_basic:
            try:
                res = call_openapi(
                    "jd.union.open.goods.query",
                    {"goodsReqDTO": {
                        "skuIds": [int(x) for x in batch],
                        "sceneId": 2,
                        "pageIndex": 1,
                        "pageSize": len(batch),
                    }},
                    app_key=app_key, app_secret=app_secret,
                )
                for g in (res.get("data") or []):
                    rec = _parse_goods_query_item(g)
                    if rec:
                        out[rec["skuId"]] = rec
            except RuntimeError as exc:
                msg = str(exc)
                # 权限不足时自动降级到基础 promotiongoodsinfo.query
                if idx == 0 and any(w in msg for w in ("权限", "authority", "no auth", "2001", "403", "无权")):
                    use_basic = True
                    used_method = "jd.union.open.goods.promotiongoodsinfo.query"
                else:
                    raise
        if use_basic:
            res = call_openapi(
                "jd.union.open.goods.promotiongoodsinfo.query",
                {"skuIds": ",".join(batch)},
                app_key=app_key, app_secret=app_secret,
            )
            for g in (res.get("data") or []):
                rec = _parse_promo_info_item(g)
                if rec:
                    out[rec["skuId"]] = rec
        if on_progress:
            on_progress(min(idx + len(batch), len(clean)), len(clean), len(out))
        if idx + chunk_size < len(clean):
            time.sleep(0.15)
    return out, used_method


def test_openapi(app_key: str | None = None, app_secret: str | None = None,
                 sample_sku: str = "100153951475") -> dict:
    """用单个样本 SKU 测试联盟 OpenAPI 连通性与接口权限。"""
    t0 = time.time()
    try:
        recs, method = fetch_openapi_batch([sample_sku], app_key=app_key, app_secret=app_secret)
    except Exception as exc:  # noqa: BLE001
        err = str(exc)
        # 若报 403 无访问权限，再测一次基础接口 jingfen.query，帮用户区分「密钥填错」与「密钥有效但缺按 SKU 查价权限」
        if "403" in err or "无访问权限" in err:
            try:
                call_openapi("jd.union.open.goods.jingfen.query",
                             {"goodsReq": {"eliteId": 1, "pageIndex": 1, "pageSize": 1}},
                             app_key=app_key, app_secret=app_secret)
                return {
                    "ok": False,
                    "authOk": True,
                    "elapsed": round(time.time() - t0, 2),
                    "error": ("AppKey / AppSecret 校验通过（基础接口已连通），但按 SKU 查价接口 "
                              "`jd.union.open.goods.query` 返回 403 无访问权限。\n"
                              "按京东联盟官方规范（articleId=191969），该接口属于【需申请权限】接口，"
                              "仅面向企业账号（工具商/导购/返利/内容渠道）开放商务申请（cps@jd.com）；"
                              "未开通前请直接切到「② 浏览器油猴同步」使用。"),
                }
            except Exception:  # noqa: BLE001
                pass
        return {"ok": False, "error": err, "elapsed": round(time.time() - t0, 2)}
    return {
        "ok": True,
        "method": method,
        "elapsed": round(time.time() - t0, 2),
        "sample": recs.get(str(sample_sku)),
        "note": ("已连通完整券后价接口（含优惠券 + 秒杀）"
                 if method == "jd.union.open.goods.query"
                 else "已连通基础查价接口（建议在开放平台开通 goods.query 以获取满减券明细）"),
    }


# ---------------------------------------------------------------- 落盘与挂载
def _dir() -> Path:
    d = settings.DATA_DIR / UNION_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def union_path(day: str) -> Path:
    return _dir() / f"union_{ds.norm_day(day)}.json"


def load_day(day: str | None = None) -> dict:
    from . import itemprobe

    day = ds.norm_day(day or ds.today())
    fp = union_path(day)
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"day": day, "rows": {}, "updatedAt": "", "source": ""}
    if not isinstance(data, dict):
        return {"day": day, "rows": {}, "updatedAt": "", "source": ""}
    data.setdefault("day", day)
    data.setdefault("rows", {})
    live_now = (day == ds.norm_day(ds.today()))
    for _rec in (data.get("rows") or {}).values():
        if isinstance(_rec, dict) and isinstance(_rec.get("seckill"), dict):
            _rec["seckill"] = itemprobe.normalize_seckill(
                _rec["seckill"], _rec.get("at") or "", live_now=live_now
            )
    return data


def save_records(records: dict[str, dict], day: str | None = None,
                 source: str = "openapi") -> dict:
    day = ds.norm_day(day or ds.today())
    with _FILE_LOCK:
        data = load_day(day)
        rows = data.get("rows") or {}
        for sid, rec in (records or {}).items():
            if not isinstance(rec, dict) or _f(rec.get("finalPrice")) is None:
                continue
            sid_s = str(sid or rec.get("skuId") or "").strip()
            if not sid_s:
                continue
            old = rows.get(sid_s) or {}
            # 浏览器/购物车实时同步含千人千面券，同天内若 OpenAPI 价更高不覆盖刚同步的更低真实到手价
            if source == "openapi" and old.get("source") in ("browser", "cart"):
                old_p = _f(old.get("finalPrice"))
                new_p = _f(rec.get("finalPrice"))
                try:
                    age = (settings.now().replace(tzinfo=None)
                           - datetime.fromisoformat(old.get("at") or "")).total_seconds()
                except (TypeError, ValueError):
                    age = 99999
                if old_p and new_p and old_p < new_p and age < 4 * 3600:
                    continue
            merged = dict(old)
            merged.update(rec)
            merged["skuId"] = sid_s
            merged["at"] = rec.get("at") or settings.now_iso()
            merged["source"] = rec.get("source") or source
            rows[sid_s] = merged
        data["rows"] = rows
        data["updatedAt"] = settings.now_iso()
        if source:
            data["source"] = source
        fp = union_path(day)
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(fp)
    return {"day": day, "saved": len(records or {}), "total": len(rows),
            "updatedAt": data["updatedAt"]}


def ingest_browser(items: list[dict], day: str | None = None) -> dict:
    """接收油猴脚本（京东商品页 / 购物车页）被动回传的真实含券到手价。"""
    day = ds.norm_day(day or ds.today())
    clean: dict[str, dict] = {}
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("skuId") or "").strip()
        fp = _f(raw.get("finalPrice") or raw.get("price"))
        if not sid.isdigit() or not fp or fp <= 0:
            continue
        lp = _f(raw.get("listPrice"))
        coupon = str(raw.get("couponLabel") or "").strip()[:40]
        if not coupon and raw.get("couponText"):
            m = re.search(r"满\s*\d+(?:\.\d+)?\s*减\s*\d+(?:\.\d+)?", str(raw.get("couponText")))
            if m:
                coupon = re.sub(r"\s+", "", m.group(0))
        sk_on = bool(raw.get("seckill"))
        src = str(raw.get("source") or "browser").strip()
        if src not in ("browser", "cart"):
            src = "browser"
        clean[sid] = {
            "skuId": sid,
            "name": str(raw.get("name") or "")[:200],
            "finalPrice": round(fp, 2),
            "listPrice": round(lp, 2) if (lp and lp > 0) else round(fp, 2),
            "couponLabel": coupon,
            "coupons": [{"label": coupon}] if coupon else [],
            "seckill": {"on": sk_on, "price": round(fp, 2) if sk_on else None},
            "source": src,
            "at": settings.now_iso(),
        }
    res = save_records(clean, day=day, source="browser")
    return {"ok": True, **res}


def attach(rows: list, day: str | None = None,
           only_day_field: str | None = None,
           active_cutoff: str | None = None,
           keep_skus: set | list | None = None) -> dict:
    """把当天的联盟/浏览器真实券后到手价挂载到价格行里。

    若传入 ``active_cutoff``（例如 anchor_day - 1 天），则连续 2 天无商智数据的旧链接
    默认不再贴今天的商品页价（保留其历史商智价；手动加入观察池的 ``keep_skus`` 除外）。
    """
    day = ds.norm_day(day or ds.today())
    data = load_day(day)
    by = data.get("rows") or {}
    keep_set = {str(s) for s in (keep_skus or [])}
    n = 0
    for r in rows or []:
        sid = str(r.get("skuId") or "")
        if only_day_field and str(r.get(only_day_field) or "") != day:
            continue
        if active_cutoff and sid not in keep_set:
            ld = str(r.get("latestDay") or "")
            if ld and ld < active_cutoff:
                continue
        rec = by.get(sid)
        if not rec:
            continue
        fp = _f(rec.get("finalPrice"))
        if fp is None or fp <= 0:
            continue
        r["unionPrice"] = round(fp, 2)
        r["unionListPrice"] = _f(rec.get("listPrice"))
        r["unionCoupon"] = rec.get("couponLabel") or ""
        r["unionSeckill"] = rec.get("seckill") or {"on": False}
        r["unionSource"] = rec.get("source") or "openapi"
        r["unionAt"] = rec.get("at") or ""
        if rec.get("commissionShare") is not None:
            r["unionComm"] = rec.get("commissionShare")
        n += 1
    return {
        "available": bool(by),
        "day": day,
        "count": n,
        "totalCached": len(by),
        "updatedAt": data.get("updatedAt") or "",
        "configured": has_openapi(),
    }


def attach_history(rows: list, days: list[str]) -> dict:
    """按日期序列把每天拉取到的真实前台价（union_<day> 优先，probe_<day> 兜底）挂到每行。

    给每行补上与 ``days`` 等长的：
      - ``sparkReal``: 每天实测真实到手价（未拉取的天为 None）
      - ``sparkCoupon``: 每天对应的满减券标签（无则 ""）
    """
    from . import itemprobe

    if not rows or not days:
        return {"daysWithReal": 0, "matchedRows": 0}
    day_list = [ds.norm_day(d) for d in days]
    # 每天只读一次本地 JSON 文件，构造 day -> {skuId: (price, coupon)}
    per_day: list[dict[str, tuple[float, str]]] = []
    days_with_real = 0
    for d in day_list:
        dm: dict[str, tuple[float, str]] = {}
        pr_rows = (itemprobe.load_day(d) or {}).get("rows") or {}
        for sid, rec in pr_rows.items():
            if not isinstance(rec, dict) or rec.get("error"):
                continue
            p = _f(rec.get("price"))
            if p and p > 0:
                dm[str(sid)] = (round(p, 2), str(rec.get("couponLabel") or ""))
        un_rows = (load_day(d) or {}).get("rows") or {}
        for sid, rec in un_rows.items():
            if not isinstance(rec, dict):
                continue
            p = _f(rec.get("finalPrice"))
            if p and p > 0:
                cpn = str(rec.get("couponLabel") or "")
                if not cpn and str(sid) in dm:
                    cpn = dm[str(sid)][1]
                dm[str(sid)] = (round(p, 2), cpn)
        if dm:
            days_with_real += 1
        per_day.append(dm)

    matched_rows = 0
    for r in rows:
        sid = str(r.get("skuId") or "")
        sp_real: list[float | None] = []
        sp_cpn: list[str] = []
        has_any = False
        for dm in per_day:
            hit = dm.get(sid)
            if hit is not None:
                sp_real.append(hit[0])
                sp_cpn.append(hit[1])
                has_any = True
            else:
                sp_real.append(None)
                sp_cpn.append("")
        r["sparkReal"] = sp_real
        r["sparkCoupon"] = sp_cpn
        if has_any:
            matched_rows += 1
    return {"daysWithReal": days_with_real, "matchedRows": matched_rows}


# ---------------------------------------------------------------- 后台批量同步
def sync_status() -> dict:
    with _SYNC_LOCK:
        st = dict(_SYNC_STATE)
    today_data = load_day()
    st["todayCount"] = len(today_data.get("rows") or {})
    st["todayUpdatedAt"] = today_data.get("updatedAt") or ""
    st["configured"] = has_openapi()
    return st


def sync_all_skus(account: str = "all", skus: list[str] | None = None,
                  log=None) -> dict:
    """同步全店（或指定列表）SKU 的联盟券后到手价（同步执行，2~3 秒即完成）。"""
    if not has_openapi():
        return {"ok": False, "error": "请先在「联盟券后价」里填入京东联盟 AppKey 与 AppSecret"}

    with _SYNC_LOCK:
        if _SYNC_STATE["active"]:
            return {"ok": False, "error": "联盟同步正在进行中，请稍候"}
        _SYNC_STATE.update({
            "active": True, "mode": "openapi", "total": 0, "done": 0, "matched": 0,
            "startedAt": settings.now_iso(), "finishedAt": None,
            "error": None, "message": "正在准备 SKU 清单…",
        })

    try:
        if not skus:
            from . import pricewatch
            today = ds.today()
            start = (today - __import__("datetime").timedelta(days=29)).isoformat()
            pw = pricewatch.build(account or "all", start, today.isoformat())
            skus = [str(r["skuId"]) for r in (pw.get("rows") or []) if r.get("skuId")]
        total = len(skus)
        with _SYNC_LOCK:
            _SYNC_STATE["total"] = total
            _SYNC_STATE["message"] = f"正在通过京东联盟 OpenAPI 批量查询 {total} 个 SKU…"

        def _prog(done: int, tot: int, hit: int):
            with _SYNC_LOCK:
                _SYNC_STATE["done"] = done
                _SYNC_STATE["matched"] = hit
                _SYNC_STATE["message"] = f"已查询 {done}/{tot}（匹配 {hit} 个券后价）…"

        recs, method = fetch_openapi_batch(skus, on_progress=_prog)
        saved = save_records(recs, source="openapi")
        msg = f"同步完成：{saved['saved']}/{total} 个 SKU 已更新含券到手价（{method}）"
        if log:
            log(f"[unionprice] {msg}")
        with _SYNC_LOCK:
            _SYNC_STATE.update({
                "active": False, "done": total, "matched": saved["saved"],
                "finishedAt": settings.now_iso(), "message": msg, "error": None,
            })
        return {"ok": True, "method": method, "total": total, **saved, "message": msg}
    except Exception as exc:  # noqa: BLE001
        err = str(exc)
        with _SYNC_LOCK:
            _SYNC_STATE.update({
                "active": False, "finishedAt": settings.now_iso(),
                "error": err, "message": f"同步失败：{err}",
            })
        return {"ok": False, "error": err}


# ---------------------------------------------------------------- 观察池 & 京东联盟页面逐个搜索
def watchlist_path() -> Path:
    settings.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    return settings.CONFIG_DIR / "price_watchlist.json"


def _union_account_list() -> list[dict]:
    """所有带「京东联盟」用途的账号（支持同一账号同时是 POP 订单店）。"""
    try:
        accts = settings.ACCOUNTS or settings.load_accounts() or []
    except Exception:  # noqa: BLE001
        accts = []
    return [a for a in accts if a.get("key") and settings.has_purpose(a, "union")]


def _default_union_account() -> tuple[str, str]:
    """优先取带「京东联盟」用途的账号（非 POP 且标签含「联盟」优先，其次账号列表顺序）。"""
    union_ps = _union_account_list()
    for a in union_ps:
        lbl = str(a.get("label") or "")
        if "联盟" in lbl and not settings.is_order_account(a):
            return str(a["key"]), lbl
    for a in union_ps:
        if not settings.is_order_account(a):
            return str(a["key"]), str(a.get("label") or a["key"])
    if union_ps:
        a = union_ps[0]
        return str(a["key"]), str(a.get("label") or a["key"])
    try:
        accts = settings.ACCOUNTS or settings.load_accounts() or []
    except Exception:  # noqa: BLE001
        accts = []
    for key in ("acct5", settings.MAIN_ACCOUNT):
        for a in accts:
            if a.get("key") == key and not settings.is_order_account(a):
                return str(key), str(a.get("label") or key)
    return settings.MAIN_ACCOUNT, settings.MAIN_ACCOUNT


def _account_label(key: str) -> str:
    try:
        for a in (settings.ACCOUNTS or settings.load_accounts() or []):
            if a.get("key") == key:
                return str(a.get("label") or key)
    except Exception:  # noqa: BLE001
        pass
    return key


def load_watchlist() -> dict:
    """读取观察池 SKU 列表（持久化于 config/price_watchlist.json）。"""
    fp = watchlist_path()
    data: dict = {}
    if fp.exists():
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except (OSError, ValueError):
            pass
    seen: set[str] = set()
    skus: list[str] = []
    for s in (data.get("skus") or []):
        sid = str(s or "").strip()
        if sid.isdigit() and sid not in seen:
            seen.add(sid)
            skus.append(sid)
    def_key, def_lbl = _default_union_account()
    acc = str(data.get("account") or "").strip() or def_key
    union_list = _union_account_list()
    valid_keys = {str(a["key"]) for a in union_list}
    if valid_keys and acc not in valid_keys:
        # 配置里的账号已不再具备京东联盟用途：回落到当前可用的联盟账号
        acc = def_key
    return {
        "skus": skus,
        "count": len(skus),
        "account": acc,
        "accountLabel": _account_label(acc) if acc != def_key else def_lbl,
        "accounts": [{"key": str(a["key"]), "label": str(a.get("label") or a["key"])}
                     for a in union_list],
        "updatedAt": str(data.get("updatedAt") or ""),
    }


def save_watchlist(skus: list[str], account: str | None = None) -> dict:
    cur = load_watchlist()
    seen: set[str] = set()
    clean: list[str] = []
    for s in skus or []:
        sid = str(s or "").strip()
        if sid.isdigit() and sid not in seen:
            seen.add(sid)
            clean.append(sid)
    acc = str(account or cur.get("account") or _default_union_account()[0]).strip()
    payload = {
        "skus": clean,
        "account": acc,
        "updatedAt": settings.now_iso(),
    }
    fp = watchlist_path()
    with _FILE_LOCK:
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(fp)
    return load_watchlist()


def add_watchlist(skus: list[str] | str) -> dict:
    if isinstance(skus, str):
        skus = [skus]
    cur = load_watchlist()
    merged = list(cur["skus"])
    for s in skus or []:
        sid = str(s or "").strip()
        if sid.isdigit() and sid not in merged:
            merged.append(sid)
    out = save_watchlist(merged)
    return {"ok": True, **out}


def remove_watchlist(sku: str) -> dict:
    sid = str(sku or "").strip()
    cur = load_watchlist()
    nxt = [x for x in cur["skus"] if x != sid]
    out = save_watchlist(nxt)
    return {"ok": True, "removed": sid, **out}


def toggle_watchlist(sku: str) -> dict:
    sid = str(sku or "").strip()
    if not sid.isdigit():
        return {"ok": False, "error": "SKU 格式不正确"}
    cur = load_watchlist()
    skus = list(cur["skus"])
    if sid in skus:
        skus = [x for x in skus if x != sid]
        in_pool = False
    else:
        skus.append(sid)
        in_pool = True
    out = save_watchlist(skus)
    return {"ok": True, "skuId": sid, "inPool": in_pool, **out}


# ---------------------------------------------------------------- 超补爆品（京东联盟「超补爆品」标签）
# 京东联盟「商品推广 → 全部商品」的 unionSearchGoods 支持 param.skuIds 数组批量查
# （单页 60 个 SKU），返回的 skuTagList 里带「超补爆品 / 超补爆品|优选」与「超级补贴」标签。
# 这里按「所选商智账号近 30 天有成交的 SKU」批量查询，3 次请求即可扫完 126 个 SKU。
_SUPER_LOCK = threading.Lock()
_SUPER_STOP = threading.Event()
_SUPER_STATE: dict = {
    "active": False,
    "total": 0,
    "done": 0,
    "matched": 0,
    "superSubsidy": 0,
    "account": "",
    "accounts": [],
    "startedAt": None,
    "finishedAt": None,
    "error": None,
    "message": "",
}
_SUPER_BATCH_SIZE = 50          # 单批 SKU 数（接口单页 60 条，留余量避免翻页）
_SUPER_LOOKBACK_DAYS = 30       # 扫描范围：近 30 天有成交的 SKU

_JS_SUPER_FIND_VM = """
() => {
  function find(vm){
    if(!vm) return null;
    if(vm.$data && Object.prototype.hasOwnProperty.call(vm.$data, 'skuIds')) return vm;
    for(const c of (vm.$children || [])){ const r = find(c); if(r) return r; }
    return null;
  }
  const root = document.querySelector('#app') && document.querySelector('#app').__vue__;
  return !!find(root);
}
"""

_JS_SUPER_RUN_SEARCH = """
({skus, pageNo}) => {
  function find(vm){
    if(!vm) return null;
    if(vm.$data && Object.prototype.hasOwnProperty.call(vm.$data, 'skuIds')) return vm;
    for(const c of (vm.$children || [])){ const r = find(c); if(r) return r; }
    return null;
  }
  const vm = find(document.querySelector('#app') && document.querySelector('#app').__vue__);
  if(!vm) return false;
  vm.skuIds = skus;
  if(vm.page){ vm.page.pageNo = pageNo || 1; }
  vm.loading = false;
  if(typeof vm.onSearch === 'function'){ vm.onSearch(); return true; }
  return false;
}
"""


def super_config_path() -> Path:
    settings.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    return settings.CONFIG_DIR / "super_subsidy.json"


def super_data_path() -> Path:
    return _dir() / "super_subsidy.json"


def _scope_account_options() -> list[dict]:
    try:
        return [{"key": a["key"], "label": a.get("label") or a["key"]}
                for a in settings.ad_accounts()]
    except Exception:  # noqa: BLE001
        return []


def load_super_config() -> dict:
    """读取超补爆品抓取配置：抓取范围（商智账号）、联盟账号、是否每日自动扫描。"""
    raw: dict = {}
    fp = super_config_path()
    if fp.exists():
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                raw = d
        except (OSError, ValueError):
            pass
    opts = _scope_account_options()
    valid = [x["key"] for x in opts]
    accs = [str(x or "").strip() for x in (raw.get("accounts") or []) if str(x or "").strip()]
    accs = [x for x in accs if x in valid]
    if not accs:
        accs = [settings.MAIN_ACCOUNT] if settings.MAIN_ACCOUNT in valid else (valid[:1] or [settings.MAIN_ACCOUNT])
    union_keys = [a["key"] for a in settings.union_accounts()]
    uacc = str(raw.get("account") or "").strip()
    if uacc and uacc not in union_keys:
        uacc = ""
    if not uacc:
        uacc = load_watchlist().get("account") or _default_union_account()[0]
    return {
        "accounts": accs,
        "account": uacc,
        "auto": bool(raw.get("auto", True)),
        "updatedAt": str(raw.get("updatedAt") or ""),
    }


def save_super_config(accounts: list[str] | None = None, account: str | None = None,
                      auto: bool | None = None) -> dict:
    cur = load_super_config()
    if accounts is not None:
        valid = {x["key"] for x in _scope_account_options()}
        raw = accounts if isinstance(accounts, (list, tuple, set)) else [accounts]
        clean = []
        for x in raw:
            k = str(x or "").strip()
            if k in valid and k not in clean:
                clean.append(k)
        if not clean:
            raise ValueError("超补爆品抓取范围至少选择一个账号")
        cur["accounts"] = clean
    if account is not None:
        a = str(account or "").strip()
        union_keys = {x["key"] for x in settings.union_accounts()}
        if a and a not in union_keys:
            raise ValueError("所选账号没有「京东联盟」用途，请先在 /login 勾选")
        if not a:
            a = load_watchlist().get("account") or _default_union_account()[0]
        cur["account"] = a
    if auto is not None:
        cur["auto"] = bool(auto)
    cur["updatedAt"] = settings.now_iso()
    payload = {"accounts": cur["accounts"], "account": cur["account"],
               "auto": cur["auto"], "updatedAt": cur["updatedAt"]}
    fp = super_config_path()
    with _FILE_LOCK:
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(fp)
    return load_super_config()


def load_super_data() -> dict:
    fp = super_data_path()
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    rows = d.get("rows")
    if isinstance(rows, dict):
        rows = list(rows.values())
    if not isinstance(rows, list):
        rows = []
    d["rows"] = rows
    return d


def _save_super_data(data: dict) -> None:
    fp = super_data_path()
    with _FILE_LOCK:
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(fp)


def _super_scope_skus(accounts: list[str]) -> list[str]:
    """按所选商智账号取近 30 天有成交的 SKU（去重、保持成交额降序）。"""
    from . import pricewatch
    today = ds.today()
    start = (today - timedelta(days=_SUPER_LOOKBACK_DAYS - 1)).isoformat()
    out: list[str] = []
    seen: set[str] = set()
    for key in accounts or []:
        try:
            pw = pricewatch.build(key, start, today.isoformat())
        except Exception:  # noqa: BLE001
            continue
        for r in (pw.get("rows") or []):
            sid = str(r.get("skuId") or "").strip()
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
    return out


def _parse_super_item(g: dict) -> dict | None:
    """解析联盟搜索返回的单个商品：标签（超补爆品 / 超级补贴）+ 券后价 + 佣金。"""
    if not isinstance(g, dict):
        return None
    sid = str(g.get("skuId") or "").strip()
    if not sid:
        return None
    base = _parse_union_web_item(g) or {}
    tags: list[str] = []
    for t in (g.get("skuTagList") or []):
        if isinstance(t, dict):
            nm = str(t.get("name") or "").strip()
            if nm and nm not in tags:
                tags.append(nm)
    img = str(g.get("imageUrl") or "").strip()
    if img.startswith("//"):
        img = "https:" + img
    comm = _f(g.get("commission"))
    return {
        "skuId": sid,
        "name": str(g.get("skuName") or base.get("name") or "")[:200],
        "imageUrl": img,
        "tags": tags,
        "isChaoBu": any("超补爆品" in t for t in tags),
        "isSuperSubsidy": any("超级补贴" in t for t in tags),
        "finalPrice": base.get("finalPrice"),
        "listPrice": base.get("listPrice"),
        "lowestPrice": base.get("lowestPrice"),
        "coupons": base.get("coupons") or [],
        "couponLabel": base.get("couponLabel") or "",
        "commissionShare": (base.get("commissionShare")
                            if base.get("commissionShare") is not None
                            else _f(g.get("commissionShare"))),
        "commission": round(comm, 2) if comm is not None else None,
        "shopName": base.get("shopName") or str((g.get("shopInfo") or {}).get("shopName") or ""),
        "at": settings.now_iso(),
    }


def super_scan_status() -> dict:
    with _SUPER_LOCK:
        st = dict(_SUPER_STATE)
    cfg = load_super_config()
    last = load_super_data()
    st["config"] = cfg
    st["accountOptions"] = [{"key": a["key"], "label": a.get("label") or a["key"]}
                            for a in settings.union_accounts()]
    st["scopeOptions"] = _scope_account_options()
    st["last"] = {k: last.get(k) for k in (
        "day", "updatedAt", "account", "accountLabel", "accounts", "accountLabels",
        "total", "checked", "matched", "superSubsidy", "failedCount", "error"
    ) if k in last}
    st["last"]["rowsCount"] = len(last.get("rows") or [])
    return st


def stop_super_scan() -> dict:
    _SUPER_STOP.set()
    with _SUPER_LOCK:
        if _SUPER_STATE.get("active"):
            _SUPER_STATE["message"] = "正在停止…"
    return {"ok": True}


def start_super_scan(accounts: list[str] | None = None, account: str | None = None,
                     log=None) -> dict:
    """启动超补爆品扫描（后台线程；同一时间只跑一个）。"""
    cfg = load_super_config()
    if accounts is not None or account is not None:
        cfg = save_super_config(accounts=accounts, account=account)
    accounts = list(cfg.get("accounts") or [])
    union_acc = str(cfg.get("account") or "").strip()
    if not union_acc:
        union_acc = load_watchlist().get("account") or _default_union_account()[0]
    acc_obj = next((a for a in settings.union_accounts() if a["key"] == union_acc), None)
    if acc_obj is None:
        return {"ok": False, "error": "没有可用的京东联盟账号（请先在 /login 给账号勾选「京东联盟」用途）"}
    with _SUPER_LOCK:
        if _SUPER_STATE.get("active"):
            return {"ok": False, "error": "超补爆品扫描正在进行，请稍候"}
        _SUPER_STATE.update({
            "active": True, "total": 0, "done": 0, "matched": 0, "superSubsidy": 0,
            "account": union_acc, "accounts": accounts,
            "startedAt": settings.now_iso(), "finishedAt": None,
            "error": None, "message": "准备扫描超补爆品…",
        })
    _SUPER_STOP.clear()
    threading.Thread(target=_super_scan_worker, args=(accounts, union_acc),
                     kwargs={"log": log}, name="super-subsidy", daemon=True).start()
    return {"ok": True, "accounts": accounts, "account": union_acc}


# OpenAPI「超级补贴」商品池（jd.union.open.goods.jingfen.query）：
# 13900=C补商品池、13902=超补系统选品-C补、13899=B补商品池、13884=超补爆品KA子频道、
# 13888=热卖子频道、13887=前N非KA。联盟页按 SKU 查询被限流时用这些池子按标题精确匹配兜底。
_SUPER_OPENAPI_ELITE_IDS = (13900, 13902, 13899, 13884, 13888, 13887)


def _parse_super_jingfen_item(g: dict, sid: str) -> dict | None:
    """解析联盟 OpenAPI jingfen.query 单条商品（SPU 级，按标题匹配到我们 SKU）。"""
    if not isinstance(g, dict) or not sid:
        return None
    tags: list[str] = []
    for t in (g.get("skuTagList") or []):
        if isinstance(t, dict):
            nm = str(t.get("name") or "").strip()
            if nm and nm not in tags:
                tags.append(nm)
    ppi = g.get("purchasePriceInfo") or {}
    pi = g.get("priceInfo") or {}
    final = (_f(ppi.get("purchasePrice")) or _f(pi.get("lowestCouponPrice"))
             or _f(pi.get("lowestPrice")) or _f(pi.get("price")))
    listp = _f(ppi.get("thresholdPrice")) or _f(pi.get("price"))
    comm = g.get("commissionInfo") or {}
    img = ""
    imgs = ((g.get("imageInfo") or {}).get("imageList") or [])
    if imgs and isinstance(imgs[0], dict):
        img = str(imgs[0].get("url") or "")
    return {
        "skuId": sid,
        "name": str(g.get("skuName") or "")[:200],
        "imageUrl": img,
        "tags": tags,
        "isChaoBu": any("超补爆品" in t for t in tags),
        "isSuperSubsidy": any("超级补贴" in t for t in tags),
        "finalPrice": round(final, 2) if final else None,
        "listPrice": round(listp, 2) if listp else None,
        "lowestPrice": round(final, 2) if final else None,
        "coupons": [],
        "couponLabel": "",
        "commissionShare": _f(comm.get("commissionShare")),
        "commission": _f(comm.get("commission")),
        "shopName": str((g.get("shopInfo") or {}).get("shopName") or ""),
        "at": settings.now_iso(),
    }


def _super_title_core(s: str) -> str:
    s = re.sub(r"[（）()【】\[\]&+*,，、/\s]", "", str(s or ""))
    return re.sub(r"京鲜生|精选|甄选|惠选|源头直发|新鲜|正宗|云南|山东", "", s)


def _super_scan_openapi(accounts: list[str], skus: list[str], say) -> dict[str, dict]:
    """通道 2：京东联盟 OpenAPI 超级补贴商品池按标题精确匹配（联盟页 403 时兜底）。"""
    from . import pricewatch
    today = ds.today()
    start = (today - timedelta(days=_SUPER_LOOKBACK_DAYS - 1)).isoformat()
    names: dict[str, str] = {}
    for key in accounts:
        try:
            pw = pricewatch.build(key, start, today.isoformat())
        except Exception:  # noqa: BLE001
            continue
        for r in (pw.get("rows") or []):
            sid = str(r.get("skuId") or "")
            if sid:
                names[sid] = r.get("itemName") or ""
    wanted = set(skus)
    core_map = {sid: _super_title_core(names.get(sid) or "") for sid in skus
                if names.get(sid)}
    items: dict[str, dict] = {}
    total_ch = len(_SUPER_OPENAPI_ELITE_IDS)
    for ci, eid in enumerate(_SUPER_OPENAPI_ELITE_IDS, 1):
        if _SUPER_STOP.is_set():
            break
        page = 1
        while page <= 220 and not _SUPER_STOP.is_set():
            try:
                res = call_openapi(
                    "jd.union.open.goods.jingfen.query",
                    {"goodsReq": {"eliteId": eid, "pageIndex": page, "pageSize": 50}},
                )
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                if page > 1 and ("202" in msg or "最后一页" in msg):
                    break
                say(f"OpenAPI 商品池 {eid} 第 {page} 页失败：{msg[:80]}")
                break
            data = res.get("data") or []
            for g in data:
                nm = str(g.get("skuName") or "")
                if not nm:
                    continue
                c = _super_title_core(nm)
                sid_hit = None
                for sid, mc in core_map.items():
                    if len(mc) >= 10 and (mc in c or c in mc):
                        sid_hit = sid
                        break
                if not sid_hit or sid_hit not in wanted:
                    continue
                rec = _parse_super_jingfen_item(g, sid_hit)
                if not rec:
                    continue
                if rec.get("isChaoBu"):
                    rec["isSuperSubsidy"] = True
                old = items.get(sid_hit)
                if old is None:
                    items[sid_hit] = rec
                else:
                    for t in rec.get("tags") or []:
                        if t not in (old.get("tags") or []):
                            old.setdefault("tags", []).append(t)
                    old["isChaoBu"] = bool(old.get("isChaoBu") or rec.get("isChaoBu"))
                    old["isSuperSubsidy"] = bool(old.get("isSuperSubsidy") or rec.get("isSuperSubsidy"))
            matched_n = sum(1 for r in items.values() if r.get("isChaoBu"))
            say(f"联盟 OpenAPI 商品池 {ci}/{total_ch}（池 {eid} 第 {page} 页）… 已匹配超补爆品 {matched_n} 个")
            if len(data) < 50:
                break
            page += 1
            time.sleep(0.06)
    return items


def _super_scan_union_web(skus: list[str], union_acc: str, say) -> dict[str, dict]:
    """通道 1：联盟推广页「全部商品」按 skuIds 批量查（每批 50 个，按 SKU 精确返回标签）。"""
    from . import browser, profile_lock
    got_lock = False
    pw = ctx = None
    try:
        if not profile_lock.acquire(account=union_acc, timeout=300, name="super-subsidy"):
            raise RuntimeError(profile_lock.busy_reason(union_acc))
        got_lock = True
        acc_lbl = _account_label(union_acc)
        pw, ctx = browser.launch_with_state(headless=True, account=union_acc)
        page = ctx.new_page()
        hits: list[tuple[int, dict | None]] = []

        def on_resp(resp):
            if "unionSearchGoods" in resp.url:
                try:
                    txt = resp.text()
                except Exception:  # noqa: BLE001
                    txt = ""
                try:
                    j = json.loads(txt) if txt else None
                except Exception:  # noqa: BLE001
                    j = None
                hits.append((resp.status, j if isinstance(j, dict) else None))

        page.on("response", on_resp)
        page.goto("https://union.jd.com/proManager/index?pageNo=1",
                  wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4500)
        if _page_is_login_wall(page):
            raise RuntimeError(f"京东联盟登录态已失效，请到 /login 重新登录「{acc_lbl}」")
        # 切到「全部商品」标签（themeId=0），该视图的搜索组件支持 param.skuIds 批量查
        tab = page.locator("label.el-radio-button", has_text="全部商品")
        if not tab.count():
            raise RuntimeError("未找到京东联盟「全部商品」标签")
        try:
            tab.first.click(timeout=5000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(4500)
        if not page.evaluate(_JS_SUPER_FIND_VM):
            page.wait_for_timeout(2500)
        if not page.evaluate(_JS_SUPER_FIND_VM):
            raise RuntimeError("未找到京东联盟商品搜索组件")
        if hits and hits[-1][0] == 403:
            raise RuntimeError("京东联盟搜索被限流(403)")
        items: dict[str, dict] = {}
        wanted = set(skus)
        chunks = [skus[i:i + _SUPER_BATCH_SIZE]
                  for i in range(0, len(skus), _SUPER_BATCH_SIZE)]
        for idx, chunk in enumerate(chunks, 1):
            if _SUPER_STOP.is_set():
                raise RuntimeError("已手动停止")
            if idx > 1:
                time.sleep(random.uniform(3.2, 5.2))
            hits.clear()
            if not page.evaluate(_JS_SUPER_RUN_SEARCH,
                                 {"skus": ",".join(chunk), "pageNo": 1}):
                raise RuntimeError("批量查询调用失败（页面搜索组件未就绪）")
            got = None
            for _ in range(30):
                if hits:
                    got = hits[-1]
                    break
                page.wait_for_timeout(500)
            if not got:
                raise RuntimeError("京东联盟搜索接口未响应")
            st_code, j = got
            if st_code == 403:
                raise RuntimeError("京东联盟搜索被限流(403)")
            if st_code != 200 or not isinstance(j, dict):
                raise RuntimeError(f"京东联盟搜索返回异常（HTTP {st_code}）")
            sp = ((j.get("result") or {}).get("skuPage") or {})
            for it in (sp.get("result") or []):
                rec = _parse_super_item(it)
                if rec and rec["skuId"] in wanted:
                    items[rec["skuId"]] = rec
            page_no = 1
            while sp.get("hasNext") and page_no < 20 and not _SUPER_STOP.is_set():
                page_no += 1
                time.sleep(random.uniform(3.2, 5.2))
                hits.clear()
                page.evaluate(_JS_SUPER_RUN_SEARCH,
                              {"skus": ",".join(chunk), "pageNo": page_no})
                got2 = None
                for _ in range(30):
                    if hits:
                        got2 = hits[-1]
                        break
                    page.wait_for_timeout(500)
                if not got2 or got2[0] != 200 or not isinstance(got2[1], dict):
                    break
                sp = (((got2[1].get("result") or {}).get("skuPage")) or {})
                for it in (sp.get("result") or []):
                    rec = _parse_super_item(it)
                    if rec and rec["skuId"] in wanted:
                        items[rec["skuId"]] = rec
            done_n = min(len(items), len(skus))
            matched_n = sum(1 for r in items.values() if r.get("isChaoBu"))
            with _SUPER_LOCK:
                _SUPER_STATE["done"] = done_n
                _SUPER_STATE["matched"] = matched_n
                _SUPER_STATE["superSubsidy"] = sum(
                    1 for r in items.values() if r.get("isSuperSubsidy"))
            say(f"已查询 {done_n}/{len(skus)} 个 SKU，其中超补爆品 {matched_n} 个…")
        return items
    finally:
        try:
            ctx and ctx.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            pw and pw.stop()
        except Exception:  # noqa: BLE001
            pass
        if got_lock:
            try:
                profile_lock.release(union_acc)
            except Exception:  # noqa: BLE001
                pass


def _super_scan_worker(accounts: list[str], union_acc: str, log=None) -> None:
    def say(msg: str) -> None:
        with _SUPER_LOCK:
            _SUPER_STATE["message"] = msg
        print(f"[超补爆品] {msg}", flush=True)
        if log:
            try:
                log(f"[超补爆品] {msg}")
            except Exception:  # noqa: BLE001
                pass

    try:
        skus = _super_scope_skus(accounts)
        with _SUPER_LOCK:
            _SUPER_STATE["total"] = len(skus)
        if not skus:
            raise RuntimeError("所选账号近 30 天没有有成交的 SKU")
        acc_lbl = _account_label(union_acc)
        scope_lbl = "、".join(_account_label(k) for k in accounts)
        say(f"共 {len(skus)} 个 SKU（范围：{scope_lbl}），用「{acc_lbl}」打开京东联盟批量查询…")
        source = "union_web"
        try:
            items = _super_scan_union_web(skus, union_acc, say)
        except Exception as exc:  # noqa: BLE001
            if _SUPER_STOP.is_set():
                raise RuntimeError("已手动停止")
            say(f"联盟页按 SKU 查询失败（{str(exc)[:90]}），改用联盟 OpenAPI 超级补贴商品池匹配…")
            items = _super_scan_openapi(accounts, skus, say)
            source = "union_jingfen_openapi"
        if not items:
            raise RuntimeError("未匹配到任何商品（联盟页与 OpenAPI 商品池均无结果）")
        rows = list(items.values())
        rows.sort(key=lambda r: (0 if r.get("isChaoBu") else 1,
                                 -(r.get("commission") or 0)))
        matched = sum(1 for r in rows if r.get("isChaoBu"))
        super_cnt = sum(1 for r in rows if r.get("isSuperSubsidy"))
        missing = [s for s in skus if s not in items]
        data = {
            "day": ds.today().isoformat(),
            "updatedAt": settings.now_iso(),
            "account": union_acc,
            "accountLabel": acc_lbl,
            "accounts": list(accounts),
            "accountLabels": [_account_label(k) for k in accounts],
            "total": len(skus),
            "checked": len(rows),
            "matched": matched,
            "superSubsidy": super_cnt,
            "failed": missing[:80] if source == "union_web" else [],
            "failedCount": len(missing) if source == "union_web" else 0,
            "rows": rows,
            "error": None,
            "source": source,
            "note": ("京东联盟超级补贴商品池（OpenAPI）按商品标题与所选账号 SKU 精确匹配"
                     if source != "union_web" else "京东联盟推广页按 SKU 批量查询"),
        }
        _save_super_data(data)
        done_msg = f"扫描完成：{len(skus)} 个 SKU，超补爆品 {matched} 个（其中超级补贴 {super_cnt} 个）"
        if source != "union_web":
            done_msg += " · 来源：联盟 OpenAPI 商品池（标题匹配）"
        with _SUPER_LOCK:
            _SUPER_STATE.update({
                "active": False, "finishedAt": settings.now_iso(),
                "done": len(skus), "matched": matched, "superSubsidy": super_cnt,
                "message": done_msg,
            })
        say(done_msg)
    except Exception as exc:  # noqa: BLE001
        err = str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {exc}"
        with _SUPER_LOCK:
            _SUPER_STATE.update({
                "active": False, "finishedAt": settings.now_iso(),
                "error": err[:300], "message": f"扫描失败：{err[:200]}",
            })
        say(f"扫描失败：{err[:200]}")


def _parse_union_web_item(g: dict) -> dict | None:
    """解析 union.jd.com/proManager/index 的 unionSearchGoods 单条商品数据。"""
    sid = str(g.get("skuId") or "").strip()
    if not sid:
        return None
    ppi = g.get("purchasePriceInfo") or {}
    purchase_p = _f(ppi.get("purchasePrice"))
    threshold_p = _f(ppi.get("thresholdPrice"))
    wl_p = _f(g.get("wlPrice")) or _f(g.get("price"))
    list_price = threshold_p or wl_p or purchase_p
    final_price = purchase_p if (purchase_p and purchase_p > 0) else (wl_p or list_price)
    if not final_price or final_price <= 0:
        return None

    # 优先使用 purchasePriceInfo.unionCouponList（实际计入到手价的券），其次 g.couponList
    coupons = []
    raw_cpns = (ppi.get("unionCouponList") or []) or (g.get("couponList") or [])
    for c in raw_cpns:
        if not isinstance(c, dict):
            continue
        disc = _f(c.get("discountActual") or c.get("discount"))
        quota = _f(c.get("quota"))
        if disc and disc > 0:
            lbl = (f"满{_fmt_num(quota)}减{_fmt_num(disc)}"
                   if (quota and quota > 0) else f"立减{_fmt_num(disc)}")
            coupons.append({
                "quota": quota or 0,
                "discount": disc,
                "label": lbl,
                "isBest": bool(c.get("isBestCoupon")),
            })
    coupons.sort(key=lambda x: (0 if x["isBest"] else 1, -x["discount"]))
    best_coupon = ""
    for c in coupons:
        if not list_price or not c["quota"] or list_price >= c["quota"] - 0.01:
            best_coupon = c["label"]
            break
    if not best_coupon and coupons and list_price and final_price < list_price - 0.01:
        best_coupon = coupons[0]["label"]
    # 如果没有明确券但 purchasePrice < thresholdPrice，标出优惠金额
    benefit = _f(ppi.get("totalBenefit") or ppi.get("couponBenefit"))
    if not best_coupon and benefit and benefit > 0 and list_price and final_price < list_price - 0.01:
        best_coupon = f"券减{_fmt_num(benefit)}"

    now_ms = int(time.time() * 1000)
    sk_start = g.get("seckillStartTime")
    sk_end = g.get("seckillEndTime")
    promo_labels = [str(x) for x in (ppi.get("promotionLabelList") or []) if x]
    sk_on = bool(
        (sk_start and (not sk_end or (isinstance(sk_end, (int, float)) and sk_end >= now_ms)))
        or any("秒杀" in x for x in promo_labels)
    )
    return {
        "skuId": sid,
        "name": str(g.get("skuName") or "")[:200],
        "finalPrice": round(final_price, 2),
        "listPrice": round(list_price, 2) if list_price else round(final_price, 2),
        "lowestPrice": round(final_price, 2),
        "coupons": coupons[:4],
        "couponLabel": best_coupon,
        "seckill": {"on": sk_on, "price": round(final_price, 2) if sk_on else None},
        "commissionShare": _f(g.get("commissionShare") or g.get("wlCommissionShare")),
        "shopName": str((g.get("shopInfo") or {}).get("shopName") or ""),
        "source": "union_web",
        "at": settings.now_iso(),
    }


def watchlist_status() -> dict:
    with _WATCH_LOCK:
        st = dict(_WATCH_STATE)
        st["results"] = dict(_WATCH_STATE.get("results") or {})
        st["queue"] = list(_WATCH_QUEUE) + sorted(_WATCH_FALLBACK_PENDING)
        st["queueLen"] = len(st["queue"])
        st["warm"] = _WATCH_WARM
        # 若尚有商品页兜底未返回，保持 active=True 让前端继续轮询直到出数
        if _WATCH_FALLBACK_PENDING:
            st["active"] = True
    wl = load_watchlist()
    today_rows = load_day().get("rows") or {}
    st["watchlist"] = wl["skus"]
    st["watchCount"] = wl["count"]
    st["account"] = st.get("account") or wl["account"]
    st["accountLabel"] = _account_label(st["account"])
    st["accounts"] = wl.get("accounts") or []
    st["todayMatched"] = sum(1 for s in wl["skus"] if s in today_rows)
    st["todayRows"] = {s: today_rows[s] for s in wl["skus"] if s in today_rows}
    return st


def _watch_say(msg: str, log=None) -> None:
    with _WATCH_LOCK:
        _WATCH_STATE["message"] = msg
    if log:
        try:
            log(f"[观察池查价] {msg}")
        except Exception:  # noqa: BLE001
            pass


def _page_is_login_wall(page) -> bool:
    """准确识别跳转登录页或页内登录弹窗（避免误匹配隐藏的「搜索您的国家和地区」输入框）。"""
    try:
        if "passport.jd.com" in (page.url or ""):
            return True
        return bool(page.evaluate("""() => {
            const pwd = document.querySelector('input[type="password"]');
            if (pwd && pwd.offsetParent !== null) return true;
            const t = (document.body && document.body.innerText || '').slice(0, 600);
            if (t.includes('请使用京东商城账号登录') || (t.includes('密码登录') && t.includes('扫码登录'))) return true;
            return false;
        }"""))
    except Exception:  # noqa: BLE001
        return False


def _find_visible_union_search(page):
    """只匹配京东联盟推广页真正可见的商品搜索框，避开隐藏的手机号区号搜索框。"""
    sels = (
        'input[placeholder*="商品名称"]',
        'input[placeholder*="商品ID"]',
        'input[placeholder*="商品"]',
        'input[placeholder*="SKU"]',
        'input[placeholder*="链接"]',
    )
    for sel in sels:
        loc = page.locator(sel)
        try:
            cnt = min(loc.count(), 5)
            for idx in range(cnt):
                el = loc.nth(idx)
                if el.is_visible():
                    return el
        except Exception:  # noqa: BLE001
            continue
    return None


def _on_watch_fallback_result(sku: str, rec: dict | None, err: str, log=None) -> None:
    """itemprobe（主账号商品页兜底队列）完成单个 SKU 时的回调，同步更新观察池状态。"""
    with _WATCH_LOCK:
        _WATCH_FALLBACK_PENDING.discard(sku)
        if rec:
            _WATCH_STATE["ok"] += 1
            _WATCH_STATE["done"] += 1
            _WATCH_STATE["results"][sku] = {
                "ok": True,
                "finalPrice": rec["finalPrice"],
                "listPrice": rec.get("listPrice"),
                "couponLabel": rec.get("couponLabel") or "",
                "source": rec.get("source") or "item_page",
                "at": rec.get("at") or "",
            }
            cpn = f" · {rec['couponLabel']}" if rec.get("couponLabel") else ""
            msg = f"商品页兜底完成：SKU {sku} ¥{rec['finalPrice']:.2f}{cpn}"
        else:
            _WATCH_STATE["fail"] += 1
            _WATCH_STATE["done"] += 1
            _WATCH_STATE["results"][sku] = {"ok": False, "error": err or "未获取到价格"}
            msg = f"SKU {sku} 商品页兜底失败：{err}"
        still_busy = bool(_WATCH_QUEUE or _WATCH_STATE.get("current") or _WATCH_FALLBACK_PENDING)
        if not still_busy:
            ok_n, fail_n = _WATCH_STATE["ok"], _WATCH_STATE["fail"]
            exp_tip = "（联盟账号登录已过期，已由主账号商品页兜底）" if _WATCH_STATE.get("loginExpired") else ""
            msg = (f"观察池查询完成：成功 {ok_n} 个"
                   + (f"，失败 {fail_n} 个" if fail_n else "") + exp_tip)
            _WATCH_STATE.update({
                "active": False,
                "finishedAt": settings.now_iso(),
            })
        _WATCH_STATE["message"] = msg
    if log:
        try:
            log(f"[观察池查价] {msg}")
        except Exception:  # noqa: BLE001
            pass


def _watch_worker_loop(account: str, log=None) -> None:
    """观察池持久化队列 Worker：单浏览器 + 同一个联盟搜索页连续消费，队列清空后热保活 30s。"""
    global _WATCH_WORKER_ALIVE, _WATCH_WARM
    from . import browser, itemprobe, profile_lock

    got_lock = False
    pw = ctx = page = None
    union_ready = False
    union_blocked = False
    hits: list[tuple[int, str]] = []

    def _on_resp(resp):
        if "unionSearchGoods" in resp.url:
            try:
                hits.append((resp.status, resp.text()))
            except Exception:  # noqa: BLE001
                hits.append((resp.status, ""))

    try:
        acc_lbl = _account_label(account)
        while True:
            with _WATCH_LOCK:
                if not _WATCH_QUEUE:
                    break
            day = ds.today().isoformat()

            # 首次启动或让出后重新打开浏览器并加载一次联盟推广页
            if not got_lock:
                _watch_say(f"等待「{acc_lbl}」浏览器空闲…", log)
                if not profile_lock.acquire(account=account, timeout=30, name="union-watch"):
                    raise RuntimeError(profile_lock.busy_reason(account))
                got_lock = True
                _watch_say(f"正在用「{acc_lbl}」打开京东联盟推广页面（后续队列将复用此页面）…", log)
                pw, ctx = browser.launch_with_state(headless=True, account=account)
                page = ctx.new_page()
                page.on("response", _on_resp)
                union_ready = False
                union_blocked = False
                try:
                    page.goto("https://union.jd.com/proManager/index?pageNo=1",
                              wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(3200)
                    if _page_is_login_wall(page):
                        with _WATCH_LOCK:
                            _WATCH_STATE["loginExpired"] = True
                        _watch_say(f"「{acc_lbl}」联盟登录态已失效，自动切主账号商品页队列兜底…", log)
                        union_blocked = True
                    else:
                        with _WATCH_LOCK:
                            _WATCH_STATE["loginExpired"] = False
                        union_ready = True
                except Exception as exc:  # noqa: BLE001
                    _watch_say(f"打开京东联盟页面超时（{exc}），自动切主账号商品页队列兜底…", log)
                    union_blocked = True

            # 连续消费当前队列（全部在同一个已打开的联盟搜索页完成，不重启浏览器）
            searched_on_union = 0
            while True:
                with _WATCH_LOCK:
                    if not _WATCH_QUEUE:
                        _WATCH_STATE["current"] = ""
                        if not _WATCH_FALLBACK_PENDING:
                            ok_n, fail_n = _WATCH_STATE["ok"], _WATCH_STATE["fail"]
                            exp_tip = "（联盟账号登录已过期，已由主账号商品页兜底）" if _WATCH_STATE.get("loginExpired") else ""
                            _WATCH_STATE.update({
                                "active": False,
                                "finishedAt": settings.now_iso(),
                                "message": (f"观察池查询完成：成功 {ok_n} 个"
                                            + (f"，失败 {fail_n} 个" if fail_n else "") + exp_tip),
                            })
                        _WATCH_WARM = True
                        break
                    sku = _WATCH_QUEUE.popleft()
                    _WATCH_QUEUED_SET.discard(sku)
                    _WATCH_STATE.update({
                        "active": True,
                        "current": sku,
                    })
                    cur_done = _WATCH_STATE["done"]
                    cur_tot = _WATCH_STATE["total"]
                    q_rem = len(_WATCH_QUEUE)

                # 同页面多次搜索之间保留礼貌间隔，防止联盟搜索风控
                if searched_on_union > 0 and union_ready and not union_blocked:
                    time.sleep(random.uniform(2.8, 4.2))

                _watch_say(
                    f"正在查询 {cur_done + 1}/{max(cur_tot, cur_done + 1)}：SKU {sku}"
                    + (f"（队列余 {q_rem} 个）" if q_rem else "") + "…",
                    log,
                )
                rec = None
                err = ""

                # 通道 1：京东联盟推广页（同页面直接填输入框搜索，不重新加载网页）
                if union_ready and not union_blocked:
                    try:
                        if "union.jd.com/proManager" not in (page.url or ""):
                            page.goto("https://union.jd.com/proManager/index?pageNo=1",
                                      wait_until="domcontentloaded", timeout=30000)
                            page.wait_for_timeout(2500)
                        if _page_is_login_wall(page):
                            union_blocked = True
                            with _WATCH_LOCK:
                                _WATCH_STATE["loginExpired"] = True
                            err = "联盟登录态已失效，转主账号商品页兜底"
                        else:
                            inp = _find_visible_union_search(page)
                            if inp is not None:
                                hits.clear()
                                inp.fill("")
                                inp.fill(sku)
                                inp.press("Enter")
                                searched_on_union += 1
                                for _ in range(12):
                                    if hits:
                                        break
                                    page.wait_for_timeout(500)
                                page.wait_for_timeout(350)
                                if hits:
                                    st_code, raw_txt = hits[-1]
                                    if st_code == 403 or "访问频繁" in raw_txt:
                                        union_blocked = True
                                        err = "联盟搜索触发限流(403)，转主账号商品页兜底"
                                        _watch_say(f"SKU {sku} {err}…", log)
                                    elif st_code == 200 and raw_txt:
                                        j = json.loads(raw_txt)
                                        rows = (((j.get("result") or {}).get("skuPage") or {}).get("result") or [])
                                        picked = None
                                        for it in rows:
                                            if str(it.get("skuId") or "") == sku:
                                                picked = it
                                                break
                                        if not picked and len(rows) == 1:
                                            picked = rows[0]
                                        if picked:
                                            rec = _parse_union_web_item(picked)
                                        else:
                                            err = "联盟未搜到该 SKU，转主账号商品页兜底"
                                else:
                                    err = "联盟搜索未响应，转主账号商品页兜底"
                            else:
                                union_blocked = True
                                if _page_is_login_wall(page):
                                    with _WATCH_LOCK:
                                        _WATCH_STATE["loginExpired"] = True
                                    err = "联盟登录态已失效，转主账号商品页兜底"
                                else:
                                    err = "未找到联盟搜索框，转主账号商品页兜底"
                    except Exception as exc:  # noqa: BLE001
                        err = f"联盟搜索异常({type(exc).__name__})，转主账号商品页兜底"

                if rec:
                    save_records({sku: rec}, day=day, source=rec.get("source") or "union_web")
                    with _WATCH_LOCK:
                        _WATCH_STATE["ok"] += 1
                        _WATCH_STATE["done"] += 1
                        _WATCH_STATE["results"][sku] = {
                            "ok": True,
                            "finalPrice": rec["finalPrice"],
                            "listPrice": rec.get("listPrice"),
                            "couponLabel": rec.get("couponLabel") or "",
                            "source": rec.get("source") or "union_web",
                            "at": rec.get("at") or "",
                        }
                        d_now, t_now = _WATCH_STATE["done"], _WATCH_STATE["total"]
                    cpn_txt = f" · {rec['couponLabel']}" if rec.get("couponLabel") else ""
                    _watch_say(f"已查 {d_now}/{t_now}：SKU {sku} ¥{rec['finalPrice']:.2f}{cpn_txt}（联盟页）", log)
                else:
                    # 通道 2：交给已登录 item.jd.com 的主账号 itemprobe 队列（同样复用单浏览器、零冲突）
                    with _WATCH_LOCK:
                        _WATCH_FALLBACK_PENDING.add(sku)
                    _watch_say(f"SKU {sku} {err or '转主账号商品页兜底'}…", log)
                    fb_res = itemprobe.start(
                        [sku],
                        day=day,
                        account=settings.MAIN_ACCOUNT,
                        force=True,
                        log=log,
                        sync_union=True,
                        on_result=lambda s, r, e: _on_watch_fallback_result(s, r, e, log=log),
                    )
                    if not fb_res.get("ok"):
                        _on_watch_fallback_result(sku, None, fb_res.get("error") or err, log=log)

            # 若联盟页本身不可用（登录失效/限流），直接关闭此浏览器释放槽位，避免空占
            if union_blocked or not union_ready:
                break

            # 队列清空且联盟页健康：热保活最多 _WATCH_IDLE_KEEPALIVE 秒
            # 期间再加观察池或点查价 0 秒复用同一个已打开的联盟搜索页；有其它任务要锁则立即让出！
            deadline = time.monotonic() + _WATCH_IDLE_KEEPALIVE
            woke_with_work = False
            while time.monotonic() < deadline:
                if profile_lock.should_yield(account):
                    break
                with _WATCH_LOCK:
                    if _WATCH_QUEUE:
                        woke_with_work = True
                        _WATCH_WARM = False
                        break
                    _WATCH_COND.wait(timeout=0.3)
                    if _WATCH_QUEUE:
                        woke_with_work = True
                        _WATCH_WARM = False
                        break
            if not woke_with_work:
                break
    except Exception as exc:  # noqa: BLE001
        err_msg = f"{type(exc).__name__}: {exc}"[:240]
        with _WATCH_LOCK:
            _WATCH_STATE["error"] = err_msg
            _WATCH_QUEUE.clear()
            _WATCH_QUEUED_SET.clear()
        _watch_say(f"观察池查询失败：{err_msg}", log)
    finally:
        try:
            if ctx is not None:
                ctx.close()
        finally:
            try:
                if pw is not None:
                    pw.stop()
            finally:
                if got_lock:
                    profile_lock.release(account)
                with _WATCH_LOCK:
                    _WATCH_WORKER_ALIVE = False
                    _WATCH_WARM = False
                    _WATCH_STATE["current"] = ""
                    if not _WATCH_QUEUE and not _WATCH_FALLBACK_PENDING:
                        _WATCH_STATE["active"] = False
                        if not _WATCH_STATE.get("finishedAt"):
                            _WATCH_STATE["finishedAt"] = settings.now_iso()
                    # 若释放瞬间恰好又有新 SKU 入队，立刻补起 Worker
                    if _WATCH_QUEUE:
                        _WATCH_WORKER_ALIVE = True
                        _WATCH_STATE["active"] = True
                        threading.Thread(
                            target=_watch_worker_loop,
                            args=(account,),
                            kwargs={"log": log},
                            name="union-watchlist",
                            daemon=True,
                        ).start()


def start_watchlist_sync(skus: list[str] | None = None, account: str | None = None,
                         log=None) -> dict:
    """将观察池 SKU 入队查价（支持队列无缝追加与同页面热会话复用，永不报冲突）。"""
    global _WATCH_WORKER_ALIVE
    wl = load_watchlist()
    target = []
    seen = set()
    for s in (skus if skus is not None else wl["skus"]):
        sid = str(s or "").strip()
        if sid.isdigit() and sid not in seen:
            seen.add(sid)
            target.append(sid)
    if not target:
        return {"ok": False, "error": "观察池里还没有商品，请先把要盯的 SKU 加入观察池"}
    acc = str(account or wl["account"] or _default_union_account()[0]).strip()
    with _WATCH_LOCK:
        was_active = bool(_WATCH_STATE.get("active") or _WATCH_FALLBACK_PENDING)
        reused = bool(_WATCH_WORKER_ALIVE)
        added: list[str] = []
        for s in target:
            if s in _WATCH_QUEUED_SET or s in _WATCH_FALLBACK_PENDING or _WATCH_STATE.get("current") == s:
                continue
            _WATCH_QUEUE.append(s)
            _WATCH_QUEUED_SET.add(s)
            added.append(s)
        if not added and was_active:
            return {
                "ok": True,
                "queued": True,
                "added": 0,
                "total": _WATCH_STATE["total"],
                "queueLen": len(_WATCH_QUEUE) + len(_WATCH_FALLBACK_PENDING),
                "skus": [],
                "account": acc,
                "accountLabel": _account_label(acc),
                "message": "所选商品已在查询队列中",
            }
        if not was_active:
            _WATCH_STATE.update({
                "active": True,
                "total": len(added),
                "done": 0,
                "ok": 0,
                "fail": 0,
                "current": "",
                "account": acc,
                "startedAt": settings.now_iso(),
                "finishedAt": None,
                "error": None,
                "message": (f"复用已打开的联盟页面，立即查询 {len(added)} 个观察池 SKU…"
                            if reused else f"准备查询 {len(added)} 个观察池 SKU…"),
                "results": {},
            })
        else:
            _WATCH_STATE["total"] = int(_WATCH_STATE.get("total") or 0) + len(added)
            _WATCH_STATE["message"] = (
                f"已追加 {len(added)} 个 SKU 入队（当前队列共 "
                f"{len(_WATCH_QUEUE) + len(_WATCH_FALLBACK_PENDING)} 个，同页面连续查询中）…"
            )
        if not _WATCH_WORKER_ALIVE:
            _WATCH_WORKER_ALIVE = True
            th = threading.Thread(
                target=_watch_worker_loop,
                args=(acc,),
                kwargs={"log": log},
                name="union-watchlist",
                daemon=True,
            )
            th.start()
        else:
            _WATCH_COND.notify_all()

    return {
        "ok": True,
        "started": not was_active,
        "queued": was_active,
        "reusedSession": reused,
        "added": len(added),
        "total": _WATCH_STATE["total"],
        "queueLen": len(_WATCH_QUEUE) + len(_WATCH_FALLBACK_PENDING),
        "skus": added,
        "account": acc,
        "accountLabel": _account_label(acc),
    }


# ---------------------------------------------------------------- 油猴被动同步脚本
def render_userscript(origin: str) -> str:
    """生成 Tampermonkey 油猴脚本：日常浏览京东商品页或购物车时，自动静默上报真实含券到手价。"""
    endpoint = origin.rstrip("/") + "/api/price/ingest"
    return f"""// ==UserScript==
// @name         JD-ROI 前台含券到手价自动同步
// @namespace    jd-roi-price-sync
// @version      1.0.0
// @description  浏览京东商品页或购物车时，自动把真实券后到手价（如满16减5后的到手价）同步回 JD-ROI 看板，零风控。
// @match        https://item.jd.com/*.html*
// @match        https://cart.jd.com/*
// @grant        GM_xmlhttpRequest
// @connect      *
// ==/UserScript==

(function() {{
  'use strict';
  const ENDPOINT = {json.dumps(endpoint)};

  function postItems(items, tag) {{
    if (!items || !items.length) return;
    GM_xmlhttpRequest({{
      method: 'POST',
      url: ENDPOINT,
      headers: {{ 'Content-Type': 'application/json' }},
      data: JSON.stringify({{ items }}),
      onload: function(res) {{
        try {{
          const j = JSON.parse(res.responseText || '{{}}');
          if (j.ok) {{
            showToast('已同步 ' + items.length + ' 个真实到手价到看板（' + tag + '）');
          }}
        }} catch (e) {{}}
      }}
    }});
  }}

  function showToast(msg) {{
    const el = document.createElement('div');
    el.textContent = 'JD-ROI · ' + msg;
    el.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:999999;'
      + 'background:#1c1a17;color:#fff;padding:8px 14px;border-radius:8px;'
      + 'font-size:12px;box-shadow:0 6px 20px rgba(0,0,0,.22);opacity:.94';
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }}

  function parseNum(txt) {{
    const m = String(txt || '').match(/(\\d+(?:\\.\\d{{1,2}})?)/);
    return m ? parseFloat(m[1]) : null;
  }}

  // 1) 商品详情页：抓到手价 + 补贴价/原价 + 满减券
  if (location.hostname === 'item.jd.com') {{
    const mSku = location.pathname.match(/\\/(\\d+)\\.html/);
    if (!mSku) return;
    const skuId = mSku[1];
    setTimeout(() => {{
      const scope = document.querySelector('#page-right-information,.page-right-information,#itemInfo,.summary') || document.body;
      const text = (scope.innerText || '').replace(/\\s+/g, ' ');
      const prices = Array.from(text.matchAll(/[¥￥]\\s*(\\d+(?:\\.\\d{{1,2}})?)/g)).map(m => parseFloat(m[1])).filter(n => n > 0 && n < 99999);
      if (!prices.length) return;
      const finalPrice = prices[0];
      const listPrice = (prices[1] && prices[1] >= finalPrice) ? prices[1] : finalPrice;
      const mCpn = text.match(/满\\s*\\d+(?:\\.\\d+)?\\s*减\\s*\\d+(?:\\.\\d+)?/);
      const couponLabel = mCpn ? mCpn[0].replace(/\\s+/g, '') : '';
      const seckill = /京东秒杀|秒杀价|距结束|距离结束/.test(text);
      const name = (document.title || '').replace(/【.*?】/g, '').split('-')[0].trim().slice(0, 120);
      postItems([{{ skuId, name, finalPrice, listPrice, couponLabel, seckill, source: 'browser' }}], '商品页');
    }}, 2200);
  }}

  // 2) 购物车页：一次同步购物车内全部 SKU 的含券到手价
  if (location.hostname === 'cart.jd.com') {{
    setTimeout(() => {{
      const rows = document.querySelectorAll('[sku],[data-sku],[data-skuid],.item-single,.item-item');
      const items = [], seen = new Set();
      rows.forEach(row => {{
        let sku = row.getAttribute('sku') || row.getAttribute('data-sku') || row.getAttribute('data-skuid') || '';
        if (!sku) {{
          const a = row.querySelector('a[href*="item.jd.com/"]');
          const m = a && a.href.match(/item\\.jd\\.com\\/(\\d+)\\.html/);
          if (m) sku = m[1];
        }}
        if (!sku || !/^\\d+$/.test(sku) || seen.has(sku)) return;
        const txt = (row.innerText || '').replace(/\\s+/g, ' ');
        const mHand = txt.match(/(?:到手价|预估到手|券后)[¥￥\\s]*(\\d+(?:\\.\\d{{1,2}})?)/);
        const ps = Array.from(txt.matchAll(/[¥￥]\\s*(\\d+(?:\\.\\d{{1,2}})?)/g)).map(m => parseFloat(m[1])).filter(n => n > 0 && n < 99999);
        const finalPrice = mHand ? parseFloat(mHand[1]) : (ps.length ? Math.min(...ps) : null);
        if (!finalPrice) return;
        const listPrice = ps.length ? Math.max(...ps) : finalPrice;
        const mCpn = txt.match(/满\\s*\\d+(?:\\.\\d+)?\\s*减\\s*\\d+(?:\\.\\d+)?/);
        seen.add(sku);
        items.push({{
          skuId: sku,
          finalPrice,
          listPrice,
          couponLabel: mCpn ? mCpn[0].replace(/\\s+/g, '') : '',
          seckill: /秒杀/.test(txt),
          source: 'cart'
        }});
      }});
      if (items.length) postItems(items, '购物车');
    }}, 3000);
  }}
}})();
"""
