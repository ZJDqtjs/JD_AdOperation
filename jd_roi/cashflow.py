# -*- coding: utf-8 -*-
"""京准通「账户中心-财务记录」资金流水：抓取、汇总、柱状图、导出。

数据来源（都用各账号自己的登录 Profile 直接 fetch，参数照抄页面真实请求体）：
    POST https://atoms-api.jd.com/financecore/subaccount/allbalance/get        余额
    POST .../account/cashrecharge/list                                          充值
    POST .../subaccount/cashconsume/list                                        消费
    POST .../account/cashassign/list                                            分配（内部划转）
    POST .../subaccount/freeze/list                                             冻结
    POST .../subaccount/consumer/sumCost/query                                  消费汇总

口径：
    * 交易日期 = creatTime / showDate（广告实际消耗的自然日）
    * 记账时间 = settleTime（次日 08:45 左右批量扣款）
    * 结余     = 接口 balanceAmount 原值；没有这个字段的账号按「期初+充值-消费」滚动推算
    * 分配     = 「商家账户 ↔ 投放子账户」内部划转，不改变账户现金总额，不进余额滚动
"""
from __future__ import annotations

import io
import json
import random
import re
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import settings

URL = "https://jzt.jd.com/account/#/financialRecord"
API = "https://atoms-api.jd.com/financecore/"
CACHE_DIR = settings.DATA_DIR / "cashflow"

GREEN = "2E9E5B"          # 充值（向上）
RED = "D64545"            # 消费（向下）
TYPE_ORDER = ["快车扣费", "全站营销扣费", "京东联盟扣费"]

HEAD_FILL = PatternFill("solid", fgColor="1F4E79")
HEAD_FONT = Font(color="FFFFFF", bold=True, size=10)
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

# 点 tab 触发页面自己发请求，才能偷到完整参数（orderTypes 那串长列表只有前端知道）
TABS = ["消费记录", "分配记录", "冻结记录", "充值记录"]
TPL_KEYS = ["account/cashrecharge/list", "account/cashrecharge/amountall/get",
            "subaccount/cashconsume/list", "subaccount/consumer/sumCost/query",
            "account/cashassign/list", "subaccount/freeze/list",
            "subaccount/subpin/list", "subaccount/allbalance/get"]

JS_CALL = """async ({url, body}) => {
  const r = await fetch(url, {
    method: 'POST', credentials: 'include',
    headers: {'Content-Type': 'application/json',
              'accept': 'application/json, text/plain, */*',
              'referer': 'https://jzt.jd.com/account/',
              'language': 'zh_CN', 'siteid': '0', 'loginmode': '0'},
    body: JSON.stringify(body || {})});
  const t = await r.text();
  try { return JSON.parse(t); } catch (e) { return {code: -1, msg: t.slice(0, 300)}; }
}"""


# ============================================================ 抓取
def _sleep() -> None:
    time.sleep(0.8 + random.random() * 0.8)


def _rows(payload) -> tuple[list, int]:
    """把各种嵌套的 {data:{data:[...], paginator:{total}}} 摊平成 (rows, total)。"""
    d = (payload or {}).get("data")
    total = 0
    for _ in range(4):
        if isinstance(d, dict):
            total = total or (d.get("paginator") or {}).get("total") or d.get("total") or 0
            if isinstance(d.get("data"), list):
                return d["data"], total or len(d["data"])
            if isinstance(d.get("list"), list):
                return d["list"], total or len(d["list"])
            d = d.get("data")
        elif isinstance(d, list):
            return d, total or len(d)
        else:
            break
    return [], total


def _collect_templates(page) -> dict:
    tpl: dict = {}

    def on_resp(resp):
        u = resp.url
        for k in TPL_KEYS:
            if k in u and k not in tpl:
                try:
                    tpl[k] = json.loads(resp.request.post_data or "{}")
                except Exception:  # noqa: BLE001
                    tpl[k] = {}

    page.on("response", on_resp)
    for tab in TABS:
        try:
            page.locator(f"text={tab}").first.click(timeout=8000)
            page.wait_for_timeout(5000)
        except Exception:  # noqa: BLE001
            pass
    return tpl


def _fetch_all(page, api: str, base: dict, begin: str, end: str,
               page_size: int = 1000, max_pages: int = 30) -> list:
    out: list = []
    p = 1
    while p <= max_pages:
        body = dict(base or {})
        body.update({"beginDate": begin, "endDate": end, "page": p, "pageSize": page_size})
        got = page.evaluate(JS_CALL, {"url": API + api, "body": body})
        rows, _ = _rows(got)
        out.extend(rows)
        # 只按「本页是否拿满」判断翻页：paginator 的层级各接口不一致，不能当唯一依据
        if not rows or len(rows) < page_size:
            break
        p += 1
        _sleep()
    return out


def fetch_account(key: str, begin: str, end: str) -> dict:
    """抓一个账号在 [begin,end] 的财务记录；调用方负责持有 Profile 锁。"""
    return fetch_spans(key, [(begin, end)], begin, end)[0]


