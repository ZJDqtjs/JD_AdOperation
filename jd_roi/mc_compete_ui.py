# -*- coding: utf-8 -*-
"""竞品销量分析台前端 UI（/compete-sales）。

沿用 report_ui/theme.py 的 Claude 暖色设计系统：
  奶油画布 #faf9f5 × 柔和顶栏 #f5f0e8 × 暖卡 #efe9de × 珊瑚主色 #cc785c × 深墨英雄面板 #181715
内置本地 echarts.min.js，提供：
  1) 「我的 SKU 竞品对标」：Master-Detail 竞品分析面板（左侧选品 + 右侧深墨 KPI + 四象限散点/TOP10 条形图 + 可展开明细表）
  2) 「收品池全量榜单」：三级类目钻取柱状图 + 品牌/采销分布图 + 多维组合筛选分页表
  3) 「抓取配置」弹窗：支持粘贴营销中心 URL 自动解析 activityId/areaId
"""
from __future__ import annotations

import html as _html
import json

from . import mc_compete, report2, settings
from .report_ui.theme import _echarts_src


def _e(s) -> str:
    return _html.escape("" if s is None else str(s), quote=True)


MC_CSS = r"""
/* ---------- 竞品销量分析台（/compete-sales） ---------- */
.mc-stickybar{position:sticky;top:62px;z-index:55;background:rgba(250,249,245,.94);
  -webkit-backdrop-filter:saturate(160%) blur(12px);backdrop-filter:saturate(160%) blur(12px);
  border-bottom:1px solid var(--hair);padding:10px 0}
.mc-bar-inner{max-width:1480px;margin:0 auto;padding:0 24px;display:flex;align-items:center;
  gap:10px;flex-wrap:wrap}
.mc-tabs{display:inline-flex;background:var(--surface-card);padding:3px;border-radius:10px;gap:2px}
.mc-tab{border:0;background:transparent;color:var(--muted);padding:6px 14px;border-radius:8px;
  font-size:13px;font-weight:600;cursor:pointer;font-family:var(--sans);transition:all .15s;
  display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
.mc-tab:hover{color:var(--ink)}
.mc-tab.on{background:#fff;color:var(--ink);box-shadow:0 1px 4px rgba(20,20,19,.08)}
.mc-tab .pill{font-size:11px;font-weight:700;padding:1px 7px;border-radius:999px;
  background:var(--soft);color:var(--muted);font-family:var(--mono)}
.mc-tab.on .pill{background:var(--bluebg);color:var(--primary-a)}

.mc-ctrl{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--muted)}
.mc-ctrl select,.mc-ctrl input[type=text],.mc-ctrl input[type=number]{
  background:#fff;border:1px solid var(--hair);border-radius:8px;padding:6px 9px;
  font-size:12.5px;color:var(--ink);font-family:var(--sans);outline:none;transition:border-color .15s}
.mc-ctrl select:focus,.mc-ctrl input:focus{border-color:var(--primary)}
.mc-spacer{margin-left:auto}

/* 抓取进度条 */
.mc-progress{display:none;margin:14px 0 0;padding:11px 16px;border-radius:12px;
  background:var(--dark);color:var(--on-dark);align-items:center;gap:12px;font-size:12.5px;
  box-shadow:var(--shadow-soft)}
.mc-progress.show{display:flex}
.mc-progress.err{background:#47221d;color:#ffdcd6}
.mc-spinner{width:14px;height:14px;border:2px solid rgba(250,249,245,.28);border-top-color:var(--primary);
  border-radius:50%;animation:mcSpin .75s linear infinite;flex:none}
@keyframes mcSpin{to{transform:rotate(360deg)}}
.mc-pmsg{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mc-pbar{width:130px;height:6px;border-radius:99px;background:rgba(255,255,255,.16);overflow:hidden;flex:none}
.mc-pbar i{display:block;height:100%;background:var(--primary);border-radius:99px;transition:width .3s}

/* 通用按钮补强 */
.mc-btn{display:inline-flex;align-items:center;gap:6px;border:1px solid transparent;border-radius:9px;
  padding:7px 14px;font-size:12.5px;font-weight:600;cursor:pointer;font-family:var(--sans);
  transition:all .15s;white-space:nowrap;text-decoration:none}
.mc-btn.pri{background:var(--primary);color:#fff}
.mc-btn.pri:hover{background:var(--primary-a)}
.mc-btn.pri:disabled{opacity:.55;cursor:not-allowed}
.mc-btn.sec{background:#fff;border-color:var(--hair);color:var(--ink)}
.mc-btn.sec:hover{background:var(--soft);border-color:var(--cream)}
.mc-btn.ghost{background:transparent;border-color:rgba(250,249,245,.22);color:var(--on-dark)}
.mc-btn.ghost:hover{background:rgba(255,255,255,.1)}
.mc-btn.danger{background:#c64545;color:#fff}
.mc-btn.mini{padding:4px 9px;font-size:11.5px;border-radius:7px}

/* 页签内容区 */
.mc-pane{display:none;margin-top:16px}
.mc-pane.on{display:block}

/* 空状态提示 */
.mc-empty-banner{background:linear-gradient(135deg,#f5f0e8 0%,#efe9de 100%);
  border:1px dashed var(--primary);border-radius:16px;padding:28px 30px;margin-bottom:16px;
  display:flex;align-items:center;justify-content:space-between;gap:20px;flex-wrap:wrap}
.mc-empty-banner h3{margin:0 0 6px;font-family:var(--serif);font-size:21px;font-weight:400;color:var(--ink)}
.mc-empty-banner p{margin:0;color:var(--muted);font-size:13px;line-height:1.6}

/* Master-Detail 双栏布局 */
.mc-split{display:grid;grid-template-columns:300px minmax(0,1fr);gap:16px;align-items:start}
@media(max-width:1100px){.mc-split{grid-template-columns:1fr}}

/* 左侧我的商品栏 */
.mc-aside{position:sticky;top:122px;background:#fff;border:1px solid var(--hair);
  border-radius:16px;box-shadow:var(--shadow-soft);display:flex;flex-direction:column;
  max-height:calc(100vh - 140px);overflow:hidden}
@media(max-width:1100px){.mc-aside{position:static;max-height:460px}}
.mc-aside-head{padding:14px 14px 10px;border-bottom:1px solid var(--hair2);background:var(--canvas)}
.mc-aside-title{display:flex;align-items:center;justify-content:space-between;margin-bottom:9px}
.mc-aside-title b{font-size:14px;color:var(--ink)}
.mc-aside-title span{font-size:11.5px;color:var(--muted);font-family:var(--mono)}
.mc-search{width:100%;padding:8px 11px;border-radius:9px;border:1px solid var(--hair);
  background:#fff;font-size:12.5px;color:var(--ink);outline:none;transition:border-color .15s}
.mc-search:focus{border-color:var(--primary)}
.mc-chiprow{display:flex;gap:5px;flex-wrap:wrap;margin-top:8px}
.mc-chip{border:1px solid var(--hair);background:var(--canvas);color:var(--muted);
  border-radius:999px;padding:3px 9px;font-size:11px;font-weight:500;cursor:pointer;
  transition:all .14s;white-space:nowrap;font-family:var(--sans)}
.mc-chip:hover{border-color:var(--primary);color:var(--ink)}
.mc-chip.on{background:var(--dark);border-color:var(--dark);color:var(--on-dark)}
.mc-chip.coral.on{background:var(--primary);border-color:var(--primary);color:#fff}

.mc-aside-sort{display:flex;align-items:center;justify-content:space-between;gap:6px;
  padding:7px 14px;background:var(--soft);border-bottom:1px solid var(--hair2);font-size:11.5px;color:var(--muted)}
.mc-aside-sort select{border:0;background:transparent;font-size:11.5px;color:var(--ink);font-weight:600;
  cursor:pointer;outline:none}
.mc-aside-list{overflow-y:auto;padding:8px;display:flex;flex-direction:column;gap:6px}
.mc-aside-list::-webkit-scrollbar{width:6px}
.mc-aside-list::-webkit-scrollbar-thumb{background:var(--cream);border-radius:3px}

.mc-own-card{display:flex;gap:10px;padding:9px 10px;border-radius:11px;border:1px solid transparent;
  border-left:3px solid transparent;cursor:pointer;background:var(--canvas);transition:all .14s;
  text-align:left;width:100%;font-family:var(--sans)}
.mc-own-card:hover{background:var(--soft);border-color:var(--hair)}
.mc-own-card.on{background:#fff8f5;border-color:#efd2c5;border-left-color:var(--primary);
  box-shadow:0 2px 10px rgba(204,120,92,.12)}
.mc-thumb{width:46px;height:46px;border-radius:9px;object-fit:cover;background:var(--surface-card);
  border:1px solid var(--hair2);flex:none;display:block}
.mc-thumb-lg{width:76px;height:76px;border-radius:12px;object-fit:cover;background:#fff;
  border:1px solid #e6d7c9;box-shadow:0 2px 8px rgba(120,76,48,.08);flex:none;display:block}
.mc-thumb-sm{width:42px;height:42px;border-radius:8px;object-fit:cover;background:var(--surface-card);
  border:1px solid var(--hair2);flex:none;display:block}
.mc-own-meta{flex:1;min-width:0}
.mc-own-name{font-size:12.5px;font-weight:600;color:var(--ink);line-height:1.35;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.mc-own-sub{display:flex;align-items:center;gap:5px;margin-top:4px;flex-wrap:wrap;font-size:11px;color:var(--muted)}
.mc-own-nums{display:flex;align-items:baseline;justify-content:space-between;margin-top:5px;
  font-family:var(--mono);font-size:11.5px}
.mc-own-nums b{color:var(--ink);font-size:12.5px}
.mc-own-nums .p{color:var(--primary-a);font-weight:600}

/* 徽章 */
.mc-tag{display:inline-flex;align-items:center;gap:3px;padding:1px 6px;border-radius:5px;
  font-size:10.5px;font-weight:600;line-height:1.45;white-space:nowrap}
.mc-tag.pool{background:var(--greenbg);color:var(--greenink)}
.mc-tag.out{background:var(--surface-card);color:var(--muted)}
.mc-tag.acct{background:#f0ece3;color:var(--strong)}
.mc-tag.opp{background:#fff0df;color:#b25d09;border:1px solid #f4d3a7}
.mc-tag.pin{background:var(--bluebg);color:var(--primary-a)}
.mc-tag.own{background:#e7eff7;color:#2c5d87}
.mc-tag.rep{background:var(--redbg);color:var(--redink)}
.mc-tag.ok{background:var(--greenbg);color:var(--greenink)}
.mc-tag.sup{background:#f2ebe4;color:#6c4b37}
.mc-delta{display:inline-block;padding:0 5px;border-radius:4px;font-size:10.5px;
  font-family:var(--mono);font-weight:600;margin-left:4px}
.mc-delta.up{background:var(--greenbg);color:var(--greenink)}
.mc-delta.dn{background:var(--redbg);color:var(--redink)}
.mc-delta.flat{background:var(--soft);color:var(--muted2)}

/* 右侧主舞台 */
.mc-stage{min-width:0;display:flex;flex-direction:column;gap:14px}

/* 暖色亮底英雄对标卡（告别沉重黑底，贴合全站奶油×珊瑚视觉） */
.mc-hero{background:linear-gradient(135deg,#fffdf9 0%,#f8efe6 55%,#f3e3d6 100%);
  color:var(--ink);border:1px solid #e5d1c1;border-radius:18px;padding:19px 21px;
  box-shadow:0 2px 12px rgba(120,76,48,.07);position:relative;overflow:hidden}
.mc-hero::after{content:"";position:absolute;right:-50px;top:-60px;width:240px;height:240px;
  border-radius:50%;background:radial-gradient(circle,rgba(204,120,92,.14) 0%,rgba(204,120,92,0) 70%);
  pointer-events:none}
.mc-hero-top{display:flex;gap:15px;align-items:flex-start;position:relative;z-index:1}
.mc-hero-info{flex:1;min-width:0}
.mc-hero-title{font-family:var(--serif);font-size:19.5px;font-weight:600;line-height:1.32;
  color:#1f1c19;text-decoration:none;display:block;margin-bottom:6px}
.mc-hero-title:hover{color:var(--primary-a)}
.mc-hero-meta{display:flex;flex-wrap:wrap;gap:6px 11px;font-size:12px;color:#6c5f55;align-items:center}
.mc-hero-meta code{background:rgba(204,120,92,.12);color:#8f442d;padding:1px 7px;border-radius:5px;
  font-family:var(--mono);font-size:11.5px;font-weight:600}
.mc-hero-kpis{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;
  margin-top:15px;position:relative;z-index:1}
@media(max-width:1280px){.mc-hero-kpis{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:700px){.mc-hero-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
.mc-hkpi{background:rgba(255,255,255,.88);border:1px solid #e9d9cc;
  border-radius:12px;padding:11px 13px;min-width:0;box-shadow:0 1px 4px rgba(120,76,48,.04)}
.mc-hkpi.lead{background:linear-gradient(180deg,#fff7f2 0%,#ffffff 100%);
  border-color:#e2b8a3;box-shadow:0 2px 8px rgba(204,120,92,.10)}
.mc-hkpi .lb{font-size:11px;color:#786d64;margin-bottom:4px;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis;font-weight:500}
.mc-hkpi .vl{font-family:var(--mono);font-size:20px;font-weight:700;color:#1b1917;line-height:1.2;
  letter-spacing:-.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mc-hkpi .vl.coral{color:#b85334}
.mc-hkpi .vl .unit{font-size:12px;color:#786d64;font-weight:500}
.mc-hkpi .sb{font-size:11px;color:#6c655e;margin-top:4px;line-height:1.35;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mc-hkpi .sb b{color:#1b1917}
.mc-hkpi .sb .good{color:#2f7a4b;font-weight:600}
.mc-hkpi .sb .bad{color:#b83c32;font-weight:600}

/* 智能匹配控制条 */
.mc-matchbar{background:#fff;border:1px solid var(--hair);border-radius:14px;padding:12px 15px;
  box-shadow:var(--shadow-soft);display:flex;flex-direction:column;gap:9px}
.mc-matchrow{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.mc-kwlabel{font-size:12px;color:var(--muted);font-weight:600;white-space:nowrap}
.mc-kwchip{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:999px;
  background:var(--bluebg);color:var(--primary-a);font-size:12px;font-weight:600;
  border:1px solid #eccfc2}
.mc-kwchip button{border:0;background:transparent;color:var(--primary-a);cursor:pointer;
  padding:0 1px;font-size:13px;line-height:1;opacity:.7}
.mc-kwchip button:hover{opacity:1}
.mc-kwadd{display:inline-flex;align-items:center;gap:4px}
.mc-kwadd input{width:118px;padding:4px 9px;border-radius:999px;border:1px dashed var(--cream);
  background:var(--canvas);font-size:12px;outline:none;color:var(--ink)}
.mc-kwadd input:focus{border-color:var(--primary);border-style:solid;background:#fff}

/* 双 ECharts 图表网格 */
.mc-charts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
@media(max-width:960px){.mc-charts{grid-template-columns:1fr}}
.mc-card{background:#fff;border:1px solid var(--hair);border-radius:16px;padding:15px 17px;
  box-shadow:var(--shadow-soft);min-width:0}
.mc-card-head{display:flex;align-items:center;justify-content:space-between;gap:8px;
  margin-bottom:8px;flex-wrap:wrap}
.mc-card-head h3{margin:0;font-size:14.5px;font-weight:700;color:var(--ink);display:flex;
  align-items:center;gap:7px}
.mc-card-head small{font-size:11.5px;color:var(--muted);font-weight:400}
.mc-chart{width:100%;height:300px}

/* 表格样式 */
.mc-tbl-wrap{overflow-x:auto;border-radius:12px;border:1px solid var(--hair2)}
table.mc-tbl{width:100%;border-collapse:collapse;font-size:12px;background:#fff}
table.mc-tbl thead th{position:sticky;top:0;z-index:2;background:var(--soft);color:var(--muted);
  font-weight:600;font-size:11px;text-align:left;padding:8px 7px;border-bottom:1px solid var(--hair);
  white-space:nowrap;user-select:none}
table.mc-tbl thead th.num{text-align:right}
table.mc-tbl thead th.sort{cursor:pointer}
table.mc-tbl thead th.sort:hover{color:var(--ink)}
table.mc-tbl tbody tr.mc-row{border-bottom:1px solid var(--hair2);cursor:pointer;transition:background .12s}
table.mc-tbl tbody tr.mc-row:hover{background:#fcf8f2}
table.mc-tbl tbody tr.mc-row.pinned{background:#fff9f6}
table.mc-tbl tbody tr.mc-row.ownrow{background:#f5f9fd}
table.mc-tbl tbody tr.mc-row.selfrow{background:#fff1e8;box-shadow:inset 4px 0 0 #cc785c;
  border-top:1.5px solid #e7bea9;border-bottom:1.5px solid #e7bea9}
table.mc-tbl tbody tr.mc-row.selfrow:hover{background:#ffe8da}
table.mc-tbl tbody tr.mc-row.selfrow .mc-prodcell .nm{color:#8f3f26;font-weight:700}
table.mc-tbl tbody td{padding:8px 7px;vertical-align:middle}
table.mc-tbl tbody td.num{text-align:right;font-family:var(--mono);white-space:nowrap}

.mc-rank{display:inline-flex;align-items:center;justify-content:center;min-width:22px;height:22px;
  padding:0 5px;border-radius:6px;font-family:var(--mono);font-size:11px;font-weight:700;
  background:var(--soft);color:var(--muted)}
.mc-rank.r1{background:#181715;color:#faf9f5}
.mc-rank.r2{background:#e59d82;color:#fff}
.mc-rank.r3{background:#e8c7b8;color:#7a3e29}
.mc-rank.self{background:#cc785c;color:#fff;box-shadow:0 1px 5px rgba(204,120,92,.4)}
.mc-tag.self{background:#cc785c;color:#fff;font-weight:700}
.mc-salesbar.self i{background:linear-gradient(90deg,#cc785c,#a9583e)}

.mc-prodcell{display:flex;gap:8px;align-items:center;min-width:195px;max-width:270px}
.mc-prodcell .nm{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;
  color:var(--ink);font-weight:500;text-decoration:none;line-height:1.35;font-size:12px}
.mc-prodcell .nm:hover{color:var(--primary-a);text-decoration:underline}
.mc-prodcell .meta{display:flex;flex-wrap:wrap;gap:3px;margin-top:3px;align-items:center}

.mc-salesbar{width:68px;height:5px;border-radius:99px;background:var(--soft);overflow:hidden;
  margin-left:auto;margin-top:4px}
.mc-salesbar i{display:block;height:100%;background:linear-gradient(90deg,#e09b82,#cc785c);border-radius:99px}
.mc-actbtn{border:1px solid var(--hair);background:#fff;color:var(--muted);border-radius:6px;
  width:24px;height:24px;display:inline-flex;align-items:center;justify-content:center;
  cursor:pointer;font-size:12px;transition:all .12s;padding:0}
.mc-actbtn:hover{border-color:var(--primary);color:var(--primary-a);background:var(--bluebg)}
.mc-actbtn.on{background:var(--primary);border-color:var(--primary);color:#fff}
.mc-actbtn.del:hover{border-color:var(--red);color:var(--red);background:var(--redbg)}

.mc-detail-row td{background:var(--canvas);padding:12px 16px!important;border-bottom:1px solid var(--hair);
  text-align:left!important}
.mc-detail-grid{display:grid;grid-template-columns:minmax(220px,1.1fr) minmax(280px,1fr);gap:16px;
  align-items:center;max-width:100%}
@media(max-width:860px){.mc-detail-grid{grid-template-columns:1fr}}
.mc-detail-box{font-size:12px;line-height:1.65;color:var(--body);text-align:left;word-break:break-word}
.mc-detail-box b{color:var(--ink)}
.mc-mini-chart{width:100%;height:118px}

/* 全量榜单 KPI */
.mc-kpi6{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px;margin-bottom:14px}
@media(max-width:1180px){.mc-kpi6{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:640px){.mc-kpi6{grid-template-columns:repeat(2,minmax(0,1fr))}}
.mc-kpi{background:#fff;border:1px solid var(--hair);border-radius:14px;padding:13px 15px;
  box-shadow:var(--shadow-soft)}
.mc-kpi .lb{font-size:11.5px;color:var(--muted);margin-bottom:5px}
.mc-kpi .vl{font-family:var(--mono);font-size:21px;font-weight:700;color:var(--ink);letter-spacing:-.4px}
.mc-kpi .vl.coral{color:var(--primary-a)}
.mc-kpi .sb{font-size:11px;color:var(--muted2);margin-top:3px}

/* 分页栏 */
.mc-pager{display:flex;align-items:center;justify-content:space-between;gap:10px;
  margin-top:12px;font-size:12.5px;color:var(--muted);flex-wrap:wrap}
.mc-pager .btns{display:inline-flex;gap:6px;align-items:center}

/* 弹窗 */
.mc-modal-mask{display:none;position:fixed;inset:0;z-index:120;background:rgba(20,20,19,.52);
  -webkit-backdrop-filter:blur(4px);backdrop-filter:blur(4px);align-items:center;justify-content:center;padding:18px}
.mc-modal-mask.show{display:flex}
.mc-modal{background:var(--canvas);border:1px solid var(--hair);border-radius:18px;
  width:100%;max-width:580px;box-shadow:0 24px 64px rgba(0,0,0,.28);overflow:hidden}
.mc-modal-head{padding:16px 20px;background:var(--soft);border-bottom:1px solid var(--hair);
  display:flex;align-items:center;justify-content:space-between}
.mc-modal-head h3{margin:0;font-family:var(--serif);font-size:20px;font-weight:400;color:var(--ink)}
.mc-modal-body{padding:18px 20px;display:flex;flex-direction:column;gap:14px;max-height:72vh;overflow-y:auto}
.mc-field label{display:block;font-size:12px;font-weight:600;color:var(--ink);margin-bottom:5px}
.mc-field input[type=text],.mc-field input[type=number],.mc-field select,.mc-field textarea{
  width:100%;padding:8px 11px;border-radius:9px;border:1px solid var(--hair);background:#fff;
  font-size:13px;color:var(--ink);font-family:var(--sans);outline:none}
.mc-field textarea{resize:vertical;min-height:60px;font-family:var(--mono);font-size:12px}
.mc-field input:focus,.mc-field select:focus,.mc-field textarea:focus{border-color:var(--primary)}
.mc-field .hint{font-size:11.5px;color:var(--muted);margin-top:4px;line-height:1.5}
.mc-row2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.mc-acct-checks{display:flex;flex-wrap:wrap;gap:8px}
.mc-acct-checks label{display:inline-flex;align-items:center;gap:6px;padding:6px 11px;
  border-radius:9px;border:1px solid var(--hair);background:#fff;cursor:pointer;font-size:12.5px;font-weight:500}
.mc-modal-foot{padding:13px 20px;border-top:1px solid var(--hair);background:var(--soft);
  display:flex;justify-content:flex-end;gap:8px}

/* Toast */
.mc-toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%) translateY(16px);
  z-index:200;background:var(--dark);color:var(--on-dark);padding:9px 18px;border-radius:999px;
  font-size:12.5px;font-weight:500;opacity:0;pointer-events:none;transition:all .22s;
  box-shadow:var(--shadow-lift)}
.mc-toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
.mc-muted{color:var(--muted)}
.mc-pos{color:var(--greenink);font-weight:600}
.mc-neg{color:var(--redink);font-weight:600}
.mc-fold summary{cursor:pointer;list-style:none;display:flex;align-items:center;gap:8px;
  font-size:13.5px;font-weight:700;color:var(--ink)}
.mc-fold summary::-webkit-details-marker{display:none}
.mc-fold[open] summary .chev{transform:rotate(90deg)}
.mc-fold .chev{display:inline-block;transition:transform .16s;font-size:11px;color:var(--muted)}
"""


