# -*- coding: utf-8 -*-
"""团长招商活动 · 统一工作台 UI（/activity）。

设计目标：
  1) 首屏即核心数据：默认直达「团长诊断 · 今日实时」，无需长距离下翻；
  2) 吸顶统一控制栏：Tab（团长诊断 / 报名活动 / 报名日历）+ 时间快捷项 + 账号/团长筛选
     固定在顶部导航下方，随时切换、AJAX 局部刷新，不再来回滚回页顶；
  3) 深度融合今日实时：今日实时作为时间轴首个一级状态，完整呈现团长诊断的
     出单概览、团长等级/标签、环比、调动推客数、商品效果评级与近 7 天每日明细。
"""
from __future__ import annotations

import datetime as dt
import html as _html
import json
from urllib.parse import quote

from . import activity, dailystore as ds, itemprobe, pop_orders, report2, settings, unionprice
from .indicators import SZ_AMT, SZ_QTY


def _e(s) -> str:
    return _html.escape("" if s is None else str(s), quote=True)


def _today() -> dt.date:
    return settings.today()


def _yesterday() -> dt.date:
    return _today() - dt.timedelta(days=1)


def _an(v, digits: int = 0) -> str:
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return "—"
    if digits:
        return f"{f:,.{digits}f}"
    return f"{int(round(f)):,}"


def _amoney(v) -> str:
    return _an(v, 2)


def _qoq_html(v, show: bool) -> str:
    if not show or v is None:
        return ""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return ""
    cls = "up" if f > 0 else ("dn" if f < 0 else "")
    sign = "+" if f > 0 else ""
    return f'<span class="qoq {cls}">环比 {sign}{f:.1f}%</span>'


_GRADE_CN = {1: "一级", 2: "二级", 3: "三级", 4: "四级", 5: "五级"}
_EFF_LV = {
    2: ("l2", "单量提升30%+"),
    1: ("l1", "无明显改善"),
    0: ("l0", "不达预期"),
}


def _act_sku_meta(keys: list) -> dict:
    """商品短名/全名/缩略图：取近 30 天商智商品日数据（最近日期优先）。"""
    names: dict = {}
    imgs: dict = {}
    for key in keys:
        try:
            days = ds.days_for(key, "sz_product")[-30:]
        except Exception:  # noqa: BLE001
            days = []
        for day in reversed(days):
            payload = ds.load_day(key, day, "sz_product") or {}
            for r in payload.get("rows") or []:
                sid = str(r.get("sku_id") or "").strip()
                if not sid or sid == "合计":
                    continue
                if r.get("name"):
                    names.setdefault(sid, str(r.get("name")))
                img = str(r.get("img_src") or "").strip()
                if img:
                    if img.startswith("//"):
                        img = "https:" + img
                    imgs.setdefault(sid, img)
    return {"names": names, "imgs": imgs}


def _act_sku_names(keys: list) -> dict:
    return _act_sku_meta(keys)["names"]


def _act_status(start: str, end: str) -> tuple:
    day = _today().isoformat()
    if start and day < start:
        return ("未开始", "wait")
    if end and day > end:
        return ("已结束", "end")
    if start or end:
        return ("进行中", "on")
    return ("—", "end")


def _fmt_rate_range(vals: list) -> str:
    nums = sorted({round(float(v), 2) for v in vals if v not in (None, "")})
    if not nums:
        return "—"

    def _f(v: float) -> str:
        return f"{v:.1f}".rstrip("0").rstrip(".")

    return f"{_f(nums[0])}%" if len(nums) == 1 else f"{_f(nums[0])}~{_f(nums[-1])}%"


def _fmt_period(s: str, e: str) -> str:
    if s and e and s == e:
        return _e(s)
    if s or e:
        return f'{_e(s or "—")} ~ {_e(e or "—")}'
    return "—"


_DB_SUM_KEYS = ("clicks", "uv", "orderCnt", "orderGmv", "preCommAmount",
                "fiOrderCnt", "fiOrderGmv", "payCommAmount")


def _db_num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _sum_db_days(days: dict) -> dict:
    out = {k: 0.0 for k in _DB_SUM_KEYS}
    n = 0
    for row in (days or {}).values():
        if not isinstance(row, dict):
            continue
        n += 1
        for k in _DB_SUM_KEYS:
            out[k] += _db_num(row.get(k))
    out["_n"] = n
    return out


def _db_unsettled_accounts(db_days_map: dict, acc_keys: list, start: str, end: str,
                           yday_iso: str) -> set:
    """找出「数据看板昨天还没结算」的账号。

    数据看板 targetCompare 对未结算的昨天（次日凌晨同步时）会返回全 0 行，
    直到早上 ~09:40 补抓才有数。某账号昨天所有 SKU 的看板行全为 0 时按未结算
    处理，商品效果回退到本地订单明细，不要把全 0 当成真实 0。
    """
    out: set = set()
    if not (start <= yday_iso <= end):
        return out
    for ak in acc_keys:
        rows = [(((info or {}).get("days") or {}).get(yday_iso))
                for info in ((db_days_map.get(ak) or {}).values())]
        rows = [r for r in rows if isinstance(r, dict)]
        if rows and not any(_db_num(r.get(k)) for r in rows for k in _DB_SUM_KEYS):
            out.add(ak)
    return out


def _rec_covers_day(r: dict, day: str) -> bool:
    s0 = str(r.get("startDate") or "")
    e0 = str(r.get("endDate") or "")
    if not (s0 or e0):
        return False
    return (not s0 or s0 <= day) and (not e0 or e0 >= day)


def _rec_rank(r: dict) -> tuple:
    """同一天同一 SKU 被多个团长活动覆盖时：佣金+服务费最高者生效（被切给该团长）；
    费率相同按报名操作时间最新者优先。"""
    comm = _db_num(r.get("commission"))
    sf = _db_num(r.get("serviceFee"))
    return (comm + sf, comm, sf, str(r.get("optTime") or ""), str(r.get("startDate") or ""))


_REG_LABELS = {"1": "全店推广", "12": "单品计划"}
_REG_TYPES = ("1", "12")


def _sum_metrics_rows(rows) -> dict:
    out = {k: 0.0 for k in _DB_SUM_KEYS}
    for row in rows:
        if not isinstance(row, dict):
            continue
        for k in _DB_SUM_KEYS:
            out[k] += _db_num(row.get(k))
    return out


def _pct(num, den) -> str:
    n = _db_num(num)
    d = _db_num(den)
    if not d:
        return "—"
    return f"{n / d * 100:.2f}%"


def _sku_link(sid: str, label: str | None = None, cls: str = "skulink",
              title: str = "在新标签打开京东商品页") -> str:
    s = str(sid or "").strip()
    txt = _e(label if label is not None else s)
    if not s or not s.isdigit():
        return txt
    return (f'<a class="{cls}" href="https://item.jd.com/{_e(s)}.html" '
            f'target="_blank" rel="noopener noreferrer" '
            f'onclick="event.stopPropagation()" title="{_e(title)}">{txt}</a>')


def _prod_cell(sid: str, name: str, img: str = "") -> str:
    """商品单元：缩略图 + 精简短名称（title 保留全名），下方 SKU。"""
    s = str(sid or "").strip()
    full = str(name or s).strip()
    disp = report2._short_name(full) or full or s
    img_html = (f'<img src="{_e(img)}" loading="lazy" alt="" '
                'onerror="this.style.visibility=\'hidden\'">'
                if img else '<img alt="" style="visibility:hidden">')
    nm = _sku_link(s, label=disp, cls="nmlink", title=f"打开京东商品页：{full}")
    sid_lnk = _sku_link(s)
    return (f'<div class="prod">{img_html}<div>'
            f'<div class="nm" title="{_e(full)}">{nm}</div>'
            f'<div class="sid">SKU {sid_lnk}</div></div></div>')


ACTIVITY_CSS = """
.act-wrap{max-width:1360px;margin:0 auto;padding:12px 24px 56px}
/* 紧凑页头：单行标题 + 操作 */
.act-head{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;
  padding:8px 0 12px}
.act-head-l{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}
.act-head h1{margin:0;font-family:var(--serif);font-size:24px;font-weight:400;color:var(--ink);
  letter-spacing:-.01em}
.act-meta{font-size:12px;color:var(--muted);display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.act-head-r{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.act-more{position:relative}
.act-more summary{list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:4px;
  height:32px;padding:0 11px;border-radius:8px;border:1px solid var(--hair);background:var(--canvas);
  font-size:12.5px;color:var(--ink);user-select:none}
.act-more summary::-webkit-details-marker{display:none}
.act-more summary:hover{background:var(--soft)}
.act-more-menu{position:absolute;right:0;top:calc(100% + 6px);min-width:210px;
  background:var(--canvas);border:1px solid var(--hair);border-radius:10px;
  box-shadow:var(--shadow-lift);padding:6px;z-index:90;display:flex;flex-direction:column;gap:2px}
.act-more-menu a,.act-more-menu button{display:flex;align-items:center;justify-content:space-between;
  width:100%;text-align:left;padding:7px 10px;border:none;border-radius:7px;background:transparent;
  color:var(--ink);font-size:12.5px;text-decoration:none;cursor:pointer;font-family:inherit}
.act-more-menu a:hover,.act-more-menu button:hover{background:var(--soft)}
.act-more-menu .danger{color:var(--redink)}
.act-more-menu .sep{height:1px;background:var(--hair2);margin:4px 6px}

/* 吸顶统一控制栏：紧贴 62px 顶部导航下方 */
.act-sticky{position:sticky;top:62px;z-index:55;background:rgba(250,249,245,.94);
  -webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px);
  border-top:1px solid var(--hair);border-bottom:1px solid var(--hair);
  margin:0 -24px 14px;padding:9px 24px}
.act-bar{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.act-bar-l,.act-bar-r{display:flex;align-items:center;gap:8px;flex-wrap:wrap}

/* 主视图分段 Tab */
.act-seg{display:inline-flex;padding:3px;border-radius:10px;background:var(--soft);
  border:1px solid var(--hair);gap:2px}
.act-seg button{border:none;background:transparent;padding:5px 13px;border-radius:7px;
  font-size:12.5px;font-weight:500;color:var(--muted);cursor:pointer;display:inline-flex;
  align-items:center;gap:6px;font-family:inherit;transition:all .12s}
.act-seg button:hover{color:var(--ink)}
.act-seg button.on{background:var(--canvas);color:var(--ink);font-weight:600;
  box-shadow:0 1px 2px rgba(20,20,19,.08)}
.act-seg .cnt{font-size:11px;font-weight:600;padding:0 5px;border-radius:9999px;
  background:var(--soft);color:var(--muted)}
.act-seg button.on .cnt{background:#f5ebe6;color:var(--primary)}

/* 时间快捷胶囊 */
.act-chips{display:inline-flex;align-items:center;gap:4px;flex-wrap:wrap}
.act-chip{border:1px solid var(--hair);background:var(--canvas);color:var(--muted);
  padding:4px 10px;border-radius:9999px;font-size:12px;cursor:pointer;display:inline-flex;
  align-items:center;gap:5px;font-family:inherit;white-space:nowrap;transition:all .12s}
.act-chip:hover{color:var(--ink);border-color:#cfc8bc}
.act-chip.on{background:var(--ink);color:#fff;border-color:var(--ink);font-weight:600}
.act-chip.rt.on{background:#1f6f3b;border-color:#1f6f3b;color:#fff}
.act-chip .rtdot{width:6px;height:6px;border-radius:50%;background:#2ca857;display:inline-block}
.act-chip.rt.on .rtdot{background:#9ef0ba}

/* 紧凑下拉 & 日期 */
.act-sel,.act-date,.act-inp{height:30px;border:1px solid var(--hair);border-radius:8px;
  padding:0 9px;font-size:12.5px;background:var(--canvas);color:var(--ink);outline:none;
  font-family:inherit}
.act-sel:focus,.act-date:focus,.act-inp:focus{border-color:var(--primary);
  box-shadow:0 0 0 3px rgba(196,90,59,.10)}
.act-date{width:122px;padding:0 7px;font-variant-numeric:tabular-nums}
.act-daterange{display:inline-flex;align-items:center;gap:4px}
.act-daterange .sep{color:var(--muted2);font-size:12px}

/* 抓取进度条 */
.act-progress{display:none;align-items:center;justify-content:space-between;gap:12px;
  padding:9px 14px;border-radius:10px;background:#fbf4ef;border:1px solid #ead2c3;
  color:var(--ink);font-size:12.5px;margin-bottom:12px}
.act-progress.show{display:flex}
.act-progress .spin{width:12px;height:12px;border:2px solid #e0bfb0;border-top-color:var(--primary);
  border-radius:50%;display:inline-block;animation:actspin .8s linear infinite;flex:none}
@keyframes actspin{to{transform:rotate(360deg)}}

/* 紧凑 KPI 条（5 列一屏） */
.act-kpis{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin-bottom:12px}
.act-kpi{background:var(--canvas);border:1px solid var(--hair);border-radius:12px;
  padding:12px 14px;display:flex;flex-direction:column;gap:3px}
.act-kpi .lbl{font-size:11.5px;color:var(--muted);display:flex;align-items:center;
  justify-content:space-between;gap:6px}
.act-kpi .val{font-family:var(--serif);font-size:24px;line-height:1.15;color:var(--ink);
  font-variant-numeric:tabular-nums}
.act-kpi .sub{font-size:11.5px;color:var(--muted2);white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.act-kpi.accent{border-color:#cfe6d6;background:linear-gradient(180deg,#f7fcf9 0%,var(--canvas) 100%)}

/* 卡片与表格 */
.act-card{background:var(--canvas);border:1px solid var(--hair);border-radius:12px;
  padding:14px 16px;margin-bottom:12px}
.act-card-h{display:flex;align-items:center;justify-content:space-between;gap:10px;
  flex-wrap:wrap;margin-bottom:10px}
.act-card-h h3{margin:0;font-size:14.5px;font-weight:600;color:var(--ink);
  display:flex;align-items:center;gap:8px}
.act-card-h .meta{font-size:12px;color:var(--muted)}
.act-tblwrap{overflow:auto;max-height:460px;border-radius:8px}
.act-tblwrap.tall{max-height:62vh}
.act-tblwrap table{width:100%;border-collapse:collapse}
.act-tblwrap th{position:sticky;top:0;z-index:2;background:var(--canvas);
  border-bottom:1px solid var(--hair);padding:7px 9px;font-size:11.5px;font-weight:600;
  color:var(--muted);white-space:nowrap}
.act-tblwrap td{padding:7px 9px;font-size:12.5px;border-bottom:1px solid var(--hair2);
  vertical-align:middle}
.act-tblwrap tr:last-child td{border-bottom:none}
.act-tblwrap td .sub{display:block;font-size:11px;color:var(--muted2);
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.act-tblwrap td.promcell .sub{white-space:normal;overflow:visible;text-overflow:clip;line-height:1.55}
td.sku{max-width:300px}
td.sku .nm,td.act .nm,td.union .nm{display:block;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap;font-weight:500}
td.act{max-width:250px}
td.union{max-width:200px}
td.acc,td.eff,td.fee,td.cnt{white-space:nowrap}
tr.rowlink{cursor:pointer}
tr.rowlink:hover td{background:var(--soft)}
tr.selrow td{background:#fbf1eb}

/* 徽章与环比 */
.rtpill{display:inline-flex;align-items:center;gap:5px;padding:1px 8px;border-radius:9999px;
  font-size:11px;font-weight:600;background:#e8f6ec;color:#1f6f3b;border:1px solid #c3e6ce;
  white-space:nowrap}
.rtpill .dot{width:6px;height:6px;border-radius:50%;background:#2ca857;display:inline-block}
.acctag{display:inline-block;padding:1px 7px;border-radius:6px;font-size:11px;
  background:var(--soft);color:var(--ink);border:1px solid var(--hair);white-space:nowrap}
.cntb{display:inline-block;padding:1px 8px;border-radius:9999px;font-size:11px;
  background:var(--soft);color:var(--strong);font-weight:500;white-space:nowrap}
.tagb{display:inline-block;padding:1px 7px;border-radius:9999px;font-size:11px;font-weight:600;
  white-space:nowrap}
.tagb.on{background:var(--greenbg);color:var(--greenink)}
.tagb.end{background:var(--soft);color:var(--muted)}
.tagb.wait{background:var(--amberbg);color:var(--amberink)}
.vgrade{display:inline-block;padding:0 5px;border-radius:4px;font-size:10.5px;font-weight:700;
  background:#fff1e6;color:#c25216;border:1px solid #f5cba7;margin-left:5px;vertical-align:middle}
.cptag{display:inline-block;padding:0 5px;border-radius:4px;font-size:10.5px;font-weight:500;
  background:#fff0f0;color:#c93b3b;border:1px solid #f5c6c6;margin:2px 4px 0 0;white-space:nowrap}
.efflv{display:inline-block;padding:0 5px;border-radius:4px;font-size:10.5px;font-weight:500;
  margin-left:4px;white-space:nowrap}
.efflv.l2{background:var(--greenbg);color:var(--greenink)}
.efflv.l1{background:var(--amberbg);color:var(--amberink)}
.efflv.l0{background:var(--redbg);color:var(--redink)}
.qoq{display:block;font-size:11px;color:var(--muted2);white-space:nowrap}
.qoq.up{color:#267a44}
.qoq.dn{color:#b84336}
.daybar{display:inline-flex;align-items:center;gap:6px;min-width:90px;justify-content:flex-end}
.daybar .bar{width:56px;height:6px;border-radius:4px;background:var(--soft);overflow:hidden;flex:none}
.daybar .bar i{display:block;height:100%;background:var(--primary);border-radius:4px}

/* 诊断页内次级切换（出单团长 & 商品 / 每日数据） */
.diag-subtabs{display:inline-flex;gap:4px;background:var(--soft);padding:2px;border-radius:8px;
  border:1px solid var(--hair)}
.diag-subtabs button{border:none;background:transparent;padding:3px 10px;border-radius:6px;
  font-size:12px;color:var(--muted);cursor:pointer;font-family:inherit}
.diag-subtabs button.on{background:var(--canvas);color:var(--ink);font-weight:600;
  box-shadow:0 1px 2px rgba(0,0,0,.06)}

/* 活动详情面板（在「报名活动」Tab 顶部原地展开） */
.act-detail{background:var(--canvas);border:1.5px solid var(--primary);border-radius:12px;
  padding:14px 16px;margin-bottom:14px;box-shadow:0 4px 18px rgba(196,90,59,.08)}
.act-detail-h{display:flex;align-items:center;justify-content:space-between;gap:10px;
  flex-wrap:wrap;margin-bottom:10px;padding-bottom:10px;border-bottom:1px solid var(--hair2)}
.act-detail-h h3{margin:0;font-size:15px;font-weight:600;color:var(--ink)}
.act-detail th.sortth{cursor:pointer;user-select:none;transition:color .12s;white-space:nowrap}
.act-detail th.sortth:hover{color:var(--ink)}
.act-detail th.sortth .sarr{display:inline-block;margin-left:3px;font-size:10px;
  color:var(--muted2);opacity:.5;vertical-align:middle}
.act-detail th.sortth.sort-on{color:var(--ink)}
.act-detail th.sortth.sort-on .sarr{color:var(--primary);opacity:1}

/* 报名统计紧凑摘要条 */
.act-statbar{display:flex;align-items:center;gap:16px;flex-wrap:wrap;font-size:12.5px;
  color:var(--muted);padding:8px 14px;background:var(--soft);border:1px solid var(--hair);
  border-radius:10px;margin-bottom:12px}
.act-statbar b{color:var(--ink);font-weight:600}

/* 日历两栏紧凑布局 */
.cal-grid{display:grid;grid-template-columns:auto 1fr;gap:24px;align-items:start}
.hm{display:grid;grid-template-columns:52px repeat(7,36px);gap:5px;align-items:center}
.hmhd{text-align:center;font-size:11px;color:var(--muted)}
.hmwk{display:flex;flex-direction:column;align-items:center;font-size:11px;font-weight:600;
  color:var(--strong);line-height:1.2;white-space:nowrap}
.hmwk span{font-weight:400;color:var(--muted2);font-size:9.5px}
.hmcell{display:flex;justify-content:center;align-items:center;width:36px;height:36px;
  border-radius:7px;border:1px solid var(--hair);text-decoration:none;color:var(--ink);
  background:var(--soft);cursor:pointer;font-size:11px;transition:transform .12s}
.hmcell.lv0{background:var(--soft);color:var(--muted2)}
.hmcell.lv1{background:#dcece1;border-color:#c7e0cf}
.hmcell.lv2{background:#cfe6d5;border-color:#b4d9bf}
.hmcell.lv3{background:#9ed3ac;border-color:#86c898}
.hmcell.lv4{background:#5db872;border-color:#4aa463;color:#fff}
.hmcell.today{box-shadow:inset 0 0 0 2px var(--primary)}
.hmcell.sel{outline:2px solid var(--primary);outline-offset:2px}
.hmcell.future{border-style:dashed}
.hmcell:hover{transform:translateY(-1px)}
.hmchart{display:flex;align-items:flex-end;gap:4px;height:112px;padding-top:16px}
.hmbar{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;min-width:0}
.hmbar i{display:block;width:100%;max-width:26px;border-radius:3px 3px 0 0;background:var(--soft);
  border:1px solid var(--hair);border-bottom:none}
.hmbar i.lv1{background:#dcece1;border-color:#c7e0cf}
.hmbar i.lv2{background:#cfe6d5;border-color:#b4d9bf}
.hmbar i.lv3{background:#9ed3ac;border-color:#86c898}
.hmbar i.lv4{background:#5db872;border-color:#4aa463}
.hmbar i.today{box-shadow:inset 0 0 0 2px var(--primary)}
.hmbar b{font-size:9.5px;font-weight:400;color:var(--muted2);line-height:14px}
.hmbar .hmv{font-size:10px;font-weight:600;color:var(--muted);height:13px;line-height:13px}
.hmleg{display:inline-flex;align-items:center;gap:4px;font-size:11px;color:var(--muted)}
.hmleg i{display:block;width:12px;height:12px;border-radius:3px;border:1px solid var(--hair)}
.hmleg i.lv0{background:var(--soft)}.hmleg i.lv1{background:#dcece1}
.hmleg i.lv2{background:#cfe6d5}.hmleg i.lv3{background:#9ed3ac}.hmleg i.lv4{background:#5db872}

/* 可折叠说明 */
.act-foot-note{margin-top:14px;background:var(--canvas);border:1px solid var(--hair);
  border-radius:10px;padding:10px 14px;font-size:12px;color:var(--muted);line-height:1.7}
.act-foot-note summary{cursor:pointer;font-weight:600;color:var(--ink);user-select:none}
.act-foot-note p{margin:6px 0 0}

/* 推广团长 / 活动 / 源 SPU 标签 */
.cpbtn{display:inline-block;padding:1px 7px;border-radius:6px;font-size:11.5px;font-weight:600;
  background:#f5ebe6;color:var(--primary);border:1px solid #ead2c3;text-decoration:none;
  cursor:pointer;margin:0 4px 2px 0;white-space:nowrap}
.cpbtn:hover{background:var(--primary);color:#fff;border-color:var(--primary)}
.actlnk{color:var(--muted);text-decoration:none;cursor:pointer;font-size:11px}
.actlnk:hover{color:var(--primary);text-decoration:underline}
.sputag{display:inline-block;padding:0 5px;border-radius:4px;font-size:10px;
  background:var(--soft);color:var(--muted);border:1px dashed var(--hair);margin-left:4px;
  white-space:nowrap;text-decoration:none}
a.sputag:hover{color:var(--primary);border-color:var(--primary)}
.skulink{color:var(--muted2);text-decoration:none;border-bottom:1px dashed var(--hair);
  font-family:var(--mono)}
.skulink:hover{color:var(--primary);border-bottom-color:var(--primary)}
.nmlink{color:var(--ink);text-decoration:none}
.nmlink:hover{color:var(--primary);text-decoration:underline}
.speccnt{display:inline-block;padding:0 5px;border-radius:4px;font-size:10px;font-weight:600;
  background:#eef4ff;color:#2b5ca8;border:1px solid #cfe0fc;margin-left:4px;white-space:nowrap;cursor:help}

/* 报名日历 · 待续报（近期已结束未续/未切） */
.act-copy{flex:0 0 auto;width:22px;height:22px;padding:0;border-radius:6px;
  border:1px solid var(--hair);background:var(--canvas);color:var(--muted);
  font-size:12px;font-weight:600;line-height:20px;text-align:center;cursor:pointer;
  transition:all .15s}
.act-copy:hover{border-color:var(--primary);color:var(--primary);background:var(--soft)}
.act-copy.ok{border-color:#2E9E5B;color:#2E9E5B;background:#eefaf2}
.prod-wcopy{display:flex;align-items:center;gap:7px;min-width:0}
.gap-pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:600;
  white-space:nowrap}
.gap-hot{background:#fdeaea;color:#c0272d;border:1px solid #f6c9c9}
.gap-warn{background:#fff4e5;color:#b45309;border:1px solid #f5c88a}
.gap-soft{background:var(--soft);color:var(--muted);border:1px solid var(--hair)}
.sz-warn{display:inline-block;padding:0 5px;border-radius:4px;font-size:10.5px;line-height:17px;
  background:var(--soft);color:var(--muted2);border:1px dashed var(--hair);white-space:nowrap}
.renew-bar{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;
  padding:8px 14px;border-bottom:1px solid var(--hair2);background:var(--soft)}
.renew-sub{font-size:11px;color:var(--muted2);line-height:1.45;font-variant-numeric:tabular-nums;
  white-space:nowrap}
.renew-val{font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums;white-space:nowrap}
.renew-acc{display:inline-block;padding:0 5px;border-radius:4px;font-size:10px;line-height:16px;
  background:var(--soft);color:var(--muted);border:1px solid var(--hair);margin-left:4px;
  vertical-align:1px;white-space:nowrap}

/* 抓取账号配置弹窗 */
.cfg-list{display:flex;flex-direction:column;gap:8px;margin:10px 0 14px}
.cfg-item{display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:10px 12px;border:1px solid var(--hair);border-radius:10px;cursor:pointer;background:var(--canvas)}
.cfg-item:hover{background:var(--soft)}
.cfg-item input{width:16px;height:16px;accent-color:var(--primary);cursor:pointer}
.cfg-item-l{display:flex;align-items:center;gap:10px}
.cfg-item-nm{font-weight:600;font-size:13.5px;color:var(--ink)}
.cfg-item-sub{font-size:11.5px;color:var(--muted)}
.cfg-foot{display:flex;align-items:center;justify-content:space-between;gap:10px;
  padding-top:12px;border-top:1px solid var(--hair2);flex-wrap:wrap}

@media(max-width:1080px){
  .act-kpis{grid-template-columns:repeat(3,minmax(0,1fr))}
  .cal-grid{grid-template-columns:1fr}
}
@media(max-width:720px){
  .act-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
  .act-sticky{margin:0 -12px 12px;padding:8px 12px}
  .act-wrap{padding:8px 12px 48px}
}
"""


