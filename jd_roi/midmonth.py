# -*- coding: utf-8 -*-
"""月中利润复盘：本月 1 号 ~ 昨天，各账号月度利润 + 毛保/保本诊断。

为什么月中跑一次：下半月的预算与出价调整要依赖上半月的真实毛利和费比，
等到月底才知道哪条线在亏就来不及了。

口径与「月度利润」页一致：
    成交件数 / 成交额 = 商智商品明细；毛利 = 到手结算价 − 货款 − 运费 − 包材 − 人工；
    净利 = 毛利 − CPS 花费 − 京准通花费（未扣广告的是毛利，扣完才是净利）。
毛保口径与「毛保诊断」页一致：只有配置了毛保线的账号（雨润禾）才判定补差。

快照落 data/reports/midmonth_<end>.json + .html，/midmonth 直接读最新一份。
"""
from __future__ import annotations

import calendar
import datetime as dt
import html
import json
from pathlib import Path

from . import maobao, report2, settings


def _e(v) -> str:
    return html.escape(str("" if v is None else v), quote=True)


def _money(v, dash: str = "—") -> str:
    try:
        return f"{float(v):,.2f}"
    except (TypeError, ValueError):
        return dash


def _pct(v, dash: str = "—") -> str:
    try:
        return f"{float(v):.2f}%"
    except (TypeError, ValueError):
        return dash


def _ratio(v, dash: str = "—") -> str:
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return dash


def month_range(now: dt.datetime | None = None) -> tuple[str, str]:
    """本月 1 号 ~ 昨天（商智只到昨天；1 号当天则退化为 1 号当天）。"""
    now = now or settings.now()
    start = now.date().replace(day=1)
    end = now.date() - dt.timedelta(days=1)
    if end < start:
        end = start
    return start.isoformat(), end.isoformat()


def _stats(rows: list[dict]) -> dict:
    def s(k: str) -> float:
        return round(sum(float(r.get(k) or 0) for r in rows), 2)

    sz = s("szAmt")
    arrival = s("arrival")
    gross = s("gross")
    cps = s("cpsCost")
    jzt = s("jztCost")
    spend = round(cps + jzt, 2)
    net = s("net")
    qty = int(sum(int(r.get("qty") or 0) for r in rows))
    return {
        "skuCount": len(rows), "qty": qty, "szAmt": sz,
        "arrival": arrival, "gross": gross, "cpsCost": cps, "jztCost": jzt,
        "spend": spend, "net": net,
        "grossRate": round(gross / arrival * 100, 2) if arrival else None,
        "netRate": round(net / arrival * 100, 2) if arrival else None,
        "feeRate": round(spend / sz * 100, 2) if sz else None,
        "roi": round(sz / spend, 2) if spend else None,
        "breakevenRoi": round(sz / gross, 2) if gross > 0 else None,
    }


def _is_synthetic(row: dict) -> bool:
    """对账用的合成行（负数 SKU、快车-已删/其他类型计划、全店商品推广）不当作 SKU。"""
    sid = str(row.get("skuId") or "")
    name = str(row.get("itemName") or "")
    if not sid.isdigit() or sid.startswith("-"):
        return True
    return name.startswith(("快车-", "全站营销-", "全店商品推广", "快车-其他类型计划"))


def _sku_rows(block: dict) -> list[dict]:
    out = []
    for r in (block or {}).get("rows") or []:
        if _is_synthetic(r):
            continue
        cps = float(r.get("cpsCost") or 0)
        jzt = float(r.get("jztCost") or 0)
        spend = round(cps + jzt, 2)
        sz = float(r.get("szAmt") or 0)
        gross = float(r.get("gross") or 0)
        net = float(r.get("net") or 0)
        qty = int(r.get("qty") or 0)
        if spend <= 0 and net >= 0:
            continue
        roi = round(sz / spend, 2) if spend else None
        breakeven = round(sz / gross, 2) if gross > 0 else None
        reason = ""
        if spend > 0 and qty <= 0 and sz <= 0:
            reason = "纯花费无成交"
        elif net < 0:
            reason = "净利为负"
        elif breakeven and roi and roi < breakeven:
            reason = "实际 ROI 低于保本线"
        out.append({
            "skuId": r.get("skuId"), "itemName": r.get("itemName") or "",
            "qty": qty, "szAmt": round(sz, 2), "gross": round(gross, 2),
            "spend": spend, "net": round(net, 2),
            "roi": roi, "breakevenRoi": breakeven, "reason": reason,
        })
    return out