MC_JS = r"""
(function(){
'use strict';

var INIT = window.MC_INIT || {};
var FALLBACK_IMG = 'data:image/svg+xml,' + encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60" viewBox="0 0 60 60">' +
  '<rect width="60" height="60" fill="#efe9de"/>' +
  '<text x="30" y="34" text-anchor="middle" font-size="11" fill="#8e8b82" font-family="sans-serif">无图</text></svg>'
);

var STATE = {
  tab: 'match',            // match | pool
  account: INIT.account || 'main',
  day: '',
  areaId: INIT.areaId || 357902,
  data: null,              // overview payload
  ownAcctFilter: 'all',
  ownQuery: '',
  ownSort: 'qty7d',
  ownOnlyPool: false,
  selectedSku: '',
  // 匹配条件
  scope: 'smart',          // smart | cate3 | pinned
  tempKeywords: null,      // null 表示沿用 custom/auto
  sameSpec: false,
  onlySales: false,
  onlyOpp: false,
  includeOwnOther: false,
  scatterX: 'price',       // price | unitPrice
  matchData: null,
  matchSort: {col: 'sales7d', dir: -1},
  expandedMatchSku: '',
  // 全量榜单筛选
  poolQ: '',
  poolCate3: '',
  poolBrand: '',
  poolErp: '',
  poolChip: 'all',         // all | sales | opp | own | comp | hot
  poolSort: {col: 'sales7d', dir: -1},
  poolPage: 1,
  poolPageSize: 50,
  expandedPoolSku: '',
  // 图表实例
  charts: {},
  pollTimer: null,
  pollErrs: 0,
  toastTimer: null,
};

function $(id){ return document.getElementById(id); }
function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c];
  });
}
function fmtInt(v){
  var n = Number(v);
  if(!isFinite(n)) return '—';
  return Math.round(n).toLocaleString('zh-CN');
}
function fmtMoney(v, dec){
  if(v == null || v === '') return '—';
  var n = Number(v);
  if(!isFinite(n) || n <= 0 || n >= 999999) return '—';
  var d = dec == null ? 2 : dec;
  return '¥' + n.toLocaleString('zh-CN', {minimumFractionDigits: d, maximumFractionDigits: d});
}
function fmtDays(d){
  if(d == null || !isFinite(Number(d))) return '—';
  var n = Number(d);
  return n > 999 ? '约999+天' : ('约' + n.toFixed(n >= 100 ? 0 : 1) + '天');
}
function fmtCompact(v){
  var n = Number(v || 0);
  if(!isFinite(n)) return '—';
  if(Math.abs(n) >= 10000) return (n / 10000).toFixed(n >= 100000 ? 1 : 2) + '万';
  return Math.round(n).toLocaleString('zh-CN');
}
function fmtPct(v, showPlus){
  if(v == null || v === '') return '—';
  var n = Number(v);
  if(!isFinite(n)) return '—';
  return (showPlus && n > 0 ? '+' : '') + n.toFixed(1) + '%';
}
function fmtSpec(g){
  if(!g || g <= 0) return '—';
  if(g >= 500 && g % 250 === 0) return (g / 500) + '斤';
  if(g >= 1000 && g % 100 === 0) return (g / 1000) + 'kg';
  return g + 'g';
}
function imgTag(src, cls, alt){
  var u = src || FALLBACK_IMG;
  return '<img class="' + cls + '" src="' + esc(u) + '" alt="' + esc(alt || '') +
    '" referrerpolicy="no-referrer" loading="lazy" onerror="this.onerror=null;this.src=\'' + FALLBACK_IMG + '\'">';
}
function skuHref(sid){
  return 'https://item.jd.com/' + encodeURIComponent(String(sid || '')) + '.html';
}
function deltaHtml(d){
  if(d == null) return '';
  var n = Number(d);
  if(!isFinite(n)) return '';
  if(n > 0) return '<span class="mc-delta up">+' + fmtInt(n) + '</span>';
  if(n < 0) return '<span class="mc-delta dn">' + fmtInt(n) + '</span>';
  return '<span class="mc-delta flat">0</span>';
}
function toast(msg, ms){
  var el = $('mcToast');
  if(!el) return;
  el.textContent = msg;
  el.classList.add('show');
  if(STATE.toastTimer) clearTimeout(STATE.toastTimer);
  STATE.toastTimer = setTimeout(function(){ el.classList.remove('show'); }, ms || 2600);
}
function multiMatch(hay, query){
  var q = String(query || '').trim().toLowerCase();
  if(!q) return true;
  var h = String(hay || '').toLowerCase();
  // 「；」分隔为或（OR），「：」分隔为与（AND）
  var orGroups = q.split(/[；;]+/).map(function(s){ return s.trim(); }).filter(Boolean);
  if(!orGroups.length) return true;
  return orGroups.some(function(grp){
    var andParts = grp.split(/[：:]+/).map(function(s){ return s.trim(); }).filter(Boolean);
    return andParts.every(function(tok){ return h.indexOf(tok) >= 0; });
  });
}

function getChart(id){
  if(typeof echarts === 'undefined') return null;
  var el = $(id);
  if(!el) return null;
  var existing = echarts.getInstanceByDom(el);
  if(existing){ STATE.charts[id] = existing; return existing; }
  var ch = echarts.init(el);
  STATE.charts[id] = ch;
  return ch;
}
function resizeCharts(){
  Object.keys(STATE.charts).forEach(function(k){
    try { if(STATE.charts[k]) STATE.charts[k].resize(); } catch(e){}
  });
}
window.addEventListener('resize', resizeCharts);

/* ---------- API 请求 ---------- */
function apiJson(url, opts){
  return fetch(url, opts || {}).then(function(r){
    return r.text().then(function(t){
      var j = {};
      try { j = JSON.parse(t || '{}'); } catch(e){ j = {ok: false, error: t.slice(0, 180)}; }
      if(!r.ok && j.ok === undefined) j.ok = false;
      return j;
    });
  });
}

/* ---------- 加载总览 ---------- */
function loadOverview(keepSku){
  var url = '/api/mc-compete/overview?account=' + encodeURIComponent(STATE.account) +
    '&area_id=' + encodeURIComponent(STATE.areaId) +
    (STATE.day ? '&day=' + encodeURIComponent(STATE.day) : '');
  var meta = $('mcMetaLine');
  if(meta) meta.innerHTML = '<span>加载本地收品池快照…</span>';
  return apiJson(url).then(function(res){
    if(!res || !res.ok){
      toast('加载失败：' + (res && res.error || '未知错误'), 4000);
      return;
    }
    STATE.data = res;
    if(res.day) STATE.day = res.day;
    renderHeader();
    renderControls();
    renderOwnChips();
    renderOwnList();
    renderPoolFilters();
    renderPoolView();
    // 选定默认 SKU（优先保留原选中；否则选第一个在池自有 SKU；再否则第一个自有 SKU）
    var owns = res.ownSkus || [];
    var target = keepSku && owns.some(function(x){ return x.skuId === keepSku; }) ? keepSku : '';
    if(!target && STATE.selectedSku && owns.some(function(x){ return x.skuId === STATE.selectedSku; })){
      target = STATE.selectedSku;
    }
    if(!target && owns.length){
      var inPoolFirst = owns.find(function(x){ return x.inPool; });
      target = (inPoolFirst || owns[0]).skuId;
    }
    if(target){
      selectOwn(target, true);
    } else {
      renderEmptyMatch();
    }
    if(res.job && res.job.running){
      showProgress(res.job);
      startPolling();
    }
  }).catch(function(err){
    toast('请求异常：' + err, 4000);
  });
}

function renderHeader(){
  var d = STATE.data || {};
  var sum = d.summary || {};
  var el = $('mcMetaLine');
  if(!el) return;
  if(!sum.total){
    el.innerHTML = '<span>尚未抓取收品池快照（activityId ' + esc(d.activityId || '') + ' · 收品池 ' + esc(d.areaId || '') +
      '）</span><span class="dot"></span><span>点击右上「立即拉取最新销量」即可采集全部可报名商品近 7 天真实销量</span>';
  } else {
    var ft = (d.fetchedAt || '').replace('T', ' ').slice(0, 16);
    el.innerHTML =
      '<span>活动：<b>' + esc(d.activityTitle || '便宜包邮-长期资源位') + '</b>（池 ' + esc(d.areaId) + '）</span><span class="dot"></span>' +
      '<span>' + esc(d.shopName || d.accountLabel || '') + '</span><span class="dot"></span>' +
      '<span>共 <b>' + fmtInt(sum.total) + '</b> SKU（有销 ' + fmtInt(sum.active) + ' · 本店在池 ' + fmtInt(sum.ownInPool) + '）</span><span class="dot"></span>' +
      '<span>快照 ' + esc(d.day) + (ft ? ' · 抓取于 ' + esc(ft) : '') + '</span>' +
      (d.prevDay ? '<span class="dot"></span><span>对比基准 ' + esc(d.prevDay) + '</span>' : '');
  }
  var bMatch = $('tabBadgeMatch'), bPool = $('tabBadgePool');
  if(bMatch) bMatch.textContent = fmtInt(sum.ownTotal || 0);
  if(bPool) bPool.textContent = fmtInt(sum.total || 0);

  var banner = $('mcEmptyBanner');
  if(banner){
    banner.style.display = sum.total ? 'none' : 'flex';
  }
}

function renderControls(){
  var d = STATE.data || {};
  var accSel = $('mcAccSel');
  if(accSel){
    var opts = '<option value="all"' + (STATE.account === 'all' ? ' selected' : '') + '>全部已抓账号（合并）</option>';
    (d.accountOptions || []).forEach(function(a){
      var mark = a.hasData ? '' : '（未抓取）';
      opts += '<option value="' + esc(a.key) + '"' + (STATE.account === a.key ? ' selected' : '') + '>' +
        esc(a.label + mark) + '</option>';
    });
    accSel.innerHTML = opts;
  }
  var daySel = $('mcDaySel');
  if(daySel){
    var days = d.days || [];
    if(!days.length){
      daySel.innerHTML = '<option value="">暂无快照</option>';
      daySel.disabled = true;
    } else {
      daySel.disabled = false;
      daySel.innerHTML = days.map(function(dy){
        return '<option value="' + esc(dy) + '"' + (dy === d.day ? ' selected' : '') + '>' + esc(dy) + '</option>';
      }).join('');
    }
  }
}

/* ---------- 左侧我的商品 ---------- */
function renderOwnChips(){
  var d = STATE.data || {};
  var owns = d.ownSkus || [];
  var acctSet = [];
  owns.forEach(function(x){
    if(x.accountLabel && acctSet.indexOf(x.accountLabel) < 0) acctSet.push(x.accountLabel);
  });
  var html = '<button type="button" class="mc-chip' + (STATE.ownAcctFilter === 'all' ? ' on' : '') +
    '" onclick="MC.ownAcct(\'all\')">全部</button>';
  acctSet.forEach(function(lab){
    html += '<button type="button" class="mc-chip' + (STATE.ownAcctFilter === lab ? ' on' : '') +
      '" onclick="MC.ownAcct(\'' + esc(lab).replace(/'/g, "\\'") + '\')">' + esc(lab) + '</button>';
  });
  html += '<button type="button" class="mc-chip coral' + (STATE.ownOnlyPool ? ' on' : '') +
    '" onclick="MC.toggleOwnPool()">仅看池内</button>';
  var el = $('mcOwnChips');
  if(el) el.innerHTML = html;
}

function getFilteredOwn(){
  var owns = ((STATE.data && STATE.data.ownSkus) || []).slice();
  owns = owns.filter(function(x){
    if(STATE.ownAcctFilter !== 'all' && x.accountLabel !== STATE.ownAcctFilter) return false;
    if(STATE.ownOnlyPool && !x.inPool) return false;
    if(STATE.ownQuery){
      var hay = [x.skuId, x.skuName, x.shortName, x.accountLabel, x.poolCate3, x.poolErp].join(' ');
      if(!multiMatch(hay, STATE.ownQuery)) return false;
    }
    return true;
  });
  owns.sort(function(a, b){
    if(STATE.ownSort === 'amt7d') return (b.ownAmt7d || 0) - (a.ownAmt7d || 0);
    if(STATE.ownSort === 'pool7d') return (b.poolSales7d || -1) - (a.poolSales7d || -1);
    return (b.ownQty7d || 0) - (a.ownQty7d || 0);
  });
  return owns;
}

function renderOwnList(){
  var owns = getFilteredOwn();
  var cnt = $('mcOwnCount');
  if(cnt) cnt.textContent = owns.length + ' 款';
  var el = $('mcOwnList');
  if(!el) return;
  if(!owns.length){
    el.innerHTML = '<div style="padding:26px 14px;text-align:center;color:var(--muted);font-size:12.5px">没有符合筛选的自有商品</div>';
    return;
  }
  el.innerHTML = owns.map(function(x){
    var on = x.skuId === STATE.selectedSku ? ' on' : '';
    var salesVal = x.inPool ? x.poolSales7d : x.ownQty7d;
    var salesLb = x.inPool ? '池7日销' : '商智7日';
    var priceRef = x.poolPrice || x.ownPrice;
    return '<button type="button" class="mc-own-card' + on + '" data-own="' + esc(x.skuId) + '">' +
      imgTag(x.img, 'mc-thumb', x.shortName) +
      '<div class="mc-own-meta">' +
        '<div class="mc-own-name" title="' + esc(x.skuName) + '">' + esc(x.shortName || x.skuName) + '</div>' +
        '<div class="mc-own-sub">' +
          '<span class="mc-tag acct">' + esc(x.accountLabel) + '</span>' +
          (x.inPool ? '<span class="mc-tag pool">池内</span>' : '<span class="mc-tag out">池外</span>') +
          (x.pinnedCount ? '<span class="mc-tag pin">★' + x.pinnedCount + '</span>' : '') +
        '</div>' +
        '<div class="mc-own-nums">' +
          '<span>' + salesLb + ' <b>' + fmtInt(salesVal) + '</b></span>' +
          '<span class="p">' + fmtMoney(priceRef) + '</span>' +
        '</div>' +
      '</div></button>';
  }).join('');
}

/* ---------- 选中自有 SKU 并拉取对标 ---------- */
function selectOwn(skuId, keepFilters){
  if(!skuId) return;
  var changed = STATE.selectedSku !== skuId;
  STATE.selectedSku = String(skuId);
  if(changed && !keepFilters){
    STATE.tempKeywords = null;
    STATE.expandedMatchSku = '';
  } else if(changed){
    STATE.tempKeywords = null;
    STATE.expandedMatchSku = '';
  }
  renderOwnList();
  // 如果当前在全量榜点击“对标同类”，自动切回对标页签
  if(STATE.tab !== 'match') switchTab('match');
  fetchMatch();
}

function fetchMatch(){
  if(!STATE.selectedSku){ renderEmptyMatch(); return; }
  var q = '/api/mc-compete/match?own_sku=' + encodeURIComponent(STATE.selectedSku) +
    '&account=' + encodeURIComponent(STATE.account) +
    '&area_id=' + encodeURIComponent(STATE.areaId) +
    '&scope=' + encodeURIComponent(STATE.scope) +
    '&include_own_other=' + (STATE.includeOwnOther ? '1' : '0') +
    '&same_spec=' + (STATE.sameSpec ? '1' : '0') +
    '&only_sales=' + (STATE.onlySales ? '1' : '0') +
    '&only_opp=' + (STATE.onlyOpp ? '1' : '0');
  if(STATE.day) q += '&day=' + encodeURIComponent(STATE.day);
  if(STATE.tempKeywords !== null){
    q += '&keywords=' + encodeURIComponent(STATE.tempKeywords.join(','));
  }
  apiJson(q).then(function(res){
    if(!res || !res.ok){
      $('mcHeroBox').innerHTML = '<div style="padding:16px;color:#ffdcd6">' + esc(res && res.error || '对标数据加载失败') + '</div>';
      return;
    }
    STATE.matchData = res;
    renderHero();
    renderMatchBar();
    renderMatchCharts();
    renderMatchTable();
  }).catch(function(err){
    toast('对标计算失败：' + err, 3500);
  });
}

function renderEmptyMatch(){
  var h = $('mcHeroBox');
  if(h) h.innerHTML = '<div style="padding:20px;color:var(--muted)">请在左侧选择一款自有商品查看竞品销量对标。</div>';
}

function renderHero(){
  var d = STATE.matchData;
  if(!d) return;
  var own = d.own || {};
  var k = d.kpi || {};
  var priceRef = own.poolPrice || own.ownPrice;
  var unitTxt = own.unitPrice500g != null ? fmtMoney(own.unitPrice500g) + '/斤' : '规格未识别';
  var pvClass = k.priceVsMedianPct == null ? '' : (k.priceVsMedianPct <= 0 ? 'good' : 'bad');
  var pvText = k.priceVsMedianPct == null ? '暂无竞品均价' :
    (k.priceVsMedianPct > 0 ? '比中位贵 ' + k.priceVsMedianPct.toFixed(1) + '%' :
     k.priceVsMedianPct < 0 ? '比中位低 ' + Math.abs(k.priceVsMedianPct).toFixed(1) + '%' : '持平中位价');
  var top = k.topComp;
  var shareDesc = k.compTotalSales + k.ownSales7d > 0 ?
    '竞品总销 ' + fmtCompact(k.compTotalSales) + ' 件' : '同类暂无销量';

  $('mcHeroBox').innerHTML =
    '<div class="mc-hero-top">' +
      imgTag(own.img, 'mc-thumb-lg', own.shortName) +
      '<div class="mc-hero-info">' +
        '<a class="mc-hero-title" href="' + skuHref(own.skuId) + '" target="_blank" rel="noopener noreferrer">' +
          esc(own.skuName || own.shortName || own.skuId) + ' ↗</a>' +
        '<div class="mc-hero-meta">' +
          '<code>SKU ' + esc(own.skuId) + '</code>' +
          '<span>' + esc(own.accountLabel || '') + '</span>' +
          (own.inPool ? '<span class="mc-tag pool">已在收品池</span>' : '<span class="mc-tag out">未在当前收品池（用商智7日销对标）</span>') +
          (own.poolCate3 ? '<span>类目：' + esc(own.poolCate3) + '</span>' : '') +
          (own.poolBrand ? '<span>品牌：' + esc(own.poolBrand) + '</span>' : '') +
          (own.poolErp ? '<span>采销：' + esc(own.poolErp) + '</span>' : '') +
          '<span>规格：' + esc(fmtSpec(own.specG)) + '</span>' +
          '<span>商智7日：' + fmtInt(own.ownQty7d) + ' 件 / ' + fmtMoney(own.ownAmt7d, 0) + '</span>' +
        '</div>' +
      '</div>' +
    '</div>' +
    '<div class="mc-hero-kpis">' +
      '<div class="mc-hkpi lead">' +
        '<div class="lb">我的近 7 天销量 · 品类排名</div>' +
        '<div class="vl coral">' + fmtInt(k.ownSales7d) + ' <span class="unit">件</span></div>' +
        '<div class="sb">第 <b>' + fmtInt(k.ownRank) + '</b> / ' + fmtInt(k.totalWithOwn) + ' · ' + esc(own.salesSource || '') + '</div>' +
      '</div>' +
      '<div class="mc-hkpi">' +
        '<div class="lb">我的价格 vs 竞品中位价</div>' +
        '<div class="vl">' + fmtMoney(priceRef) + '</div>' +
        '<div class="sb">' + esc(unitTxt) + ' · <span class="' + pvClass + '">' + esc(pvText) + '</span></div>' +
      '</div>' +
      '<div class="mc-hkpi">' +
        '<div class="lb">估算同类销量份额</div>' +
        '<div class="vl">' + (k.ownSharePct != null ? k.ownSharePct.toFixed(1) + '%' : '—') + '</div>' +
        '<div class="sb">' + esc(shareDesc) + '（' + fmtInt(k.compCount) + ' 竞品）</div>' +
      '</div>' +
      '<div class="mc-hkpi">' +
        '<div class="lb">头部竞品标杆</div>' +
        '<div class="vl">' + (top ? fmtInt(top.sales7d) + ' <span class="unit">件</span>' : '—') + '</div>' +
        '<div class="sb" title="' + esc(top ? top.shortName : '') + '">' +
          (top ? esc(top.shortName.slice(0, 14)) + ' · ' + fmtMoney(top.pPrice) : '无匹配竞品') +
        '</div>' +
      '</div>' +
      '<div class="mc-hkpi">' +
        '<div class="lb">竞品价格带 · 最低门槛价</div>' +
        '<div class="vl">' + (k.medianPrice != null ? fmtMoney(k.medianPrice) : '—') + '</div>' +
        '<div class="sb">' + (k.minPrice != null ? fmtMoney(k.minPrice, 1) + ' ~ ' + fmtMoney(k.maxPrice, 1) : '—') +
          (k.minThreshold != null ? ' · 门槛 ' + fmtMoney(k.minThreshold, 1) : '') + '</div>' +
      '</div>' +
    '</div>';
}

function renderMatchBar(){
  var d = STATE.matchData;
  if(!d) return;
  var m = d.matching || {};
  var kws = m.activeKeywords || [];
  var kwHtml = kws.map(function(w){
    return '<span class="mc-kwchip">' + esc(w) +
      '<button type="button" title="移除此词" onclick="MC.rmKw(\'' + esc(w).replace(/'/g, "\\'") + '\')">×</button></span>';
  }).join('');
  if(!kwHtml) kwHtml = '<span class="mc-muted" style="font-size:12px">暂无匹配词，请手动输入</span>';

  var srcTip = m.keywordSource === 'custom' ? '已保存自定义词' :
    (m.keywordSource === 'temp' ? '临时词（可点保存记住）' : '智能提取（含同义词扩展）');

  var saveBtn = m.keywordSource === 'temp'
    ? '<button type="button" class="mc-btn mini pri" onclick="MC.saveKw()">记住词</button>' : '';
  var resetBtn = (m.keywordSource === 'custom' || m.keywordSource === 'temp')
    ? '<button type="button" class="mc-btn mini sec" onclick="MC.resetKw()">恢复自动</button>' : '';

  $('mcMatchBar').innerHTML =
    '<div class="mc-matchrow">' +
      '<span class="mc-kwlabel">匹配词：</span>' + kwHtml +
      '<span class="mc-kwadd">' +
        '<input id="mcKwInp" type="text" placeholder="+ 加词回车" onkeydown="if(event.key===\'Enter\')MC.addKw()">' +
        '<button type="button" class="mc-btn mini sec" onclick="MC.addKw()">添加</button>' +
      '</span>' +
      saveBtn + resetBtn +
      '<span class="mc-muted" style="font-size:11px;margin-left:auto">' + esc(srcTip) +
        ((m.excluded && m.excluded.length) ? ' · 已排除 ' + m.excluded.length + ' 款 <a href="javascript:void(0)" onclick="MC.clearExcluded()" style="color:var(--primary-a)">恢复</a>' : '') +
      '</span>' +
    '</div>' +
    '<div class="mc-matchrow">' +
      '<span class="mc-kwlabel">范围：</span>' +
      '<button type="button" class="mc-chip' + (STATE.scope === 'smart' ? ' on' : '') + '" onclick="MC.setScope(\'smart\')">智能匹配</button>' +
      '<button type="button" class="mc-chip' + (STATE.scope === 'cate3' ? ' on' : '') + '" onclick="MC.setScope(\'cate3\')">同三级类目</button>' +
      '<button type="button" class="mc-chip coral' + (STATE.scope === 'pinned' ? ' on' : '') + '" onclick="MC.setScope(\'pinned\')">★ 已锁定 (' + ((m.pinned || []).length) + ')</button>' +
      '<span style="width:1px;height:16px;background:var(--hair);margin:0 4px"></span>' +
      '<button type="button" class="mc-chip' + (STATE.onlySales ? ' on' : '') + '" onclick="MC.toggleFlag(\'onlySales\')">只看有销量</button>' +
      '<button type="button" class="mc-chip' + (STATE.onlyOpp ? ' on' : '') + '" onclick="MC.toggleFlag(\'onlyOpp\')">仅看机会商品</button>' +
      '<button type="button" class="mc-chip' + (STATE.sameSpec ? ' on' : '') + '" onclick="MC.toggleFlag(\'sameSpec\')">同规格 ±30%</button>' +
      '<button type="button" class="mc-chip' + (STATE.includeOwnOther ? ' on' : '') + '" onclick="MC.toggleFlag(\'includeOwnOther\')">显示本店其他SKU</button>' +
    '</div>';
}

/* ---------- 双 ECharts 对标图表 ---------- */
function renderMatchCharts(){
  var d = STATE.matchData;
  if(!d) return;
  renderScatterChart(d);
  renderTopBarChart(d);
}

function renderScatterChart(d){
  var ch = getChart('mcScatter');
  if(!ch) return;
  var xMode = STATE.scatterX; // price | unitPrice
  var k = d.kpi || {};
  var rawPts = d.scatter || [];
  var compPts = [], oppPts = [], ownOtherPts = [], selfPts = [];
  rawPts.forEach(function(p){
    var xv = xMode === 'unitPrice' ? p.unitPrice : p.price;
    if(xv == null || !isFinite(Number(xv))) return;
    var item = {
      value: [Number(xv), Number(p.sales7d || 0), Number(p.gmv7d || 0)],
      raw: p,
    };
    if(p.isSelf) selfPts.push(item);
    else if(p.isOwnOther) ownOtherPts.push(item);
    else if(p.opportunity) oppPts.push(item);
    else compPts.push(item);
  });

  var medX = xMode === 'unitPrice' ? k.medianUnitPrice : k.medianPrice;
  var medY = k.medianSales;
  var maxGmv = Math.max.apply(null, rawPts.map(function(p){ return Number(p.gmv7d || 0); }).concat([100]));
  function symSize(val){
    var g = Number(val[2] || 0);
    return Math.max(9, Math.min(34, 8 + Math.sqrt(g / maxGmv) * 26));
  }
  var markLines = [];
  if(medX != null) markLines.push({
    xAxis: medX, name: '中位价',
    lineStyle: {color: '#a09d96', type: 'dashed', width: 1},
    label: {position: 'insideEndTop', distance: 4, formatter: function(p){ return '中位¥' + Number(p.value).toFixed(1); }}
  });
  if(medY != null && medY > 0) markLines.push({
    yAxis: medY, name: '有销中位',
    lineStyle: {color: '#a09d96', type: 'dashed', width: 1},
    label: {position: 'insideEndTop', distance: 4, formatter: function(p){ return '中位' + Math.round(p.value) + '件'; }}
  });

  var xUnitLabel = xMode === 'unitPrice' ? '折合元/斤' : '京东价 (元)';
  ch.setOption({
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'item',
      backgroundColor: '#181715',
      borderColor: '#3d3d3a',
      textStyle: {color: '#faf9f5', fontSize: 12},
      formatter: function(params){
        var p = params.data && params.data.raw;
        if(!p) return '';
        var tag = p.isSelf ? '【我的SKU】' : (p.isOwnOther ? '【本店其他】' : (p.opportunity ? '【机会商品】' : '竞品'));
        return '<b>' + esc(tag + ' ' + p.name) + '</b><br>' +
          'SKU：' + esc(p.skuId) + (p.brand ? ' · ' + esc(p.brand) : '') + '<br>' +
          '近7天销量：<b>' + fmtInt(p.sales7d) + '</b> 件<br>' +
          '京东价：' + fmtMoney(p.price) + (p.unitPrice != null ? '（' + fmtMoney(p.unitPrice) + '/斤）' : '') + '<br>' +
          '估算7日GMV：' + fmtMoney(p.gmv7d, 0);
      }
    },
    legend: {
      top: 0, right: 0, itemWidth: 10, itemHeight: 10,
      textStyle: {color: '#6c6a64', fontSize: 11},
      data: ['我的SKU', '竞品', '机会竞品', '本店其他']
    },
    grid: {left: 50, right: 22, top: 44, bottom: 40},
    xAxis: {
      type: 'value', name: xUnitLabel, nameLocation: 'middle', nameGap: 24,
      nameTextStyle: {color: '#6c6a64', fontSize: 11},
      axisLabel: {color: '#6c6a64', fontSize: 11, formatter: function(v){ return '¥' + v; }},
      splitLine: {lineStyle: {color: '#ebe6df'}},
      scale: true,
    },
    yAxis: {
      type: 'value', name: '近7天销量',
      nameTextStyle: {color: '#6c6a64', fontSize: 11, padding: [0, 0, 0, 12]},
      axisLabel: {color: '#6c6a64', fontSize: 11},
      splitLine: {lineStyle: {color: '#ebe6df'}},
    },
    series: [
      {
        name: '竞品', type: 'scatter', data: compPts, symbolSize: symSize,
        itemStyle: {color: 'rgba(24,23,21,.56)', borderColor: '#faf9f5', borderWidth: 1},
        markLine: markLines.length ? {silent: true, symbol: 'none', label: {fontSize: 10, color: '#6c6a64'}, data: markLines} : undefined,
      },
      {
        name: '机会竞品', type: 'scatter', data: oppPts, symbolSize: symSize,
        itemStyle: {color: 'rgba(212,160,23,.78)', borderColor: '#fff', borderWidth: 1},
      },
      {
        name: '本店其他', type: 'scatter', data: ownOtherPts, symbolSize: symSize,
        itemStyle: {color: 'rgba(93,184,166,.78)', borderColor: '#fff', borderWidth: 1},
      },
      {
        name: '我的SKU', type: 'scatter', data: selfPts, symbol: 'pin', symbolSize: 34, z: 20,
        itemStyle: {color: '#cc785c', borderColor: '#fff', borderWidth: 1.5},
      },
    ],
  }, true);
}

function renderTopBarChart(d){
  var ch = getChart('mcTopBar');
  if(!ch) return;
  var bars = (d.topBar || []).slice().reverse();
  if(!bars.length){
    ch.clear();
    return;
  }
  ch.setOption({
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis', axisPointer: {type: 'shadow'},
      backgroundColor: '#181715', borderColor: '#3d3d3a',
      textStyle: {color: '#faf9f5', fontSize: 12},
      formatter: function(list){
        var it = list && list[0] && list[0].data && list[0].data.raw;
        if(!it) return '';
        return '<b>' + esc(it.name) + '</b><br>' +
          'SKU：' + esc(it.skuId) + (it.brand ? ' · ' + esc(it.brand) : '') + '<br>' +
          '近7天销量：<b>' + fmtInt(it.sales7d) + '</b> 件<br>' +
          '京东价：' + fmtMoney(it.price) + (it.unitPrice != null ? '（' + fmtMoney(it.unitPrice) + '/斤）' : '');
      }
    },
    grid: {left: 148, right: 54, top: 14, bottom: 26},
    xAxis: {
      type: 'value',
      axisLabel: {color: '#6c6a64', fontSize: 11},
      splitLine: {lineStyle: {color: '#ebe6df'}},
    },
    yAxis: {
      type: 'category',
      data: bars.map(function(b){ return b.name.length > 11 ? b.name.slice(0, 11) + '…' : b.name; }),
      axisLabel: {color: '#3d3d3a', fontSize: 11},
      axisTick: {show: false},
      axisLine: {lineStyle: {color: '#e6dfd8'}},
    },
    series: [{
      type: 'bar',
      barMaxWidth: 18,
      data: bars.map(function(b){
        return {
          value: b.sales7d,
          raw: b,
          itemStyle: {
            borderRadius: [0, 5, 5, 0],
            color: b.isSelf ? '#cc785c' : (b.isOwnOther ? '#5db8a6' : '#2f2d29'),
          }
        };
      }),
      label: {
        show: true, position: 'right', fontSize: 11, color: '#3d3d3a',
        formatter: function(p){ return fmtInt(p.value); }
      }
    }],
  }, true);
}

/* ---------- 竞品明细对比表 ---------- */
function sortItems(arr, sortCfg){
  var col = sortCfg.col, dir = sortCfg.dir;
  return arr.slice().sort(function(a, b){
    if(a.isPinned && !b.isPinned) return -1;
    if(!a.isPinned && b.isPinned) return 1;
    var va = a[col], vb = b[col];
    if(va == null && vb == null) return 0;
    if(va == null) return 1;
    if(vb == null) return -1;
    if(typeof va === 'string' || typeof vb === 'string'){
      return String(va).localeCompare(String(vb), 'zh-CN') * dir;
    }
    return (Number(va) - Number(vb)) * dir;
  });
}

function renderMatchTable(){
  var d = STATE.matchData;
  var el = $('mcMatchTbl');
  var cnt = $('mcMatchCnt');
  if(!d || !el) return;
  var own = d.own || {};
  var compItems = d.items || [];
  var ownPriceRef = own.poolPrice || own.ownPrice;
  var ownSalesEff = Number(own.effectiveSales7d != null ? own.effectiveSales7d : ((d.kpi && d.kpi.ownSales7d) || 0));
  var mergedRows = compItems.slice();
  if(own.skuId){
    mergedRows.push({
      skuId: String(own.skuId),
      spuId: String(own.skuId),
      skuName: own.skuName || own.shortName || String(own.skuId),
      shortName: own.shortName || String(own.skuId),
      img: own.img || '',
      brand: own.poolBrand || '',
      cate3: own.poolCate3 || '',
      erp: own.poolErp || '',
      pPrice: ownPriceRef,
      minPrice: own.poolMinPrice,
      lowPrice30d: own.poolLow30d,
      stock: own.poolStock,
      stockDays: (own.poolStock != null && ownSalesEff > 0) ? Math.round(own.poolStock / (ownSalesEff / 7) * 10) / 10 : null,
      specG: own.specG,
      unitPrice500g: own.unitPrice500g,
      sales7d: ownSalesEff,
      estGmv7d: (ownPriceRef && ownSalesEff > 0) ? Math.round(ownPriceRef * ownSalesEff * 100) / 100 : 0,
      salesDelta: own.salesDelta != null ? own.salesDelta : null,
      priceDelta: own.priceDelta != null ? own.priceDelta : null,
      opportunity: !!own.poolOpportunity,
      appliedStatus: own.poolAppliedStatus || 0,
      appliedReason: own.poolAppliedReason || '',
      appliedSupplier: own.poolAppliedSupplier || '',
      priceDiff: 0,
      priceDiffPct: 0,
      isSelf: true,
      isOwnOther: false,
      isPinned: false,
      ownAccount: own.accountLabel || '本店',
      matchedTerms: ['当前选中我的SKU'],
      history: own.history || [],
    });
  }
  var rows = sortItems(mergedRows, STATE.matchSort);
  if(cnt){
    cnt.textContent = own.skuId
      ? ('含我的SKU 共 ' + rows.length + ' 款（' + compItems.length + ' 竞品）')
      : ('匹配 ' + rows.length + ' 款');
  }
  if(!compItems.length && !own.skuId){
    el.innerHTML = '<div style="padding:36px 20px;text-align:center;color:var(--muted);font-size:13px">' +
      '当前条件下暂无匹配竞品。可以尝试：<b>放宽筛选条件</b>、<b>点击「同三级类目」</b>，或在上方添加更宽泛的匹配词。</div>';
    return;
  }
  var maxSales = Math.max.apply(null, rows.map(function(r){ return Number(r.sales7d || 0); }).concat([1]));
  var th = function(col, label, cls){
    var arrow = STATE.matchSort.col === col ? (STATE.matchSort.dir < 0 ? ' ↓' : ' ↑') : '';
    return '<th class="sort ' + (cls || '') + '" onclick="MC.sortMatch(\'' + col + '\')">' + esc(label) + arrow + '</th>';
  };
  var html = '<table class="mc-tbl"><thead><tr>' +
    '<th>#</th><th>操作</th><th>商品 SKU</th>' +
    th('sales7d', '7日销量', 'num') +
    th('estGmv7d', '7日GMV', 'num') +
    th('pPrice', '京东价/斤价', 'num') +
    th('priceDiffPct', '价差', 'num') +
    th('minPrice', '门槛/30日低', 'num') +
    th('stock', '库存', 'num') +
    '<th>采销/状态</th>' +
    '</tr></thead><tbody>';

  rows.forEach(function(r, idx){
    var rank = idx + 1;
    var rCls = r.isSelf ? 'self' : (rank === 1 ? 'r1' : (rank === 2 ? 'r2' : (rank === 3 ? 'r3' : '')));
    var rowCls = 'mc-row' + (r.isSelf ? ' selfrow' : '') + (r.isPinned ? ' pinned' : '') + (r.isOwnOther ? ' ownrow' : '');
    var pctW = Math.max(2, Math.round(Number(r.sales7d || 0) / maxSales * 100));
    var diffHtml = '—';
    if(r.isSelf){
      diffHtml = '<span class="mc-tag pin">基准</span>';
    } else if(r.priceDiffPct != null){
      var dCls = r.priceDiffPct < 0 ? 'mc-neg' : (r.priceDiffPct > 0 ? 'mc-pos' : 'mc-muted');
      diffHtml = '<span class="' + dCls + '">' + fmtPct(r.priceDiffPct, true) + '</span>' +
        '<div style="font-size:10.5px;color:var(--muted2)">' + (r.priceDiff > 0 ? '+' : '') + r.priceDiff.toFixed(2) + '</div>';
    }
    var statusBadge = r.isSelf && !own.inPool
      ? '<span class="mc-tag out">池外</span>'
      : (r.appliedStatus === 1
        ? '<span class="mc-tag rep" title="' + esc(r.appliedReason || '') + '">已提报</span>'
        : '<span class="mc-tag ok">可报名</span>');
    var opCell = r.isSelf
      ? '<span class="mc-tag self">★ 我的</span>'
      : ('<button type="button" class="mc-actbtn' + (r.isPinned ? ' on' : '') + '" title="' + (r.isPinned ? '取消锁定' : '锁定为核心竞品') +
          '" onclick="MC.customAct(\'' + (r.isPinned ? 'unpin' : 'pin') + '\',\'' + esc(r.skuId) + '\')">★</button> ' +
         '<button type="button" class="mc-actbtn del" title="排除误匹配" ' +
          'onclick="MC.customAct(\'exclude\',\'' + esc(r.skuId) + '\')">×</button>');
    html += '<tr class="' + rowCls + '" data-expand="' + esc(r.skuId) + '">' +
      '<td><span class="mc-rank ' + rCls + '">' + rank + '</span></td>' +
      '<td style="white-space:nowrap" onclick="event.stopPropagation()">' + opCell + '</td>' +
      '<td><div class="mc-prodcell">' + imgTag(r.img, 'mc-thumb-sm', r.shortName) +
        '<div style="min-width:0">' +
          '<a class="nm" href="' + skuHref(r.skuId) + '" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()" title="' + esc(r.skuName) + '">' +
            (r.isSelf ? '★ ' : '') + esc(r.skuName || r.shortName) + '</a>' +
          '<div class="meta">' +
            '<span class="mc-muted" style="font-family:var(--mono);font-size:10.5px">' + esc(r.skuId) + '</span>' +
            (r.isSelf ? '<span class="mc-tag self">我的SKU · 第' + rank + '名</span>' : '') +
            (r.brand ? '<span class="mc-tag acct">' + esc(r.brand) + '</span>' : '') +
            (r.opportunity ? '<span class="mc-tag opp">机会商品</span>' : '') +
            (r.isOwnOther ? '<span class="mc-tag own">本店:' + esc(r.ownAccount) + '</span>' : '') +
            (r.appliedSupplier ? '<span class="mc-tag sup" title="已报名供应商">' + esc(r.appliedSupplier) + '</span>' : '') +
          '</div></div></div></td>' +
      '<td class="num"><b style="color:' + (r.isSelf ? '#b85334' : 'var(--ink)') + ';font-size:13px">' + fmtInt(r.sales7d) + '</b>' + deltaHtml(r.salesDelta) +
        '<div class="mc-salesbar' + (r.isSelf ? ' self' : '') + '"><i style="width:' + pctW + '%"></i></div></td>' +
      '<td class="num">' + fmtMoney(r.estGmv7d, 0) + '</td>' +
      '<td class="num"><b>' + fmtMoney(r.pPrice) + '</b>' +
        '<div style="font-size:10.5px;color:var(--muted2)">' +
        (r.unitPrice500g != null ? fmtMoney(r.unitPrice500g) + '/斤' : fmtSpec(r.specG)) + '</div></td>' +
      '<td class="num">' + diffHtml + '</td>' +
      '<td class="num">' + fmtMoney(r.minPrice) +
        '<div style="font-size:10.5px;color:var(--muted2)">30日 ' + fmtMoney(r.lowPrice30d) + '</div></td>' +
      '<td class="num">' + (r.stock != null ? fmtCompact(r.stock) : '—') +
        '<div style="font-size:10.5px;color:var(--muted2)">' + (r.stockDays != null ? fmtDays(r.stockDays) : '—') + '</div></td>' +
      '<td style="white-space:nowrap;font-size:11px;color:var(--muted)">' + esc(r.erp || '—') +
        '<div style="margin-top:3px">' + statusBadge + '</div></td>' +
    '</tr>';
    if(STATE.expandedMatchSku === r.skuId){
      html += '<tr class="mc-detail-row"><td colspan="10">' +
        '<div class="mc-detail-grid">' +
          '<div class="mc-detail-box">' +
            '<div><b>' + (r.isSelf ? '数据说明：' : '命中词：') + '</b>' + esc(r.isSelf ? (own.salesSource || '当前选中我的SKU') : ((r.matchedTerms || []).join('、') || '—')) + '</div>' +
            '<div><b>SPU 编号：</b>' + esc(r.spuId || '—') + '　<b>规格识别：</b>' + esc(fmtSpec(r.specG)) + '</div>' +
            (r.appliedSupplier ? '<div><b>已报名供应商：</b>' + esc(r.appliedSupplier) + '</div>' : '') +
            '<div><b>提报状态说明：</b>' + esc(r.appliedReason || (r.isSelf && !own.inPool ? '未在当前收品池内' : '当前场次可正常提报')) + '</div>' +
          '</div>' +
          '<div><div class="mc-mini-chart" id="mcMini_' + esc(r.skuId) + '"></div></div>' +
        '</div></td></tr>';
    }
  });
  html += '</tbody></table>';
  el.innerHTML = html;

  if(STATE.expandedMatchSku){
    var expRow = rows.find(function(x){ return x.skuId === STATE.expandedMatchSku; });
    if(expRow) renderMiniHistory('mcMini_' + expRow.skuId, expRow.history || []);
  }
}

function renderMiniHistory(domId, hist){
  var el = $(domId);
  if(!el || typeof echarts === 'undefined') return;
  if(!hist || hist.length < 1){
    el.innerHTML = '<div style="padding:36px 10px;text-align:center;color:var(--muted2);font-size:11.5px">暂无多日历史快照，连续抓取几天后自动呈现趋势曲线</div>';
    return;
  }
  var ch = echarts.init(el);
  ch.setOption({
    grid: {left: 36, right: 36, top: 18, bottom: 22},
    tooltip: {trigger: 'axis', backgroundColor: '#181715', textStyle: {color: '#faf9f5', fontSize: 11}},
    xAxis: {type: 'category', data: hist.map(function(h){ return h.day.slice(5); }),
            axisLabel: {fontSize: 10, color: '#6c6a64'}},
    yAxis: [
      {type: 'value', name: '销量', nameTextStyle: {fontSize: 10, color: '#6c6a64'},
       axisLabel: {fontSize: 10, color: '#6c6a64'}, splitLine: {lineStyle: {color: '#ebe6df'}}},
      {type: 'value', name: '价', nameTextStyle: {fontSize: 10, color: '#cc785c'},
       axisLabel: {fontSize: 10, color: '#cc785c'}, splitLine: {show: false}, scale: true},
    ],
    series: [
      {name: '近7天销量', type: 'bar', barMaxWidth: 18, itemStyle: {color: '#2f2d29', borderRadius: [3,3,0,0]},
       data: hist.map(function(h){ return h.sales7d; })},
      {name: '京东价', type: 'line', yAxisIndex: 1, smooth: true, itemStyle: {color: '#cc785c'},
       data: hist.map(function(h){ return h.pPrice; })},
    ]
  });
}

/* ---------- 页签 2：收品池全量榜单 ---------- */
function renderPoolFilters(){
  var d = STATE.data || {};
  var fillSel = function(id, label, list){
    var sel = $(id);
    if(!sel) return;
    var cur = id === 'mcPoolCate' ? STATE.poolCate3 : (id === 'mcPoolBrand' ? STATE.poolBrand : STATE.poolErp);
    sel.innerHTML = '<option value="">' + label + '</option>' + (list || []).map(function(x){
      return '<option value="' + esc(x.name) + '"' + (cur === x.name ? ' selected' : '') + '>' +
        esc(x.name) + '（' + x.count + ' / ' + fmtCompact(x.sales7d) + '件）</option>';
    }).join('');
  };
  fillSel('mcPoolCate', '全部三级类目', d.categories);
  fillSel('mcPoolBrand', '全部品牌', (d.brands || []).slice(0, 60));
  fillSel('mcPoolErp', '全部采销', (d.erps || []).slice(0, 80));
}

function getFilteredPool(){
  var items = ((STATE.data && STATE.data.items) || []).filter(function(r){
    if(STATE.poolCate3 && (r.cate3 || '未分类') !== STATE.poolCate3) return false;
    if(STATE.poolBrand && (r.brand || '未知品牌') !== STATE.poolBrand) return false;
    if(STATE.poolErp && (r.erp || '未知') !== STATE.poolErp) return false;
    if(STATE.poolChip === 'sales' && !(r.sales7d > 0)) return false;
    if(STATE.poolChip === 'opp' && !r.opportunity) return false;
    if(STATE.poolChip === 'own' && !r.isOwn) return false;
    if(STATE.poolChip === 'comp' && r.isOwn) return false;
    if(STATE.poolChip === 'hot' && !(r.sales7d >= 100)) return false;
    if(STATE.poolQ){
      var hay = [r.skuId, r.spuId, r.skuName, r.brand, r.cate3, r.erp, r.appliedSupplier].join(' ');
      if(!multiMatch(hay, STATE.poolQ)) return false;
    }
    return true;
  });
  return sortItems(items, STATE.poolSort);
}

function renderPoolView(){
  var d = STATE.data || {};
  var sum = d.summary || {};
  var k6 = $('mcPoolKpis');
  if(k6){
    k6.innerHTML =
      '<div class="mc-kpi"><div class="lb">收品池总 SKU</div><div class="vl">' + fmtInt(sum.total) + '</div><div class="sb">官方总数 ' + fmtInt(sum.realTotalCnt) + '</div></div>' +
      '<div class="mc-kpi"><div class="lb">近 7 天有销 SKU</div><div class="vl">' + fmtInt(sum.active) + '</div><div class="sb">动销率 ' + (sum.total ? (sum.active / sum.total * 100).toFixed(1) + '%' : '—') + '</div></div>' +
      '<div class="mc-kpi"><div class="lb">近 7 天总销量</div><div class="vl coral">' + fmtCompact(sum.sales7d) + '</div><div class="sb">件（全池累计）</div></div>' +
      '<div class="mc-kpi"><div class="lb">估算 7 日总 GMV</div><div class="vl">' + fmtCompact(sum.estGmv7d) + '</div><div class="sb">元（京东价 × 销量）</div></div>' +
      '<div class="mc-kpi"><div class="lb">推荐机会商品</div><div class="vl">' + fmtInt(sum.opportunity) + '</div><div class="sb">平台流量加权款</div></div>' +
      '<div class="mc-kpi"><div class="lb">本店在池 SKU</div><div class="vl">' + fmtInt(sum.ownInPool) + '</div><div class="sb">共 ' + fmtInt(sum.ownTotal) + ' 款近30天活跃</div></div>';
  }
  renderPoolCharts();
  renderPoolTable();
}

function renderPoolCharts(){
  var d = STATE.data || {};
  var cates = (d.categories || []).slice(0, 12).reverse();
  var ch1 = getChart('mcPoolCateChart');
  if(ch1 && cates.length){
    ch1.setOption({
      grid: {left: 112, right: 56, top: 12, bottom: 24},
      tooltip: {trigger: 'axis', axisPointer: {type: 'shadow'},
                backgroundColor: '#181715', textStyle: {color: '#faf9f5', fontSize: 12}},
      xAxis: {type: 'value', axisLabel: {fontSize: 10.5, color: '#6c6a64'}, splitLine: {lineStyle: {color: '#ebe6df'}}},
      yAxis: {type: 'category', data: cates.map(function(c){ return c.name; }),
              axisLabel: {fontSize: 11, color: '#3d3d3a'}, axisTick: {show: false}},
      series: [{
        type: 'bar', barMaxWidth: 18,
        data: cates.map(function(c){
          return {
            value: c.sales7d,
            itemStyle: {borderRadius: [0,5,5,0], color: STATE.poolCate3 === c.name ? '#cc785c' : '#2f2d29'},
          };
        }),
        label: {show: true, position: 'right', fontSize: 10.5, color: '#3d3d3a', formatter: function(p){ return fmtInt(p.value); }}
      }]
    }, true);
    ch1.off('click');
    ch1.on('click', function(params){
      if(!params || !params.name) return;
      STATE.poolCate3 = STATE.poolCate3 === params.name ? '' : params.name;
      STATE.poolPage = 1;
      renderPoolFilters();
      renderPoolCharts();
      renderPoolTable();
    });
  }
  var brs = (d.brands || []).slice(0, 10).reverse();
  var ch2 = getChart('mcPoolBrandChart');
  if(ch2 && brs.length){
    ch2.setOption({
      grid: {left: 112, right: 56, top: 12, bottom: 24},
      tooltip: {trigger: 'axis', axisPointer: {type: 'shadow'},
                backgroundColor: '#181715', textStyle: {color: '#faf9f5', fontSize: 12}},
      xAxis: {type: 'value', axisLabel: {fontSize: 10.5, color: '#6c6a64'}, splitLine: {lineStyle: {color: '#ebe6df'}}},
      yAxis: {type: 'category', data: brs.map(function(b){ return b.name.length > 8 ? b.name.slice(0, 8) + '…' : b.name; }),
              axisLabel: {fontSize: 11, color: '#3d3d3a'}, axisTick: {show: false}},
      series: [{
        type: 'bar', barMaxWidth: 18,
        data: brs.map(function(b){
          return {
            value: b.sales7d,
            itemStyle: {borderRadius: [0,5,5,0], color: STATE.poolBrand === b.name ? '#cc785c' : '#5db8a6'},
          };
        }),
        label: {show: true, position: 'right', fontSize: 10.5, color: '#3d3d3a', formatter: function(p){ return fmtInt(p.value); }}
      }]
    }, true);
  }
}

function renderPoolTable(){
  var all = getFilteredPool();
  var total = all.length;
  var ps = STATE.poolPageSize;
  var maxP = Math.max(1, Math.ceil(total / ps));
  if(STATE.poolPage > maxP) STATE.poolPage = maxP;
  var start = (STATE.poolPage - 1) * ps;
  var pageRows = all.slice(start, start + ps);
  var maxSales = Math.max.apply(null, all.slice(0, 30).map(function(r){ return Number(r.sales7d || 0); }).concat([1]));

  var el = $('mcPoolTbl');
  var cnt = $('mcPoolCount');
  if(cnt) cnt.textContent = '筛选出 ' + fmtInt(total) + ' 条';
  if(!el) return;
  if(!pageRows.length){
    el.innerHTML = '<div style="padding:36px 20px;text-align:center;color:var(--muted);font-size:13px">暂无匹配的收品池商品</div>';
    $('mcPoolPager').innerHTML = '';
    return;
  }
  var th = function(col, label, cls){
    var arrow = STATE.poolSort.col === col ? (STATE.poolSort.dir < 0 ? ' ↓' : ' ↑') : '';
    return '<th class="sort ' + (cls || '') + '" onclick="MC.sortPool(\'' + col + '\')">' + esc(label) + arrow + '</th>';
  };
  var html = '<table class="mc-tbl"><thead><tr>' +
    '<th>#</th><th>商品 SKU</th>' +
    th('sales7d', '近7天销量', 'num') +
    th('estGmv7d', '估算7日GMV', 'num') +
    th('pPrice', '京东价 / 斤价', 'num') +
    th('minPrice', '门槛 / 30天低', 'num') +
    th('stock', '库存 / 可售天', 'num') +
    '<th>采销 / 三级类目</th><th>报名状态</th><th>操作</th>' +
    '</tr></thead><tbody>';

  pageRows.forEach(function(r, i){
    var rank = start + i + 1;
    var rCls = rank === 1 ? 'r1' : (rank === 2 ? 'r2' : (rank === 3 ? 'r3' : ''));
    var pctW = Math.max(2, Math.round(Number(r.sales7d || 0) / maxSales * 100));
    var statusBadge = r.appliedStatus === 1
      ? '<span class="mc-tag rep" title="' + esc(r.appliedReason || '') + '">已提报</span>'
      : '<span class="mc-tag ok">可报名</span>';
    html += '<tr class="mc-row' + (r.isOwn ? ' ownrow' : '') + '">' +
      '<td><span class="mc-rank ' + rCls + '">' + rank + '</span></td>' +
      '<td><div class="mc-prodcell">' + imgTag(r.img, 'mc-thumb-sm', r.shortName) +
        '<div style="min-width:0">' +
          '<a class="nm" href="' + skuHref(r.skuId) + '" target="_blank" rel="noopener noreferrer" title="' + esc(r.skuName) + '">' + esc(r.skuName || r.shortName) + '</a>' +
          '<div class="meta">' +
            '<span class="mc-muted" style="font-family:var(--mono);font-size:10.5px">' + esc(r.skuId) + '</span>' +
            (r.isOwn ? '<span class="mc-tag own">本店:' + esc(r.ownAccount) + '</span>' : '') +
            (r.brand ? '<span class="mc-tag acct">' + esc(r.brand) + '</span>' : '') +
            (r.opportunity ? '<span class="mc-tag opp">机会</span>' : '') +
            (r.appliedSupplier ? '<span class="mc-tag sup">' + esc(r.appliedSupplier) + '</span>' : '') +
          '</div></div></div></td>' +
      '<td class="num"><b style="color:var(--ink)">' + fmtInt(r.sales7d) + '</b>' + deltaHtml(r.salesDelta) +
        '<div class="mc-salesbar"><i style="width:' + pctW + '%"></i></div></td>' +
      '<td class="num">' + fmtMoney(r.estGmv7d, 0) + '</td>' +
      '<td class="num"><b>' + fmtMoney(r.pPrice) + '</b><div style="font-size:10.5px;color:var(--muted2)">' +
        (r.unitPrice500g != null ? fmtMoney(r.unitPrice500g) + '/斤' : fmtSpec(r.specG)) + '</div></td>' +
      '<td class="num">' + fmtMoney(r.minPrice) + '<div style="font-size:10.5px;color:var(--muted2)">30天 ' + fmtMoney(r.lowPrice30d) + '</div></td>' +
      '<td class="num">' + fmtInt(r.stock) + '<div style="font-size:10.5px;color:var(--muted2)">' + fmtDays(r.stockDays) + '</div></td>' +
      '<td style="white-space:nowrap;font-size:11.5px;color:var(--muted)">' + esc(r.erp || '—') +
        '<div style="font-size:10.5px;color:var(--muted2)">' + esc(r.cate3 || '') + '</div></td>' +
      '<td>' + statusBadge + '</td>' +
      '<td><button type="button" class="mc-btn mini sec" onclick="MC.selectOwn(\'' + esc(r.skuId) + '\')">对标同类</button></td>' +
    '</tr>';
  });
  html += '</tbody></table>';
  el.innerHTML = html;

  $('mcPoolPager').innerHTML =
    '<span>第 ' + STATE.poolPage + ' / ' + maxP + ' 页 · 共 ' + fmtInt(total) + ' 条</span>' +
    '<div class="btns">' +
      '<button type="button" class="mc-btn mini sec" ' + (STATE.poolPage <= 1 ? 'disabled' : '') + ' onclick="MC.poolGo(1)">首页</button>' +
      '<button type="button" class="mc-btn mini sec" ' + (STATE.poolPage <= 1 ? 'disabled' : '') + ' onclick="MC.poolGo(' + (STATE.poolPage - 1) + ')">上一页</button>' +
      '<button type="button" class="mc-btn mini sec" ' + (STATE.poolPage >= maxP ? 'disabled' : '') + ' onclick="MC.poolGo(' + (STATE.poolPage + 1) + ')">下一页</button>' +
      '<button type="button" class="mc-btn mini sec" ' + (STATE.poolPage >= maxP ? 'disabled' : '') + ' onclick="MC.poolGo(' + maxP + ')">末页</button>' +
    '</div>';
}

/* ---------- 抓取与轮询（容忍服务重启） ---------- */
function showProgress(st){
  var box = $('mcProgress');
  var btn = $('mcRunBtn');
  var cbtn = $('mcCancelBtn');
  if(!box) return;
  if(st.running){
    box.classList.add('show');
    box.classList.remove('err');
    $('mcProgMsg').textContent = st.progress || '正在抓取营销中心收品池…';
    var pct = st.total > 0 ? Math.min(95, Math.round((st.done / st.total) * 100) + 12) : 20;
    $('mcProgBar').style.width = pct + '%';
    if(btn){ btn.disabled = true; btn.textContent = '抓取中…'; }
    if(cbtn) cbtn.style.display = 'inline-flex';
  } else {
    if(btn){ btn.disabled = false; btn.textContent = '立即拉取最新销量'; }
    if(cbtn) cbtn.style.display = 'none';
    if(st.error){
      box.classList.add('show', 'err');
      $('mcProgMsg').textContent = st.progress || ('抓取失败：' + st.error);
      $('mcProgBar').style.width = '100%';
    } else if(st.progress){
      box.classList.add('show');
      box.classList.remove('err');
      $('mcProgMsg').textContent = st.progress;
      $('mcProgBar').style.width = '100%';
      setTimeout(function(){ if(!STATE.pollTimer) box.classList.remove('show'); }, 6000);
    } else {
      box.classList.remove('show');
    }
  }
}

function startPolling(){
  if(STATE.pollTimer) clearInterval(STATE.pollTimer);
  STATE.pollErrs = 0;
  STATE.pollTimer = setInterval(function(){
    apiJson('/api/mc-compete/status').then(function(st){
      STATE.pollErrs = 0;
      showProgress(st);
      if(!st.running){
        clearInterval(STATE.pollTimer);
        STATE.pollTimer = null;
        if(!st.error && !st.cancelled){
          toast('抓取完成，正在刷新视图…');
          STATE.day = '';
          loadOverview(STATE.selectedSku);
        }
      }
    }).catch(function(){
      STATE.pollErrs++;
      if(STATE.pollErrs >= 8){
        clearInterval(STATE.pollTimer);
        STATE.pollTimer = null;
        showProgress({running: false, error: '连接中断，请刷新页面查看最新状态'});
      }
    });
  }, 1800);
}

function runFetch(){
  var targetAcc = STATE.account === 'all' ? '' : STATE.account;
  var body = targetAcc ? {accounts: [targetAcc]} : {};
  apiJson('/api/mc-compete/run', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  }).then(function(res){
    if(!res.ok){
      toast(res.error || '启动失败', 3500);
      return;
    }
    showProgress({running: true, progress: '任务已启动，正在连接京东营销中心…', done: 0, total: (res.accounts || []).length || 1});
    startPolling();
  }).catch(function(err){
    toast('启动失败：' + err, 3500);
  });
}

function cancelFetch(){
  apiJson('/api/mc-compete/cancel', {method: 'POST'}).then(function(res){
    toast(res.message || '已发送取消请求');
  });
}

/* ---------- 配置弹窗 ---------- */
function openCfg(){
  apiJson('/api/mc-compete/config').then(function(res){
    if(!res.ok){ toast('读取配置失败'); return; }
    var c = res.config || {};
    $('cfgUrl').value = c.sourceUrl || '';
    $('cfgActId').value = c.activityId || '';
    $('cfgAreaId').value = c.areaId || '';
    $('cfgStartTime').value = c.startTime || '00:00:00';
    $('cfgDuration').value = c.duration || '7天';
    var enabled = c.accounts || [];
    $('cfgAccts').innerHTML = (res.accounts || []).map(function(a){
      var chk = enabled.indexOf(a.key) >= 0 ? ' checked' : '';
      return '<label><input type="checkbox" name="cfgAcc" value="' + esc(a.key) + '"' + chk + '> ' + esc(a.label) + '</label>';
    }).join('');
    $('mcCfgModal').classList.add('show');
  });
}
function closeCfg(){ $('mcCfgModal').classList.remove('show'); }
function saveCfg(){
  var accs = Array.prototype.slice.call(document.querySelectorAll('input[name="cfgAcc"]:checked'))
    .map(function(el){ return el.value; });
  var payload = {
    sourceUrl: $('cfgUrl').value.trim(),
    activityId: Number($('cfgActId').value || 0) || undefined,
    areaId: Number($('cfgAreaId').value || 0) || undefined,
    startTime: $('cfgStartTime').value,
    duration: $('cfgDuration').value,
    accounts: accs,
  };
  apiJson('/api/mc-compete/config', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  }).then(function(res){
    if(!res.ok){ toast(res.error || '保存失败', 3500); return; }
    STATE.areaId = res.config.areaId;
    STATE.day = '';
    closeCfg();
    toast('配置已保存（池 ' + STATE.areaId + '）');
    loadOverview(STATE.selectedSku);
  });
}
function parseUrlPreview(){
  var u = ($('cfgUrl').value || '').trim();
  var m1 = u.match(/\/detail\/(\d+)/) || u.match(/activityId=(\d+)/);
  var m2 = u.match(/areaId=(\d+)/);
  if(m1) $('cfgActId').value = m1[1];
  if(m2) $('cfgAreaId').value = m2[1];
}

/* ---------- 页签与交互 ---------- */
function switchTab(t){
  STATE.tab = t;
  document.querySelectorAll('.mc-tab').forEach(function(b){
    b.classList.toggle('on', b.getAttribute('data-tab') === t);
  });
  document.querySelectorAll('.mc-pane').forEach(function(p){
    p.classList.toggle('on', p.getAttribute('data-pane') === t);
  });
  setTimeout(resizeCharts, 60);
}

function exportCurrent(){
  var url = '/api/mc-compete/export?account=' + encodeURIComponent(STATE.account) +
    '&area_id=' + encodeURIComponent(STATE.areaId) +
    (STATE.day ? '&day=' + encodeURIComponent(STATE.day) : '');
  if(STATE.tab === 'match' && STATE.selectedSku){
    url += '&mode=match&own_sku=' + encodeURIComponent(STATE.selectedSku) +
      '&scope=' + encodeURIComponent(STATE.scope) +
      '&include_own_other=' + (STATE.includeOwnOther ? '1' : '0') +
      '&same_spec=' + (STATE.sameSpec ? '1' : '0') +
      '&only_sales=' + (STATE.onlySales ? '1' : '0') +
      '&only_opp=' + (STATE.onlyOpp ? '1' : '0');
    if(STATE.tempKeywords !== null){
      url += '&keywords=' + encodeURIComponent(STATE.tempKeywords.join(','));
    }
  } else {
    url += '&mode=pool';
  }
  window.location.href = url;
}

function customAct(action, compSku){
  if(!STATE.selectedSku) return;
  apiJson('/api/mc-compete/custom', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({own_sku: STATE.selectedSku, action: action, comp_sku: compSku}),
  }).then(function(res){
    if(!res.ok){ toast(res.error || '操作失败'); return; }
    var mapMsg = {pin: '已锁定为核心竞品 ★', unpin: '已取消锁定', exclude: '已排除该商品', clear_keywords: '已恢复自动匹配词'};
    toast(mapMsg[action] || '已更新');
    // 更新左侧 pinnedCount 角标
    var ownItem = (STATE.data && STATE.data.ownSkus || []).find(function(x){ return x.skuId === STATE.selectedSku; });
    if(ownItem && res.custom) ownItem.pinnedCount = (res.custom.pinned || []).length;
    renderOwnList();
    fetchMatch();
  });
}

function clearExcluded(){
  if(!STATE.matchData || !STATE.matchData.matching) return;
  var ex = (STATE.matchData.matching.excluded || []).slice();
  Promise.all(ex.map(function(sid){
    return apiJson('/api/mc-compete/custom', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({own_sku: STATE.selectedSku, action: 'unexclude', comp_sku: sid}),
    });
  })).then(function(){
    toast('已恢复全部被排除商品');
    fetchMatch();
  });
}

function addKw(){
  var inp = $('mcKwInp');
  var val = inp ? inp.value.trim() : '';
  if(!val) return;
  var cur = (STATE.matchData && STATE.matchData.matching && STATE.matchData.matching.activeKeywords || []).slice();
  if(cur.indexOf(val) < 0) cur.push(val);
  STATE.tempKeywords = cur;
  STATE.scope = 'smart';
  fetchMatch();
}
function rmKw(w){
  var cur = (STATE.matchData && STATE.matchData.matching && STATE.matchData.matching.activeKeywords || []).slice();
  STATE.tempKeywords = cur.filter(function(x){ return x !== w; });
  fetchMatch();
}
function saveKw(){
  var cur = (STATE.matchData && STATE.matchData.matching && STATE.matchData.matching.activeKeywords || []).slice();
  apiJson('/api/mc-compete/custom', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({own_sku: STATE.selectedSku, action: 'set_keywords', keywords: cur}),
  }).then(function(res){
    if(res.ok){ STATE.tempKeywords = null; toast('已保存自定义匹配词'); fetchMatch(); }
  });
}
function resetKw(){
  STATE.tempKeywords = null;
  apiJson('/api/mc-compete/custom', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({own_sku: STATE.selectedSku, action: 'clear_keywords'}),
  }).then(function(){
    toast('已恢复自动提取匹配词');
    fetchMatch();
  });
}

/* ---------- 绑定静态 DOM 事件 ---------- */
function bindEvents(){
  var ownList = $('mcOwnList');
  if(ownList){
    ownList.addEventListener('click', function(ev){
      var btn = ev.target.closest ? ev.target.closest('[data-own]') : null;
      if(btn) selectOwn(btn.getAttribute('data-own'));
    });
  }
  var mTbl = $('mcMatchTbl');
  if(mTbl){
    mTbl.addEventListener('click', function(ev){
      var tr = ev.target.closest ? ev.target.closest('tr[data-expand]') : null;
      if(!tr) return;
      var sid = tr.getAttribute('data-expand');
      STATE.expandedMatchSku = STATE.expandedMatchSku === sid ? '' : sid;
      renderMatchTable();
    });
  }
  var accSel = $('mcAccSel');
  if(accSel) accSel.addEventListener('change', function(){
    STATE.account = accSel.value; STATE.day = ''; loadOverview(STATE.selectedSku);
  });
  var daySel = $('mcDaySel');
  if(daySel) daySel.addEventListener('change', function(){
    STATE.day = daySel.value; loadOverview(STATE.selectedSku);
  });
  var ownQ = $('mcOwnQ');
  if(ownQ) ownQ.addEventListener('input', function(){ STATE.ownQuery = ownQ.value.trim(); renderOwnList(); });
  var ownS = $('mcOwnSort');
  if(ownS) ownS.addEventListener('change', function(){ STATE.ownSort = ownS.value; renderOwnList(); });

  var poolQ = $('mcPoolQ');
  if(poolQ) poolQ.addEventListener('input', function(){ STATE.poolQ = poolQ.value.trim(); STATE.poolPage = 1; renderPoolTable(); });
  var pc = $('mcPoolCate');
  if(pc) pc.addEventListener('change', function(){ STATE.poolCate3 = pc.value; STATE.poolPage = 1; renderPoolCharts(); renderPoolTable(); });
  var pb = $('mcPoolBrand');
  if(pb) pb.addEventListener('change', function(){ STATE.poolBrand = pb.value; STATE.poolPage = 1; renderPoolCharts(); renderPoolTable(); });
  var pe = $('mcPoolErp');
  if(pe) pe.addEventListener('change', function(){ STATE.poolErp = pe.value; STATE.poolPage = 1; renderPoolTable(); });
}

/* ---------- 暴露命名空间 ---------- */
window.MC = {
  state: STATE,
  tab: switchTab,
  reload: function(){ loadOverview(STATE.selectedSku); },
  runFetch: runFetch,
  cancelFetch: cancelFetch,
  exportCurrent: exportCurrent,
  openCfg: openCfg,
  closeCfg: closeCfg,
  saveCfg: saveCfg,
  parseUrlPreview: parseUrlPreview,
  ownAcct: function(lab){ STATE.ownAcctFilter = lab; renderOwnChips(); renderOwnList(); },
  toggleOwnPool: function(){ STATE.ownOnlyPool = !STATE.ownOnlyPool; renderOwnChips(); renderOwnList(); },
  selectOwn: selectOwn,
  setScope: function(sc){ STATE.scope = sc; fetchMatch(); },
  toggleFlag: function(k){ STATE[k] = !STATE[k]; fetchMatch(); },
  setScatterX: function(m){
    STATE.scatterX = m;
    document.querySelectorAll('[data-sx]').forEach(function(b){ b.classList.toggle('on', b.getAttribute('data-sx') === m); });
    if(STATE.matchData) renderScatterChart(STATE.matchData);
  },
  sortMatch: function(col){
    if(STATE.matchSort.col === col) STATE.matchSort.dir *= -1;
    else { STATE.matchSort.col = col; STATE.matchSort.dir = col === 'pPrice' ? 1 : -1; }
    renderMatchTable();
  },
  sortPool: function(col){
    if(STATE.poolSort.col === col) STATE.poolSort.dir *= -1;
    else { STATE.poolSort.col = col; STATE.poolSort.dir = col === 'pPrice' ? 1 : -1; }
    STATE.poolPage = 1;
    renderPoolTable();
  },
  poolChip: function(c, btn){
    STATE.poolChip = c; STATE.poolPage = 1;
    document.querySelectorAll('[data-pchip]').forEach(function(b){ b.classList.toggle('on', b === btn); });
    renderPoolTable();
  },
  poolGo: function(p){ STATE.poolPage = p; renderPoolTable(); },
  customAct: customAct,
  clearExcluded: clearExcluded,
  addKw: addKw,
  rmKw: rmKw,
  saveKw: saveKw,
  resetKw: resetKw,
};

bindEvents();
loadOverview();
})();
"""


