# -*- coding: utf-8 -*-
"""团长招商活动：报名记录 + 效果数据的抓取与读取。

两个来源：
  1) 操作日志「活动」页 https://jzt.jd.com/logging/#/business?businessType=32
     接口 POST jzt-api.jd.com/logplatform/common/list/query（btype=32, type=activity）
     「报名团长招商活动」的 operationDetails 里逐商品带出 SKU、佣金、活动起止、团长服务费；
     「报名cps官方活动」是另一套格式（只有商品id + 佣金比例）。
  2) 团长招商活动页 https://jzt.jd.com/jtk/#/activity-cp
     已报名活动 / 团长信息 / 出单概览 / 出单团长 / 商品效果。

落盘（按账号，容器内 /data/activity/<account>/）：
  signups.json            报名明细（按 optTime+活动+SKU 去重，增量合并）
  activities.json         已报名活动快照 + 团长名称/能力分（只增不删，历史报名能反查团长）
  perf/<YYYY-MM-DD>.json  当天出单概览 / 团长 / 商品效果（按天可加总）
  cpsdays/<YYYY-MM-DD>.json 当天「订单完成」的全部有效订单 → 按 SKU 的 CPS 费用
                          （完成日口径，与数据看板付款佣金一致；一次抓一天，
                          任意区间/子区间都能拼，ERP 广告利润直接读这份）
  db_sku.json            数据看板·团长招商计划（planType=7）SKU 级日明细
                          （targetCompare 按 SKU 拉 90 天）+ 今日实时 TOP 商品
  state.json              最近一次抓取信息
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import re
import threading
import time
from pathlib import Path

from . import catalog, settings

JTK_URL = "https://jzt.jd.com/jtk/#/activity-cp"
LOG_URL = "https://jzt.jd.com/logging/#/business?businessType=32"
JZT_HOME = "https://jzt.jd.com/msa/#/list/tab/plan?objective=overview"
BTYPE = 32

# 报名团长招商：添加商品:100284897922,商品佣金:12%,活动开始时间:2026-11-18,活动结束时间:2026-11-18,团长服务费:3%;
_RE_CP = re.compile(
    r"添加商品[:：]\s*(\d+)\s*,\s*商品佣金[:：]\s*([\d.]+)\s*%"
    r"\s*,\s*活动开始时间[:：]\s*(\d{4}-\d{2}-\d{2})"
    r"\s*,\s*活动结束时间[:：]\s*(\d{4}-\d{2}-\d{2})"
    r"\s*,\s*团长服务费[:：]\s*([\d.]+)\s*%")
# 报名cps官方活动：添加商品:[商品id:100076175178,佣金比例:15%;]
_RE_OFFICIAL = re.compile(r"商品id[:：]\s*(\d+)\s*,\s*佣金比例[:：]\s*([\d.]+)\s*%")

_JS_POST = """
async ({url, payload}) => {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 20000);
  try {
    const r = await fetch(url, {
      method: 'POST', credentials: 'include', signal: ctl.signal,
      headers: {'Content-Type':'application/json',
        'accept':'application/json, text/plain, */*',
        'referer':'https://jzt.jd.com/jtk/','language':'zh_CN','siteid':'0','loginmode':'0'},
      body: JSON.stringify(payload)
    });
    return {status: r.status, text: await r.text()};
  } finally { clearTimeout(timer); }
}
"""

_JS_POST_BATCH = """
async (reqs) => {
  const hdrs = {'Content-Type':'application/json',
    'accept':'application/json, text/plain, */*',
    'referer':'https://jzt.jd.com/jtk/','language':'zh_CN','siteid':'0','loginmode':'0'};
  return await Promise.all(reqs.map(async ({url, payload}) => {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 20000);
    try {
      const r = await fetch(url, {
        method: 'POST', credentials: 'include', signal: ctl.signal,
        headers: hdrs, body: JSON.stringify(payload)
      });
      return {status: r.status, text: await r.text()};
    } catch (e) {
      return {status: 0, text: String(e)};
    } finally { clearTimeout(timer); }
  }));
}
"""

_write_lock = threading.Lock()
_RUN_LOCK = threading.Lock()
_RUNNING: dict = {"active": False, "startedAt": None, "finishedAt": None,
                  "progress": "", "error": None, "result": None}


# ---------------------------------------------------------------- 路径 / 落盘 / 账号配置
def data_root() -> Path:
    return Path(settings.DATA_DIR) / "activity"


def acct_dir(key: str) -> Path:
    d = data_root() / key
    (d / "perf").mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return data_root() / "config.json"


def get_scrape_account_keys() -> list[str]:
    """返回已启用团长活动抓取的账号 key 列表；未配置时默认全部广告账号。"""
    all_keys = [a["key"] for a in settings.ad_accounts()]
    cfg = _read(config_path(), None)
    if isinstance(cfg, dict) and isinstance(cfg.get("accounts"), list):
        valid = [k for k in cfg["accounts"] if k in all_keys]
        if valid:
            return valid
    return all_keys


def get_auto_realtime() -> bool:
    """是否启用白天定时自动刷新今日实时；未在 config.json 显式设置时跟随环境变量（默认关闭）。"""
    cfg = _read(config_path(), None)
    if isinstance(cfg, dict) and isinstance(cfg.get("autoRealtime"), bool):
        return cfg["autoRealtime"]
    return bool(settings.ACTIVITY_RT_ENABLED)


def set_scrape_account_keys(keys: list[str], auto_realtime: bool | None = None) -> list[str]:
    """保存启用团长活动抓取的账号 key 列表与自动实时开关（至少保留 1 个有效账号）。"""
    all_keys = [a["key"] for a in settings.ad_accounts()]
    valid = [k for k in dict.fromkeys(keys or []) if k in all_keys]
    if not valid:
        raise ValueError("至少需要选择 1 个抓取账号")
    with _write_lock:
        old = _read(config_path(), {}) or {}
        auto_rt = bool(auto_realtime) if auto_realtime is not None else (
            old.get("autoRealtime") if isinstance(old.get("autoRealtime"), bool)
            else bool(settings.ACTIVITY_RT_ENABLED)
        )
        _write(config_path(), {
            "accounts": valid,
            "autoRealtime": auto_rt,
            "updatedAt": settings.now_iso(),
        })
    return valid


def configured_accounts() -> list[dict]:
    """按配置返回参与团长活动抓取的账号对象列表。"""
    enabled = set(get_scrape_account_keys())
    accs = [a for a in settings.ad_accounts() if a["key"] in enabled]
    return accs or settings.ad_accounts()


def account_activity_hints() -> list[dict]:
    """返回全部广告账号及其近期团长活跃情况，供配置面板勾选参考。"""
    enabled = set(get_scrape_account_keys())
    today = settings.today()
    s15 = (today - dt.timedelta(days=14)).isoformat()
    today_iso = today.isoformat()
    out = []
    for a in settings.ad_accounts():
        k = a["key"]
        perf_orders = 0
        for d in _days(s15, today_iso):
            p = acct_dir(k) / "perf" / f"{d}.json"
            if p.exists():
                doc = _read(p, None) or {}
                perf_orders += int((doc.get("summary") or {}).get("inOrderCnt") or 0)
        st = _read(acct_dir(k) / "state.json", {}) or {}
        out.append({
            "key": k,
            "label": a.get("label") or k,
            "enabled": k in enabled,
            "recentOrders": perf_orders,
            "signupRows": int(st.get("signupRows") or 0),
        })
    return out


# ---------------------------------------------------------------- SPU → SKU 映射缓存
MSA_FORBID_URL = "https://atoms-api.jd.com/dspad/smartmax/forbidden/list"


def spu_map_path(key: str) -> Path:
    return acct_dir(key) / "spu_map.json"


def load_spu_map(keys: list) -> dict:
    """合并全站/快车与团长活动本地缓存，返回 {spuId: {'skus': set[str], 'names': dict[str, str]}}。"""
    merged: dict = {}

    def _add(spu: str, skus, names: dict | None = None):
        spu = str(spu or "").strip()
        if not spu:
            return
        e = merged.setdefault(spu, {"skus": set(), "names": {}})
        e["skus"].add(spu)
        for s in skus or []:
            ss = str(s or "").strip()
            if ss:
                e["skus"].add(ss)
        for sid, nm in (names or {}).items():
            ss = str(sid or "").strip()
            if ss and nm:
                e["skus"].add(ss)
                e["names"][ss] = str(nm)

    base_dir = Path(settings.DATA_DIR)
    # 1) 全站/快车已有缓存（/data/spu_skus.json, swa_skus.json, spu_plan_skus.json 及各账号目录）
    cand_dirs = [base_dir] + [base_dir / k for k in keys]
    for d in cand_dirs:
        for fn in ("spu_skus.json", "swa_skus.json"):
            doc = _read(d / fn, None)
            if isinstance(doc, dict):
                for spu, info in (doc.get("map") or {}).items():
                    if isinstance(info, dict):
                        _add(spu, info.get("skus"), info.get("names"))
        pdoc = _read(d / "spu_plan_skus.json", None)
        if isinstance(pdoc, dict):
            for _pid, info in (pdoc.get("map") or {}).items():
                if isinstance(info, dict) and info.get("spu"):
                    _add(str(info["spu"]), info.get("skus"))
    # 2) 团长活动专用 SPU 缓存（优先级最高）
    for k in keys:
        adoc = _read(spu_map_path(k), None)
        if isinstance(adoc, dict):
            for spu, info in (adoc.get("map") or {}).items():
                if isinstance(info, dict):
                    _add(spu, info.get("skus"), info.get("names"))
    return merged


def fetch_spu_skus(page, spu_ids: list) -> dict:
    """批量拉取 SPU 下全部成员 SKU 及准确商品名（每批最多 40 个 SPU，1 次请求）。"""
    spus = sorted({int(x) for x in (spu_ids or []) if str(x or "").isdigit() and int(x) > 0})
    if not spus:
        return {}
    out: dict = {}
    for i in range(0, len(spus), 40):
        batch = spus[i:i + 40]
        payload = {
            "spuIds": batch, "businessType": 600000017, "campaignType": 153,
            "searchType": 2,
            "campaignInfoList": [{"campaignId": 0, "adGroupId": 0, "spuId": spu,
                                  "jointActivityId": None, "activityType": None}
                                 for spu in batch],
            "requestFrom": 0,
        }
        try:
            data = _post(page, MSA_FORBID_URL, payload).get("data") or {}
        except Exception:  # noqa: BLE001
            continue
        eff = data.get("spuEffectiveSkuMap") or {}
        details = data.get("skuDetailMap") or {}
        for spu in batch:
            skus = [str(x) for x in (eff.get(str(spu)) or eff.get(spu) or []) if str(x)]
            if not skus:
                continue
            names: dict = {}
            for sid in skus:
                v = details.get(str(sid)) or details.get(int(sid) if sid.isdigit() else sid) or {}
                nm = str(v.get("skuName") or v.get("name") or "").strip()
                if nm:
                    names[sid] = nm
            out[str(spu)] = {"skus": skus, "names": names}
    return out


def _sync_missing_spus(page, key: str, spu_ids: list) -> int:
    """补抓本地尚未缓存的 SPU→成员 SKU 映射（只抓缺的，落盘复用）。"""
    clean = sorted({str(x) for x in (spu_ids or []) if str(x or "").isdigit()})
    if not clean:
        return 0
    existing = load_spu_map([key])
    # 已有 >=2 个成员 SKU 或已经在 spu_map.json 里查过的 SPU 不重复拉
    own_doc = _read(spu_map_path(key), {"map": {}}) or {"map": {}}
    own_map = dict(own_doc.get("map") or {})
    missing = [s for s in clean if s not in own_map and len((existing.get(s) or {}).get("skus") or ()) <= 1]
    if not missing:
        return 0
    got = fetch_spu_skus(page, missing)
    if not got:
        return 0
    with _write_lock:
        cur = _read(spu_map_path(key), {"map": {}}) or {"map": {}}
        cmap = dict(cur.get("map") or {})
        cmap.update(got)
        _write(spu_map_path(key), {"updatedAt": settings.now_iso(), "map": cmap})
    return len(got)


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- 接口
def _post(page, url: str, payload):
    res = page.evaluate(_JS_POST, {"url": url, "payload": payload})
    if not isinstance(res, dict):
        raise RuntimeError(f"{url} -> 无效响应 {str(res)[:120]}")
    if res.get("status") != 200:
        raise RuntimeError(f"{url} -> HTTP {res.get('status')} {str(res.get('text'))[:160]}")
    d = json.loads(res.get("text") or "{}")
    if d.get("code") not in (1, 0):
        raise RuntimeError(f"{url} -> {json.dumps(d, ensure_ascii=False)[:200]}")
    return d


def _atoms(page, path: str, payload):
    return _post(page, "https://atoms-api.jd.com" + path, payload)


def _days(start: str, end: str):
    d0, d1 = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    cur = d0
    while cur <= d1:
        yield cur.isoformat()
        cur += dt.timedelta(days=1)


def query_signup_log(page, start: str, end: str, level: str = "activity",
                     window_days: int = 7, verbose=None):
    """按 7 天窗口拉操作日志（接口跨度大会静默截断）。"""
    url = "https://jzt-api.jd.com/logplatform/common/list/query"
    rows, seen, errors = [], set(), []
    win = dt.date.fromisoformat(start)
    end_d = dt.date.fromisoformat(end)
    while win <= end_d:
        wend = min(win + dt.timedelta(days=window_days - 1), end_d)
        page_no = 1
        while page_no <= 50:
            payload = {"btype": BTYPE, "pageSize": 100, "pageIndex": page_no, "type": level,
                       "beginTime": win.isoformat(), "endTime": wend.isoformat(),
                       "keywordId": "", "searchType": 1, "operator": "", "optContent": ""}
            try:
                d = _post(page, url, payload)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{win}~{wend} p{page_no}: {exc}")
                break
            body = d.get("data") or {}
            batch = body.get("data") or []
            for r in batch:
                k = "|".join(str(r.get(x)) for x in
                             ("optTime", "actionObjectId", "operationContent", "operationDetails"))
                if k in seen:
                    continue
                seen.add(k)
                rows.append(r)
            if len(batch) < 100 or len(rows) >= (body.get("count") or 0):
                break
            page_no += 1
            time.sleep(0.2)
        if verbose and rows:
            verbose(f"    操作日志 {win}~{wend}：累计 {len(rows)} 条")
        win = wend + dt.timedelta(days=1)
    return rows, errors


def parse_signups(rows: list, account: str, label: str) -> list:
    """把操作日志行拆成「一条报名 = 一行 SKU」。"""
    out = []
    for r in rows:
        det = str(r.get("operationDetails") or "")
        action = str(r.get("operationContent") or "")
        act_id = str(r.get("actionObjectId") or "").strip()
        act_name = str(r.get("actionObject") or "").strip()
        if not act_id:
            m = re.search(r"活动id[\[：:]\s*(\d+)", det)
            act_id = m.group(1) if m else ""
        official = "cps官方" in action or "官方活动" in action
        hits = []
        if official:
            hits = [(sku, {"commission": float(rate), "startDate": "", "endDate": "",
                           "serviceFee": None}) for sku, rate in _RE_OFFICIAL.findall(det)]
        if not hits:
            hits = [(sku, {"commission": float(comm), "startDate": s, "endDate": e,
                           "serviceFee": float(fee)})
                    for sku, comm, s, e, fee in _RE_CP.findall(det)]
        for sku, extra in hits:
            out.append({
                "key": f"{account}|{r.get('optTime')}|{act_id}|{sku}|{action}",
                "account": account,
                "accountLabel": label,
                "optTime": r.get("optTime") or "",
                "action": action,
                "official": official,
                "activityId": act_id,
                "activityName": act_name,
                "skuId": str(sku),
                "commission": extra["commission"],
                "startDate": extra["startDate"],
                "endDate": extra["endDate"],
                "serviceFee": extra["serviceFee"],
            })
    return out


def fetch_applied(page, verbose=None) -> list:
    items, page_no = [], 1
    while page_no <= 40:
        d = _atoms(page, "/union/cp/appliedActivities",
                   {"cpActId": "", "actStatus": 0, "pageIndex": page_no, "pageSize": 50,
                    "hasContact": False, "optSource": 1})
        body = d.get("data") or {}
        batch = body.get("data") or []
        items.extend(batch)
        total = int(body.get("total") or 0)
        if not batch or len(items) >= total:
            break
        page_no += 1
        time.sleep(0.2)
    if verbose:
        verbose(f"    已报名活动 {len(items)} 个")
    return items


def fetch_unions(page, ids: list) -> dict:
    ids = [int(x) for x in dict.fromkeys(ids) if x]
    out: dict = {}
    for i in range(0, len(ids), 20):
        batch = ids[i:i + 20]
        try:
            d = _atoms(page, "/union/cp/getUnionBaseInfo", batch)
            for u in d.get("data") or []:
                uid = str(u.get("unionId"))
                out.setdefault(uid, {}).update(
                    {k: u.get(k) for k in ("name", "pin", "imageUrl", "contact", "serviceTime")})
        except Exception:  # noqa: BLE001
            pass
        try:
            d = _atoms(page, "/union/cp/getUnionTalentBatch", batch)
            for u in d.get("data") or []:
                uid = str(u.get("unionId"))
                out.setdefault(uid, {}).update(
                    {k: u.get(k) for k in ("compositeScore", "unionGrade", "channelScore",
                                           "dealScore", "goodsServiceScore",
                                           "orderCountStar", "gmvStar", "buyRate")})
        except Exception:  # noqa: BLE001
            pass
    return out


def _paged(page, path: str, base: dict, page_no: int = 1, page_size: int = 100,
           max_pages: int = 30) -> list:
    rows = []
    for i in range(max_pages):
        p = dict(base)
        p["pageNo"] = page_no + i
        p["pageSize"] = page_size
        d = _atoms(page, path, p)
        body = d.get("data") or {}
        batch = body.get("data") or []
        rows.extend(batch)
        total = int(body.get("total") or 0)
        if not batch or len(rows) >= total:
            break
        time.sleep(0.15)
    return rows


def fetch_perf_day(page, day: str) -> dict:
    """并发拉取某天团长诊断（summary / cpUnionAnalysis / skuAnalysis 首屏 Promise.all）。"""
    base = {"startDate": day, "endDate": day}
    p1 = {"startDate": day, "endDate": day, "pageNo": 1, "pageSize": 100}
    reqs = [
        {"url": "https://atoms-api.jd.com/union/cp/actReport/summary", "payload": base},
        {"url": "https://atoms-api.jd.com/union/cp/actReport/cpUnionAnalysis", "payload": p1},
        {"url": "https://atoms-api.jd.com/union/cp/actReport/skuAnalysis", "payload": p1},
    ]
    res_list = page.evaluate(_JS_POST_BATCH, reqs)
    if not isinstance(res_list, list) or len(res_list) != 3:
        raise RuntimeError(f"actReport 并发返回异常: {str(res_list)[:160]}")

    def _parse(res, label):
        if not isinstance(res, dict) or res.get("status") != 200:
            raise RuntimeError(f"{label} -> HTTP {res.get('status') if isinstance(res, dict) else res}")
        d = json.loads(res.get("text") or "{}")
        if d.get("code") not in (1, 0):
            raise RuntimeError(f"{label} -> {json.dumps(d, ensure_ascii=False)[:180]}")
        return d.get("data") or {}

    summ = _parse(res_list[0], "summary")
    cp_body = _parse(res_list[1], "cpUnionAnalysis")
    sku_body = _parse(res_list[2], "skuAnalysis")
    cp = list(cp_body.get("data") or [])
    if int(cp_body.get("total") or 0) > len(cp) and cp:
        cp.extend(_paged(page, "/union/cp/actReport/cpUnionAnalysis", base, page_no=2))
    sku = list(sku_body.get("data") or [])
    if int(sku_body.get("total") or 0) > len(sku) and sku:
        sku.extend(_paged(page, "/union/cp/actReport/skuAnalysis", base, page_no=2))
    return {"date": day, "fetchedAt": settings.now_iso(), "summary": summ, "cp": cp, "sku": sku}


# ---------------------------------------------------------------- 数据看板 · 团长招商计划（SKU 级）
# 数据看板 → 计划数据 → 团长招商计划（planType=7）：
#   POST /union/dataBoard/planList            计划（planId 即团长活动 ID）
#   POST /union/dataBoard/orderData           区间汇总，可带 planId / skuId
#   POST /union/dataBoard/targetCompare       按天明细，可带 planId / skuId（支持 90 天以上区间）
#   POST /union/dataBoard/qualityGoodsTop     区间 TOP 商品（SKU 级），可带 planId；realTime=true 为今日实时
# 这里落一份按账号的 SKU 日明细缓存，供 /activity「商品效果」按真实 SKU 展示（不再按 SPU 合并）。
DB_PLAN_TYPE_CP = 7
DB_SKU_SCHEMA = 1
DB_SKU_WINDOW_DAYS = 90
DB_DAY_FIELDS = ("clicks", "uv", "orderCnt", "orderClicksCvr", "orderGmv",
                 "preCommAmount", "preCommRate", "fiOrderCnt", "fiOrderGmv",
                 "payCommAmount", "payCommRate", "roi")


def db_sku_path(key: str) -> Path:
    return acct_dir(key) / "db_sku.json"


def _db_trim_day(row: dict) -> dict:
    return {k: row.get(k) for k in DB_DAY_FIELDS if k in row}


def signup_skus_in_range(rows: list, start: str, end: str) -> list[str]:
    """报名记录里在 [start, end] 有生效期的团长活动 SKU（去重）。"""
    out: set = set()
    for r in rows or []:
        if r.get("official"):
            continue
        s0 = str(r.get("startDate") or "")
        e0 = str(r.get("endDate") or "")
        if not (s0 or e0):
            continue
        if s0 <= end and (e0 or "9999-99-99") >= start:
            sid = str(r.get("skuId") or "").strip()
            if sid:
                out.add(sid)
    return sorted(out)


def fetch_db_sku_days(page, sku_ids: list, start: str, end: str,
                      batch_size: int = 5, delay: float = 0.25,
                      verbose=None) -> dict:
    """并发分批拉取各 SKU 的团长招商计划日指标（targetCompare）。"""
    clean = [str(x).strip() for x in dict.fromkeys(sku_ids or []) if str(x or "").strip()]
    out: dict = {}
    errors: list = []
    url = "https://atoms-api.jd.com/union/dataBoard/targetCompare?requestFrom=0"
    for i in range(0, len(clean), max(int(batch_size), 1)):
        batch = clean[i:i + max(int(batch_size), 1)]
        reqs = [{
            "url": url,
            "payload": {
                "startDate": start, "endDate": end, "planType": DB_PLAN_TYPE_CP,
                "planId": None, "skuId": int(sid) if sid.isdigit() else sid,
                "realTime": False,
            },
        } for sid in batch]
        try:
            res_list = page.evaluate(_JS_POST_BATCH, reqs)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"batch {batch[0]}..{batch[-1]}: {exc}")
            continue
        if not isinstance(res_list, list):
            errors.append(f"batch {batch[0]}..{batch[-1]}: 无效响应")
            continue
        for sid, res in zip(batch, res_list):
            if not isinstance(res, dict) or res.get("status") != 200:
                errors.append(f"{sid}: HTTP {res.get('status') if isinstance(res, dict) else res}")
                continue
            try:
                d = json.loads(res.get("text") or "{}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{sid}: {exc}")
                continue
            if d.get("code") not in (1, 0):
                errors.append(f"{sid}: {json.dumps(d, ensure_ascii=False)[:120]}")
                continue
            days: dict = {}
            for row in d.get("data") or []:
                day = str(row.get("date") or "").strip()
                if day:
                    days[day] = _db_trim_day(row)
            if days:
                out[sid] = days
        if verbose and i + batch_size < len(clean):
            verbose(f"    数据看板 SKU {min(i + batch_size, len(clean))}/{len(clean)}")
        if delay and i + batch_size < len(clean):
            time.sleep(delay)
    return {"skus": out, "errors": errors[:10]}


def sync_db_skus(page, key: str, sku_ids: list, start: str, end: str,
                 names: dict | None = None, verbose=None) -> dict:
    """拉取并合并数据看板 SKU 日指标到 acct_dir/db_sku.json。"""
    got = fetch_db_sku_days(page, sku_ids, start, end, verbose=verbose)
    skus_new = got.get("skus") or {}
    path = db_sku_path(key)
    with _write_lock:
        doc = _read(path, {}) or {}
        skus = dict(doc.get("skus") or {})
        for sid, days in skus_new.items():
            cur = dict((skus.get(sid) or {}).get("days") or {})
            cur.update(days)
            keep_days = sorted(cur.keys())[-DB_SKU_WINDOW_DAYS:]
            nm = ((names or {}).get(sid) or (skus.get(sid) or {}).get("name") or "")
            skus[sid] = {"days": {d: cur[d] for d in keep_days},
                         "name": nm, "updatedAt": settings.now_iso()}
        doc.update({
            "schema": DB_SKU_SCHEMA,
            "updatedAt": settings.now_iso(),
            "daysStart": min(str(doc.get("daysStart") or start), start),
            "daysEnd": end,
            "skus": skus,
        })
        _write(path, doc)
    return {"skus": len(skus_new),
            "days": sum(len(v or {}) for v in skus_new.values()),
            "errors": got.get("errors") or []}


def fetch_db_realtime_top(page, day: str) -> dict:
    """数据看板·团长招商计划今日实时 TOP 商品（真实 SKU 级）。"""
    d = _post(page, "https://atoms-api.jd.com/union/dataBoard/qualityGoodsTop?requestFrom=0", {
        "startDate": day, "endDate": day, "planType": DB_PLAN_TYPE_CP,
        "planId": None, "realTime": True, "sort": 2,
    })
    keys = ("skuId", "skuName", "clicks", "orderCnt", "orderGmv",
            "fiOrderCnt", "fiOrderGmv", "orderNewCustomerCnt", "finishNewCustomerCnt")
    rows = [{k: r.get(k) for k in keys if k in r} for r in (d.get("data") or [])][:50]
    return {"date": day, "fetchedAt": settings.now_iso(), "rows": rows}


def save_db_realtime(key: str, data: dict) -> None:
    path = db_sku_path(key)
    with _write_lock:
        doc = _read(path, {}) or {}
        doc.update({"schema": DB_SKU_SCHEMA, "realtime": data})
        _write(path, doc)


def load_db_sku(keys: list, start: str, end: str) -> dict:
    """读取数据看板 SKU 级缓存：区间内日明细 + 今日实时 TOP。"""
    out: dict = {"days": {}, "realtime": {}}
    for key in keys:
        doc = _read(db_sku_path(key), {}) or {}
        sk_out: dict = {}
        for sid, info in (doc.get("skus") or {}).items():
            days = {str(d): row for d, row in ((info or {}).get("days") or {}).items()
                    if start <= str(d) <= end}
            if days:
                sk_out[str(sid)] = {"days": days, "name": (info or {}).get("name") or ""}
        out["days"][key] = sk_out
        rt = doc.get("realtime")
        if isinstance(rt, dict):
            out["realtime"][key] = rt
    return out


# ---------------------------------------------------------------- 数据看板 · 常规推广（全店/单品，仅记录查看）
# 数据看板「基础数据」= 全店推广(planType=1) + 团长招商计划(planType=7) + 单品计划(planType=12)。
# 这里把非团长的常规低佣金渠道（1/12）单独缓存到 db_regular.json，只供「常规推广」页签记录/筛选查看，
# 不并入团长招商活动口径，也不参与团长 ROI / 优化规则。
DB_REGULAR_PLAN_TYPES = (1, 12)
DB_REGULAR_LABELS = {1: "全店推广", 12: "单品计划"}


def db_regular_path(key: str) -> Path:
    return acct_dir(key) / "db_regular.json"


def _dbv(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _db_row_any(row: dict) -> bool:
    return any(_dbv(row.get(k)) for k in ("clicks", "uv", "orderCnt", "orderGmv",
                                          "preCommAmount", "fiOrderCnt", "fiOrderGmv",
                                          "payCommAmount"))


def _db_day_has_data(doc: dict, day: str) -> bool:
    """看板 SKU 日缓存里某天是否有任意非 0 指标。"""
    for info in (doc.get("skus") or {}).values():
        row = ((info or {}).get("days") or {}).get(day)
        if isinstance(row, dict) and _db_row_any(row):
            return True
    return False


def _parse_batch_json(res) -> dict | None:
    if not isinstance(res, dict) or res.get("status") != 200:
        return None
    try:
        d = json.loads(res.get("text") or "{}")
    except Exception:  # noqa: BLE001
        return None
    if d.get("code") not in (1, 0):
        return None
    return d


def fetch_db_plan_days_batch(page, plan_types, start: str, end: str) -> dict:
    """按计划类型拉取分日汇总（targetCompare 不带 skuId）。"""
    url = "https://atoms-api.jd.com/union/dataBoard/targetCompare?requestFrom=0"
    reqs = [{"url": url, "payload": {
        "startDate": start, "endDate": end, "planType": pt,
        "planId": None, "realTime": False,
    }} for pt in plan_types]
    res_list = page.evaluate(_JS_POST_BATCH, reqs) if reqs else []
    out: dict = {}
    for pt, res in zip(plan_types, res_list or []):
        d = _parse_batch_json(res) or {}
        days = {}
        for row in d.get("data") or []:
            day = str(row.get("date") or "").strip()
            if day:
                days[day] = _db_trim_day(row)
        out[str(pt)] = days
    return out


def sync_db_regular(page, key: str, start: str, end: str, verbose=None) -> dict:
    """同步常规推广（全店推广/单品计划）分日汇总到 db_regular.json。

    SKU 级明细不再逐 SKU 调数据看板（会触发 -3010 频率限制），
    而是复用订单明细抓取时同步落盘的 orders/<day>.json["regular"]。
    """
    plans = fetch_db_plan_days_batch(page, DB_REGULAR_PLAN_TYPES, start, end)
    path = db_regular_path(key)
    with _write_lock:
        doc = _read(path, {}) or {}
        summary = {str(pt): dict((doc.get("summary") or {}).get(str(pt)) or {})
                   for pt in DB_REGULAR_PLAN_TYPES}
        for pt, days in plans.items():
            cur = summary.setdefault(pt, {})
            cur.update(days)
            keep = sorted(cur.keys())[-DB_SKU_WINDOW_DAYS:]
            summary[pt] = {d: cur[d] for d in keep}
        doc.update({
            "schema": DB_SKU_SCHEMA,
            "updatedAt": settings.now_iso(),
            "daysStart": min(str(doc.get("daysStart") or start), start),
            "daysEnd": end,
            "summary": summary,
        })
        doc.pop("skus", None)
        _write(path, doc)
    return {"plans": len(plans), "days": sum(len(v or {}) for v in plans.values())}


def fetch_db_regular_realtime(page, day: str) -> dict:
    """常规推广今日实时：各计划类型汇总 + 各渠道 TOP 商品（SKU 级）。"""
    od_url = "https://atoms-api.jd.com/union/dataBoard/orderData?requestFrom=0"
    top_url = "https://atoms-api.jd.com/union/dataBoard/qualityGoodsTop?requestFrom=0"
    reqs = []
    for pt in DB_REGULAR_PLAN_TYPES:
        reqs.append({"url": od_url, "payload": {
            "startDate": day, "endDate": day, "planType": pt,
            "planId": None, "realTime": True,
        }})
    for pt in DB_REGULAR_PLAN_TYPES:
        reqs.append({"url": top_url, "payload": {
            "startDate": day, "endDate": day, "planType": pt,
            "planId": None, "realTime": True, "sort": 2,
        }})
    res_list = page.evaluate(_JS_POST_BATCH, reqs)
    if not isinstance(res_list, list) or len(res_list) != len(reqs):
        raise RuntimeError(f"常规推广实时返回异常: {str(res_list)[:160]}")
    plans: dict = {}
    for pt, res in zip(DB_REGULAR_PLAN_TYPES, res_list[:2]):
        d = _parse_batch_json(res) or {}
        plans[str(pt)] = _db_trim_day(d.get("data") or {})
    keys = ("skuId", "skuName", "clicks", "orderCnt", "orderGmv",
            "fiOrderCnt", "fiOrderGmv")
    rows = []
    for pt, res in zip(DB_REGULAR_PLAN_TYPES, res_list[2:]):
        d = _parse_batch_json(res) or {}
        for r in (d.get("data") or [])[:20]:
            row = {k: r.get(k) for k in keys if k in r}
            row["planType"] = pt
            rows.append(row)
    return {"date": day, "fetchedAt": settings.now_iso(), "plans": plans, "rows": rows}


def save_db_regular_realtime(key: str, data: dict) -> None:
    path = db_regular_path(key)
    with _write_lock:
        doc = _read(path, {}) or {}
        doc.update({"schema": DB_SKU_SCHEMA, "realtime": data})
        _write(path, doc)


def load_db_regular(keys: list, start: str, end: str) -> dict:
    """读取常规推广缓存（仅记录查看）：区间内计划类型汇总日数据 + 今日实时。"""
    out: dict = {}
    for key in keys:
        doc = _read(db_regular_path(key), {}) or {}
        plans: dict = {}
        for pt, dmap in (doc.get("summary") or {}).items():
            days = {str(d): row for d, row in (dmap or {}).items()
                    if start <= str(d) <= end}
            if days:
                plans[str(pt)] = days
        out[key] = {
            "plans": plans,
            "realtime": doc.get("realtime") if isinstance(doc.get("realtime"), dict) else {},
            "updatedAt": str(doc.get("updatedAt") or ""),
        }
    return out


def load_regular_orders(keys: list, start: str, end: str) -> dict:
    """从本地订单明细缓存汇总常规推广（全店/单品）SKU 级数据（按下单日）。

    返回 {key: {planType: {skuId: {name, orders, qty, gmv, fee, days: set, planName}}}}，
    另附 coverage 用于提示区间内哪些天还没有常规渠道明细。
    """
    expected = list(_days(start, end))
    out: dict = {"accounts": {}, "coverage": {}}
    for key in keys:
        acc_out: dict = {}
        covered: set = set()
        for day in expected:
            p = acct_dir(key) / "orders" / f"{day}.json"
            if not p.exists():
                continue
            d = _read(p, None) or {}
            if not isinstance(d, dict):
                continue
            reg = d.get("regular")
            if not isinstance(reg, dict):
                continue
            covered.add(day)
            for pt, smap in reg.items():
                pt = str(pt)
                if pt not in ("1", "12"):
                    continue
                for sid, sk in (smap or {}).items():
                    sid = str(sid)
                    e = acc_out.setdefault(pt, {}).setdefault(sid, {
                        "name": str((sk or {}).get("name") or ""),
                        "planName": str((sk or {}).get("planName") or ""),
                        "orders": 0, "qty": 0, "gmv": 0.0, "fee": 0.0, "days": set(),
                    })
                    e["orders"] += int(_dbv((sk or {}).get("orders")))
                    e["qty"] += int(_dbv((sk or {}).get("qty")))
                    e["gmv"] += _dbv((sk or {}).get("gmv"))
                    e["fee"] += (_dbv((sk or {}).get("cosFee"))
                                 + _dbv((sk or {}).get("cpFee"))
                                 + _dbv((sk or {}).get("platformFee")))
                    e["days"].add(day)
                    nm = str((sk or {}).get("name") or "").strip()
                    if nm and not e["name"]:
                        e["name"] = nm
        out["accounts"][key] = acc_out
        out["coverage"][key] = {"covered": sorted(covered), "expected": expected}
    return out


# ---------------------------------------------------------------- 订单明细（活动维度）
# 团长诊断只按团长/商品汇总，没有活动维度；订单明细里每单带 cpActId，
# 按它汇总才能拿到「这个活动自己的订单/GMV/佣金」，这是活动视图的数据来源。
ORDER_URL = "https://atoms-api.jd.com/union/pop/report/detail/orders?requestFrom=0"
ORDER_PAGE = "https://jzt.jd.com/jtk/#/order-detail"
# 订单明细缓存口径版本：v3 起 GMV 取计佣成交额 cosPrice、按 (orderId, skuId) 去重、保留全部 isValid=1 有效单（与 CPS 数据看板同口径）
ORDER_SCHEMA = 3
# CPS 花费（数据看板 → 付款佣金）按「订单完成时间」统计；订单明细用完成日筛选后，
# 逐单 totalCosFee = 佣金 + 团长服务费 + 京东平台技术服务费，与 payCommAmount 完全一致。
CPS_BASIS = "finishTime"
_ORDER_BASE = {
    "startDate": "", "endDate": "", "startCptDay": None, "endCptDay": None,
    "sourceEmt": None, "isValid": 1, "pageIndex": 1, "pageSize": 100,
    "orderTimeFlag": 1, "cptTimeFlag": 0, "taskId": None, "contentId": None,
    "selectType": 0, "actType": 0, "orderId": "", "orderState": None,
    "deliveryModeType": 1,
}


def fetch_order_day(page, day: str, max_pages: int = 30) -> dict:
    """拉某天的订单明细，只保留有效订单且属于团长活动的，按活动 → 商品汇总。

    这个接口的几个坑（实测）：
      * 第 1 页偶发空包（会话没挂稳），要重试，且空包时 total 可能是 0 而不是 None；
      * 单次查询超过约 20 页会被限流（后续页一直空），所以按天拉、页间隔 1 秒；
      * total 有时返回 0，这时以“最后一页不足 100 条”判定抓完。
    """
    rows, page_no, total, retry = [], 1, None, 0
    seen = set()
    complete = False
    while page_no <= max_pages:
        payload = dict(_ORDER_BASE, startDate=day, endDate=day, pageIndex=page_no)
        d = _post(page, ORDER_URL, payload)
        body = d.get("content") or d.get("data") or {}
        batch = body.get("data") or []
        t = body.get("total")
        if t is not None:
            try:
                total = int(t)
            except (TypeError, ValueError):
                pass
        if not batch:
            # 首页且服务端明确返回 total=0：最多复检 1 次（防偶发空包），确认仍为 0 单即视为完整
            if page_no == 1 and total == 0:
                if retry < 1:
                    time.sleep(2.5)
                    retry += 1
                    continue
                complete = True
                break
            # 非 0 单时的空包多半是「刚拉完一个几百单的大日子，被限流了」，按 3/8/18 秒退避重试
            if retry < 3:
                time.sleep((3, 8, 18)[retry])
                retry += 1
                continue
            break
        retry = 0
        for r in batch:
            k = (r.get("orderId"), r.get("skuId"))
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
        if total and len(rows) >= total:
            complete = True
            break
        if len(batch) < 100:
            complete = True
            break
        page_no += 1
        time.sleep(random.uniform(0.8, 1.5))
    acts: dict = {}
    regular: dict = {}
    for r in rows:
        try:
            if int(r.get("isValid") or 0) != 1:
                continue
            aid_num = int(r.get("cpActId") or 0)
            ptype = str(r.get("planType") or "").strip()
            # 非团长常规渠道：全店推广(1) / 单品计划(12)，cpActId=0
            is_regular = (aid_num == 0 and ptype in ("1", "12"))
            if aid_num == 0 and not is_regular:
                continue
            aid = str(aid_num)
            sid = str(r.get("skuId") or "")
            qty = int(r.get("skuCount") or 0)
            cosfee = float(r.get("cosFee") or 0)
            cpfee = float(r.get("cpFee") or 0)
            pfee = float(r.get("platformServiceFee") or 0)
            if r.get("cosPrice") is not None:
                gmv = float(r.get("cosPrice") or 0)
            else:
                gmv = float(r.get("skuPrice") or 0) * max(qty, 1)
        except (TypeError, ValueError):
            continue
        if is_regular:
            sk = regular.setdefault(ptype, {}).setdefault(sid, {
                "name": str(r.get("skuName") or sid), "orders": 0, "qty": 0,
                "gmv": 0.0, "cosFee": 0.0, "cpFee": 0.0, "platformFee": 0.0,
                "planName": str(r.get("planName") or ""),
            })
            sk["orders"] += 1
            sk["qty"] += qty
            sk["gmv"] += gmv
            sk["cosFee"] += cosfee
            sk["cpFee"] += cpfee
            sk["platformFee"] += pfee
            continue
        name = str(r.get("cpActName") or r.get("actName") or r.get("planName") or aid)
        e = acts.setdefault(aid, {"actName": name, "orders": 0, "qty": 0, "gmv": 0.0,
                                  "cosFee": 0.0, "cpFee": 0.0, "platformFee": 0.0, "skus": {}})
        e["orders"] += 1
        e["qty"] += qty
        e["gmv"] += gmv
        e["cosFee"] += cosfee
        e["cpFee"] += cpfee
        e["platformFee"] += pfee
        sk = e["skus"].setdefault(sid, {"name": str(r.get("skuName") or sid), "orders": 0,
                                        "qty": 0, "gmv": 0.0, "cosFee": 0.0, "cpFee": 0.0,
                                        "platformFee": 0.0})
        sk["orders"] += 1
        sk["qty"] += qty
        sk["gmv"] += gmv
        sk["cosFee"] += cosfee
        sk["cpFee"] += cpfee
        sk["platformFee"] += pfee
    for a in acts.values():
        for k in ("gmv", "cosFee", "cpFee", "platformFee"):
            a[k] = round(float(a[k]), 2)
        for sk in a["skus"].values():
            for k in ("gmv", "cosFee", "cpFee", "platformFee"):
                sk[k] = round(float(sk[k]), 2)
    for smap in regular.values():
        for sk in smap.values():
            for k in ("gmv", "cosFee", "cpFee", "platformFee"):
                sk[k] = round(float(sk[k]), 2)
    return {"date": day, "schema": ORDER_SCHEMA, "fetchedAt": settings.now_iso(),
            "total": len(rows), "expected": total or None, "complete": complete,
            "acts": acts, "regular": regular}


# ---------------------------------------------------------------- CPS 按天（完成日）
def cps_day_path(key: str, day: str) -> Path:
    return acct_dir(key) / "cpsdays" / f"{day}.json"


def _fee_of(row: dict) -> float:
    """一单的 CPS 费用：优先 totalCosFee，缺失时用三项相加兜底。"""
    if row.get("totalCosFee") is not None:
        try:
            return float(row.get("totalCosFee") or 0)
        except (TypeError, ValueError):
            pass
    total = 0.0
    for k in ("cosFee", "cpFee", "platformServiceFee"):
        try:
            total += float(row.get(k) or 0)
        except (TypeError, ValueError):
            pass
    return total


def fetch_cps_day(page, day: str, max_pages: int = 60) -> dict:
    """拉某天「订单完成」的全部有效订单，按 SKU 汇总 CPS 费用。

    注意：这是**京东联盟订单明细**（全渠道：团长活动 + 官方活动 + 其他联盟推广，
    不按 cpActId 过滤），不是「团长活动」口径。把 CPS 花费理解成团长活动合计会少算。

    口径与京准通「数据看板 → 商品数据」的付款佣金完全一致：
      * 订单明细按**完成日**（cptTimeFlag=1 + startCptDay/endCptDay）查询；
      * 取每单 totalCosFee（佣金 + 团长服务费 + 平台技术服务费）；
      * 只统计有效订单（isValid=1）。
    这样一次分页抓取即可覆盖当天所有 SKU，不必再逐个 SKU 请求 orderData。
    """
    rows, page_no, total, retry = [], 1, None, 0
    seen: set = set()
    complete = False
    while page_no <= max_pages:
        payload = dict(_ORDER_BASE, startDate=None, endDate=None,
                       startCptDay=day, endCptDay=day, orderTimeFlag=0,
                       cptTimeFlag=1, isValid=1, pageIndex=page_no)
        d = _post(page, ORDER_URL, payload)
        body = d.get("content") or d.get("data") or {}
        batch = body.get("data") or []
        if body.get("total") is not None:
            total = int(body.get("total") or 0)
        if not batch:
            # 与订单明细页相同的坑：首页偶发空包 / 单次超过约 20 页被限流
            if retry < 3:
                retry += 1
                time.sleep(2)
                continue
            if total == 0 and page_no == 1:
                complete = True          # 这一天确实没有完成订单
            break
        retry = 0
        for r in batch:
            k = (r.get("orderId"), r.get("skuId"))
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
        if total and len(rows) >= total:
            complete = True
            break
        if len(batch) < 100:
            complete = True
            break
        page_no += 1
        time.sleep(0.7)

    skus: dict = {}
    for r in rows:
        try:
            if int(r.get("isValid") or 1) != 1:
                continue
        except (TypeError, ValueError):
            continue
        sid = str(r.get("skuId") or "").strip()
        if not sid:
            continue
        fee = _fee_of(r)
        e = skus.setdefault(sid, {"skuId": int(sid) if sid.isdigit() else sid,
                                  "name": str(r.get("skuName") or ""),
                                  "fee": 0.0, "cosFee": 0.0, "cpFee": 0.0,
                                  "platformFee": 0.0, "orders": 0})
        e["fee"] += fee
        for src, dst in (("cosFee", "cosFee"), ("cpFee", "cpFee"),
                         ("platformServiceFee", "platformFee")):
            try:
                e[dst] += float(r.get(src) or 0)
            except (TypeError, ValueError):
                pass
        e["orders"] += 1
        if not e["name"] and r.get("skuName"):
            e["name"] = str(r.get("skuName"))

    for e in skus.values():
        for k in ("fee", "cosFee", "cpFee", "platformFee"):
            e[k] = round(float(e[k]), 2)
    return {"date": day, "basis": CPS_BASIS, "source": "order-detail",
            "fetchedAt": settings.now_iso(), "orders": len(rows),
            "expected": total, "complete": complete,
            "total": round(sum(float(e["fee"]) for e in skus.values()), 2),
            "skus": skus}


def cps_day_good(key: str, day: str) -> bool:
    """该账号这一天的 CPS 日缓存是否可用（完整抓到过，且当天已经结束）。

    当天还在结算，抓到的「完成订单」只会越来越多；把当天当完整缓存会把
    半天的数据冻住。所以只承认 < 今天的日期。
    """
    if str(day) >= settings.today().isoformat():
        return False
    p = cps_day_path(key, day)
    if not p.exists():
        return False
    d = _read(p, {}) or {}
    return bool(d.get("complete")) and str(d.get("date") or "") == day


def cps_payload(key: str, start: str, end: str) -> dict | None:
    """用按天缓存拼出任意区间的 CPS 花费；缺任意一天都返回 None（不拿估算顶替）。"""
    days = list(_days(start, end))
    if not days:
        return None
    today = settings.today().isoformat()
    skus: dict = {}
    daily: list = []
    latest = 0.0
    for day in days:
        p = cps_day_path(key, day)
        d = _read(p, None)
        if (day >= today or not d or not d.get("complete")
                or str(d.get("date") or "") != day):
            return None
        try:
            latest = max(latest, p.stat().st_mtime)
        except OSError:
            pass
        daily.append({"date": day,
                      "payCommAmount": round(float(d.get("total") or 0), 2),
                      "fiOrderCnt": int(d.get("orders") or 0),
                      "orderCnt": int(d.get("orders") or 0)})
        for sid, s in (d.get("skus") or {}).items():
            sid = str(sid)
            e = skus.setdefault(sid, {
                "skuId": int(sid) if sid.isdigit() else sid, "itemName": "",
                "fee": 0.0, "orders": 0})
            e["fee"] += float(s.get("fee") or 0)
            e["orders"] += int(s.get("orders") or 0)
            if not e["itemName"] and s.get("name"):
                e["itemName"] = str(s.get("name"))
    rows = []
    for e in skus.values():
        name = e["itemName"]
        rows.append({"skuId": e["skuId"], "itemName": name,
                     "category": catalog.category_of(name),
                     "payCommAmount": round(e["fee"], 2),
                     "payCommRate": None, "preCommAmount": None, "preCommRate": None,
                     "clicks": None, "uv": None, "orderCnt": None, "orderCvr": None,
                     "orderGmv": None, "payOrderCnt": None,
                     "fiOrderCnt": e["orders"], "fiOrderGmv": None,
                     "orderUserCnt": None, "roi": None})
    rows.sort(key=lambda r: -(r.get("payCommAmount") or 0))
    total = round(sum(float(r["payCommAmount"]) for r in rows), 2)
    return {"jobId": f"cpsdays-{key}-{start}_{end}", "mode": "cps", "account": key,
            "accountLabel": settings.get_account(key).get("label") or key,
            "start": start, "end": end, "rows": rows, "daily": daily,
            "source": "activity_orders",
            "sourceLabel": "京东联盟 · 订单明细（完成日口径，全部 CPS 渠道）",
            "days": len(days), "target": f"cps:{key}:{start}_{end}",
            "noSpend": total == 0, "total": total,
            "finishedAt": settings.now_iso(),
            "savedAt": (time.strftime("%Y-%m-%d %H:%M", time.localtime(latest))
                        if latest else None)}


def cps_day_info(key: str, day: str) -> dict | None:
    """某账号某天的 CPS 日缓存摘要（total / orders / skus / savedAt）。

    只读文件、不发请求；缓存文件不存在或日期对不上时返回 None。
    是否「可用」（complete 且当天已结束）由调用方拿 complete + cps_day_good 判断。
    """
    p = cps_day_path(key, day)
    d = _read(p, None)
    if not isinstance(d, dict) or str(d.get("date") or "") != day:
        return None
    try:
        saved = time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))
    except OSError:
        saved = None
    return {"date": day,
            "total": round(float(d.get("total") or 0), 2),
            "orders": int(d.get("orders") or 0),
            "skus": len(d.get("skus") or {}),
            "complete": bool(d.get("complete")),
            "savedAt": saved}


def cps_days_summary(key: str, start: str, end: str) -> dict:
    """按天汇总区间内的 CPS 花费（完成日口径），给 ERP 广告利润 / 月度利润直接读。

    与 cps_payload 的区别：缺天不返回 None，而是把缺的日期摊开成 missing / pending，
    调用方能按「已覆盖的天」先出数、把缺口标出来——ERP 的广告利润就是这么用的。
    当天（今天）还在结算，算 pending 不算缺。
    """
    today = settings.today().isoformat()
    daily: list[dict] = []
    saved_at = None
    for day in _days(start, end):
        info = cps_day_info(key, day)
        good = bool(info and info["complete"] and day < today)
        if good and info.get("savedAt"):
            saved_at = max(saved_at or "", str(info["savedAt"]))
        daily.append({"date": day, "good": good,
                      "total": info["total"] if good else None})
    covered = [d for d in daily if d["good"]]
    # 连续的「可用天」合成段：ERP 拼区间时按段算金额，断一天就分成两段
    runs: list[dict] = []
    run: dict | None = None
    for d in daily:
        if d["good"]:
            if run is None:
                run = {"start": d["date"], "end": d["date"], "days": 0, "total": 0.0}
            run["end"] = d["date"]
            run["days"] += 1
            run["total"] = round(float(run["total"]) + float(d["total"] or 0), 2)
            continue
        if run is not None:
            runs.append(run)
            run = None
    if run is not None:
        runs.append(run)
    return {"key": key,
            "label": settings.get_account(key).get("label") or key,
            "days": len(daily),
            "covered_days": len(covered),
            "total": round(sum(float(d["total"] or 0) for d in covered), 2),
            "savedAt": saved_at,
            "missing": [d["date"] for d in daily
                        if not d["good"] and d["date"] < today],
            "pending": [d["date"] for d in daily if d["date"] >= today],
            "runs": runs,
            "daily": daily}


def fetch_cps_into_cache(page, key: str, start: str, end: str,
                         on_progress=None) -> dict | None:
    """借一个已打开的京准通页面，把区间内缺失的 CPS 按天缓存补齐。

    只补缺的天；已经完整抓过的日期直接跳过。全部齐了才返回区间结果，
    否则返回 None（已抓到的天仍然落盘，下次只补剩下的）。
    """
    if not settings.CPS_DAYS_ENABLED:
        return None
    today = settings.today().isoformat()
    need = [d for d in _days(start, end) if d < today and not cps_day_good(key, d)]
    if not need:
        return cps_payload(key, start, end)
    try:
        if "order-detail" not in (page.url or ""):
            page.goto(ORDER_PAGE, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(12000)
    except Exception:  # noqa: BLE001
        return None

    # 连续翻十几天的订单，中途常被限流（某天开始一直返回空页）。先整段跑一遍，
    # 失败的日期收集起来，重载页面后再补一轮；还不行的留到下次，不阻塞其它天。
    pending = list(need)
    for _pass in range(2):
        if not pending:
            break
        still: list = []
        for day in pending:
            got = None
            for _attempt in range(2):
                try:
                    got = fetch_cps_day(page, day)
                except Exception as exc:  # noqa: BLE001
                    got = None
                    if on_progress:
                        on_progress(f"{day} 取数失败（{type(exc).__name__}），重试…")
                if got and got.get("complete"):
                    break
                try:
                    page.reload()
                    page.wait_for_timeout(9000)
                except Exception:  # noqa: BLE001
                    pass
            if got and got.get("complete"):
                _write(cps_day_path(key, day), got)
                if on_progress:
                    on_progress(f"{day} 完成 {got['total']:,.2f} 元（{got['orders']} 单）")
            else:
                still.append(day)
            time.sleep(2)
        pending = still
        if pending:
            try:
                page.reload()
                page.wait_for_timeout(9000)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(3)
    return cps_payload(key, start, end) if not pending else None


# ---------------------------------------------------------------- 合并落盘
def _merge_signups(key: str, fresh: list) -> dict:
    path = acct_dir(key) / "signups.json"
    with _write_lock:
        old = _read(path, {"rows": []})
        merged = {r.get("key"): r for r in (old.get("rows") or []) if r.get("key")}
        for r in fresh:
            prev = merged.get(r["key"]) or {}
            # 用新抓的字段覆盖，但不用空值抹掉之前已经解析出的团长/活动期
            row = dict(prev)
            row.update({k: v for k, v in r.items() if v not in (None, "")})
            merged[r["key"]] = row
        rows = sorted(merged.values(), key=lambda r: r.get("optTime") or "", reverse=True)
        _write(path, {"updatedAt": settings.now_iso(), "rows": rows})
    return {"rows": rows, "added": max(len(rows) - len(old.get("rows") or []), 0)}


def _merge_activities(key: str, applied: list, unions: dict) -> dict:
    path = acct_dir(key) / "activities.json"
    with _write_lock:
        old = _read(path, {"items": {}, "unions": {}})
        items = dict(old.get("items") or {})
        seen = set()
        for a in applied:
            aid = str(a.get("cpActId") or "")
            if not aid:
                continue
            seen.add(aid)
            prev = items.get(aid) or {}
            item = {
                "activityId": aid,
                "title": a.get("title"),
                "cpUnionId": str(a.get("cpUnionId") or ""),
                "startTime": a.get("startTime"),
                "endTime": a.get("endTime"),
                "actStatus": a.get("actStatus"),
                "status": a.get("status"),
                "appliedGoodsCnt": a.get("appliedGoodsCnt"),
                "passGoodsCnt": a.get("passGoodsCnt"),
                "commissionRateMin": a.get("commissionRateMin"),
                "commissionRateMax": a.get("commissionRateMax"),
                "categories": [c.get("categoryName") for c in (a.get("categoryVo") or [])][:6],
                "updatedAt": settings.now_iso(),
                "firstSeen": prev.get("firstSeen") or settings.now_iso(),
            }
            items[aid] = item
        if applied:
            for aid, it in items.items():
                it["active"] = aid in seen
        uu = dict(old.get("unions") or {})
        for uid, info in (unions or {}).items():
            uu[uid] = {**(uu.get(uid) or {}), **{k: v for k, v in info.items() if v is not None}}
        _write(path, {"updatedAt": settings.now_iso(), "items": items, "unions": uu})
    return {"items": items, "unions": uu}


def _perf_empty(perf: dict) -> bool:
    """summary 全是 null 且团长/商品都为空，视为「这天没抓到」。"""
    s = perf.get("summary") or {}
    if any(isinstance(v, (int, float)) for v in s.values()):
        return False
    return not (perf.get("cp") or perf.get("sku"))


def _save_perf(key: str, perf: dict) -> bool:
    """空结果不覆盖已有数据；返回是否真正写入。"""
    path = acct_dir(key) / "perf" / f"{perf['date']}.json"
    if _perf_empty(perf):
        old = _read(path, None)
        if old and not _perf_empty(old):
            return False
    _write(path, perf)
    return True


def _save_state(key: str, info: dict) -> None:
    _write(acct_dir(key) / "state.json", info)


# ---------------------------------------------------------------- 智能缓存判定
def perf_day_cached(key: str, day: str, today: dt.date | None = None) -> bool:
    """判断某天的团长诊断缓存（perf/<day>.json）是否已稳定可跳过。

    规则：
      * 今天（实时数据）：永远不跳过；
      * 历史日期：京东次日早上 ~09:30 完成 D-1 结算。
        - 有数据的天：若 fetchedAt >= (day + 1 天) 09:30，视为已稳定，跳过；
        - 空结果的天（如无团长出单的账号）：若 fetchedAt >= (day + 1 天) 10:00，
          说明在次日结算后已确认无单，跳过，不再反复空抓。
    """
    today = today or settings.today()
    today_iso = today.isoformat()
    if str(day) >= today_iso:
        return False
    p = acct_dir(key) / "perf" / f"{day}.json"
    if not p.exists():
        return False
    d = _read(p, None)
    if not isinstance(d, dict) or str(d.get("date") or "") != day:
        return False
    fa = str(d.get("fetchedAt") or "")
    if not fa:
        return False
    try:
        next_day = (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()
    except ValueError:
        return False
    if _perf_empty(d):
        return fa >= f"{next_day}T10:00:00"
    return fa >= f"{next_day}T09:30:00"


def _day_acts_ended(cached_order: dict, items: dict, today_iso: str) -> bool:
    """该天订单涉及的所有团长活动是否均已完结（无团长订单也视为已完结）。"""
    acts = cached_order.get("acts") or {}
    if not acts:
        return True
    for aid in acts:
        info = (items or {}).get(str(aid))
        if not info:
            return False
        end_t = str(info.get("endTime") or "")[:10]
        ended = (info.get("actStatus") == 2) or (bool(end_t) and end_t < today_iso) or (info.get("active") is False)
        if not ended:
            return False
    return True


def order_day_cached(key: str, day: str, items: dict | None = None,
                     today: dt.date | None = None) -> tuple[bool, str]:
    """判断某天的订单明细缓存（orders/<day>.json）是否可跳过，返回 (skip, reason)。

    避免每次点抓取都全量翻 15 天订单明细：
      1) 当天（today）不走此缓存；
      2) 缺失 / 旧口径 / 不完整 / 当日未结束时抓的半截数据 → 必须抓；
      3) 今天已经完整抓过（fetchedAt 日期 >= today）→ 跳过（today_fresh）；
      4) 已完结活动冻结：距离下单日 >= 4 天、且在下单日 +3 天后已完整回刷过、
         且当天涉及的所有团长活动均已完结（或当天无团长活动单）→ 永久冻结（ended_frozen）；
      5) 历史自然稳定：距离下单日 >= 8 天且在 +7 天后已完整回刷过 → 冻结（settled_frozen）。
    """
    today = today or settings.today()
    today_iso = today.isoformat()
    if str(day) >= today_iso:
        return (False, "today")
    p = acct_dir(key) / "orders" / f"{day}.json"
    if not p.exists():
        return (False, "missing")
    d = _read(p, None)
    if not isinstance(d, dict):
        return (False, "invalid")
    if int(d.get("schema") or 1) < ORDER_SCHEMA:
        return (False, "old_schema")
    if not d.get("complete"):
        return (False, "incomplete")
    fa_day = str(d.get("fetchedAt") or "")[:10]
    if not fa_day or fa_day <= day:
        return (False, "partial_day")
    if fa_day >= today_iso:
        return (True, "today_fresh")
    try:
        day_d = dt.date.fromisoformat(day)
        fa_d = dt.date.fromisoformat(fa_day)
    except ValueError:
        return (False, "bad_date")
    age_days = (today - day_d).days
    settle_lag = (fa_d - day_d).days
    if age_days >= 4 and settle_lag >= 3 and _day_acts_ended(d, items or {}, today_iso):
        return (True, "ended_frozen")
    if age_days >= 8 and settle_lag >= 7:
        return (True, "settled_frozen")
    return (False, "recent_refresh")


def today_perf_meta(keys: list) -> dict:
    """返回今日实时团长诊断的缓存状态（是否已有数、最近更新时间、合计单量/GMV）。"""
    today_iso = settings.today().isoformat()
    latest_at = ""
    has_file = False
    has_data = False
    clicks = 0.0
    orders = 0.0
    gmv = 0.0
    fee = 0.0
    for key in keys:
        p = acct_dir(key) / "perf" / f"{today_iso}.json"
        if not p.exists():
            continue
        d = _read(p, None)
        if not isinstance(d, dict) or str(d.get("date") or "") != today_iso:
            continue
        has_file = True
        fa = str(d.get("fetchedAt") or "")
        if fa > latest_at:
            latest_at = fa
        if not _perf_empty(d):
            has_data = True
        s = d.get("summary") or {}
        clicks += float(s.get("clickCnt") or 0)
        orders += float(s.get("inOrderCnt") or 0)
        gmv += sum(float(r.get("estimateGMV") or 0) for r in (d.get("sku") or []))
        fee += sum(float(r.get("estimateFee") or 0) for r in (d.get("sku") or []))
    return {"date": today_iso, "hasFile": has_file, "hasData": has_data,
            "fetchedAt": latest_at, "click": clicks, "order": orders,
            "gmv": round(gmv, 2), "fee": round(fee, 2)}


# ---------------------------------------------------------------- 抓取主流程
def _jtk_ok(page) -> bool:
    try:
        return "/jtk" in page.url and "gw/index" not in page.url
    except Exception:  # noqa: BLE001
        return False


def _open_jtk_fast(page, ctx, has_login, session_ok) -> tuple[bool, str]:
    """直达团长招商页并快速等待就绪（省掉先开 JZT_HOME + 9.5 秒死等）。

    返回 (ok, reason)：
      * ok=True  表示登录态有效且已停在 /jtk 页面，可直接发 atoms-api 请求；
      * ok=False 时 reason 为 "login"（登录失效）或 "no_perm"（无权限访问团长页）。
    """
    page.goto(JTK_URL, wait_until="domcontentloaded", timeout=60000)
    # 轮询最多 3 秒等待前端路由/cookie 稳定（通常 0.6~1.2 秒就绪）
    for _ in range(15):
        url = page.url or ""
        if "passport.jd.com" in url:
            return (False, "login")
        if _jtk_ok(page) and has_login(ctx):
            page.wait_for_timeout(400)
            return (True, "ok")
        page.wait_for_timeout(200)
    # 若停在 gw/index 等门户页，补查一次登录态确认是否登录失效还是无 jtk 权限
    if not (has_login(ctx) and session_ok(page)):
        return (False, "login")
    if _jtk_ok(page):
        return (True, "ok")
    # 偶尔首次直达需要从首页挂一次会话
    page.goto(JZT_HOME, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2500)
    if not (has_login(ctx) and session_ok(page)):
        return (False, "login")
    page.goto(JTK_URL, wait_until="domcontentloaded", timeout=60000)
    for _ in range(15):
        if _jtk_ok(page):
            page.wait_for_timeout(400)
            return (True, "ok")
        page.wait_for_timeout(200)
    return (False, "no_perm")


def run(accounts=None, start: str | None = None, end: str | None = None,
        perf_days: int | None = None, log=lambda m: None, acquire_lock: bool = True,
        force: bool = False) -> dict:
    """增量抓取报名日志 + 团长诊断 + 订单明细 + CPS 日缓存。

    force=False（默认增量模式）：
      * 团长信息：只补抓本地未缓存的新团长；
      * 团长诊断（perf）：已过次日结算窗口的历史天直接跳过，始终刷新今天；
      * 订单明细（orders）：今天已完整抓过 / 已完结活动且 +3 天回刷过 / 满 8 天已稳定 → 直接跳过；
      * 订单明细与 CPS 均无需补抓时，连订单明细页都不打开；
      * 报名日志：本地已有库存时只增量拉取 [上次抓取日-2天, end]，不再每次翻 30 天。
    force=True：忽略上述增量跳过，强制全量重刷窗口。
    """
    from .browser import launch_profile, has_login, session_ok

    accs = accounts if accounts is not None else configured_accounts()
    today = settings.today()
    explicit_start = bool(start)
    end = end or today.isoformat()
    start = start or (today - dt.timedelta(days=30)).isoformat()
    perf_days = int(perf_days or settings.REFRESH_DAYS or 15)
    # 团长诊断（actReport）包含今天（实时数据）与历史天
    perf_end = min(dt.date.fromisoformat(end), today).isoformat()
    perf_start = (dt.date.fromisoformat(perf_end) - dt.timedelta(days=perf_days - 1)).isoformat()
    # 订单明细 / CPS 仍只抓到昨天：当天订单还没跑完，抓了也是半截
    data_end = min(dt.date.fromisoformat(end), today - dt.timedelta(days=1)).isoformat()
    data_start = (dt.date.fromisoformat(data_end) - dt.timedelta(days=perf_days - 1)).isoformat()

    from . import profile_lock
    mode_lbl = "强制全量" if force else "增量同步"
    _RUNNING.update({"active": True, "startedAt": settings.now_iso(), "finishedAt": None,
                     "mode": "full" if force else "incremental",
                     "progress": f"{mode_lbl}：准备抓取…", "error": None, "result": None})
    summary = {"start": start, "end": end, "perfStart": perf_start, "perfEnd": perf_end,
               "force": force, "accounts": {}}
    err = None
    try:
        for acc_i, acc in enumerate(accs, 1):
            key = acc["key"]
            label = acc.get("label") or key
            head = f"[{label}]（{acc_i}/{len(accs)}）"
            rec = {"label": label, "signups": 0, "activities": 0, "perfDays": 0,
                   "perfSkipped": 0, "orderDays": 0, "orderSkipped": 0,
                   "orderFrozen": 0, "cpsDays": 0, "errors": []}
            summary["accounts"][key] = rec
            _RUNNING["progress"] = f"{head}等待浏览器空闲…"
            log(f"[{label}] 团长活动{mode_lbl}：效果窗口 {perf_start}~{perf_end}")
            if acquire_lock and not profile_lock.acquire(account=key, timeout=3600, name="activity"):
                err_msg = profile_lock.busy_reason(key)
                rec["errors"].append(err_msg)
                log(f"[{label}] {err_msg}")
                continue
            got_acct_lock = bool(acquire_lock)
            _RUNNING["progress"] = f"{head}启动浏览器…"
            pw = ctx = None
            try:
                pw, ctx = launch_profile(headless=settings.HEADLESS, account=key)
                page = ctx.new_page()
                _RUNNING["progress"] = f"{head}打开团长招商活动页…"
                jtk_ready, jtk_reason = _open_jtk_fast(page, ctx, has_login, session_ok)
                if not jtk_ready and jtk_reason == "login":
                    rec["errors"].append("登录态失效")
                    log(f"[{label}] 登录态失效，跳过")
                    continue
                unions = {}
                if jtk_ready:
                    _RUNNING["progress"] = f"{head}读取已报名活动…"
                    applied = fetch_applied(page, verbose=log)
                    old_act_data = _read(acct_dir(key) / "activities.json",
                                         {"items": {}, "unions": {}})
                    old_unions = old_act_data.get("unions") or {}
                    union_ids = [a.get("cpUnionId") for a in applied if a.get("cpUnionId")]
                    if force:
                        need_unions = union_ids
                    else:
                        need_unions = [
                            uid for uid in union_ids
                            if not (old_unions.get(str(uid)) or {}).get("name")
                            or (old_unions.get(str(uid)) or {}).get("unionGrade") is None
                        ]
                    if need_unions:
                        _RUNNING["progress"] = f"{head}读取新团长信息（{len(set(need_unions))} 个）…"
                        fetched_unions = fetch_unions(page, need_unions)
                    else:
                        fetched_unions = {}
                    merged = _merge_activities(key, applied, fetched_unions)
                    unions = merged.get("unions") or {}
                    amap_now = merged.get("items") or {}
                    rec["activities"] = len(applied)

                    _all_perf_days = list(_days(perf_start, perf_end))
                    if force:
                        _perf_days = _all_perf_days
                    else:
                        _perf_days = [d for d in _all_perf_days
                                      if not perf_day_cached(key, d, today=today)]
                        rec["perfSkipped"] = len(_all_perf_days) - len(_perf_days)
                    seen_spus: set = set()
                    for _j, day in enumerate(_perf_days, 1):
                        _RUNNING["progress"] = (
                            f"{head}团长诊断 {_j}/{len(_perf_days)} 天（{day}）"
                            f"，已跳过缓存 {rec['perfSkipped']} 天")
                        try:
                            perf = fetch_perf_day(page, day)
                            for row in perf.get("cp") or []:
                                u = unions.get(str(row.get("cpUnionId"))) or {}
                                row["cpUnionName"] = row.get("cpUnionName") or u.get("name")
                            for row in perf.get("sku") or []:
                                sp = str(row.get("spuId") or row.get("skuId") or "").strip()
                                if sp:
                                    seen_spus.add(sp)
                            _save_perf(key, perf)
                            rec["perfDays"] += 1
                        except Exception as exc:  # noqa: BLE001
                            rec["errors"].append(f"perf {day}: {exc}")
                    if seen_spus:
                        try:
                            _sync_missing_spus(page, key, list(seen_spus))
                        except Exception:  # noqa: BLE001
                            pass
                    log(f"[{label}] 已报名活动 {rec['activities']} 个，团长诊断抓 {rec['perfDays']} 天"
                        f"（缓存跳过 {rec['perfSkipped']} 天）")

                    # 先算清哪些订单天、CPS 天真的需要抓；全命中缓存则跳过打开订单明细页
                    _all_order_days = list(_days(data_start, data_end))
                    _order_days = []
                    for day in _all_order_days:
                        if not force:
                            skip, reason = order_day_cached(key, day, items=amap_now, today=today)
                            if skip:
                                rec["orderSkipped"] += 1
                                if reason in ("ended_frozen", "settled_frozen"):
                                    rec["orderFrozen"] += 1
                                continue
                        _order_days.append(day)

                    _cps_need = []
                    if settings.CPS_DAYS_ENABLED:
                        _cps_need = [d for d in _all_order_days if not cps_day_good(key, d)]

                    if _order_days or _cps_need:
                        # 订单明细 → 活动维度。必须先进「订单明细」页等它初始化，
                        # 否则接口会偶发返回空包（会话/身份还没挂上）。
                        try:
                            _RUNNING["progress"] = (
                                f"{head}打开订单明细页（待抓订单 {len(_order_days)} 天 / "
                                f"CPS {len(_cps_need)} 天，跳过缓存 {rec['orderSkipped']} 天）…")
                            page.goto("https://jzt.jd.com/jtk/#/order-detail",
                                      wait_until="domcontentloaded", timeout=90000)
                            page.wait_for_timeout(12000)
                            for _j, day in enumerate(_order_days, 1):
                                _RUNNING["progress"] = (
                                    f"{head}订单明细 {_j}/{len(_order_days)} 天（{day}）"
                                    f"，已写 {rec['orderDays']} 天（缓存跳过 {rec['orderSkipped']} 天）")
                                path = acct_dir(key) / "orders" / f"{day}.json"
                                try:
                                    od = fetch_order_day(page, day)
                                except Exception as exc:  # noqa: BLE001
                                    rec["errors"].append(f"orders {day}: {exc}")
                                    try:
                                        page.reload()
                                        page.wait_for_timeout(9000)
                                        od = fetch_order_day(page, day)
                                    except Exception as exc2:  # noqa: BLE001
                                        rec["errors"].append(f"orders {day} retry: {exc2}")
                                        time.sleep(5)
                                        continue
                                old = _read(path, {}) or {}
                                new_total = int(od.get("total") or 0)
                                old_total = int(old.get("total") or 0)
                                # 0 行且不完整基本是限流空包，绝不能覆盖缓存（否则活动页会显示 0 单）
                                if od.get("complete") or new_total > old_total:
                                    _write(path, od)
                                    rec["orderDays"] += 1
                                else:
                                    rec["errors"].append(
                                        f"orders {day}: 本次不完整 {new_total}/{od.get('expected')}，保留旧数据")
                                time.sleep(2)
                            log(f"[{label}] 订单明细抓 {rec['orderDays']} 天"
                                f"（缓存跳过 {rec['orderSkipped']} 天，其中完结冻结 {rec['orderFrozen']} 天）")
                            # 补漏：仅针对本次待抓日期中未写完整的那几天
                            _odir = acct_dir(key) / "orders"

                            def _stale(d: str) -> bool:
                                p = _odir / f"{d}.json"
                                if not p.exists():
                                    return True
                                cached = _read(p, {}) or {}
                                if int(cached.get("schema") or 1) < ORDER_SCHEMA:
                                    return True
                                return not cached.get("complete") and int(cached.get("total") or 0) > 0

                            _missing = [d for d in _order_days if _stale(d)]
                            if _missing:
                                log(f"[{label}] 补漏 {len(_missing)} 天：{_missing[0]} ~ {_missing[-1]}")
                                try:
                                    page.reload()
                                    page.wait_for_timeout(9000)
                                except Exception:  # noqa: BLE001
                                    pass
                                for _j, day in enumerate(_missing, 1):
                                    _RUNNING["progress"] = (
                                        f"{head}补漏订单 {_j}/{len(_missing)} 天（{day}）")
                                    try:
                                        od = fetch_order_day(page, day)
                                        p = _odir / f"{day}.json"
                                        old = _read(p, {}) or {}
                                        if od.get("complete") or int(od.get("total") or 0) > int(old.get("total") or 0):
                                            _write(p, od)
                                            rec["orderDays"] += 1
                                    except Exception as exc:  # noqa: BLE001
                                        rec["errors"].append(f"orders repair {day}: {exc}")
                                    time.sleep(2)
                            # CPS 按天：同一页面按「订单完成日」再查一遍
                            if _cps_need:
                                for _j, day in enumerate(_cps_need, 1):
                                    _RUNNING["progress"] = (
                                        f"{head}CPS {_j}/{len(_cps_need)} 天（{day}）"
                                        f"，已写 {rec['cpsDays']} 天")
                                    got = None
                                    for _try in range(2):
                                        try:
                                            got = fetch_cps_day(page, day)
                                        except Exception as exc:  # noqa: BLE001
                                            got = None
                                            rec["errors"].append(f"cps {day}: {exc}")
                                        if got and got.get("complete"):
                                            break
                                        try:
                                            page.reload()
                                            page.wait_for_timeout(9000)
                                        except Exception:  # noqa: BLE001
                                            pass
                                    if got and got.get("complete"):
                                        _write(cps_day_path(key, day), got)
                                        rec["cpsDays"] += 1
                                    else:
                                        rec["errors"].append(f"cps {day}: 本次不完整，保留旧数据")
                                    time.sleep(1.5)
                                log(f"[{label}] CPS 按天缓存 +{rec['cpsDays']} 天")
                        except Exception as exc:  # noqa: BLE001
                            rec["errors"].append(f"orders page: {exc}")
                            log(f"[{label}] 订单明细页打开失败：{exc}")
                    else:
                        log(f"[{label}] 订单明细 & CPS 全部命中缓存"
                            f"（跳过 {rec['orderSkipped']} 天，其中完结冻结 {rec['orderFrozen']} 天），免翻页")
                else:
                    rec["errors"].append("团长招商页不可访问")
                    log(f"[{label}] 团长招商页不可访问（可能无权限），跳过效果数据")
                    merged = _read(acct_dir(key) / "activities.json",
                                   {"items": {}, "unions": {}})
                    unions = merged.get("unions") or {}

                # --- 操作日志-活动（增量窗口） ---
                log_start = start
                if not force and not explicit_start:
                    prev_state = _read(acct_dir(key) / "state.json", {}) or {}
                    prev_run = str(prev_state.get("lastRun") or "")[:10]
                    if prev_run and int(prev_state.get("signupRows") or 0) > 0:
                        try:
                            inc_s = (dt.date.fromisoformat(prev_run) - dt.timedelta(days=2)).isoformat()
                            if inc_s > log_start and inc_s <= end:
                                log_start = inc_s
                        except ValueError:
                            pass
                _RUNNING["progress"] = f"{head}读取报名日志（{log_start} ~ {end}）…"
                page.goto(LOG_URL, wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(6000)
                rows, errors = query_signup_log(page, log_start, end, verbose=log)
                fresh = parse_signups(rows, key, label)
                unparsed = 0
                for r in rows:
                    det = str(r.get("operationDetails") or "")
                    if ("报名" in str(r.get("operationContent") or "")
                            and not (_RE_CP.search(det) or _RE_OFFICIAL.search(det))):
                        unparsed += 1
                if unparsed:
                    rec["errors"].append(f"{unparsed} 条报名日志格式未识别")
                # 报名时就把活动→团长落进去，历史记录也能显示团长
                amap = merged.get("items") or {}
                for r in fresh:
                    info = amap.get(str(r["activityId"])) or {}
                    uid = str(info.get("cpUnionId") or "")
                    r["cpUnionId"] = uid
                    r["cpUnionName"] = (unions.get(uid) or {}).get("name") or ""
                    r["actStart"] = info.get("startTime") or ""
                    r["actEnd"] = info.get("endTime") or ""
                res = _merge_signups(key, fresh)
                rec["signups"] = len(fresh)
                rec["errors"].extend(errors[:3])
                if jtk_ready:
                    try:
                        _RUNNING["progress"] = f"{head}数据看板团长招商计划 SKU 级指标…"
                        yday = (today - dt.timedelta(days=1)).isoformat()
                        db_start = (today - dt.timedelta(days=DB_SKU_WINDOW_DAYS - 1)).isoformat()
                        db_skus = signup_skus_in_range(res["rows"], db_start, yday)
                        if db_skus:
                            names = {}
                            for r in res["rows"]:
                                sid = str(r.get("skuId") or "").strip()
                                nm = str(r.get("skuName") or "").strip()
                                if sid and nm:
                                    names[sid] = nm
                            dbres = sync_db_skus(page, key, db_skus, db_start, yday,
                                                 names=names, verbose=log)
                            rec["dbSkus"] = int(dbres.get("skus") or 0)
                            if dbres.get("errors"):
                                rec["errors"].extend(dbres["errors"][:2])
                            log(f"[{label}] 数据看板 SKU 级日指标 {rec['dbSkus']} 个（{db_start}~{yday}）")
                        try:
                            _RUNNING["progress"] = f"{head}常规推广（全店/单品）分日汇总…"
                            reg = sync_db_regular(page, key, db_start, yday, verbose=log)
                            rec["dbRegularDays"] = int(reg.get("days") or 0)
                            log(f"[{label}] 常规推广分日汇总记录 {rec['dbRegularDays']} 天")
                        except Exception as exc:  # noqa: BLE001
                            rec["errors"].append(f"db_regular: {exc}")
                        try:
                            rt = fetch_db_realtime_top(page, today.isoformat())
                            save_db_realtime(key, rt)
                            rec["dbRealtime"] = len(rt.get("rows") or [])
                        except Exception as exc:  # noqa: BLE001
                            rec["errors"].append(f"db_realtime: {exc}")
                        try:
                            rt_reg = fetch_db_regular_realtime(page, today.isoformat())
                            save_db_regular_realtime(key, rt_reg)
                            rec["dbRegularRealtime"] = len(rt_reg.get("rows") or [])
                        except Exception as exc:  # noqa: BLE001
                            rec["errors"].append(f"db_regular_realtime: {exc}")
                    except Exception as exc:  # noqa: BLE001
                        rec["errors"].append(f"db_sku: {exc}")
                _save_state(key, {"lastRun": settings.now_iso(), "start": log_start, "end": end,
                                  "perfStart": perf_start, "perfEnd": perf_end,
                                  "signupRows": len(res["rows"]), "added": res["added"],
                                  "cpsDays": rec.get("cpsDays", 0),
                                  "orderSkipped": rec["orderSkipped"],
                                  "orderFrozen": rec["orderFrozen"]})
                log(f"[{label}] 报名记录 {len(fresh)} 条（窗口 {log_start}~{end}，库存 {len(res['rows'])} 条，新增 {res['added']}）")
            except Exception as exc:  # noqa: BLE001
                rec["errors"].append(f"{type(exc).__name__}: {exc}")
                log(f"[{label}] 抓取失败：{type(exc).__name__}: {exc}")
            finally:
                try:
                    if ctx:
                        ctx.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    if pw:
                        pw.stop()
                except Exception:  # noqa: BLE001
                    pass
                if got_acct_lock:
                    profile_lock.release(key)
    except BaseException as exc:
        err = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        _RUNNING.update({"active": False, "finishedAt": settings.now_iso(),
                         "progress": "", "error": err, "result": summary})
    return summary


def refresh_recent_perf(days: int = 2, accounts=None, log=lambda m: None,
                        update_status: bool = False, acquire_lock: bool = True) -> dict:
    """并发快速刷新最近 N 天的团长诊断（今日实时 + 未结算的昨天，不翻订单明细/日志）。

    优化：
      * 按配置的抓取账号列表执行（跳过未勾选账号）；
      * 多账号并发（每账号独立浏览器 Profile + 独立账号锁）；
      * 直达团长招商页 + 3 个接口 Promise.all 并发，顺手补齐缺失 SPU→成员 SKU 映射。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from . import profile_lock
    from .browser import launch_profile, has_login, session_ok

    accs = accounts if accounts is not None else configured_accounts()
    today = settings.today()
    start = today - dt.timedelta(days=max(int(days), 1) - 1)
    out = {"start": start.isoformat(), "end": today.isoformat(), "accounts": {}}
    if update_status:
        names = " / ".join(a.get("label") or a["key"] for a in accs)
        _RUNNING.update({"active": True, "startedAt": settings.now_iso(), "finishedAt": None,
                         "mode": "realtime",
                         "progress": f"并发刷新团长诊断（{len(accs)} 个账号：{names}）…",
                         "error": None, "result": None})
    done_lock = threading.Lock()
    done_cnt = {"n": 0}
    err = None

    def _one(acc: dict) -> tuple[str, dict]:
        key = acc["key"]
        label = acc.get("label") or key
        rec = {"label": label, "filled": 0, "skipped": 0, "empty": [], "errors": []}
        target_days = [
            d for d in _days(start.isoformat(), today.isoformat())
            if d == today.isoformat() or not perf_day_cached(key, d, today=today)
        ]
        rec["skipped"] = max(int(days), 1) - len(target_days)
        if not target_days:
            return key, rec
        log(f"[{label}] 团长诊断实时刷新：{', '.join(target_days)}")
        if acquire_lock and not profile_lock.acquire(account=key, timeout=1800, name="activity-perf"):
            err_msg = profile_lock.busy_reason(key)
            rec["errors"].append(err_msg)
            log(f"[{label}] {err_msg}")
            return key, rec
        got_acct_lock = bool(acquire_lock)
        pw = ctx = None
        try:
            pw, ctx = launch_profile(headless=settings.HEADLESS, account=key)
            page = ctx.new_page()
            ok, reason = _open_jtk_fast(page, ctx, has_login, session_ok)
            if not ok:
                rec["errors"].append("登录态失效" if reason == "login" else "团长招商页不可访问")
                log(f"[{label}] {'登录态失效' if reason == 'login' else '团长招商页不可访问'}，跳过")
                return key, rec
            act_doc = _read(acct_dir(key) / "activities.json", {"items": {}, "unions": {}}) or {}
            unions = dict(act_doc.get("unions") or {})
            new_union_ids: list = []
            seen_spus: set = set()
            for day in target_days:
                try:
                    perf = fetch_perf_day(page, day)
                    for row in perf.get("cp") or []:
                        uid = str(row.get("cpUnionId") or "")
                        u = unions.get(uid) or {}
                        if uid and (not u.get("name") or u.get("unionGrade") is None):
                            new_union_ids.append(uid)
                        row["cpUnionName"] = row.get("cpUnionName") or u.get("name")
                    for row in perf.get("sku") or []:
                        sp = str(row.get("spuId") or row.get("skuId") or "").strip()
                        if sp:
                            seen_spus.add(sp)
                    if _perf_empty(perf):
                        rec["empty"].append(day)
                    if _save_perf(key, perf):
                        rec["filled"] += 1
                except Exception as exc:  # noqa: BLE001
                    rec["errors"].append(f"perf {day}: {exc}")
            # 补齐新团长信息 + 缺失的 SPU→成员 SKU 映射（每项仅 1 次批量请求）
            if new_union_ids:
                try:
                    extra_u = fetch_unions(page, new_union_ids)
                    if extra_u:
                        _merge_activities(key, [], extra_u)
                        unions.update(extra_u)
                        for day in target_days:
                            pp = acct_dir(key) / "perf" / f"{day}.json"
                            pd = _read(pp, None)
                            if pd and pd.get("cp"):
                                changed = False
                                for row in pd["cp"]:
                                    uid = str(row.get("cpUnionId") or "")
                                    nm = (unions.get(uid) or {}).get("name")
                                    if nm and not row.get("cpUnionName"):
                                        row["cpUnionName"] = nm
                                        changed = True
                                if changed:
                                    _write(pp, pd)
                except Exception:  # noqa: BLE001
                    pass
            if seen_spus:
                try:
                    n_spu = _sync_missing_spus(page, key, list(seen_spus))
                    if n_spu:
                        log(f"[{label}] 补齐 SPU→SKU 映射 {n_spu} 个")
                except Exception:  # noqa: BLE001
                    pass
            # 数据看板·团长招商计划：今日实时 TOP + 昨日 SKU 日明细（缓存稳定后跳过）
            try:
                rt = fetch_db_realtime_top(page, today.isoformat())
                save_db_realtime(key, rt)
                rec["dbRealtime"] = len(rt.get("rows") or [])
            except Exception as exc:  # noqa: BLE001
                rec["errors"].append(f"db_realtime: {exc}")
            try:
                rt_reg = fetch_db_regular_realtime(page, today.isoformat())
                save_db_regular_realtime(key, rt_reg)
                rec["dbRegularRealtime"] = len(rt_reg.get("rows") or [])
            except Exception as exc:  # noqa: BLE001
                rec["errors"].append(f"db_regular_realtime: {exc}")
            try:
                yday_reg = (today - dt.timedelta(days=1)).isoformat()
                reg_start = (today - dt.timedelta(days=DB_SKU_WINDOW_DAYS - 1)).isoformat()
                reg_res = sync_db_regular(page, key, reg_start, yday_reg)
                rec["dbRegularDays"] = int(reg_res.get("days") or 0)
            except Exception as exc:  # noqa: BLE001
                rec["errors"].append(f"db_regular: {exc}")
            try:
                yday = (today - dt.timedelta(days=1)).isoformat()
                db_doc = _read(db_sku_path(key), {}) or {}
                db_stable = (str(db_doc.get("daysEnd") or "") >= yday
                             and str(db_doc.get("updatedAt") or "") >= f"{today.isoformat()}T09:30:00")
                if db_stable and not _db_day_has_data(db_doc, yday):
                    # updatedAt 已过 09:30 但昨天仍全 0：若团长诊断昨天有出单，说明看板
                    # 还没结算（如 09:30~09:40 之间点过实时刷新），继续按未稳定重抓
                    pd = _read(acct_dir(key) / "perf" / f"{yday}.json", None) or {}
                    if int((pd.get("summary") or {}).get("inOrderCnt") or 0) > 0:
                        db_stable = False
                has_hist_refresh = any(d != today.isoformat() for d in target_days)
                if not db_stable or has_hist_refresh:
                    sd = _read(acct_dir(key) / "signups.json", {"rows": []}) or {}
                    srows = sd.get("rows") or []
                    db_start = (today - dt.timedelta(days=DB_SKU_WINDOW_DAYS - 1)).isoformat()
                    db_skus = signup_skus_in_range(srows, db_start, yday)
                    if not db_skus:
                        db_skus = sorted((db_doc.get("skus") or {}).keys())
                    if db_skus:
                        log(f"[{label}] 数据看板 SKU 级日指标 {len(db_skus)} 个…")
                        sync_db_skus(page, key, db_skus, db_start, yday, verbose=log)
                        rec["dbSkus"] = len(db_skus)
            except Exception as exc:  # noqa: BLE001
                rec["errors"].append(f"db_sku: {exc}")
            log(f"[{label}] 团长诊断刷新完成：写入 {rec['filled']} 天"
                + (f"，跳过已缓存 {rec['skipped']} 天" if rec["skipped"] else "")
                + (f"，暂无出单 {','.join(rec['empty'])}" if rec["empty"] else ""))
        except Exception as exc:  # noqa: BLE001
            rec["errors"].append(f"{type(exc).__name__}: {exc}")
            log(f"[{label}] 团长诊断刷新失败：{type(exc).__name__}: {exc}")
        finally:
            try:
                if ctx:
                    ctx.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                if pw:
                    pw.stop()
            except Exception:  # noqa: BLE001
                pass
            if got_acct_lock:
                profile_lock.release(key)
        return key, rec

    try:
        workers = max(1, min(len(accs), 3))
        if workers == 1:
            for a in accs:
                k, rec = _one(a)
                out["accounts"][k] = rec
        else:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = {ex.submit(_one, a): a for a in accs}
                for fut in as_completed(futs):
                    k, rec = fut.result()
                    out["accounts"][k] = rec
                    if update_status:
                        with done_lock:
                            done_cnt["n"] += 1
                            _RUNNING["progress"] = (
                                f"已完成 {done_cnt['n']}/{len(accs)} 个账号（刚完成 {rec['label']}）…")
    except BaseException as exc:
        err = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        if update_status:
            _RUNNING.update({"active": False, "finishedAt": settings.now_iso(),
                             "progress": "", "error": err, "result": out})
    return out