def build(payload: dict, diag: dict[str, dict] | None = None) -> dict:
    """把月度利润 payload 转成月中复盘快照（分账号 + 全部账号 + SKU 问题清单）。"""
    start, end = payload.get("start") or "", payload.get("end") or ""
    by = payload.get("byAccount") or {}
    diag = diag or {}
    keys = [k for k in (payload.get("accounts") or []) if k != "all"] or \
           [k for k in by.keys() if k != "all"]
    accounts = []
    for k in keys:
        block = by.get(k) or {}
        rows = block.get("rows") or []
        st = _stats(rows)
        st.update({"key": k, "label": block.get("label") or k, "hasSpend": st["spend"] > 0})
        d = diag.get(k)
        if d:
            groups = d.get("groups") or []
            items = [x for g in groups for x in (g.get("items") or [])]
            items.sort(key=lambda x: -float(x.get("shortfall") or 0))
            st["maobao"] = {
                "rules": d.get("rules") or {},
                "total": d.get("total") or {},
                "groups": [
                    {kk: g.get(kk) for kk in ("temp", "label", "qty", "revenue", "cost",
                                              "profit", "margin", "threshold", "triggered",
                                              "shortfall")}
                    for g in groups],
                "items": items[:30],
            }
        accounts.append(st)
    all_block = by.get("all") or {}
    total = _stats(all_block.get("rows") or [])
    total.update({"key": "all", "label": "全部账号"})

    flags, winners = [], []
    for k in keys:
        block = by.get(k) or {}
        label = block.get("label") or k
        for r in _sku_rows(block):
            r["account"] = k
            r["label"] = label
            if r["reason"]:
                flags.append(r)
            elif r["net"] > 0:
                winners.append(r)
    flags.sort(key=lambda x: (x["net"], -x["spend"]))
    winners.sort(key=lambda x: -x["net"])

    try:
        d1 = dt.date.fromisoformat(start)
        d2 = dt.date.fromisoformat(end)
        days = (d2 - d1).days + 1
        month_days = calendar.monthrange(d2.year, d2.month)[1]
        pct = round(d2.day / month_days * 100, 1)
    except Exception:  # noqa: BLE001
        days, month_days, pct = 0, 0, None

    # 断点续抓会把「尾段」的提示也带进来（例如尾段 4 天的账号花费），
    # 与整段口径容易混淆；成本口径已按整段重算的旧提示也要去掉。
    notes: list[str] = []
    cost_ok = (payload.get("costRange") or []) == [start, end]
    for n in payload.get("notes") or []:
        if n in notes:
            continue
        if cost_ok and ("成本表本地还没拉过" in n or "整表重算" in n
                        or "ERP 成本表用的是" in n):
            continue
        if "该数应等于各账号" in n:
            continue
        notes.append(n)

    snap = {
        "start": start, "end": end, "days": days,
        "monthDays": month_days, "monthProgress": pct,
        "generatedAt": settings.now_str("%Y-%m-%d %H:%M"),
        "accounts": accounts, "total": total,
        "flags": flags[:40], "flagTotal": len(flags),
        "winners": winners[:15],
        "diag": diag,
        "notes": notes[:12],
        "costSource": payload.get("costSource") or {},
        "costRange": payload.get("costRange") or [],
        "finishedAt": payload.get("finishedAt") or payload.get("savedAt") or "",
    }
    snap["advice"] = _advice(snap)
    return snap