ACT_JS = r"""
(function(){
  var TIMER = null;
  var CTX = window.ACT_CTX || {};

  function showProgress(text, active){
    var el = document.getElementById('actProgress');
    var tx = document.getElementById('actProgressTxt');
    if(!el || !tx) return;
    tx.textContent = text || '';
    el.classList.toggle('show', !!text);
    var sp = el.querySelector('.spin');
    if(sp) sp.style.display = active ? 'inline-block' : 'none';
  }

  function setBtns(disabled, activeMode){
    var map = [
      ['actRtBtn', 'realtime', '刷新今日实时'],
      ['actRunBtn', 'incremental', '增量同步']
    ];
    map.forEach(function(item){
      var b = document.getElementById(item[0]);
      if(!b) return;
      b.disabled = !!disabled;
      b.textContent = (disabled && activeMode === item[1]) ? '抓取中…' : item[2];
    });
  }

  function buildQS(over){
    var p = {};
    Object.keys(CTX).forEach(function(k){ p[k] = CTX[k]; });
    Object.keys(over || {}).forEach(function(k){ p[k] = over[k]; });
    var out = [];
    ['tab','account','union','days','start','end','since','q','hm','day','act','sku','sq','kq','kacc','rq','rch'].forEach(function(k){
      var v = p[k];
      if(v !== '' && v !== null && v !== undefined){
        out.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
      }
    });
    return out.join('&');
  }

  function syncUrl(){
    try{
      var newQs = buildQS(CTX);
      var url = window.location.pathname + (newQs ? '?' + newQs : '');
      window.history.replaceState(null, '', url);
    }catch(e){}
  }

  function setCtx(key, val){
    CTX[key] = val || '';
    window.ACT_CTX = CTX;
    syncUrl();
  }

  function applyClientFilters(){
    if(document.getElementById('signupBody') && window.actFilterRows) window.actFilterRows();
    if(document.getElementById('skuEffectBody') && window.actFilterSkuRows) window.actFilterSkuRows();
    if(document.getElementById('regularBody') && window.actFilterRegularRows) window.actFilterRegularRows();
    if(document.getElementById('renewBody') && window.actFilterRenew) window.actFilterRenew();
  }

  function syncToolbarUI(){
    // 更新吸顶栏 Tab / 时间胶囊 / 下拉框 / 日期框状态
    document.querySelectorAll('.act-seg button[data-tab]').forEach(function(b){
      b.classList.toggle('on', b.getAttribute('data-tab') === (CTX.tab || 'diag'));
    });
    document.querySelectorAll('.act-chip[data-days]').forEach(function(b){
      b.classList.toggle('on', b.getAttribute('data-days') === (CTX.days || ''));
    });
    var accEl = document.getElementById('barAccount');
    if(accEl && accEl.value !== (CTX.account || '')) accEl.value = CTX.account || '';
    var uniEl = document.getElementById('barUnion');
    if(uniEl && uniEl.value !== (CTX.union || '')) uniEl.value = CTX.union || '';
    var sEl = document.getElementById('barStart');
    var eEl = document.getElementById('barEnd');
    if(sEl && CTX.start) sEl.value = CTX.start;
    if(eEl && CTX.end) eEl.value = CTX.end;
  }

  window.actNav = function(over, opts){
    opts = opts || {};
    var next = {};
    Object.keys(CTX).forEach(function(k){ next[k] = CTX[k]; });
    Object.keys(over || {}).forEach(function(k){ next[k] = over[k]; });
    if('start' in (over || {}) || 'end' in (over || {})){
      if(!('days' in (over || {}))) next.days = '';
    } else if('days' in (over || {}) && over.days){
      next.start = '';
      next.end = '';
    }
    var keepSignupScroll = (CTX.tab === 'signups' && (next.tab || 'diag') === 'signups');
    var prevSignupWrap = keepSignupScroll ? document.getElementById('signupTblWrap') : null;
    var prevSignupTop = prevSignupWrap ? prevSignupWrap.scrollTop : 0;
    var qs = buildQS(next);
    var body = document.getElementById('actBody');
    if(!body) return;
    body.style.opacity = '.45';
    fetch('/api/activity/view?' + qs)
      .then(function(r){ return r.json(); })
      .then(function(j){
        body.innerHTML = j.html || '';
        body.style.opacity = '1';
        if(j.ctx){
          CTX = j.ctx;
          window.ACT_CTX = CTX;
        }
        syncToolbarUI();
        applyClientFilters();
        if(keepSignupScroll){
          var newSignupWrap = document.getElementById('signupTblWrap');
          if(newSignupWrap) newSignupWrap.scrollTop = prevSignupTop;
        }
        // 更新 Tab 徽标数字 & 顶部实时时间
        if(j.counts){
          var c1 = document.getElementById('tabCntAct');
          if(c1) c1.textContent = j.counts.activities;
          var c2 = document.getElementById('tabCntCal');
          if(c2) c2.textContent = j.counts.calendar;
        }
        if(j.rtLabel !== undefined){
          var rl = document.getElementById('headRtMeta');
          if(rl) rl.innerHTML = j.rtLabel;
        }
        syncUrl();
        if(opts.scrollTop){
          window.scrollTo({top: 0, behavior: 'smooth'});
        }
      })
      .catch(function(){ body.style.opacity = '1'; });
  };

  window.actTab = function(tab){
    window.actNav({tab: tab}, {scrollTop: true});
  };
  window.actRange = function(d){
    window.actNav({days: String(d), start: '', end: ''});
  };
  window.actRangeCustom = function(){
    var s = document.getElementById('barStart');
    var e = document.getElementById('barEnd');
    if(!s || !e || !s.value || !e.value) return;
    window.actNav({start: s.value, end: e.value, days: ''});
  };
  window.actPickDay = function(day){
    if(!day) return;
    window.actNav({tab: 'diag', act: '', start: day, end: day, days: ''}, {scrollTop: true});
  };
  window.actFilterChange = function(){
    var acc = document.getElementById('barAccount');
    var uni = document.getElementById('barUnion');
    window.actNav({
      account: acc ? acc.value : '',
      union: uni ? uni.value : ''
    });
  };
  window.actOpenActivity = function(aid, s, e){
    var over = {tab: 'signups', act: aid, sku: ''};
    if(s && e){ over.start = s; over.end = e; over.days = ''; }
    window.actNav(over, {scrollTop: true});
  };
  window.actCloseActivity = function(){
    window.actNav({act: '', sku: ''});
  };
  window.actSeeCaptain = function(uid){
    window.actNav({tab: 'signups', union: uid, act: ''}, {scrollTop: true});
  };
  window.actCalDay = function(d){
    window.actNav({tab: 'calendar', day: (CTX.day === d ? '' : d)});
  };
  window.actCalMode = function(m){
    window.actNav({tab: 'calendar', hm: m, day: ''});
  };
  window.actSinceChange = function(val){
    if(!val) return;
    window.actNav({since: val});
  };

  // 抓取控制
  window.actRun = function(mode){
    mode = mode || 'incremental';
    var more = document.getElementById('actMoreMenu');
    if(more) more.removeAttribute('open');
    if(mode === 'full'){
      if(!confirm('强制回刷将忽略本地缓存，重新拉取近 15 天全部订单明细与团长诊断（约数分钟）。确认继续？')){
        return;
      }
    }
    var qs = 'mode=' + encodeURIComponent(mode);
    if(mode === 'full') qs += '&force=1';
    if(mode === 'realtime' && CTX.account) qs += '&account=' + encodeURIComponent(CTX.account);
    setBtns(true, mode);
    showProgress(mode === 'realtime' ? '正在刷新今日实时团长诊断（约 5~20 秒）…' : '已提交增量同步任务…', true);
    fetch('/api/activity/run?' + qs, {method:'POST'}).then(function(r){ return r.json(); })
      .then(function(j){
        if(!j.ok){
          showProgress('启动失败：' + (j.error || '未知错误'), false);
          setBtns(false, '');
          return;
        }
        if(TIMER) clearInterval(TIMER);
        TIMER = setInterval(poll, 2200);
      }).catch(function(e){
        showProgress('启动失败：' + e, false);
        setBtns(false, '');
      });
  };
  function poll(){
    fetch('/api/activity/status').then(function(r){ return r.json(); }).then(function(s){
      if(s.active){
        setBtns(true, s.mode || 'incremental');
        showProgress('抓取中：' + (s.progress || '执行中…'), true);
        return;
      }
      if(TIMER){ clearInterval(TIMER); TIMER = null; }
      setBtns(false, '');
      if(s.error){ showProgress('抓取失败：' + s.error, false); return; }
      showProgress('刷新完成，正在更新数据…', false);
      window.actNav({});
      setTimeout(function(){ showProgress('', false); }, 1800);
    }).catch(function(){});
  }
  if(window.ACT_RUNNING){
    setBtns(true, window.ACT_RUN_MODE || 'incremental');
    TIMER = setInterval(poll, 2200);
  }

  // 前端即时文本搜索（支持「；」或、「：」与）
  function matchTokens(hay, q){
    if(!q) return true;
    var t = String(hay || '').toLowerCase();
    var groups = String(q).split(/[：:]/);
    for(var g = 0; g < groups.length; g++){
      var part = groups[g].trim();
      if(!part) continue;
      var words = part.split(/[；;]/).map(function(x){ return x.trim().toLowerCase(); })
                    .filter(function(x){ return x; });
      if(!words.length) continue;
      var hit = false;
      for(var w = 0; w < words.length; w++){
        if(t.indexOf(words[w]) >= 0){ hit = true; break; }
      }
      if(!hit) return false;
    }
    return true;
  }

  window.actFilterRows = function(){
    var box = document.getElementById('signupQ');
    var tb = document.getElementById('signupBody');
    if(!box || !tb) return;
    var q = (box.value || '').trim().toLowerCase();
    var rs = tb.querySelectorAll('tr[data-act]'), n = 0, skuSum = 0;
    for(var i = 0; i < rs.length; i++){
      var tr = rs[i];
      var hay = (tr.getAttribute('data-search') || tr.innerText || '').toLowerCase();
      var ok = matchTokens(hay, q);
      tr.style.display = ok ? '' : 'none';
      if(ok){
        n++;
        skuSum += parseFloat(tr.getAttribute('data-skus') || '0') || 0;
      }
    }
    var c = document.getElementById('signupCount');
    if(c) c.textContent = q ? (n + ' / ' + rs.length) : String(rs.length);
    var sumEl = document.getElementById('signupFilterSum');
    if(sumEl){
      if(q && n > 0){
        sumEl.textContent = '筛选合计：' + n + ' 个活动 · 报名商品 ' + skuSum + ' 个';
        sumEl.style.display = '';
      } else {
        sumEl.textContent = '';
        sumEl.style.display = 'none';
      }
    }
    var empty = document.getElementById('signupNoMatch');
    if(empty) empty.style.display = (rs.length > 0 && n === 0) ? '' : 'none';
  };

  window.actFilterSkuRows = function(){
    var box = document.getElementById('skuEffectQ');
    var ab = document.getElementById('skuAccFilter');
    var tb = document.getElementById('skuEffectBody');
    if(!tb) return;
    var q = box ? (box.value || '').trim().toLowerCase() : '';
    var acc = ab ? (ab.value || '').trim() : '';
    var rs = tb.querySelectorAll('tr[data-sku-row="1"]');
    var vis = 0, total = rs.length, sOrd = 0, sGmv = 0, sFee = 0, sClk = 0;
    for(var i = 0; i < rs.length; i++){
      var tr = rs[i];
      var rAcc = tr.getAttribute('data-acc') || '';
      var hay = (tr.getAttribute('data-search') || tr.innerText || '').toLowerCase();
      var ok = (!acc || rAcc === acc) && matchTokens(hay, q);
      tr.style.display = ok ? '' : 'none';
      if(ok){
        vis++;
        sClk += parseFloat(tr.getAttribute('data-clicks') || '0') || 0;
        sOrd += parseFloat(tr.getAttribute('data-orders') || '0') || 0;
        sGmv += parseFloat(tr.getAttribute('data-gmv') || '0') || 0;
        sFee += parseFloat(tr.getAttribute('data-fee') || '0') || 0;
      }
    }
    var c = document.getElementById('skuEffectCount');
    if(c) c.textContent = (q || acc) ? (vis + ' / ' + total) : String(total);
    var empty = document.getElementById('skuNoMatch');
    if(empty) empty.style.display = (total > 0 && vis === 0) ? '' : 'none';
    var sumEl = document.getElementById('skuFilterSum');
    if(sumEl){
      if((q || acc) && vis > 0){
        var roi = sFee > 0 ? (sGmv / sFee).toFixed(2) : '—';
        var aov = sOrd > 0 ? (sGmv / sOrd).toFixed(2) : '—';
        sumEl.textContent = '筛选合计：点击 ' + Math.round(sClk).toLocaleString()
          + ' · ' + Math.round(sOrd).toLocaleString() + ' 单 · GMV '
          + sGmv.toLocaleString(undefined, {minimumFractionDigits:2, maximumFractionDigits:2})
          + ' · 费用 '
          + sFee.toLocaleString(undefined, {minimumFractionDigits:2, maximumFractionDigits:2})
          + ' · ROI ' + roi + ' · 客单 ¥' + aov;
        sumEl.style.display = '';
      } else {
        sumEl.textContent = '';
        sumEl.style.display = 'none';
      }
    }
  };

  window.actSignupQInput = function(val){
    setCtx('sq', val);
    window.actFilterRows();
  };
  window.actSkuQInput = function(val){
    setCtx('kq', val);
    window.actFilterSkuRows();
  };
  window.actSkuAccChange = function(val){
    setCtx('kacc', val);
    window.actFilterSkuRows();
  };

  window.actFilterRegularRows = function(){
    var box = document.getElementById('regularQ');
    var chEl = document.getElementById('regularCh');
    var tb = document.getElementById('regularBody');
    if(!tb) return;
    var q = box ? (box.value || '').trim().toLowerCase() : '';
    var ch = chEl ? (chEl.value || '').trim() : '';
    var rs = tb.querySelectorAll('tr[data-reg-row="1"]');
    var vis = 0, total = rs.length, sOrd = 0, sGmv = 0, sFee = 0;
    for(var i = 0; i < rs.length; i++){
      var tr = rs[i];
      var ok = (!ch || (tr.getAttribute('data-ch') || '') === ch)
        && matchTokens(tr.getAttribute('data-search') || tr.innerText || '', q);
      tr.style.display = ok ? '' : 'none';
      if(ok){
        vis++;
        sOrd += parseFloat(tr.getAttribute('data-orders') || '0') || 0;
        sGmv += parseFloat(tr.getAttribute('data-gmv') || '0') || 0;
        sFee += parseFloat(tr.getAttribute('data-fee') || '0') || 0;
      }
    }
    var c = document.getElementById('regularCount');
    if(c) c.textContent = (q || ch) ? (vis + ' / ' + total) : String(total);
    var empty = document.getElementById('regularNoMatch');
    if(empty) empty.style.display = (total > 0 && vis === 0) ? '' : 'none';
    var sumEl = document.getElementById('regularFilterSum');
    if(sumEl){
      if((q || ch) && vis > 0){
        var rate = sGmv > 0 ? (sFee / sGmv * 100).toFixed(2) + '%' : '—';
        sumEl.textContent = '筛选合计：' + Math.round(sOrd).toLocaleString() + ' 单 · GMV '
          + sGmv.toLocaleString(undefined, {minimumFractionDigits:2, maximumFractionDigits:2})
          + ' · 佣金 '
          + sFee.toLocaleString(undefined, {minimumFractionDigits:2, maximumFractionDigits:2})
          + ' · 佣金比例 ' + rate;
        sumEl.style.display = '';
      } else {
        sumEl.textContent = '';
        sumEl.style.display = 'none';
      }
    }
  };
  window.actRegularQInput = function(val){
    setCtx('rq', val);
    window.actFilterRegularRows();
  };
  window.actRegularChChange = function(val){
    setCtx('rch', val);
    window.actFilterRegularRows();
  };

  // 报名日历 · 近期已结束（未续/未切团长）筛选、排序与 @ 一键复制
  var RENEW_MODE = 'd30';
  window.actRenewMode = function(mode){
    RENEW_MODE = mode || 'd30';
    document.querySelectorAll('#renewModeTabs button[data-rmode]').forEach(function(b){
      b.classList.toggle('on', b.getAttribute('data-rmode') === RENEW_MODE);
    });
    window.actFilterRenew();
  };
  window.actFilterRenew = function(){
    var tb = document.getElementById('renewBody');
    if(!tb) return;
    document.querySelectorAll('#renewModeTabs button[data-rmode]').forEach(function(b){
      b.classList.toggle('on', b.getAttribute('data-rmode') === RENEW_MODE);
    });
    var box = document.getElementById('renewQ');
    var q = box ? (box.value || '').trim().toLowerCase() : '';
    var rs = tb.querySelectorAll('tr[data-renew-row="1"]');
    var vis = 0, pool = 0;
    for(var i = 0; i < rs.length; i++){
      var tr = rs[i];
      var kind = tr.getAttribute('data-kind') || 'lapsed';
      var gap = parseInt(tr.getAttribute('data-gap') || '0', 10);
      var inMode = false;
      if(RENEW_MODE === 'soon'){
        inMode = (kind === 'soon');
      } else {
        var lim = RENEW_MODE === 'd7' ? 7 : (RENEW_MODE === 'd15' ? 15 : 30);
        inMode = (kind === 'lapsed' && gap >= 1 && gap <= lim);
      }
      if(inMode) pool++;
      var hay = (tr.getAttribute('data-search') || tr.innerText || '').toLowerCase();
      var ok = inMode && matchTokens(hay, q);
      tr.style.display = ok ? '' : 'none';
      if(ok) vis++;
    }
    var cntEl = document.getElementById('renewCount');
    if(cntEl) cntEl.textContent = q ? (vis + ' / ' + pool) : String(pool);
    var empty = document.getElementById('renewNoMatch');
    if(empty){
      empty.style.display = (vis === 0) ? '' : 'none';
      var emptyTxt = document.getElementById('renewNoMatchTxt');
      if(emptyTxt){
        emptyTxt.textContent = q
          ? '没有匹配的待续报商品，换个关键词试试'
          : (RENEW_MODE === 'soon' ? '未来 3 天内没有即将到期的团长活动' : '该时间窗内没有已结束且未续/未切团长的活动');
      }
    }
  };
  window.actSortRenew = function(th){
    var table = th.closest('table');
    if(!table) return;
    var tbody = table.querySelector('tbody');
    if(!tbody) return;
    var key = th.getAttribute('data-sort');
    var curKey = tbody.getAttribute('data-sort-key') || 'end';
    var curDir = tbody.getAttribute('data-sort-dir') || 'desc';
    var dir = (curKey === key) ? (curDir === 'desc' ? 'asc' : 'desc') : 'desc';
    var rows = Array.prototype.slice.call(tbody.querySelectorAll('tr[data-renew-row="1"]'));
    rows.sort(function(a, b){
      var av = a.getAttribute('data-s-' + key) || '';
      var bv = b.getAttribute('data-s-' + key) || '';
      var rv;
      if(key === 'end'){
        rv = (av < bv) ? -1 : (av > bv ? 1 : 0);
      } else {
        rv = (parseFloat(av) || 0) - (parseFloat(bv) || 0);
      }
      if(rv === 0){
        rv = (parseFloat(b.getAttribute('data-s-sz7') || '0') || 0)
           - (parseFloat(a.getAttribute('data-s-sz7') || '0') || 0);
      }
      return dir === 'asc' ? rv : -rv;
    });
    rows.forEach(function(r){ tbody.appendChild(r); });
    tbody.setAttribute('data-sort-key', key);
    tbody.setAttribute('data-sort-dir', dir);
    table.querySelectorAll('th.sortth').forEach(function(h){
      h.classList.remove('sort-on');
      var ind = h.querySelector('.sarr');
      if(ind) ind.textContent = '↕';
    });
    th.classList.add('sort-on');
    var curInd = th.querySelector('.sarr');
    if(curInd) curInd.textContent = dir === 'desc' ? '↓' : '↑';
  };
  window.actCopyPitch = function(btn, ev){
    if(ev) ev.stopPropagation();
    var txt = btn.getAttribute('data-copy') || '';
    if(!txt) return;
    var done = function(){
      btn.classList.add('ok');
      btn.textContent = '✓';
      setTimeout(function(){ btn.classList.remove('ok'); btn.textContent = '@'; }, 1500);
    };
    if(navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(txt).then(done).catch(function(){
        fallbackCopy(txt, done);
      });
    } else {
      fallbackCopy(txt, done);
    }
  };
  function fallbackCopy(txt, cb){
    try{
      var ta = document.createElement('textarea');
      ta.value = txt;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      if(cb) cb();
    }catch(e){}
  }

  // 活动详情表：点击表头排序（默认服务端按生效时间降序）
  window.actSortDetail = function(th){
    var table = th.closest('table');
    if(!table) return;
    var tbody = table.querySelector('tbody');
    if(!tbody) return;
    var key = th.getAttribute('data-sort');
    var type = th.getAttribute('data-type') || 'num';
    var curKey = tbody.getAttribute('data-sort-key') || '';
    var curDir = tbody.getAttribute('data-sort-dir') || 'desc';
    var dir;
    if(curKey === key){
      dir = curDir === 'desc' ? 'asc' : 'desc';
    } else {
      dir = (type === 'text') ? 'asc' : 'desc';
    }
    var rows = Array.prototype.slice.call(tbody.querySelectorAll('tr[data-detail-row="1"]'));
    rows.sort(function(a, b){
      var av = a.getAttribute('data-s-' + key) || '';
      var bv = b.getAttribute('data-s-' + key) || '';
      if(type === 'date'){
        if(!av && !bv) return 0;
        if(!av) return 1;
        if(!bv) return -1;
        if(av === bv){
          var ae = a.getAttribute('data-s-end') || '';
          var be = b.getAttribute('data-s-end') || '';
          var re = (ae < be) ? -1 : (ae > be ? 1 : 0);
          return dir === 'asc' ? re : -re;
        }
        var rd = (av < bv) ? -1 : 1;
        return dir === 'asc' ? rd : -rd;
      }
      var rv;
      if(type === 'text'){
        rv = av.localeCompare(bv, 'zh-Hans-CN');
      } else {
        rv = (parseFloat(av) || 0) - (parseFloat(bv) || 0);
      }
      if(rv === 0){
        rv = (a.getAttribute('data-s-name') || '').localeCompare(
          b.getAttribute('data-s-name') || '', 'zh-Hans-CN');
      }
      return dir === 'asc' ? rv : -rv;
    });
    rows.forEach(function(r){ tbody.appendChild(r); });
    tbody.setAttribute('data-sort-key', key);
    tbody.setAttribute('data-sort-dir', dir);
    table.querySelectorAll('th.sortth').forEach(function(h){
      h.classList.remove('sort-on');
      var ind = h.querySelector('.sarr');
      if(ind) ind.textContent = '↕';
    });
    th.classList.add('sort-on');
    var curInd = th.querySelector('.sarr');
    if(curInd) curInd.textContent = dir === 'desc' ? '↓' : '↑';
  };

  // 抓取账号配置弹窗
  window.actOpenCfg = function(){
    var m = document.getElementById('actCfgModal');
    if(!m) return;
    m.classList.add('open');
    var list = document.getElementById('actCfgList');
    if(list) list.innerHTML = '<div class="hint">加载账号列表…</div>';
    fetch('/api/activity/config').then(function(r){ return r.json(); }).then(function(j){
      if(!list || !j.ok) return;
      var html = '';
      (j.accounts || []).forEach(function(a){
        var active = a.recentOrders > 0;
        var badge = active
          ? '<span class="tagb on">近15天 ' + a.recentOrders + ' 单</span>'
          : '<span class="tagb end">近15天 0 单</span>';
        var sub = '报名库存 ' + (a.signupRows || 0) + ' 条';
        html += '<label class="cfg-item" data-orders="' + (a.recentOrders || 0) + '">'
          + '<div class="cfg-item-l">'
          + '<input type="checkbox" name="cfgAcc" value="' + a.key + '"' + (a.enabled ? ' checked' : '') + '>'
          + '<div><div class="cfg-item-nm">' + a.label + '</div><div class="cfg-item-sub">' + sub + '</div></div>'
          + '</div>' + badge + '</label>';
      });
      list.innerHTML = html || '<div class="hint">暂无可用账号</div>';
      var rtCb = document.getElementById('actCfgAutoRt');
      if(rtCb) rtCb.checked = !!j.autoRealtime;
    }).catch(function(){
      if(list) list.innerHTML = '<div class="warn">加载失败，请重试</div>';
    });
  };
  window.actCloseCfg = function(){
    var m = document.getElementById('actCfgModal');
    if(m) m.classList.remove('open');
  };
  window.actCfgSelectActive = function(){
    var items = document.querySelectorAll('#actCfgList .cfg-item');
    var any = false;
    items.forEach(function(el){
      var ord = parseInt(el.getAttribute('data-orders') || '0', 10);
      if(ord > 0) any = true;
    });
    items.forEach(function(el){
      var cb = el.querySelector('input[type="checkbox"]');
      var ord = parseInt(el.getAttribute('data-orders') || '0', 10);
      if(cb) cb.checked = any ? (ord > 0) : true;
    });
  };
  window.actCfgSelectAll = function(){
    document.querySelectorAll('#actCfgList input[type="checkbox"]').forEach(function(cb){ cb.checked = true; });
  };
  window.actSaveCfg = function(){
    var keys = [];
    document.querySelectorAll('#actCfgList input[type="checkbox"]:checked').forEach(function(cb){
      keys.push(cb.value);
    });
    if(!keys.length){
      alert('请至少选择 1 个抓取账号');
      return;
    }
    var btn = document.getElementById('actCfgSaveBtn');
    if(btn){ btn.disabled = true; btn.textContent = '保存中…'; }
    var rtCb = document.getElementById('actCfgAutoRt');
    var autoRt = rtCb ? !!rtCb.checked : false;
    fetch('/api/activity/config', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({accounts: keys, autoRealtime: autoRt})
    }).then(function(r){ return r.json(); }).then(function(j){
      if(btn){ btn.disabled = false; btn.textContent = '保存配置'; }
      if(!j.ok){ alert(j.error || '保存失败'); return; }
      var cfgBtn = document.getElementById('actCfgBtn');
      if(cfgBtn && j.total) cfgBtn.textContent = '抓取账号 ' + (j.accounts || []).length + '/' + j.total;
      window.actCloseCfg();
      showProgress('已保存抓取账号配置（共 ' + (j.accounts || []).length + ' 个账号），后续实时刷新与增量同步生效', false);
      setTimeout(function(){ showProgress('', false); }, 3000);
    }).catch(function(e){
      if(btn){ btn.disabled = false; btn.textContent = '保存配置'; }
      alert('保存失败：' + e);
    });
  };

  // 初始化：URL 带回搜索/筛选条件时，首次渲染后立即套用
  applyClientFilters();
})();
"""


