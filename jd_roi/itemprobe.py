# -*- coding: utf-8 -*-
"""SKU 商品页探寻：降价商品的真实原因（活动标识 + 前台展示价）。

为什么需要这层
--------------
「今日实时」的前台价来自商智成交均价（成交金额 ÷ 成交件数），它能看出「降了」，
但看不出「为什么降」。同一个降价，可能是京东秒杀、百亿补贴、便宜包邮、满减券，
也可能只是商家直接改价——这直接决定广告要不要跟、跟多少。

做法
----
用现有登录态 Profile 打开 ``https://item.jd.com/<sku>.html``，等页面把价格 /
活动渲染出来后，把**页面展示价**和**秒杀标识**带回来（其它活动标识不展示），
按天落到 ``<DATA_DIR>/price/probe_<日期>.json``。价格页「今日实时」一旦取到
商品页价，就用它显示今日前台价，不再显示商智成交均价，并只展示秒杀图标。

只读前台公开页面；每个 SKU 打开一次，结果当天复用（15 分钟内不重复抓），
回看历史也不重复请求。
"""
from __future__ import annotations

import json
import random
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

from . import dailystore as ds, settings

PROBE_SUBDIR = "price"
# 单次入队上限：避免误选上百个 SKU 把浏览器占太久
PROBE_MAX = 40
# 同一 SKU 在这个时间内重复请求直接复用上次结果（手动「重新探寻」可绕过）
PROBE_FRESH_SECONDS = 15 * 60
# 队列清空后浏览器热保活时长（秒）：期间再点探寻 0 秒复用同浏览器，有其它任务争抢锁则立即让出
IDLE_KEEPALIVE = 30.0

_FILE_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()
_RUN_COND = threading.Condition(_RUN_LOCK)
_QUEUE: deque = deque()
_QUEUED_SKUS: set = set()
_WORKER_ALIVE = False
_WARM = False
_RUN: dict = {"active": False, "total": 0, "done": 0, "ok": 0, "fail": 0,
              "current": "", "day": "", "message": "", "queue": [], "queueLen": 0,
              "warm": False, "startedAt": None, "finishedAt": None, "error": None}