def run_background(accounts=None, start: str | None = None, end: str | None = None,
                   perf_days: int | None = None, log=None,
                   force: bool = False, mode: str = "incremental") -> dict:
    """后台线程抓取（网页按钮 / 定时任务共用）。已有任务在跑则不重复启动。

    mode:
      * "realtime"    — 快速刷新今日实时团长诊断（及未结算的昨天），约 5~20 秒；
      * "incremental" — 默认增量同步，自动跳过已缓存历史天与已完结活动；
      * "full"        — 强制全量回刷窗口（等价 force=True）。
    """
    if _RUNNING.get("active"):
        return {"ok": False, "error": "团长活动抓取已在运行"}
    if not _RUN_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "团长活动抓取已在运行"}
    if mode == "full":
        force = True
    _RUNNING.update({"active": True, "startedAt": settings.now_iso(), "finishedAt": None,
                     "mode": mode, "progress": "排队等待抓取锁…", "error": None, "result": None})

    def _work():
        try:
            if mode == "realtime":
                refresh_recent_perf(days=2, accounts=accounts,
                                    log=log or (lambda m: None), update_status=True)
            else:
                run(accounts=accounts, start=start, end=end, perf_days=perf_days,
                    log=log or (lambda m: None), force=force)
        except Exception as exc:  # noqa: BLE001
            _RUNNING.update({"active": False, "error": f"{type(exc).__name__}: {exc}",
                             "finishedAt": settings.now_iso()})
        finally:
            _RUN_LOCK.release()

    th = threading.Thread(target=_work, name=f"activity-{mode}", daemon=True)
    th.start()
    return {"ok": True, "thread": th.name, "mode": mode}