def _resolve_range(q_start: str, q_end: str, q_days: str, today_meta: dict) -> tuple[str, str, str]:
    today = _today()
    today_iso = today.isoformat()
    yday_iso = _yesterday().isoformat()
    if q_start and q_end:
        s, e = ds.norm_day(q_start), ds.norm_day(q_end)
        if s == today_iso and e == today_iso:
            dp = "today"
        elif s == yday_iso and e == yday_iso:
            dp = "1"
        else:
            dp = ""
        return s, e, dp
    if q_days in ("today", "0"):
        return today_iso, today_iso, "today"
    if q_days:
        n = max(int(q_days), 1)
        e_d = _yesterday()
        s_d = e_d - dt.timedelta(days=n - 1)
        return s_d.isoformat(), e_d.isoformat(), str(n)
    if today_meta.get("hasData"):
        return today_iso, today_iso, "today"
    return yday_iso, yday_iso, "1"


def _pick_slot(cands: list, day: str):
    if len(cands) == 1:
        return cands[0]
    for c in cands:
        s0, e0 = c.get("start") or "", c.get("end") or ""
        if s0 and e0 and s0 <= day <= e0:
            return c
    try:
        d0 = dt.date.fromisoformat(day)
    except ValueError:
        return cands[0]

    def _dist(c):
        s0, e0 = c.get("start") or "", c.get("end") or ""
        try:
            ds0 = dt.date.fromisoformat(s0) if s0 else d0
            de0 = dt.date.fromisoformat(e0) if e0 else ds0
        except ValueError:
            return (99999, 1)
        if ds0 <= d0 <= de0:
            return (0, 0)
        if d0 > de0:
            return ((d0 - de0).days, 0)
        return ((ds0 - d0).days, 1)

    return min(cands, key=_dist)


def _compute(params: dict) -> dict:
    keys = [a["key"] for a in settings.ad_accounts()]
    labels = {a["key"]: (a.get("label") or a["key"]) for a in settings.ad_accounts()}
    sel = (params.get("account") or "").strip()
    acc_keys = [sel] if sel in keys else keys

    today_iso = _today().isoformat()
    yday_iso = _yesterday().isoformat()
    today_meta = activity.today_perf_meta(acc_keys)

    q_start = (params.get("start") or "").strip()
    q_end = (params.get("end") or "").strip()
    q_days = (params.get("days") or "").strip()
    start, end, days_param = _resolve_range(q_start, q_end, q_days, today_meta)
    single_day = (start == end)
    is_today = (start == today_iso and end == today_iso)

    tab = (params.get("tab") or "").strip()
    act_sel = (params.get("act") or "").strip()
    sku_sel = (params.get("sku") or "").strip()
    if tab not in ("diag", "signups", "calendar", "regular"):
        tab = "signups" if act_sel else "diag"

    since = (params.get("since") or "").strip() or (_today() - dt.timedelta(days=90)).isoformat()
    kw = (params.get("q") or "").strip()
    sq = str(params.get("sq") or "")
    kq = str(params.get("kq") or "")
    kacc = str(params.get("kacc") or "")
    rq = str(params.get("rq") or "")
    rch = str(params.get("rch") or "")
    union_sel = (params.get("union") or "").strip()
    hm_mode = params.get("hm") if params.get("hm") in ("start", "signup") else "start"
    day_sel = (params.get("day") or "").strip()

    signups = activity.load_signups(acc_keys, since=since)
    acts = activity.load_activities(acc_keys)
    items, unions = acts.get("items") or {}, acts.get("unions") or {}
    sku_meta = _act_sku_meta(acc_keys)
    sku_names, sku_imgs = sku_meta["names"], sku_meta["imgs"]

    # 团长下拉选项
    union_opts: dict = {}
    for r in signups:
        uid = str(r.get("cpUnionId") or "")
        if uid:
            union_opts[uid] = r.get("cpUnionName") or (unions.get(uid) or {}).get("name") or uid
    for uid, u in unions.items():
        union_opts.setdefault(uid, u.get("name") or uid)

    # 过滤报名记录
    filtered = []
    for r in signups:
        if union_sel and str(r.get("cpUnionId") or "") != union_sel:
            continue
        name = sku_names.get(str(r.get("skuId"))) or ""
        hay = " ".join(str(r.get(x) or "") for x in
                       ("skuId", "activityName", "activityId", "cpUnionName", "accountLabel"))
        if kw and not pop_orders.match_query(hay + " " + name, kw):
            continue
        filtered.append((r, name))

    def _hm_day(r) -> str:
        return str(r.get("optTime") or "")[:10] if hm_mode == "signup" else str(r.get("startDate") or "")

    hm_counts: dict = {}
    for r, _n in filtered:
        d = _hm_day(r)
        if d:
            hm_counts[d] = hm_counts.get(d, 0) + 1

    # 聚合报名活动（一行一个活动）
    def _group_signups(src_rows: list) -> list:
        gmap: dict = {}
        for idx, (r, name) in enumerate(src_rows):
            aid = str(r.get("activityId") or "").strip() or f"_row_{idx}"
            g = gmap.get(aid)
            if g is None:
                info = items.get(aid) or {}
                uid = str(r.get("cpUnionId") or info.get("cpUnionId") or "").strip()
                uname = (r.get("cpUnionName") or (unions.get(uid) or {}).get("name") or "").strip()
                g = {
                    "activityId": aid,
                    "activityName": str(r.get("activityName") or info.get("title") or "").strip(),
                    "official": bool(r.get("official")),
                    "cpUnionId": uid, "cpUnionName": uname,
                    "actStart": str(r.get("actStart") or info.get("startTime") or "").strip(),
                    "actEnd": str(r.get("actEnd") or info.get("endTime") or "").strip(),
                    "accounts": [], "skus": [], "skuSeen": set(),
                    "rowCount": 0, "latestOpt": "",
                    "starts": [], "ends": [], "commissions": [], "serviceFees": [],
                }
                gmap[aid] = g
            g["rowCount"] += 1
            if r.get("official"):
                g["official"] = True
            if not g["activityName"] and r.get("activityName"):
                g["activityName"] = str(r.get("activityName")).strip()
            if not g["cpUnionId"] and r.get("cpUnionId"):
                g["cpUnionId"] = str(r.get("cpUnionId")).strip()
            if not g["cpUnionName"]:
                uid = g["cpUnionId"]
                g["cpUnionName"] = (r.get("cpUnionName")
                                    or (unions.get(uid) or {}).get("name") or "").strip()
            acc_lab = str(r.get("accountLabel") or labels.get(r.get("account"), "") or "").strip()
            if acc_lab and acc_lab not in g["accounts"]:
                g["accounts"].append(acc_lab)
            sid = str(r.get("skuId") or "").strip()
            if sid and sid not in g["skuSeen"]:
                g["skuSeen"].add(sid)
                g["skus"].append((sid, name or str(r.get("skuName") or "").strip()))
            opt = str(r.get("optTime") or "")
            if opt > g["latestOpt"]:
                g["latestOpt"] = opt
            if r.get("startDate"):
                g["starts"].append(str(r.get("startDate")))
            if r.get("endDate"):
                g["ends"].append(str(r.get("endDate")))
            if r.get("commission") not in (None, ""):
                g["commissions"].append(r.get("commission"))
            if r.get("serviceFee") not in (None, ""):
                g["serviceFees"].append(r.get("serviceFee"))
        return sorted(gmap.values(), key=lambda x: x["latestOpt"], reverse=True)

    act_groups = _group_signups(filtered)
    cal_rows = [(r, n) for r, n in filtered if not day_sel or _hm_day(r) == day_sel]
    cal_groups = _group_signups(cal_rows) if day_sel else []

    # 最近状态
    last_state = {}
    for k in acc_keys:
        st = activity._read(activity.acct_dir(k) / "state.json", {}) if k else {}
        if st.get("lastRun") and (not last_state.get("lastRun") or st["lastRun"] > last_state["lastRun"]):
            last_state = st

    # ---- 构建各 Tab 内容 ----
    body_html = ""
    if tab == "diag":
        body_html = _render_diag_tab(
            acc_keys=acc_keys, labels=labels, unions=unions, signups=signups,
            sku_names=sku_names, sku_imgs=sku_imgs, union_sel=union_sel,
            start=start, end=end, single_day=single_day, is_today=is_today,
            today_iso=today_iso, yday_iso=yday_iso, kq=kq, kacc=kacc,
        )
    elif tab == "regular":
        body_html = _render_regular_tab(
            acc_keys=acc_keys, labels=labels, sku_names=sku_names,
            sku_imgs=sku_imgs,
            start=start, end=end, single_day=single_day, is_today=is_today,
            today_iso=today_iso, yday_iso=yday_iso, rq=rq, rch=rch,
        )
    elif tab == "signups":
        body_html = _render_signups_tab(
            acc_keys=acc_keys, labels=labels, items=items, unions=unions,
            signups=signups, filtered=filtered, act_groups=act_groups,
            sku_names=sku_names, sku_imgs=sku_imgs, act_sel=act_sel, sku_sel=sku_sel,
            start=start, end=end, since=since, kw=kw, union_sel=union_sel,
            sq=sq,
        )
    else:
        renew_data = _collect_renewal_candidates(
            all_keys=keys, acc_keys=acc_keys, labels=labels, items=items,
            unions=unions, sku_names=sku_names, sku_imgs=sku_imgs,
            union_sel=union_sel, kw=kw, today_iso=today_iso,
        )
        body_html = _render_calendar_tab(
            filtered=filtered, hm_counts=hm_counts, hm_mode=hm_mode,
            day_sel=day_sel, cal_groups=cal_groups, today_iso=today_iso,
            renew_data=renew_data, show_acc=(not sel),
        )

    tm_at = str(today_meta.get("fetchedAt") or "")
    tm_hhmm = tm_at[11:16] if len(tm_at) >= 16 else ""
    if today_meta.get("hasData"):
        rt_label = (f'<span class="rtpill"><i class="dot"></i>今日实时'
                    f'{(" · " + _e(tm_hhmm) + " 更新") if tm_hhmm else ""}</span>'
                    f'<span>今日 {_an(today_meta["order"])} 单 · GMV {_amoney(today_meta["gmv"])}</span>')
    elif tm_hhmm:
        rt_label = f'<span class="rtpill"><i class="dot"></i>今日实时 · {_e(tm_hhmm)} 更新（暂未出单）</span>'
    else:
        rt_label = '<span>今日尚未刷新实时数据</span>'

    ctx = {
        "tab": tab, "account": sel, "union": union_sel,
        "days": days_param, "start": start, "end": end,
        "since": since, "q": kw, "hm": hm_mode, "day": day_sel,
        "act": act_sel, "sku": sku_sel, "sq": sq, "kq": kq, "kacc": kacc,
        "rq": rq, "rch": rch,
    }
    return {
        "html": body_html,
        "ctx": ctx,
        "keys": keys,
        "labels": labels,
        "acc_keys": acc_keys,
        "union_opts": union_opts,
        "last_state": last_state,
        "rt_label": rt_label,
        "counts": {
            "activities": len(act_groups),
            "calendar": sum(hm_counts.values()),
        },
        "start": start,
        "end": end,
        "sel": sel,
        "union_sel": union_sel,
        "tab": tab,
        "days_param": days_param,
    }