def fetch_spans(key: str, spans: list[tuple[str, str]], begin: str, end: str) -> list[dict]:
    """一次浏览器会话里按 spans 逐个抓流水列表，每个 span 返回一份 raw。

    「补缺的日期」只抓缺的那几段，不再整段重抓；余额 / 消费汇总仍按用户请求的
    begin~end 取一次（这两个接口不分页，一次就够）。调用方负责持有 Profile 锁。
    """
    from .browser import launch_persistent, session_ok

    acc = settings.get_account(key)
    pw, context = launch_persistent(headless=True, account=key)
    try:
        page = context.new_page()
        page.goto(URL, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(10000)
        if not session_ok(page):
            raise RuntimeError("登录态失效，请先到「登录」页扫码")

        tpl = _collect_templates(page)
        balance = page.evaluate(JS_CALL, {"url": API + "subaccount/allbalance/get", "body": {}})
        _sleep()
        pins = page.evaluate(JS_CALL, {
            "url": API + "subaccount/subpin/list",
            "body": tpl.get("subaccount/subpin/list") or
                    {"page": 1, "pageSize": 65535, "dimension": 1, "sortType": 3}})
        pin_rows, _ = _rows(pins)
        _sleep()

        got: list[dict] = []
        for b, e in spans:
            recharge = _fetch_all(page, "account/cashrecharge/list",
                                  tpl.get("account/cashrecharge/list") or {}, b, e)
            consume = _fetch_all(page, "subaccount/cashconsume/list",
                                 tpl.get("subaccount/cashconsume/list") or {}, b, e)
            assign = _fetch_all(page, "account/cashassign/list",
                                tpl.get("account/cashassign/list") or {}, b, e)

            fbase = dict(tpl.get("subaccount/freeze/list") or {})
            fbase["pin"] = (pin_rows[0].get("pinName") if pin_rows else "") or ""
            freeze = _fetch_all(page, "subaccount/freeze/list", fbase, b, e)
            got.append({"range": {"begin": b, "end": e}, "recharge": recharge,
                        "consume": consume, "assign": assign, "freeze": freeze})
            _sleep()

        sbase = dict(tpl.get("subaccount/consumer/sumCost/query") or {})
        sbase.pop("page", None)
        sbase.pop("pageSize", None)
        summary = page.evaluate(JS_CALL, {"url": API + "subaccount/consumer/sumCost/query",
                                          "body": dict(sbase, beginDate=begin, endDate=end)})
        _sleep()
        info = page.evaluate(JS_CALL, {"url": API + "subaccount/consumer/info",
                                       "body": {"beginDate": begin, "endDate": end,
                                                "timeFilterType": 0}})

        fetched_at = settings.now_iso()
        return [{
            "account": key, "label": acc.get("label") or key,
            "account_id": acc.get("account_id") or 0,
            "range": piece["range"], "fetched_at": fetched_at,
            "balance": (balance or {}).get("data"),
            "pins": pin_rows,
            "summary": (summary or {}).get("data"),
            "consume_info": (info or {}).get("data"),
            "recharge": piece["recharge"], "consume": piece["consume"],
            "assign": piece["assign"], "freeze": piece["freeze"],
        } for piece in got]
    finally:
        try:
            context.close()
        finally:
            pw.stop()


# 缓存文件名：<账号key>__<begin>_<end>.json
# 按区间分开存是必须的：补抓某段历史不该把另一段的表覆盖掉。
CACHE_RE = re.compile(r"^(?P<key>.+?)__(?P<begin>\d{4}-\d{2}-\d{2})_"
                      r"(?P<end>\d{4}-\d{2}-\d{2})\.json$")


def cache_path(key: str, begin: str, end: str) -> Path:
    return CACHE_DIR / f"{key}__{begin}_{end}.json"


def save(data: dict) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    r = data.get("range") or {}
    p = cache_path(data.get("account"), r.get("begin") or "na", r.get("end") or "na")
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    return p


def _load_pieces(key: str) -> list[dict]:
    """读该账号的全部缓存分片（每份带上文件名与区间，用来按天挑主人）。"""
    out: list[dict] = []
    if not CACHE_DIR.exists():
        return out
    for p in CACHE_DIR.glob("*.json"):
        m = CACHE_RE.match(p.name)
        if not m or m.group("key") != key:
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        d["_file"] = p.name
        d["_begin"] = m.group("begin")
        d["_end"] = m.group("end")
        out.append(d)
    return out


def _span_len(begin: str, end: str) -> int:
    return len(date_list(begin, end))


def _covered_days(pieces: list[dict], begin: str, end: str) -> set[str]:
    days: set[str] = set()
    today_s = settings.today().isoformat()
    for p in pieces:
        if p["_begin"] <= end and p["_end"] >= begin:
            fetched_day = (p.get("fetched_at") or "")[:10]
            for d in date_list(max(p["_begin"], begin), min(p["_end"], end)):
                # 抓取当天该日尚未在次日 08:45 结算，次日后允许自动补抓，防止单日空洞
                if fetched_day and d < today_s and fetched_day <= d:
                    continue
                days.add(d)
    return days


def _recharge_day(r: dict) -> str:
    return _d(r.get("createDate"))


def _assign_day(r: dict) -> str:
    return _d(r.get("createTime"))


def _freeze_day(r: dict) -> str:
    return _d(r.get("createDate"))


def _merge_account(key: str, begin: str, end: str) -> dict | None:
    """把该账号的多段缓存按「天」拼成一份 [begin,end] 的 raw。

    同一天被多份缓存覆盖时，取抓取时间新的那份；同一批抓的取区间更窄的那份
    （补抓出来的小分片比整月文件更贴近真实）。所以整月文件 + 单日补抓也能拼。
    """
    pieces = [p for p in _load_pieces(key) if p["_begin"] <= end and p["_end"] >= begin]
    if not pieces:
        return None
    day_set = set(date_list(begin, end))
    owner: dict[str, dict] = {}
    for p in sorted(pieces, key=lambda x: ((x.get("fetched_at") or ""),
                                          -_span_len(x["_begin"], x["_end"]))):
        for d in date_list(max(p["_begin"], begin), min(p["_end"], end)):
            if d in day_set:
                owner[d] = p
    taken: dict[str, set] = defaultdict(set)
    for d, p in owner.items():
        taken[p["_file"]].add(d)
    latest = max(pieces, key=lambda x: ((x.get("fetched_at") or ""),
                                        -_span_len(x["_begin"], x["_end"])))
    try:
        label = settings.get_account(key).get("label") or latest.get("label") or key
    except Exception:  # noqa: BLE001
        label = latest.get("label") or key
    merged = {
        "account": key, "label": label,
        "account_id": latest.get("account_id") or 0,
        "range": {"begin": begin, "end": end},
        "fetched_at": max((p.get("fetched_at") or "" for p in pieces), default=""),
        "balance": latest.get("balance"), "pins": latest.get("pins"),
        "summary": latest.get("summary"), "consume_info": latest.get("consume_info"),
    }
    for field, dayfn in (("recharge", _recharge_day), ("consume", _day),
                         ("assign", _assign_day), ("freeze", _freeze_day)):
        rows: list[dict] = []
        for p in pieces:
            own = taken.get(p["_file"]) or set()
            for r in p.get(field) or []:
                d = dayfn(r)
                if d:
                    if d in own:
                        rows.append(r)
                elif p is latest:            # 认不出日期的行只从最新那份留一份，避免重复
                    rows.append(r)
        merged[field] = rows
    return merged


def load_spliced(begin: str, end: str) -> list[dict]:
    """读任意区间：各账号各自的缓存分片按天拼起来（没有缓存的账号跳过）。"""
    items = []
    for a in settings.ad_accounts():
        merged = _merge_account(a["key"], begin, end)
        if merged:
            items.append(merged)
    return items


def missing_spans(key: str, begin: str, end: str) -> list[tuple[str, str]]:
    """该账号在 [begin,end] 里没缓存的日子，压成连续的小段。"""
    days = date_list(begin, end)
    covered = _covered_days(_load_pieces(key), begin, end)
    spans: list[tuple[str, str]] = []
    start = None
    prev = None
    for d in days:
        if d in covered:
            if start:
                spans.append((start, prev))
                start = None
        else:
            if not start:
                start = d
            prev = d
    if start:
        spans.append((start, prev))
    return spans


def gap_plan(begin: str, end: str) -> dict[str, list[tuple[str, str]]]:
    """要补抓的计划：{账号key: 缺的连续日期段}，没缺的账号不在里面。"""
    return {a["key"]: sp for a in settings.ad_accounts()
            if (sp := missing_spans(a["key"], begin, end))}


def span_text(spans: list[tuple[str, str]]) -> str:
    return "、".join(s if s == e else f"{s} ~ {e}" for s, e in spans)


def _cleanup_contained(key: str, begin: str, end: str) -> None:
    """拼好的整段缓存落盘后，把被它完全包住的旧分片删掉，缓存清单不堆小文件。"""
    keep = cache_path(key, begin, end)
    for p in CACHE_DIR.glob("*.json"):
        m = CACHE_RE.match(p.name)
        if not m or m.group("key") != key or p == keep:
            continue
        if m.group("begin") >= begin and m.group("end") <= end:
            try:
                p.unlink()
            except OSError:
                pass


def cache_entries() -> list[dict]:
    """给 /cache 页用的缓存清单（一条 = 一个账号的一份分片）。"""
    out: list[dict] = []
    if not CACHE_DIR.exists():
        return out
    for p in CACHE_DIR.glob("*.json"):
        m = CACHE_RE.match(p.name)
        if not m:
            continue
        key, b, e = m.group("key"), m.group("begin"), m.group("end")
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            data = {}
        rows = sum(len(data.get(k) or []) for k in ("recharge", "consume", "assign", "freeze"))
        consume = round(sum(_f(r.get("amount")) for r in (data.get("consume") or [])), 2)
        try:
            label = settings.get_account(key).get("label") or data.get("label") or key
        except Exception:  # noqa: BLE001
            label = data.get("label") or key
        st = p.stat()
        out.append({
            "mode": "cashflow", "account": key, "accountLabel": label,
            "start": b, "end": e, "rows": rows, "total": consume,
            "jobId": data.get("fetched_at"),
            "savedAt": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
            "sizeKB": round(st.st_size / 1024, 1), "files": [p.name],
            "legacy": False, "stale": False,
        })
    return sorted(out, key=lambda x: x["savedAt"], reverse=True)


def delete_cache(account: str, start: str, end: str) -> dict:
    key = str(account or "")
    if not key or "/" in key or "\\" in key:
        return {"ok": False, "deleted": [], "error": "账号参数不合法"}
    fp = cache_path(key, start, end)
    if fp.exists():
        try:
            fp.unlink()
            return {"ok": True, "deleted": [fp.name], "error": None}
        except OSError as exc:
            return {"ok": False, "deleted": [], "error": str(exc)}
    return {"ok": True, "deleted": [], "error": "没有找到对应的缓存文件"}


# ============================================================ 汇总
def _ts(ms) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(ms) / 1000)
    except (TypeError, ValueError, OSError):
        return None


def _d(ms) -> str:
    t = _ts(ms)
    return t.strftime("%Y-%m-%d") if t else ""