def runtime_status() -> dict:
    return dict(_RUNNING)


# ---------------------------------------------------------------- 读取 / 汇总
def load_signups(keys: list, since: str | None = None) -> list:
    rows = []
    for key in keys:
        data = _read(acct_dir(key) / "signups.json", {"rows": []})
        for r in data.get("rows") or []:
            if since and str(r.get("optTime") or "")[:10] < since:
                continue
            rows.append(r)
    rows.sort(key=lambda r: r.get("optTime") or "", reverse=True)
    return rows


def load_activities(keys: list) -> dict:
    items, unions = {}, {}
    for key in keys:
        data = _read(acct_dir(key) / "activities.json", {})
        items.update(data.get("items") or {})
        unions.update(data.get("unions") or {})
    return {"items": items, "unions": unions}


def load_perf(keys: list, start: str, end: str) -> dict:
    days = []
    for key in keys:
        for day in _days(start, end):
            p = acct_dir(key) / "perf" / f"{day}.json"
            if p.exists():
                d = _read(p, None)
                if d:
                    d["account"] = key
                    days.append(d)
    return {"days": days}


def load_orders(keys: list, start: str, end: str) -> dict:
    days = []
    for key in keys:
        for day in _days(start, end):
            p = acct_dir(key) / "orders" / f"{day}.json"
            if p.exists():
                d = _read(p, None)
                # 0 行且不完整的文件是限流时的坏缓存，当作没抓到，别让页面显示成「没出单」
                if d and (d.get("complete") or int(d.get("total") or 0) > 0):
                    d["account"] = key
                    days.append(d)
    return {"days": days}