def _render_diag_tab(acc_keys: list, labels: dict, unions: dict, signups: list,
                     sku_names: dict, union_sel: str,
                     start: str, end: str, single_day: bool, is_today: bool,
                     today_iso: str, yday_iso: str,
                     kq: str = "", kacc: str = "", sku_imgs: dict | None = None) -> str:
    perf = activity.load_perf(acc_keys, start, end)
    days = perf.get("days") or []
    tot = {"click": 0.0, "order": 0.0, "gmv": 0.0, "fee": 0.0, "promoters": 0}
    cp_map: dict = {}
    sku_map: dict = {}
    daily: dict = {}
    latest_at = ""
    spu_captains: dict = {}  # (acct_k, spu_id) -> {uid: uname}
    cap_spus: dict = {}      # (acct_k, uid) -> set[spu_id]

    # 若筛了单个团长，反查该团长报名的 SKU 用于高亮/过滤商品
    union_skus: set = set()
    if union_sel:
        for r in signups:
            if str(r.get("cpUnionId") or "") == union_sel and r.get("skuId"):
                union_skus.add(str(r["skuId"]))

    for d in days:
        s = d.get("summary") or {}
        acct_k = str(d.get("account") or "")
        day = str(d.get("date") or "")
        fa = str(d.get("fetchedAt") or "")
        if fa > latest_at:
            latest_at = fa
        cur = daily.setdefault(day, {
            "click": 0.0, "order": 0.0, "gmv": 0.0, "fee": 0.0,
            "cpCnt": 0, "skuCnt": 0, "unionCnt": 0, "fetchedAt": "",
        })
        if fa > cur["fetchedAt"]:
            cur["fetchedAt"] = fa
        if not union_sel:
            tot["click"] += float(s.get("clickCnt") or 0)
            tot["order"] += float(s.get("inOrderCnt") or 0)
            tot["promoters"] += int(s.get("inOrderUnionCnt") or 0)
            cur["click"] += float(s.get("clickCnt") or 0)
            cur["order"] += float(s.get("inOrderCnt") or 0)
            cur["cpCnt"] += int(s.get("inOrderCpUnionCnt") or 0)
            cur["skuCnt"] += int(s.get("inOrderSkuCnt") or 0)
            cur["unionCnt"] += int(s.get("inOrderUnionCnt") or 0)

        for row in d.get("cp") or []:
            uid = str(row.get("cpUnionId") or "")
            if union_sel and uid != union_sel:
                continue
            k_au = (acct_k, uid)
            uinfo = unions.get(uid) or {}
            e = cp_map.setdefault(k_au, {
                "uid": uid, "account": acct_k,
                "accountLabel": labels.get(acct_k, acct_k),
                "name": row.get("cpUnionName") or uinfo.get("name") or uid,
                "grade": uinfo.get("unionGrade"), "tags": [],
                "click": 0.0, "order": 0.0, "gmv": 0.0, "fee": 0.0,
                "skus": set(), "skuCnt": 0, "promoters": 0, "qoq": {}, "rows": 0,
            })
            e["rows"] += 1
            c_clk = float(row.get("clickCnt") or 0)
            c_ord = float(row.get("estimateOrderCnt") or 0)
            c_gmv = float(row.get("estimateGMV") or 0)
            c_fee = float(row.get("estimateFee") or 0)
            c_pro = int(row.get("inOrderUnionCnt") or 0)
            e["click"] += c_clk
            e["order"] += c_ord
            e["gmv"] += c_gmv
            e["fee"] += c_fee
            e["promoters"] += c_pro
            e["skuCnt"] = max(e["skuCnt"], int(row.get("inOrderSkuCnt") or 0))
            for tg in row.get("tags") or []:
                if tg and tg not in e["tags"]:
                    e["tags"].append(str(tg))
            for spu in row.get("spuList") or []:
                sp_s = str(spu)
                e["skus"].add(sp_s)
                spu_captains.setdefault((acct_k, sp_s), {})[uid] = e["name"]
                cap_spus.setdefault((acct_k, uid), set()).add(sp_s)
                if union_sel:
                    union_skus.add(sp_s)
            if single_day and e["rows"] == 1:
                e["qoq"] = {
                    "click": row.get("clickCntQoq"),
                    "order": row.get("estimateOrderCntQoq"),
                    "gmv": row.get("estimateGMVQoq"),
                    "fee": row.get("estimateFeeQoq"),
                    "roi": row.get("roiQoq"),
                }
            elif e["rows"] > 1:
                e["qoq"] = {}
            if union_sel:
                tot["click"] += c_clk
                tot["order"] += c_ord
                tot["gmv"] += c_gmv
                tot["fee"] += c_fee
                tot["promoters"] += c_pro
                cur["click"] += c_clk
                cur["order"] += c_ord
                cur["gmv"] += c_gmv
                cur["fee"] += c_fee
                cur["cpCnt"] = 1
                cur["skuCnt"] = max(cur["skuCnt"], int(row.get("inOrderSkuCnt") or 0))
                cur["unionCnt"] += c_pro

        day_gmv = 0.0
        day_fee = 0.0
        for row in d.get("sku") or []:
            sid = str(row.get("skuId") or "")
            spu = str(row.get("spuId") or "")
            if union_sel and sid not in union_skus and spu not in union_skus:
                continue
            k_as = (acct_k, sid)
            e = sku_map.setdefault(k_as, {
                "account": acct_k,
                "accountLabel": labels.get(acct_k, acct_k),
                "skuId": sid,
                "spuId": spu or sid,
                "name": row.get("skuName") or sku_names.get(sid) or sid,
                "click": 0.0, "order": 0.0, "gmv": 0.0, "fee": 0.0,
                "unionCnt": 0, "effectLevel": None, "qoq": {}, "rows": 0,
            })
            e["rows"] += 1
            e["click"] += float(row.get("clickCnt") or 0)
            e["order"] += float(row.get("estimateOrderCnt") or 0)
            gmv_v = float(row.get("estimateGMV") or 0)
            fee_v = float(row.get("estimateFee") or 0)
            e["gmv"] += gmv_v
            e["fee"] += fee_v
            day_gmv += gmv_v
            day_fee += fee_v
            e["unionCnt"] = max(e["unionCnt"], int(row.get("promoteCpUnionCnt") or 0))
            if row.get("effectLevel") is not None:
                e["effectLevel"] = row.get("effectLevel")
            if single_day and e["rows"] == 1:
                e["qoq"] = {
                    "click": row.get("clickCntQoq"),
                    "order": row.get("estimateOrderCntQoq"),
                    "gmv": row.get("estimateGMVQoq"),
                    "fee": row.get("estimateFeeQoq"),
                    "roi": row.get("roiQoq"),
                }
            elif e["rows"] > 1:
                e["qoq"] = {}
        if not union_sel:
            cur["gmv"] += day_gmv
            cur["fee"] += day_fee
            tot["gmv"] += day_gmv
            tot["fee"] += day_fee

    roi = (tot["gmv"] / tot["fee"]) if tot["fee"] else 0.0
    n_order_union = len({k_au[1] for k_au, e in cp_map.items() if e["order"] > 0})
    n_order_sku = len({k_as[1] for k_as, e in sku_map.items() if e["order"] > 0})
    rt_hhmm = latest_at[11:16] if len(latest_at) >= 16 else ""

    warn_html = ""
    if not days:
        if is_today:
            warn_html = ('<div class="warn">今天还没有抓过实时团长诊断。点击右上角「刷新今日实时」'
                         '（仅调 3 个轻量接口，约 5~20 秒完成）。</div>')
        else:
            warn_html = ('<div class="warn">本地暂无该区间的团长诊断数据，可点「增量同步」补齐。</div>')
    elif union_sel:
        unm = (unions.get(union_sel) or {}).get("name") or union_sel
        warn_html = (f'<div class="act-statbar"><span>当前已筛选团长：<b>{_e(unm)}</b>'
                     f'（概览与出单团长为该团长精确数据；商品表按该团长关联商品过滤）</span>'
                     '<button class="btn ghost mini" type="button" '
                     'onclick="actNav({union:\'\'})">清除团长筛选</button></div>')

    # 5 KPI 卡片
    kpi_cls = "act-kpi accent" if is_today else "act-kpi"
    period_sub = (f"今日实时 · {rt_hhmm} 更新" if (is_today and rt_hhmm)
                  else (f"{start} 单日（含环比）" if single_day else f"{start} ~ {end}"))
    rt_badge = '<span class="rtpill"><i class="dot"></i>实时</span>' if is_today else ""
    kpis_html = (
        '<div class="act-kpis">'
        f'<div class="{kpi_cls}"><div class="lbl">点击量{rt_badge}</div>'
        f'<div class="val">{_an(tot["click"])}</div>'
        f'<div class="sub">出单团长 {n_order_union} · 出单推客 {_an(tot["promoters"])}</div></div>'
        f'<div class="{kpi_cls}"><div class="lbl">引入订单量</div>'
        f'<div class="val">{_an(tot["order"])}</div>'
        f'<div class="sub">出单商品 {n_order_sku}</div></div>'
        f'<div class="{kpi_cls}"><div class="lbl">预估 GMV</div>'
        f'<div class="val">{_amoney(tot["gmv"])}</div>'
        f'<div class="sub">{_e(period_sub)}</div></div>'
        f'<div class="{kpi_cls}"><div class="lbl">预估总费用</div>'
        f'<div class="val">{_amoney(tot["fee"])}</div>'
        '<div class="sub">佣金 + 团长服务费</div></div>'
        f'<div class="{kpi_cls}"><div class="lbl">ROI</div>'
        f'<div class="val">{_an(roi, 2) if tot["fee"] else "—"}</div>'
        '<div class="sub">GMV ÷ 预估费用</div></div>'
        '</div>')

    # 出单团长表
    cp_rows = sorted(cp_map.items(), key=lambda kv: (-kv[1]["gmv"], -kv[1]["order"]))
    cp_trs = []
    for (_ak, uid), e in cp_rows:
        qoq = e.get("qoq") or {}
        show_q = single_day and bool(qoq)
        grade_n = e.get("grade")
        g_html = (f'<span class="vgrade">V{int(grade_n)} '
                  f'{_GRADE_CN.get(int(grade_n), "")}</span>') if grade_n else ""
        t_html = ('<div>' + "".join(f'<span class="cptag">{_e(t)}</span>' for t in e["tags"]) + '</div>'
                  if e.get("tags") else "")
        c_roi = (e["gmv"] / e["fee"]) if e["fee"] else 0.0
        sku_n = max(e["skuCnt"], len(e["skus"]))
        cp_trs.append(
            f'<tr class="rowlink" onclick="actSeeCaptain(\'{_e(uid)}\')" title="点击查看该团长的报名活动">'
            f'<td class="l union"><b>{_e(e["name"])}</b>{g_html}{t_html}'
            f'<span class="sub">ID {_e(uid)}</span></td>'
            f'<td class="l acc"><span class="acctag">{_e(e["accountLabel"])}</span></td>'
            f'<td class="n">{_an(e["click"])}{_qoq_html(qoq.get("click"), show_q)}</td>'
            f'<td class="n">{_an(e["order"])}{_qoq_html(qoq.get("order"), show_q)}</td>'
            f'<td class="n">{_amoney(e["gmv"])}{_qoq_html(qoq.get("gmv"), show_q)}</td>'
            f'<td class="n">{_amoney(e["fee"])}{_qoq_html(qoq.get("fee"), show_q)}</td>'
            f'<td class="n"><b>{_an(c_roi, 2) if e["fee"] else "—"}</b>'
            f'{_qoq_html(qoq.get("roi"), show_q)}</td>'
            f'<td class="n">{sku_n}</td>'
            f'<td class="n">{_an(e["promoters"])}</td></tr>')
    cp_body = "".join(cp_trs) or (
        '<tr><td colspan="9" class="l hint" style="padding:18px">当前区间暂无出单团长数据</td></tr>')
    cp_card = (
        '<div class="act-card">'
        '<div class="act-card-h">'
        f'<h3>出单团长 <span class="cntb">{len(cp_rows)}</span></h3>'
        '<span class="meta">点击任意团长行 → 直接查看该团长报名活动'
        + (' · 单日展示京东原生环比' if single_day else '') + '</span>'
        '</div>'
        '<div class="act-tblwrap"><table><thead><tr>'
        '<th class="l">团长信息</th><th class="l">账号</th><th class="n">点击量</th>'
        '<th class="n">预估订单量</th><th class="n">预估 GMV</th><th class="n">预估总费用</th>'
        '<th class="n">ROI</th><th class="n">出单商品</th><th class="n">调动推客数</th>'
        f'</tr></thead><tbody>{cp_body}</tbody></table></div></div>')

    # ---- 商品效果表：SKU 级（数据看板·团长招商计划 + 本地订单明细兜底，不再按 SPU 合并） ----
    rich_names = dict(sku_names)
    signup_by_as: dict = {}
    for r in signups:
        ak = str(r.get("account") or "").strip()
        sid = str(r.get("skuId") or "").strip()
        if not ak or not sid:
            continue
        signup_by_as.setdefault((ak, sid), []).append(r)
        nm = str(r.get("skuName") or "").strip()
        if nm:
            rich_names.setdefault(sid, nm)

    def _in_range_rec(r: dict) -> bool:
        s0 = str(r.get("startDate") or "")
        e0 = str(r.get("endDate") or "")
        if not (s0 or e0):
            return False
        return (s0 <= end) and ((e0 or "9999-99-99") >= start)

    # 本地订单明细：按活动 × SKU 聚合，下单量/GMV/费用口径与数据看板「团长招商计划」一致
    ord_data = activity.load_orders(acc_keys, start, end)
    ord_map: dict = {}
    for d in ord_data.get("days") or []:
        ak = str(d.get("account") or "").strip()
        for _aid, act_row in (d.get("acts") or {}).items():
            for sid, sk in (((act_row or {}).get("skus")) or {}).items():
                sid = str(sid)
                nm = str((sk or {}).get("name") or "").strip()
                e = ord_map.setdefault((ak, sid), {"orders": 0, "gmv": 0.0,
                                                  "fee": 0.0, "name": ""})
                e["orders"] += int(_db_num((sk or {}).get("orders")))
                e["gmv"] += _db_num((sk or {}).get("gmv"))
                e["fee"] += (_db_num((sk or {}).get("cosFee"))
                             + _db_num((sk or {}).get("cpFee"))
                             + _db_num((sk or {}).get("platformFee")))
                if nm:
                    e["name"] = e["name"] or nm
                    rich_names.setdefault(sid, nm)

    db_doc = activity.load_db_sku(acc_keys, start, end)
    db_days_map = db_doc.get("days") or {}
    db_rt_map = db_doc.get("realtime") or {}
    db_unsettled = _db_unsettled_accounts(db_days_map, acc_keys, start, end, yday_iso)
    rt_ready = any(str((db_rt_map.get(k) or {}).get("date") or "") == today_iso
                   for k in acc_keys)

    union_allowed = None
    if union_sel:
        union_allowed = {str(r.get("skuId") or "").strip() for r in signups
                         if str(r.get("cpUnionId") or "") == union_sel and r.get("skuId")}
    cand: dict = {}

    def _cand(ak: str, sid: str, nm: str = ""):
        if not ak or not sid:
            return
        if union_allowed is not None and sid not in union_allowed:
            return
        e = cand.get((ak, sid))
        if e is None:
            e = {"account": ak, "skuId": sid, "name": nm or ""}
            cand[(ak, sid)] = e
        elif nm and not e["name"]:
            e["name"] = nm
        return e

    for (ak, sid), recs in signup_by_as.items():
        if any(_in_range_rec(r) for r in recs):
            _cand(ak, sid, rich_names.get(sid, ""))
    for (ak, sid), e in ord_map.items():
        _cand(ak, sid, e.get("name") or rich_names.get(sid, ""))
    for ak, skus_d in db_days_map.items():
        for sid, info in skus_d.items():
            m = _sum_db_days(info.get("days") or {})
            if any(m.get(k) for k in _DB_SUM_KEYS):
                _cand(ak, sid, info.get("name") or rich_names.get(sid, ""))

    rt_rows_used: dict = {}
    if is_today:
        for ak in acc_keys:
            rt = db_rt_map.get(ak) or {}
            if str(rt.get("date") or "") != today_iso:
                continue
            for r in rt.get("rows") or []:
                sid = str(r.get("skuId") or "").strip()
                if not sid:
                    continue
                _cand(ak, sid, str(r.get("skuName") or "").strip())
                rt_rows_used[(ak, sid)] = r

    try:
        d0 = dt.date.fromisoformat(start)
        d1e = min(dt.date.fromisoformat(end), dt.date.fromisoformat(yday_iso))
        expected_days = (d1e - d0).days + 1 if d1e >= d0 else 0
        d1_full = dt.date.fromisoformat(end)
        range_days = [(d0 + dt.timedelta(days=i)).isoformat()
                      for i in range(max((d1_full - d0).days + 1, 0))]
    except ValueError:
        expected_days = 0
        range_days = []

    sku_items: list = []
    for (ak, sid), c in cand.items():
        acct_lab = labels.get(ak, ak)
        recs_all = signup_by_as.get((ak, sid)) or []
        if union_sel:
            recs_all = [r for r in recs_all if str(r.get("cpUnionId") or "") == union_sel]
        # 按所选区间逐天裁定生效报名：只认落在活动区间内的一条，
        # 同一天多个团长/活动重叠时取「佣金+服务费」最高者（当天被切过去的团长）。
        win_by_rec: dict = {}
        win_order: list = []
        for day in range_days:
            day_recs = [r for r in recs_all if _rec_covers_day(r, day)]
            if not day_recs:
                continue
            win = max(day_recs, key=_rec_rank)
            rk = str(win.get("key") or "|".join(str(win.get(x) or "") for x in
                     ("activityId", "cpUnionId", "skuId", "startDate", "endDate", "optTime")))
            w = win_by_rec.get(rk)
            if w is None:
                w = {"rec": win, "days": []}
                win_by_rec[rk] = w
                win_order.append(rk)
            w["days"].append(day)
        if not win_order:
            # 所选日期不在任何团长活动报名生效区间内 → 不展示该 SKU
            continue

        ordm = ord_map.get((ak, sid))
        dbm = None
        info = (db_days_map.get(ak) or {}).get(sid)
        if info and info.get("days"):
            dbm = _sum_db_days(info.get("days"))

        src = ""
        clicks = None
        order_cnt = 0
        order_gmv = 0.0
        fee = None
        fi_order = None
        fi_gmv = None
        pay_comm = None
        if is_today:
            rtrow = rt_rows_used.get((ak, sid))
            if rtrow is None:
                continue
            src = "realtime"
            clicks = int(_db_num(rtrow.get("clicks")))
            order_cnt = int(_db_num(rtrow.get("orderCnt")))
            order_gmv = _db_num(rtrow.get("orderGmv"))
            fi_order = int(_db_num(rtrow.get("fiOrderCnt")))
            fi_gmv = _db_num(rtrow.get("fiOrderGmv"))
        else:
            # 数据看板 targetCompare 在次日凌晨对未结算的昨天会返回全 0 行（早上 ~09:40
            # 补抓才有数）。「有行但全 0」不能当成已结算的 0：本地订单明细有数时优先
            # 回退订单明细，否则整张商品效果表会显示成 0 / 0 / 0.00 / —。
            db_has_data = dbm is not None and any(dbm.get(k) for k in _DB_SUM_KEYS)
            ord_has_data = bool(ordm and (ordm["orders"] or ordm["gmv"]))
            db_rows_ok = (dbm is not None and expected_days
                          and int(dbm.get("_n") or 0) >= expected_days)
            if db_has_data and not (ak in db_unsettled and ord_has_data):
                src = "db"
                clicks = int(_db_num(dbm.get("clicks")))
                order_cnt = int(_db_num(dbm.get("orderCnt")))
                order_gmv = _db_num(dbm.get("orderGmv"))
                fee = _db_num(dbm.get("preCommAmount"))
                fi_order = int(_db_num(dbm.get("fiOrderCnt")))
                fi_gmv = _db_num(dbm.get("fiOrderGmv"))
                pay_comm = _db_num(dbm.get("payCommAmount"))
            elif ord_has_data:
                src = "ord"
                order_cnt = int(ordm["orders"])
                order_gmv = float(ordm["gmv"])
                fee = float(ordm["fee"])
            elif db_rows_ok:
                # 订单明细也没有、看板行齐全且全 0：区间内确实没出单，按 0 展示
                src = "db"
                clicks = int(_db_num(dbm.get("clicks")))
                order_cnt = int(_db_num(dbm.get("orderCnt")))
                order_gmv = _db_num(dbm.get("orderGmv"))
                fee = _db_num(dbm.get("preCommAmount"))
                fi_order = int(_db_num(dbm.get("fiOrderCnt")))
                fi_gmv = _db_num(dbm.get("fiOrderGmv"))
                pay_comm = _db_num(dbm.get("payCommAmount"))
            else:
                src = "none"
                order_cnt = 0
                order_gmv = 0.0
                fee = 0.0

        disp_name = (c.get("name") or rich_names.get(sid)
                     or (ordm or {}).get("name") or sid)
        cap_dict: dict = {}
        act_meta: dict = {}
        s0s: list = []
        e0s: list = []
        for rk in win_order:
            w = win_by_rec[rk]
            r = w["rec"]
            days = sorted(w.get("days") or [])
            if not days:
                continue
            # 生效期只展示在所选区间内真正生效的日期段（活动区间交集）
            rs0, re0 = days[0], days[-1]
            s0s.append(rs0)
            e0s.append(re0)
            uid = str(r.get("cpUnionId") or "").strip()
            if uid:
                cap_dict.setdefault(uid, (r.get("cpUnionName")
                                          or (unions.get(uid) or {}).get("name") or uid))
            aid = str(r.get("activityId") or "").strip()
            if not aid:
                continue
            opt = str(r.get("optTime") or "")
            am = act_meta.get(aid)
            if am is None:
                act_meta[aid] = {
                    "name": str(r.get("activityName") or aid).strip(),
                    "commission": r.get("commission"), "serviceFee": r.get("serviceFee"),
                    "start": rs0, "end": re0, "opt": opt,
                }
            else:
                if rs0 and (not am["start"] or rs0 < am["start"]):
                    am["start"] = rs0
                if re0 and (not am["end"] or re0 > am["end"]):
                    am["end"] = re0
                if opt > str(am.get("opt") or ""):
                    am["name"] = str(r.get("activityName") or am["name"]).strip()
                    am["commission"] = r.get("commission")
                    am["serviceFee"] = r.get("serviceFee")
                    am["opt"] = opt

        cap_pills = "".join(
            f'<a class="cpbtn" href="javascript:void(0)" '
            f'onclick="actSeeCaptain(\'{_e(uid)}\');return false;" '
            f'title="点击查看 {_e(unm)} 的报名活动">{_e(unm)}</a>'
            for uid, unm in cap_dict.items()
        ) or '<span class="hint" style="margin:0">—</span>'
        act_items = sorted(act_meta.items(),
                           key=lambda kv: str(kv[1].get("opt") or ""), reverse=True)
        act_names = [it["name"] for _aid, it in act_items]
        act_links = []
        for aid, it in act_items:
            cm = it.get("commission")
            sf = it.get("serviceFee")
            rate_s = ""
            if cm not in (None, ""):
                rate_s = f" · {float(cm):g}%" + (f"+{float(sf):g}%" if sf not in (None, "") else "")
            rs0, re0 = str(it.get("start") or ""), str(it.get("end") or "")
            anm = str(it.get("name") or aid)
            act_links.append(
                f'<a class="actlnk" href="javascript:void(0)" '
                f'onclick="actOpenActivity(\'{_e(aid)}\',\'{_e(rs0)}\',\'{_e(re0)}\');return false;" '
                f'title="点击查看活动「{_e(anm)}」精确订单明细">{_e(anm)}{_e(rate_s)}</a>')
        shown_links = list(act_links[:4])
        if len(act_links) > 4:
            shown_links.append(
                f'<span class="hint" style="margin:0" title="{_e(" / ".join(act_names))}">'
                f'等{len(act_links)}个活动</span>')
        prom_sub = ('<span class="sub" title="' + _e(" / ".join(act_names)) + '">'
                    + " / ".join(shown_links) + '</span>') if shown_links else ""
        prom_cell = f'<div>{cap_pills}</div>{prom_sub}'

        s0 = min(s0s) if s0s else ""
        e0 = max(e0s) if e0s else ""
        eff_html = (f'<span title="{_e(" / ".join(act_names))}">{_fmt_period(s0, e0)}</span>'
                    if (s0 or e0) else '—')
        s_txt = " ".join(p for p in (
            disp_name, sid, acct_lab, s0, e0, " ".join(act_names),
            " ".join(cap_dict.values()),
        ) if p).lower()
        sku_items.append({
            "accountLabel": acct_lab, "skuId": sid, "name": disp_name,
            "clicks": clicks, "order_cnt": order_cnt, "order_gmv": order_gmv,
            "fee": fee, "fi_order": fi_order, "fi_gmv": fi_gmv,
            "pay_comm": pay_comm, "src": src, "search": s_txt,
            "prom_cell": prom_cell, "eff_html": eff_html,
            "img": (sku_imgs or {}).get(sid) or "",
            "name_lnk": _sku_link(sid, label=disp_name, cls="nmlink",
                                  title=f"打开京东商品页：{disp_name}"),
            "sid_lnk": _sku_link(sid),
        })

    sku_items.sort(key=lambda e: (-e["order_gmv"], -e["order_cnt"], e["name"]))
    sku_trs = []
    for e in sku_items:
        clk_txt = _an(e["clicks"]) if e["clicks"] is not None else "—"
        ord_sub = (f'<span class="sub">完成 {_an(e["fi_order"])}</span>'
                   if e["fi_order"] is not None else "")
        gmv_sub = (f'<span class="sub">完成 {_amoney(e["fi_gmv"])}</span>'
                   if e["fi_gmv"] is not None else "")
        fee = e["fee"]
        fee_txt = _amoney(fee) if fee is not None else "—"
        fee_sub = (f'<span class="sub">付 {_amoney(e["pay_comm"])}</span>'
                   if e["pay_comm"] is not None else "")
        roi_html = f'<b>{_an(e["order_gmv"] / fee, 2)}</b>' if fee else "—"
        sku_trs.append(
            f'<tr data-sku-row="1" data-acc="{_e(e["accountLabel"])}"'
            f' data-search="{_e(e["search"])}"'
            f' data-clicks="{(e["clicks"] or 0):.0f}"'
            f' data-orders="{e["order_cnt"]:.0f}" data-gmv="{e["order_gmv"]:.2f}"'
            f' data-fee="{(fee or 0):.2f}">'
            f'<td class="l sku">{_prod_cell(e["skuId"], e["name"], e.get("img") or "")}</td>'
            f'<td class="l promcell" style="max-width:210px">{e["prom_cell"]}</td>'
            f'<td class="l acc"><span class="acctag">{_e(e["accountLabel"])}</span></td>'
            f'<td class="l eff">{e["eff_html"]}</td>'
            f'<td class="n">{clk_txt}</td>'
            f'<td class="n">{_an(e["order_cnt"])}{ord_sub}</td>'
            f'<td class="n">{_amoney(e["order_gmv"])}{gmv_sub}</td>'
            f'<td class="n fee">{fee_txt}{fee_sub}</td>'
            f'<td class="n">{roi_html}</td></tr>')
    sku_srcs = {e["src"] for e in sku_items}
    if not sku_items:
        if is_today:
            src_note = ("今日实时暂无团长招商计划出单商品" if rt_ready
                        else "今日实时 SKU 级商品数据待刷新，请点右上角「刷新今日实时」")
        else:
            src_note = "当前区间暂无 SKU 级商品数据，可点右上角「增量同步」补齐"
    elif is_today:
        src_note = "今日实时 TOP 商品（数据看板·团长招商计划，SKU 级）；预估费用/ROI 需次日结算"
    elif "db" in sku_srcs:
        src_note = "SKU 级明细（京东数据看板·团长招商计划；同日多团长重叠取佣金+服务费最高）"
        if "ord" in sku_srcs or "none" in sku_srcs:
            src_note += " · 部分 SKU 看板日明细未结算，已按本地订单明细兜底"
    elif "ord" in sku_srcs:
        src_note = "SKU 级明细（本地订单明细兜底；京东看板昨日数据次日约 09:40 结算补齐，点击量/完成数据暂缺）"
    else:
        src_note = "SKU 级明细（京东数据看板·团长招商计划；同日多团长重叠取佣金+服务费最高）"
    if sku_trs:
        sku_trs.append('<tr id="skuNoMatch" style="display:none"><td colspan="9" class="l hint" '
                       'style="padding:18px">没有匹配的商品</td></tr>')
        sku_body = "".join(sku_trs)
    else:
        if is_today:
            empty_txt = ("今日实时暂无团长招商计划出单商品" if rt_ready
                         else "今日实时 SKU 级商品数据待刷新，点击右上角「刷新今日实时」获取")
        else:
            empty_txt = "当前区间暂无 SKU 级商品数据，可点「增量同步」补齐"
        sku_body = f'<tr><td colspan="9" class="l hint" style="padding:18px">{empty_txt}</td></tr>'
    sku_accs: list = []
    for e in sku_items:
        if e["accountLabel"] not in sku_accs:
            sku_accs.append(e["accountLabel"])
    if len(sku_accs) > 1:
        sku_accs.sort()
    sku_acc_sel = (
        '<select id="skuAccFilter" class="act-sel" onchange="actSkuAccChange(this.value)">'
        '<option value="">全部账号</option>'
        + "".join(f'<option value="{_e(a)}"{" selected" if a == kacc else ""}>{_e(a)}</option>'
                  for a in sku_accs)
        + '</select>'
    ) if len(sku_accs) > 1 else ""
    db_link = (' <a class="actlnk" href="https://jzt.jd.com/jtk/#/data-board" '
               'target="_blank" rel="noopener noreferrer">打开京东数据看板 ↗</a>')
    sku_card = (
        '<div class="act-card">'
        '<div class="act-card-h">'
        f'<h3>商品效果 <span class="cntb" id="skuEffectCount">{len(sku_items)}</span>'
        f'<span class="meta">{_e(src_note)}{db_link}</span>'
        '<span class="meta" id="skuFilterSum" style="color:var(--primary);display:none"></span></h3>'
        f'<div style="display:flex;gap:8px;align-items:center">{sku_acc_sel}'
        '<input id="skuEffectQ" class="act-inp" style="min-width:220px" placeholder="搜商品 / SKU / 团长 / 活动…" '
        f'title="多词筛选：「；」任一命中，「：」同时命中" value="{_e(kq)}" '
        'oninput="actSkuQInput(this.value)"></div>'
        '</div>'
        '<div class="act-tblwrap"><table><thead><tr>'
        '<th class="l">商品（SKU）</th><th class="l">推广团长 / 活动</th><th class="l">账号</th>'
        '<th class="l">生效时间</th><th class="n">点击量</th><th class="n">下单订单量</th>'
        '<th class="n">下单订单金额</th><th class="n">预估费用</th><th class="n">ROI</th>'
        f'</tr></thead><tbody id="skuEffectBody">{sku_body}</tbody></table></div></div>')
    if sku_items:
        n_sku_ord = sum(1 for e in sku_items if e["order_cnt"] > 0)
        kpis_html = kpis_html.replace(f'出单商品 {n_order_sku}',
                                      f'出单商品 {n_sku_ord}')

    # 每日数据表（单日视图自动附带近 7 天含今日，点击任意天直接切到当天团长诊断）
    if single_day and not union_sel:
        tbl_end = max(end, today_iso)
        tbl_start = (dt.date.fromisoformat(tbl_end) - dt.timedelta(days=6)).isoformat()
        extra_perf = activity.load_perf(acc_keys, tbl_start, tbl_end)
        tbl_daily: dict = {}
        for d in extra_perf.get("days") or []:
            s = d.get("summary") or {}
            day = str(d.get("date") or "")
            fa = str(d.get("fetchedAt") or "")
            c = tbl_daily.setdefault(day, {
                "click": 0.0, "order": 0.0, "gmv": 0.0, "fee": 0.0,
                "cpCnt": 0, "skuCnt": 0, "unionCnt": 0, "fetchedAt": "",
            })
            c["click"] += float(s.get("clickCnt") or 0)
            c["order"] += float(s.get("inOrderCnt") or 0)
            c["cpCnt"] += int(s.get("inOrderCpUnionCnt") or 0)
            c["skuCnt"] += int(s.get("inOrderSkuCnt") or 0)
            c["unionCnt"] += int(s.get("inOrderUnionCnt") or 0)
            c["gmv"] += sum(float(r.get("estimateGMV") or 0) for r in d.get("sku") or [])
            c["fee"] += sum(float(r.get("estimateFee") or 0) for r in d.get("sku") or [])
            if fa > c["fetchedAt"]:
                c["fetchedAt"] = fa
        tbl_span = list(reversed(ds.day_span(tbl_start, tbl_end)))
        tbl_title = "每日数据（近 7 天含今日）"
    else:
        tbl_daily = daily
        tbl_span = list(reversed(ds.day_span(start, end)))
        tbl_title = f"每日数据（{start} ~ {end}）"

    max_od = max([v.get("order", 0) for v in tbl_daily.values()] or [0]) or 1
    d_trs = []
    for day in tbl_span:
        v = tbl_daily.get(day) or {}
        od = float(v.get("order") or 0)
        clk = float(v.get("click") or 0)
        gmv = float(v.get("gmv") or 0)
        fee = float(v.get("fee") or 0)
        d_roi = (gmv / fee) if fee else 0.0
        w = 0 if not od else max(int(round(od / max_od * 100)), 4)
        fa = str(v.get("fetchedAt") or "")
        is_sel = (single_day and day == start)
        tag = ""
        if day == today_iso:
            hhmm = fa[11:16] if len(fa) >= 16 else ""
            tag = f' <span class="rtpill"><i class="dot"></i>实时{(" " + hhmm) if hhmm else ""}</span>'
        elif day == yday_iso:
            tag = ' <span class="tagb on">昨天</span>'
        upd = _e(fa[5:16].replace("T", " ")) if fa else "未抓取"
        meta = f'{int(v.get("cpCnt") or 0)} 团长 · {int(v.get("skuCnt") or 0)} 品 · {int(v.get("unionCnt") or 0)} 推客'
        d_trs.append(
            f'<tr class="rowlink{" selrow" if is_sel else ""}" onclick="actPickDay(\'{_e(day)}\')">'
            f'<td class="l mono">{_e(day)}{tag}</td>'
            f'<td class="n">{_an(clk)}</td>'
            f'<td class="n"><span class="daybar"><span>{_an(od)}</span>'
            f'<span class="bar"><i style="width:{w}%"></i></span></span></td>'
            f'<td class="n">{_amoney(gmv)}</td>'
            f'<td class="n">{_amoney(fee)}</td>'
            f'<td class="n"><b>{_an(d_roi, 2) if fee else "—"}</b></td>'
            f'<td class="n" style="white-space:nowrap">{meta}</td>'
            f'<td class="n" style="white-space:nowrap;color:var(--muted2)">{upd}</td></tr>')
    daily_card = (
        '<div class="act-card">'
        f'<div class="act-card-h"><h3>{tbl_title}</h3>'
        '<span class="meta">点击任意日期行 → 立即切换查看当天团长诊断与环比</span></div>'
        '<div class="act-tblwrap"><table><thead><tr>'
        '<th class="l">日期</th><th class="n">点击量</th><th class="n">引入订单</th>'
        '<th class="n">预估 GMV</th><th class="n">预估总费用</th><th class="n">ROI</th>'
        '<th class="n">团长 / 商品 / 推客</th><th class="n">数据时间</th>'
        f'</tr></thead><tbody>{"".join(d_trs)}</tbody></table></div></div>')

    return warn_html + kpis_html + cp_card + sku_card + daily_card