def render_page(query_params: dict, dash_css: str) -> str:
    cfg = mc_compete.get_config()
    acc = str((query_params or {}).get("account") or cfg["defaultAccount"] or "main")
    area_id = cfg["areaId"]
    if (query_params or {}).get("area_id") and str(query_params["area_id"]).isdigit():
        area_id = int(query_params["area_id"])
    init = {"account": acc, "areaId": area_id, "activityId": cfg["activityId"]}

    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>竞品销量分析台 · 京东广告运营</title>
<style>{dash_css}</style><style>{report2.UI_CSS}</style><style>{MC_CSS}</style>
{_echarts_src()}
</head><body>
{report2.navtop("/compete-sales")}

<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}竞品情报</div>
  <h1>竞品销量分析台</h1>
  <div class="metaline" id="mcMetaLine"><span>加载本地收品池快照…</span></div>
  <div class="actions">
    <a class="btn ghost mini" href="/price">SKU前台价 →</a>
    <a class="btn ghost mini" href="/profit">月度利润 →</a>
    <button type="button" class="btn ghost mini" onclick="MC.openCfg()">⚙ 抓取配置</button>
  </div>
</div></header>

<div class="mc-stickybar"><div class="mc-bar-inner">
  <div class="mc-tabs" role="tablist">
    <button type="button" class="mc-tab on" data-tab="match" onclick="MC.tab('match')">
      我的SKU竞品对标 <span class="pill" id="tabBadgeMatch">—</span>
    </button>
    <button type="button" class="mc-tab" data-tab="pool" onclick="MC.tab('pool')">
      收品池全量榜单 <span class="pill" id="tabBadgePool">—</span>
    </button>
  </div>
  <label class="mc-ctrl">收品池账号
    <select id="mcAccSel"><option value="{_e(acc)}">加载中…</option></select>
  </label>
  <label class="mc-ctrl">快照日期
    <select id="mcDaySel"><option value="">—</option></select>
  </label>
  <span class="mc-spacer"></span>
  <button type="button" class="mc-btn danger mini" id="mcCancelBtn" style="display:none" onclick="MC.cancelFetch()">■ 取消</button>
  <button type="button" class="mc-btn pri" id="mcRunBtn" onclick="MC.runFetch()">立即拉取最新销量</button>
  <button type="button" class="mc-btn sec" onclick="MC.exportCurrent()">导出 Excel</button>