def _advice(snap: dict) -> list[str]:
    out: list[str] = []
    t = snap.get("total") or {}
    if t.get("net") is not None and t["net"] < 0:
        out.append(f"全账号广告商品合计净利为负（{_money(t['net'])} 元），"
                   f"费比 {_pct(t.get('feeRate'))} 已高于毛利率 {_pct(t.get('grossRate'))}，"
                   f"下半月应先压花费再谈放量。")
    for a in snap.get("accounts") or []:
        if not a.get("hasSpend"):
            out.append(f"{a['label']}：本月至今没有抓到广告花费（可能未投放，也可能抓取失败），"
                       f"利润表按商智全部成交商品列出，净利 {_money(a.get('net'))} 元按毛利计，需人工核对花费是否真的为 0。")
            continue
        if (a.get("net") or 0) < 0:
            out.append(f"{a['label']}：净利 {_money(a.get('net'))} 元为负，"
                       f"费比 {_pct(a.get('feeRate'))} / 毛利率 {_pct(a.get('grossRate'))}，"
                       f"建议先砍花费最大的亏损 SKU，再按保本 ROI {_ratio(a.get('breakevenRoi'))} 收紧目标。")
        elif a.get("feeRate") and a.get("grossRate") and a["feeRate"] > a["grossRate"] * 0.8:
            out.append(f"{a['label']}：费比 {_pct(a.get('feeRate'))} 已吃掉八成以上毛利，"
                       f"净利率只剩 {_pct(a.get('netRate'))}，下半月优先控预算而不是加量。")
        elif (a.get("netRate") or 0) >= 15 and (a.get("roi") or 0) > (a.get("breakevenRoi") or 0) * 1.2:
            out.append(f"{a['label']}：净利率 {_pct(a.get('netRate'))}、ROI {_ratio(a.get('roi'))} "
                       f"高于保本 {_ratio(a.get('breakevenRoi'))}，是最值得加预算的账号。")

    losers = [f for f in snap.get("flags") or [] if f["reason"] == "净利为负"][:5]
    for f in losers:
        out.append(f"亏损 SKU：{f['label']} · {f['itemName'][:22] or f['skuId']} 净利 "
                   f"{_money(f['net'])} 元（花费 {_money(f['spend'])}，成交 {_money(f['szAmt'])}，"
                   f"实际 ROI {_ratio(f['roi'])} / 保本 {_ratio(f['breakevenRoi'])}）。")
    dead = [f for f in snap.get("flags") or [] if f["reason"] == "纯花费无成交"][:5]
    for f in dead:
        out.append(f"纯花费无成交：{f['label']} · {f['itemName'][:22] or f['skuId']} "
                   f"已花 {_money(f['spend'])} 元 0 成交，建议暂停或加否定词。")

    for k, d in (snap.get("diag") or {}).items():
        label = next((a["label"] for a in snap.get("accounts") or [] if a["key"] == k), k)
        for g in d.get("groups") or []:
            if g.get("triggered"):
                out.append(f"毛保预警：{label} {g.get('label')}毛利率 {_pct((g.get('margin') or 0) * 100)} "
                           f"低于 {_pct((g.get('threshold') or 0) * 100)}，"
                           f"预估需补 {_money(g.get('shortfall'))} 元。")
        items = [x for g in d.get("groups") or [] for x in (g.get("items") or [])
                 if float(x.get("shortfall") or 0) > 0]
        items.sort(key=lambda x: -float(x.get("shortfall") or 0))
        for x in items[:2]:
            out.append(f"毛保补差集中在：{label} · {(x.get('itemName') or x.get('skuId'))[:22]} "
                       f"需补 {_money(x.get('shortfall'))} 元（京东口径毛利率 "
                       f"{_pct((x.get('margin') or 0) * 100)}），这款广告 ROI 再好也补不回毛保，"
                       f"要谈供货价/扣点或做组合装提客单。")
    win = [w for w in (snap.get("winners") or [])
           if w.get("roi") and w.get("breakevenRoi") and w["roi"] > w["breakevenRoi"] * 1.3][:3]
    for w in win:
        out.append(f"可放量：{w['label']} · {w['itemName'][:22] or w['skuId']} 净利 "
                   f"{_money(w['net'])} 元，ROI {_ratio(w['roi'])} 明显高于保本 "
                   f"{_ratio(w['breakevenRoi'])}。")
    if not out:
        out.append("本月至今各账号广告商品均为正净利且费比低于毛利率，可按现有节奏继续投放。")
    return out


def _paths(end: str) -> tuple[Path, Path]:
    base = Path(settings.DATA_DIR) / "reports"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"midmonth_{end}.json", base / f"midmonth_{end}.html"


def save(snap: dict) -> tuple[Path, Path]:
    jp, hp = _paths(snap.get("end") or "unknown")
    jp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    hp.write_text(render(snap, nav=True), encoding="utf-8")
    return jp, hp