def _render_regular_tab(acc_keys: list, labels: dict, sku_names: dict,
                        start: str, end: str, single_day: bool, is_today: bool,
                        today_iso: str, yday_iso: str, rq: str = "", rch: str = "",
                        sku_imgs: dict | None = None) -> str:
    """常规推广（全店推广 planType=1 + 单品计划 planType=12）：仅缓存、记录、筛选查看，
    不并入团长招商活动口径。"""
    reg = activity.load_db_regular(acc_keys, start, end)
    reg_orders = (activity.load_regular_orders(acc_keys, start, end)
                  if not is_today else {"accounts": {}, "coverage": {}})
    plan_days: dict = {pt: {} for pt in _REG_TYPES}
    rt_plans: dict = {pt: {k: 0.0 for k in _DB_SUM_KEYS} for pt in _REG_TYPES}
    rt_rows: list = []
    rt_ready = False
    rt_at = ""
    sum_at = ""
    for ak in acc_keys:
        adoc = reg.get(ak) or {}
        fa_sum = str(adoc.get("updatedAt") or "")
        if fa_sum > sum_at:
            sum_at = fa_sum
        for pt in _REG_TYPES:
            for day, row in ((adoc.get("plans") or {}).get(pt) or {}).items():
                cur = plan_days[pt].setdefault(day, {k: 0.0 for k in _DB_SUM_KEYS})
                for k in _DB_SUM_KEYS:
                    cur[k] += _db_num((row or {}).get(k))
        rt = adoc.get("realtime") or {}
        if str(rt.get("date") or "") == today_iso:
            rt_ready = True
            fa_rt = str(rt.get("fetchedAt") or "")
            if fa_rt > rt_at:
                rt_at = fa_rt
            for pt in _REG_TYPES:
                rp = (rt.get("plans") or {}).get(pt) or {}
                for k in _DB_SUM_KEYS:
                    rt_plans[pt][k] += _db_num(rp.get(k))
            for rr in rt.get("rows") or []:
                rt_rows.append((ak, str(rr.get("planType") or ""), rr))

    if is_today:
        total_by_pt = {pt: dict(rt_plans[pt]) for pt in _REG_TYPES}
    else:
        total_by_pt = {pt: _sum_metrics_rows(plan_days[pt].values()) for pt in _REG_TYPES}
    tot = _sum_metrics_rows(total_by_pt.values())

    def _kpi(label: str, val: str, sub: str = "", accent: bool = False) -> str:
        cls = "act-kpi accent" if accent else "act-kpi"
        return (f'<div class="{cls}"><div class="lbl">{label}</div>'
                f'<div class="val">{val}</div><div class="sub">{sub}</div></div>')

    kpis_html = (
        '<div class="act-kpis">'
        + _kpi("点击量", _an(tot["clicks"]),
               f'全店 {_an(total_by_pt["1"]["clicks"])} · 单品 {_an(total_by_pt["12"]["clicks"])}', is_today)
        + _kpi("引入UV", _an(tot["uv"]), "有效点击引入的独立访客")
        + _kpi("下单订单量", _an(tot["orderCnt"]),
               f'下单流量转化率 {_pct(tot["orderCnt"], tot["clicks"])}')
        + _kpi("下单订单金额", _amoney(tot["orderGmv"]), "有效订单用户实付金额")
        + _kpi("预估佣金金额", _amoney(tot["preCommAmount"]),
               f'预估佣金比例 {_pct(tot["preCommAmount"], tot["orderGmv"])}')
        + _kpi("完成订单量", _an(tot["fiOrderCnt"]), "按订单完成时间")
        + _kpi("完成订单金额", _amoney(tot["fiOrderGmv"]), "按订单完成时间")
        + _kpi("付款佣金金额", _amoney(tot["payCommAmount"]),
               f'付款佣金比例 {_pct(tot["payCommAmount"], tot["fiOrderGmv"])}')
        + _kpi("下单流量转化率", _pct(tot["orderCnt"], tot["clicks"]), "下单订单量 ÷ 点击量")
        + _kpi("付款佣金比例", _pct(tot["payCommAmount"], tot["fiOrderGmv"]), "付款佣金 ÷ 完成金额")
        + '</div>')

    def _split_cells(m: dict) -> str:
        return (
            f'<td class="n">{_an(m["clicks"])}</td>'
            f'<td class="n">{_an(m["uv"])}</td>'
            f'<td class="n">{_an(m["orderCnt"])}</td>'
            f'<td class="n">{_pct(m["orderCnt"], m["clicks"])}</td>'
            f'<td class="n">{_amoney(m["orderGmv"])}</td>'
            f'<td class="n">{_amoney(m["preCommAmount"])}</td>'
            f'<td class="n">{_pct(m["preCommAmount"], m["orderGmv"])}</td>'
            f'<td class="n">{_an(m["fiOrderCnt"])}</td>'
            f'<td class="n">{_amoney(m["fiOrderGmv"])}</td>'
            f'<td class="n">{_amoney(m["payCommAmount"])}</td>'
            f'<td class="n">{_pct(m["payCommAmount"], m["fiOrderGmv"])}</td>')

    split_trs = []
    for pt in _REG_TYPES:
        split_trs.append(
            f'<tr><td class="l"><b>{_REG_LABELS[pt]}</b>'
            f'<span class="sub">planType={pt} · 常规低佣金渠道</span></td>'
            f'{_split_cells(total_by_pt[pt])}</tr>')
    split_trs.append(
        '<tr class="selrow"><td class="l"><b>合计</b>'
        '<span class="sub">不含团长招商计划 planType=7</span></td>'
        f'{_split_cells(tot)}</tr>')
    split_card = (
        '<div class="act-card">'
        '<div class="act-card-h">'
        '<h3>计划类型拆分 <span class="cntb">常规低佣金</span></h3>'
        '<span class="meta">仅作记录与筛选查看，不参与团长招商活动口径 / ROI 优化</span>'
        '</div>'
        '<div class="act-tblwrap"><table><thead><tr>'
        '<th class="l">渠道</th><th class="n">点击量</th><th class="n">引入UV</th>'
        '<th class="n">下单订单量</th><th class="n">下单流量转化率</th>'
        '<th class="n">下单订单金额</th><th class="n">预估佣金金额</th>'
        '<th class="n">预估佣金比例</th><th class="n">完成订单量</th>'
        '<th class="n">完成订单金额</th><th class="n">付款佣金金额</th>'
        '<th class="n">付款佣金比例</th>'
        f'</tr></thead><tbody>{"".join(split_trs)}</tbody></table></div></div>')

    # SKU 明细：历史用订单明细里落的 regular（全店/单品，按下单日）；今日实时用 qualityGoodsTop 实时 TOP
    sku_items: list = []
    if is_today:
        for ak, pt, rr in rt_rows:
            sid = str(rr.get("skuId") or "").strip()
            if not sid:
                continue
            sku_items.append({
                "ak": ak, "pt": pt, "sid": sid,
                "name": str(rr.get("skuName") or sku_names.get(sid) or sid),
                "img": (sku_imgs or {}).get(sid) or "",
                "orders": int(_db_num(rr.get("orderCnt"))),
                "qty": None, "gmv": _db_num(rr.get("orderGmv")),
                "fee": None, "fee_na": True,
                "accountLabel": labels.get(ak, ak),
            })
    else:
        for ak in acc_keys:
            adoc = (reg_orders.get("accounts") or {}).get(ak) or {}
            for pt in _REG_TYPES:
                for sid, info in (adoc.get(pt) or {}).items():
                    orders = int(_db_num(info.get("orders")))
                    if orders <= 0:
                        continue
                    sku_items.append({
                        "ak": ak, "pt": pt, "sid": str(sid),
                        "name": info.get("name") or sku_names.get(str(sid)) or str(sid),
                        "img": (sku_imgs or {}).get(str(sid)) or "",
                        "orders": orders, "qty": int(_db_num(info.get("qty"))),
                        "gmv": _db_num(info.get("gmv")), "fee": _db_num(info.get("fee")),
                        "fee_na": False,
                        "accountLabel": labels.get(ak, ak),
                    })
    sku_items.sort(key=lambda e: (-e["gmv"], -e["orders"], e["name"]))
    sku_trs = []
    for e in sku_items:
        fee_na = e["fee_na"]
        ch_label = _REG_LABELS.get(e["pt"], e["pt"])
        name_lnk = _sku_link(e["sid"], label=e["name"], cls="nmlink",
                             title=f"打开京东商品页：{e['name']}")
        sid_lnk = _sku_link(e["sid"])
        fee_txt = "—" if fee_na else _amoney(e["fee"])
        rate_txt = "—" if (fee_na or not e["gmv"]) else _pct(e["fee"], e["gmv"])
        qty_txt = "—" if e["qty"] is None else _an(e["qty"])
        search_txt = " ".join(p for p in (
            e["name"], e["sid"], ch_label, e["pt"], e["accountLabel"],
        ) if p).lower()
        sku_trs.append(
            f'<tr data-reg-row="1" data-ch="{_e(e["pt"])}"'
            f' data-acc="{_e(e["accountLabel"])}" data-search="{_e(search_txt)}"'
            f' data-orders="{e["orders"]:.0f}" data-gmv="{e["gmv"]:.2f}"'
            f' data-fee="{(0 if fee_na else e["fee"]):.2f}">'
            f'<td class="l sku">{_prod_cell(e["sid"], e["name"], e.get("img") or "")}</td>'
            f'<td class="l"><span class="acctag">{_e(ch_label)}</span></td>'
            f'<td class="l acc"><span class="acctag">{_e(e["accountLabel"])}</span></td>'
            f'<td class="n">{_an(e["orders"])}</td>'
            f'<td class="n">{qty_txt}</td>'
            f'<td class="n">{_amoney(e["gmv"])}</td>'
            f'<td class="n fee">{fee_txt}</td>'
            f'<td class="n">{rate_txt}</td></tr>')
    if sku_trs:
        sku_trs.append('<tr id="regularNoMatch" style="display:none"><td colspan="8" '
                       'class="l hint" style="padding:18px">没有匹配的商品</td></tr>')
        sku_body = "".join(sku_trs)
    else:
        if is_today:
            empty_txt = ("今日实时暂无全店推广/单品计划出单商品" if rt_ready
                         else "今日实时常规推广数据待刷新，请点右上角「刷新今日实时」")
        else:
            has_cache = any(plan_days[pt] for pt in _REG_TYPES)
            empty_txt = ("当前区间暂无常规推广出单 SKU，可点右上角「增量同步」补齐缓存"
                         if not has_cache else
                         "当前区间订单明细里暂无常规渠道 SKU 明细（日汇总/拆分/趋势不受影响；"
                         "增量同步后订单明细会一并记录）")
        sku_body = f'<tr><td colspan="8" class="l hint" style="padding:18px">{empty_txt}</td></tr>'
    ch_opts = ('<option value="">全部渠道</option>'
               + "".join(f'<option value="{pt}"{" selected" if rch == pt else ""}>'
                         f'{_REG_LABELS[pt]}</option>' for pt in _REG_TYPES))
    db_link = ('<a class="actlnk" href="https://jzt.jd.com/jtk/#/data-board" '
               'target="_blank" rel="noopener noreferrer">打开京东数据看板 ↗</a>')
    exp_days = len(list(ds.day_span(start, end)) or []) if not is_today else 0
    cov_days = set()
    for ak in acc_keys:
        cov = (reg_orders.get("coverage") or {}).get(ak) or {}
        cov_days.update(cov.get("covered") or [])
    if is_today:
        sku_meta = "今日实时 TOP 商品（每渠道 TOP，预估佣金/佣金比例需次日结算）"
    else:
        sku_meta = (f"按下单日订单明细汇总；SKU 明细覆盖 {len(cov_days)}/{exp_days} 天"
                    if exp_days else "按下单日订单明细汇总")
    sku_card = (
        '<div class="act-card">'
        '<div class="act-card-h">'
        f'<h3>SKU 明细（常规推广） <span class="cntb" id="regularCount">{len(sku_items)}</span>'
        '<span class="meta">仅记录与筛选查看，不参与团长活动口径 / ROI 优化 · '
        f'数据源：全店推广(planType=1) + 单品计划(planType=12) · {sku_meta} {db_link}</span>'
        '<span class="meta" id="regularFilterSum" style="color:var(--primary);display:none"></span></h3>'
        '<div style="display:flex;gap:8px;align-items:center">'
        f'<select id="regularCh" class="act-sel" onchange="actRegularChChange(this.value)">{ch_opts}</select>'
        '<input id="regularQ" class="act-inp" style="width:240px" placeholder="搜商品 / SKU / 渠道…" '
        f'value="{_e(rq)}" oninput="actRegularQInput(this.value)"></div>'
        '</div>'
        '<div class="act-tblwrap"><table><thead><tr>'
        '<th class="l">商品（SKU）</th><th class="l">渠道</th><th class="l">账号</th>'
        '<th class="n">下单订单量</th><th class="n">件数</th><th class="n">下单订单金额</th>'
        '<th class="n">预估佣金金额</th><th class="n">佣金比例</th>'
        f'</tr></thead><tbody id="regularBody">{sku_body}</tbody></table></div></div>')

    # 每日汇总（全店 + 单品合计）
    daily_trs = []
    if is_today:
        day_rows = [(today_iso, tot, rt_ready)]
    else:
        day_rows = []
        for day in reversed(list(ds.day_span(start, end)) or []):
            m = _sum_metrics_rows([plan_days["1"].get(day) or {},
                                   plan_days["12"].get(day) or {}])
            has_data = (day in plan_days["1"]) or (day in plan_days["12"])
            day_rows.append((day, m, has_data))
    for day, m, has_data in day_rows:
        mark = "" if has_data or is_today else '<span class="sub">未同步</span>'
        daily_trs.append(
            f'<tr><td class="l mono">{_e(day)}{mark}</td>'
            f'<td class="n">{_an(m["clicks"])}</td>'
            f'<td class="n">{_an(m["uv"])}</td>'
            f'<td class="n">{_an(m["orderCnt"])}</td>'
            f'<td class="n">{_pct(m["orderCnt"], m["clicks"])}</td>'
            f'<td class="n">{_amoney(m["orderGmv"])}</td>'
            f'<td class="n">{_amoney(m["preCommAmount"])}</td>'
            f'<td class="n">{_pct(m["preCommAmount"], m["orderGmv"])}</td>'
            f'<td class="n">{_an(m["fiOrderCnt"])}</td>'
            f'<td class="n">{_amoney(m["fiOrderGmv"])}</td>'
            f'<td class="n">{_amoney(m["payCommAmount"])}</td>'
            f'<td class="n">{_pct(m["payCommAmount"], m["fiOrderGmv"])}</td></tr>')
    daily_card = (
        '<div class="act-card">'
        '<div class="act-card-h">'
        f'<h3>每日汇总（全店推广 + 单品计划）</h3>'
        '<span class="meta">不含团长招商计划；仅用于记录查看</span>'
        '</div>'
        '<div class="act-tblwrap"><table><thead><tr>'
        '<th class="l">日期</th><th class="n">点击量</th><th class="n">引入UV</th>'
        '<th class="n">下单订单量</th><th class="n">下单流量转化率</th>'
        '<th class="n">下单订单金额</th><th class="n">预估佣金金额</th>'
        '<th class="n">预估佣金比例</th><th class="n">完成订单量</th>'
        '<th class="n">完成订单金额</th><th class="n">付款佣金金额</th>'
        '<th class="n">付款佣金比例</th>'
        f'</tr></thead><tbody>{"".join(daily_trs)}</tbody></table></div></div>')

    warn_html = ""
    if is_today and not rt_ready:
        warn_html = ('<div class="warn">今日实时常规推广（全店/单品）数据尚未刷新，'
                     '点击右上角「刷新今日实时」后显示。</div>')
    elif not is_today and not any(plan_days[pt] for pt in _REG_TYPES):
        warn_html = ('<div class="warn">本地暂无常规推广缓存，点击右上角「增量同步」补齐'
                     '（首次会拉取 90 天全店推广/单品计划汇总）。</div>')
    acc_names = [labels.get(k, k) for k in acc_keys]
    scope_txt = (f"全部账号（{' + '.join(acc_names)}）" if len(acc_names) > 1
                 else (acc_names[0] if acc_names else "—"))
    upd_parts = []
    if rt_at:
        upd_parts.append(f"今日实时 {rt_at[11:16]} 更新")
    if sum_at:
        upd_parts.append(f"日汇总 {sum_at[5:16].replace('T', ' ')} 更新")
    upd_txt = (" · " + " · ".join(upd_parts)) if upd_parts else ""
    scope_bar = (
        '<div class="act-statbar">'
        '<span>口径：<b>全店推广 + 单品计划</b>（不含团长招商计划 planType=7）</span>'
        f'<span>当前账号：<b>{_e(scope_txt)}</b></span>'
        '<span>数据看板「基础数据」= 本页 + 团长招商计划(planType=7)</span>'
        f'<span style="margin-left:auto">{_e(upd_txt.lstrip(" · "))}</span>'
        '</div>')
    return warn_html + scope_bar + kpis_html + split_card + sku_card + daily_card