</div></div>

<div class="wrap">
  <div class="mc-progress" id="mcProgress">
    <div class="mc-spinner"></div>
    <div class="mc-pmsg" id="mcProgMsg">准备抓取…</div>
    <div class="mc-pbar"><i id="mcProgBar" style="width:12%"></i></div>
  </div>

  <div class="mc-empty-banner" id="mcEmptyBanner" style="display:none;margin-top:16px">
    <div>
      <h3>还没有营销中心收品池销量快照</h3>
      <p>点击右侧按钮，系统会自动通过已登录账号进入「便宜包邮-长期资源位」收品池（池 {_e(area_id)}），<br>
      安全拉取全部可报名商品的 <b>近 7 天真实销量、京东价、门槛价、30 天最低价、库存、采销与提报状态</b> 并缓存到本地。</p>
    </div>
    <button type="button" class="mc-btn pri" onclick="MC.runFetch()">立即拉取收品池数据</button>
  </div>

  <!-- 页签 1：我的SKU竞品对标 -->
  <div class="mc-pane on" data-pane="match">
    <div class="mc-split">
      <aside class="mc-aside">
        <div class="mc-aside-head">
          <div class="mc-aside-title">
            <b>我的商品</b><span id="mcOwnCount">0 款</span>
          </div>
          <input class="mc-search" id="mcOwnQ" type="text" placeholder="搜索 SKU / 商品名 / 类目…">
          <div class="mc-chiprow" id="mcOwnChips"></div>
        </div>
        <div class="mc-aside-sort">
          <span>选择一款查看竞品对标</span>
          <select id="mcOwnSort">
            <option value="qty7d">按商智7日销</option>
            <option value="amt7d">按商智7日额</option>
            <option value="pool7d">按池内7日销</option>
          </select>
        </div>
        <div class="mc-aside-list" id="mcOwnList"></div>
      </aside>

      <main class="mc-stage">
        <section class="mc-hero" id="mcHeroBox">
          <div style="padding:20px;color:var(--muted)">加载中…</div>
        </section>

        <section class="mc-matchbar" id="mcMatchBar"></section>

        <section class="mc-charts">
          <div class="mc-card">
            <div class="mc-card-head">
              <h3>价格 × 销量 竞品象限 <small>气泡大小 = 估算7日GMV · 虚线 = 中位基准</small></h3>
              <span style="display:inline-flex;gap:4px">
                <button type="button" class="mc-chip on" data-sx="price" onclick="MC.setScatterX('price')">京东价</button>
                <button type="button" class="mc-chip" data-sx="unitPrice" onclick="MC.setScatterX('unitPrice')">元/斤</button>
              </span>
            </div>
            <div class="mc-chart" id="mcScatter"></div>
          </div>
          <div class="mc-card">
            <div class="mc-card-head">
              <h3>TOP 10 竞品销量对比 <small>珊瑚色为当前选中我的 SKU</small></h3>
            </div>
            <div class="mc-chart" id="mcTopBar"></div>
          </div>
        </section>

        <section class="mc-card">
          <div class="mc-card-head">
            <h3>竞品明细对比 <small>点击行展开提报周期与历史快照曲线 · ★ 锁定核心竞品</small></h3>
            <span class="mc-muted" id="mcMatchCnt" style="font-size:12px;font-family:var(--mono)"></span>
          </div>
          <div class="mc-tbl-wrap" id="mcMatchTbl"></div>
        </section>
      </main>
    </div>
  </div>

  <!-- 页签 2：收品池全量榜单 -->
  <div class="mc-pane" data-pane="pool">
    <div class="mc-kpi6" id="mcPoolKpis"></div>

    <details class="mc-card mc-fold" open style="margin-bottom:14px">
      <summary><span class="chev">▶</span> 类目与品牌销量分布 <span class="mc-muted" style="font-weight:400;font-size:12px">点击左侧柱条直接筛选对应三级类目</span></summary>
      <div class="mc-charts" style="margin-top:12px">
        <div class="mc-card" style="box-shadow:none;background:var(--canvas)">
          <div class="mc-card-head"><h3>三级类目销量 TOP 12</h3></div>
          <div class="mc-chart" id="mcPoolCateChart" style="height:270px"></div>
        </div>
        <div class="mc-card" style="box-shadow:none;background:var(--canvas)">
          <div class="mc-card-head"><h3>品牌销量 TOP 10</h3></div>
          <div class="mc-chart" id="mcPoolBrandChart" style="height:270px"></div>
        </div>
      </div>
    </details>

    <div class="mc-card">
      <div class="mc-matchrow" style="margin-bottom:10px">
        <input id="mcPoolQ" type="text" placeholder="搜索 SKU / 商品名 / 品牌 / 采销 / 供应商（；或  ：与）"
               style="min-width:290px;flex:1;max-width:420px;padding:7px 11px;border-radius:9px;border:1px solid var(--hair);font-size:12.5px">
        <select id="mcPoolCate" style="padding:6px 9px;border-radius:8px;border:1px solid var(--hair);font-size:12.5px"></select>
        <select id="mcPoolBrand" style="padding:6px 9px;border-radius:8px;border:1px solid var(--hair);font-size:12.5px"></select>
        <select id="mcPoolErp" style="padding:6px 9px;border-radius:8px;border:1px solid var(--hair);font-size:12.5px"></select>
      </div>
      <div class="mc-matchrow" style="margin-bottom:12px">
        <button type="button" class="mc-chip on" data-pchip="all" onclick="MC.poolChip('all',this)">全部</button>
        <button type="button" class="mc-chip" data-pchip="sales" onclick="MC.poolChip('sales',this)">只看有销量</button>
        <button type="button" class="mc-chip" data-pchip="hot" onclick="MC.poolChip('hot',this)">爆品 ≥100件</button>
        <button type="button" class="mc-chip" data-pchip="opp" onclick="MC.poolChip('opp',this)">机会商品</button>
        <button type="button" class="mc-chip" data-pchip="own" onclick="MC.poolChip('own',this)">本店 SKU</button>
        <button type="button" class="mc-chip" data-pchip="comp" onclick="MC.poolChip('comp',this)">竞品 SKU</button>
        <span class="mc-muted" id="mcPoolCount" style="margin-left:auto;font-size:12px;font-family:var(--mono)"></span>
      </div>
      <div class="mc-tbl-wrap" id="mcPoolTbl"></div>
      <div class="mc-pager" id="mcPoolPager"></div>
    </div>
  </div>