def _day(e: dict) -> str:
    """交易日期：优先 showDate(YYYYMMDD)，其次 creatTime。

    子账户直接投放的账号（消费记录里 settleTime / balanceAmount 全为 null）
    只有 showDate 标明消耗归属日，用它才不会把整月消耗挤到一天。
    """
    sd = e.get("showDate")
    if sd:
        s = str(sd)
        if len(s) == 8 and s.isdigit():
            return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return _d(e.get("creatTime"))


def _t(ms) -> str:
    t = _ts(ms)
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else ""


def _f(v) -> float:
    try:
        return round(float(v or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _merchant_alloc(assign_rows: list[dict], pin_name: str) -> tuple[float, dict[str, float], bool]:
    """统计「商家账户 ↔ 指定 pin」的净划入金额与按日明细。

    不计入「pin ↔ 京东联盟专用账户」这类子口袋内部挪动，避免与联盟消费重复扣减。
    """
    by_day: dict[str, float] = defaultdict(float)
    total = 0.0
    has_any = False
    if not pin_name:
        return 0.0, {}, False
    for a in assign_rows or []:
        if a.get("statusName") and "成功" not in str(a.get("statusName")):
            continue
        ap = a.get("assignPin") or ""
        tp = a.get("targetPin") or ""
        amt = _f(a.get("amount"))
        if not amt:
            continue
        delta = 0.0
        if ap == "商家账户" and tp == pin_name:
            delta = amt
        elif ap == pin_name and tp == "商家账户":
            delta = -amt
        else:
            continue
        has_any = True
        total += delta
        day = _d(a.get("createTime"))
        if day:
            by_day[day] = round(by_day[day] + delta, 2)
    return round(total, 2), {k: round(v, 2) for k, v in by_day.items()}, has_any


def build(data: dict) -> dict:
    """单账号：标准化成事件列表 + 汇总数字（真实首笔期初、对账差额、商家户划入）。"""
    acc = data.get("account")
    label = data.get("label") or acc
    aid = data.get("account_id") or 0
    bal = data.get("balance") or {}
    cash = _f(bal.get("cashBalance"))
    raw_assign = data.get("assign") or []
    raw_consume = data.get("consume") or []
    raw_recharge = data.get("recharge") or []

    events: list[dict] = []
    for r in raw_recharge:
        if r.get("statusName") and "成功" not in str(r.get("statusName")):
            continue
        events.append({
            "account": acc, "label": label, "account_id": aid,
            "kind": "充值", "dir": "收入", "type": r.get("orderTypeName") or "充值",
            "date": _d(r.get("createDate")), "book_time": _t(r.get("updateDate")),
            "amount": _f(r.get("amount")),
            "balance": _f(r.get("balanceAmount")) if r.get("balanceAmount") is not None else None,
            "no": r.get("orderFrom") or r.get("pk"),
            "fund": r.get("amountOwnership") or r.get("nickname") or "",
            "remark": r.get("remarkDesc") or r.get("remark") or "",
        })
    for c in raw_consume:
        events.append({
            "account": acc, "label": label, "account_id": aid,
            "kind": "消费", "dir": "支出", "type": c.get("orderTypeName") or "扣费",
            "date": _day(c), "book_time": _t(c.get("settleTime")),
            "amount": _f(c.get("amount")),
            "balance": _f(c.get("balanceAmount")) if c.get("balanceAmount") is not None else None,
            "no": c.get("pk"), "fund": c.get("pin") or c.get("nickname") or "",
            "remark": c.get("invoiceApplyTypeName") or "",
        })
    merchant_assign_pairs: list[dict] = []
    for a in raw_assign:
        if a.get("statusName") and "成功" not in str(a.get("statusName")):
            continue
        ap = a.get("assignPin") or ""
        tp = a.get("targetPin") or ""
        amt = _f(a.get("amount"))
        dt = _d(a.get("createTime"))
        if (ap == "商家账户" or tp == "商家账户") and amt:
            merchant_assign_pairs.append({"date": dt, "from": ap, "to": tp, "amount": amt})
        events.append({
            "account": acc, "label": label, "account_id": aid,
            "kind": "分配", "dir": "转入" if a.get("assignType") == 1 else "转出",
            "type": a.get("assignTypeName") or "分配",
            "date": dt, "book_time": _t(a.get("createTime")),
            "amount": amt, "balance": None, "no": a.get("pk"),
            "fund": f"{ap} → {tp}",
            "remark": a.get("remark") or "",
        })
    for f in data.get("freeze") or []:
        amt = _f(f.get("costAmount") or f.get("amount"))
        if not amt:
            continue
        events.append({
            "account": acc, "label": label, "account_id": aid,
            "kind": "冻结", "dir": "支出", "type": f.get("channelName") or "冻结",
            "date": _d(f.get("createDate")), "book_time": str(f.get("actionTime") or "")[:19],
            "amount": amt, "balance": None, "no": f.get("pk"),
            "fund": f.get("pin") or "", "remark": f.get("remark") or "",
        })
    events.sort(key=lambda e: (e["book_time"] or e["date"], e["kind"]))

    consume_sum = round(sum(e["amount"] for e in events if e["kind"] == "消费"), 2)
    recharge_sum = round(sum(e["amount"] for e in events if e["kind"] == "充值"), 2)
    assign_in = round(sum(e["amount"] for e in events
                          if e["kind"] == "分配" and e["dir"] == "转入"), 2)
    assign_out = round(sum(e["amount"] for e in events
                           if e["kind"] == "分配" and e["dir"] == "转出"), 2)

    # 期初余额：有 balanceAmount 的商家总户从「首笔已结算结余」推算真实期初，并计算对账差额；
    # 无 balanceAmount 的子账号先退回当前余额倒推，后续由 reconcile_hierarchy 升级为「划入净额倒推」。
    settled = sorted(
        [e for e in events
         if e["kind"] in ("充值", "消费") and e["balance"] is not None and e["balance"] > 0],
        key=lambda e: (e["book_time"] or e["date"], str(e.get("no") or "")),
    )
    if settled:
        first = settled[0]
        if first["kind"] == "充值":
            begin_bal = round(first["balance"] - first["amount"], 2)
        else:
            begin_bal = round(first["balance"] + first["amount"], 2)
        last_bal = settled[-1]["balance"]
        begin_from = "首笔结余推算"
        reconcile_gap = round(last_bal - (begin_bal + recharge_sum - consume_sum), 2)
        if abs(reconcile_gap) <= 0.02:
            reconcile_gap = 0.0
    else:
        last_bal = None
        begin_bal = round(cash + consume_sum - recharge_sum, 2)
        begin_from = "当前余额倒推"
        reconcile_gap = None

    pins_meta = [
        {"userId": p.get("userId"), "pinName": p.get("pinName") or p.get("nickname") or ""}
        for p in (data.get("pins") or [])
    ]
    pin_name = ""
    for pm in pins_meta:
        if aid and pm.get("userId") == aid and pm.get("pinName"):
            pin_name = pm["pinName"]
            break
    if not pin_name and len(pins_meta) == 1:
        pin_name = pins_meta[0].get("pinName") or ""

    master_ids = sorted({str(r.get("masterId")) for r in raw_recharge if r.get("masterId")})
    has_merchant_ledger = bool(settled) or any(
        (c.get("pin") == "商家账户") for c in raw_consume
    )
    alloc_net, alloc_by_day, has_merchant_assign = _merchant_alloc(raw_assign, pin_name)

    s = data.get("summary") or {}
    info = data.get("consume_info") or {}
    details = info.get("details") or []
    cash_cost = _f(s.get("rtbTotalCost") or (details[0].get("cashCost") if details else 0))
    award_cost = _f(details[0].get("awardCost") if details else 0)
    total_cost = _f((details[0].get("totalCost") if details else 0) or cash_cost)

    days = sorted({e["date"] for e in events if e["kind"] == "消费" and e["date"]})
    day_avg = round(consume_sum / len(days), 2) if days else 0.0

    return {
        "account": acc, "label": label, "account_id": aid,
        "range": data.get("range") or {}, "fetched_at": data.get("fetched_at") or "",
        "cash_balance": cash, "award_balance": _f(bal.get("awardBalance")),
        "begin_balance": begin_bal,
        "settled_balance": round(last_bal, 2) if last_bal is not None else None,
        "begin_from": begin_from,
        "reconcile_gap": reconcile_gap,
        "recharge_sum": recharge_sum, "consume_sum": consume_sum,
        "cash_cost": cash_cost, "award_cost": award_cost, "total_cost": total_cost,
        "assign_in": assign_in, "assign_out": assign_out,
        "pin_name": pin_name, "pins_meta": pins_meta, "master_ids": master_ids,
        "has_merchant_ledger": has_merchant_ledger,
        "alloc_net": alloc_net, "alloc_by_day": alloc_by_day,
        "has_merchant_assign": has_merchant_assign,
        "merchant_assign_pairs": merchant_assign_pairs,
        "active_days": len(days), "day_avg": day_avg,
        "last_cost_day": days[-1] if days else "",
        "cover_days": round(cash / day_avg, 1) if day_avg else None,
        "events": events,
    }


def date_list(begin: str, end: str) -> list[str]:
    out = []
    try:
        d0 = datetime.strptime(begin, "%Y-%m-%d")
        d1 = datetime.strptime(end, "%Y-%m-%d")
    except (TypeError, ValueError):
        return out
    while d0 <= d1:
        out.append(d0.strftime("%Y-%m-%d"))
        d0 += timedelta(days=1)
    return out


def daily_rows(accs: list[dict], begin: str, end: str) -> list[dict]:
    """日期 × 账号 的每日流水（消耗按交易日期归属）。"""
    dates = date_list(begin, end)
    out = []
    for a in accs:
        if not a["consume_sum"] and not a["recharge_sum"]:
            continue                      # 无投放的账号不占每日表
        byday: dict[str, dict] = defaultdict(lambda: {"types": defaultdict(float),
                                                      "recharge": 0.0, "assign": 0.0,
                                                      "balance": None})
        for e in a["events"]:
            day = e["date"]
            if not day:
                continue
            rec = byday[day]
            if e["kind"] == "消费":
                rec["types"][e["type"]] += e["amount"]
            elif e["kind"] == "充值":
                rec["recharge"] += e["amount"]
            elif e["kind"] == "分配":
                rec["assign"] += e["amount"] if e["dir"] == "转入" else -e["amount"]
            if e["balance"] is not None:
                rec["balance"] = e["balance"]
        rolling = a["begin_balance"]
        alloc_by_day = a.get("alloc_by_day") or {}
        for day in dates:
            rec = byday.get(day)
            cost = round(sum((rec["types"] or {}).values()), 2) if rec else 0.0
            recharge = round(rec["recharge"], 2) if rec else 0.0
            assign = round(rec["assign"], 2) if rec else 0.0
            alloc = round(alloc_by_day.get(day, 0.0), 2)
            rolling = round(rolling + recharge - cost, 2)
            bal = rec["balance"] if rec and rec["balance"] is not None else rolling
            if rec and rec["balance"] is not None:
                rolling = rec["balance"]      # 以接口为准，顺便纠掉推算误差
            out.append({"date": day, "account": a["account"], "label": a["label"],
                        "types": dict(rec["types"]) if rec else {}, "consume": cost,
                        "recharge": recharge, "assign": assign, "alloc": alloc,
                        "balance": bal})
    return out


def reconcile_hierarchy(accs: list[dict], daily: list[dict], begin: str, end: str) -> dict:
    """识别商家资金户主子关系，做去重对账、子账号划入滚算、主投余量拆分。

    规则：
      * 配置优先（accounts.json 的 parent 字段）；未配置时自动兜底（同 masterId 或
        子账号 account_id 出现在父账号 pins 列表里）。
      * 主账号（资金户总账）抓到的消费与充值已包含全部子账号，因此合计（totals）只汇总
        顶层账号（in_totals=True），零重复。
      * 子账号（无 balanceAmount）改为用「商家账户净划入（alloc_net）」倒推期初并滚算结余，
        排除「pin ↔ 京东联盟专用账户」内部口袋挪动。
      * 仅存在子账号缓存、缺少父账号缓存时平滑降级为 standalone，不报错。
    """
    by_key = {a["account"]: a for a in accs}
    parent_map: dict[str, str] = {}
    for a in accs:
        key = a["account"]
        cfg_p = ""
        try:
            cfg_p = (settings.get_account(key).get("parent") or "").strip()
        except Exception:  # noqa: BLE001
            cfg_p = ""
        if cfg_p and cfg_p in by_key and cfg_p != key:
            parent_map[key] = cfg_p
            continue
        if not a.get("has_merchant_ledger"):
            aid = a.get("account_id") or 0
            a_mids = set(a.get("master_ids") or [])
            for p in accs:
                pk = p["account"]
                if pk == key or not p.get("has_merchant_ledger"):
                    continue
                p_pin_ids = {pm.get("userId") for pm in (p.get("pins_meta") or []) if pm.get("userId")}
                p_mids = set(p.get("master_ids") or [])
                if (aid and aid in p_pin_ids) or (a_mids and (a_mids & p_mids)):
                    parent_map[key] = pk
                    break

    children_map: dict[str, list[str]] = defaultdict(list)
    for a in accs:
        pk = parent_map.get(a["account"])
        if pk and pk in by_key:
            children_map[pk].append(a["account"])

    for a in accs:
        key = a["account"]
        pk = parent_map.get(key) or ""
        kids = children_map.get(key) or []
        if pk:
            role = "child"
        elif kids:
            role = "parent"
        else:
            role = "standalone"
        a["role"] = role
        a["parent"] = pk
        a["parent_label"] = by_key[pk]["label"] if pk else ""
        a["children"] = list(kids)
        a["in_totals"] = role != "child"

    dates = date_list(begin, end)
    daily_by_acc: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in daily:
        daily_by_acc[r["account"]][r["date"]] = r

    # 子账号：升级期初为「划入净额倒推」，并用 alloc - consume 重算每日滚动结余
    for a in accs:
        if a["role"] != "child":
            continue
        a["direct_recharge"] = a["recharge_sum"]
        if a.get("has_merchant_assign") or a.get("alloc_net"):
            alloc_net = round(float(a.get("alloc_net") or 0.0), 2)
            a["begin_balance"] = round(a["cash_balance"] + a["consume_sum"] - alloc_net, 2)
            a["begin_from"] = "划入净额倒推"
            rolling = a["begin_balance"]
            for day in dates:
                r = daily_by_acc.get(a["account"], {}).get(day)
                if not r:
                    continue
                rolling = round(rolling + (r.get("alloc") or 0.0) - (r.get("consume") or 0.0), 2)
                r["balance"] = rolling

    # 父账号：资金户汇总、识别未接入的活跃子号、拆出「主投余量」
    groups: list[dict] = []
    for a in accs:
        if a["role"] == "child":
            continue
        if a["role"] == "standalone":
            groups.append({"kind": "standalone", "account": a})
            continue

        kids = [by_key[ck] for ck in a["children"]]
        known_pins = {a.get("pin_name") or "", "商家账户", "京东联盟专用账户"}
        child_aids = {c.get("account_id") or 0 for c in kids if c.get("account_id")}
        for c in kids:
            if c.get("pin_name"):
                known_pins.add(c["pin_name"])
        for pm in a.get("pins_meta") or []:
            if pm.get("userId") in child_aids and pm.get("pinName"):
                known_pins.add(pm["pinName"])
        known_pins.discard("")

        other_alloc_map: dict[str, float] = defaultdict(float)
        other_seen: set[str] = set()
        for pair in a.get("merchant_assign_pairs") or []:
            fp = pair.get("from") or ""
            tp = pair.get("to") or ""
            amt = _f(pair.get("amount"))
            if fp == "商家账户" and tp and tp not in known_pins:
                other_seen.add(tp)
                other_alloc_map[tp] += amt
            elif tp == "商家账户" and fp and fp not in known_pins:
                other_seen.add(fp)
                other_alloc_map[fp] -= amt
        other_pins = sorted(other_seen)
        other_pin_allocs = {k: round(other_alloc_map[k], 2) for k in other_pins}
        other_alloc = round(sum(other_pin_allocs.values()), 2)

        group_cash = round(a["cash_balance"] + sum(c["cash_balance"] for c in kids), 2)
        a["group_cash_balance"] = group_cash
        a["group_cover_days"] = (
            round((a["settled_balance"] if (other_pins and a["settled_balance"] is not None)
                   else group_cash) / a["day_avg"], 1)
            if a["day_avg"] else None
        )
        a["other_pins"] = other_pins
        a["other_pin_allocs"] = other_pin_allocs
        a["other_alloc"] = other_alloc

        self_consume = round(a["consume_sum"] - sum(c["consume_sum"] for c in kids), 2)
        self_by_day: dict[str, float] = {}
        for day in dates:
            p_day = (daily_by_acc.get(a["account"], {}).get(day) or {}).get("consume") or 0.0
            c_day = sum((daily_by_acc.get(c["account"], {}).get(day) or {}).get("consume") or 0.0
                        for c in kids)
            val = round(p_day - c_day, 2)
            self_by_day[day] = 0.0 if val < 0 else val
        self_active_days = sum(1 for v in self_by_day.values() if v > 0)
        self_day_avg = round(self_consume / self_active_days, 2) if self_active_days else 0.0

        if not other_pins:
            self_label = f"{a['label']}（主投）"
            self_begin = (round(a["cash_balance"] + self_consume - a["alloc_net"], 2)
                          if a.get("has_merchant_assign") else None)
            self_cover = round(a["cash_balance"] / self_day_avg, 1) if self_day_avg > 0 else None
        else:
            self_label = f"{a['label']}（主投+同户其他）"
            self_begin = None
            self_cover = None

        a["self_slice"] = {
            "key": f"{a['account']}__self",
            "label": self_label,
            "short_label": f"{a['label']}(含其他)" if other_pins else f"{a['label']}(主投)",
            "account_id": a["account_id"],
            "cash_balance": a["cash_balance"],
            "begin_balance": self_begin,
            "alloc_net": a["alloc_net"],
            "consume_sum": self_consume,
            "active_days": self_active_days,
            "day_avg": self_day_avg,
            "cover_days": self_cover,
            "daily": self_by_day,
            "other_pins": other_pins,
            "other_pin_allocs": other_pin_allocs,
            "other_alloc": other_alloc,
        }
        groups.append({"kind": "group", "parent": a, "children": kids})

    # 去重拆分后的每日消费列（每一天横向相加 == 当日顶层去重总消费）
    split_cols: list[dict] = []
    for g in groups:
        if g["kind"] == "group":
            p = g["parent"]
            sl = p["self_slice"]
            split_cols.append({
                "key": sl["key"],
                "label": sl["short_label"],
                "is_child": False,
                "parent_label": p["label"],
            })
            for c in g["children"]:
                if c["consume_sum"] > 0:
                    split_cols.append({
                        "key": c["account"],
                        "label": c["label"],
                        "is_child": True,
                        "parent_label": p["label"],
                    })
        else:
            a = g["account"]
            if a["consume_sum"] > 0:
                split_cols.append({
                    "key": a["account"],
                    "label": a["label"],
                    "is_child": False,
                    "parent_label": "",
                })

    split_by_day: dict[str, dict[str, float]] = {}
    split_totals: dict[str, float] = {}
    for day in dates:
        row_map: dict[str, float] = {}
        for g in groups:
            if g["kind"] == "group":
                p = g["parent"]
                sl = p["self_slice"]
                row_map[sl["key"]] = round(sl["daily"].get(day, 0.0), 2)
                for c in g["children"]:
                    if c["consume_sum"] > 0:
                        cv = (daily_by_acc.get(c["account"], {}).get(day) or {}).get("consume") or 0.0
                        row_map[c["account"]] = round(cv, 2)
            else:
                a = g["account"]
                if a["consume_sum"] > 0:
                    av = (daily_by_acc.get(a["account"], {}).get(day) or {}).get("consume") or 0.0
                    row_map[a["account"]] = round(av, 2)
        split_by_day[day] = row_map
        top_day = sum((daily_by_acc.get(a["account"], {}).get(day) or {}).get("consume") or 0.0
                      for a in accs if a["in_totals"])
        split_totals[day] = round(top_day, 2)

    top = [a for a in accs if a["in_totals"]]
    cash_tot = round(sum(a["cash_balance"] for a in accs), 2)
    settled_tot = round(sum(
        (a["settled_balance"] if a["settled_balance"] is not None else a["cash_balance"])
        for a in top
    ), 2)
    begin_tot = round(sum(a["begin_balance"] for a in top), 2)
    rech_tot = round(sum(a["recharge_sum"] for a in top), 2)
    cons_tot = round(sum(a["consume_sum"] for a in top), 2)
    gap_tot = round(sum((a.get("reconcile_gap") or 0.0) for a in top), 2)
    day_avg_tot = round(sum(a["day_avg"] for a in top), 2)
    totals = {
        "cash": cash_tot,
        "settled": settled_tot,
        "begin": begin_tot,
        "recharge": rech_tot,
        "consume": cons_tot,
        "reconcile_gap": 0.0 if abs(gap_tot) <= 0.02 else gap_tot,
        "day_avg": day_avg_tot,
        "cover_days": round(cash_tot / day_avg_tot, 1) if day_avg_tot else None,
        "recharge_groups": sum(1 for a in top if a["recharge_sum"]),
    }

    return {
        "groups": groups,
        "daily_split": {"columns": split_cols, "by_day": split_by_day, "totals": split_totals},
        "totals": totals,
    }


def default_range(days: int = 30) -> tuple[str, str]:
    """默认区间：含今天在内往前 N 天。"""
    end = settings.today()
    return (end - timedelta(days=max(1, days) - 1)).isoformat(), end.isoformat()


def snapshot(begin: str = "", end: str = "") -> dict:
    """页面用的数据快照：读本地缓存并按天拼接，不触发任何请求。

    没给区间就退回近 30 天。缺哪些日子、要不要补抓由 gap_plan 决定，
    页面只展示结果；缓存清单统一去 /cache 页看。
    """
    if not (begin and end):
        begin, end = default_range(30)
    raw = load_spliced(begin, end)
    accs = [build(d) for d in raw]
    plan = gap_plan(begin, end)
    gap_days = sorted({d for sp in plan.values() for s, e in sp for d in date_list(s, e)})
    base = {"ok": True, "empty": not accs, "accounts": [], "daily": [],
            "begin": begin, "end": end,
            "gaps": [{"account": k,
                      "label": (settings.get_account(k).get("label") or k),
                      "spans": [[s, e] for s, e in sp],
                      "days": sum(len(date_list(s, e)) for s, e in sp)}
                     for k, sp in plan.items()],
            "gapDays": len(gap_days),
            "gapRange": [gap_days[0], gap_days[-1]] if gap_days else [],
            "labels": [],
            "groups": [],
            "daily_split": {"columns": [], "by_day": {}, "totals": {}},
            "totals": {"cash": 0, "settled": 0, "begin": 0, "recharge": 0, "consume": 0,
                       "reconcile_gap": 0, "day_avg": 0, "cover_days": None, "recharge_groups": 0}}
    if not accs:
        base["empty"] = True
        return base
    daily = daily_rows(accs, begin, end)
    hier = reconcile_hierarchy(accs, daily, begin, end)
    base.update({
        "empty": False, "accounts": accs, "daily": daily,
        "groups": hier["groups"],
        "daily_split": hier["daily_split"],
        "fetched_at": max((a["fetched_at"] for a in accs), default=""),
        "labels": [a["label"] for a in accs],
        "missing": [a["label"] for a in settings.ad_accounts()
                    if a["key"] not in {x["account"] for x in accs}],
        "totals": hier["totals"],
    })
    return base


# ============================================================ 柱状图
def _fmt_money(v: float) -> str:
    return f"{v / 10000:.1f}万" if abs(v) >= 10000 else f"{v:,.0f}"


def chart_svg(label: str, dates: list[str], rec: list[float], con: list[float],
              w: int = 1400, half: int = 120, top: int = 26, bottom: int = 34,
              up_label: str = "充值",
              empty_hint: str = "本期无充值记录（余额由内部划转补入）") -> str:
    """一张「上绿=充值/划入、下红=消费、上下各自独立刻度」的图。

    上下高度按「有充值的天数 : 有消费的天数」分配（限制在 1:2 ~ 1:1）：
    充值通常一个月只发生几天，固定对半分会让上半区大片留白、绿柱被压扁，
    所以默认给下方消费留 2/3 的高度；充值频繁的账号自动回到 1:1。
    """
    pad_l, pad_r = 78, 22
    span = half * 2                              # 0 线上下合计高度
    h = top + span + bottom
    plot_w = w - pad_l - pad_r
    n = max(len(dates), 1)
    step = plot_w / n
    bar_w = max(6.0, min(24.0, step * 0.55))
    mr = max(rec) or 1.0
    mc = max(con) or 1.0
    has_rec = max(rec) > 0

    n_rec = sum(1 for v in rec if v)
    n_con = sum(1 for v in con if v)
    if not has_rec:
        ratio = 0.24                             # 无充值：上面只留一行提示文字的位置
    else:
        ratio = min(max(n_rec / max(n_rec + n_con, 1), 1 / 3), 0.5)
    h_up = round(span * ratio)
    h_dn = span - h_up
    y0 = top + h_up

    p = [f'<div class="cfchart"><div class="cfchd"><b>{label}</b><span>'
         f'<i class="g"></i>{up_label}（上）<i class="r"></i>消费（下）　单位：元</span></div>',
         f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" preserveAspectRatio="none">']
    if has_rec:
        for frac in (0.0, 0.5, 1.0):
            y = y0 - h_up * frac
            p.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="#eeeae4"/>')
            p.append(f'<text x="{pad_l - 8}" y="{y + 3.5:.1f}" text-anchor="end" class="ax">'
                     f'{_fmt_money(mr * frac)}</text>')
    else:
        p.append(f'<text x="{pad_l + plot_w / 2:.1f}" y="{top + h_up / 2 + 4:.1f}" '
                 f'text-anchor="middle" class="empty">{empty_hint}</text>')
    for frac in (0.0, 0.5, 1.0):
        y = y0 + h_dn * frac
        p.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="#eeeae4"/>')
        if frac:
            p.append(f'<text x="{pad_l - 8}" y="{y + 3.5:.1f}" text-anchor="end" class="ax">'
                     f'{_fmt_money(mc * frac)}</text>')
    p.append(f'<line x1="{pad_l}" y1="{y0}" x2="{w - pad_r}" y2="{y0}" stroke="#c9c2b8"/>')
    for i, d in enumerate(dates):
        x = pad_l + step * i + (step - bar_w) / 2
        if i < len(rec) and rec[i]:
            v = rec[i]
            bh = max(1.5, v / mr * (h_up - 10))
            p.append(f'<rect x="{x:.1f}" y="{y0 - bh:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" '
                     f'fill="#{GREEN}" rx="1.5"><title>{d} {up_label} {v:,.2f}</title></rect>')
            if bh >= h_up * 0.3:
                p.append(f'<text x="{x + bar_w / 2:.1f}" y="{y0 - bh - 4:.1f}" text-anchor="middle" '
                         f'class="v gv">{_fmt_money(v)}</text>')
        if i < len(con) and con[i]:
            v = con[i]
            bh = max(1.5, v / mc * (h_dn - 10))
            p.append(f'<rect x="{x:.1f}" y="{y0:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" '
                     f'fill="#{RED}" rx="1.5"><title>{d} 消费 {v:,.2f}</title></rect>')
            if bh >= h_dn * 0.3:
                p.append(f'<text x="{x + bar_w / 2:.1f}" y="{y0 + bh + 11:.1f}" text-anchor="middle" '
                         f'class="v rv">{_fmt_money(v)}</text>')
    for i, d in enumerate(dates):
        if i % 2:
            continue
        x = pad_l + step * i + step / 2
        p.append(f'<text x="{x:.1f}" y="{y0 + h_dn + 18:.1f}" text-anchor="middle" '
                 f'class="ax">{d[5:]}</text>')
    p.append("</svg></div>")
    return "".join(p)


def charts_html(snap: dict) -> str:
    accs = snap.get("accounts") or []
    daily = snap.get("daily") or []
    dates = date_list(snap["begin"], snap["end"])
    if "groups" not in snap:
        hier = reconcile_hierarchy(accs, daily, snap["begin"], snap["end"])
        groups = hier["groups"]
    else:
        groups = snap["groups"]
    mat = {(r["date"], r["account"]): r for r in daily}
    top_accs = [a for a in accs if a.get("in_totals", True) and (a["consume_sum"] or a["recharge_sum"])]

    blocks = []
    # 1. 全资金户合计（严格去重）
    rec_all = [sum((mat.get((d, a["account"])) or {}).get("recharge") or 0 for a in top_accs) for d in dates]
    con_all = [sum((mat.get((d, a["account"])) or {}).get("consume") or 0 for a in top_accs) for d in dates]
    blocks.append(chart_svg("全资金户合计（去重）", dates, rec_all, con_all))

    # 2. 按资金户分组输出，子账号上绿展示商家户划入而非重复充值
    for g in groups:
        if g["kind"] == "group":
            p = g["parent"]
            if p["consume_sum"] or p["recharge_sum"]:
                rec = [(mat.get((d, p["account"])) or {}).get("recharge") or 0 for d in dates]
                con = [(mat.get((d, p["account"])) or {}).get("consume") or 0 for d in dates]
                blocks.append(chart_svg(f"{p['label']}（资金户 · 含子号）", dates, rec, con))
            for c in g["children"]:
                if not (c["consume_sum"] or c.get("alloc_net")):
                    continue
                rec = [max(0.0, (mat.get((d, c["account"])) or {}).get("alloc") or 0.0) for d in dates]
                con = [(mat.get((d, c["account"])) or {}).get("consume") or 0 for d in dates]
                blocks.append(chart_svg(
                    f"└ {c['label']}（子账号 · 划入 vs 消费）",
                    dates, rec, con,
                    up_label="划入",
                    empty_hint="本期无资金划入记录",
                ))
        else:
            a = g["account"]
            if a["consume_sum"] or a["recharge_sum"]:
                rec = [(mat.get((d, a["account"])) or {}).get("recharge") or 0 for d in dates]
                con = [(mat.get((d, a["account"])) or {}).get("consume") or 0 for d in dates]
                blocks.append(chart_svg(a["label"], dates, rec, con))
    return "".join(blocks)


# ============================================================ 导出
def xlsx_bytes(accs: list[dict], daily: list[dict], begin: str, end: str,
               snap: dict | None = None) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    rng = f"{begin} ~ {end}"
    if snap and "groups" in snap and "totals" in snap:
        groups = snap["groups"]
        totals = snap["totals"]
    else:
        hier = reconcile_hierarchy(accs, daily, begin, end)
        groups = hier["groups"]
        totals = hier["totals"]
    by_key = {a["account"]: a for a in accs}
    grp_fill = PatternFill("solid", fgColor="EDF4FB")
    grp_font = Font(bold=True, size=10)
    tot_fill = PatternFill("solid", fgColor="E2EAF4")
    tot_font = Font(bold=True, size=10)
    role_cn = {"parent": "资金户总账", "child": "子账号", "standalone": "独立账号"}

    # 01 账号汇总（按资金户分层，合计严格去重）
    head = ["账号 / 资金户", "层级", "账户ID", "当前可用余额(¥)", "资金户昨结总余(¥)",
            "区间期初(¥)", "外部充值/划入(¥)", "区间消费(¥)", "其中现金(¥)", "其中红包(¥)",
            "对账差额(¥)", "有消耗天数", "日均消费(¥)", "可撑(天)", "口径说明"]
    ws = wb.create_sheet("01 账号汇总")
    ws.append(head)
    for i, w in enumerate([22, 12, 14, 15, 16, 14, 16, 14, 12, 11, 13, 11, 13, 10, 44], 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    def _style_row(sheet, row_idx: int, fill=None, font=None):
        for c in sheet[row_idx]:
            if fill:
                c.fill = fill
            if font:
                c.font = font

    for g in groups:
        if g["kind"] == "group":
            p = g["parent"]
            gap = p.get("reconcile_gap")
            note = f"{rng}｜期初{p['begin_from']}（含全部子号，不重复计入子行）"
            if gap:
                note += f"｜对账差额 {gap:+,.2f}（可能缺未结算日）"
            ws.append([p["label"], "资金户总账", p["account_id"], p["group_cash_balance"],
                       p["settled_balance"], p["begin_balance"], p["recharge_sum"],
                       p["consume_sum"], p["cash_cost"], p["award_cost"],
                       gap, p["active_days"], p["day_avg"] or None,
                       p.get("group_cover_days"), note])
            _style_row(ws, ws.max_row, grp_fill, grp_font)

            sl = p["self_slice"]
            sl_note = "主投余量 = 资金户总消费 − 已接入子账号消费"
            if sl.get("other_pins"):
                sl_note += f"｜含未接入子号：{', '.join(sl['other_pins'])}（划入 {sl['other_alloc']:,.2f}）"
            ws.append([f"  └ {sl['label']}", "主投余量", p["account_id"], p["cash_balance"],
                       None, sl["begin_balance"], sl["alloc_net"], sl["consume_sum"],
                       None, None, None, sl["active_days"], sl["day_avg"] or None,
                       sl["cover_days"], sl_note])

            for c in g["children"]:
                cnote = f"{rng}｜期初{c['begin_from']}"
                if c.get("direct_recharge"):
                    cnote += f"（含直充 {c['direct_recharge']:,.2f}，已在资金户计入）"
                ws.append([f"  └ {c['label']}", "子账号", c["account_id"], c["cash_balance"],
                           None, c["begin_balance"], c.get("alloc_net"), c["consume_sum"],
                           c["cash_cost"], c["award_cost"], None, c["active_days"],
                           c["day_avg"] or None, c["cover_days"], cnote])
        else:
            a = g["account"]
            gap = a.get("reconcile_gap")
            note = f"{rng}｜期初{a['begin_from']}"
            if gap:
                note += f"｜对账差额 {gap:+,.2f}"
            ws.append([a["label"], "独立账号", a["account_id"], a["cash_balance"],
                       a["settled_balance"], a["begin_balance"], a["recharge_sum"],
                       a["consume_sum"], a["cash_cost"], a["award_cost"],
                       gap, a["active_days"], a["day_avg"] or None,
                       a["cover_days"], note])

    top_accs = [a for a in accs if a.get("in_totals", True)]
    ws.append(["合计（去重）", "顶层汇总", "", totals["cash"], totals["settled"],
               totals["begin"], totals["recharge"], totals["consume"],
               round(sum(a["cash_cost"] for a in top_accs), 2),
               round(sum(a["award_cost"] for a in top_accs), 2),
               totals["reconcile_gap"] or 0.0, "", totals["day_avg"] or None,
               totals["cover_days"], "仅汇总资金户总账与独立账号，不含子账号重复项"])
    _style_row(ws, ws.max_row, tot_fill, tot_font)

    # 02 每日流水
    ws2 = wb.create_sheet("02 每日流水")
    ws2.append(["日期", "账号", "层级", "快车(¥)", "全站营销(¥)", "京东联盟(¥)", "其他(¥)",
                "当日消费合计(¥)", "当日充值(¥)", "分配净额(¥)", "结算后结余(¥)"])
    for i, w in enumerate([12, 14, 12, 12, 14, 14, 11, 16, 13, 13, 15], 1):
        ws2.column_dimensions[get_column_letter(i)].width = w
    for r in daily:
        a = by_key.get(r["account"]) or {}
        role = a.get("role", "standalone")
        types = r["types"] or {}
        known = sum(v for k, v in types.items() if k in TYPE_ORDER)
        is_child = role == "child"
        ws2.append([
            r["date"], r["label"], role_cn.get(role, "独立账号"),
            types.get("快车扣费") or None,
            types.get("全站营销扣费") or None,
            types.get("京东联盟扣费") or None,
            round(sum(types.values()) - known, 2) or None,
            r["consume"] or None,
            None if is_child else (r["recharge"] or None),
            (r.get("alloc") if is_child else r["assign"]) or None,
            r["balance"],
        ])

    # 03 明细流水
    ws3 = wb.create_sheet("03 明细流水")
    ws3.append(["记账时间", "交易日期", "账号", "层级", "账户ID", "类型", "方向", "金额(¥)",
                "记账后结余(¥)", "单号", "资金账户", "备注"])
    for i, w in enumerate([20, 12, 14, 12, 14, 16, 8, 13, 15, 16, 26, 26], 1):
        ws3.column_dimensions[get_column_letter(i)].width = w
    detail_role = {"parent": "资金户总账", "child": "子账号明细", "standalone": "独立账号"}
    rows = [e for a in accs for e in a["events"]]
    rows.sort(key=lambda e: (e["book_time"] or e["date"]), reverse=True)
    for e in rows:
        role = (by_key.get(e["account"]) or {}).get("role", "standalone")
        ws3.append([e["book_time"], e["date"], e["label"], detail_role.get(role, "独立账号"),
                    e["account_id"], e["type"], e["dir"], e["amount"], e["balance"],
                    str(e["no"] or ""), e["fund"], e["remark"]])

    for w in (ws, ws2, ws3):
        for c in w[1]:
            c.fill = HEAD_FILL
            c.font = HEAD_FONT
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        w.freeze_panes = "A2"
        w.row_dimensions[1].height = 26
        num_start = 4 if w is not ws3 else 8
        for row in w.iter_rows(min_row=2):
            for c in row:
                c.border = BORDER
                if c.column >= num_start and isinstance(c.value, (int, float)):
                    c.number_format = "#,##0.00"

    # 04 口径说明
    ws4 = wb.create_sheet("04 口径说明")
    ws4.column_dimensions["A"].width = 22
    ws4.column_dimensions["B"].width = 110

    def note(k, v):
        ws4.append([k, v])

    ws4.append(["项目", "说明"])
    note("数据区间", rng)
    note("数据来源", "京准通 账户中心 → 财务记录（https://jzt.jd.com/account/#/financialRecord）")
    note("主子账号去重", "主账号（资金户总账）抓到的消费与充值已包含全部子账号；"
         "因此「合计（去重）」只加总资金户总账与独立账号，子账号单列供核算参考，不会重复扣减或重复计充。")
    note("期初余额与对账差额", "有 balanceAmount 的资金户总账从「首笔已结算结余」推算真实期初，"
         "并给出「对账差额 = 末笔结余 − (期初 + 充值 − 消费)」。差额非 0 通常表示区间内缺少某个未结算日的缓存。")
    note("子账号余额与划入", "接口不返回子账号结余，改为以「商家账户 ↔ 该子号」净划入（alloc_net）倒推期初并滚算每日结余；"
         "不将「pin ↔ 京东联盟专用账户」的内部口袋划转计为外部划出，避免与联盟消费重复扣减。")
    note("未接入子号检测", "自动扫描父账号分配记录中与「商家账户」发生划转但不在本系统配置里的子号，"
         "并在「主投余量」行显式标注，防止误将混入其他子号的余额/消费当作单品主投可撑天数。")
    note("余额口径", "当前可用余额取 subaccount/allbalance/get 的 cashBalance（各 pin 实时真余额）；"
         "资金户昨结总余取末笔已结算 balanceAmount。")
    note("消费", "cashconsume/list；showDate / creatTime = 消耗日，settleTime = 次日 08:45 左右批量扣款")
    note("接口", "POST https://atoms-api.jd.com/financecore/ + allbalance/get、"
                "cashrecharge/list、cashconsume/list、cashassign/list、freeze/list、sumCost/query")
    for c in ws4[1]:
        c.fill = HEAD_FILL
        c.font = HEAD_FONT
    for row in ws4.iter_rows(min_row=2):
        row[0].font = Font(bold=True)
        row[1].alignment = Alignment(wrap_text=True, vertical="top")

    # 05 充值 vs 消费 柱状图（上下两张拼一张，Excel 原生不支持双刻度共用 0 轴）
    ws5 = wb.create_sheet("05 充值vs消费")
    dates = date_list(begin, end)
    names = [a for a in accs if a["consume_sum"] or a["recharge_sum"] or a.get("alloc_net")]
    mat = {(r["date"], r["account"]): r for r in daily}
    up_headers = [f"{a['label']}-划入" if a.get("role") == "child" else f"{a['label']}-充值"
                  for a in names]
    dn_headers = [f"{a['label']}-消费" for a in names]
    ws5.append(["日期"] + up_headers + dn_headers + ["合计-充值(去重)", "合计-消费(去重)"])
    ws5.column_dimensions["A"].width = 10
    for i in range(2, len(names) * 2 + 4):
        ws5.column_dimensions[get_column_letter(i)].width = 14
    for d in dates:
        row = [d[5:]]
        tr = tc = 0.0
        for a in names:
            r = mat.get((d, a["account"])) or {}
            if a.get("role") == "child":
                up_v = max(0.0, r.get("alloc") or 0.0)
            else:
                up_v = r.get("recharge") or 0.0
            if a.get("in_totals", True):
                tr += r.get("recharge") or 0.0
                tc += r.get("consume") or 0.0
            row.append(round(up_v, 2) or None)
        for a in names:
            r = mat.get((d, a["account"])) or {}
            row.append(-round(r.get("consume") or 0, 2) or None)
        row += [round(tr, 2) or None, -round(tc, 2) or None]
        ws5.append(row)
    last = 1 + len(dates)

    def col_max(col: int) -> float:
        return max((abs(float(ws5.cell(row=i, column=col).value or 0))
                    for i in range(2, last + 1)), default=0.0)

    def add_half(title, col, anchor, negative, show_cat, height=3.45):
        ch = BarChart()
        ch.type = "col"
        ch.grouping = "clustered"
        ch.gapWidth = 45
        ch.title = title
        ch.height = height
        ch.width = 15.2
        ch.legend = None
        ch.add_data(Reference(ws5, min_col=col, min_row=1, max_row=last), titles_from_data=True)
        ch.set_categories(Reference(ws5, min_col=1, min_row=2, max_row=last))
        ser = ch.series[0]
        ser.graphicalProperties = GraphicalProperties(solidFill=RED if negative else GREEN)
        ser.graphicalProperties.line.noFill = True
        m = (col_max(col) or 1.0) * 1.15
        ch.y_axis.scaling.min = -m if negative else 0
        ch.y_axis.scaling.max = 0 if negative else m
        ch.y_axis.numFmt = "#,##0.0,"        # 千元，上下刻度宽度一致
        ch.y_axis.majorGridlines = None
        ch.y_axis.delete = False
        ch.x_axis.delete = False
        if not show_cat:
            ch.x_axis.tickLblPos = "none"    # 只藏标签不删轴，两块才能对齐
        ch.x_axis.tickLblSkip = 2
        ch.x_axis.tickMarkSkip = 2
        ws5.add_chart(ch, anchor)

    chart_groups = [("全资金户合计（去重）", 2 + len(names) * 2, 2 + len(names) * 2 + 1, "充值")]
    chart_groups += [
        (f"{a['label']}（子号）" if a.get("role") == "child" else a["label"],
         2 + i, 2 + len(names) + i,
         "划入" if a.get("role") == "child" else "充值")
        for i, a in enumerate(names)
    ]
    row0 = last + 3
    for g_idx, (label, col_rec, col_con, up_lbl) in enumerate(chart_groups):
        top = row0 + g_idx * 16
        cell = ws5.cell(row=top, column=1,
                        value=f"{label}　{up_lbl}（绿·向上） / 消费（红·向下）　单位：千元　{rng}")
        cell.font = Font(bold=True, size=10, color="1F4E79")
        for r in range(top + 1, top + 16):
            ws5.row_dimensions[r].height = 14
        if col_max(col_rec) > 0:
            add_half(f"{up_lbl}（绿，向上）", col_rec, f"A{top + 1}", False, False, 2.45)
            add_half("消费（红，向下）", col_con, f"A{top + 6}", True, True, 4.43)
        else:
            ws5.cell(row=top + 1, column=1,
                     value=f"（本期无{up_lbl}记录）").font = Font(size=9, color="888888")
            add_half(f"消费（红，向下）　本期无{up_lbl}", col_con, f"A{top + 1}", True, True, 7.4)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ============================================================ 后台抓取任务
class Runner:
    """财务流水抓取（单线程串行，逐个账号开一次浏览器）。

    profile_lock 由调用方注入（webapp 的 LoginSession._profile_lock），
    与扫码登录 / 保活 / 其它抓取任务互斥，避免两个 Chromium 抢同一个 Profile。
    """

    def __init__(self, profile_lock=None):
        self._lock = threading.Lock()
        self._profile_lock = profile_lock
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        b, e = default_range(30)
        self._state = {
            "running": False, "account": None, "total": 0, "done": 0,
            "message": "", "error": None, "startedAt": None, "finishedAt": None,
            "range": [b, e], "failed": [],
        }

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    def start(self, begin: str = "", end: str = "") -> dict:
        """按任意区间补抓（begin/end 为 YYYY-MM-DD，跨度上限 370 天）。

        只看「缓存里缺哪几天」：每天都有的账号直接跳过，一段都不缺就什么都不抓。
        """
        if not (begin and end):
            begin, end = default_range(30)
        try:
            d0 = datetime.strptime(begin, "%Y-%m-%d").date()
            d1 = datetime.strptime(end, "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return {"ok": False, "error": "日期格式不对，要 YYYY-MM-DD"}
        if d1 < d0:
            return {"ok": False, "error": "结束日不能早于开始日"}
        if (d1 - d0).days + 1 > 370:
            return {"ok": False, "error": "一次最多抓 370 天，请分段"}
        plan = gap_plan(begin, end)
        if not plan:
            return {"ok": True, "nothing": True, "range": [begin, end],
                    "message": f"{begin} ~ {end} 每一天都有缓存，无需补抓"}
        n_days = sum(len(date_list(s, e)) for sp in plan.values() for s, e in sp)
        with self._lock:
            if self._state["running"]:
                return {"ok": False, "error": "已经在抓了，等这一轮结束"}
            self._state.update({"running": True, "done": 0,
                                "total": len(plan), "account": None,
                                "message": f"缺 {len(plan)} 个账号共 {n_days} 天，"
                                           "排队等待浏览器登录态…",
                                "error": None,
                                "startedAt": settings.now_iso(), "finishedAt": None,
                                "range": [begin, end], "failed": []})
        self._cancel.clear()
        self._thread = threading.Thread(target=self._run, args=(begin, end, plan),
                                        name="cashflow-run", daemon=True)
        self._thread.start()
        return {"ok": True, "range": [begin, end], "accounts": len(plan), "days": n_days}

    def _run(self, begin: str, end: str,
             plan: dict[str, list[tuple[str, str]]]) -> None:
        from . import profile_lock as plock

        keys = list(plan)
        try:
            for i, key in enumerate(keys):
                if self._cancel.is_set():
                    break
                label = settings.get_account(key).get("label") or key
                spans = plan[key]
                with self._lock:
                    self._state.update({"account": label,
                                        "message": f"等待「{label}」浏览器空闲…"})
                try:
                    with plock.hold_compat(self._profile_lock, account=key,
                                           timeout=300, name="cashflow"):
                        with self._lock:
                            self._state.update({"account": label,
                                                "message": f"正在补「{label}」缺的 {span_text(spans)}…"})
                        for raw in fetch_spans(key, spans, begin, end):
                            save(raw)                 # 先按小段落盘
                    merged = _merge_account(key, begin, end)
                    if merged:
                        merged["fetched_at"] = settings.now_iso()
                        save(merged)              # 再拼成整段，下次查询直接命中
                        _cleanup_contained(key, begin, end)
                except Exception as e:  # noqa: BLE001
                    with self._lock:
                        self._state["failed"].append(f"{label}：{type(e).__name__}: {e}")
                with self._lock:
                    self._state["done"] = i + 1
                if i < len(keys) - 1:
                    time.sleep(6 + random.random() * 4)
            with self._lock:
                failed = self._state["failed"]
                self._state.update({
                    "running": False, "account": None, "range": [begin, end],
                    "finishedAt": settings.now_iso(),
                    "message": ("补齐完成" if not failed else
                                f"完成，但有 {len(failed)} 个账号失败"),
                })
        except Exception as e:  # noqa: BLE001
            with self._lock:
                self._state.update({"running": False, "error": f"{type(e).__name__}: {e}",
                                    "message": "抓取失败", "finishedAt": settings.now_iso()})


_runner: Runner | None = None


def runner(profile_lock=None) -> Runner:
    global _runner
    if _runner is None:
        _runner = Runner(profile_lock=profile_lock)
    return _runner