def _render_activity_detail(act_sel: str, acc_keys: list, labels: dict,
                            items: dict, unions: dict, signups: list,
                            sku_names: dict, start: str, end: str,
                            sku_imgs: dict | None = None) -> str:
    act_all = [r for r in signups if str(r.get("activityId")) == act_sel]
    act_info = items.get(act_sel) or {}
    act_title = act_info.get("title") or (act_all[0].get("activityName") if act_all else "") or act_sel
    act_union_ids = {str(r.get("cpUnionId")) for r in act_all if r.get("cpUnionId")}
    if act_info.get("cpUnionId"):
        act_union_ids.add(str(act_info["cpUnionId"]))
    unames = "、".join((unions.get(u) or {}).get("name") or u for u in sorted(act_union_ids)) or "—"
    period = ""
    if act_info.get("startTime") or act_info.get("endTime"):
        period = f" · 活动期 {act_info.get('startTime') or '?'} ~ {act_info.get('endTime') or '?'}"

    odata = activity.load_orders(acc_keys, start, end)
    order_cov = len({x.get("date") for x in odata.get("days") or []})
    tot = {"orders": 0, "qty": 0, "gmv": 0.0, "fee": 0.0, "cosFee": 0.0, "cpFee": 0.0}
    entries: list = []
    if order_cov:
        # 同一账号同一 SKU 被同一团长重新报名时（旧活动到期日 = 新报名生效首日），
        # 京东订单明细的 cpActId 仍挂旧活动，页面上新报名行会变成 0 单。
        # 这里按「同日生效报名取佣金+服务费最高、费率相同取最新报名」的页面口径
        # 改归到胜出的同团长生效力活动，和「商品效果」的生效活动保持一致。
        all_signups = activity.load_signups(acc_keys)
        sig_by_as: dict = {}
        for r in all_signups:
            if r.get("official"):
                continue
            ak_r = str(r.get("account") or "").strip()
            sid_r = str(r.get("skuId") or "").strip()
            if ak_r and sid_r and (r.get("startDate") or r.get("endDate")):
                sig_by_as.setdefault((ak_r, sid_r), []).append(r)

        def _act_union(aid: str) -> str:
            info = items.get(aid) or {}
            uid = str(info.get("cpUnionId") or "").strip()
            if uid:
                return uid
            for r in all_signups:
                if str(r.get("activityId") or "") == aid and r.get("cpUnionId"):
                    return str(r["cpUnionId"]).strip()
            return ""

        def _resign_target(ak: str, sid: str, aid: str, day: str) -> str:
            recs = sig_by_as.get((ak, sid)) or []
            cur = [r for r in recs
                   if str(r.get("activityId") or "") == aid and _rec_covers_day(r, day)]
            uid = str((cur[0].get("cpUnionId") if cur else "") or "").strip() or _act_union(aid)
            if not cur or not uid:
                return aid
            pool = [r for r in recs
                    if str(r.get("cpUnionId") or "").strip() == uid and _rec_covers_day(r, day)]
            if len(pool) <= 1:
                return aid
            return str(max(pool, key=_rec_rank).get("activityId") or aid)

        for x in odata["days"]:
            acct_k = str(x.get("account") or "")
            day = str(x.get("date") or "")
            for aid, a in (x.get("acts") or {}).items():
                aid = str(aid)
                for sid, sk in (a.get("skus") or {}).items():
                    sid = str(sid)
                    if _resign_target(acct_k, sid, aid, day) != act_sel:
                        continue
                    o_cos = float(sk.get("cosFee") or 0)
                    o_cp = float(sk.get("cpFee") or 0)
                    o_ord = int(sk.get("orders") or 0)
                    o_qty = int(sk.get("qty") or 0)
                    o_gmv = float(sk.get("gmv") or 0)
                    entries.append({
                        "account": acct_k, "day": day, "skuId": sid,
                        "name": sk.get("name") or sku_names.get(sid) or sid,
                        "orders": o_ord, "qty": o_qty,
                        "gmv": o_gmv, "cosFee": o_cos, "cpFee": o_cp,
                        "fee": o_cos + o_cp,
                    })
                    tot["orders"] += o_ord
                    tot["qty"] += o_qty
                    tot["gmv"] += o_gmv
                    tot["cosFee"] += o_cos
                    tot["cpFee"] += o_cp
                    tot["fee"] += o_cos + o_cp

    # 按「账号 × SKU × 生效时间」归集
    slot_map: dict = {}
    slots_by_as: dict = {}
    for r in act_all:
        sid = str(r.get("skuId") or "").strip()
        if not sid:
            continue
        ak = str(r.get("account") or "").strip()
        s0, e0 = str(r.get("startDate") or "").strip(), str(r.get("endDate") or "").strip()
        sk = (ak, sid, s0, e0)
        row = slot_map.get(sk)
        if row is None:
            row = {
                "account": ak, "accountLabel": str(r.get("accountLabel") or labels.get(ak, ak) or "—"),
                "skuId": sid, "name": sku_names.get(sid) or str(r.get("skuName") or "").strip() or sid,
                "start": s0, "end": e0, "commissions": [], "serviceFees": [],
                "orders": 0, "qty": 0, "gmv": 0.0, "cosFee": 0.0, "cpFee": 0.0, "fee": 0.0,
            }
            slot_map[sk] = row
            slots_by_as.setdefault((ak, sid), []).append(row)
        if r.get("commission") not in (None, ""):
            row["commissions"].append(r.get("commission"))
        if r.get("serviceFee") not in (None, ""):
            row["serviceFees"].append(r.get("serviceFee"))

    for oe in entries:
        k_as = (oe["account"], oe["skuId"])
        cands = slots_by_as.get(k_as)
        if cands:
            target = _pick_slot(cands, oe["day"])
        else:
            sk = (oe["account"], oe["skuId"], "", "")
            target = slot_map.get(sk)
            if target is None:
                target = {
                    "account": oe["account"],
                    "accountLabel": labels.get(oe["account"], oe["account"]) or "—",
                    "skuId": oe["skuId"],
                    "name": oe["name"] or sku_names.get(oe["skuId"]) or oe["skuId"],
                    "start": "", "end": "", "commissions": [], "serviceFees": [],
                    "orders": 0, "qty": 0, "gmv": 0.0, "cosFee": 0.0, "cpFee": 0.0, "fee": 0.0,
                }
                slot_map[sk] = target
                slots_by_as.setdefault(k_as, []).append(target)
        if oe["name"] and (target["name"] == target["skuId"] or not target["name"]):
            target["name"] = oe["name"]
        target["orders"] += oe["orders"]
        target["qty"] += oe["qty"]
        target["gmv"] += oe["gmv"]
        target["cosFee"] += oe["cosFee"]
        target["cpFee"] += oe["cpFee"]
        target["fee"] += oe["fee"]

    srows = sorted(
        slot_map.values(),
        key=lambda e: (e["start"] or "", e["end"] or "", e["gmv"], e["orders"]),
        reverse=True,
    )
    act_roi = (tot["gmv"] / tot["fee"]) if tot["fee"] else 0.0
    out_skus = sum(1 for e in srows if e["orders"] > 0)

    trs = []
    for e in srows:
        nm_lnk = _sku_link(e["skuId"], label=e["name"], cls="nmlink", title=f'打开京东商品页：{e["name"]}')
        id_lnk = _sku_link(e["skuId"])
        rate_nums = [float(v) for v in e["commissions"] if v not in (None, "")]
        rate_num = max(rate_nums) if rate_nums else 0.0
        roi_num = (e["gmv"] / e["fee"]) if e["fee"] else 0.0
        trs.append(
            f'<tr data-detail-row="1"'
            f' data-s-name="{_e(e["name"])}"'
            f' data-s-acc="{_e(e["accountLabel"])}"'
            f' data-s-start="{_e(e["start"])}"'
            f' data-s-end="{_e(e["end"])}"'
            f' data-s-rate="{rate_num:.2f}"'
            f' data-s-orders="{e["orders"]}"'
            f' data-s-qty="{e["qty"]}"'
            f' data-s-gmv="{e["gmv"]:.2f}"'
            f' data-s-fee="{e["fee"]:.2f}"'
            f' data-s-roi="{roi_num:.4f}">'
            f'<td class="l sku">{_prod_cell(e["skuId"], e["name"], (sku_imgs or {}).get(str(e["skuId"])) or "")}</td>'
            f'<td class="l acc"><span class="acctag">{_e(e["accountLabel"])}</span></td>'
            f'<td class="l eff">{_fmt_period(e["start"], e["end"])}</td>'
            f'<td class="n fee">{_e(_fmt_rate_range(e["commissions"]))}'
            f'<span class="sub">服 {_e(_fmt_rate_range(e["serviceFees"]))}</span></td>'
            f'<td class="n">{_an(e["orders"])}</td>'
            f'<td class="n">{_an(e["qty"])}</td>'
            f'<td class="n">{_amoney(e["gmv"])}</td>'
            f'<td class="n fee">{_amoney(e["fee"])}'
            f'<span class="sub">佣 {_amoney(e["cosFee"])} · 服 {_amoney(e["cpFee"])}</span></td>'
            f'<td class="n"><b>{_an(e["gmv"] / e["fee"], 2) if e["fee"] else "—"}</b></td></tr>')
    body = "".join(trs) or '<tr><td colspan="9" class="l hint" style="padding:16px">该区间暂无订单明细记录</td></tr>'
    cov_note = (f"订单明细按活动归集（{start} ~ {end}，覆盖 {order_cov} 天；同日同团长重报归最新生效报名；可直接通过顶部吸顶栏切换区间）"
                if order_cov else
                f"当前区间 {start} ~ {end} 暂无订单明细缓存（今日订单次日结算，可切「昨天 / 近 7 天 / 近 15 天」查看）")

    return (
        '<div class="act-detail">'
        '<div class="act-detail-h">'
        f'<div><h3>{_e(act_title)}</h3>'
        f'<div class="meta" style="margin-top:2px">活动 ID {_e(act_sel)} · 团长 {_e(unames)}{_e(period)} · {_e(cov_note)}</div></div>'
        '<button class="btn sec mini" type="button" onclick="actCloseActivity()">× 关闭详情</button>'
        '</div>'
        '<div class="act-kpis" style="margin-bottom:10px">'
        f'<div class="act-kpi"><div class="lbl">出单商品</div><div class="val">{out_skus} / {len(srows)}</div>'
        '<div class="sub">有效出单 / 报名商品</div></div>'
        f'<div class="act-kpi"><div class="lbl">有效订单</div><div class="val">{_an(tot["orders"])}</div>'
        f'<div class="sub">件数 {_an(tot["qty"])}</div></div>'
        f'<div class="act-kpi"><div class="lbl">预估 GMV</div><div class="val">{_amoney(tot["gmv"])}</div>'
        '<div class="sub">计佣成交额 cosPrice</div></div>'
        f'<div class="act-kpi"><div class="lbl">预估费用</div><div class="val">{_amoney(tot["fee"])}</div>'
        f'<div class="sub">佣 {_amoney(tot["cosFee"])} · 服 {_amoney(tot["cpFee"])}</div></div>'
        f'<div class="act-kpi"><div class="lbl">活动 ROI</div><div class="val">{_an(act_roi, 2) if tot["fee"] else "—"}</div>'
        '<div class="sub">GMV ÷ 预估费用</div></div>'
        '</div>'
        '<div class="act-tblwrap" style="max-height:320px"><table><thead><tr>'
        '<th class="l sortth" data-sort="name" data-type="text" title="点击排序" onclick="actSortDetail(this)">商品<span class="sarr">↕</span></th>'
        '<th class="l sortth" data-sort="acc" data-type="text" title="点击排序" onclick="actSortDetail(this)">账号<span class="sarr">↕</span></th>'
        '<th class="l sortth sort-on" data-sort="start" data-type="date" title="点击排序" onclick="actSortDetail(this)">生效时间<span class="sarr">↓</span></th>'
        '<th class="n sortth" data-sort="rate" data-type="num" title="点击排序" onclick="actSortDetail(this)">佣金 / 服务费<span class="sarr">↕</span></th>'
        '<th class="n sortth" data-sort="orders" data-type="num" title="点击排序" onclick="actSortDetail(this)">订单量<span class="sarr">↕</span></th>'
        '<th class="n sortth" data-sort="qty" data-type="num" title="点击排序" onclick="actSortDetail(this)">件数<span class="sarr">↕</span></th>'
        '<th class="n sortth" data-sort="gmv" data-type="num" title="点击排序" onclick="actSortDetail(this)">预估 GMV<span class="sarr">↕</span></th>'
        '<th class="n sortth" data-sort="fee" data-type="num" title="点击排序" onclick="actSortDetail(this)">预估费用<span class="sarr">↕</span></th>'
        '<th class="n sortth" data-sort="roi" data-type="num" title="点击排序" onclick="actSortDetail(this)">ROI<span class="sarr">↕</span></th>'
        f'</tr></thead><tbody data-sort-key="start" data-sort-dir="desc">{body}</tbody></table></div></div>')