</div>

<!-- 抓取配置弹窗 -->
<div class="mc-modal-mask" id="mcCfgModal" onclick="if(event.target===this)MC.closeCfg()">
  <div class="mc-modal">
    <div class="mc-modal-head">
      <h3>营销中心收品池 · 抓取配置</h3>
      <button type="button" class="mc-actbtn" onclick="MC.closeCfg()">×</button>
    </div>
    <div class="mc-modal-body">
      <div class="mc-field">
        <label>活动详情链接（粘贴后自动解析活动 ID 与收品池编号）</label>
        <textarea id="cfgUrl" placeholder="https://mc.jd.com/shopAdmin/industry/detail/101682440?areaId=357902&activityId=101682440&tabType=2"
                  oninput="MC.parseUrlPreview()"></textarea>
      </div>
      <div class="mc-row2">
        <div class="mc-field">
          <label>活动 ID (activityId)</label>
          <input type="number" id="cfgActId">
        </div>
        <div class="mc-field">
          <label>收品池编号 (areaId)</label>
          <input type="number" id="cfgAreaId">
        </div>
      </div>
      <div class="mc-row2">
        <div class="mc-field">
          <label>促销开始时间</label>
          <select id="cfgStartTime">
            <option value="00:00:00">00:00:00</option>
            <option value="10:00:00">10:00:00</option>
            <option value="20:00:00">20:00:00</option>
            <option value="22:00:00">22:00:00</option>
          </select>
        </div>
        <div class="mc-field">
          <label>促销时长</label>
          <select id="cfgDuration">
            <option value="1天">1天</option>
            <option value="7天">7天</option>
            <option value="15天">15天</option>
            <option value="30天">30天</option>
            <option value="60天">60天</option>
          </select>
        </div>
      </div>
      <div class="mc-field">
        <label>默认抓取账号</label>
        <div class="mc-acct-checks" id="cfgAccts"></div>
        <div class="hint">抓取时只会安全关闭协议弹窗并读取可报名商品列表，<b>绝不会点击授权确认或提交报名</b>。</div>
      </div>
    </div>
    <div class="mc-modal-foot">
      <button type="button" class="mc-btn sec" onclick="MC.closeCfg()">取消</button>
      <button type="button" class="mc-btn pri" onclick="MC.saveCfg()">保存配置</button>
    </div>
  </div>
</div>

<div class="mc-toast" id="mcToast"></div>
<script>window.MC_INIT = {json.dumps(init, ensure_ascii=False)};</script>
<script>{MC_JS}</script>
</body></html>"""