# ---------------------------------------------------------------- 页面提取
# 京东 2026 版商品页是 React 壳，价格/活动都由接口回来后再渲染，静态 HTML 里没有。
# 这里在真实渲染后的 DOM 上取三样东西：
#   1. 主价格（多个已知选择器，最后兜底取摘要区第一个 ¥ 数字）
#   2. 右侧商品信息区的文本（活动横幅、促销说明都在这里）
#   3. 促销小标签的短文本（秒杀、百补、券、PLUS 等往往是小标签）
_JS_EXTRACT = r"""
() => {
  const norm = s => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  const txt = el => el ? norm(el.innerText || el.textContent || '') : '';
  const one = sels => {
    for (const s of sels) {
      let el = null;
      try { el = document.querySelector(s); } catch (e) { el = null; }
      const t = txt(el);
      if (t) return {sel: s, text: t};
    }
    return {sel: '', text: ''};
  };
  const priceSel = one([
    '.product-price--main', '.product-price-panel', '.price', '.p-price .price',
    '.summary-price .price', '.price-now', '[class*="price-now"]',
    '[class*="priceValue"]', '#jd-price', '.product-price', '#price'
  ]);
  const nameSel = one(['.sku-name', '.sku-title', '.product-name', '.product-title', 'h1']);
  // 京东 2026 商品页的商品信息在右侧 #page-right-information；老版/兜底再退回常见容器
  const scopeEl = document.querySelector('#page-right-information')
    || document.querySelector('.page-right-information')
    || document.querySelector('.page-right-wrap')
    || document.querySelector('#itemInfo')
    || document.querySelector('.itemInfo-wrap')
    || document.querySelector('.summary')
    || document.querySelector('.product-right')
    || document.querySelector('.product-intro')
    || document.body;
  const scopeText = norm(scopeEl.innerText).slice(0, 6000);

  const labels = [], seen = {};
  let nodes = [];
  try {
    nodes = scopeEl.querySelectorAll(
      '[class*="activity"],[class*="tag"],[class*="label"],[class*="badge"],' +
      '[class*="promo"],[class*="coupon"],[class*="discount"]');
  } catch (e) { nodes = []; }
  for (const el of nodes) {
    const t = txt(el);
    if (!t || t.length > 24 || seen[t]) continue;
    seen[t] = 1;
    labels.push(t);
    if (labels.length >= 40) break;
  }
  // 活动往往只放在图片 alt / title / aria-label 里（例如「百亿补贴」角标）
  const KW = /秒杀|补贴|包邮|满\s*\d*\s*减|券|PLUS|plus|新人|企业|限时|折/;
  try {
    for (const el of scopeEl.querySelectorAll('img[alt],[title],[aria-label]')) {
      const t = norm(el.getAttribute('alt') || el.getAttribute('title')
                     || el.getAttribute('aria-label'));
      if (!t || t.length > 24 || seen[t] || !KW.test(t)) continue;
      seen[t] = 1;
      labels.push(t);
      if (labels.length >= 60) break;
    }
  } catch (e) {}
  return {
    url: location.href,
    title: document.title,
    name: nameSel.text,
    priceText: priceSel.text,
    priceSel: priceSel.sel,
    scopeText: scopeText,
    labels: labels
  };
}
"""


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _parse_price(text: str):
    """从元素文本里取第一个价格：'¥15.8 秒杀 满200减20' → 15.8。"""
    text = text or ""
    for pat in (r"[¥￥]\s*([0-9][0-9,]*(?:\.[0-9]+)?)",
                r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*元"):
        m = re.search(pat, text)
        if m:
            return _f(m.group(1).replace(",", ""))
    m = re.fullmatch(r"\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*", text)
    return _f(m.group(1).replace(",", "")) if m else None


# 只保留「秒杀」图标：页面上的百补 / 包邮 / 券等其它活动不展示
def _badges(hay: str) -> list:
    if "京东秒杀" in hay:
        return [{"key": "seckill", "label": "秒杀", "text": "京东秒杀"}]
    if "秒杀" in hay:
        return [{"key": "seckill", "label": "秒杀", "text": "秒杀"}]
    return []


def _seckill_from_biz(texts: list) -> dict:
    """从 pc_detailpage_wareBusiness 响应里取秒杀标记与价格。

    关键：京东的 ``miaoshaInfo.miaosha`` 在「秒杀预告」阶段同样为 true，必须区分：
      * 预告（title=秒杀预告 / msTrailer=距离开始还剩 / state=1 / startTime 在未来）
        → ``on=False, upcoming=True, phase='preview'``，此时 miaoshaRemainTime 是**距开始**秒数；
      * 进行中（title=京东秒杀 / msTrailer=距离结束 / state=2 / curOr=true）
        → ``on=True, phase='live'``，此时 miaoshaRemainTime 是**距结束**秒数。
    """
    info: dict = {"on": False}
    for raw in texts or []:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        ms = data.get("miaoshaInfo") or {}
        if ms.get("miaosha"):
            now_ms = time.time() * 1000.0
            trailer = str(ms.get("msTrailer") or "")
            title = str(ms.get("title") or "")
            start_ms = _f(ms.get("startTime"))
            preview = ("开始" in trailer) or ("预告" in title) \
                or bool(start_ms and start_ms > now_ms + 1000)
            info.update({
                "on": not preview,
                "upcoming": preview,
                "phase": "preview" if preview else "live",
                "price": _f(ms.get("promoPrice")),
                "originPrice": _f(ms.get("originPrice")),
                "startTime": ms.get("startTime"),
                "endTime": ms.get("endTime"),
                "remainSeconds": ms.get("miaoshaRemainTime"),
                "title": title,
                "state": ms.get("state"),
            })
        gather = data.get("warePriceGatherVO") or {}
        for p in gather.get("priceItemList") or []:
            pt = p.get("priceType")
            if pt == "finalPrice":
                info["finalPrice"] = _f(p.get("price"))
            elif pt == "seckillPrice":
                info["seckillPrice"] = _f(p.get("price"))
            elif pt == "jdPrice":
                info["jdPrice"] = _f(p.get("price"))
        if info.get("on") or info.get("upcoming"):
            break
    return info


def _at_ts(at_iso: str):
    """把探寻记录里的本地时间字符串转成 epoch 秒。"""
    try:
        dt0 = datetime.fromisoformat(str(at_iso or ""))
    except (TypeError, ValueError):
        return None
    if dt0.tzinfo is None:
        try:
            dt0 = dt0.replace(tzinfo=settings.now().tzinfo)
        except Exception:  # noqa: BLE001
            pass
    return dt0.timestamp()


def normalize_seckill(sk, at_iso: str = "", live_now: bool = False) -> dict:
    """统一秒杀阶段：live（进行中）/ preview（预告，未开始）/ ended（已结束）。

    兼容历史落盘记录（旧版把「秒杀预告」也记成 on=True）：
    用「探寻时刻 + 倒计时秒数」与 endTime 对比推断——
      探寻时刻 + remain ≈ endTime  → 倒计时的是「距结束」→ 进行中；
      否则 → 倒计时的是「距开始」→ 预告，开始时间 = 探寻时刻 + remain（按整分取整）。
    当 ``live_now=True``（读取当日实时状态）时，进一步按当前时刻动态推算剩余秒数与开场/结束切换。
    """
    sk = dict(sk or {})
    ph = sk.get("phase")
    if ph not in ("live", "preview", "ended"):
        if not sk.get("on") and not sk.get("upcoming"):
            return sk
        end_ms, remain = _f(sk.get("endTime")), _f(sk.get("remainSeconds"))
        at_ts = _at_ts(at_iso)
        if end_ms and remain is not None and at_ts is not None:
            if abs(at_ts + remain - end_ms / 1000.0) <= 3600:
                ph = "live"
            else:
                ph = "preview"
                if not sk.get("startTime"):
                    # 整分对齐，避免 02:22 + remain 落到 23:59:59 差 1 秒跨日误差
                    sk["startTime"] = int(round((at_ts + remain) / 60.0) * 60 * 1000)
        else:
            ph = "live" if sk.get("on") else "preview"
    sk.setdefault("atPhase", ph)

    if live_now and ph in ("live", "preview"):
        now_ms = time.time() * 1000.0
        start_ms = _f(sk.get("startTime"))
        end_ms = _f(sk.get("endTime"))
        if end_ms and now_ms >= end_ms:
            ph = "ended"
            sk["remainSeconds"] = 0
        elif start_ms and now_ms < start_ms:
            ph = "preview"
            sk["remainSeconds"] = max(0, int((start_ms - now_ms) / 1000.0))
        elif ph == "live" or (start_ms and start_ms <= now_ms):
            ph = "live"
            if end_ms:
                sk["remainSeconds"] = max(0, int((end_ms - now_ms) / 1000.0))
            else:
                at_ts = _at_ts(at_iso)
                rem0 = _f(sk.get("remainSeconds"))
                if at_ts is not None and rem0 is not None:
                    sk["remainSeconds"] = max(0, int(at_ts + rem0 - now_ms / 1000.0))

    sk["phase"] = ph
    sk["on"] = (ph == "live")
    sk["upcoming"] = (ph == "preview")
    return sk


def seckill_start_day(sk: dict | None) -> str:
    """从秒杀 startTime（毫秒时间戳）提取本地开场日期 YYYY-MM-DD。"""
    if not isinstance(sk, dict):
        return ""
    st = _f(sk.get("startTime"))
    if not st or st <= 0:
        return ""
    try:
        tz = settings.now().tzinfo
        dt = datetime.fromtimestamp((st / 1000.0) + 30.0, tz=tz)
        return dt.date().isoformat()
    except Exception:  # noqa: BLE001
        return ""


def seckill_start_str(sk: dict | None) -> str:
    """从秒杀 startTime 提取本地开场时间 MM-DD HH:MM（整分对齐）。"""
    if not isinstance(sk, dict):
        return ""
    st = _f(sk.get("startTime"))
    if not st or st <= 0:
        return ""
    try:
        tz = settings.now().tzinfo
        ts_round = round((st / 1000.0) / 60.0) * 60.0
        dt = datetime.fromtimestamp(ts_round, tz=tz)
        return dt.strftime("%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return ""


def normalize_rec(rec: dict, live_now: bool = False) -> dict:
    """修正一条探寻记录里被误判的秒杀（预告/已结束不再算秒杀中，也不再带秒杀角标）。"""
    if not isinstance(rec, dict):
        return rec
    sk = normalize_seckill(rec.get("seckill"), rec.get("at") or "", live_now=live_now)
    if sk:
        rec["seckill"] = sk
    if not sk.get("on") and (sk.get("upcoming") or sk.get("phase") == "ended"):
        rec["badges"] = [b for b in (rec.get("badges") or [])
                         if not (isinstance(b, dict) and b.get("key") == "seckill")]
        if sk.get("upcoming") and rec.get("reason") in ("秒杀", "", None):
            rec["reason"] = "秒杀预告"
    return rec


def _probe_one(page, sku: str) -> dict:
    """打开一个商品页，取展示价 + 活动标识。失败也返回一条带 error 的记录。"""
    sku = str(sku).strip()
    url = f"https://item.jd.com/{sku}.html"
    rec = {"skuId": sku, "at": settings.now_iso(), "url": url, "finalUrl": "",
           "title": "", "name": "", "price": None, "priceText": "",
           "badges": [], "labels": [], "reason": "", "error": "",
           "seckill": {"on": False}}
    # 价格/活动在 pc_detailpage_wareBusiness 里，其中 miaoshaInfo 才是秒杀权威标记：
    # 2026 版商品页的「京东秒杀」是个 logo 图片，innerText 里根本没有「秒杀」两个字，
    # 只靠页面文案会把秒杀误判成「包邮/满减/限时」（实测 100087667252 天麻）。
    biz: list = []

    def _on_resp(resp):
        if "pc_detailpage_wareBusiness" in resp.url:
            try:
                biz.append(resp.text())
            except Exception:  # noqa: BLE001
                pass

    page.on("response", _on_resp)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        # 价格是接口回来后才渲染的：等页面顶部出现 ¥ 数字（不依赖某个 class），
        # 再留一点时间给活动标签渲染
        try:
            page.wait_for_function(
                "() => /[¥￥]\\s*\\d/.test(((document.body && document.body.innerText) "
                "|| '').slice(0, 4000))", timeout=7000)
        except Exception:  # noqa: BLE001  等不到也继续，后面兜底取文本
            pass
        page.wait_for_timeout(1800)
        raw = page.evaluate(_JS_EXTRACT) or {}
    except Exception as exc:  # noqa: BLE001
        rec["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return rec
    finally:
        try:
            page.remove_listener("response", _on_resp)
        except Exception:  # noqa: BLE001
            pass

    rec["finalUrl"] = raw.get("url") or page.url
    rec["title"] = (raw.get("title") or "").strip()
    rec["name"] = (raw.get("name") or "").strip()[:200]
    rec["labels"] = (raw.get("labels") or [])[:60]
    scope = raw.get("scopeText") or ""
    hay = " ".join([raw.get("priceText") or "", scope, " ".join(rec["labels"])])

    # 秒杀：以接口的 miaoshaInfo 为准；接口没回来时用「距离结束」倒计时兜底
    ms = _seckill_from_biz(biz)
    if (not ms.get("on") and not ms.get("upcoming")
            and any("距离结束" in x or "距结束" in x for x in rec["labels"])):
        ms = {"on": True, "phase": "live"}
    rec["seckill"] = ms
    if ms.get("on"):
        rec["badges"] = [{"key": "seckill", "label": "秒杀", "text": "京东秒杀"}]
        rec["reason"] = "秒杀"
    elif ms.get("upcoming"):
        # 秒杀预告（还没开始）：不打秒杀角标，只记录开始时间供预测校准
        rec["badges"] = []
        rec["reason"] = "秒杀预告"
    else:
        rec["badges"] = _badges(hay)
        rec["reason"] = "、".join(b["label"] for b in rec["badges"])

    if "passport.jd.com" in rec["finalUrl"]:
        rec["error"] = "商品页跳转到登录页（登录态可能已失效）"
        return rec

    price = _parse_price(raw.get("priceText") or "")
    if price is None:
        price = _parse_price(scope)
    biz_final = _f(ms.get("finalPrice"))
    if biz_final and (price is None or biz_final < price):
        price = biz_final
    if price is None:
        rec["error"] = "未取到商品页价格（可能已下柜或触发验证）"
        return rec
    rec["price"] = round(price, 2)
    jd_p = _f(ms.get("jdPrice"))
    rec["listPrice"] = round(jd_p, 2) if (jd_p and jd_p >= price) else round(price, 2)
    rec["priceText"] = (raw.get("priceText") or "")[:120]
    m_cpn = re.search(r"满\s*\d+(?:\.\d+)?\s*减\s*\d+(?:\.\d+)?", hay)
    rec["couponLabel"] = re.sub(r"\s+", "", m_cpn.group(0)) if m_cpn else ""
    if not rec["name"]:
        rec["name"] = rec["title"][:200]
    return rec


def _block_heavy(route):
    """图片/字体/视频不加载：商品页首屏更快，也不影响价格与活动文本。"""
    try:
        if route.request.resource_type in ("image", "media", "font"):
            route.abort()
        else:
            route.continue_()
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- 落盘
def _dir() -> Path:
    d = settings.DATA_DIR / PROBE_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def probe_path(day: str) -> Path:
    return _dir() / f"probe_{ds.norm_day(day)}.json"


def load_day(day: str | None = None) -> dict:
    day = ds.norm_day(day or ds.today())
    fp = probe_path(day)
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"day": day, "rows": {}}
    if not isinstance(data, dict):
        return {"day": day, "rows": {}}
    data.setdefault("day", day)
    data.setdefault("rows", {})
    live_now = (day == ds.norm_day(ds.today()))
    for _rec in (data.get("rows") or {}).values():
        normalize_rec(_rec, live_now=live_now)
    return data


def _save_record(rec: dict, day: str | None = None) -> None:
    day = ds.norm_day(day or ds.today())
    with _FILE_LOCK:
        data = load_day(day)
        data["rows"][str(rec.get("skuId"))] = rec
        data["updatedAt"] = settings.now_iso()
        tmp = probe_path(day).with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(probe_path(day))


def _fresh(rec) -> bool:
    if not rec or rec.get("error"):
        return False
    try:
        ts = datetime.fromisoformat(rec.get("at") or "")
        now = settings.now().replace(tzinfo=None)
    except (TypeError, ValueError):
        return False
    return (now - ts).total_seconds() <= PROBE_FRESH_SECONDS


def attach(rows: list, day: str | None = None,
           only_day_field: str | None = None,
           active_cutoff: str | None = None,
           keep_skus: set | list | None = None) -> dict:
    """把当天的探寻结果补进价格行（商品页价 / 活动标识 / 原因）。

    only_day_field: 严格要求某日期字段等于探寻日；
    active_cutoff: 允许近期活跃 SKU（如 latestDay >= anchor_day - 1d，或观察池内）挂载今日实测，
                   同时拦截连续 2 天以上无商智数据的转链旧品。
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
        r["probeAt"] = rec.get("at") or ""
        r["probePrice"] = rec.get("price")
        r["probePriceText"] = rec.get("priceText") or ""
        # 历史记录里可能存了旧版的多活动标识：这里统一只保留秒杀
        only = [b for b in (rec.get("badges") or []) if b.get("key") == "seckill"]
        r["probeBadges"] = only
        r["probeReason"] = "、".join(b.get("label") or "" for b in only)
        r["probeSeckill"] = rec.get("seckill") or {"on": False}
        r["probeCoupon"] = rec.get("couponLabel") or ""
        r["probeError"] = rec.get("error") or ""
        r["probeName"] = rec.get("name") or ""
        r["probeUrl"] = rec.get("finalUrl") or rec.get("url") or ""
        n += 1
    return {"available": bool(by), "day": day, "count": n,
            "updatedAt": data.get("updatedAt") or ""}


# ---------------------------------------------------------------- 后台任务（队列 + 浏览器会话热复用）
def status() -> dict:
    with _RUN_LOCK:
        st = dict(_RUN)
        st["queue"] = [it["sku"] for it in _QUEUE]
        st["queueLen"] = len(_QUEUE)
        st["warm"] = _WARM
        return st


def _say(msg: str) -> None:
    with _RUN_LOCK:
        _RUN["message"] = msg
    print(f"[itemprobe] {msg}", flush=True)


def _is_probe_allowed(acc: dict | str | None) -> bool:
    """判断账号是否允许参与商品前台价探寻（排除 POP 订单账号与纯联盟账号）。"""
    if not acc:
        return False
    obj = acc if isinstance(acc, dict) else settings.get_account(str(acc))
    if not obj:
        return False
    lbl = str(obj.get("label") or "")
    if settings.is_order_account(obj) or not settings.has_purpose(obj, "jzt"):
        return False
    if "联盟" in lbl:
        return False
    return True


def _pick_idle_account(preferred: str) -> str:
    """商品页探寻只需任一已登录广告账号：首选账号正被抓取占用时，自动挑一个空闲账号，避免干等。"""
    from . import profile_lock
    if _is_probe_allowed(preferred) and not profile_lock.is_locked(preferred):
        return preferred
    candidates = [a.get("key") for a in settings.ad_accounts()
                  if a.get("key") and _is_probe_allowed(a)]
    if settings.MAIN_ACCOUNT and settings.MAIN_ACCOUNT not in candidates and _is_probe_allowed(settings.MAIN_ACCOUNT):
        candidates.append(settings.MAIN_ACCOUNT)
    for k in candidates:
        if k == preferred or profile_lock.is_locked(k):
            continue
        pdir = Path(settings.default_profile_dir(k))
        if pdir.exists():
            return k
    if _is_probe_allowed(preferred):
        return preferred
    return candidates[0] if candidates else settings.MAIN_ACCOUNT


def _worker_loop(account: str, log=None) -> None:
    """持久化商品页探寻 Worker：单浏览器单 Tab 连续消费队列，清空后热保活 30s。"""
    global _WORKER_ALIVE, _WARM
    from . import profile_lock, unionprice
    from .browser import launch_persistent

    say = log or _say
    got_lock = False
    run_acc = account
    pw = ctx = page = None
    try:
        while True:
            # 先取一个待处理项（若队列已空，直接退出）
            with _RUN_LOCK:
                if not _QUEUE:
                    break
            # 按需申请账号锁并启动浏览器（若首选账号忙，自动挑一个空闲已登录账号，不干等）
            if not got_lock:
                run_acc = _pick_idle_account(account)
                say(f"等待浏览器空闲（{run_acc}）…")
                if not profile_lock.acquire(account=run_acc, timeout=30, name="itemprobe"):
                    raise RuntimeError(profile_lock.busy_reason(run_acc))
                got_lock = True
                say("打开浏览器，开始商品页队列探寻…")
                pw, ctx = launch_persistent(headless=True, account=run_acc)
                page = ctx.new_page()
                page.route("**/*", _block_heavy)

            # 连续消费当前队列（复用同一个已打开的浏览器 Tab，不重复启停）
            while True:
                with _RUN_LOCK:
                    if not _QUEUE:
                        _RUN.update({
                            "active": False,
                            "current": "",
                            "finishedAt": settings.now_iso(),
                            "queue": [],
                            "queueLen": 0,
                        })
                        done_ok, done_fail = _RUN["ok"], _RUN["fail"]
                        _WARM = True
                        break
                    item = _QUEUE.popleft()
                    sku = item["sku"]
                    _QUEUED_SKUS.discard(sku)
                    _RUN.update({
                        "active": True,
                        "current": sku,
                        "queue": [it["sku"] for it in _QUEUE],
                        "queueLen": len(_QUEUE),
                    })
                    cur_done = _RUN["done"]
                    cur_tot = _RUN["total"]

                day = item["day"]
                say(f"商品页探寻 {sku}（{cur_done + 1}/{max(cur_tot, cur_done + 1)}）…")
                rec = _probe_one(page, sku)
                _save_record(rec, day)

                # 若由观察池兜底触发（sync_union=True），同步回写 union_<day>.json
                if item.get("syncUnion") and not rec.get("error") and rec.get("price"):
                    fp = float(rec["price"])
                    lp = float(rec.get("listPrice") or fp)
                    u_rec = {
                        "skuId": sku,
                        "name": str(rec.get("name") or "")[:200],
                        "finalPrice": round(fp, 2),
                        "listPrice": round(lp, 2),
                        "lowestPrice": round(fp, 2),
                        "coupons": ([{"label": rec["couponLabel"]}]
                                    if rec.get("couponLabel") else []),
                        "couponLabel": rec.get("couponLabel") or "",
                        "seckill": rec.get("seckill") or {"on": False},
                        "source": "item_page",
                        "at": settings.now_iso(),
                    }
                    unionprice.save_records({sku: u_rec}, day=day, source="item_page")
                    cb = item.get("onResult")
                    if cb:
                        try:
                            cb(sku, u_rec, "")
                        except Exception:  # noqa: BLE001
                            pass
                elif item.get("syncUnion") and item.get("onResult"):
                    try:
                        item["onResult"](sku, None, rec.get("error") or "商品页未取到价格")
                    except Exception:  # noqa: BLE001
                        pass

                with _RUN_LOCK:
                    if rec.get("error"):
                        _RUN["fail"] += 1
                    else:
                        _RUN["ok"] += 1
                    _RUN["done"] += 1
                if rec.get("error"):
                    say(f"{sku} 探寻失败：{rec['error']}")
                else:
                    say(f"{sku} 商品页 ¥{rec['price']:.2f}"
                        f"（{rec.get('reason') or rec.get('couponLabel') or '无活动标识'}）")
                time.sleep(0.5)

            say(f"探寻完成：成功 {done_ok} / 失败 {done_fail}")

            # 队列已清空：保持当前浏览器热保活最多 IDLE_KEEPALIVE 秒；
            # 期间如有新 SKU 入队则 0 秒复用，如有其它任务等待账号锁或槽位则立即让出！
            deadline = time.monotonic() + IDLE_KEEPALIVE
            woke_with_work = False
            while time.monotonic() < deadline:
                if profile_lock.should_yield(run_acc):
                    break
                with _RUN_LOCK:
                    if _QUEUE:
                        woke_with_work = True
                        _WARM = False
                        break
                    _RUN_COND.wait(timeout=0.3)
                    if _QUEUE:
                        woke_with_work = True
                        _WARM = False
                        break
            if not woke_with_work:
                break
    except Exception as exc:  # noqa: BLE001
        err_msg = f"{type(exc).__name__}: {exc}"[:300]
        with _RUN_LOCK:
            _RUN["error"] = err_msg
            # 清空未能执行的队列并通知兜底回调
            while _QUEUE:
                it = _QUEUE.popleft()
                _QUEUED_SKUS.discard(it["sku"])
                cb = it.get("onResult")
                if cb:
                    try:
                        cb(it["sku"], None, err_msg)
                    except Exception:  # noqa: BLE001
                        pass
            _RUN["queue"] = []
            _RUN["queueLen"] = 0
        say(f"探寻任务失败：{err_msg}")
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
                    profile_lock.release(run_acc)
                with _RUN_LOCK:
                    _WORKER_ALIVE = False
                    _WARM = False
                    _RUN.update({
                        "active": False,
                        "current": "",
                        "warm": False,
                        "queue": [it["sku"] for it in _QUEUE],
                        "queueLen": len(_QUEUE),
                        "finishedAt": _RUN.get("finishedAt") or settings.now_iso(),
                    })
                    # 若释放瞬间恰好又有新 SKU 入队，自动补起一个 Worker
                    if _QUEUE:
                        _WORKER_ALIVE = True
                        _RUN["active"] = True
                        threading.Thread(
                            target=_worker_loop, args=(account,),
                            kwargs={"log": log}, name="itemprobe", daemon=True,
                        ).start()


def start(skus, day: str | None = None, account: str | None = None,
          force: bool = False, log=None, sync_union: bool = False,
          on_result=None) -> dict:
    """将 SKU 入队进行商品页探寻（支持热会话复用与队列无缝追加，不报冲突）。

    force=False 时跳过 15 分钟内刚抓过的 SKU。
    """
    global _WORKER_ALIVE
    day = ds.norm_day(day or ds.today())
    ids: list = []
    for s in skus or []:
        s = str(s).strip()
        if s.isdigit() and s not in ids:
            ids.append(s)
    if not ids:
        return {"ok": False, "error": "没有可探寻的 SKU"}
    if not force:
        have = load_day(day).get("rows") or {}
        ids = [s for s in ids if not _fresh(have.get(s))]
    if not ids:
        return {"ok": True, "total": 0, "skipped": True,
                "message": "这些 SKU 刚探寻过（15 分钟内），无需重复"}
    ids = ids[:PROBE_MAX]
    acc = account if account and str(account).lower() != "all" else settings.MAIN_ACCOUNT

    with _RUN_LOCK:
        was_active = bool(_RUN.get("active"))
        reused = bool(_WORKER_ALIVE)
        added: list[str] = []
        for s in ids:
            if s in _QUEUED_SKUS or (was_active and _RUN.get("current") == s):
                # 已在队列中：若本次要求 sync_union，补上标记
                if sync_union:
                    for it in _QUEUE:
                        if it["sku"] == s:
                            it["syncUnion"] = True
                            if on_result and not it.get("onResult"):
                                it["onResult"] = on_result
                continue
            _QUEUE.append({
                "sku": s, "day": day, "force": bool(force),
                "syncUnion": bool(sync_union), "onResult": on_result,
            })
            _QUEUED_SKUS.add(s)
            added.append(s)

        if not added and was_active:
            return {
                "ok": True, "queued": True, "added": 0,
                "total": _RUN["total"], "queueLen": len(_QUEUE),
                "day": day, "skus": [],
                "message": "所选 SKU 已在探寻队列中",
            }
        if not was_active:
            _RUN.update({
                "active": True, "total": len(added), "done": 0, "ok": 0, "fail": 0,
                "current": "", "day": day, "message": "", "error": None,
                "startedAt": settings.now_iso(), "finishedAt": None,
            })
        else:
            _RUN["total"] = int(_RUN.get("total") or 0) + len(added)
        _RUN["queue"] = [it["sku"] for it in _QUEUE]
        _RUN["queueLen"] = len(_QUEUE)

        if not _WORKER_ALIVE:
            _WORKER_ALIVE = True
            th = threading.Thread(
                target=_worker_loop, args=(acc,), kwargs={"log": log},
                name="itemprobe", daemon=True,
            )
            th.start()
        else:
            _RUN_COND.notify_all()

    return {
        "ok": True,
        "queued": was_active,
        "reusedSession": reused,
        "added": len(added),
        "total": _RUN["total"],
        "queueLen": len(_QUEUE),
        "day": day,
        "skus": added,
    }


# ---------------------------------------------------------------- 按天分批多账号查全店商品页
_SHARD_LOCK = threading.RLock()
_SHARD_STOP = threading.Event()
_POOL_CACHE: dict = {"day": "", "at": 0.0, "skus": [], "staleSkipped": 0, "staleCutoff": ""}
_SHARD_STATE: dict = {
    "active": False,
    "stopping": False,
    "batchSize": 30,
    "perAccount": 6,
    "rankStart": 0,
    "rankEnd": 0,
    "total": 0,
    "done": 0,
    "ok": 0,
    "fail": 0,
    "skipped": 0,
    "nextRunAt": "",
    "startedAt": None,
    "finishedAt": None,
    "error": None,
    "message": "",
    "shards": [],
}


def top_config_path() -> Path:
    settings.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    return settings.CONFIG_DIR / "top_probe.json"


def load_top_config() -> dict:
    """读取按天分批多账号查价配置（默认：凌晨 2 点后抖动起步，每 ~60 分钟顺延查 30 个，早上 9 点前全店查完）。"""
    fp = top_config_path()
    raw: dict = {}
    if fp.exists():
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                raw = d
        except (OSError, ValueError):
            pass
    batch_size = max(6, min(int(raw.get("batchSize") or raw.get("topN") or 30), 60))
    per_acc = max(2, min(int(raw.get("perAccount") or 6), 10))
    # 兼容旧配置：如果以前存的是 intervalMin>=360，迁移默认成 60 分钟顺延一批
    raw_int = raw.get("batchIntervalMin")
    if raw_int is None:
        old_int = raw.get("intervalMin")
        raw_int = 60 if (old_int is None or int(old_int or 0) > 240) else int(old_int)
    batch_int = max(30, min(int(raw_int or 60), 240))
    start_hour = max(0, min(int(raw.get("startHour", 2) if raw.get("startHour") is not None else 2), 23))
    max_daily = max(0, min(int(raw.get("maxDailySkus", 0) or 0), 500))
    return {
        "enabled": bool(raw.get("enabled", True)),
        "batchSize": batch_size,
        "perAccount": per_acc,
        "batchIntervalMin": batch_int,
        "startHour": start_hour,
        "maxDailySkus": max_daily,
        "updatedAt": str(raw.get("updatedAt") or ""),
    }


def save_top_config(enabled: bool | None = None, batch_size: int | None = None,
                    per_account: int | None = None,
                    batch_interval_min: int | None = None,
                    start_hour: int | None = None,
                    max_daily_skus: int | None = None) -> dict:
    cur = load_top_config()
    if enabled is not None:
        cur["enabled"] = bool(enabled)
    if batch_size is not None:
        cur["batchSize"] = max(6, min(int(batch_size), 60))
    if per_account is not None:
        cur["perAccount"] = max(2, min(int(per_account), 10))
    if batch_interval_min is not None:
        cur["batchIntervalMin"] = max(30, min(int(batch_interval_min), 240))
    if start_hour is not None:
        cur["startHour"] = max(0, min(int(start_hour), 23))
    if max_daily_skus is not None:
        cur["maxDailySkus"] = max(0, min(int(max_daily_skus), 500))
    cur["updatedAt"] = settings.now_iso()
    fp = top_config_path()
    with _FILE_LOCK:
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(fp)
    return cur


def _probe_pool_accounts() -> list[tuple[str, str]]:
    """返回可用于商品页分片查价的已配置账号列表 [(key, label), ...]（排除 POP 订单账号与纯联盟账号）。"""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    try:
        accts = settings.load_accounts() or []
    except Exception:  # noqa: BLE001
        accts = []
    for a in accts:
        k = str(a.get("key") or "").strip()
        lbl = str(a.get("label") or k).strip()
        if not k or k in seen:
            continue
        if not _is_probe_allowed(a):
            continue
        pdir = Path(a.get("user_data_dir") or settings.default_profile_dir(k))
        if not pdir.exists():
            continue
        seen.add(k)
        out.append((k, lbl))
    return out


def all_skus_by_amt(max_skus: int = 0, lookback_days: int = 30,
                    use_cache: bool = True) -> list[str]:
    """按「观察池优先 → 商智最新有价日降序 → 近 N 天商智成交额降序」返回活跃 SKU 列表。

    自动过滤连续 2 天以上无商智数据的旧链接（latestDay < anchor_day - 1天，极大可能已被采销转给
    其它商家，不再浪费查价额度；手动加入观察池的 SKU 仍保留）。
    """
    from datetime import date
    from . import pricewatch, unionprice

    today = ds.today()
    today_s = today.isoformat()
    if (use_cache and _POOL_CACHE.get("day") == today_s
            and time.time() - float(_POOL_CACHE.get("at") or 0) < 300
            and _POOL_CACHE.get("skus")):
        skus = list(_POOL_CACHE["skus"])
        return skus[:max_skus] if max_skus > 0 else skus

    start = (today - timedelta(days=max(lookback_days - 1, 1))).isoformat()
    pw = pricewatch.build("all", start, today_s)
    rows = list(pw.get("rows") or [])
    # 以全店最新的商智有价日为锚点（兼容凌晨 2 点尚未产生当天实时数据的场景）
    anchor = max((str(r.get("latestDay") or "") for r in rows), default=today_s) or today_s
    try:
        stale_cutoff = (date.fromisoformat(anchor) - timedelta(days=1)).isoformat()
    except ValueError:
        stale_cutoff = (today - timedelta(days=1)).isoformat()

    active_rows = [r for r in rows if str(r.get("latestDay") or "") >= stale_cutoff]
    stale_skipped = len(rows) - len(active_rows)
    # 严格与「价格变化」默认排序一致：先按商智价格更新时间降序，再按成交金额降序
    active_rows.sort(
        key=lambda r: (str(r.get("latestDay") or ""), float(r.get("amt") or 0.0)),
        reverse=True,
    )

    picked: list[str] = []
    seen: set[str] = set()
    wl = (unionprice.load_watchlist() or {}).get("skus") or []
    for s in wl:
        sid = str(s or "").strip()
        if sid.isdigit() and sid not in seen:
            seen.add(sid)
            picked.append(sid)
    for r in active_rows:
        sid = str(r.get("skuId") or "").strip()
        if sid.isdigit() and sid not in seen:
            seen.add(sid)
            picked.append(sid)
    _POOL_CACHE.update({
        "day": today_s,
        "at": time.time(),
        "skus": picked,
        "staleSkipped": stale_skipped,
        "staleCutoff": stale_cutoff,
    })
    return picked[:max_skus] if max_skus > 0 else picked


def daily_coverage(max_skus: int | None = None, use_cache: bool = True) -> dict:
    """统计今日活跃 SKU（已排除连着 2 天无商智数据的旧链接）的商品页查价进度。"""
    cfg = load_top_config()
    cap = cfg["maxDailySkus"] if max_skus is None else max_skus
    day = ds.today().isoformat()
    pool = all_skus_by_amt(max_skus=cap, use_cache=use_cache)
    have = load_day(day).get("rows") or {}
    done_today = 0
    ok_today = 0
    rem_skus: list[str] = []
    for s in pool:
        rec = have.get(s)
        if rec is not None:
            done_today += 1
            if not rec.get("error") and rec.get("price"):
                ok_today += 1
        else:
            rem_skus.append(s)
    return {
        "day": day,
        "totalPool": len(pool),
        "doneToday": done_today,
        "okToday": ok_today,
        "remaining": len(rem_skus),
        "staleSkipped": int(_POOL_CACHE.get("staleSkipped") or 0),
        "staleCutoff": str(_POOL_CACHE.get("staleCutoff") or ""),
        "allDone": bool(pool and not rem_skus),
    }


def set_next_run_at(ts_iso: str) -> None:
    with _SHARD_LOCK:
        _SHARD_STATE["nextRunAt"] = str(ts_iso or "")


def shard_status() -> dict:
    with _SHARD_LOCK:
        st = dict(_SHARD_STATE)
        st["shards"] = [dict(x) for x in (_SHARD_STATE.get("shards") or [])]
    cfg = load_top_config()
    st["config"] = cfg
    st["accounts"] = [{"key": k, "label": lbl} for k, lbl in _probe_pool_accounts()]
    try:
        st["coverage"] = daily_coverage(cfg["maxDailySkus"], use_cache=True)
    except Exception:  # noqa: BLE001
        st["coverage"] = {"day": ds.today().isoformat(), "totalPool": 0,
                          "doneToday": 0, "okToday": 0, "remaining": 0, "allDone": False}
    return st


def _shard_say(msg: str, log=None) -> None:
    with _SHARD_LOCK:
        _SHARD_STATE["message"] = msg
    if log:
        try:
            log(f"[Top分账号查价] {msg}")
        except Exception:  # noqa: BLE001
            pass


def _work_sharded(plan: list[tuple[str, str, list[str]]], day: str, log=None) -> None:
    """多账号分片执行器：最多 2 个浏览器并发，每个账号单 Tab 连续查完自己分到的 SKU。"""
    from . import profile_lock, unionprice
    from .browser import launch_persistent

    # 出口同 IP，严格限制最多 2 个浏览器并发，既快又防风控，同时留出槽位给商智抓取
    sem = threading.Semaphore(2)
    failover_lock = threading.Lock()
    failover_skus: list[str] = []
    healthy_accounts: list[tuple[str, str]] = []

    def _run_one_shard(idx: int, acc: str, lbl: str, skus: list[str]) -> None:
        if _SHARD_STOP.is_set():
            with _SHARD_LOCK:
                _SHARD_STATE["shards"][idx]["state"] = "stopped"
            return
        sem.acquire()
        got_lock = False
        pw = ctx = None
        try:
            if _SHARD_STOP.is_set():
                with _SHARD_LOCK:
                    _SHARD_STATE["shards"][idx]["state"] = "stopped"
                return
            with _SHARD_LOCK:
                _SHARD_STATE["shards"][idx]["state"] = "waiting"
            # 分段等待账号锁，确保点「停止」时 0.5 秒内可中断等待
            lock_deadline = time.monotonic() + 45.0
            while not _SHARD_STOP.is_set():
                if profile_lock.acquire(account=acc, timeout=0.5, name="top-probe"):
                    got_lock = True
                    break
                if time.monotonic() >= lock_deadline:
                    break
            if _SHARD_STOP.is_set():
                with _SHARD_LOCK:
                    _SHARD_STATE["shards"][idx]["state"] = "stopped"
                return
            if not got_lock:
                with _SHARD_LOCK:
                    _SHARD_STATE["shards"][idx]["state"] = "skipped"
                    _SHARD_STATE["shards"][idx]["error"] = "账号繁忙，转其它账号"
                with failover_lock:
                    failover_skus.extend(skus)
                return
            with _SHARD_LOCK:
                _SHARD_STATE["shards"][idx]["state"] = "running"

            pw, ctx = launch_persistent(headless=True, account=acc)
            page = ctx.new_page()
            page.route("**/*", _block_heavy)
            login_broken = False
            stopped_early = False

            for i, sku in enumerate(skus):
                if _SHARD_STOP.is_set():
                    stopped_early = True
                    break
                with _SHARD_LOCK:
                    _SHARD_STATE["shards"][idx]["current"] = sku
                rec = _probe_one(page, sku)
                err = rec.get("error") or ""

                # 若该账号登录态失效，立刻停用该分片并把剩余 SKU 转给健康账号
                if "登录页" in err or "passport.jd.com" in (rec.get("finalUrl") or ""):
                    login_broken = True
                    with _SHARD_LOCK:
                        _SHARD_STATE["shards"][idx]["state"] = "expired"
                        _SHARD_STATE["shards"][idx]["error"] = "登录态失效，已转其它账号"
                    with failover_lock:
                        failover_skus.extend(skus[i:])
                    break

                _save_record(rec, day)
                if not err and rec.get("price"):
                    fp = float(rec["price"])
                    lp = float(rec.get("listPrice") or fp)
                    u_rec = {
                        "skuId": sku,
                        "name": str(rec.get("name") or "")[:200],
                        "finalPrice": round(fp, 2),
                        "listPrice": round(lp, 2),
                        "lowestPrice": round(fp, 2),
                        "coupons": ([{"label": rec["couponLabel"]}]
                                    if rec.get("couponLabel") else []),
                        "couponLabel": rec.get("couponLabel") or "",
                        "seckill": rec.get("seckill") or {"on": False},
                        "source": "item_page",
                        "probeAccount": lbl,
                        "at": settings.now_iso(),
                    }
                    unionprice.save_records({sku: u_rec}, day=day, source="item_page")
                    with _SHARD_LOCK:
                        _SHARD_STATE["ok"] += 1
                        _SHARD_STATE["done"] += 1
                        _SHARD_STATE["shards"][idx]["ok"] += 1
                        _SHARD_STATE["shards"][idx]["done"] += 1
                        d_now, t_now = _SHARD_STATE["done"], _SHARD_STATE["total"]
                    cpn = f" · {rec['couponLabel']}" if rec.get("couponLabel") else ""
                    _shard_say(f"进度 {d_now}/{t_now} · [{lbl}] SKU {sku} ¥{fp:.2f}{cpn}", log)
                else:
                    with _SHARD_LOCK:
                        _SHARD_STATE["fail"] += 1
                        _SHARD_STATE["done"] += 1
                        _SHARD_STATE["shards"][idx]["fail"] += 1
                        _SHARD_STATE["shards"][idx]["done"] += 1

                # 同账号相邻商品礼貌随机间隔，同时响应即时停止信号
                if i + 1 < len(skus):
                    if _SHARD_STOP.wait(timeout=random.uniform(1.8, 3.2)):
                        stopped_early = True
                        break

            if stopped_early:
                with _SHARD_LOCK:
                    _SHARD_STATE["shards"][idx]["state"] = "stopped"
                    _SHARD_STATE["shards"][idx]["current"] = ""
            elif not login_broken:
                with _SHARD_LOCK:
                    _SHARD_STATE["shards"][idx]["state"] = "done"
                    _SHARD_STATE["shards"][idx]["current"] = ""
                with failover_lock:
                    healthy_accounts.append((acc, lbl))
        except Exception as exc:  # noqa: BLE001
            with _SHARD_LOCK:
                _SHARD_STATE["shards"][idx]["state"] = "error"
                _SHARD_STATE["shards"][idx]["error"] = f"{type(exc).__name__}: {exc}"[:120]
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
                        profile_lock.release(acc)
                    sem.release()

    try:
        threads = []
        for idx, (acc, lbl, skus) in enumerate(plan):
            if _SHARD_STOP.is_set():
                with _SHARD_LOCK:
                    _SHARD_STATE["shards"][idx]["state"] = "stopped"
                continue
            th = threading.Thread(
                target=_run_one_shard, args=(idx, acc, lbl, skus),
                name=f"top-probe-{acc}", daemon=True,
            )
            th.start()
            threads.append(th)
            # 错峰启动 1.2 秒，响应即时停止信号
            if _SHARD_STOP.wait(timeout=1.2):
                break
        for th in threads:
            th.join()

        # 若有某个分片因账号繁忙/失效未跑完（且未被手动停止），用第一个健康账号单 Tab 补跑剩余 SKU
        if not _SHARD_STOP.is_set() and failover_skus and healthy_accounts:
            fb_acc, fb_lbl = healthy_accounts[0]
            _shard_say(f"用空闲账号「{fb_lbl}」补查 {len(failover_skus)} 个 SKU…", log)
            if profile_lock.acquire(account=fb_acc, timeout=30, name="top-probe-fb"):
                pw = ctx = None
                try:
                    pw, ctx = launch_persistent(headless=True, account=fb_acc)
                    page = ctx.new_page()
                    page.route("**/*", _block_heavy)
                    for i, sku in enumerate(failover_skus):
                        if _SHARD_STOP.is_set():
                            break
                        rec = _probe_one(page, sku)
                        _save_record(rec, day)
                        if not rec.get("error") and rec.get("price"):
                            fp = float(rec["price"])
                            lp = float(rec.get("listPrice") or fp)
                            u_rec = {
                                "skuId": sku,
                                "name": str(rec.get("name") or "")[:200],
                                "finalPrice": round(fp, 2),
                                "listPrice": round(lp, 2),
                                "lowestPrice": round(fp, 2),
                                "coupons": ([{"label": rec["couponLabel"]}]
                                            if rec.get("couponLabel") else []),
                                "couponLabel": rec.get("couponLabel") or "",
                                "seckill": rec.get("seckill") or {"on": False},
                                "source": "item_page",
                                "probeAccount": fb_lbl,
                                "at": settings.now_iso(),
                            }
                            unionprice.save_records({sku: u_rec}, day=day, source="item_page")
                            with _SHARD_LOCK:
                                _SHARD_STATE["ok"] += 1
                                _SHARD_STATE["done"] += 1
                        else:
                            with _SHARD_LOCK:
                                _SHARD_STATE["fail"] += 1
                                _SHARD_STATE["done"] += 1
                        if i + 1 < len(failover_skus):
                            if _SHARD_STOP.wait(timeout=random.uniform(1.8, 3.0)):
                                break
                finally:
                    if ctx is not None:
                        ctx.close()
                    if pw is not None:
                        pw.stop()
                    profile_lock.release(fb_acc)

        with _SHARD_LOCK:
            ok_n, fail_n = _SHARD_STATE["ok"], _SHARD_STATE["fail"]
            rs, re_ = _SHARD_STATE.get("rankStart") or 0, _SHARD_STATE.get("rankEnd") or 0
            span_txt = f"（第 {rs}~{re_} 位）" if rs and re_ else ""
            if _SHARD_STOP.is_set():
                msg = f"已手动停止本批查价{span_txt}（已成功 {ok_n} 个" + (f"，失败 {fail_n} 个）" if fail_n else "）")
            else:
                msg = (f"本批查价完成{span_txt}：成功 {ok_n} 个"
                       + (f"，失败 {fail_n} 个" if fail_n else ""))
            _SHARD_STATE.update({
                "active": False,
                "stopping": False,
                "finishedAt": settings.now_iso(),
                "message": msg,
            })
        if log:
            try:
                log(f"[Top分账号查价] {msg}")
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        err_msg = f"{type(exc).__name__}: {exc}"[:240]
        with _SHARD_LOCK:
            _SHARD_STATE.update({
                "active": False,
                "stopping": False,
                "finishedAt": settings.now_iso(),
                "error": err_msg,
                "message": f"Top 分账号查价失败：{err_msg}",
            })


def stop_top_sharded(log=None) -> dict:
    """立即请求停止正在运行的 Top 分账号查价任务（各分片在当前页面结束后立刻关闭浏览器退出）。"""
    _SHARD_STOP.set()
    with _SHARD_LOCK:
        was_active = bool(_SHARD_STATE.get("active"))
        if was_active:
            _SHARD_STATE["stopping"] = True
            _SHARD_STATE["message"] = "正在停止 Top 分账号查价（等待当前商品页结束，几秒内关闭浏览器）…"
    if was_active and log:
        try:
            log("[Top分账号查价] 收到手动停止指令，正在中断剩余分片…")
        except Exception:  # noqa: BLE001
            pass
    st = shard_status()
    st["okCount"] = st.pop("ok", 0)
    st["failCount"] = st.pop("fail", 0)
    return {"ok": True, "wasActive": was_active, **st}


def start_top_sharded(batch_size: int | None = None, per_account: int | None = None,
                      force_reset: bool = False, log=None) -> dict:
    """按天顺延分批查全店：从今日尚未查过的 SKU 里取下一批（默认 30 个），均匀分给多账号查商品页真实到手价。"""
    # 先快速检查是否已在运行（绝不在持锁时调用 shard_status，避免自死锁！）
    with _SHARD_LOCK:
        already = bool(_SHARD_STATE.get("active"))
    if already:
        st = shard_status()
        st["okCount"] = st.pop("ok", 0)
        st["failCount"] = st.pop("fail", 0)
        return {"ok": True, "alreadyRunning": True, **st}

    cfg = load_top_config()
    bs = max(6, min(int(batch_size or cfg["batchSize"]), 60))
    per = max(2, min(int(per_account or cfg["perAccount"]), 10))

    accts = _probe_pool_accounts()
    if not accts:
        return {"ok": False, "error": "没有可用的已登录京东账号"}

    day = ds.today().isoformat()
    pool = all_skus_by_amt(max_skus=cfg["maxDailySkus"], lookback_days=30, use_cache=False)
    if not pool:
        return {"ok": False, "error": "本地商智暂无有成交的 SKU"}

    have = load_day(day).get("rows") or {}
    if force_reset:
        todo_all = list(pool)
        done_before = 0
    else:
        todo_all = [s for s in pool if s not in have]
        done_before = len(pool) - len(todo_all)

    if not todo_all:
        msg = f"今日全店 {len(pool)}/{len(pool)} 个有成交 SKU 已全部查完，明日自动新一轮"
        with _SHARD_LOCK:
            _SHARD_STATE["message"] = msg
        return {
            "ok": True,
            "allDoneToday": True,
            "total": 0,
            "doneToday": done_before,
            "totalPool": len(pool),
            "message": msg,
        }

    # 本批只取下一批 batchSize（且 <= 账号数 * perAccount），均匀分给各账号
    max_total = min(bs, len(accts) * per)
    todo = todo_all[:max_total]
    rank_start = done_before + 1
    rank_end = done_before + len(todo)
    use_cnt = min(len(accts), max(1, (len(todo) + per - 1) // per))
    if len(todo) >= len(accts):
        use_cnt = len(accts)
    chosen = accts[:use_cnt]

    buckets: list[list[str]] = [[] for _ in range(use_cnt)]
    for i, sku in enumerate(todo):
        buckets[i % use_cnt].append(sku)

    plan: list[tuple[str, str, list[str]]] = []
    shard_meta: list[dict] = []
    for (k, lbl), skus in zip(chosen, buckets):
        if not skus:
            continue
        plan.append((k, lbl, skus))
        shard_meta.append({
            "account": k,
            "label": lbl,
            "total": len(skus),
            "done": 0,
            "ok": 0,
            "fail": 0,
            "current": "",
            "state": "queued",
            "error": "",
        })

    with _SHARD_LOCK:
        if _SHARD_STATE.get("active"):
            already_now = True
        else:
            already_now = False
            _SHARD_STOP.clear()
            _SHARD_STATE.update({
                "active": True,
                "stopping": False,
                "batchSize": bs,
                "perAccount": per,
                "rankStart": rank_start,
                "rankEnd": rank_end,
                "total": len(todo),
                "done": 0,
                "ok": 0,
                "fail": 0,
                "skipped": done_before,
                "startedAt": settings.now_iso(),
                "finishedAt": None,
                "error": None,
                "message": (f"第 {rank_start}~{rank_end} 位（共 {len(todo)} 个）已分给 {len(plan)} 个账号，"
                            f"每账号约 {max(len(x[2]) for x in plan)} 个…"),
                "shards": shard_meta,
            })
    if already_now:
        st = shard_status()
        st["okCount"] = st.pop("ok", 0)
        st["failCount"] = st.pop("fail", 0)
        return {"ok": True, "alreadyRunning": True, **st}

    th = threading.Thread(
        target=_work_sharded,
        args=(plan, day),
        kwargs={"log": log},
        name="top-probe-master",
        daemon=True,
    )
    th.start()
    return {
        "ok": True,
        "started": True,
        "rankStart": rank_start,
        "rankEnd": rank_end,
        "total": len(todo),
        "doneToday": done_before,
        "totalPool": len(pool),
        "accountsUsed": len(plan),
        "shards": shard_meta,
    }