def _render_signup_rows(act_groups: list, act_sel: str) -> str:
    trs = []
    for g in act_groups[:500]:
        aid = g["activityId"]
        min_s = min(g["starts"]) if g["starts"] else ""
        max_e = max(g["ends"]) if g["ends"] else ""
        st_txt, st_cls = _act_status(min_s or g["actStart"], max_e or g["actEnd"])
        if g["official"] and not g["cpUnionName"]:
            union_cell = '<span class="nm">官方活动</span>'
        else:
            uid_sub = f'<span class="sub">ID {_e(g["cpUnionId"])}</span>' if g["cpUnionId"] else ""
            union_cell = f'<span class="nm">{_e(g["cpUnionName"] or "—")}</span>{uid_sub}'
        acc_html = " ".join(f'<span class="acctag">{_e(a)}</span>' for a in g["accounts"]) or "—"
        sku_cnt = len(g["skus"]) or g["rowCount"]
        sku_tip = "；".join(f"{nm or sid} ({sid})" for sid, nm in g["skus"][:12])
        opt_short = g["latestOpt"][5:16] if len(g["latestOpt"]) >= 16 else (g["latestOpt"] or "—")
        search_txt = " ".join(p for p in (
            g["cpUnionName"], g["cpUnionId"], g["activityName"], aid,
            " ".join(g["accounts"]), min_s, max_e,
            " ".join(f"{sid} {nm}" for sid, nm in g["skus"]),
        ) if p).lower()
        trs.append(
            f'<tr class="rowlink{" selrow" if aid == act_sel else ""}"'
            f' data-act="{_e(aid)}" data-search="{_e(search_txt)}"'
            f' data-skus="{sku_cnt}"'
            f' onclick="actOpenActivity(\'{_e(aid)}\',\'{_e(min_s)}\',\'{_e(max_e)}\')">'
            f'<td class="l union">{union_cell}</td>'
            f'<td class="l act"><span class="nm" title="{_e(g["activityName"] or "—")}">'
            f'{_e(g["activityName"] or "—")}</span>'
            f'<span class="sub">ID {_e(aid)}{" · 官方" if g["official"] else ""}</span></td>'
            f'<td class="l acc">{acc_html}</td>'
            f'<td class="n cnt"><span class="cntb" title="{_e(sku_tip)}">{sku_cnt} 个商品</span></td>'
            f'<td class="n eff">{_fmt_period(min_s, max_e)}</td>'
            f'<td class="n fee">{_e(_fmt_rate_range(g["commissions"]))}'
            f'<span class="sub">服 {_e(_fmt_rate_range(g["serviceFees"]))}</span></td>'
            f'<td class="n mono">{_e(opt_short)}</td>'
            f'<td class="n"><span class="tagb {st_cls}">{st_txt}</span></td></tr>')
    if trs:
        trs.append('<tr id="signupNoMatch" style="display:none"><td colspan="8" class="l hint" '
                   'style="padding:18px">没有匹配的活动</td></tr>')
        return "".join(trs)
    return '<tr><td colspan="8" class="l hint" style="padding:18px">暂无报名记录，可点顶部「增量同步」拉取。</td></tr>'


def _render_signups_tab(acc_keys: list, labels: dict, items: dict, unions: dict,
                        signups: list, filtered: list, act_groups: list,
                        sku_names: dict, act_sel: str, sku_sel: str,
                        start: str, end: str, since: str, kw: str, union_sel: str,
                        sq: str = "", sku_imgs: dict | None = None) -> str:
    n_sku = len({r.get("skuId") for r, _ in filtered})
    n_union = len({r.get("cpUnionId") for r, _ in filtered if r.get("cpUnionId")})
    n_on = sum(1 for g in act_groups
               if _act_status(min(g["starts"]) if g["starts"] else g["actStart"],
                              max(g["ends"]) if g["ends"] else g["actEnd"])[1] == "on")

    detail_html = ""
    if act_sel:
        detail_html = _render_activity_detail(
            act_sel=act_sel, acc_keys=acc_keys, labels=labels, items=items,
            unions=unions, signups=signups, sku_names=sku_names, start=start, end=end,
            sku_imgs=sku_imgs,
        )

    statbar = (
        '<div class="act-statbar">'
        f'<span>参与活动 <b>{len(act_groups)}</b>（进行中 <b>{n_on}</b>）</span>'
        f'<span>报名记录 <b>{len(filtered)}</b> 条</span>'
        f'<span>去重商品 <b>{n_sku}</b></span>'
        f'<span>合作团长 <b>{n_union}</b></span>'
        '<span style="margin-left:auto;display:inline-flex;align-items:center;gap:6px">'
        f'报名起始 <input type="date" class="act-date" value="{_e(since)}" '
        'onchange="actSinceChange(this.value)"></span>'
        '</div>')

    table_card = (
        '<div class="act-card">'
        '<div class="act-card-h">'
        f'<h3>报名活动列表 <span class="cntb" id="signupCount">{len(act_groups)}</span>'
        '<span class="meta" id="signupFilterSum" style="color:var(--primary);display:none"></span></h3>'
        '<div style="display:flex;gap:8px;align-items:center">'
        '<input id="signupQ" class="act-inp" style="min-width:220px" placeholder="搜团长 / 活动 / 商品 / SKU…" '
        f'title="多词筛选：「；」任一命中，「：」同时命中" value="{_e(sq)}" '
        'oninput="actSignupQInput(this.value)">'
        '<span class="meta">点击任意活动 → 在上方原地展开订单精确明细</span>'
        '</div></div>'
        '<div class="act-tblwrap tall" id="signupTblWrap"><table><thead><tr>'
        '<th class="l">团长</th><th class="l">活动</th><th class="l">账号</th>'
        '<th class="n">报名商品</th><th class="n">生效时间</th>'
        '<th class="n">佣金 / 服务费</th><th class="n">最近报名</th><th class="n">状态</th>'
        f'</tr></thead><tbody id="signupBody">{_render_signup_rows(act_groups, act_sel)}</tbody></table></div></div>')

    return detail_html + statbar + table_card