def latest() -> dict | None:
    base = Path(settings.DATA_DIR) / "reports"
    files = sorted(base.glob("midmonth_2*-*-*.json"))
    for fp in reversed(files):
        try:
            return json.loads(fp.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
    return None


def _account_table(snap: dict) -> str:
    rows = []
    for a in snap.get("accounts") or []:
        mb = "—"
        d = (snap.get("diag") or {}).get(a["key"])
        if d:
            hit = [g for g in d.get("groups") or [] if g.get("triggered")]
            if hit:
                mb = '<span class="mm-bad">预警</span> ' + "、".join(
                    f"{g.get('label')} 需补 {_money(g.get('shortfall'))}" for g in hit)
            else:
                mb = '<span class="mm-good">未触发</span>'
        elif maobao.rules_for(a["key"], a.get("label")):
            mb = '<span class="mm-mute">待重算</span>'
        elif not a.get("hasSpend"):
            mb = "无广告花费（待核对）"
        else:
            mb = '<span class="mm-mute">未配置毛保线</span>'
        rows.append(
            "<tr>"
            f'<td><b>{_e(a.get("label"))}</b></td>'
            f'<td class="n">{a.get("qty", 0):,}</td>'
            f'<td class="n">{_money(a.get("szAmt"))}</td>'
            f'<td class="n">{_money(a.get("gross"))}</td>'
            f'<td class="n">{_pct(a.get("grossRate"))}</td>'
            f'<td class="n">{_money(a.get("spend"))}</td>'
            f'<td class="n{" mm-neg" if (a.get("net") or 0) < 0 else ""}">{_money(a.get("net"))}</td>'
            f'<td class="n">{_pct(a.get("netRate"))}</td>'
            f'<td class="n">{_pct(a.get("feeRate"))}</td>'
            f'<td class="n">{_ratio(a.get("roi"))}</td>'
            f'<td class="n">{_ratio(a.get("breakevenRoi"))}</td>'
            f'<td class="mm-mb">{mb}</td>'
            "</tr>")
    t = snap.get("total") or {}
    rows.append(
        '<tr class="mm-total">'
        '<td><b>全部账号（去重）</b></td>'
        f'<td class="n">{t.get("qty", 0):,}</td>'
        f'<td class="n">{_money(t.get("szAmt"))}</td>'
        f'<td class="n">{_money(t.get("gross"))}</td>'
        f'<td class="n">{_pct(t.get("grossRate"))}</td>'
        f'<td class="n">{_money(t.get("spend"))}</td>'
        f'<td class="n{" mm-neg" if (t.get("net") or 0) < 0 else ""}">{_money(t.get("net"))}</td>'
        f'<td class="n">{_pct(t.get("netRate"))}</td>'
        f'<td class="n">{_pct(t.get("feeRate"))}</td>'
        f'<td class="n">{_ratio(t.get("roi"))}</td>'
        f'<td class="n">{_ratio(t.get("breakevenRoi"))}</td>'
        '<td class="mm-mute">—</td></tr>')
    return (
        '<div class="tblwrap">'
        '<table class="mm-table"><thead><tr>'
        '<th>账号</th><th>成交件数</th><th>商智成交额</th><th>毛利</th><th>毛利率</th>'
        '<th>广告花费</th><th>净利</th><th>净利率</th><th>费比</th>'
        '<th>实际 ROI</th><th>保本 ROI</th><th>毛保</th>'
        '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>")


def _flags_table(snap: dict) -> str:
    flags = snap.get("flags") or []
    if not flags:
        return '<p class="hint">本月至今没有净利为负或纯花费无成交的 SKU。</p>'
    rows = []
    for f in flags[:30]:
        rows.append(
            "<tr>"
            f'<td>{_e(f.get("label"))}</td>'
            f'<td class="mm-sku">{_e(f.get("skuId"))}</td>'
            f'<td class="mm-name">{_e((f.get("itemName") or "")[:40])}</td>'
            f'<td class="n">{f.get("qty", 0):,}</td>'
            f'<td class="n">{_money(f.get("szAmt"))}</td>'
            f'<td class="n">{_money(f.get("spend"))}</td>'
            f'<td class="n{" mm-neg" if (f.get("net") or 0) < 0 else ""}">{_money(f.get("net"))}</td>'
            f'<td class="n">{_ratio(f.get("roi"))}</td>'
            f'<td class="n">{_ratio(f.get("breakevenRoi"))}</td>'
            f'<td><span class="mm-bad">{_e(f.get("reason"))}</span></td>'
            "</tr>")
    more = (f'<p class="hint">仅显示最差的 30 个，共 {snap.get("flagTotal")} 个。</p>'
            if (snap.get("flagTotal") or 0) > 30 else "")
    return (
        '<div class="tblwrap short">'
        '<table class="mm-table"><thead><tr>'
        '<th>账号</th><th>SKU</th><th>商品</th><th>件数</th><th>成交额</th>'
        '<th>花费</th><th>净利</th><th>实际 ROI</th><th>保本 ROI</th><th>判定</th>'
        '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>" + more)


def _winners_table(snap: dict) -> str:
    win = snap.get("winners") or []
    if not win:
        return '<p class="hint">没有可加量的候选 SKU。</p>'
    rows = []
    for w in win[:12]:
        rows.append(
            "<tr>"
            f'<td>{_e(w.get("label"))}</td>'
            f'<td class="mm-sku">{_e(w.get("skuId"))}</td>'
            f'<td class="mm-name">{_e((w.get("itemName") or "")[:40])}</td>'
            f'<td class="n">{w.get("qty", 0):,}</td>'
            f'<td class="n">{_money(w.get("szAmt"))}</td>'
            f'<td class="n">{_money(w.get("spend"))}</td>'
            f'<td class="n mm-good">{_money(w.get("net"))}</td>'
            f'<td class="n">{_ratio(w.get("roi"))}</td>'
            f'<td class="n">{_ratio(w.get("breakevenRoi"))}</td>'
            "</tr>")
    return (
        '<div class="tblwrap short">'
        '<table class="mm-table"><thead><tr>'
        '<th>账号</th><th>SKU</th><th>商品</th><th>件数</th><th>成交额</th>'
        '<th>花费</th><th>净利</th><th>实际 ROI</th><th>保本 ROI</th>'
        '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>")


def _maobao_block(snap: dict) -> str:
    diags = snap.get("diag") or {}
    if not diags:
        return ('<p class="hint">当前账号都没有配置毛保线，本块不判定补差；'
                '如需启用，在 jd_roi/maobao.py 的 ACCOUNT_RULES / LABEL_RULES 里配置。</p>')
    parts = []
    for k, d in diags.items():
        label = next((a["label"] for a in snap.get("accounts") or [] if a["key"] == k), k)
        rows = []
        for g in d.get("groups") or []:
            badge = ('<span class="mm-bad">触发</span>' if g.get("triggered")
                     else '<span class="mm-good">未触发</span>')
            rows.append(
                "<tr>"
                f'<td>{_e(g.get("label"))}</td>'
                f'<td class="n">{g.get("qty", 0):,}</td>'
                f'<td class="n">{_money(g.get("revenue"))}</td>'
                f'<td class="n">{_money(g.get("cost"))}</td>'
                f'<td class="n">{_money(g.get("profit"))}</td>'
                f'<td class="n">{_pct((g.get("margin") or 0) * 100)}</td>'
                f'<td class="n">{_pct((g.get("threshold") or 0) * 100)}</td>'
                f'<td class="n {"mm-neg" if g.get("triggered") else ""}">{_money(g.get("shortfall"))}</td>'
                f'<td>{badge}</td>'
                "</tr>")
        parts.append(
            f'<h3>{_e(label)} · 毛保测算（预估）</h3>'
            '<div class="tblwrap short"><table class="mm-table"><thead><tr>'
            '<th>温层</th><th>结算件数</th><th>毛保收入</th><th>成本</th><th>毛利</th>'
            '<th>毛利率</th><th>毛保线</th><th>需补差</th><th>判定</th>'
            '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>")
        top = [x for g in (d.get("groups") or []) for x in (g.get("items") or [])
               if float(x.get("shortfall") or 0) > 0]
        top.sort(key=lambda x: -float(x.get("shortfall") or 0))
        top = top[:8]
        if top:
            trs = "".join(
                "<tr>"
                f'<td class="mm-sku">{_e(x.get("skuId"))}</td>'
                f'<td class="mm-name">{_e((x.get("itemName") or "")[:36])}</td>'
                f'<td class="n">{x.get("qty", 0):,}</td>'
                f'<td class="n">{_money(x.get("revenue"))}</td>'
                f'<td class="n">{_pct((x.get("margin") or 0) * 100)}</td>'
                f'<td class="n mm-neg">{_money(x.get("shortfall"))}</td>'
                "</tr>" for x in top)
            parts.append(
                '<p class="hint" style="margin-top:12px">补差最大的 SKU（返利单次月才下传，'
                '本月为预估，导入返利单后以实际为准）：</p>'
                '<div class="tblwrap short"><table class="mm-table"><thead><tr>'
                '<th>SKU</th><th>商品</th><th>件数</th><th>毛保收入</th>'
                '<th>毛利率</th><th>需补差</th></tr></thead><tbody>' + trs
                + "</tbody></table></div>")
    return "".join(parts)


MID_CSS = """
.mmkpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:18px 0}
.mm-table{width:100%;border-collapse:collapse;font-size:12.5px}
.mm-table th,.mm-table td{padding:8px 10px;border-bottom:1px solid var(--hair);
  text-align:left;white-space:nowrap}
.mm-table th{position:sticky;top:0;background:var(--soft);color:var(--muted);
  font-weight:600;font-size:11.5px;z-index:1}
.mm-table td.n{text-align:right;font-variant-numeric:tabular-nums}
.mm-table tr:hover td{background:var(--soft)}
.mm-table tr.mm-total td{background:var(--surface-card);font-weight:600}
.mm-neg{color:var(--redink)}
.mm-good{color:var(--greenink)}
.mm-bad{color:var(--redink);font-weight:600}
.mm-mute{color:var(--muted)}
.mm-mb{white-space:normal;min-width:160px}
.mm-name{white-space:normal;max-width:340px;color:var(--body)}
.mm-sku{font-family:var(--mono);font-size:12px}
.mm-advice{margin:0;padding-left:20px;line-height:1.9}
.mm-advice li{margin:4px 0}
.mm-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:10px}
.mm-run-msg{color:var(--muted);font-size:12.5px}
"""


def render(snap: dict | None, nav: bool = True, state: dict | None = None) -> str:
    """渲染月中复盘页（也是落盘的独立 HTML）。snap=None 时给空状态页。"""
    top = report2.navtop("/midmonth") if nav else ""
    if not snap:
        body = ('<div class="card"><h2>还没有月中复盘</h2>'
                '<p class="hint">点下面的按钮，统计「本月 1 号 ~ 昨天」的全部账号利润；'
                '统计期间会复用月度利润缓存，只补抓缺少的几天。</p></div>')
        start = end = ""
    else:
        start, end = snap.get("start") or "", snap.get("end") or ""
        t = snap.get("total") or {}
        kpis = [
            ("广告商品成交额", f"¥{_money(t.get('szAmt'))}", f"{t.get('qty', 0):,} 件"),
            ("毛利（未扣广告）", f"¥{_money(t.get('gross'))}", f"毛利率 {_pct(t.get('grossRate'))}"),
            ("广告花费", f"¥{_money(t.get('spend'))}",
             f"京准通 {_money(t.get('jztCost'))} · CPS {_money(t.get('cpsCost'))}"),
            ("净利", f"¥{_money(t.get('net'))}", f"净利率 {_pct(t.get('netRate'))}"),
            ("费比", _pct(t.get("feeRate")), "广告花费 ÷ 商智成交额"),
            ("实际 ROI / 保本", f"{_ratio(t.get('roi'))} / {_ratio(t.get('breakevenRoi'))}",
             "低于保本线即为亏广告"),
        ]
        advice = "".join(f"<li>{_e(x)}</li>" for x in (snap.get("advice") or []))
        notes = "".join(f"<li>{_e(x)}</li>" for x in (snap.get("notes") or []))
        body = f"""
<div class="mmkpis">{"".join(
            f'<div class="kpi"><div class="lbl">{_e(k)}</div><div class="val">{_e(v)}</div>'
            f'<div class="sub">{_e(s)}</div></div>' for k, v, s in kpis)}</div>

<div class="card"><h2>一、分账号利润 <span class="tagline">成交额/毛利按 SKU 只算一份；花费只记投放账号</span></h2>
{_account_table(snap)}
<p class="hint" style="margin-top:10px">净利 = 毛利 − 京准通花费 − CPS 花费；净利率 = 净利 ÷ 到手金额；
费比 = 广告花费 ÷ 商智成交额；保本 ROI = 商智成交额 ÷ 毛利，实际 ROI 低于它就是在亏广告。
同一 SKU 若两个账号都在投，两张表各自带全额成交，<b>跨账号相加会重复计成交与毛利</b>，按账号看才准；
最后一行「全部账号（去重）」才是全账号合计。</p></div>

<div class="card" style="margin-top:16px"><h2>二、自动诊断与下半月动作</h2>
<ul class="mm-advice">{advice}</ul></div>

<div class="card" style="margin-top:16px"><h2>三、毛保诊断 <span class="tagline">仅有毛保线的账号参与判定</span></h2>
{_maobao_block(snap)}</div>

<div class="card" style="margin-top:16px"><h2>四、问题 SKU（净利为负 / 纯花费无成交）</h2>
{_flags_table(snap)}</div>

<div class="card" style="margin-top:16px"><h2>五、可放量候选 <span class="tagline">净利为正且 ROI 明显高于保本</span></h2>
{_winners_table(snap)}</div>

<div class="note" style="margin-top:16px">
<p><b>区间</b>：{_e(start)} ~ {_e(end)}（{snap.get('days', 0)} 天，本月进度约 {_pct(snap.get('monthProgress'))}），
生成于 {_e(snap.get('generatedAt'))}，利润数据完成于 {_e(snap.get('finishedAt'))}；
成本口径 {_e((snap.get('costRange') or ['—', '—'])[0])} ~ {_e((snap.get('costRange') or ['—', '—'])[1])}。</p>
<p><b>口径</b>：成交件数/成交额来自商智商品明细；毛利用到手结算价 − 货款 − 运费 − 包材 − 人工（未扣广告）；
净利再扣 CPS 与京准通花费；只列本账号京准通有投放的商品（整月无花费的账号按商智全部成交商品列）。
最近 1~2 天的商智成交与广告花费仍在结算，数字会随 T+1 回刷上修。</p>
{f'<details><summary>数据流水线提示（{len(snap.get("notes") or [])} 条）</summary><ul class="mm-advice">{notes}</ul></details>' if notes else ''}
</div>"""
    msg = (state or {}).get("message") or ""
    err = (state or {}).get("error") or ""
    running = bool((state or {}).get("running"))
    disabled = " disabled" if running else ""
    banner = ""
    if err:
        banner = f'<div class="warnbox" style="margin:14px 0">{_e(err)}</div>'
    elif msg:
        banner = f'<div class="note" style="margin:14px 0">{_e(msg)}</div>'
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>月中利润复盘 · 京东广告运营</title>
<style>{report2.UI_CSS}</style><style>{MID_CSS}</style>
</head><body>
{top}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}月中复盘</div>
  <h1>月中利润复盘 · 月度利润 + 毛保诊断</h1>
  <div class="metaline">
    <span>统计区间：本月 1 号 ~ 昨天</span><span class="dot"></span>
    <span>每月 15 号自动跑一次</span><span class="dot"></span>
    <span>口径与「月度利润」「毛保诊断」一致</span>
  </div>
  <div class="actions">
    <button class="btn" id="mmRun" onclick="MM.run()"{disabled}>立即统计本月</button>
    <a class="btn sec mini" href="/profit">月度利润 →</a>
    <a class="btn sec mini" href="/maobao">毛保诊断 →</a>
  </div>
  <div class="mm-bar"><span class="mm-run-msg" id="mmMsg">{_e(msg if running else "")}</span></div>
</div></header>
<div class="wrap">
{banner}
{body}
</div>
<script>
var MM = {{
  run: function() {{
    var btn = document.getElementById('mmRun');
    btn.disabled = true;
    document.getElementById('mmMsg').textContent = '已提交，正在统计（会复用缓存、补抓缺的几天，通常 1~10 分钟）…';
    fetch('/api/midmonth/run', {{method: 'POST'}}).then(function(r){{return r.json();}})
      .then(function(d){{
        if (!d.ok) {{ document.getElementById('mmMsg').textContent = d.error || '启动失败'; btn.disabled = false; return; }}
        MM.poll();
      }}).catch(function(e){{ document.getElementById('mmMsg').textContent = '请求失败：' + e; btn.disabled = false; }});
  }},
  poll: function() {{
    fetch('/api/midmonth/status').then(function(r){{return r.json();}}).then(function(d){{
      if (d.running) {{
        document.getElementById('mmMsg').textContent = d.message || '统计中…';
        setTimeout(MM.poll, 3000);
      }} else if (d.error) {{
        document.getElementById('mmMsg').textContent = d.error;
        document.getElementById('mmRun').disabled = false;
        location.reload();
      }} else {{
        document.getElementById('mmMsg').textContent = d.message || '完成';
        setTimeout(function(){{ location.reload(); }}, 600);
      }}
    }}).catch(function(){{ setTimeout(MM.poll, 5000); }});
  }}
}};
</script>
</body></html>"""
