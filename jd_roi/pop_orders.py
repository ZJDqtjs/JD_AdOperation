# -*- coding: utf-8 -*-
"""POP 店订单：按天缓存京东商家后台「订单列表」，供 /pop 页面筛选统计。

数据源
  https://shop.jd.com/jdm/trade/orders/order-list?tabType=allOrders
  页面背后的接口是 sff.jd.com 的 orderListBffService.queryOrderPage，
  请求头带 h5st 签名（由页面 JS 现场生成）。签名无法自己拼，所以这里用
  Playwright 打开真实页面，拦截这次请求并改写「下单时间 / 页码 / 每页条数」，
  让浏览器带着自己的签名发出去。实测改写 body 不会破坏签名校验
  （pageSize > 50 会被接口自己拒掉，说明服务端确实读到了改后的 body）。

落盘
  data/daily/<账号key>/<YYYY-MM-DD>/pop_order.json.gz
    {"rows": [订单...], "dateStart": day, "dateEnd": day,
     "fetchedAt": "...", "totalItem": N}

口径
  · 一天 = 下单时间（orderCreateTime）落在该日 00:00:00 ~ 23:59:59 的全部订单；
  · 「单量」按订单号计（一个订单含多个 SKU 仍是 1 单），件数按 skuTotalNum 累加；
  · 金额取 orderPaymentInfo.shouldPay（实付），未付款/异常时退回 orderSum。
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Callable

from . import browser, dailystore as ds, settings

KIND = "pop_order"
ORDER_PAGE_URL = "https://shop.jd.com/jdm/trade/orders/order-list?tabType=allOrders"
_QUERY_RE = re.compile(r".*orderListBffService\.queryOrderPage.*")
PAGE_SIZE = 50                 # 接口最多 50 条/页（再大直接返回 201）
CONSIGNEE_DELAY_MS = 400       # 逐单拉取收件人/绑定虚拟号基准间隔（毫秒）
CONSIGNEE_JITTER_MS = 100      # ±100ms 随机抖动（实际 300~500ms）
SFF_APP_ID = "COCX0HBWR4BA7RDVDBIQ"
H5ST_APP_ID = "0248a"
SENSITIVE_API = "dsm.order.bff.orderSensitiveInfoBffService.getSensitiveInfo"
BIND_VIRTUAL_API = "dsm.order.bff.orderSensitiveInfoBffService.bindVirtualNumber"
EXPORT_PAGE_URL = "https://trade-tools-jdm.jd.com/export/ExprotList"
EXPORT_APP_ID = "CQLEJWPYPFOVQBC8UFLQ"
EXPORT_DOWNLOAD_URL = "https://export.shop.jd.com/exportCenter/export.action"

_JD_EXPORT_STATUS_MAP = {
    "待出库": 2,
    "已出库": 3,
    "已完成": 4,
    "已取消": 8,
    "锁定": 10,
    "暂停": 11,
}

_CONSIGNEE_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
_JOB: dict = {"running": False, "startedAt": "", "finishedAt": "", "message": "",
              "error": None, "result": None, "log": []}


def _f(v) -> float:
    try:
        if v is None or v == "":
            return 0.0
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _i(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _norm_time(v: str, default: str) -> str:
    """把 16:00 / 16:00:00 统一成 HH:MM:SS；空值或非法值用 default。"""
    s = str(v or "").strip()
    if not s:
        return default
    parts = s.split(":")
    if len(parts) == 2:
        parts.append("00")
    if len(parts) != 3:
        return default
    try:
        h, m, sec = (int(x) for x in parts)
    except ValueError:
        return default
    if not (0 <= h < 24 and 0 <= m < 60 and 0 <= sec < 60):
        return default
    return f"{h:02d}:{m:02d}:{sec:02d}"


def _fmt_ts(ms) -> str:
    """接口给毫秒时间戳，按业务时区（Asia/Shanghai）格式化成字符串。"""
    try:
        ts = float(ms) / 1000.0
        return dt.datetime.fromtimestamp(ts, settings.now().tzinfo).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return ""


def account(key: str | None = None) -> dict | None:
    """取 POP 订单账号：优先显式 key，否则取第一个带 POP订单店 用途的账号。"""
    if key:
        acc = settings.get_account(key)
        return acc if settings.is_order_account(acc) else None
    got = settings.order_accounts()
    return got[0] if got else None


def _accounts(key: str | None = None) -> list:
    if key:
        acc = account(key)
        return [acc] if acc else []
    return settings.order_accounts()


def _is_login_url(url: str) -> bool:
    u = (url or "").lower()
    return "passport." in u or "/login" in u


_SPEC_PREFIX_RE = re.compile(r"^(?:沛沛佳|云南|高原|新鲜|农家|现挖|现采|应季|有机|精选|生态)+")
_WEIGHT_RE = re.compile(r"(?:净重)?(\d+(?:\.\d+)?\s*(?:斤|kg|KG|g|G|克|千克|个|颗|盒|袋|箱|份|包))")
_PAREN_SPEC_RE = re.compile(r"[（(]([^()（）]{1,18})[)）]")


def short_spec(sku_name: str) -> str:
    """把冗长的京东商品标题提炼成发货单常用的精简「规格」，例如：
    '云南新鲜黑紫土豆 ... 5斤' -> '黑紫土豆5斤'
    '云南草莓西红柿铁皮柿子 ... （单果60g+) 4.5斤' -> '草莓番茄4.5斤（60g+)'
    """
    raw = (sku_name or "").strip()
    if not raw:
        return ""
    tokens = [t for t in re.split(r"\s+", raw) if t]
    head = tokens[0] if tokens else raw
    # 去掉前导产地/修饰词
    core = _SPEC_PREFIX_RE.sub("", head) or head
    # 常见口语简称归一化（参考待出库模板习惯）
    if "草莓西红柿" in core or ("草莓" in raw and "番茄" in raw):
        core = "草莓番茄"
    elif "七彩花生" in raw:
        if "新鲜" in raw and "干" not in core:
            core = "新鲜七彩花生"
        elif "干" in raw:
            core = "干七彩花生"
    elif "金耳菌" in core:
        core = "金耳菌"
    elif len(core) > 8:
        core = core[:8]

    # 从后半段提取重量/规格（先剥离括号内容，避免把（50g+）误当总重）
    tail = " ".join(tokens[1:]) if len(tokens) > 1 else raw
    tail_no_paren = _PAREN_SPEC_RE.sub(" ", tail)
    raw_no_paren = _PAREN_SPEC_RE.sub(" ", raw)
    weights = _WEIGHT_RE.findall(tail_no_paren) or _WEIGHT_RE.findall(raw_no_paren)
    weight = weights[-1].replace(" ", "") if weights else ""

    # 提取括号内的单果规格（如 （单果60g+) -> （60g+)）
    paren = ""
    for m in _PAREN_SPEC_RE.findall(tail):
        s = m.strip()
        if any(ch.isdigit() for ch in s):
            s = re.sub(r"^单果", "", s)
            paren = f"（{s}）"
            break

    # 若尾段本身就是「核心名+重量」（如 金耳菌500g / 黑牛肝菌1000g），避免重复拼接
    if weight:
        spec = f"{core}{weight}{paren}"
    else:
        spec = f"{core}{paren}"
    return spec or raw


def format_order_spec(order: dict) -> str:
    """把一个订单下的所有商品格式化为 Excel「规格」列文本。"""
    parts = []
    for it in (order.get("items") or []):
        sp = short_spec(it.get("name") or "") or (it.get("skuId") or "")
        n = _i(it.get("num"))
        if n > 1:
            parts.append(f"{sp} ×{n}")
        elif sp:
            parts.append(sp)
    return "；".join(parts)


def _consignee_path(acc_key: str) -> Path:
    return Path(settings.DATA_DIR) / "daily" / acc_key / "pop_consignee.json"


def load_consignees(acc_key: str) -> dict:
    p = _consignee_path(acc_key)
    with _CONSIGNEE_LOCK:
        if not p.exists():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}


def save_consignees(acc_key: str, updates: dict) -> dict:
    p = _consignee_path(acc_key)
    with _CONSIGNEE_LOCK:
        cur = {}
        if p.exists():
            try:
                cur = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(cur, dict):
                    cur = {}
            except Exception:  # noqa: BLE001
                cur = {}
        cur.update(updates)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
        return cur


def normalize(order: dict) -> dict:
    """把接口订单压缩成页面/统计需要的字段，原始订单不再落盘（体积太大）。"""
    items = []
    for it in (order.get("orderItems") or []):
        items.append({
            "skuId": str(it.get("skuId") or ""),
            "name": it.get("skuName") or "",
            "num": _i(it.get("num")),
            "jdPrice": round(_f(it.get("jdPrice")), 2),
            "supplyPrice": round(_f(it.get("supplyPrice")), 2),
            "img": ("https:" + str(it.get("imgUrl"))) if str(it.get("imgUrl") or "").startswith("//")
                   else (it.get("imgUrl") or ""),
        })
    pay = order.get("orderPaymentInfo") or {}
    status = order.get("orderStatusInfo") or {}
    cons = order.get("orderConsigneeInfo") or {}
    amount = _f(pay.get("shouldPay"))
    if amount <= 0:
        amount = _f(pay.get("orderSum"))
    total_num = _i(order.get("skuTotalNum")) or sum(x["num"] for x in items)
    created = _fmt_ts(order.get("orderCreateTime"))
    return {
        "orderId": str(order.get("orderId") or ""),
        "orderTime": created,
        "day": created[:10],
        "status": status.get("orderStatusName") or "",
        "statusCode": _i(status.get("orderStatus")),
        "amount": round(amount, 2),
        "orderSum": round(_f(pay.get("orderSum")), 2),
        "freight": round(_f(pay.get("freight")), 2),
        "commission": round(_f(pay.get("commission")), 2),
        "items": items,
        "itemCount": len(items),
        "skuTotalNum": total_num,
        "userPin": order.get("userPin") or "",
        "consName": cons.get("consName") or "",
        "consPhone": cons.get("consMobilePhone") or "",
        "consAddress": cons.get("consAddress") or "",
        "skuText": " ".join(x["name"] for x in items if x.get("name")),
        "img": items[0]["img"] if items else "",
        "parentId": str(order.get("parentId") or ""),
    }


class Scraper:
    """在一张已登录的页面上抓取 queryOrderPage 订单。

    为彻底杜绝同秒并发下单（如秒杀/活动整点）时京东服务端 `orderDateDesc` 排序不稳定导致的
    「跨页重复 + 漏单」问题：
    - 当时间窗口内 `totalItem <= PAGE_SIZE(50)` 时，1 页即全量，不存在翻页错位；
    - 当 `totalItem > 50` 时，自动按时间二分切窗递归抓取，直到每个子窗口 <= 50 单；
    - 首次加载捕获页面模板体与 `dsm-*` 签名头后，后续子窗口/后续日期直接页内签名请求，
      既快（约 0.3s/次）又零漏单；若页内请求异常则自动回退到页面 reload 改写模式。
    """

    def __init__(self, page, log: Callable[[str], None] = print):
        self.page = page
        self.log = log
        self._want = {"begin": "", "end": "", "current": 1}
        self._loaded = False
        self._in_fast = False
        self._qop_url = ""
        self._cap_hdrs: dict = {}
        self._tpl_body: dict | None = None
        page.route(_QUERY_RE, self._route)

    def _route(self, route) -> None:
        if self._in_fast:
            route.continue_()
            return
        try:
            req = route.request
            if not self._qop_url:
                self._qop_url = req.url
            if not self._cap_hdrs:
                for hk in ("dsm-eid", "dsm-file-path", "dsm-language", "dsm-platform",
                           "x-referer-page", "x-rp-client", "h5st"):
                    if req.headers.get(hk):
                        self._cap_hdrs[hk] = req.headers[hk]
            body = json.loads(req.post_data or "{}")
            if self._tpl_body is None:
                self._tpl_body = json.loads(req.post_data or "{}")
            data = ((body.get("request") or {}).get("data")) or {}
            data["orderCreateTimeBegin"] = self._want["begin"]
            data["orderCreateTimeEnd"] = self._want["end"]
            data["orderTab"] = "allOrders"
            data["sortMode"] = "orderDateDesc"
            data["current"] = int(self._want["current"])
            data["pageSize"] = PAGE_SIZE
            body.setdefault("request", {})["data"] = data
            route.continue_(post_data=json.dumps(body, ensure_ascii=False))
        except Exception:  # noqa: BLE001  改不动就按原请求发（至少不阻塞页面）
            route.continue_()

    def _query_via_reload(self, begin: str, end: str, current: int) -> dict:
        self._want.update(begin=begin, end=end, current=current)
        try:
            with self.page.expect_response(
                    lambda r: "queryOrderPage" in r.url, timeout=90000) as info:
                if not self._loaded:
                    self.page.goto(ORDER_PAGE_URL, wait_until="domcontentloaded", timeout=90000)
                else:
                    self.page.reload(wait_until="domcontentloaded", timeout=90000)
            self._loaded = True
        except Exception as exc:  # noqa: BLE001
            if _is_login_url(self.page.url):
                raise RuntimeError("登录态已失效，请到 /login 用该账号重新扫码") from exc
            raise RuntimeError(f"订单列表请求失败：{type(exc).__name__}") from exc
        return info.value.json()

    def _query_fast(self, begin: str, end: str, current: int) -> dict | None:
        """利用已加载页面与 ParamsSign 直接在页内发 queryOrderPage，避免反复 reload。"""
        if not (self._loaded and self._qop_url and self._tpl_body and self._cap_hdrs):
            return None
        body = json.loads(json.dumps(self._tpl_body))
        data = ((body.get("request") or {}).get("data")) or {}
        data["orderCreateTimeBegin"] = begin
        data["orderCreateTimeEnd"] = end
        data["orderTab"] = "allOrders"
        data["sortMode"] = "orderDateDesc"
        data["current"] = int(current)
        data["pageSize"] = PAGE_SIZE
        body.setdefault("request", {})["data"] = data
        js = """
        async ({url, bodyObj, hdrs, appId, h5stAppId}) => {
            const h = Object.assign({
                'Content-Type': 'application/json;charset=UTF-8',
                'x-requested-with': 'XMLHttpRequest'
            }, hdrs || {});
            try {
                if (typeof window.ParamsSign === 'function') {
                    const ps = new window.ParamsSign({appId: h5stAppId});
                    const signed = await ps.sign({
                        appid: appId,
                        functionId: 'dsm.order.bff.orderListBffService.queryOrderPage',
                        body: JSON.stringify(bodyObj)
                    });
                    if (signed && signed.h5st) h.h5st = signed.h5st;
                }
            } catch (e) {}
            const r = await fetch(url, {
                method: 'POST',
                credentials: 'include',
                headers: h,
                body: JSON.stringify(bodyObj)
            });
            return await r.json();
        }
        """
        self._in_fast = True
        try:
            payload = self.page.evaluate(js, {
                "url": self._qop_url,
                "bodyObj": body,
                "hdrs": self._cap_hdrs,
                "appId": SFF_APP_ID,
                "h5stAppId": H5ST_APP_ID,
            })
            if isinstance(payload, dict) and payload.get("code") == 200:
                return payload
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._in_fast = False
        return None

    def _query(self, begin: str, end: str, current: int = 1) -> dict:
        if self._loaded:
            fast = self._query_fast(begin, end, current)
            if fast is not None:
                return fast
        payload = self._query_via_reload(begin, end, current)
        code = payload.get("code")
        if code != 200:
            hint = ""
            if _is_login_url(self.page.url):
                hint = "；登录态已失效，请到 /login 用该账号重新扫码"
            raise RuntimeError(f"订单接口返回 {code}: {payload.get('msg')}{hint}")
        return payload

    def _fetch_single_second(self, sec_dt: dt.datetime, seen: dict[str, dict]) -> None:
        """极端情况：同一秒内超过 50 单时，对该 1 秒窗口翻页去重直至收齐。"""
        s = sec_dt.strftime("%Y-%m-%d %H:%M:%S")
        local: dict[str, dict] = {}
        p1 = self._query(s, s, current=1)
        d1 = p1.get("data") or {}
        sec_total = _i(d1.get("totalItem"))
        for o in (d1.get("results") or []):
            oid = str(o.get("orderId") or "")
            if oid:
                local[oid] = o
        pages = (sec_total + PAGE_SIZE - 1) // PAGE_SIZE
        for _ in range(3):
            if len(local) >= sec_total:
                break
            for cur in range(2, min(pages + 2, 201)):
                self.page.wait_for_timeout(150)
                pk = self._query(s, s, current=cur)
                gk = (pk.get("data") or {}).get("results") or []
                for o in gk:
                    oid = str(o.get("orderId") or "")
                    if oid:
                        local[oid] = o
                if len(gk) < PAGE_SIZE or len(local) >= sec_total:
                    break
        seen.update(local)

    def fetch_day(self, day: str) -> tuple[list, int]:
        """按「时间游标切窗」抓取整天全部订单，彻底杜绝同秒并发下的跨页漏单。

        原理：每次只拉 [day 00:00:00, cur_hi] 的第 1 页（50 单，按时间降序）。
        - 若 sub_total <= 50：说明剩余订单 1 页装完，直接结束，零漏单；
        - 若 sub_total > 50：取本页最旧一单的秒级时间戳 t_oldest，把 cur_hi 推进到 t_oldest
          （重新包含边界这一秒，避免该秒内并列订单因服务端随机顺序被挤丢）；
        - 若一整页 50 单都落在同一秒（t_oldest == cur_hi）：单独对该秒翻页去重收齐后推进 1 秒。
        """
        day = ds.norm_day(day)
        d0 = dt.date.fromisoformat(day)
        lo = dt.datetime(d0.year, d0.month, d0.day, 0, 0, 0)
        cur_hi = dt.datetime(d0.year, d0.month, d0.day, 23, 59, 59)
        lo_s = lo.strftime("%Y-%m-%d %H:%M:%S")
        seen: dict[str, dict] = {}
        day_total = 0

        for step in range(200):
            if cur_hi < lo:
                break
            hi_s = cur_hi.strftime("%Y-%m-%d %H:%M:%S")
            payload = self._query(lo_s, hi_s, current=1)
            data = payload.get("data") or {}
            sub_total = _i(data.get("totalItem"))
            if step == 0:
                day_total = sub_total
            got = data.get("results") or []
            for o in got:
                oid = str(o.get("orderId") or "")
                if oid:
                    seen[oid] = o
            if sub_total <= PAGE_SIZE or len(got) < PAGE_SIZE:
                break

            # 找本页最旧订单的秒级时间
            ts_list = [_fmt_ts(o.get("orderCreateTime")) for o in got]
            ts_list = [t for t in ts_list if t]
            if not ts_list:
                break
            oldest_s = min(ts_list)
            try:
                oldest_dt = dt.datetime.strptime(oldest_s, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                break
            if oldest_dt < cur_hi:
                cur_hi = oldest_dt
            else:
                # 这一整页 50 单全在 cur_hi 同一秒内
                self._fetch_single_second(cur_hi, seen)
                cur_hi = cur_hi - dt.timedelta(seconds=1)
            self.page.wait_for_timeout(150)

        rows = list(seen.values())
        if day_total > 0 and len(rows) < day_total:
            self.log(f"  [警告] {day} 去重后拿到 {len(rows)}/{day_total} 单，存在缺失，建议重试")
        return rows, day_total


def _log(msg: str) -> None:
    print(msg, flush=True)
    with _JOB_LOCK:
        _JOB["log"] = (_JOB["log"] + [msg])[-200:]


def status() -> dict:
    with _JOB_LOCK:
        out = dict(_JOB)
        out["log"] = list(_JOB["log"])[-60:]
        return out


def _fetch_days(acc: dict, days: list, log: Callable[[str], None]) -> list:
    """同步抓取若干天并落盘；返回每天的结果摘要。"""
    from . import profile_lock

    key = acc["key"]
    label = acc.get("label") or key
    if not profile_lock.acquire(account=key, timeout=300, name="pop-orders"):
        raise RuntimeError(profile_lock.busy_reason(key))
    pw = ctx = None
    saved = []
    try:
        pw, ctx = browser.launch_persistent(headless=settings.HEADLESS, account=key)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        scraper = Scraper(page, log=log)
        for idx, day in enumerate(days, 1):
            log(f"[{label}] 抓取订单 {day}（{idx}/{len(days)}）…")
            raw, total = scraper.fetch_day(day)
            rows = [normalize(o) for o in raw]
            ds.save_day(key, day, KIND, {
                "rows": rows, "dateStart": day, "dateEnd": day,
                "fetchedAt": settings.now_str(), "totalItem": total,
            })
            saved.append({"day": day, "orders": len(rows), "totalItem": total})
            log(f"[{label}] {day} 订单 {len(rows)} 单 / {sum(r['skuTotalNum'] for r in rows)} 件")
    finally:
        try:
            ctx and ctx.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            pw and pw.stop()
        except Exception:  # noqa: BLE001
            pass
        profile_lock.release(key)
    return saved


def _run(days: list, key: str | None, log: Callable[[str], None] | None) -> None:
    started = settings.now_iso()

    def emit(msg: str) -> None:
        """任务日志给页面轮询看，同时转发给调用方（夜间任务写任务进度）。"""
        _log(msg)
        if log is not None:
            log(msg)

    with _JOB_LOCK:
        _JOB.update({"running": True, "startedAt": started, "finishedAt": "",
                     "message": f"抓取 {len(days)} 天订单", "error": None,
                     "result": None, "log": []})
    try:
        acc = account(key)
        if not acc:
            raise RuntimeError("没有配置 POP 订单店账号：到 /login 在账号「用途」里勾选 POP订单店"
                               "（或 accounts.json 里加 purposes/orders_only）")
        done = _fetch_days(acc, days, emit)
        with _JOB_LOCK:
            _JOB.update({"running": False, "finishedAt": settings.now_iso(),
                         "message": f"完成：{len(done)} 天", "result": done})
        emit(f"[{acc.get('label') or acc['key']}] 订单抓取完成：{len(done)} 天")
    except Exception as exc:  # noqa: BLE001
        with _JOB_LOCK:
            _JOB.update({"running": False, "finishedAt": settings.now_iso(),
                         "message": "失败", "error": f"{type(exc).__name__}: {exc}"})
        emit(f"订单抓取失败：{type(exc).__name__}: {exc}")


def start(days: list, key: str | None = None,
          log: Callable[[str], None] | None = None) -> dict:
    """后台抓取指定日期（同一天重复抓会覆盖）。返回启动结果。"""
    days = sorted({ds.norm_day(d) for d in days if str(d).strip()})
    if not days:
        return {"ok": False, "error": "没有要抓取的日期"}
    with _JOB_LOCK:
        if _JOB["running"]:
            return {"ok": False, "error": "订单抓取正在进行，等它结束再试"}
        # 先占位，避免两个请求在同一瞬间都通过上面的检查
        _JOB.update({"running": True, "startedAt": settings.now_iso(), "finishedAt": "",
                     "message": f"抓取 {len(days)} 天订单", "error": None,
                     "result": None, "log": []})
    threading.Thread(target=_run, args=(days, key, log),
                     name="pop-orders", daemon=True).start()
    return {"ok": True, "days": days}


def recent_days() -> list:
    """夜间自动抓取的范围：本地有缓存就回刷最近 N 天，没有就补一大段。"""
    has_cache = bool(cached_days())
    n = settings.POP_ORDER_REFRESH_DAYS if has_cache else settings.POP_ORDER_BACKFILL_DAYS
    end = ds.today()
    start = end - dt.timedelta(days=max(n, 1) - 1)
    return ds.day_span(start.isoformat(), end.isoformat())


def cached_days(key: str | None = None) -> list:
    """已缓存的日期（按天，跨订单账号合并）。"""
    out: dict = {}
    for acc in _accounts(key):
        for day in ds.days_for(acc["key"], KIND):
            pl = ds.load_day(acc["key"], day, KIND) or {}
            rows = pl.get("rows") or []
            cur = out.get(day) or {"day": day, "orders": 0, "fetchedAt": ""}
            cur["orders"] += len(rows)
            stamp = pl.get("fetchedAt") or ""
            if stamp > cur["fetchedAt"]:
                cur["fetchedAt"] = stamp
            out[day] = cur
    return sorted(out.values(), key=lambda x: x["day"])


def match_query(text: str, q: str) -> bool:
    """多词筛选：「；」任一命中（或），「：」同时命中（且），全角半角都认。
    例：土豆；甘蓝 → 命中任一；土豆：待出库 → 同时命中；土豆；甘蓝：待出库 → (土豆或甘蓝)且待出库。
    """
    q = (q or "").strip()
    if not q:
        return True
    t = (text or "").lower()
    for part in re.split(r"[：:]", q):
        part = part.strip()
        if not part:
            continue
        words = [w.strip().lower() for w in re.split(r"[；;]", part) if w.strip()]
        if not words:
            continue
        if not any(w in t for w in words):
            return False
    return True


def _match_kw(order: dict, kw: str) -> bool:
    if not kw:
        return True
    hay = " ".join([
        order.get("skuText") or "",
        order.get("orderId") or "",
        order.get("status") or "",
        order.get("consName") or "",
        order.get("consPhone") or "",
        order.get("consAddress") or "",
        order.get("userPin") or "",
        order.get("shortSpec") or "",
    ])
    return match_query(hay, kw)


def _sku_set(sku) -> set:
    """把 sku 过滤条件解析成集合：支持单个字符串、逗号分隔字符串（多选）、列表。"""
    if not sku:
        return set()
    if isinstance(sku, str):
        parts = sku.split(",")
    else:
        parts = [str(x) for x in sku]
    return {p.strip() for p in parts if p and p.strip()}


def _status_set(status) -> set:
    """把 status 过滤条件解析成集合：支持单个状态、逗号分隔（多选）、列表。"""
    if not status:
        return set()
    if isinstance(status, str):
        parts = status.split(",")
    else:
        parts = [str(x) for x in status]
    return {p.strip() for p in parts if p and p.strip()}


def _match_sku(order: dict, sku) -> bool:
    wanted = _sku_set(sku)
    if not wanted:
        return True
    for it in (order.get("items") or []):
        sid = str(it.get("skuId") or it.get("name") or "")
        if sid in wanted:
            return True
    return False


_STATUS_ORDER = ["待出库", "锁定", "未付款", "已出库", "已完成", "已取消"]


def summary(start: str, end: str, keyword: str = "", status: str = "",
            key: str | None = None, start_time: str = "", end_time: str = "",
            sku: str = "", include_consignees: bool = True) -> dict:
    """读本地缓存，按区间 + 时刻 + 商品/关键词/状态过滤后汇总（纯本地，不发请求）。
    sku 传单个 skuId，或用逗号拼接多个 skuId 做多选（命中所选 SKU 任一即算）。
    status 同理：单个状态名，或逗号拼接多个状态名（命中任一即算）。"""
    start, end = ds.norm_day(start), ds.norm_day(end)
    days = ds.day_span(start, end)
    accs = _accounts(key)
    kw = (keyword or "").strip().lower()
    if isinstance(status, str):
        status = status.strip()
    else:
        status = ",".join(sorted(_status_set(status)))
    status_set = _status_set(status)
    if isinstance(sku, str):
        sku = sku.strip()
    else:
        sku = ",".join(sorted(_sku_set(sku)))
    # 下单时间 = 起日期 + 起时刻 ~ 止日期 + 止时刻（默认两边 16:00:00 就是跨日 24 小时窗口）
    st = _norm_time(start_time, "00:00:00")
    et = _norm_time(end_time, "23:59:59")
    lo, hi = f"{start} {st}", f"{end} {et}"

    # 预加载已缓存的明文收件人信息
    cons_cache: dict = {}
    if include_consignees:
        for acc in accs:
            cons_cache.update(load_consignees(acc["key"]))

    per_day: dict = {}
    cached: set = set()
    rows: list = []
    seen_orders: set = set()
    statuses: set = set()
    status_stats: dict = {}
    prod_base: dict = {}

    for acc in accs:
        for day in days:
            pl = ds.load_day(acc["key"], day, KIND)
            if pl is None:
                continue
            cached.add(day)
            for raw_o in (pl.get("rows") or []):
                oid = raw_o.get("orderId")
                if oid in seen_orders:
                    continue
                seen_orders.add(oid)
                o = dict(raw_o) if include_consignees else {
                    k: raw_o.get(k) for k in ("orderId", "orderTime", "day", "status",
                                              "amount", "skuTotalNum", "items", "skuText")}
                if not include_consignees:
                    o["skuText"] = " ".join(
                        str(it.get(k) or "") for it in (o.get("items") or [])
                        for k in ("name", "skuId"))
                if not o.get("day"):
                    o["day"] = day
                # 合并已缓存的明文收件人信息
                plain = cons_cache.get(str(oid))
                if plain:
                    if plain.get("name"):
                        o["consName"] = plain["name"]
                    if plain.get("phone"):
                        o["consPhone"] = plain["phone"]
                    if plain.get("address"):
                        o["consAddress"] = plain["address"]
                    o["consPlain"] = True
                else:
                    o.setdefault("consPhone", "")
                    o.setdefault("consAddress", "")
                    o["consPlain"] = False
                o["shortSpec"] = format_order_spec(o)

                created = o.get("orderTime") or ""
                if created < lo or created > hi:
                    continue
                st_name = o.get("status") or "其他"
                if o.get("status"):
                    statuses.add(o["status"])

                # 先按关键词过滤（不限状态/SKU）
                if not _match_kw(o, kw):
                    continue

                # 状态分布统计：跟随时间 + 关键词 + 当前选中 SKU（但不受当前 status 过滤限制，方便切换状态 Tab）
                if _match_sku(o, sku):
                    ss = status_stats.setdefault(st_name, {"status": st_name, "orders": 0, "items": 0, "amount": 0.0})
                    ss["orders"] += 1
                    ss["items"] += _i(o.get("skuTotalNum"))
                    ss["amount"] += _f(o.get("amount"))

                # 再按状态过滤（可多选，命中任一即可）
                if status_set and st_name not in status_set:
                    continue

                # 商品汇总：跟随时间 + 关键词 + 状态（但不受 SKU 选中限制，方便在货物之间点选切换）
                items = o.get("items") or []
                base_amt = sum(_f(it.get("jdPrice")) * _i(it.get("num")) for it in items)
                for it in items:
                    sid = it.get("skuId") or it.get("name") or ""
                    if not sid:
                        continue
                    pe = prod_base.setdefault(sid, {
                        "skuId": it.get("skuId") or "",
                        "name": it.get("name") or "",
                        "shortSpec": short_spec(it.get("name") or "") or (it.get("skuId") or ""),
                        "img": it.get("img") or "",
                        "orders": 0, "items": 0, "amount": 0.0,
                        "statusCounts": {},
                    })
                    pe["orders"] += 1
                    pe["items"] += _i(it.get("num"))
                    pe["statusCounts"][st_name] = pe["statusCounts"].get(st_name, 0) + 1
                    weight = (_f(it.get("jdPrice")) * _i(it.get("num")) / base_amt
                              if base_amt > 0 else (1.0 / len(items) if items else 0))
                    pe["amount"] += _f(o.get("amount")) * weight

                # 最后按选中 SKU 过滤订单明细和每日单量
                if not _match_sku(o, sku):
                    continue

                e = per_day.setdefault(day, {"day": day, "orders": 0, "valid": 0,
                                             "items": 0, "amount": 0.0,
                                             "canceled": 0, "unpaid": 0})
                e["orders"] += 1
                e["items"] += _i(o.get("skuTotalNum"))
                e["amount"] += _f(o.get("amount"))
                if o.get("status") == "已取消":
                    e["canceled"] += 1
                elif o.get("status") == "未付款":
                    e["unpaid"] += 1
                else:
                    e["valid"] += 1
                rows.append(o)

    by_day = []
    for day in days:
        e = per_day.get(day) or {"day": day, "orders": 0, "valid": 0, "items": 0,
                                 "amount": 0.0, "canceled": 0, "unpaid": 0}
        e = dict(e)
        e["amount"] = round(e["amount"], 2)
        e["avg"] = round(e["amount"] / e["orders"], 2) if e["orders"] else None
        e["cached"] = day in cached
        by_day.append(e)

    # 商品按单量降序（主诉求：直观查看每种货物有多少单），同单量按实付降序
    by_prod = sorted(prod_base.values(), key=lambda x: (x["orders"], x["items"], x["amount"]), reverse=True)
    for e in by_prod:
        e["amount"] = round(e["amount"], 2)

    # 状态按业务优先级排序
    def _st_key(item):
        name = item["status"]
        idx = _STATUS_ORDER.index(name) if name in _STATUS_ORDER else 99
        return (idx, -item["orders"], name)

    by_status = sorted(status_stats.values(), key=_st_key)
    for s in by_status:
        s["amount"] = round(s["amount"], 2)

    rows.sort(key=lambda o: (o.get("orderTime") or "", o.get("orderId") or ""), reverse=True)
    tot_orders = len(rows)
    tot_items = sum(_i(o.get("skuTotalNum")) for o in rows)
    tot_amount = round(sum(_f(o.get("amount")) for o in rows), 2)
    plain_count = sum(1 for o in rows if o.get("consPlain"))
    return {
        "ok": True,
        "account": accs[0]["key"] if accs else "",
        "label": accs[0].get("label") if accs else "",
        "accounts": [a["key"] for a in accs],
        "start": start, "end": end, "days": days,
        "startTime": st, "endTime": et,
        "cachedDays": len(cached & set(days)),
        "missingDays": [d for d in days if d not in cached],
        "keyword": keyword or "", "status": status, "sku": sku,
        "rows": rows,
        "byDay": by_day,
        "byProduct": by_prod,
        "byStatus": by_status,
        "statuses": sorted(statuses),
        "totals": {
            "orders": tot_orders,
            "items": tot_items,
            "amount": tot_amount,
            "avg": round(tot_amount / tot_orders, 2) if tot_orders else None,
            "days": len(days),
            "cachedDays": len(cached & set(days)),
            "plainCount": plain_count,
        },
    }


def _has_usable_phone(entry: dict | None) -> bool:
    if not entry:
        return False
    p = str(entry.get("phone") or "").strip()
    return bool(p) and "*" not in p


def _consignee_delay_ms(base_ms: int = CONSIGNEE_DELAY_MS,
                        jitter_ms: int = CONSIGNEE_JITTER_MS) -> int:
    """收件人敏感信息/虚拟号接口请求间隔（默认 400ms ± 100ms 随机抖动，降低固定节奏风控特征）。"""
    lo = max(0, int(base_ms) - max(0, int(jitter_ms)))
    hi = max(lo, int(base_ms) + max(0, int(jitter_ms)))
    return random.randint(lo, hi)


def fetch_consignees(acc: dict, order_ids: list[str],
                     bind_virtual: bool = True,
                     log: Callable[[str], None] = print) -> dict:
    """批量调用商家后台 getSensitiveInfo（以及必要时的 bindVirtualNumber）接口拉取收件人信息并落盘缓存。
    - bind_virtual=True：若订单尚未绑定虚拟号（或缓存里仍是带星号的脱敏号码），自动调用
      bindVirtualNumber 获取可用的 11 位虚拟号及带 4 位分机号 [xxxx] 的姓名/地址。
    - 已缓存可用号码的订单直接复用，不重复消耗额度。
    """
    key = acc["key"]
    label = acc.get("label") or key
    cached = load_consignees(key)
    missing = []
    for raw_oid in order_ids:
        oid = str(raw_oid or "").strip()
        if not oid:
            continue
        cur = cached.get(oid)
        if cur is None:
            missing.append(oid)
        elif bind_virtual and not _has_usable_phone(cur):
            missing.append(oid)
    if not missing:
        return {"ok": True, "fetched": 0, "cached": len(order_ids), "consignees": cached, "warning": ""}

    from . import profile_lock

    if not profile_lock.acquire(account=key, timeout=180, name="pop-consignees"):
        raise RuntimeError(profile_lock.busy_reason(key))

    pw = ctx = None
    fetched: dict = {}
    warning = ""
    try:
        pw, ctx = browser.launch_persistent(headless=settings.HEADLESS, account=key)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        cap_hdrs: dict = {}

        def _on_req(req):
            if "sff.jd.com" in req.url and ("queryOrderTabs" in req.url or "queryOrderPage" in req.url):
                if not cap_hdrs:
                    for hk in ("dsm-eid", "dsm-file-path", "dsm-language", "dsm-platform",
                               "x-referer-page", "x-rp-client", "h5st"):
                        if req.headers.get(hk):
                            cap_hdrs[hk] = req.headers[hk]

        page.on("request", _on_req)
        page.goto(ORDER_PAGE_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(5000)
        if _is_login_url(page.url):
            raise RuntimeError(f"「{label}」登录态已失效，请先到 /login 重新扫码登录")
        if not cap_hdrs:
            page.wait_for_timeout(3000)
        if _is_login_url(page.url):
            raise RuntimeError(f"「{label}」登录态已失效，请先到 /login 重新扫码登录")

        log(f"[{label}] 开始拉取 {len(missing)} 单收件人信息（自动绑定虚拟号={bind_virtual}）…")
        js = """
        async ({orderId, hdrs, appId, h5stAppId, api, data}) => {
            const url = 'https://sff.jd.com/api?v=1.0&appId=' + encodeURIComponent(appId) + '&api=' + encodeURIComponent(api);
            const bodyObj = {
                request: {
                    requestSign: 201,
                    source: '2000',
                    data: data
                },
                accessContext: {source: 'web'}
            };
            const h = Object.assign({
                'Content-Type': 'application/json;charset=UTF-8',
                'x-requested-with': 'XMLHttpRequest'
            }, hdrs || {});
            try {
                if (typeof window.ParamsSign === 'function') {
                    const ps = new window.ParamsSign({appId: h5stAppId});
                    const signed = await ps.sign({
                        appid: appId,
                        functionId: api,
                        body: JSON.stringify(bodyObj)
                    });
                    if (signed && signed.h5st) h.h5st = signed.h5st;
                }
            } catch (e) {}
            const r = await fetch(url, {
                method: 'POST',
                credentials: 'include',
                headers: h,
                body: JSON.stringify(bodyObj)
            });
            return await r.json();
        }
        """
        incomplete_oids: list[str] = []
        hit_limit = False
        for idx, oid in enumerate(missing, 1):
            data: dict = {}
            max_attempts = 3 if bind_virtual else 1
            for attempt in range(max_attempts):
                try:
                    resp = page.evaluate(js, {
                        "orderId": oid,
                        "hdrs": cap_hdrs,
                        "appId": SFF_APP_ID,
                        "h5stAppId": H5ST_APP_ID,
                        "api": SENSITIVE_API,
                        "data": {
                            "sensitiveInfoList": [1, 2],
                            "orderId": int(oid),
                            "hiddenExtensionNumberInNameAndAddress": False,
                        },
                    })
                except Exception as exc:  # noqa: BLE001
                    log(f"[{label}] 订单 {oid} 明文请求异常（第 {attempt + 1}/{max_attempts} 次）：{exc}")
                    if attempt + 1 < max_attempts:
                        page.wait_for_timeout(_consignee_delay_ms(400 * (attempt + 1), CONSIGNEE_JITTER_MS))
                        continue
                    break
                code = resp.get("code")
                if code != 200:
                    msg = resp.get("msg") or ""
                    log(f"[{label}] 订单 {oid} 接口返回 {code}: {msg}")
                    if code in (302, 401, 403) or "登录" in msg:
                        raise RuntimeError(f"「{label}」登录态已失效，请先到 /login 重新扫码登录")
                    if attempt + 1 < max_attempts:
                        page.wait_for_timeout(_consignee_delay_ms(400 * (attempt + 1), CONSIGNEE_JITTER_MS))
                        continue
                    break
                data = resp.get("data") or {}
                if data.get("plainTextLimitFlag") or data.get("upperLimitFlag"):
                    warning = data.get("plainTextLimitTips") or data.get("upperLimitTips") or "已达到京东每日明文查看上限"
                    log(f"[{label}] 触发明文上限：{warning}")
                    hit_limit = True
                    break

                # 若开启虚拟号模式且尚未绑定虚拟号，调用 bindVirtualNumber 绑定获取 11 位虚拟号 + 分机号
                if bind_virtual and not (data.get("virtualNumber") or "").strip():
                    try:
                        bresp = page.evaluate(js, {
                            "orderId": oid,
                            "hdrs": cap_hdrs,
                            "appId": SFF_APP_ID,
                            "h5stAppId": H5ST_APP_ID,
                            "api": BIND_VIRTUAL_API,
                            "data": {
                                "orderId": int(oid),
                                "sensitiveInfoList": [1, 2],
                            },
                        })
                        if bresp.get("code") == 200 and isinstance(bresp.get("data"), dict):
                            bdata = bresp["data"]
                            if bdata.get("plainTextLimitFlag") or bdata.get("upperLimitFlag"):
                                warning = (bdata.get("plainTextLimitTips") or bdata.get("upperLimitTips")
                                           or "已达到京东虚拟号绑定上限")
                                log(f"[{label}] 触发虚拟号上限：{warning}")
                                hit_limit = True
                                break
                            # 合并绑定后的虚拟号和带分机号的姓名/地址
                            for fk in ("virtualNumber", "name", "address", "mobile", "phone", "expiration"):
                                if bdata.get(fk):
                                    data[fk] = bdata[fk]
                        else:
                            log(f"[{label}] 订单 {oid} 绑定虚拟号返回 {bresp.get('code')}: {bresp.get('msg')}")
                    except Exception as exc:  # noqa: BLE001
                        log(f"[{label}] 订单 {oid} 绑定虚拟号异常（第 {attempt + 1}/{max_attempts} 次）：{exc}")

                cur_phone = (
                    (data.get("virtualNumber") or "").strip()
                    or (data.get("mobile") or "").strip()
                    or (data.get("phone") or "").strip()
                    or (data.get("consMobilePhone") or "").strip()
                )
                # 校验：开启虚拟号模式时若仍含 * 或为空，自动等待并重新拉取该单详细数据
                if not bind_virtual or (cur_phone and "*" not in cur_phone):
                    break
                if attempt + 1 < max_attempts:
                    log(f"[{label}] 订单 {oid} 仍为脱敏/空号（{cur_phone or '空'}），第 {attempt + 2}/{max_attempts} 次重试…")
                    page.wait_for_timeout(_consignee_delay_ms(500 * (attempt + 1), CONSIGNEE_JITTER_MS))

            if hit_limit:
                break

            name = (data.get("name") or data.get("consName") or "").strip()
            vnum = (data.get("virtualNumber") or "").strip()
            phone = (vnum or data.get("mobile") or data.get("phone")
                     or data.get("consMobilePhone") or "").strip()
            address = (data.get("address") or data.get("consAddress") or "").strip()
            if name or phone or address:
                fetched[oid] = {
                    "name": name,
                    "phone": phone,
                    "address": address,
                    "isVirtual": bool(vnum),
                    "expiration": data.get("expiration") or "",
                    "fetchedAt": settings.now_str(),
                }
            if bind_virtual and (not phone or "*" in phone):
                incomplete_oids.append(oid)
            if idx < len(missing):
                page.wait_for_timeout(_consignee_delay_ms())

        if incomplete_oids and not warning:
            sample = "、".join(incomplete_oids[:5]) + ("…" if len(incomplete_oids) > 5 else "")
            warning = f"仍有 {len(incomplete_oids)} 单手机号为脱敏/空号（已自动重试 {max_attempts} 次）：{sample}，请重试或到商家后台核对"
            log(f"[{label}] 导出校验警告：{warning}")
    finally:
        try:
            ctx and ctx.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            pw and pw.stop()
        except Exception:  # noqa: BLE001
            pass
        profile_lock.release(key)

    if fetched:
        cached = save_consignees(key, fetched)
    log(f"[{label}] 收件人信息拉取完成：更新 {len(fetched)} 单，累计缓存 {len(cached)} 单")
    return {
        "ok": True,
        "fetched": len(fetched),
        "cached": len(order_ids) - len(missing) + len(fetched),
        "consignees": cached,
        "warning": warning,
    }


def _open_export_page(ctx):
    """打开京东「订单导出」页面并捕获 sff.jd.com 所需的 dsm-* 请求头。"""
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    cap_hdrs: dict = {}

    def _on_req(req):
        if "sff.jd.com" in req.url and "exportCenterService" in req.url and not cap_hdrs:
            for hk in ("dsm-eid", "dsm-file-path", "dsm-language", "dsm-platform",
                       "x-referer-page", "x-rp-client", "h5st"):
                if req.headers.get(hk):
                    cap_hdrs[hk] = req.headers[hk]

    page.on("request", _on_req)
    page.goto(EXPORT_PAGE_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)
    if _is_login_url(page.url):
        raise RuntimeError("登录态已失效，请先到 /login 重新扫码登录")
    if not cap_hdrs:
        page.wait_for_timeout(3000)
    if _is_login_url(page.url):
        raise RuntimeError("登录态已失效，请先到 /login 重新扫码登录")
    return page, cap_hdrs


def _call_export_api(page, cap_hdrs: dict, api: str, payload: dict) -> dict:
    js = """
    async ({api, payload, hdrs, appId}) => {
        const url = 'https://sff.jd.com/api?v=1.0&appId=' + encodeURIComponent(appId) + '&api=' + encodeURIComponent(api);
        const bodyObj = Object.assign({}, payload, {accessContext: {source: 'web'}});
        const h = Object.assign({
            'Content-Type': 'application/json;charset=UTF-8',
            'x-requested-with': 'XMLHttpRequest'
        }, hdrs || {});
        const r = await fetch(url, {
            method: 'POST',
            credentials: 'include',
            headers: h,
            body: JSON.stringify(bodyObj)
        });
        return await r.json();
    }
    """
    return page.evaluate(js, {
        "api": api,
        "payload": payload,
        "hdrs": cap_hdrs,
        "appId": EXPORT_APP_ID,
    })


def create_jd_export_and_send_sms(acc: dict, start_dt: str, end_dt: str,
                                  status_name: str = "",
                                  reuse_latest: bool = False,
                                  log: Callable[[str], None] = print) -> dict:
    """走京东官方「订单导出」创建加密导出任务，等待完成并触发发送短信密码。
    返回 taskId 和接收手机号提示（smsSendTip），供用户输入短信密码后解密。
    """
    from . import profile_lock

    key = acc["key"]
    label = acc.get("label") or key
    if not profile_lock.acquire(account=key, timeout=180, name="pop-export"):
        raise RuntimeError(profile_lock.busy_reason(key))
    pw = ctx = None
    try:
        pw, ctx = browser.launch_persistent(headless=settings.HEADLESS, account=key)
        page, cap_hdrs = _open_export_page(ctx)
        # 查已有任务列表
        before = _call_export_api(
            page, cap_hdrs,
            "dsm.order.export.exportCenterService.queryExportTaskInfo",
            {"exportParam": {"exportTaskType": 0, "page": 1, "pageSize": 10}},
        )
        items_before = ((before.get("data") or {}).get("itemList")) or []
        before_ids = {str(it.get("id")) for it in items_before}

        target_task = None
        if reuse_latest:
            for it in items_before:
                if it.get("taskStatus") == 2 and str((it.get("taskData") or {}).get("sensitiveInfoSign")) != "0":
                    target_task = it
                    break

        if target_task is None:
            # 校验冷却间隔
            cd = _call_export_api(
                page, cap_hdrs,
                "dsm.order.export.exportCenterService.countDown",
                {"exportParam": {"exportTaskType": 0}},
            )
            if cd.get("code") == 200 and cd.get("data"):
                raise RuntimeError(f"京东限制连续两次官方导出间隔至少 {cd.get('data')} 分钟，请稍后再试，或勾选「复用最近一次导出任务」")

            # 结束时间不能超过当前时刻
            now_str = settings.now().strftime("%Y-%m-%d %H:%M:%S")
            eff_end = min(end_dt, now_str)
            st_code = _JD_EXPORT_STATUS_MAP.get((status_name or "").strip(), -1)
            task_param = {
                "startTime": start_dt,
                "endTime": eff_end,
                "exportTaskType": 0,
                "sensitiveInfoSign": "2",  # 2=导出收货人信息（可用号码）
                "orderStatusList": [st_code],
            }
            log(f"[{label}] 创建京东官方导出任务：{start_dt} ~ {eff_end}，状态={status_name or '全部'}…")
            cr = _call_export_api(
                page, cap_hdrs,
                "dsm.order.export.exportCenterService.createdExportTask",
                {"exportParam": {
                    "exportTaskType": 0,
                    "taskDataParam": json.dumps(task_param, ensure_ascii=False),
                }},
            )
            if cr.get("code") != 200:
                raise RuntimeError(f"创建官方导出任务失败：{cr.get('msg') or cr}")

            # 轮询等待任务生成完成（最多 50 秒）
            deadline = time.time() + 50
            while time.time() < deadline:
                page.wait_for_timeout(2500)
                qres = _call_export_api(
                    page, cap_hdrs,
                    "dsm.order.export.exportCenterService.queryExportTaskInfo",
                    {"exportParam": {"exportTaskType": 0, "page": 1, "pageSize": 5}},
                )
                cur_items = ((qres.get("data") or {}).get("itemList")) or []
                cand = None
                for it in cur_items:
                    if str(it.get("id")) not in before_ids:
                        cand = it
                        break
                if cand is None and cur_items:
                    cand = cur_items[0]
                if cand:
                    st = cand.get("taskStatus")
                    if st == 2:  # 成功
                        target_task = cand
                        break
                    if st == 3:  # 失败
                        raise RuntimeError("京东官方导出任务执行失败，请检查筛选区间后重试")
            if target_task is None:
                raise RuntimeError("官方导出任务生成超时，请稍后勾选「复用最近一次导出任务」重试")

        task_id = str(target_task.get("id") or "")
        sms_tip = target_task.get("smsSendTip") or ""
        log(f"[{label}] 导出任务 {task_id} 已就绪，正在触发发送短信密码…")
        sms_res = _call_export_api(
            page, cap_hdrs,
            "dsm.order.export.exportCenterService.exportTaskPwdSend",
            {"exportParam": {"exportTaskType": int(target_task.get("taskType") or 0), "taskId": task_id}},
        )
        if sms_res.get("code") != 200:
            raise RuntimeError(f"发送短信密码失败：{sms_res.get('msg') or sms_res}")

        return {
            "ok": True,
            "taskId": task_id,
            "smsSendTip": sms_tip,
            "smsMessage": str(sms_res.get("data") or sms_res.get("msg") or "短信密码已发送"),
        }
    finally:
        try:
            ctx and ctx.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            pw and pw.stop()
        except Exception:  # noqa: BLE001
            pass
        profile_lock.release(key)


def _decrypt_office_bytes(file_bytes: bytes, password: str) -> bytes:
    """若文件是 Office 加密的 OLE2 容器（magic=D0CF11E0），用密码解密返回明文 xlsx 字节流。"""
    if not file_bytes.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return file_bytes
    import msoffcrypto

    enc = io.BytesIO(file_bytes)
    dec = io.BytesIO()
    of = msoffcrypto.OfficeFile(enc)
    try:
        of.load_key(password=password)
        of.decrypt(dec)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("短信密码不正确或文件解密失败，请核对短信中的密码后重试") from exc
    return dec.getvalue()


def _parse_jd_export_table(file_bytes: bytes, filename: str, password: str = "") -> dict:
    """从京东导出的 CSV 或 XLSX（支持 Office 加密 xlsx）字节流中解析 {orderId: {name, phone, address}}。"""
    import csv
    import openpyxl

    rows_iter: list[list[str]] = []
    fn = (filename or "").lower()
    if password and file_bytes.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        file_bytes = _decrypt_office_bytes(file_bytes, password)
        if not (fn.endswith(".xlsx") or fn.endswith(".xlsm")):
            fn = "decrypted.xlsx"

    if fn.endswith(".xlsx") or fn.endswith(".xlsm") or file_bytes.startswith(b"PK\x03\x04"):
        # 注意：京东导出的 xlsx 缺少完整 <dimension> 标签，不能用 read_only=True，否则只能读到第 1 列
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        ws = wb.active
        for r in ws.iter_rows(values_only=True):
            rows_iter.append(["" if v is None else str(v).strip() for v in r])
    else:
        text = None
        for enc in ("utf-8-sig", "gb18030", "gbk", "utf-8"):
            try:
                text = file_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = file_bytes.decode("utf-8", errors="ignore")
        for r in csv.reader(io.StringIO(text)):
            rows_iter.append([str(v).strip().lstrip("='\t\"") for v in r])

    if not rows_iter:
        return {}

    header = rows_iter[0]

    def _find_col(keywords: tuple[str, ...]) -> int:
        for i, h in enumerate(header):
            for kw in keywords:
                if kw in h:
                    return i
        return -1

    idx_oid = _find_col(("订单号", "订单编号"))
    idx_name = _find_col(("客户姓名", "收货人姓名", "收件人姓名", "收货人"))
    idx_phone = _find_col(("联系电话", "收货人手机", "收件人手机", "手机", "电话"))
    idx_addr = _find_col(("客户地址", "收货地址", "收件人地址", "详细地址", "地址"))

    if idx_oid < 0:
        return {}

    out: dict = {}
    now_s = settings.now_str()
    for r in rows_iter[1:]:
        if idx_oid >= len(r):
            continue
        oid = re.sub(r"[^0-9]", "", r[idx_oid])
        if not oid:
            continue
        name = r[idx_name].strip() if 0 <= idx_name < len(r) else ""
        phone = r[idx_phone].strip() if 0 <= idx_phone < len(r) else ""
        addr = r[idx_addr].strip() if 0 <= idx_addr < len(r) else ""
        if name or phone or addr:
            out[oid] = {
                "name": name,
                "phone": phone,
                "address": addr,
                "isVirtual": False,
                "source": "jd_export",
                "fetchedAt": now_s,
            }
    return out


def download_and_decrypt_jd_export(acc: dict, task_id: str, password: str,
                                   log: Callable[[str], None] = print) -> dict:
    """下载京东加密导出压缩包，用用户提供的短信密码解压并解析收件人信息落盘缓存。"""
    import zipfile

    key = acc["key"]
    label = acc.get("label") or key
    pwd = (password or "").strip()
    if not task_id or not pwd:
        raise RuntimeError("缺少导出任务 ID 或短信密码")

    from . import profile_lock

    if not profile_lock.acquire(account=key, timeout=180, name="pop-export-dl"):
        raise RuntimeError(profile_lock.busy_reason(key))
    pw = ctx = None
    try:
        pw, ctx = browser.launch_persistent(headless=settings.HEADLESS, account=key)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(EXPORT_PAGE_URL, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2000)
        if _is_login_url(page.url):
            raise RuntimeError(f"「{label}」登录态已失效，请先到 /login 重新扫码登录")

        dl_url = f"{EXPORT_DOWNLOAD_URL}?taskId={task_id}"
        log(f"[{label}] 下载官方导出加密包 taskId={task_id}…")
        resp = ctx.request.get(dl_url, timeout=60000)
        if resp.status != 200:
            raise RuntimeError(f"下载加密包失败（HTTP {resp.status}）")
        raw = resp.body()
        if not raw or len(raw) < 64:
            raise RuntimeError("下载的导出文件为空，请确认任务已完成且未过期")
    finally:
        try:
            ctx and ctx.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            pw and pw.stop()
        except Exception:  # noqa: BLE001
            pass
        profile_lock.release(key)

    parsed: dict = {}
    if zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                try:
                    # 外层 zip 可能是未加密的（内层 xlsx 加密），也可能是 zip 本身加密
                    data = zf.read(info, pwd=pwd.encode("utf-8") if (info.flag_bits & 0x1) else None)
                except RuntimeError as exc:
                    msg = str(exc)
                    if "Bad password" in msg or "password" in msg.lower():
                        raise RuntimeError("短信密码不正确，请核对短信中的解压密码后重试") from exc
                    raise RuntimeError(f"解压导出文件失败：{msg}") from exc
                parsed.update(_parse_jd_export_table(data, info.filename, password=pwd))
    else:
        parsed = _parse_jd_export_table(raw, "export.xlsx", password=pwd)

    if not parsed:
        raise RuntimeError("解压成功但未解析到订单收件人信息，请确认所选时间范围有订单")

    cached = save_consignees(key, parsed)
    log(f"[{label}] 官方导出解压成功：解析并缓存 {len(parsed)} 单收件人信息")
    return {"ok": True, "parsed": len(parsed), "consignees": cached}


def build_export_xlsx(rows: list[dict], consignee_map: dict | None = None) -> bytes:
    """按参考模板「待出库11.28.xlsx」版式生成 Excel（.xlsx）字节流。
    列序：线上订单号 | 收件人姓名 | 收件人手机 | 收件人地址 | 规格
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"

    headers = ["线上订单号", "收件人姓名", "收件人手机", "收件人地址", "规格"]
    col_widths = {"A": 22, "B": 18, "C": 20, "D": 62, "E": 26}
    for col, w in col_widths.items():
        ws.column_dimensions[col].width = w

    thin = Side(style="thin", color="FFD9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_font = Font(name="宋体", size=11, bold=True, color="FF262626")
    hdr_fill = PatternFill(fill_type="solid", fgColor="FFF5F2EB")
    body_font = Font(name="宋体", size=11, color="FF262626")
    align_left = Alignment(horizontal="left", vertical="center", wrap_text=True)
    align_center = Alignment(horizontal="center", vertical="center")

    ws.append(headers)
    ws.row_dimensions[1].height = 24
    for col_idx in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col_idx)
        c.font = hdr_font
        c.fill = hdr_fill
        c.border = border
        c.alignment = align_center if col_idx in (1, 2, 3) else align_left

    cmap = consignee_map or {}
    for row_idx, o in enumerate(rows, start=2):
        oid = str(o.get("orderId") or "")
        plain = cmap.get(oid) or {}
        name = plain.get("name") or o.get("consName") or ""
        phone = plain.get("phone") or o.get("consPhone") or ""
        addr = plain.get("address") or o.get("consAddress") or ""
        spec = o.get("shortSpec") or format_order_spec(o)

        vals = [oid, name, phone, addr, spec]
        ws.append(vals)
        ws.row_dimensions[row_idx].height = 22
        for col_idx in range(1, len(vals) + 1):
            c = ws.cell(row=row_idx, column=col_idx)
            c.font = body_font
            c.border = border
            c.alignment = align_center if col_idx in (1, 3) else align_left
            if col_idx in (1, 3):
                # 文本格式，避免 16 位订单号 / 11 位手机号在 Excel 里变成科学计数法
                c.number_format = "@"

    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