def _fmt_plain_num(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return ""
    if f == int(f):
        return str(int(f))
    return f"{f:.2f}".rstrip("0").rstrip(".")


def _collect_renewal_candidates(all_keys: list, acc_keys: list, labels: dict,
                                items: dict, unions: dict, sku_names: dict,
                                sku_imgs: dict, union_sel: str, kw: str,
                                today_iso: str) -> dict:
    """扫描全账号/全团长近 90 天报名记录，筛出「近期已结束且未续/未切其他团长」的 SKU，
    同时计算「3 天内即将到期且无后续续报」的预警清单。

    关键口径：
    - 是否已有进行中或未来预报名，必须跨【全部账号 + 全部团长】全局判定：
      只要某 SKU 在任一团长处存在 endDate >= today 的有效报名（含已切给其他团长），
      就不再进入「已结束待续」清单。
    - 每个 SKU 只保留最近一次结束的报名，避免重复行；附带上期团长效果（单量/GMV/ROI）、
      当前真实/商智前台价与近 7 天商智销量，方便直接评估是否续上并一键 @ 复制话术。
    """
    today_dt = dt.date.fromisoformat(today_iso)
    since_90 = (today_dt - dt.timedelta(days=90)).isoformat()
    cutoff_30 = (today_dt - dt.timedelta(days=30)).isoformat()
    soon_cut = (today_dt + dt.timedelta(days=3)).isoformat()

    all_su = activity.load_signups(all_keys, since=since_90)
    by_sku: dict[str, list[dict]] = {}
    for r in all_su:
        sid = str(r.get("skuId") or "").strip()
        if sid:
            by_sku.setdefault(sid, []).append(r)

    def _end_of(r: dict) -> str:
        return str(r.get("endDate") or r.get("actEnd") or "")[:10]

    def _start_of(r: dict) -> str:
        return str(r.get("startDate") or r.get("actStart") or "")[:10]

    def _rec_sort_key(r: dict) -> tuple:
        return (_end_of(r), _rec_rank(r))

    acc_set = set(acc_keys)
    raw_items: list[tuple[str, int, str, dict]] = []  # (kind, gap_or_left, sid, rec)

    for sid, lst in by_sku.items():
        if not lst:
            continue
        active_recs = [r for r in lst if _end_of(r) >= today_iso]
        if active_recs:
            max_end = max(_end_of(r) for r in active_recs)
            if today_iso <= max_end <= soon_cut:
                cands = [r for r in active_recs if _end_of(r) == max_end]
                cands.sort(key=_rec_sort_key, reverse=True)
                rec = cands[0]
                left_d = (dt.date.fromisoformat(max_end) - today_dt).days
                raw_items.append(("soon", left_d, sid, rec))
            continue

        # 全局没有任何进行中或未来预报名 → 取最近一次结束的活动
        ended_recs = [r for r in lst if _end_of(r) and _end_of(r) < today_iso]
        if not ended_recs:
            continue
        ended_recs.sort(key=_rec_sort_key, reverse=True)
        last = ended_recs[0]
        ed = _end_of(last)
        if ed >= cutoff_30:
            gap_d = (today_dt - dt.date.fromisoformat(ed)).days
            raw_items.append(("lapsed", gap_d, sid, last))

    # 仅在有候选时读取本地缓存：db_sku（上期团长效果）、近 7 天商智销量与最新前台价
    db_days: dict = {}
    db_rt: dict = {}
    if raw_items:
        try:
            db_obj = activity.load_db_sku(all_keys, (today_dt - dt.timedelta(days=45)).isoformat(), today_iso) or {}
            db_days = db_obj.get("days") or {}
            db_rt = db_obj.get("realtime") or {}
        except Exception:  # noqa: BLE001
            pass

    sz_qty7: dict[str, float] = {}
    sz_price: dict[str, float] = {}
    if raw_items:
        for k in all_keys:
            try:
                days7 = ds.days_for(k, "sz_product")[-7:]
            except Exception:  # noqa: BLE001
                days7 = []
            for day in reversed(days7):
                payload = ds.load_day(k, day, "sz_product") or {}
                for row in payload.get("rows") or []:
                    sid = str(row.get("sku_id") or "").strip()
                    if not sid or sid == "合计":
                        continue
                    q = _db_num(row.get(SZ_QTY))
                    a = _db_num(row.get(SZ_AMT))
                    if q > 0:
                        sz_qty7[sid] = sz_qty7.get(sid, 0.0) + q
                        if sid not in sz_price and a > 0:
                            sz_price[sid] = round(a / q, 2)

    try:
        un_rows = (unionprice.load_day(today_iso) or {}).get("rows") or {}
    except Exception:  # noqa: BLE001
        un_rows = {}
    try:
        pr_rows = (itemprobe.load_day(today_iso) or {}).get("rows") or {}
    except Exception:  # noqa: BLE001
        pr_rows = {}

    rows_out: list[dict] = []
    for kind, day_num, sid, r in raw_items:
        acc = str(r.get("account") or "").strip()
        if acc_set and acc and acc not in acc_set:
            continue
        aid = str(r.get("activityId") or "").strip()
        info = items.get(aid) or {}
        uid = str(r.get("cpUnionId") or info.get("cpUnionId") or "").strip()
        if union_sel and uid != union_sel:
            continue
        uname = str(r.get("cpUnionName") or (unions.get(uid) or {}).get("name") or uid or "—").strip()
        aname = str(r.get("activityName") or info.get("title") or aid or "—").strip()
        acc_lab = str(r.get("accountLabel") or labels.get(acc, acc) or "").strip()
        full_name = str(sku_names.get(sid) or r.get("skuName") or sid).strip()

        if kw:
            hay = " ".join([sid, full_name, uname, aname, acc_lab])
            if not pop_orders.match_query(hay, kw):
                continue

        sd = _start_of(r)
        ed = _end_of(r)
        try:
            span_days = (dt.date.fromisoformat(ed) - dt.date.fromisoformat(sd)).days + 1 if (sd and ed and ed >= sd) else 0
        except ValueError:
            span_days = 0

        # 上期团长效果（按该 SKU 对应账号在上期生效区间内的看板日明细求和）
        ord_c = gmv_c = fee_c = 0.0
        sku_days = ((db_days.get(acc) or {}).get(sid) or {}).get("days") or {}
        for d_k, m in sku_days.items():
            if not isinstance(m, dict):
                continue
            if (not sd or d_k >= sd) and (not ed or d_k <= ed):
                ord_c += _db_num(m.get("orderCnt"))
                gmv_c += _db_num(m.get("orderGmv"))
                fee_c += _db_num(m.get("preCommAmount"))
        # 若活动覆盖今天，补上今日实时
        if kind == "soon" and sd <= today_iso <= ed and today_iso not in sku_days:
            rt_m = (db_rt.get(acc) or {}).get(sid) or {}
            if isinstance(rt_m, dict):
                ord_c += _db_num(rt_m.get("orderCnt"))
                gmv_c += _db_num(rt_m.get("orderGmv"))
                fee_c += _db_num(rt_m.get("preCommAmount"))
        roi = (gmv_c / fee_c) if fee_c > 0 else 0.0

        # 当前真实前台价（联盟券后 > 商品页实测 > 近 7 天商智均价）
        un_rec = un_rows.get(sid) or {}
        pr_rec = pr_rows.get(sid) or {}
        fp = _db_num(un_rec.get("finalPrice")) or _db_num(pr_rec.get("price")) or _db_num(sz_price.get(sid))
        front_price = round(fp, 2) if fp > 0 else None
        cpn = str(un_rec.get("couponLabel") or pr_rec.get("couponLabel") or "").strip()

        c_str = _fmt_plain_num(r.get("commission")) or "12"
        s_str = _fmt_plain_num(r.get("serviceFee")) or "3"
        rate_short = f"{c_str}+{s_str}"
        price_line = f"前台价{_fmt_plain_num(front_price)}" if front_price else "前台价—"
        copy_text = f"https://item.jd.com/{sid}.html\n{full_name}\n{price_line}\n拥服{rate_short}"

        rows_out.append({
            "kind": kind,           # "lapsed" | "soon"
            "dayNum": day_num,      # lapsed: 已断档天数 (>=1); soon: 距到期天数 (0~3)
            "skuId": sid,
            "name": full_name,
            "img": sku_imgs.get(sid) or "",
            "account": acc,
            "accountLabel": acc_lab,
            "cpUnionId": uid,
            "cpUnionName": uname,
            "activityId": aid,
            "activityName": aname,
            "startDate": sd,
            "endDate": ed,
            "spanDays": span_days,
            "commission": c_str,
            "serviceFee": s_str,
            "rateShort": rate_short,
            "orders": int(round(ord_c)),
            "gmv": round(gmv_c, 2),
            "fee": round(fee_c, 2),
            "roi": round(roi, 2),
            "frontPrice": front_price,
            "coupon": cpn,
            "szQty7": int(round(sz_qty7.get(sid, 0.0))),
            "copyText": copy_text,
        })

    # 默认排序：lapsed 按结束日从近到远（刚结束的在最上），同日按近 7 天商智销量降序；soon 按到期日从近到远
    rows_out.sort(key=lambda x: (
        0 if x["kind"] == "lapsed" else 1,
        x["dayNum"] if x["kind"] == "soon" else x["dayNum"],
        -x["szQty7"],
        -x["gmv"],
    ))

    cnt_d7 = sum(1 for x in rows_out if x["kind"] == "lapsed" and x["dayNum"] <= 7)
    cnt_d15 = sum(1 for x in rows_out if x["kind"] == "lapsed" and x["dayNum"] <= 15)
    cnt_d30 = sum(1 for x in rows_out if x["kind"] == "lapsed" and x["dayNum"] <= 30)
    cnt_soon = sum(1 for x in rows_out if x["kind"] == "soon")
    return {
        "rows": rows_out,
        "counts": {"d7": cnt_d7, "d15": cnt_d15, "d30": cnt_d30, "soon": cnt_soon},
    }


def _render_renewal_card(renew_data: dict, show_acc: bool = True) -> str:
    rows = (renew_data or {}).get("rows") or []
    cnts = (renew_data or {}).get("counts") or {"d7": 0, "d15": 0, "d30": 0, "soon": 0}

    trs = []
    for x in rows:
        sid = x["skuId"]
        kind = x["kind"]
        dn = x["dayNum"]
        if kind == "lapsed":
            gcls = "gap-hot" if dn <= 3 else ("gap-warn" if dn <= 7 else "gap-soft")
            gtxt = f"已断档 {dn} 天"
        else:
            gcls = "gap-hot" if dn == 0 else "gap-warn"
            gtxt = "今天到期" if dn == 0 else ("明天到期" if dn == 1 else f"{dn}天后到期")

        copy_btn = (
            f'<button type="button" class="act-copy" data-copy="{_e(x["copyText"])}" '
            'onclick="actCopyPitch(this,event)" '
            'title="复制商品链接 / 名称 / 前台价 / 原拥服，直接发团长续报">@</button>'
        )
        prod_html = f'<div class="prod-wcopy">{copy_btn}{_prod_cell(sid, x["name"], x["img"])}</div>'

        ed_md = x["endDate"][5:] if len(x["endDate"]) >= 10 else x["endDate"]
        sd_md = x["startDate"][5:] if len(x["startDate"]) >= 10 else x["startDate"]
        end_html = (
            f'<div class="renew-val">{_e(ed_md)}</div>'
            f'<div style="margin-top:2px"><span class="gap-pill {gcls}">{gtxt}</span></div>'
        )

        acc_badge = (f'<span class="renew-acc">{_e(x["accountLabel"])}</span>'
                     if (show_acc and x["accountLabel"]) else "")
        uid = x["cpUnionId"]
        aid = x["activityId"]
        un_btn = (f'<a class="cpbtn" onclick="actSeeCaptain(\'{_e(uid)}\')" '
                  f'title="筛选该团长全部报名">{_e(x["cpUnionName"])}</a>'
                  if uid else f'<span class="cpbtn">{_e(x["cpUnionName"])}</span>')
        act_btn = (f'<a class="actlnk" onclick="actOpenActivity(\'{_e(aid)}\',\'{_e(x["startDate"])}\',\'{_e(x["endDate"])}\')" '
                   f'title="查看原活动订单精确明细">{_e(x["activityName"])}</a>'
                   if aid else f'<span class="actlnk">{_e(x["activityName"])}</span>')
        leader_html = f'<div>{un_btn}{acc_badge}</div><div class="renew-sub" style="max-width:210px;overflow:hidden;text-overflow:ellipsis">{act_btn}</div>'

        span_txt = f"（{x['spanDays']}天）" if x["spanDays"] > 0 else ""
        period_str = f"{sd_md} ~ {ed_md}" if (sd_md and ed_md and sd_md != ed_md) else (ed_md or "—")
        rate_html = (
            f'<div class="renew-val">{_e(x["commission"])}% + {_e(x["serviceFee"])}%</div>'
            f'<div class="renew-sub">{_e(period_str)}{span_txt}</div>'
        )

        if x["orders"] > 0 or x["gmv"] > 0:
            roi_txt = f"ROI {x['roi']:.2f}" if x["roi"] > 0 else "ROI —"
            eff_html = (
                f'<div class="renew-val">{_an(x["orders"])} 单 · ¥{_amoney(x["gmv"])}</div>'
                f'<div class="renew-sub">{roi_txt} · 佣服 ¥{_amoney(x["fee"])}</div>'
            )
        else:
            eff_html = '<div class="renew-sub">上期 0 单</div>'

        fp_txt = f'¥{_amoney(x["frontPrice"])}' if x["frontPrice"] else "—"
        cpn_txt = f' <span class="tagb wait" style="padding:0 5px;font-size:10px">{_e(x["coupon"])}</span>' if x["coupon"] else ""
        sz_sub = (f'<div class="renew-sub">近7天商智 <b>{_an(x["szQty7"])}</b> 件</div>'
                  if x["szQty7"] > 0
                  else '<div style="margin-top:2px"><span class="sz-warn" title="近 7 天商智无成交，可能已停售或转链">近7天无商智</span></div>')
        price_html = f'<div class="renew-val">{fp_txt}{cpn_txt}</div>{sz_sub}'

        search_hay = " ".join([
            sid, x["name"], x["cpUnionName"], x["activityName"],
            x["accountLabel"], x["endDate"], x["rateShort"],
        ])
        trs.append(
            f'<tr data-renew-row="1" data-kind="{kind}" data-gap="{dn}" '
            f'data-s-end="{_e(x["endDate"])}" data-s-gmv="{x["gmv"]}" data-s-sz7="{x["szQty7"]}" '
            f'data-search="{_e(search_hay)}">'
            f'<td class="l">{prod_html}</td>'
            f'<td class="l">{end_html}</td>'
            f'<td class="l">{leader_html}</td>'
            f'<td class="n">{rate_html}</td>'
            f'<td class="n">{eff_html}</td>'
            f'<td class="n">{price_html}</td>'
            '</tr>'
        )

    tabs_html = (
        '<div class="diag-subtabs" id="renewModeTabs">'
        f'<button type="button" data-rmode="d7" onclick="actRenewMode(\'d7\')">已结束 · 近7天 ({cnts["d7"]})</button>'
        f'<button type="button" data-rmode="d15" onclick="actRenewMode(\'d15\')">已结束 · 近15天 ({cnts["d15"]})</button>'
        f'<button type="button" class="on" data-rmode="d30" onclick="actRenewMode(\'d30\')">已结束 · 近30天 ({cnts["d30"]})</button>'
        f'<button type="button" data-rmode="soon" onclick="actRenewMode(\'soon\')">今日 / 3天内到期 ({cnts["soon"]})</button>'
        '</div>'
    )

    return (
        '<div class="act-card">'
        '<div class="act-card-h">'
        f'<h3>近期已结束 · 待续报活动 <span class="cntb" id="renewCount">{cnts["d30"]}</span>'
        '<span class="meta">已全局排除仍在进行中或已切给其他团长的 SKU · 点左侧 @ 一键复制发团长续上</span></h3>'
        '</div>'
        '<div class="renew-bar">'
        f'{tabs_html}'
        '<input id="renewQ" class="act-inp" style="min-width:220px" placeholder="搜商品 / SKU / 原团长 / 活动…" '
        'title="多词筛选：「；」任一命中，「：」同时命中" oninput="actFilterRenew()">'
        '</div>'
        '<div class="act-tblwrap tall"><table><thead><tr>'
        '<th class="l">商品</th>'
        '<th class="l sortth sort-on" data-sort="end" onclick="actSortRenew(this)" title="按结束/到期日期排序">结束日 / 断档 <span class="sarr">↓</span></th>'
        '<th class="l">原团长 / 原活动</th>'
        '<th class="n">原佣服 / 上期生效</th>'
        '<th class="n sortth" data-sort="gmv" onclick="actSortRenew(this)" title="按上期团长 GMV 排序">上期团长效果 <span class="sarr">↕</span></th>'
        '<th class="n sortth" data-sort="sz7" onclick="actSortRenew(this)" title="按近 7 天商智成交件数排序">前台价 / 近7天销量 <span class="sarr">↕</span></th>'
        '</tr></thead><tbody id="renewBody" data-sort-key="end" data-sort-dir="desc">'
        f'{"".join(trs)}'
        '<tr id="renewNoMatch" style="display:none"><td colspan="6" style="text-align:center;color:var(--muted);padding:26px">'
        '<span id="renewNoMatchTxt">暂无待续报活动</span></td></tr>'
        '</tbody></table></div></div>'
    )


def _render_calendar_tab(filtered: list, hm_counts: dict, hm_mode: str,
                         day_sel: str, cal_groups: list, today_iso: str,
                         renew_data: dict | None = None, show_acc: bool = True) -> str:
    monday = _today() - dt.timedelta(days=_today().weekday())
    weeks = [monday - dt.timedelta(days=7), monday, monday + dt.timedelta(days=7)]
    wk_labels = ["上周", "本周", "下周"]
    wd_names = ["一", "二", "三", "四", "五", "六", "日"]

    max_c = max([hm_counts.get((ws + dt.timedelta(days=i)).isoformat(), 0)
                 for ws in weeks for i in range(7)] or [0]) or 1
    hm_head = '<div class="hmhd"></div>' + "".join(f'<div class="hmhd">周{w}</div>' for w in wd_names)
    hm_cells = ""
    for lab, ws in zip(wk_labels, weeks):
        hm_cells += f'<div class="hmwk">{lab}<span>{ws.month:02d}/{ws.day:02d}</span></div>'
        for i in range(7):
            d = ws + dt.timedelta(days=i)
            ds_iso = d.isoformat()
            c = hm_counts.get(ds_iso, 0)
            lv = 0 if not c else max(1, min(4, int(round(c / max_c * 4)) or 1))
            cls = f"lv{lv}"
            if ds_iso == today_iso:
                cls += " today"
            if ds_iso == day_sel:
                cls += " sel"
            if ds_iso > today_iso:
                cls += " future"
            tip = f"{ds_iso} · {c} 条报名" + ("（预报名）" if ds_iso > today_iso else "")
            hm_cells += (f'<button type="button" class="hmcell {cls}" title="{_e(tip)}" '
                         f'onclick="actCalDay(\'{ds_iso}\')">{d.day}</button>')

    days_all = [weeks[0] + dt.timedelta(days=i) for i in range(21)]
    bars = []
    for d in days_all:
        ds_iso = d.isoformat()
        c = hm_counts.get(ds_iso, 0)
        lv = 0 if not c else max(1, min(4, int(round(c / max_c * 4)) or 1))
        cls = f"lv{lv}" if c else "lv0"
        if ds_iso == today_iso:
            cls += " today"
        hpx = max(3, round(c / max_c * 76)) if c else 3
        bars.append(
            f'<div class="hmbar" title="{ds_iso} · {c} 条" onclick="actCalDay(\'{ds_iso}\')" style="cursor:pointer">'
            f'<b class="hmv">{c if c else ""}</b>'
            f'<i class="{cls}" style="height:{hpx}px"></i>'
            f'<b>{d.day}</b></div>')

    week_cnt = sum(hm_counts.get((monday + dt.timedelta(days=i)).isoformat(), 0) for i in range(7))
    future_cnt = (sum(1 for r, _n in filtered if str(r.get("startDate") or "") > today_iso)
                  if hm_mode == "start" else 0)
    mode_btns = (
        '<div class="diag-subtabs">'
        f'<button type="button" class="{"on" if hm_mode == "start" else ""}" '
        'onclick="actCalMode(\'start\')">按活动开始日（含预报名）</button>'
        f'<button type="button" class="{"on" if hm_mode == "signup" else ""}" '
        'onclick="actCalMode(\'signup\')">按报名操作时间</button>'
        '</div>')

    future_note = f' <span class="meta">含未来预报名 {future_cnt} 条</span>' if future_cnt else ""
    cal_card = (
        '<div class="act-card">'
        '<div class="act-card-h">'
        f'<h3>近 21 天报名排期 <span class="cntb">本周 {week_cnt} 条</span>{future_note}</h3>'
        f'{mode_btns}</div>'
        '<div class="cal-grid">'
        f'<div><div class="hm">{hm_head}{hm_cells}</div>'
        '<div style="display:flex;align-items:center;justify-content:space-between;margin-top:10px;gap:10px">'
        '<span class="meta">点击格子筛当天活动；虚线 = 未来预报名</span>'
        '<span class="hmleg">少 <i class="lv0"></i><i class="lv1"></i><i class="lv2"></i>'
        '<i class="lv3"></i><i class="lv4"></i> 多</span></div></div>'
        f'<div><div class="meta" style="margin-bottom:4px">每日报名分布（点击柱条同样可筛选）</div>'
        f'<div class="hmchart">{"".join(bars)}</div></div>'
        '</div></div>')

    day_list = ""
    if day_sel:
        day_list = (
            '<div class="act-card">'
            '<div class="act-card-h">'
            f'<h3>{_e(day_sel)} 报名活动 <span class="cntb">{len(cal_groups)}</span></h3>'
            '<button class="btn ghost mini" type="button" onclick="actCalDay(\'\')">清除日期筛选</button>'
            '</div>'
            '<div class="act-tblwrap"><table><thead><tr>'
            '<th class="l">团长</th><th class="l">活动</th><th class="l">账号</th>'
            '<th class="n">报名商品</th><th class="n">生效时间</th>'
            '<th class="n">佣金 / 服务费</th><th class="n">最近报名</th><th class="n">状态</th>'
            f'</tr></thead><tbody>{_render_signup_rows(cal_groups, "")}</tbody></table></div></div>')
    renew_card = _render_renewal_card(renew_data or {}, show_acc=show_acc)
    return cal_card + day_list + renew_card


def render_view_json(params: dict) -> dict:
    """AJAX 局部刷新接口返回的数据包。"""
    data = _compute(params)
    return {
        "ok": True,
        "html": data["html"],
        "ctx": data["ctx"],
        "counts": data["counts"],
        "rtLabel": data["rt_label"],
    }


def render_page(params: dict, dash_css: str) -> str:
    data = _compute(params)
    run_state = activity.runtime_status()
    last_run = str((data["last_state"] or {}).get("lastRun") or "")
    last_short = last_run[5:16].replace("T", " ") if len(last_run) >= 16 else (last_run or "尚未同步")

    acc_opts = '<option value="">全部账号</option>' + "".join(
        f'<option value="{_e(k)}"{" selected" if k == data["sel"] else ""}>{_e(data["labels"][k])}</option>'
        for k in data["keys"])
    union_opts = '<option value="">全部团长</option>' + "".join(
        f'<option value="{_e(uid)}"{" selected" if uid == data["union_sel"] else ""}>{_e(nm)}</option>'
        for uid, nm in sorted(data["union_opts"].items(), key=lambda kv: kv[1]))

    tab = data["tab"]
    dp = data["days_param"]
    chips_html = ""
    for d, lab, cls in (
        ("today", '<i class="rtdot"></i>今日实时', "rt"),
        ("1", "昨天", ""),
        ("7", "近 7 天", ""),
        ("15", "近 15 天", ""),
        ("30", "近 30 天", ""),
    ):
        on = " on" if str(dp) == d else ""
        chips_html += (f'<button type="button" class="act-chip {cls}{on}" data-days="{d}" '
                       f'onclick="actRange(\'{d}\')">{lab}</button>')

    ctx_json = json.dumps(data["ctx"], ensure_ascii=False).replace("</", "<\\/")
    rt_min = max(settings.ACTIVITY_RT_INTERVAL // 60, 1)
    prog_cls = " show" if run_state.get("active") else ""
    prog_txt = f"抓取中：{run_state.get('progress') or '执行中…'}" if run_state.get("active") else ""
    cfg_enabled = len(activity.get_scrape_account_keys())
    cfg_total = len(data["keys"])

    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>团长招商活动 · 京东广告运营</title>
<style>{dash_css}</style><style>{report2.UI_CSS}</style><style>{ACTIVITY_CSS}</style>
</head><body>
{report2.navtop("/activity")}
<div class="act-wrap">

  <div class="act-head">
    <div class="act-head-l">
      <h1>团长招商活动</h1>
      <div class="act-meta" id="headRtMeta">{data["rt_label"]}</div>
      <div class="act-meta">· 上次同步 {_e(last_short)}</div>
    </div>
    <div class="act-head-r">
      <button class="btn" id="actRtBtn" type="button" onclick="actRun('realtime')">刷新今日实时</button>
      <button class="btn sec" id="actRunBtn" type="button" onclick="actRun('incremental')">增量同步</button>
      <button class="btn ghost mini" id="actCfgBtn" type="button" onclick="actOpenCfg()" title="配置参与团长活动抓取的账号">抓取账号 {cfg_enabled}/{cfg_total}</button>
      <details class="act-more" id="actMoreMenu">
        <summary>更多 ▾</summary>
        <div class="act-more-menu">
          <button type="button" onclick="actOpenCfg()">配置抓取账号 <span>⚙</span></button>
          <a href="/profit?account={_e(data['sel'] or 'all')}&start={_e(data['start'])}&end={_e(data['end'])}">月度利润（复用 CPS）<span>→</span></a>
          <a href="https://jzt.jd.com/jtk/#/activity-cp" target="_blank">京东团长招商页 <span>↗</span></a>
          <div class="sep"></div>
          <button type="button" class="danger" onclick="actRun('full')">强制回刷 15 天</button>
        </div>
      </details>
    </div>
  </div>

  <div class="act-sticky">
    <div class="act-bar">
      <div class="act-bar-l">
        <div class="act-seg">
          <button type="button" data-tab="diag" class="{'on' if tab == 'diag' else ''}" onclick="actTab('diag')">团长诊断</button>
          <button type="button" data-tab="regular" class="{'on' if tab == 'regular' else ''}" onclick="actTab('regular')">常规推广</button>
          <button type="button" data-tab="signups" class="{'on' if tab == 'signups' else ''}" onclick="actTab('signups')">报名活动 <span class="cnt" id="tabCntAct">{data['counts']['activities']}</span></button>
          <button type="button" data-tab="calendar" class="{'on' if tab == 'calendar' else ''}" onclick="actTab('calendar')">报名日历 <span class="cnt" id="tabCntCal">{data['counts']['calendar']}</span></button>
        </div>
        <div class="act-chips">{chips_html}</div>
        <div class="act-daterange">
          <input id="barStart" type="date" class="act-date" value="{_e(data['start'])}" onchange="actRangeCustom()">
          <span class="sep">~</span>
          <input id="barEnd" type="date" class="act-date" value="{_e(data['end'])}" onchange="actRangeCustom()">
        </div>
      </div>
      <div class="act-bar-r">
        <select id="barAccount" class="act-sel" onchange="actFilterChange()" title="切换账号">{acc_opts}</select>
        <select id="barUnion" class="act-sel" onchange="actFilterChange()" title="筛选团长">{union_opts}</select>
      </div>
    </div>
  </div>

  <div class="act-progress{prog_cls}" id="actProgress">
    <div style="display:flex;align-items:center;gap:8px">
      <span class="spin"></span>
      <span id="actProgressTxt">{_e(prog_txt)}</span>
    </div>
  </div>

  <div id="actBody">{data["html"]}</div>

  <details class="act-foot-note">
    <summary>数据口径与智能缓存说明</summary>
    <p><b>团长诊断（含今日实时）</b>：同源京东联盟「团长招商活动 → 团长诊断」，支持今日实时与历史按天累加；单日视图展示京东原生环比、团长等级、官方标签与调动推客数。</p>
    <p><b>商品效果（SKU 级）</b>：不再使用京东团长诊断按 SPU 汇总的 skuAnalysis，改为读取「京东数据看板 → 计划数据 → 团长招商计划（planType=7）」的 SKU 级明细（targetCompare 按天缓存，今日实时取 qualityGoodsTop）；不再把同 SPU 下的多个报名 SKU 合并成一行，点击量/下单订单量/下单订单金额/预估费用/ROI 均按实际 SKU 展示，完成数据（完成单量/完成金额/付款佣金）显示在对应单元格下方。生效团长/活动按天裁定：只展示所选日期落在报名生效区间内的记录；同一天同一 SKU 被多个团长活动覆盖时，取「商品佣金 + 团长服务费」最高的一条（费率相同取报名操作时间最新），生效时间按所选区间内实际生效的日期段展示。看板日明细未同步时自动回退到本地订单明细（按活动 × SKU，与看板「下单」口径一致，点击量/完成数据为空）；看板 targetCompare 的 D-1 数据次日约 09:40 才结算，凌晨同步到的全 0 行不会被当成真实 0，而是自动按本地订单明细兜底。</p>
    <p><b>活动精确明细</b>：在「报名活动」Tab 点击任意活动行，按订单明细归集有效订单（计佣成交额 <code>cosPrice</code>，与 CPS 数据看板同口径）；同一 SKU 同日被同一团长重新报名时，京东会把订单 <code>cpActId</code> 仍挂在旧活动上，这里按「生效报名取佣金+服务费最高、费率相同取最新报名」改归到胜出的同团长活动，与「商品效果」的生效活动保持一致。</p>
    <p><b>常规推广（全店推广 / 单品计划）</b>：数据看板「基础数据」= 全店推广(planType=1) + 团长招商计划(planType=7) + 单品计划(planType=12)。「常规推广」Tab 单独缓存并展示非团长的常规低佣金渠道（全店推广约 3%+、单品计划约 3% 左右，按 SKU 日明细缓存在 <code>db_regular.json</code>），仅用于记录与筛选查看，不并入团长招商活动口径，也不参与团长 ROI / 优化规则。</p>
    <p><b>并发加速与抓取账号配置</b>：「刷新今日实时」按配置的抓取账号并发执行、直达团长页且 3 个接口同时请求（2 个账号仅约 3~5 秒）。白天自动轮询默认关闭，推荐手动按需点击刷新，降低额外访问频次（如需定时自动刷新，可在「抓取账号」弹窗中开启，默认每 {rt_min} 分钟一次）。</p>
  </details>

</div>

<div class="modal" id="actCfgModal" onclick="if(event.target===this)actCloseCfg()">
  <div class="modal-card" style="max-width:520px">
    <div class="modal-head">
      <h2>配置团长活动抓取账号</h2>
      <button class="btn ghost mini" type="button" onclick="actCloseCfg()">关闭</button>
    </div>
    <div class="modal-body">
      <div class="hint" style="margin-top:0">勾选需要参与团长活动抓取的账号（同时作用于「刷新今日实时」「增量同步」与定时任务）。取消不跑团长活动的账号可显著提速。</div>
      <div id="actCfgList" class="cfg-list"></div>
      <label class="cfg-item" style="margin-bottom:12px;background:var(--soft)">
        <div class="cfg-item-l">
          <input type="checkbox" id="actCfgAutoRt">
          <div>
            <div class="cfg-item-nm" style="font-size:12.5px">白天自动刷新今日实时（每 {rt_min} 分钟）</div>
            <div class="cfg-item-sub">默认关闭，推荐看数时手动点「刷新今日实时」（约 3~5 秒）</div>
          </div>
        </div>
      </label>
      <div class="cfg-foot">
        <div style="display:flex;gap:6px">
          <button class="btn ghost mini" type="button" onclick="actCfgSelectActive()">只选有出单账号</button>
          <button class="btn ghost mini" type="button" onclick="actCfgSelectAll()">全选</button>
        </div>
        <button class="btn" id="actCfgSaveBtn" type="button" onclick="actSaveCfg()">保存配置</button>
      </div>
    </div>
  </div>
</div>

<script>
window.ACT_RUNNING = {'true' if run_state.get('active') else 'false'};
window.ACT_RUN_MODE = {json.dumps(run_state.get('mode') or 'incremental')};
window.ACT_CTX = {ctx_json};
</script>
<script>{ACT_JS}</script>
</body></html>"""
