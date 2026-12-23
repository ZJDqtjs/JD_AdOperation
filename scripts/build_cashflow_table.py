# -*- coding: utf-8 -*-
"""把抓到的资金流水 JSON 汇总成「账号广告费流水表」（xlsx + html + md）。

核心逻辑在 jd_roi/cashflow.py（网页「广告费流水」页也复用它），这里只负责落文件。

用法（容器内，fetch_cashflow 跑完之后）：
    python /app/scripts/build_cashflow_table.py --src=/data/cashflow --out=/data/cashflow/out

产出：
    账号广告费流水表_<begin>_<end>.xlsx   5 个 sheet（汇总/每日/明细/口径/柱状图）
    账号广告费流水表_<begin>_<end>.html   参考图同款柱状图，浏览器直接打开
    账号广告费流水表_<begin>_<end>.md     人看的摘要
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, "/app")

from jd_roi import cashflow  # noqa: E402

ORDER = ["main", "b", "acct1", "acct2", "acct3"]


def _arg(argv: list[str], name: str, default=None):
    for a in argv:
        if a.startswith(f"--{name}="):
            return a.split("=", 1)[1] or None
    return default


def load(src: Path) -> list[dict]:
    items = []
    for p in src.glob("*.json"):
        try:
            items.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
    idx = {k: i for i, k in enumerate(ORDER)}
    items.sort(key=lambda x: (idx.get(x.get("account"), 99), x.get("account") or ""))
    return items


def write_md(snap: dict, path: Path) -> None:
    begin, end = snap["begin"], snap["end"]
    groups = snap["groups"]
    totals = snap["totals"]
    ds = snap["daily_split"]
    ds_cols = ds["columns"]
    ds_by_day = ds["by_day"]
    ds_totals = ds["totals"]

    L = [f"# 账号广告费流水表（{begin} ~ {end}）", "",
         "> 充值 / 划入 / 消费柱状图见同名 `.html`（绿上红下、上下独立刻度、总图已去重），"
         "或打开网页 `/cashflow`。", "",
         "## 一、账号汇总（按资金户分层 · 合计已去重）", "",
         "| 账号 / 资金户 | 层级 | 账户ID | 当前余额 | 期初余额 | 充值/划入 | 消费 | 对账差额 | 日均消费 | 可撑天数 |",
         "|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for g in groups:
        if g["kind"] == "group":
            p = g["parent"]
            gap = f"{p['reconcile_gap']:+,.2f}" if p.get("reconcile_gap") else "0.00"
            cv = f"{p['group_cover_days']:g}" if p.get("group_cover_days") is not None else "—"
            L.append(f"| **{p['label']}** | 资金户总账 | {p['account_id']} | "
                     f"{p['group_cash_balance']:,.2f} | {p['begin_balance']:,.2f} | "
                     f"{p['recharge_sum']:,.2f} | {p['consume_sum']:,.2f} | {gap} | "
                     f"{p['day_avg']:,.2f} | {cv} |")
            sl = p["self_slice"]
            sb = f"{sl['begin_balance']:,.2f}" if sl.get("begin_balance") is not None else "—"
            sc = f"{sl['cover_days']:g}" if sl.get("cover_days") is not None else "—"
            sa = f"{sl['alloc_net']:,.2f}" if p.get("has_merchant_assign") else "—"
            L.append(f"| └ {sl['label']} | 主投余量 | {sl['account_id']} | "
                     f"{sl['cash_balance']:,.2f} | {sb} | {sa} | "
                     f"{sl['consume_sum']:,.2f} | — | {sl['day_avg']:,.2f} | {sc} |")
            for c in g["children"]:
                cin = c.get("alloc_net") if (c.get("has_merchant_assign") or c.get("alloc_net")) else c["recharge_sum"]
                ccv = f"{c['cover_days']:g}" if c.get("cover_days") is not None else "—"
                L.append(f"| └ {c['label']} | 子账号 | {c['account_id']} | "
                         f"{c['cash_balance']:,.2f} | {c['begin_balance']:,.2f} | "
                         f"{cin:,.2f} | {c['consume_sum']:,.2f} | — | "
                         f"{c['day_avg']:,.2f} | {ccv} |")
        else:
            a = g["account"]
            gap = f"{a['reconcile_gap']:+,.2f}" if a.get("reconcile_gap") else "—"
            cv = f"{a['cover_days']:g}" if a.get("cover_days") is not None else "—"
            L.append(f"| {a['label']} | 独立账号 | {a['account_id']} | "
                     f"{a['cash_balance']:,.2f} | {a['begin_balance']:,.2f} | "
                     f"{a['recharge_sum']:,.2f} | {a['consume_sum']:,.2f} | {gap} | "
                     f"{a['day_avg']:,.2f} | {cv} |")

    tgap = f"{totals['reconcile_gap']:+,.2f}" if totals.get("reconcile_gap") else "0.00"
    tcv = f"{totals['cover_days']:g}" if totals.get("cover_days") is not None else "—"
    L.append(f"| **全公司合计（去重）** | 顶层汇总 | | **{totals['cash']:,.2f}** | "
             f"**{totals['begin']:,.2f}** | **{totals['recharge']:,.2f}** | "
             f"**{totals['consume']:,.2f}** | **{tgap}** | "
             f"**{totals['day_avg']:,.2f}** | **{tcv}** |")

    L += ["", "## 二、每日消费（按消耗日归属 · 主投已扣减子号）", "",
          "| 日期 | " + " | ".join(col["label"] for col in ds_cols) + " | 合计（去重） |",
          "|---|" + "---:|" * (len(ds_cols) + 1)]
    for day in sorted(ds_totals):
        tot = ds_totals[day]
        if not tot:
            continue
        rmap = ds_by_day.get(day) or {}
        vals = [rmap.get(col["key"]) or 0.0 for col in ds_cols]
        L.append(f"| {day} | " + " | ".join(f"{v:,.2f}" if v else "—" for v in vals) +
                 f" | {tot:,.2f} |")
    L += ["", "## 三、口径", "",
          "- 资金户总账已包含全部子账号充值与消费，合计仅汇总顶层资金户与独立账号，零重复",
          "- 资金户总账按首笔已结算结余推算真实期初，并展示对账差额（末笔结余 − (期初 + 充值 − 消费)）",
          "- 子账号按「商家账户 ↔ 该子号」净划入倒推期初并滚算结余（排除联盟专用账户内部划转）",
          "- 交易日期 = 广告消耗日；记账时间 = 次日 08:45 左右批量扣款",
          ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L), encoding="utf-8")


def write_html(snap: dict, path: Path) -> None:
    html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>账号广告费流水图 {snap['begin']} ~ {snap['end']}</title><style>
body{{background:#f5f6f8;margin:0;padding:20px;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:#222}}
h1{{font-size:18px;margin:0 0 4px}}
.sub{{color:#888;font-size:12px;margin-bottom:14px}}
.cfchart{{background:#fff;border-radius:8px;padding:10px 14px 6px;margin-bottom:14px;box-shadow:0 1px 4px rgba(0,0,0,.07)}}
.cfchd{{display:flex;justify-content:space-between;align-items:center;margin-bottom:2px;font-size:13px}}
.cfchd span{{color:#888;font-size:12px}}
.cfchd i{{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 3px 0 10px;vertical-align:-1px}}
.cfchd i.g{{background:#{cashflow.GREEN}}}.cfchd i.r{{background:#{cashflow.RED}}}
text.ax{{font-size:11px;fill:#9aa0a6}}
text.v{{font-size:9.5px}}
text.gv{{fill:#{cashflow.GREEN}}}text.rv{{fill:#{cashflow.RED}}}
text.empty{{fill:#b9bec6;font-size:12px}}
.note{{color:#888;font-size:12px;line-height:1.7}}
</style></head><body>
<h1>账号广告费流水图（{snap['begin']} ~ {snap['end']}）</h1>
<div class="sub">绿色向上 = 当日充值到账，红色向下 = 当日广告消耗；
<b>上下两块各自独立刻度</b>，两向柱高不可直接比（左侧数字是各自的满格值）。鼠标悬停看明细。</div>
{cashflow.charts_html(snap)}
<div class="note">口径：充值按到账日、消费按广告消耗日；次日 08:45 左右批量扣款。
数据来源：京准通 → 账户中心 → 财务记录。</div>
</body></html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


def main() -> int:
    argv = sys.argv[1:]
    src = Path(_arg(argv, "src", "/data/cashflow"))
    out = Path(_arg(argv, "out", str(src / "out")))
    raw = load(src)
    if not raw:
        print("没有可用数据，请先跑 fetch_cashflow.py")
        return 1
    accs = [cashflow.build(d) for d in raw]
    ranges = {(a["range"].get("begin"), a["range"].get("end")) for a in accs if a["range"]}
    begin = min((r[0] for r in ranges if r[0]), default="")
    end = max((r[1] for r in ranges if r[1]), default="")
    daily = cashflow.daily_rows(accs, begin, end)
    hier = cashflow.reconcile_hierarchy(accs, daily, begin, end)
    snap = {"accounts": accs, "daily": daily, "begin": begin, "end": end,
            "groups": hier["groups"], "daily_split": hier["daily_split"],
            "totals": hier["totals"]}

    stem = f"账号广告费流水表_{begin}_{end}"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{stem}.xlsx").write_bytes(cashflow.xlsx_bytes(accs, daily, begin, end, snap=snap))
    write_md(snap, out / f"{stem}.md")
    write_html(snap, out / f"{stem}.html")

    print(f"[OK] {out / (stem + '.xlsx')}")
    print(f"[OK] {out / (stem + '.md')}")
    print(f"[OK] {out / (stem + '.html')}")
    for a in accs:
        role = {"parent": "资金户", "child": "子号", "standalone": "独立"}.get(a.get("role"), "")
        print(f"  {a['label']:<8} ({role}) 余额 {a['cash_balance']:>10,.2f} 期初 {a['begin_balance']:>10,.2f} "
              f"充值 {a['recharge_sum']:>10,.2f} 消费 {a['consume_sum']:>10,.2f} "
              f"日均 {a['day_avg']:>8,.2f} 可撑 {a['cover_days']} 天")
    t = snap["totals"]
    print(f"  合计（去重） 余额 {t['cash']:>10,.2f} 期初 {t['begin']:>10,.2f} "
          f"充值 {t['recharge']:>10,.2f} 消费 {t['consume']:>10,.2f} "
          f"差额 {t['reconcile_gap']:+,.2f} 可撑 {t['cover_days']} 天")
    return 0


if __name__ == "__main__":
    sys.exit(main())
