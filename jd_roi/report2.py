# -*- coding: utf-8 -*-
"""新版可视化报告：跨账号 · 按 SKU 交叉 · 调整操作复盘。

自包含 HTML（内联 ECharts），6 个页签：
  总结 / 商品ROI / 调整复盘 / 计划明细 / 搜索词诊断 / 行动清单
"""
from __future__ import annotations

import html as _html
import json
import sys
from datetime import date as _date, timedelta as _timedelta
from pathlib import Path

from . import config, settings

ASSETS = Path(__file__).resolve().parent / "assets" / "echarts.min.js"

# 品牌符号：放射状尖刺（Anthropic 风格），用于导航与页头的品牌标记
SPIKE_SVG = (
    '<svg class="spike" viewBox="0 0 24 24" aria-hidden="true">'
    '<g stroke="currentColor" stroke-width="2.5" stroke-linecap="round" fill="none">'
    '<path d="M12 2.6v18.8M2.6 12h18.8M5.4 5.4l13.2 13.2M18.6 5.4L5.4 18.6"/>'
    '</g></svg>'
)

_NAV_ITEMS = [("/", "控制台"),
              ("分析报表", [("/report", "区间报表"), ("/vs", "史上最强vs现代最强"),
                            ("/gmv-spend", "成交额与花费")]),
              ("/ai", "AI 分析台"),
              ("广告情况", [("/paycomm", "CPS花费"), ("/paycomm/spend", "京准通花费"),
                           ("/cashflow", "广告费流水"),
                           ("/profit", "月度利润"), ("/maobao", "毛保诊断")]),
              ("/price", "SKU前台价"), ("/pop", "pop店订单"), ("/activity", "团长活动")]


def navtop(active: str = "", right: str = "") -> str:
    """全站统一顶栏：品牌符号 + 主导航 + 右侧插槽。"""
    parts = []
    for key, label in _NAV_ITEMS:
        if isinstance(label, list):
            on = " on" if any(h == active for h, _ in label) else ""
            items = "".join(
                f'<a class="navdrop-a{" on" if h == active else ""}" href="{h}">{t}</a>'
                for h, t in label)
            parts.append(
                f'<div class="navgroup"><span class="nava navgroup-btn{on}" tabindex="0" '
                f'role="button" aria-haspopup="true">{key}'
                f'<svg class="navcaret" viewBox="0 0 12 12" aria-hidden="true">'
                f'<path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" '
                f'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></span>'
                f'<div class="navdrop" role="menu">{items}</div></div>')
        else:
            parts.append(f'<a class="nava{" on" if key == active else ""}" href="{key}">{label}</a>')
    links = "".join(parts)
    return (
        f'<nav class="navtop"><div class="wrap">'
        f'<a class="brand" href="/">{SPIKE_SVG}'
        f'<span>京东广告运营<small>AD ROI CONSOLE</small></span></a>'
        f'<div class="navlinks">{links}</div>'
        f'<div class="navspacer"></div>{right}'
        f'</div></nav>'
    )


CSS = """/* ============================================================================
   设计系统 · Claude 风（奶油画布 × 珊瑚 × 深墨）
   参考：Anthropic Claude 官网视觉语言 —— 暖色奶油底、衬线标题、珊瑚主色、
   深色产品面板。三态表面交替：cream → cream-card → dark-panel。
   ============================================================================ */
:root{
  --canvas:#faf9f5; --soft:#f5f0e8; --surface-card:#efe9de; --cream:#e8e0d2;
  --ink:#141413; --body:#3d3d3a; --strong:#252523; --muted:#6c6a64; --muted2:#8e8b82;
  --hair:#e6dfd8; --hair2:#ebe6df;
  --primary:#cc785c; --primary-a:#a9583e; --primary-dim:#e6dfd8; --on-primary:#ffffff;
  --dark:#181715; --dark-elev:#252320; --dark-soft:#1f1e1b; --on-dark:#faf9f5; --on-dark-soft:#a09d96;
  --green:#5db872; --greenbg:#e8f2ea; --greenink:#3e7d55;
  --amber:#d4a017; --amberbg:#f6efda; --amberink:#8a6a1e;
  --red:#c64545; --redbg:#f6e6e3; --redink:#a5382f;
  --teal:#5db8a6; --tealbg:#e4f1ee; --tealink:#3d7d72;
  /* 兼容旧别名 */
  --bg:var(--canvas); --card:#faf9f5; --sub:var(--muted); --line:var(--hair);
  --blue:var(--primary); --bluebg:#f4e9e3; --purple:var(--teal);
  --r-sm:8px; --r-md:12px; --r-lg:16px;
  --serif:"Palatino Linotype","Iowan Old Style",Palatino,"Book Antiqua",Georgia,
    "Songti SC","Noto Serif SC","Source Han Serif SC","SimSun",serif;
  --sans:"Inter",-apple-system,BlinkMacSystemFont,"PingFang SC","HarmonyOS Sans SC",
    "Microsoft YaHei","Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --shadow-soft:0 1px 2px rgba(20,20,19,.04), 0 10px 28px rgba(20,20,19,.05);
  --shadow-lift:0 2px 6px rgba(20,20,19,.05), 0 16px 40px rgba(20,20,19,.09);
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--canvas);color:var(--body);font-family:var(--sans);
  font-size:14px;line-height:1.65;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
.wrap{max-width:1480px;margin:0 auto;padding:0 24px 72px}
::selection{background:rgba(204,120,92,.22)}
/* 品牌尖刺符号：默认小尺寸，按场景微调（不给 SVG 设尺寸会撑满容器） */
.spike{width:16px;height:16px;flex:none;display:inline-block;vertical-align:-2px;color:var(--primary)}

/* ---------------------------------------------------------------- 顶部导航 */
.navtop{position:sticky;top:0;z-index:70;background:rgba(250,249,245,.88);
  -webkit-backdrop-filter:saturate(170%) blur(14px);backdrop-filter:saturate(170%) blur(14px);
  border-bottom:1px solid var(--hair)}
.navtop .wrap{display:flex;align-items:center;gap:14px;height:62px;padding-top:0;padding-bottom:0}
.brand{display:inline-flex;align-items:center;gap:9px;text-decoration:none;color:var(--ink);
  font-weight:600;font-size:15px;letter-spacing:-.2px;white-space:nowrap}
.brand .spike{width:18px;height:18px;color:var(--ink);vertical-align:0}
.brand small{display:block;font-size:10.5px;font-weight:500;color:var(--muted2);letter-spacing:1.4px;
  text-transform:uppercase;line-height:1.1}
.navlinks{display:flex;align-items:center;gap:2px;margin-left:10px;flex-wrap:wrap}
.nava{padding:7px 13px;border-radius:var(--r-sm);color:var(--muted);font-size:13.5px;font-weight:500;
  text-decoration:none;transition:background .15s,color .15s;white-space:nowrap}
.nava:hover{background:var(--soft);color:var(--ink)}
.nava.on{background:var(--surface-card);color:var(--ink);font-weight:600}
/* 导航二级菜单（广告情况） */
.navgroup{position:relative;display:flex;align-items:center}
.navgroup-btn{display:inline-flex;align-items:center;gap:4px;cursor:default}
.navcaret{width:11px;height:11px;flex:none;transition:transform .18s}
.navgroup:hover .navcaret,.navgroup:focus-within .navcaret{transform:rotate(180deg)}
.navdrop{position:absolute;top:100%;left:0;min-width:168px;padding:6px;display:none;z-index:80;
  background:var(--canvas);border:1px solid var(--hair);border-radius:var(--r-md);
  box-shadow:var(--shadow-lift)}
.navgroup:hover .navdrop,.navgroup:focus-within .navdrop{display:block}
.navdrop-a{display:block;padding:8px 12px;border-radius:var(--r-sm);color:var(--muted);
  font-size:13.5px;font-weight:500;text-decoration:none;white-space:nowrap;
  transition:background .15s,color .15s}
.navdrop-a:hover{background:var(--soft);color:var(--ink)}
.navdrop-a.on{background:var(--surface-card);color:var(--ink);font-weight:600}
.navspacer{margin-left:auto}
.navpill{display:inline-flex;align-items:center;gap:6px;padding:5px 12px;border-radius:9999px;
  background:var(--surface-card);color:var(--strong);font-size:12px;font-weight:600}
.navpill i{width:7px;height:7px;border-radius:50%;background:var(--green);display:block}

/* ---------------------------------------------------------------- 页头 */
header.top{background:var(--soft);border-bottom:1px solid var(--hair);color:var(--ink);
  padding:30px 0 0;margin-bottom:26px}
header.top .wrap{padding-bottom:0}
h1{margin:0 0 10px;font-size:38px;font-weight:400;font-family:var(--serif);letter-spacing:-1px;
  line-height:1.12;color:var(--ink);display:flex;align-items:center;gap:12px;flex-wrap:wrap}
h1 .spike{width:26px;height:26px;flex:none;color:var(--primary)}
.metaline{color:var(--muted);font-size:13px;line-height:1.7;display:flex;flex-wrap:wrap;gap:6px 14px;
  align-items:center}
.metaline .dot{width:3px;height:3px;border-radius:50%;background:var(--muted2);display:inline-block}
.eyebrow{font-size:11.5px;font-weight:600;letter-spacing:1.6px;text-transform:uppercase;color:var(--primary);
  margin-bottom:8px;display:flex;align-items:center;gap:8px}
.eyebrow .spike{width:13px;height:13px;vertical-align:0}

/* 页头（新版：紧凑、编辑感） */
.pagehead{padding:26px 0 0}
.pagehead h1{font-size:34px}
.pagehead .actions{display:flex;gap:9px;flex-wrap:wrap;align-items:center;margin-top:14px}

/* ---------------------------------------------------------------- 页签 */
.tabs{display:flex;gap:4px;margin-top:22px;flex-wrap:wrap;padding-bottom:0}
.tab{padding:9px 16px;border-radius:var(--r-sm);background:transparent;color:var(--muted);
  cursor:pointer;font-weight:500;font-size:13.5px;border:1px solid transparent;user-select:none;
  transition:background .15s,color .15s}
.tab:hover{background:var(--cream);color:var(--ink)}
.tab.active{background:var(--canvas);color:var(--ink);font-weight:600;
  border-color:var(--hair);box-shadow:0 1px 0 rgba(20,20,19,.03)}
section.page{display:none}
section.page.active{display:block;animation:fadeup .28s ease}
@keyframes fadeup{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}

/* ---------------------------------------------------------------- 卡片 */
.card{background:var(--canvas);border:1px solid var(--hair);border-radius:var(--r-lg);
  padding:24px 26px;margin-bottom:18px}
.card.tight{padding:18px 20px}
.card.dark{background:var(--dark);border-color:var(--dark);color:var(--on-dark)}
.card.dark h2,.card.dark h3{color:var(--on-dark)}
.card.dark .hint{color:var(--on-dark-soft)}
.card h2{margin:0 0 6px;font-size:22px;font-weight:400;font-family:var(--serif);letter-spacing:-.4px;
  color:var(--ink);display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.card h2 .tagline{font-size:12px;font-weight:500;color:var(--muted);font-family:var(--sans);letter-spacing:0;
  background:var(--soft);border:1px solid var(--hair);padding:2px 9px;border-radius:9999px}
.card h3{margin:20px 0 8px;font-size:16px;font-weight:600;color:var(--strong)}
.hint{color:var(--muted);font-size:12.5px;margin:2px 0 14px;line-height:1.7}
.grid{display:grid;gap:14px}
.g2{grid-template-columns:repeat(2,minmax(0,1fr))}
.g3{grid-template-columns:repeat(3,minmax(0,1fr))}
.g4{grid-template-columns:repeat(4,minmax(0,1fr))}
@media(max-width:1180px){.g4{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:1100px){.g3{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:760px){.g2,.g3,.g4{grid-template-columns:1fr}}

/* ---------------------------------------------------------------- KPI */
.kpi{background:var(--surface-card);border:1px solid var(--hair);border-radius:var(--r-md);
  padding:18px 20px;display:flex;flex-direction:column;gap:6px;min-height:112px;
  transition:box-shadow .18s,border-color .18s,transform .18s}
.kpi .lbl{font-size:11.5px;font-weight:600;color:var(--muted);letter-spacing:.4px;line-height:1.5}
.kpi .val{font-size:27px;font-weight:400;font-family:var(--serif);color:var(--ink);
  font-variant-numeric:tabular-nums;letter-spacing:-.7px;line-height:1.2}
.kpi .sub{font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums;line-height:1.55}
.kpi.hero{background:var(--canvas);border-color:var(--hair)}
.kpi.click{cursor:pointer}
.kpi.click:hover{border-color:var(--primary);box-shadow:var(--shadow-soft);transform:translateY(-1px)}
.up{color:var(--greenink)} .down{color:var(--redink)} .flat{color:var(--muted)}
.delta{display:inline-block;font-weight:600;font-variant-numeric:tabular-nums}
.delta.up{color:var(--greenink)} .delta.down{color:var(--redink)}

/* ---------------------------------------------------------------- 徽标 */
.badge{display:inline-block;padding:3px 11px;border-radius:9999px;font-size:12px;font-weight:600;
  white-space:nowrap;line-height:1.5}
.b-grow,.b-ok{background:var(--greenbg);color:var(--greenink)}
.b-opt,.b-warn{background:var(--amberbg);color:var(--amberink)}
.b-stop,.b-bad{background:var(--redbg);color:var(--redink)}
.b-idle{background:var(--surface-card);color:var(--muted)}
.b-info{background:var(--bluebg);color:var(--primary-a)}
.b-vio{background:var(--tealbg);color:var(--tealink)}

/* ---------------------------------------------------------------- 表格 */
table{width:100%;border-collapse:separate;border-spacing:0;font-size:13px}
th,td{padding:9px 11px;border-bottom:1px solid var(--hair);text-align:right;vertical-align:middle}
th{background:var(--soft);font-weight:600;color:var(--strong);position:sticky;top:0;z-index:2;
  cursor:pointer;white-space:nowrap;font-size:12px;letter-spacing:.2px}
th.noSort{cursor:default}
th:hover{background:var(--cream)}
.sortmark{font-size:10px;color:var(--muted2);margin-left:2px}
td.l,th.l{text-align:left}
td.mono,th.mono{font-variant-numeric:tabular-nums;font-family:var(--mono)}
tbody tr:hover{background:var(--soft)}
.tblwrap{overflow:auto;max-height:720px;border:1px solid var(--hair);border-radius:var(--r-md);background:var(--canvas)}
.tblwrap.short{max-height:460px}
.bars{display:flex;align-items:flex-end;gap:2px;height:26px}
.bars i{width:5px;border-radius:1.5px;background:var(--muted2);display:block}
.bars i.hi{background:var(--green)} .bars i.lo{background:var(--red)}

/* ---------------------------------------------------------------- 商品单元 */
.prod{display:flex;align-items:center;gap:10px;min-width:250px;text-align:left}
.prod img{width:38px;height:38px;border-radius:var(--r-sm);object-fit:cover;background:var(--soft);flex:none;
  border:1px solid var(--hair)}
.prod .nm{font-weight:600;font-size:12.5px;line-height:1.4;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.prod .sid{font-size:11px;color:var(--muted);font-family:var(--mono)}

/* ---------------------------------------------------------------- 图表 */
.chart{width:100%;height:330px}
.chart.tall{height:430px}

/* ---------------------------------------------------------------- 控件 */
.btn{display:inline-flex;align-items:center;gap:7px;background:var(--primary);color:var(--on-primary);
  border:1px solid var(--primary);border-radius:var(--r-sm);padding:9px 17px;font-weight:500;cursor:pointer;
  font-size:13px;text-decoration:none;line-height:1.2;transition:background .15s,border-color .15s,box-shadow .15s}
.btn:hover{background:var(--primary-a);border-color:var(--primary-a)}
.btn.sec{background:var(--canvas);color:var(--ink);border-color:var(--hair)}
.btn.sec:hover{background:var(--soft);border-color:var(--cream)}
.btn.ghost{background:transparent;color:var(--muted);border-color:transparent}
.btn.ghost:hover{background:var(--soft);color:var(--ink)}
.btn.dark{background:var(--dark);border-color:var(--dark);color:var(--on-dark)}
.btn.dark:hover{background:var(--dark-elev);border-color:var(--dark-elev)}
.btn.danger{background:var(--red);border-color:var(--red);color:#fff}
.btn.danger:hover{background:var(--redink);border-color:var(--redink)}
.btn.mini{padding:5px 11px;font-size:12px;border-radius:7px}
.btn[disabled]{opacity:.5;cursor:not-allowed}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:14px}
.chip{padding:6px 14px;border-radius:9999px;border:1px solid var(--hair);background:var(--canvas);cursor:pointer;
  font-size:12.5px;font-weight:500;color:var(--muted);transition:all .15s;line-height:1.4}
.chip:hover{border-color:var(--primary);color:var(--ink)}
.chip.on{background:var(--surface-card);color:var(--ink);border-color:var(--cream);font-weight:600}
/* 卡片标题右侧的视图切换（如计划明细：区间详细 / 三期趋势） */
.vswitch{margin-left:auto;display:inline-flex;border:1px solid var(--hair);border-radius:9999px;
  overflow:hidden;background:var(--canvas)}
.vswitch button{border:0;background:transparent;color:var(--muted);font-size:12.5px;font-weight:500;
  padding:5px 14px;cursor:pointer;transition:all .15s;line-height:1.4;font-family:var(--sans)}
.vswitch button:hover{color:var(--ink)}
.vswitch button.on{background:var(--surface-card);color:var(--ink);font-weight:600}
input,select,textarea{font-family:inherit}
input[type=date],input[type=text],select{background:var(--canvas);border:1px solid var(--hair);
  border-radius:var(--r-sm);padding:7px 10px;font-size:13px;color:var(--ink)}
input[type=date]:focus,input[type=text]:focus,select:focus,textarea:focus{outline:none;
  border-color:var(--primary);box-shadow:0 0 0 3px rgba(204,120,92,.15)}
.srch{flex:1 1 220px;min-width:220px}
.srchcount{color:var(--muted2);font-size:12px;min-width:66px;white-space:nowrap}
input[type=checkbox]{accent-color:var(--primary)}

/* ---------------------------------------------------------------- 提示块 */
.note{background:var(--soft);border-left:3px solid var(--hair);padding:12px 16px;border-radius:0 var(--r-sm) var(--r-sm) 0;
  font-size:12.5px;color:var(--body);margin:12px 0;line-height:1.75}
.warnbox{background:var(--amberbg);border-left:3px solid var(--amber);padding:12px 16px;
  border-radius:0 var(--r-sm) var(--r-sm) 0;font-size:12.5px;color:var(--amberink);margin:12px 0;line-height:1.75}
.dangerbox{background:var(--redbg);border-left:3px solid var(--red);padding:12px 16px;
  border-radius:0 var(--r-sm) var(--r-sm) 0;font-size:12.5px;color:var(--redink);margin:12px 0;line-height:1.75}
.covbox{background:var(--amberbg);border-left:3px solid var(--amber);padding:12px 16px;
  border-radius:0 var(--r-sm) var(--r-sm) 0;font-size:12.5px;color:var(--amberink);margin-bottom:16px;line-height:1.75}
.gapmark{color:var(--red);font-weight:700;margin-left:2px;cursor:help}
ul.sum{margin:8px 0 0;padding-left:20px}
ul.sum li{margin:7px 0;line-height:1.7}
.opDetail{font-size:11.5px;color:var(--muted);max-width:560px;word-break:break-word}

/* ---------------------------------------------------------------- 时间线 */
.evt{border-left:2px solid var(--hair);padding:9px 0 9px 16px;position:relative;margin-left:6px}
.evt:before{content:"";position:absolute;left:-6px;top:15px;width:9px;height:9px;border-radius:50%;
  background:var(--muted2);border:2px solid var(--canvas)}
.evt.ok{border-left-color:var(--green)} .evt.ok:before{background:var(--green)}
.evt.bad{border-left-color:var(--red)} .evt.bad:before{background:var(--red)}
.evt.warn{border-left-color:var(--amber)} .evt.warn:before{background:var(--amber)}
.evt .h{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
.evt .t{font-family:var(--mono);font-size:12px;color:var(--muted);flex:none}
.evt .a{font-weight:600;color:var(--ink)}

/* ---------------------------------------------------------------- 杂项 */
.mini{font-size:12px;color:var(--muted)}
.qtysub{display:block;font-size:11px;color:var(--muted2);font-weight:400;line-height:1.2}
.pill{display:inline-block;background:var(--soft);border:1px solid var(--hair);border-radius:9999px;
  padding:1px 9px;font-size:11.5px;color:var(--muted);margin-right:4px}
code{background:var(--soft);border:1px solid var(--hair);padding:1px 6px;border-radius:5px;
  font-size:12px;font-family:var(--mono);color:var(--strong)}
a{color:var(--primary)}
a.lk{color:var(--primary);text-decoration:none;font-weight:500}
a.lk:hover{text-decoration:underline}

/* ---------------------------------------------------------------- 深色面板（代码/日志） */
.panel-dark{background:var(--dark);border:1px solid var(--dark-elev);border-radius:var(--r-md);
  padding:14px 16px;color:var(--on-dark);font-family:var(--mono);font-size:12px;line-height:1.75;
  white-space:pre-wrap;word-break:break-word;max-height:220px;overflow:auto}

/* ---------------------------------------------------------------- 页脚 */
.foot{background:var(--dark);color:var(--on-dark-soft);font-size:12px;text-align:center;margin-top:30px;
  line-height:1.95;border-radius:var(--r-lg);padding:32px 28px}
.foot b{color:var(--on-dark)}
.foot code{background:var(--dark-elev);border-color:var(--dark-elev);color:var(--on-dark)}
"""

JS = """window.__CH=window.__CH||{};
function showTab(id, el){
  document.querySelectorAll('section.page').forEach(function(s){s.classList.remove('active');});
  document.getElementById(id).classList.add('active');
  document.querySelectorAll('.tab').forEach(function(t){t.classList.remove('active');});
  el.classList.add('active');
  Object.keys(window.__CH||{}).forEach(function(k){try{window.__CH[k].resize();}catch(e){}});
  window.scrollTo({top:0,behavior:'smooth'});
}
function planView(btn, v){
  /* 计划明细：区间详细 / 三期趋势。两张表都已在页面里，只切显示，不重新请求。 */
  var card=btn.closest('.card');
  card.querySelectorAll('.vswitch button').forEach(function(b){
    b.classList.toggle('on', b.dataset.v===v);
  });
  card.querySelectorAll('[data-pview]').forEach(function(w){
    w.style.display=(w.dataset.pview===v)?'':'none';
  });
  cardFilter(card);   /* 有筛选条件时，把「显示 x / y」同步成当前视图的行数 */
}
function sortTable(th){
  var tb=th.closest('table');
  var idx=Array.prototype.indexOf.call(th.parentNode.children,th);
  var asc=!(th.dataset.asc==='1'); th.dataset.asc=asc?'1':'0';
  // 清掉同表其它表头的排序标记，只保留当前列
  Array.prototype.forEach.call(th.parentNode.children,function(h){
    if(h!==th){h.dataset.asc='';var m=h.querySelector('.sortmark');if(m)m.remove();}
  });
  var rows=Array.prototype.slice.call(tb.tBodies[0].rows);
  var num=th.dataset.num==='1';
  rows.sort(function(a,b){
    var ca=a.cells[idx], cb=b.cells[idx];
    var x=ca?(ca.dataset.v!==undefined?ca.dataset.v:ca.innerText):'';
    var y=cb?(cb.dataset.v!==undefined?cb.dataset.v:cb.innerText):'';
    if(num){var fx=parseFloat(x), fy=parseFloat(y); if(isNaN(fx))fx=-1e18; if(isNaN(fy))fy=-1e18; return asc?fx-fy:fy-fx;}
    return asc?String(x).localeCompare(String(y),'zh'):String(y).localeCompare(String(x),'zh');
  });
  rows.forEach(function(r){tb.tBodies[0].appendChild(r);});
  var mk=th.querySelector('.sortmark')||th.appendChild(document.createElement('span'));
  mk.className='sortmark'; mk.textContent=asc?' ▲':' ▼';
}
function initSort(){
  document.querySelectorAll('table thead th').forEach(function(th){
    if(th.classList.contains('noSort'))return;
    th.addEventListener('click',function(){sortTable(th);});
  });
}
/* 档位 / 账号 / 关键词三个筛选条件叠加：状态记在卡片的 dataset 上，
   任何一项变化都重算一遍，避免互相覆盖（以前点完档位再点账号会把档位冲掉）。 */
/* 关键词匹配：「；」= 任一命中（或），「：」= 同时命中（且），全角半角都认。
   例：玉米；雪莲果 → 两个词命中一个就显示；玉米：梓云茶 → 两个都得有。 */
function matchQuery(text, q){
  if(!q) return true;
  var t=(text||'').toLowerCase();
  var groups=q.split(/[：:]/);
  for(var g=0; g<groups.length; g++){
    var part=groups[g].trim();
    if(!part) continue;
    var words=part.split(/[；;]/).map(function(x){return x.trim().toLowerCase();})
                  .filter(function(x){return x;});
    if(!words.length) continue;
    var hit=false;
    for(var w=0; w<words.length; w++){ if(t.indexOf(words[w])>=0){hit=true;break;} }
    if(!hit) return false;
  }
  return true;
}
function cardFilter(card){
  var tier=card.dataset.tier||'all', acct=card.dataset.acct||'all';
  var q=(card.dataset.q||'').trim().toLowerCase();
  var rows=card.querySelectorAll('table tbody tr'), shown=0, total=0;
  for(var i=0;i<rows.length;i++){
    var tr=rows[i], ok=true;
    if(tier!=='all' && (tr.dataset.tier||'')!==tier) ok=false;
    if(ok && acct!=='all' && (tr.dataset.acct||'').split(',').indexOf(acct)<0) ok=false;
    if(ok && q && !matchQuery(tr.textContent, q)) ok=false;
    tr.style.display=ok?'':'none';
    /* 同一张卡片可能有两张表（如计划明细的区间详细 / 三期趋势），
       计数只算当前显示的那张，否则「显示 x / y」会翻倍。 */
    var pv=tr.closest('[data-pview]');
    if(!pv || pv.style.display!=='none'){ total++; if(ok) shown++; }
  }
  var lab=card.querySelector('.srchcount');
  if(lab) lab.textContent=(q||tier!=='all'||acct!=='all')?('显示 '+shown+' / '+total):'';
}
function applyTier(btn){
  var card=btn.closest('.card');
  card.querySelectorAll('.chip[data-f]').forEach(function(c){c.classList.remove('on');});
  btn.classList.add('on');
  card.dataset.tier=btn.dataset.f||'all';
  cardFilter(card);
}
function applyAcct(btn){
  var card=btn.closest('.card');
  card.querySelectorAll('.chip[data-a]').forEach(function(c){c.classList.remove('on');});
  btn.classList.add('on');
  card.dataset.acct=btn.dataset.a||'all';
  cardFilter(card);
}
function applySearch(input){
  var card=input.closest('.card');
  card.dataset.q=input.value||'';
  cardFilter(card);
}
/* ---- SKU 图（ROI vs 保本线 / 广告渗透率）的卡片内筛选 ----
   明细由 window.__SKUCHART 下发（账号 × 窗口），这里按「全部账号/单账号 + 前N + 关键词」
   重算并 setOption，而不是整页跳转（跳页会把日期、滚动位置一起刷掉）。
   「全部账号」= 各账号本期花费/成交/商智成交分别相加，ROI 与渗透率再按合计重算，
   不能把各账号比率直接平均。 */
function _skLatest(win){
  var ks=(window.__SKUCHART||{}).wkeys||[], i, v;
  for(i=ks.length-1;i>=0;i--){v=(win||{})[ks[i]]; if(v&&v.cost>0) return v;}
  for(i=ks.length-1;i>=0;i--){v=(win||{})[ks[i]]; if(v) return v;}
  return null;
}
function _skCalc(sk, ak){
  var all=sk.a||{};
  var use=(ak==='all')?Object.keys(all):(all[ak]?[ak]:[]);
  var cost=0, amt=0, sz=0;
  use.forEach(function(k){
    var v=_skLatest(all[k]); if(!v) return;
    cost+=v.cost||0; amt+=v.amt||0; sz+=v.szAmt||0;
  });
  var share=(sz>0)?Math.round(amt/sz*1000)/10:null;
  if(share!==null && share>110) share=null;   /* 广告成交>店铺成交：口径不可比，不给值 */
  return {cost:cost, roi:cost?Math.round(amt/cost*100)/100:0, share:share};
}
function skuChartRender(card){
  if(!card.dataset.skc){
    var bar=card.querySelector('.toolbar[data-skc]');
    if(bar) card.dataset.skc=bar.dataset.skc;
  }
  var cid=card.dataset.skc, el=document.getElementById(cid);
  var ch=window.__CH&&window.__CH[cid], p=window.__SKUCHART;
  if(!el||!ch||!p) return;
  var ak=card.dataset.ak||'all', q=(card.dataset.q||'').trim();
  var n=parseInt(card.dataset.n||'15',10);
  var rows=[];
  (p.rows||[]).forEach(function(sk){
    if(q && !matchQuery(sk.name+' '+sk.id, q)) return;
    var m=_skCalc(sk, ak);
    if(cid==='chSkuRoi'){ if(!(m.cost>0)) return; rows.push({n:sk.name, v:m.roi, be:sk.be, c:m.cost}); }
    else { if(m.share===null) return; rows.push({n:sk.name, v:m.share, be:sk.be, c:m.cost}); }
  });
  var total=rows.length;
  rows.sort(function(a,b){return b.c-a.c;});          /* 按花费排序，切账号后仍然「花费前 N」 */
  if(n>0) rows=rows.slice(0,n);
  rows.reverse();                                      /* ECharts 类目轴自下而上，倒过来才是花费高的在上 */
  var names=rows.map(function(r){return (r.n||'').slice(0,16);});
  var opt;
  if(cid==='chSkuRoi'){
    opt={tooltip:{trigger:'axis',axisPointer:{type:'shadow'}},
      legend:{data:['实际ROI','保本ROI'],top:0},
      grid:{left:130,right:50,top:40,bottom:30},
      xAxis:{type:'value',name:'ROI'},
      yAxis:{type:'category',data:names,axisLabel:{fontSize:11}},
      series:[
        {name:'实际ROI',type:'bar',barMaxWidth:16,
         label:{show:true,position:'right',fontSize:11},
         data:rows.map(function(r){
           return {value:Math.round(r.v*100)/100,
                   itemStyle:{color:(r.be>0&&r.v>=r.be)?'#5db872':'#c64545'}};})},
        {name:'保本ROI',type:'bar',barMaxWidth:16,
         itemStyle:{color:'#d9d2c7'},label:{show:true,position:'right',fontSize:11},
         data:rows.map(function(r){return Math.round(r.be*100)/100;})}]};
  }else{
    opt={tooltip:{trigger:'axis',axisPointer:{type:'shadow'}},
      grid:{left:130,right:60,top:24,bottom:30},
      xAxis:{type:'value',name:'广告成交/店铺成交 %',max:100},
      yAxis:{type:'category',data:names,axisLabel:{fontSize:11}},
      series:[{type:'bar',barMaxWidth:16,
        itemStyle:{color:'#5db8a6',borderRadius:[0,4,4,0]},
        label:{show:true,position:'right',fontSize:11,formatter:'{c}%'},
        data:rows.map(function(r){return Math.round(r.v*10)/10;}),
        markLine:{silent:true,symbol:'none',lineStyle:{color:'#c64545',type:'dashed'},
                  data:[{xAxis:100,label:{formatter:'广告=自然'}}]}}]};
  }
  /* 条数变了要跟着改画布高度，否则「全部」会把 100 条压成糊 */
  el.style.height=Math.max(430, rows.length*26+80)+'px';
  opt.textStyle={fontFamily:'-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Segoe UI",Roboto,sans-serif',color:'#3d3d3a'};
  ch.setOption(opt,true);
  ch.resize();
  var lab=card.querySelector('.srchcount');
  if(lab) lab.textContent='显示 '+rows.length+' / '+total+' 个';
}
function skuChartAcct(btn){
  var card=btn.closest('.card');
  card.querySelectorAll('.chip[data-ak]').forEach(function(c){c.classList.remove('on');});
  btn.classList.add('on');
  card.dataset.ak=btn.dataset.ak||'all';
  skuChartRender(card);
}
function skuChartN(sel){
  var card=sel.closest('.card');
  card.dataset.n=sel.value||'15';
  skuChartRender(card);
}
function skuChartSearch(input){
  var card=input.closest('.card');
  card.dataset.q=input.value||'';
  skuChartRender(card);
}
function skuChartInit(){
  if(!window.__SKUCHART) return;
  document.querySelectorAll('.toolbar[data-skc]').forEach(function(bar){
    var card=bar.closest('.card');
    if(!card) return;
    card.dataset.skc=bar.dataset.skc;   /* 卡片本身要知道画哪张图（data-skc 在工具条上） */
    card.dataset.ak='all';
    card.dataset.n='15';
    skuChartRender(card);
  });
}
function applyWordType(btn){
  var val=btn.dataset.w; var card=btn.closest('.card');
  card.querySelectorAll('.toolbar .chip').forEach(function(c){c.classList.remove('on');});
  btn.classList.add('on');
  card.querySelectorAll('[data-wtype]').forEach(function(b){
    b.style.display=(val==='all'||b.dataset.wtype===val)?'':'none';
  });
}
function toggleWords(btn){
  var d=btn.nextElementSibling;
  if(!d) return;
  d.style.display=(d.style.display==='none'||!d.style.display)?'block':'none';
  btn.textContent=d.style.display==='block'?'收起':'展开';
}
function indShow(key, el){
  var root=el.closest('.indwrap')||document;
  root.querySelectorAll('.indacct').forEach(function(s){s.classList.remove('active');});
  var target=root.querySelector('.indacct[data-ind="'+key+'"]');
  if(target) target.classList.add('active');
  root.querySelectorAll('.indtab').forEach(function(t){t.classList.remove('active');});
  el.classList.add('active');
  try{
    var u=new URL(location.href); u.searchParams.set('ind_account',key);
    history.replaceState(null,'',u.toString());
  }catch(e){}
  if(target) target.querySelectorAll('.chart').forEach(function(d){
    var ch=window.__CH&&window.__CH[d.id]; if(ch){try{ch.resize();}catch(e){}}
  });
}
function indInit(){
  var root=document.querySelector('#p-ind .indwrap'); if(!root) return;
  var want=new URLSearchParams(location.search).get('ind_account');
  var tabs=root.querySelectorAll('.indtab'), tab=null;
  tabs.forEach(function(t){if(t.dataset.ind===want) tab=t;});
  if(!tab) tab=tabs[0];
  if(tab) indShow(tab.dataset.ind,tab);
}
function initCharts(){
  window.__CH=window.__CH||{};
  initSort();
  if(typeof echarts==='undefined'){
    document.querySelectorAll('.chart').forEach(function(d){
      d.innerHTML='<div style="padding:20px;color:var(--muted)">ECharts 未内联</div>';});
    return;
  }
  (window.__CHARTS||[]).forEach(function(c){
    var el=document.getElementById(c.id); if(!el) return;
    var opt=c.option||{}; opt.textStyle={fontFamily:'-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Segoe UI",Roboto,sans-serif',color:'#3d3d3a'};
    var ch=echarts.init(el); ch.setOption(opt); window.__CH[c.id]=ch;
  });
  if(typeof skuChartInit==='function') skuChartInit();
  if(typeof indInit==='function') indInit();
  window.addEventListener('resize',function(){
    Object.keys(window.__CH).forEach(function(k){try{window.__CH[k].resize();}catch(e){}});});
}
window.addEventListener('DOMContentLoaded', initCharts);
"""


# ---------------------------------------------------------------- 基础工具
def _e(s) -> str:
    # 接口返回里含 &amp; / &ldquo; 等实体，先解码再转义，避免页面出现 &amp;amp;
    return _html.escape(_html.unescape(str("" if s is None else s)), quote=True)


def _n(v, d=0.0) -> float:
    try:
        if v is None or v == "":
            return d
        return float(v)
    except (TypeError, ValueError):
        return d


def _money(v, dec=0) -> str:
    return f"{_n(v):,.{dec}f}"


def _price_fb(s: dict) -> bool:
    """前台件单价是不是「商智没数据 → 退用广告客单价」算出来的（样本小会很飘）。"""
    return bool(((s or {}).get("costParams") or {}).get("priceFallback"))


def _price_fb_tip(s: dict) -> str:
    return ("；⚠ 本期商智该 SKU 没有成交件数，这里退用了广告客单价（成交额÷订单数），"
            "样本小时会明显偏离真实前台价，仅供参照" if _price_fb(s) else "")


def _num(v, dec=2) -> str:
    return f"{_n(v):,.{dec}f}"


def _pct(v, dec=1) -> str:
    return "—" if v is None else f"{_n(v):.{dec}f}%"


def _cost_col(d) -> tuple:
    """「花费」列的表头跟着所选区间走（原先写死「近周花费」，单选一天时会误导）。

    返回 (表头文字, 悬停说明)。区间只有 1 天时叫「昨日花费 / 当日花费」，
    多天叫「本期花费」；取数值一律用 w2（所选区间），不回退到上一期。
    """
    m = d.get("meta") or {}
    w2 = (m.get("windows") or [{}])[-1] or {}
    rng = m.get("range") or {}
    start = rng.get("start") or w2.get("start") or ""
    end = rng.get("end") or w2.get("end") or ""
    n = 0
    try:
        n = (_date.fromisoformat(end) - _date.fromisoformat(start)).days + 1
    except (TypeError, ValueError):
        pass
    if n == 1:
        label = "昨日花费" if end == (settings.today() - _timedelta(days=1)).isoformat() else "当日花费"
    else:
        label = "本期花费"
    span = f"{start} ~ {end}" + (f"（{n} 天）" if n else "")
    return label, f"所选区间 {span} 的京准通花费，跟随页面顶部的起止日期，不是固定一周"


def _delta(cur, pre, better_high=True, dec=1) -> tuple:
    cur, pre = _n(cur), _n(pre)
    if abs(pre) < 1e-9:
        return ("", "flat")
    d = (cur - pre) / abs(pre) * 100
    good = d > 0 if better_high else d < 0
    if abs(d) < 0.05:
        return (f"{d:+.{dec}f}%", "flat")
    return (f"{d:+.{dec}f}%", "up" if good else "down")


def _badge(tier) -> str:
    m = {"放大": "b-grow", "优化": "b-opt", "止损": "b-stop", "严重亏损": "b-bad",
         "未投放": "b-idle", "正确": "b-ok", "有问题": "b-bad", "有效但不彻底": "b-warn",
         "存疑": "b-warn", "效果不明显": "b-info", "已止损": "b-ok", "观察中": "b-info",
         "待观察": "b-idle", "无法评估": "b-idle", "无基线": "b-idle"}
    return f'<span class="badge {m.get(tier, "b-idle")}">{_e(tier)}</span>'


def _roi_cls(roi, be) -> str:
    """ROI 的字色只跟本行自己的保本线比：达到=绿，低于=红。

    以前这里写死了 `roi >= 4 就绿`（全店口径时代保本线恒为 4.00 的遗留），
    接入逐 SKU 成本后保本线在 3~7 之间浮动，写死 4 会把 ROI 4.50、保本 6.41
    的品涂成绿色盈利，与同行的档位徽标（止损/严重亏损）自相矛盾。
    """
    roi, be = _n(roi), _n(be)
    if roi <= 0:
        return "flat"
    if be <= 0:
        return "down"          # 保本线不存在 = 卖一件亏一件，投广告只会放大亏损
    return "up" if roi >= be else "down"


def _latest(s) -> dict:
    w2, w1 = s["wins"]["w2"], s["wins"]["w1"]
    return w2 if _n(w2["cost"]) > 0 else w1


def _latest_key(s) -> str:
    return "w2" if _n(s["wins"]["w2"]["cost"]) > 0 else "w1"


def _spark(vals, be) -> str:
    """近 3 周 ROI 小柱：同样按该行自己的保本线分色（绿=达到、红=低于、灰=无花费）。"""
    mx = max([_n(v) for v in vals] + [1e-9])
    b = _n(be)
    out = []
    for v in vals:
        r = _n(v)
        h = max(int(r / mx * 24), 2)
        cls = "" if r <= 0 or b <= 0 else ("hi" if r >= b else "lo")
        out.append(f'<i class="{cls}" style="height:{h}px" title="ROI {r:.2f}（保本 {b:.2f}）"></i>')
    return '<div class="bars">' + "".join(out) + "</div>"


def _sku_advice(s) -> str:
    be = _n(s.get("breakeven"), 4.00)
    cur = _latest(s)
    roi, cost = _n(cur["roi"]), _n(cur["cost"])
    tier = s["verdict"]["tier"]
    if be <= 0:
        return (f"每件到手结算价扣完成本后为负（毛利/件 ¥{_n(s.get('grossPerOrder')):.1f}）："
                f"卖一件亏一件，不存在保本 ROI；ROI {roi:.2f} 只是换算好看，实际投得越多亏得越多，"
                f"优先停投或先谈下成本")
    if tier == "放大":
        return f"ROI {roi:.2f} 明显高于保本 {be:.2f}：日预算 +20~30%，核心词出价 +10~20%，当作增量池"
    if tier == "优化":
        return f"ROI {roi:.2f} 刚过保本 {be:.2f}：先抠掉 0 单词与低效词，再谈加预算"
    if tier == "止损":
        return f"ROI {roi:.2f} < 保本 {be:.2f}：广告在亏（花 ¥{_money(cost)}），但自然成交兜住整体，降预算+否定废词，别直接关"
    if tier == "严重亏损":
        return f"ROI {roi:.2f} < 保本 {be:.2f} 且扣掉广告费为负：优先降预算 50% 或暂停，预算让给高 ROI 商品"
    return "本周无广告投放"


def _plan_advice(p) -> str:
    be = _n(p.get("breakeven"), 4.00)
    w0, w1, w2 = p["wins"]["w0"], p["wins"]["w1"], p["wins"]["w2"]
    cur = w2 if _n(w2["cost"]) > 0 else w1
    roi, cost = _n(cur["roi"]), _n(cur["cost"])
    t = p["tier"]
    grow = _n(p.get("growLine")) or round(be * 1.25, 2)
    if be <= 0:
        return (f"计划内的商品扣完成本后为负（无保本 ROI）：ROI {roi:.2f} 再怎么提也补不回单件亏损，"
                f"优先降预算 / 换高毛利商品")
    if t == "放大":
        return f"ROI {roi:.2f} ≥ 放量线 {grow:.2f}（保本 {be:.2f}）：加预算 20~30%，可复制到同款 SKU"
    if t == "优化":
        return f"ROI {roi:.2f} 在保本 {be:.2f} 之上：抠废词、压 CPC，目标提到 {max(roi + 0.4, be + 0.3):.1f}"
    if t == "止损":
        d = f"ROI {roi:.2f} < 保本 {be:.2f}，花费 ¥{_money(cost)}：先降到保本以上再加量"
        if _n(w1["cost"]) > 0 and _n(w0["cost"]) > 0:
            d += "；花费 " + _money(w0["cost"]) + " → " + _money(w1["cost"]) + " → " + _money(w2["cost"])
        return d
    return "本周无花费"

# ---------------------------------------------------------------- 图表
_PALETTE = ["#cc785c", "#5db8a6", "#e8a55a", "#a9583e", "#5db872", "#8e8b82", "#c64545", "#181715"]


def _win_labels(d):
    return [w["label"].replace(" ", "\n") for w in d["meta"]["windows"]]


def build_charts(d):
    comb = d["advice"]["combined"]
    wkeys = [w["key"] for w in d["meta"]["windows"]]
    cats = _win_labels(d)
    charts = []

    # 1) 合计：花费/成交 + ROI
    charts.append({"id": "chTrend", "option": {
        "tooltip": {"trigger": "axis"},
        "legend": {"data": ["花费", "成交", "ROI"], "top": 0},
        "grid": {"left": 70, "right": 60, "top": 44, "bottom": 52},
        "xAxis": {"type": "category", "data": cats, "axisLabel": {"lineHeight": 15}},
        "yAxis": [
            {"type": "value", "name": "金额(元)"},
            {"type": "value", "name": "ROI", "splitLine": {"show": False}}],
        "series": [
            {"name": "花费", "type": "bar", "data": [round(_n(comb[k]["cost"]), 0) for k in wkeys],
             "itemStyle": {"color": "#e8a55a", "borderRadius": [4, 4, 0, 0]}, "barMaxWidth": 46,
             "label": {"show": True, "position": "top", "fontSize": 11}},
            {"name": "成交", "type": "bar", "data": [round(_n(comb[k]["amt"]), 0) for k in wkeys],
             "itemStyle": {"color": "#cc785c", "borderRadius": [4, 4, 0, 0]}, "barMaxWidth": 46,
             "label": {"show": True, "position": "top", "fontSize": 11}},
            {"name": "ROI", "type": "line", "yAxisIndex": 1, "smooth": True, "symbolSize": 10,
             "data": [round(_n(comb[k]["roi"]), 2) for k in wkeys],
             "itemStyle": {"color": "#5db872"}, "lineStyle": {"width": 3},
             "label": {"show": True, "fontSize": 12, "fontWeight": "bold"}}]}})

    # 2) 分账号 花费 & ROI（无数据的账号不画，否则图上多几条贴 0 的线）
    accts = _data_accs(d)
    series = []
    for i, a in enumerate(accts):
        series.append({"name": a["label"] + " 花费", "type": "bar", "barMaxWidth": 34,
                       "itemStyle": {"color": _PALETTE[i * 2 % len(_PALETTE)], "borderRadius": [4, 4, 0, 0]},
                       "data": [round(_n(a["totals"][k]["cost"]), 0) for k in wkeys]})
    for i, a in enumerate(accts):
        series.append({"name": a["label"] + " ROI", "type": "line", "yAxisIndex": 1, "smooth": True,
                       "symbolSize": 9, "itemStyle": {"color": _PALETTE[(i * 2 + 1) % len(_PALETTE)]},
                       "lineStyle": {"width": 3, "type": "dashed"},
                       "data": [round(_n(a["totals"][k]["roi"]), 2) for k in wkeys]})
    charts.append({"id": "chAcct", "option": {
        "tooltip": {"trigger": "axis"},
        "legend": {"top": 0, "type": "scroll"},
        "grid": {"left": 70, "right": 60, "top": 52, "bottom": 52},
        "xAxis": {"type": "category", "data": cats, "axisLabel": {"lineHeight": 15}},
        "yAxis": [{"type": "value", "name": "花费(元)"},
                  {"type": "value", "name": "ROI", "splitLine": {"show": False}}],
        "series": series}})

    # 3) SKU：实际 ROI vs 保本 ROI（默认花费前 15，卡片内可切账号 / 前 N / 搜索）
    #    排序按「本期花费」而不是 d["skus"] 的原始顺序，切账号后口径才一致；
    #    保本线为 0（卖一件亏一件）也涂红，与页面 _roi_cls 的判定保持一致。
    skus = sorted([s for s in d["skus"] if _n(_latest(s)["cost"]) > 0],
                  key=lambda s: -_n(_latest(s)["cost"]))[:15]
    names = [(s["name"] or s["skuId"])[:16] for s in skus][::-1]
    roi = [round(_n(_latest(s)["roi"]), 2) for s in skus][::-1]
    be = [round(_n(s["breakeven"]), 2) for s in skus][::-1]
    colors = ["#5db872" if (_n(s["breakeven"]) > 0 and _n(_latest(s)["roi"]) >= _n(s["breakeven"]))
              else "#c64545" for s in skus][::-1]
    charts.append({"id": "chSkuRoi", "option": {
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
        "legend": {"data": ["实际ROI", "保本ROI"], "top": 0},
        "grid": {"left": 130, "right": 50, "top": 40, "bottom": 30},
        "xAxis": {"type": "value", "name": "ROI"},
        "yAxis": {"type": "category", "data": names, "axisLabel": {"fontSize": 11}},
        "series": [
            {"name": "实际ROI", "type": "bar", "data": [{"value": v, "itemStyle": {"color": c}}
                                                        for v, c in zip(roi, colors)],
             "barMaxWidth": 16, "label": {"show": True, "position": "right", "fontSize": 11}},
            {"name": "保本ROI", "type": "bar", "data": be, "barMaxWidth": 16,
             "itemStyle": {"color": "#d9d2c7"},
             "label": {"show": True, "position": "right", "fontSize": 11}}]}})

    # 4) 广告渗透率（同样默认花费前 15；没商智成交的商品渗透率不可算，不进图）
    pen = sorted([s for s in d["skus"] if _latest(s).get("adShare") is not None],
                 key=lambda s: -_n(_latest(s)["cost"]))[:15]
    pnames = [(s["name"] or s["skuId"])[:16] for s in pen][::-1]
    pval = [round(_n(_latest(s).get("adShare")), 1) for s in pen][::-1]
    charts.append({"id": "chShare", "option": {
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
        "grid": {"left": 130, "right": 60, "top": 24, "bottom": 30},
        "xAxis": {"type": "value", "name": "广告成交/店铺成交 %", "max": 100},
        "yAxis": {"type": "category", "data": pnames, "axisLabel": {"fontSize": 11}},
        "series": [{"type": "bar", "data": pval, "barMaxWidth": 16,
                    "itemStyle": {"color": "#5db8a6", "borderRadius": [0, 4, 4, 0]},
                    "label": {"show": True, "position": "right", "fontSize": 11, "formatter": "{c}%"},
                    "markLine": {"silent": True, "symbol": "none",
                                 "lineStyle": {"color": "#c64545", "type": "dashed"},
                                 "data": [{"xAxis": 100, "label": {"formatter": "广告=自然"}}]}}]}})

    # 5) 人工调整前后 ROI
    _seen_plan = set()
    _adj_all = [a for a in d["adjustments"]
                if a.get("before") and a.get("after") and _n(a["before"]["cost"]) > 1]
    adj = []
    for a in sorted(_adj_all, key=lambda x: x["time"], reverse=True):
        key = (a["account"], a["plan"])
        if key in _seen_plan:
            continue
        _seen_plan.add(key)
        adj.append(a)
    adj = sorted(adj, key=lambda x: -(x["after"]["roi"] - x["before"]["roi"]))[:18]
    if adj:
        an = [(a["plan"] or "")[:18] for a in adj][::-1]
        b = [round(_n(a["before"]["roi"]), 2) for a in adj][::-1]
        aft = [round(_n(a["after"]["roi"]), 2) for a in adj][::-1]
        charts.append({"id": "chAdj", "option": {
            "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
            "legend": {"data": ["调整前7天ROI", "调整后7天ROI"], "top": 0},
            "grid": {"left": 140, "right": 50, "top": 40, "bottom": 30},
            "xAxis": {"type": "value", "name": "ROI"},
            "yAxis": {"type": "category", "data": an, "axisLabel": {"fontSize": 11}},
            "series": [
                {"name": "调整前7天ROI", "type": "bar", "data": b, "barMaxWidth": 13,
                 "itemStyle": {"color": "#b9b1a4"}, "label": {"show": True, "position": "right", "fontSize": 10}},
                {"name": "调整后7天ROI", "type": "bar", "data": aft, "barMaxWidth": 13,
                 "itemStyle": {"color": "#cc785c"}, "label": {"show": True, "position": "right", "fontSize": 10}}]}})

    # 6) 生意大盘：商智访客 / 广告点击 / 订单
    sv, sc, so = [], [], []
    for k in wkeys:
        tot_v = 0
        for a in accts:
            f = a["totals"][k].get("flow") or {}
            tot_v += _n(f.get("visitors"))
        sv.append(int(tot_v))
        sc.append(int(sum(_n(a["totals"][k]["clk"]) for a in accts)))
        so.append(int(sum(_n(a["totals"][k]["ord"]) for a in accts)))
    charts.append({"id": "chFlow", "option": {
        "tooltip": {"trigger": "axis"},
        "legend": {"data": ["店铺访客", "广告点击", "广告订单"], "top": 0},
        "grid": {"left": 70, "right": 30, "top": 44, "bottom": 52},
        "xAxis": {"type": "category", "data": cats, "axisLabel": {"lineHeight": 15}},
        "yAxis": {"type": "value", "name": "数量"},
        "series": [
            {"name": "店铺访客", "type": "bar", "data": sv, "barMaxWidth": 44,
             "itemStyle": {"color": "#5db8a6", "borderRadius": [4, 4, 0, 0]}},
            {"name": "广告点击", "type": "bar", "data": sc, "barMaxWidth": 44,
             "itemStyle": {"color": "#e8a55a", "borderRadius": [4, 4, 0, 0]}},
            {"name": "广告订单", "type": "bar", "data": so, "barMaxWidth": 44,
             "itemStyle": {"color": "#5db872", "borderRadius": [4, 4, 0, 0]}}]}})
    # 行业大盘：分日指数趋势 + 24 小时点击指数（都是指数，不是金额）
    ind = d.get("industry") or {}
    ia = (ind.get("charts") or {}).get("accounts") or []
    if ind.get("available") and ia:
        # 按账号各出一份图，页面用账号切换只显示当前账号，避免图例被 5 个账号挤爆
        for i, a in enumerate(ia):
            color = _PALETTE[i % len(_PALETTE)]
            trend = a.get("trend") or []
            hours = a.get("hourly") or []
            charts.append({"id": f"chIndTrend{i}", "option": {
                "tooltip": {"trigger": "axis"}, "legend": {"top": 0, "type": "scroll"},
                "grid": {"left": 80, "right": 80, "top": 50, "bottom": 46},
                "xAxis": {"type": "category", "data": [x.get("date") or "" for x in trend]},
                "yAxis": [{"type": "value", "name": "展现指数"},
                          {"type": "value", "name": "点击指数", "splitLine": {"show": False}}],
                "series": [
                    {"name": "展现指数", "type": "line", "smooth": True, "symbolSize": 7,
                     "yAxisIndex": 0, "lineStyle": {"width": 2},
                     "itemStyle": {"color": color},
                     "data": [_n(x.get("imp")) for x in trend]},
                    {"name": "点击指数", "type": "line", "smooth": True, "symbolSize": 7,
                     "yAxisIndex": 1, "lineStyle": {"width": 2, "type": "dashed"},
                     "itemStyle": {"color": color},
                     "data": [_n(x.get("clk")) for x in trend]},
                ]}})
            charts.append({"id": f"chIndHour{i}", "option": {
                "tooltip": {"trigger": "axis"}, "legend": {"top": 0, "type": "scroll"},
                "grid": {"left": 80, "right": 50, "top": 50, "bottom": 46},
                "xAxis": {"type": "category", "data": [x.get("hour") or "" for x in hours],
                          "name": "小时"},
                "yAxis": {"type": "value", "name": "点击指数"},
                "series": [{"name": "点击指数", "type": "line", "smooth": True,
                            "symbolSize": 6, "itemStyle": {"color": color},
                            "data": [_n(x.get("clk")) for x in hours]}]}})
    return charts


def _chart_html(cid, tall=False):
    return f'<div class="chart{" tall" if tall else ""}" id="{cid}"></div>'


def sku_chart_payload(d) -> dict:
    """两张 SKU 图的下发数据：按「账号 × 窗口」保存明细，供卡片内切账号 / 搜索 / 前 N。

    原来 build_charts 里直接 `[:15]` 切死，页面因此只有固定几个商品、也没有账号筛选。
    这里把同一个 SKU 在各账号的本期花费、ROI、渗透率一起给前端，图表自己重算。
    """
    rows = []
    for s in d["skus"]:
        ba = s.get("byAcctWins") or {}
        if not ba:
            continue
        rows.append({
            "id": s["skuId"], "name": s["name"] or s["skuId"],
            "be": round(_n(s.get("breakeven")), 2),
            "a": {ak: {wk: {"cost": round(_n(v.get("cost")), 2),
                            "amt": round(_n(v.get("amt")), 2),
                            "szAmt": round(_n(v.get("szAmt")), 2),
                            "roi": round(_n(v.get("roi")), 2),
                            "share": (round(_n(v.get("adShare")), 1)
                                      if v.get("adShare") is not None else None)}
                   for wk, v in (wins or {}).items()}
                  for ak, wins in ba.items()},
        })
    return {"rows": rows,
            "wkeys": [w["key"] for w in d["meta"]["windows"]],
            "accounts": [{"key": a["key"], "label": a["label"]} for a in _data_accs(d)]}


def _sku_chart_bar(cid, d) -> str:
    """SKU 图卡片内的筛选条：账号 chips + 前 N + 关键词（与交叉表那套 chips 视觉一致）。"""
    chips = "".join(
        f'<div class="chip{" on" if i == 0 else ""}" data-ak="{_e(k)}" '
        f'onclick="skuChartAcct(this)">{_e(v)}</div>'
        for i, (k, v) in enumerate([("all", "全部账号")] +
                                   [(a["key"], a["label"]) for a in _data_accs(d)]))
    return f"""<div class="toolbar" data-skc="{cid}">
  {chips}<span style="width:12px"></span>
  <label class="mini">显示
    <select onchange="skuChartN(this)">
      <option value="15">前 15</option><option value="30">前 30</option>
      <option value="50">前 50</option><option value="0">全部</option>
    </select></label>
  <input type="text" class="srch" placeholder="🔍 搜商品名 / SKU…"
         title="多词筛选：「；」任一命中，「：」同时命中"
         oninput="skuChartSearch(this)">
  <span class="mini srchcount"></span>
</div>"""


def _kpi(label, main, sub="", cls="") -> str:
    return (f'<div class="kpi"><div class="lbl">{label}</div>'
            f'<div class="val {cls}">{main}</div><div class="sub">{sub}</div></div>')


# ---------------------------------------------------------------- 页面：总览
def _seq(vals, fmt=lambda v: f"{_n(v):,.0f}") -> str:
    return " → ".join(fmt(v) for v in vals)


def page_overview(d) -> str:
    comb = d["advice"]["combined"]
    wkeys = [w["key"] for w in d["meta"]["windows"]]
    cur = wkeys[-1] if _n(comb[wkeys[-1]]["cost"]) > 0 else wkeys[-2]
    pre = wkeys[0]
    c = comb[cur]
    adv = d["advice"]
    manual = [o for o in d["ops"] if o["manual"]]
    right = [a for a in d["adjustments"] if a["verdict"] == "正确"]
    wrong = [a for a in d["adjustments"] if a["verdict"] == "有问题"]

    dc, dccls = _delta(c["cost"], comb[pre]["cost"], better_high=False)
    da, dacls = _delta(c["amt"], comb[pre]["amt"])
    dr, drcls = _delta(c["roi"], comb[pre]["roi"])

    kpis = "".join([
        _kpi(_acct_scope(d) + "广告花费（所选区间 " +
             f'{_e((d["meta"].get("range") or {}).get("start",""))[5:]}~{_e((d["meta"].get("range") or {}).get("end",""))[5:]}）',
             "¥" + _money(c["cost"]),
             f'<span class="{dccls}">{dc}</span> vs 前一期 ¥{_money(comb[pre]["cost"])}'),
        _kpi("广告成交额", "¥" + _money(c["amt"]),
             f'<span class="{dacls}">{da}</span> vs 前一期 ¥{_money(comb[pre]["amt"])}'),
        _kpi("整体投产比 ROI", f'{_n(c["roi"]):.2f}',
             f'<span class="{drcls}">{dr}</span> ｜ {_be_label(d)} {_be_all(d):.2f}',
             drcls),
        _kpi("店铺总成交（商智）", "¥" + _money(c.get("szAmt")),
             (f'广告贡献 {_pct(c.get("adShare"))} ｜ 自然成交 ¥{_money(max(_n(c.get("szAmt")) - _n(c["amt"]), 0))}'
              if _n(c.get("szAmt")) else '<span class="down">商智数据缺失</span>')),
        _kpi("广告订单 / CPA", f'{int(_n(c["ord"])):,} 单',
             f'单均获客成本 ¥{_n(c["cpa"]):.2f} ｜ 点击 {int(_n(c["clk"])):,} ｜ CPC ¥{_n(c["cpc"]):.2f}'),
        _kpi("人工调整 / 系统自动改预算",
             f'{len(manual)} / {len([o for o in d["ops"] if o["kind"] == "autoBudget"])} 条',
             f'可对比前后效果 {len(right) + len(wrong) + len([o for o in d["adjustments"] if o["verdict"] in ("效果不明显", "存疑", "已止损")])} 条：'
             f'正确 {len(right)} ｜ 有问题 {len(wrong)}'),
    ])

    acct_rows = []
    for a in d["accounts"]:
        t = a["totals"]
        tag = ("" if a.get("hasData", True) else
               '<div class="mini" style="color:var(--muted2)">该区间无数据（未抓取）</div>')
        cells = (f'<td class="l"><b>{_e(a["label"])}</b>'
                 f'<div class="mini">ID {_e(a["accountId"])}</div>{tag}</td>')
        for k in wkeys:
            m = t[k]
            cls = _roi_cls(m["roi"], _be_all(d))
            cells += (f'<td class="mono">{_money(m["cost"])}</td>'
                      f'<td class="mono">{_money(m["amt"])}</td>'
                      f'<td class="mono {cls}"><b>{_n(m["roi"]):.2f}</b></td>'
                      f'<td class="mono">{_pct(m.get("adShare"))}</td>')
        acct_rows.append("<tr>" + cells + "</tr>")

    ths = '<th class="l noSort">账号</th>'
    for w in d["meta"]["windows"]:
        ths += f'<th class="mono noSort" colspan="4">{_e(w["label"])}</th>'

    sz_notes = []
    for a in d["accounts"]:
        f = a["totals"][wkeys[-1]].get("flow") or a["totals"][wkeys[-2]].get("flow") or {}
        if f:
            sz_notes.append(f'{_e(a["label"])} 店铺访客 {int(_n(f.get("visitors"))):,}、'
                            f'浏览量 {int(_n(f.get("views"))):,}、转化率 {_n(f.get("cvr")):.2f}%')

    swa = d.get("swa") or {}
    swa_accts = swa.get("accounts") or []
    swa_sum_rows = "".join(
        f'<tr><td class="l"><b>{_e(a.get("label"))}</b></td>'
        f'<td class="mono">{_money(a.get("cost"))}</td>'
        f'<td class="mono">{_money(a.get("amt"))}</td>'
        f'<td class="mono up">{_n(a.get("roi")):.2f}</td>'
        f'<td class="mono">{int(_n(a.get("ord")))}</td></tr>' for a in swa_accts)

    return f"""
<div class="card">
  <h2>核心结论 <span class="tagline">{_e(_acct_scope(d))}合并口径</span></h2>
  <ul class="sum">{''.join(f"<li>{_e(s)}</li>" for s in adv["summary"])}</ul>
</div>

<div class="grid g3">{kpis}</div>
<p class="hint">以上「广告花费 / 成交 / ROI」为快车 + 智能投放 + 关键词口径，<b>不含全站营销</b>；
  全站营销是另一套全站归因口径，单独见下方卡片和「⑤ 全站营销」页。</p>

<div class="card" style="margin-top:16px">
  <h2>三期趋势 <span class="tagline">前两期 / 前一期 / 所选区间</span></h2>
  <p class="hint">金额单位：元。ROI 走右轴。{"；".join(_e(x) for x in sz_notes)}</p>
  {_chart_html("chTrend")}
</div>

<div class="card">
  <h2>分账号表现</h2>
  <p class="hint">主账号以「全站智能推广」为主、账号B以「智能化/关键词」为主，两者打法不同，需分开看。</p>
  {_chart_html("chAcct")}
  <div class="tblwrap short" style="margin-top:14px">
    <table><thead><tr>{ths}</tr></thead><tbody>{''.join(acct_rows)}</tbody></table>
  </div>
</div>

<div class="card">
  <h2>流量与转化大盘</h2>
  <p class="hint">店铺访客来自商智；广告点击/订单来自京准通。若访客远大于广告点击，说明自然流量占比高。</p>
  {_chart_html("chFlow")}
</div>

<div class="card">
  <h2>全站营销 <span class="tagline">单独口径，未并入上方花费 / ROI / 订单</span></h2>
  <p class="hint">
    全站营销（单品/新品推广）的「全站投产比 / 全站订单行」与快车、智能投放不是同一套统计，
    硬加进上面的广告 ROI 会让两边都对不上，所以单独列在这里，详细计划与生效商品见「⑤ 全站营销」。
  </p>
  <div class="tblwrap short">
    <table><thead><tr><th class="l noSort">账号</th><th data-num="1">花费</th>
      <th data-num="1">全站交易额</th><th data-num="1">全站投产比</th>
      <th data-num="1">全站订单行</th></tr></thead>
      <tbody>{swa_sum_rows or '<tr><td class="l" colspan="5">所选区间没有全站营销数据</td></tr>'}</tbody></table>
  </div>
</div>

<div class="card">
  <h2>口径与成本假设 <span class="tagline">重要：这些是推算值</span></h2>
  <div class="note">
    <b>数据口径</b>：广告=京准通概览（点击15天/成交订单）；智能投放=智能投放报表；
    <b>SKU 花费 = 智能投放 ＋ 全站智能推广 ＋ 关键词计划</b>（关键词/商品定向按快车创意报表的
    落地页 SKU 归因，推广管理创意接口兜底；<b>全站智能推广按 SPU 投放，SPU 下未拉黑的 SKU 平分</b>
    （花费/成交/订单都按 SPU 级数据平分，京准通不提供 SPU 内的分 SKU 数据）；
    归不到的单独列未归因，不摊到商品上）；商智=各店铺成交口径，
    且成交额/件数<b>次日只结算约一半、T+2~T+3 才定稿</b>（流量指标 T+1 就是终值），
    最近 15 天每晚重抓，更早的天不再变动。
    搜索词报表按「花费」降序取前 2000 行，覆盖约 99.9% 花费。
  </div>
  {_source_note(d)}
  {_cost_block(d)}
  <div class="note">
    <b>毛利率敏感性</b>：保本 ROI = 1 ÷ 毛利率。毛利率 20% → 保本 5.00；25% → 4.00；30% → 3.33；35% → 2.86。
    未接入真实成本的 SKU（下表标 <b>*</b>）仍按全店 {_n(d["meta"]["breakevenFlat"]):.2f} 判定，
    这部分标「放大」的商品里会有一部分其实只是打平。
  </div>
  <p class="hint">生成时间 {_e(d["meta"]["generatedAt"])} ｜ 页签顺序即为建议的阅读顺序</p>
</div>
"""


# ---------------------------------------------------------------- 页面：商品 ROI 交叉表
def _be_all(d) -> float:
    """整店一条线：有真实成本时是「按本期成交额加权」的线，否则退回全店 Excel 线。"""
    m = d.get("meta") or {}
    return _n(m.get("breakevenBlend")) or _n(m.get("breakevenFlat"), 4.00)


def _be_label(d) -> str:
    m = d.get("meta") or {}
    return "加权保本线" if _n(m.get("breakevenBlend")) else "全店保本线"


def _cost_tip(s) -> str:
    """保本线旁边那个悬停：这条线是怎么来的，一眼能看到成本明细。"""
    cp = s.get("costParams") or {}
    if s.get("costSource") != "erp":
        return (f"未接入该 SKU 真实成本：保本线按全店 Excel 口径 {_n(s.get('breakeven')):.2f}；"
                f"毛利/件 = 前台件单价 × 全店毛利率")
    be_txt = ("、<b>每件亏本 ⇒ 不存在保本 ROI（投得越多亏得越多）</b>"
              if _n(s.get("breakeven")) <= 0
              else f" ⇒ 保本 {_n(s.get('breakeven')):.2f}、放量 {_n(s.get('growLine')):.2f}")
    tip = (f"每件（ERP 真实口径）：到手结算价 ¥{_n(cp.get('supply'))}"
           f" ＝ 前台件单价 ¥{_n(cp.get('aov'))} × 到手率 {_n(cp.get('settleRate')) * 100:.0f}%"
           f"（扣点与京东差价已扣）"
           f"；− 货款 ¥{_n(cp.get('productCost'))} − 运费 ¥{_n(cp.get('shipping'))}"
           f" − 包材 ¥{_n(cp.get('package'))} − 人工 ¥{_n(cp.get('labor'))}"
           f" = 贡献 ¥{_n(cp.get('grossPerOrder'))}"
           f" → 占前台成交额 {_n(cp.get('margin')) * 100:.1f}%{be_txt}"
           f"；占到手结算价 {_n(cp.get('marginSettle')) * 100:.1f}%（ERP 毛利率口径）"
           f" ⇒ 到手结算口径保本 {_n(cp.get('breakevenSettle')):.2f}"
           f"。判定用前者：京准通报的 ROI 分子是<b>前台成交额</b>（实测广告客单价≈商智客单价）")
    if _n(cp.get("unitFactor"), 1.0) != 1.0:
        tip += f"；单位换算 ×{_n(cp.get('unitFactor'))}（{cp.get('unitFactorSource')}）"
    if cp.get("unitWarn"):
        tip += f"；⚠ {cp.get('unitWarn')}"
    if cp.get("erpName"):
        tip += f"；ERP 品名 {cp.get('erpName')}"
    return tip


def _cost_split_tip(s, cur) -> str:
    """花费的来源拆分：智能投放 / 全站智能推广 / 关键词计划（按创意 SKU 归因）。

    全站营销不在本页：它的全站投产比/全站订单行是另一套口径，单独放「⑤ 全站营销」。
    """
    kw = _n((s.get("kwCost") or {}).get(_latest_key(s)))
    if kw <= 0:
        return "花费＝智能投放商品报表 ＋ 全站智能推广（本商品本期没有归到关键词计划）"
    return (f"花费＝智能投放 ＋ 全站智能推广 ＋ 关键词计划；"
            f"其中关键词/商品定向 ¥{_money(kw)}"
            f"（按快车创意报表的落地页 SKU 归因，推广管理创意接口兜底）")


def _supply_cell(s) -> str:
    cp = s.get("costParams") or {}
    if s.get("costSource") != "erp":
        return '<td class="mono" data-v="0">—</td>'
    rate = _n(cp.get("settleRate")) * 100
    return (f'<td class="mono" data-v="{_n(cp.get("supply"))}" title="{_e(_cost_tip(s))}">'
            f'{_money(cp.get("supply"), 1)}'
            f'<span class="mini" style="color:var(--muted)"> {rate:.0f}%</span></td>')


def _roi_tip(s, roi, be) -> str:
    """ROI 悬停：平台报的是前台成交额，顺手折算成「每花 1 元真正回到我们账户多少钱」。"""
    cp = s.get("costParams") or {}
    rate = _n(cp.get("settleRate"))
    if _n(be) <= 0:
        return ("每件到手结算价扣完成本后为负（卖一件亏一件），不存在保本 ROI；"
                "这里的 ROI 只是平台口径换算，不能当成「回本」")
    if s.get("costSource") != "erp" or rate <= 0:
        return "广告 ROI = 前台成交额 ÷ 花费（平台口径）"
    return (f"前台口径：ROI {roi:.2f}（分子是消费者实付）vs 保本 {be:.2f} ⇒ 判定用这一对\n"
            f"到手结算口径：{roi:.2f} × 到手率 {rate * 100:.0f}% = {roi * rate:.2f}，"
            f"即每花 1 元广告，实际到手结算 {roi * rate:.2f} 元；"
            f"该口径保本 {cp.get('breakevenSettle')}（两对不能混用）")


def _natural_qty(m) -> float:
    """自然成交件数 = 商智成交件数 − 广告订单数（近似：广告一单一弊，仅用于量级参考）。"""
    q = _n(m.get("szQty"))
    if q <= 0:
        return 0.0
    return max(q - _n(m.get("ord")), 0.0)


def _natural_ok(m) -> bool:
    """商智成交 ≥ 广告成交 时，「相减」才有意义。

    商智的成交 T+1 只结算约一半，最近几天的商智成交常常小于广告成交；
    这时 szAmt − amt 会被夹成 0，看起来像「完全没有自然成交」，所以改判为不可算。
    阈值与 analyze2 的 adShare 一致（≤110%）。
    """
    sz, ad = _n(m.get("szAmt")), _n(m.get("amt"))
    return sz > 0 and ad <= sz * 1.1


def _be_txt(be, starred=False) -> str:
    """保本 ROI 显示：≤0 表示每件毛利为负，保本线不存在 —— 显示「亏本」而不是 0.00。"""
    b = _n(be)
    if b <= 0:
        return ('<span class="mini" style="color:var(--redink)" '
                'title="每件到手结算价 − 货款 − 运费 − 包材 − 人工 ≤ 0：卖一件亏一件，'
                '不存在保本 ROI（投得越多亏得越多）">亏本</span>')
    return f'{b:.2f}{"*" if starred else ""}'


def _sku_row(i, s, labels) -> str:
    # 整行都只用 w2（所选区间），不再回退上一期：表头写「昨日/本期花费」时，
    # 行里却出现前一期数字会自相矛盾（page_sku 已把本期无花费的 SKU 过滤掉）。
    cur = s["wins"]["w2"]
    wk = "w2"
    roi, be = _n(cur["roi"]), _n(s["breakeven"])
    gap = roi - be
    accts = ",".join(s.get("adAccounts") or [])
    pills = "".join(f'<span class="pill">{_e(labels.get(x, x))}</span>' for x in (s.get("adAccounts") or []))
    img = (f'<img src="{_e(s["img"])}" loading="lazy" alt="" onerror="this.style.visibility=\'hidden\'">'
           if s.get("img") else '<img alt="" style="visibility:hidden">')
    shops = "／".join(f'{_e(k)} ¥{_money(v)}' for k, v in (s.get("shops") or {}).items())
    spark = _spark([s["wins"][k]["roi"] for k in ("w0", "w1", "w2")], be)
    tier = s["verdict"]["tier"]
    nat_ok = _natural_ok(cur)
    if nat_ok:
        nat_html = (f'{_money(cur.get("naturalAmt"))}'
                    f'<span class="qtysub"> {_num(_natural_qty(cur), 0)}件</span>')
        nat_tip = "自然成交＝商智总成交 − 广告成交（金额口径）；件数为商智件数 − 广告订单数（近似）"
        sz_attr = net_attr = ""
        mark = ""
    else:
        # 商智 T+1 只出约一半，这时「商智 − 广告」会被夹成 0，看着像没有自然成交；
        # 与其显示一个假的 0，不如标成未定稿（—/*），等商智回补后再看。
        nat_html = '<span class="mini">—</span>'
        nat_tip = ("商智成交 < 广告成交：商智 T+1 只结算约一半（T+2~T+3 才定稿），"
                   "两个口径对不上，相减没有意义，故不给自然成交")
        sz_attr = (' title="商智成交还没出全（T+1 约一半），件数同理；'
                   '最近 1~2 天属正常滞后，2~3 天后自动补齐"')
        net_attr = ' title="商智成交未出全，净利按广告成交兜底估算，会偏低；等商智回补后再看"'
        mark = "*"
    return (
        f'<tr data-tier="{_e(tier)}" data-acct="{_e(accts)}">'
        f'<td class="mono">{i}</td>'
        f'<td class="l"><div class="prod">{img}<div><div class="nm" title="{_e(s["name"])}｜{_e(shops)}">'
        f'{_e(s["name"])}</div><div class="sid">{_e(s["skuId"])}</div></div></div></td>'
        f'<td class="l">{pills or "—"}</td>'
        f'<td class="mono" data-v="{_n(cur["cost"])}" title="{_e(_cost_split_tip(s, cur))}">'
        f'{_money(cur["cost"])}</td>'
        f'<td class="mono" data-v="{_n(cur["amt"])}">{_money(cur["amt"])}</td>'
        f'<td class="mono {_roi_cls(roi, be)}" data-v="{roi}" title="{_e(_roi_tip(s, roi, be))}">{roi:.2f}</td>'
        f'<td class="mono" data-v="{be}" title="{_e(_cost_tip(s))}">'
        f'{_be_txt(be, starred=(s.get("costSource") != "erp"))}</td>'
        f'<td class="mono" data-v="{_n(cur["ord"])}">{int(_n(cur["ord"]))}</td>'
        f'<td class="mono" data-v="{_n(cur["cpa"])}">{_num(cur["cpa"], 2)}</td>'
        f'<td class="mono" data-v="{_n(s.get("unitPrice"))}" '
        f'title="前台件单价＝商智成交额÷件数（消费者实付；扣点与京东差价已从里面扣掉才到我们手里）'
        f'{_price_fb_tip(s)}">'
        f'{_money(s.get("unitPrice"), 1)}{"*" if _price_fb(s) else ""}</td>'
        f'{_supply_cell(s)}'
        f'<td class="mono" data-v="{_n(s["grossPerOrder"])}" title="{_e(_cost_tip(s))}">{_num(s["grossPerOrder"], 1)}</td>'
        f'<td class="mono" data-v="{_n(cur.get("adShare"))}">{_pct(cur.get("adShare"))}</td>'
        f'<td class="mono" data-v="{_n(cur.get("szAmt"))}"{sz_attr}>{_money(cur.get("szAmt"))}'
        f'<span class="qtysub"> {_num(_n(cur.get("szQty")), 0)}件{mark}</span></td>'
        f'<td class="mono" data-v="{_n(cur.get("naturalAmt")) if nat_ok else 0}" title="{_e(nat_tip)}">'
        f'{nat_html}</td>'
        f'<td class="mono {"up" if _n(s["est"][wk]["netProfit"]) > 0 else "down"}" '
        f'data-v="{_n(s["est"][wk]["netProfit"])}"{net_attr}>'
        f'{_money(s["est"][wk]["netProfit"])}{mark}</td>'
        f'<td data-v="{roi}">{spark}</td>'
        f'<td class="l" title="{_e(_sku_advice(s))}">{_badge(tier)}</td>'
        f'</tr>')


def page_sku(d) -> str:
    labels = {a["key"]: a["label"] for a in d["accounts"]}
    cost_label, cost_tip = _cost_col(d)
    # 只列「所选区间内真有投放」的 SKU：以前允许回退看上两期花费，
    # 选一天时会把前一天的 SKU 混进来，和「昨日花费」表头对不上。
    skus = [s for s in d["skus"] if _n(s["wins"]["w2"]["cost"]) > 0]
    rows = [_sku_row(i + 1, s, labels) for i, s in enumerate(skus)]
    tot_cost = sum(_n(s["wins"]["w2"]["cost"]) for s in skus)
    tot_amt = sum(_n(s["wins"]["w2"]["amt"]) for s in skus)
    tot_sz = sum(_n(s["wins"]["w2"].get("szAmt")) for s in skus)
    tot_net = sum(_n(s["est"]["w2"]["netProfit"]) for s in skus)
    tier_count = {}
    for s in skus:
        tier_count[s["verdict"]["tier"]] = tier_count.get(s["verdict"]["tier"], 0) + 1
    chips = "".join(
        f'<div class="chip{" on" if k == "all" else ""}" data-f="{k}" onclick="applyTier(this)">{v}</div>'
        for k, v in [("all", f"全部 {len(skus)}")] +
        [(t, f"{t} {tier_count.get(t, 0)}") for t in ["放大", "优化", "止损", "严重亏损"] if tier_count.get(t)])
    achips = "".join(
        f'<div class="chip{" on" if k == "all" else ""}" data-a="{k}" onclick="applyAcct(this)">{v}</div>'
        for k, v in [("all", "全部账号")] + [(a["key"], a["label"]) for a in _data_accs(d)])
    kwk = "w2" if any(_n(s["wins"]["w2"]["cost"]) > 0 for s in skus) else "w1"
    kw = (d["meta"].get("kwSpend") or {}).get(kwk) or {}
    kw_note = ""
    if _n(kw.get("total")) > 0:
        if _n(kw.get("unattr")) > 0.5:
            kw_note = (f'<br>花费口径 = 智能投放 ＋ 全站智能推广 ＋ 关键词计划。本期关键词计划共 '
                       f'¥{_money(kw.get("total"))}，其中 ¥{_money(kw.get("attributed"))} 已按创意 '
                       f'SKU 归到商品，<b>¥{_money(kw.get("unattr"))} 归不到商品</b>'
                       f'（一个计划推多个 SKU / 计划已删或已下线），未计入上表 —— '
                       f'这几笔钱在账号总额里，但拆不到具体商品。')
        else:
            kw_note = (f'<br>花费口径 = 智能投放 ＋ 全站智能推广 ＋ 关键词计划；本期关键词计划 '
                       f'¥{_money(kw.get("total"))} 已全部按创意 SKU 归到商品；'
                       f'全站智能推广按 SPU 下未拉黑的 SKU 平分。')
    # 商智有缺口时，商品表这一列会偏低 —— 表头打星 + 悬停说清楚是哪几个账号缺哪几天
    sz_gap = _coverage_gap_text(d)
    sz_tip = ("商智全店全渠道成交额，下方为成交件数" +
              (f"｜数据不全：{sz_gap}（该列偏低）" if sz_gap else ""))
    sz_mark = '<span class="gapmark" title="该列有账号数据不全">*</span>' if sz_gap else ""
    empty_row = ('<tr><td colspan="18" class="l">所选区间没有任何广告花费（可换日期或账号）</td></tr>'
                 if not rows else "")
    return f"""
<div class="card">
  <h2>商品 ROI 交叉表 <span class="tagline">按 SKU 合并两个账号的广告，商智成交分店展示</span></h2>
  <p class="hint">
    共 {len(skus)} 个在所选区间有广告投放的 SKU，其中 {(d["meta"].get("costCoverage") or {}).get("skuErp", 0)} 个已接入
    ERP 真实成本（覆盖本期花费 {((d["meta"].get("costCoverage") or {}).get("costShare") or 0):.0f}%）。
    {cost_label}合计 <b>¥{_money(tot_cost)}</b>、广告成交 <b>¥{_money(tot_amt)}</b>
    （ROI {_n(tot_amt) / max(tot_cost, 1):.2f}），这些商品商智总成交 <b>¥{_money(tot_sz)}</b>，
    按成本假设估算净利 <b>¥{_money(tot_net)}</b>。
    「ROI」= 京准通平台报的广告 ROI（广告成交额 ÷ 花费，分子是消费者实付）；「保本ROI」= 该 SKU
    自己的保本线，算法是（到手结算价 − 货款 − 运费 − 包材 − 人工）÷ <b>前台件单价</b>，
    ROI 高于它才值得继续投（两者同一前台口径，可直接比大小）。标 <b>*</b> 表示 ERP 无此 SKU，按全店口径线判。
    「商智总成交」下方为该商品<b>全店全渠道成交件数</b>，「自然成交」下方为
    <b>自然成交件数</b>（商智件数 − 广告订单数，近似）。
    <b>商智成交 &lt; 广告成交</b>时（商智 T+1 只结算约一半）两个口径对不上，
    自然成交显示 <b>—</b>、预估净利标 <b>*</b>（按广告成交兜底、会偏低），2~3 天后自动恢复正常。
    「毛利/件」= 每卖一件真正赚到的钱（未扣广告费），算法是
    到手结算价 − 货款 − 运费 − 包材 − 人工，其中到手结算价 ≈ 前台件单价 × 到手率（7~9 成）。
    「商智成交」会补：商智的成交额/件数在 T+1 只结算约一半，T+2~T+3 才定稿
    （流量指标不受影响），所以最近 15 天每晚重抓，更早的天不再变动；
    最近 1~2 天的成交会低于商智当前值，属正常滞后。{kw_note}
    <br><b>全站营销（单品/新品推广）不在本页</b>：它的全站投产比/全站订单行是另一套口径，
    硬混进来会让 ROI 和订单数失真，请到「⑤ 全站营销」页单独看。
  </p>
  <div class="toolbar" id="skuChips">{chips}<span style="width:14px"></span>{achips}
    <span style="width:10px"></span>
    <input type="text" class="srch" placeholder="🔍 筛选 商品 / SKU / 账号…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="applySearch(this)">
    <span class="mini srchcount"></span>
    <span class="mini" style="margin-left:8px">点表头排序 · 悬停商品名看分店成交 · 悬停 ROI / 到手结算价看「前台口径 vs 到手口径」换算</span>
  </div>
  <div class="tblwrap">
    <table id="skuTable"><thead><tr>
      <th class="noSort">#</th>
      <th class="l noSort">商品</th>
      <th class="l">投放账号</th>
      <th data-num="1" title="{_e(cost_tip)}">{_e(cost_label)}</th><th data-num="1">成交额</th>
      <th data-num="1" title="京准通平台报的广告ROI＝广告成交额÷花费">ROI</th>
      <th data-num="1" title="该 SKU 自己的保本 ROI 线，ROI 高于它才值得继续投">保本ROI</th>
      <th data-num="1" title="广告带来的成交订单数（京准通，点击后15天归因）">促成订单</th>
      <th data-num="1">CPA</th>
      <th data-num="1" title="商智成交额 ÷ 商智成交件数，消费者实付">前台件单价</th>
      <th data-num="1">到手结算价(到手率)</th>
      <th data-num="1" title="每卖一件真正赚到的钱（未扣广告费）">毛利/件</th>
      <th data-num="1">广告占比</th>
      <th data-num="1" title="{_e(sz_tip)}">商智总成交{sz_mark}</th>
      <th data-num="1" title="商智总成交 − 广告成交；下方为自然成交件数（近似）">自然成交</th>
      <th data-num="1">预估净利</th>
      <th data-num="1">近3周ROI</th><th class="l">档位</th>
    </tr></thead><tbody>{''.join(rows) or empty_row}</tbody></table>
  </div>
</div>

<div class="card">
  <h2>ROI vs 保本线 <span class="tagline">按{cost_label}排序，默认前 15 的 SKU</span></h2>
  <p class="hint">绿色=实际 ROI 达到该商品自己的保本线；红色=低于保本线（或保本线为 0），广告纯亏。
    默认统计所选账号合并后的结果，卡片内可切单个账号、改显示条数、搜商品。</p>
  {_sku_chart_bar("chSkuRoi", d)}
  {_chart_html("chSkuRoi", tall=True)}
</div>

<div class="card">
  <h2>广告渗透率 <span class="tagline">广告成交 ÷ 该商品店铺总成交</span></h2>
  <p class="hint">越低说明越靠自然流量；接近 100% 说明这个商品的成交基本靠广告买来，一旦停投会掉量。
    没投广告或该区间无商智成交的商品不会出现在图里（渗透率不可算），可用搜索定位具体商品。</p>
  {_sku_chart_bar("chShare", d)}
  {_chart_html("chShare", tall=True)}
</div>
"""


# ---------------------------------------------------------------- 页面：调整复盘
def _adj_block(a) -> str:
    cls = {"正确": "ok", "已止损": "ok", "有问题": "bad", "有效但不彻底": "warn", "存疑": "warn"}.get(a["verdict"], "")
    b, af = a.get("before"), a.get("after")
    perf = ""
    if b and af:
        dcost, _c1 = _delta(af["dailyCost"], b["dailyCost"], better_high=False)
        droi = af["roi"] - b["roi"]
        perf = (f'<div class="mini">调整前7天：日均花费 ¥{_num(b["dailyCost"], 1)} · ROI {b["roi"]:.2f} · 日单 {_num(b["dailyOrd"], 1)}'
                f' ｜ 调整后7天：日均花费 ¥{_num(af["dailyCost"], 1)}'
                f'<span class="{_c1}">({dcost})</span> · ROI <b>{af["roi"]:.2f}</b>'
                f'<span class="{"up" if droi >= 0 else "down"}">({droi:+.2f})</span></div>')
    return (f'<div class="evt {cls}"><div class="h"><span class="t">{_e(a["time"])}</span>'
            f'<span class="a">{_e(a["plan"])}</span>{_badge(a["verdict"])}'
            f'<span class="mini">{_e(a["accountLabel"])} · {_e(a["content"])} · {_e(a["operator"])}</span></div>'
            f'<div class="opDetail">{_e(a["detail"])}</div>{perf}'
            f'<div class="mini" style="color:var(--primary)">{_e(a["note"])}</div></div>')


def page_adj(d) -> str:
    adjs = d["adjustments"]
    manual = [o for o in d["ops"] if o["manual"]]
    auto = [o for o in d["ops"] if o["kind"] == "autoBudget"]
    right = [a for a in adjs if a["verdict"] == "正确"]
    wrong = [a for a in adjs if a["verdict"] == "有问题"]
    mid = [a for a in adjs if a["verdict"] in ("有效但不彻底", "存疑", "效果不明显")]
    by_acct = {}
    for a in adjs:
        by_acct.setdefault(a["account"], []).append(a)

    _order = {"有问题": 0, "正确": 1, "有效但不彻底": 2, "存疑": 3, "效果不明显": 4, "已止损": 5,
              "待观察": 6, "观察中": 7, "无基线": 8, "无花费": 9, "无法评估": 10}
    blocks = ""
    for k, lst in by_acct.items():
        lst = sorted(lst, key=lambda a: (_order.get(a["verdict"], 99), a["time"]))
        blocks += f'<h3>{_e(lst[0]["accountLabel"])}（{len(lst)} 条调整记录）</h3>'
        blocks += "".join(_adj_block(a) for a in lst)

    # 系统自动改预算 Top
    auto_by_plan = {}
    for o in auto:
        e = auto_by_plan.setdefault(o.get("target") or "未知计划", {"n": 0, "last": "", "acct": o["accountLabel"], "detail": ""})
        e["n"] += 1
        if o["time"] > e["last"]:
            e["last"] = o["time"]
            e["detail"] = o["detail"]
    auto_rows = sorted(auto_by_plan.items(), key=lambda x: -x[1]["n"])[:15]
    auto_html = "".join(
        f'<tr><td class="l">{_e(k)}</td><td class="l">{_e(v["acct"])}</td>'
        f'<td class="mono" data-v="{v["n"]}">{v["n"]}</td>'
        f'<td class="mono">{_e(v["last"])}</td>'
        f'<td class="l opDetail">{_e(v["detail"])}</td></tr>' for k, v in auto_rows)

    return f"""
<div class="card">
  <h2>调整操作复盘 <span class="tagline">来自京准通「操作日志」，用日粒度数据对比前后 7 天</span></h2>
  <p class="hint">
    数据窗口内共 <b>{len(d["ops"])}</b> 条操作日志：人工操作 <b>{len(manual)}</b> 条、
    系统「自动提升预算」<b>{len(auto)}</b> 条。进入复盘时间线 <b>{len(adjs)}</b> 条，
    其中<b>能真正对比调整前后 7 天效果</b>的 {len(right) + len(wrong) + len(mid) + len([a for a in adjs if a["verdict"] == "已止损"])} 条 →
    <span class="up">正确 {len(right)}</span>、<span class="down">有问题 {len(wrong)}</span>、
    效果不明显/存疑 {len(mid)}、止损 {len([a for a in adjs if a["verdict"] == "已止损"])}；
    其余因新建计划 / 已删除 / 无花费，没有基线可比（报告里保留原始操作，供核对）。
  </p>
  <div class="warnbox">
    <b>最重要的发现</b>：账号B 的「自动提升预算」一直在自动加预算
    （示例：某计划预算被反复上调 300→450→675），
    人工几乎没在管预算上限。系统加预算是「因为花得出去」，不等于「因为赚得回来」——
    必须用 ROI 反过来约束它，否则预算会被低效流量吃掉。
  </div>
  {_chart_html("chAdj", tall=True)}
</div>

<div class="card">
  <h2>人工调整时间线 <span class="tagline">按账号分组，绿=正确 红=有问题 黄=存疑</span></h2>
  <p class="hint">
    「调整前7天 / 调整后7天」为该计划在操作当日的日粒度前后对比；新计划或无数据的调整标注为无法评估。
  </p>
  {blocks or '<p class="hint">窗口内没有可评估的人工调整。</p>'}
</div>

<div class="card">
  <h2>系统自动改预算 Top <span class="tagline">这些不是人做的，但直接影响花费</span></h2>
  <p class="hint">同一计划被系统反复加预算的次数。「自动提升预算」通常由「稳赚计划 / 智能出价」触发，建议改为固定预算或关闭自动提预算。</p>
  <div class="tblwrap short">
    <table><thead><tr><th class="l noSort">计划</th><th class="l noSort">账号</th>
      <th data-num="1">自动加预算次数</th><th class="mono noSort">最近一次</th><th class="l noSort">最近内容</th></tr></thead>
      <tbody>{auto_html}</tbody></table>
  </div>
</div>
"""


# ---------------------------------------------------------------- 页面：计划明细
def page_plan(d) -> str:
    cost_label, _cost_tip = _cost_col(d)
    # 两个视图共用同一批计划：只保留所选区间真有投放的，避免「区间详细」里
    # 出现一堆本期 0 花费、只能靠回退上一期才有数的行。
    plans = [p for p in d["plans"] if _n(p["wins"]["w2"]["cost"]) > 0]
    plans.sort(key=lambda p: -_n(p["wins"]["w2"]["cost"]))
    tier_count = {}
    for p in plans:
        tier_count[p["tier"]] = tier_count.get(p["tier"], 0) + 1

    detail_rows, trend_rows = [], []
    for i, p in enumerate(plans):
        m = p["wins"]["w2"]
        roi, be = _n(m["roi"]), _n(p["breakeven"])
        head = (f'<td class="mono">{i + 1}</td>'
                f'<td class="l"><b>{_e(p["name"])}</b><div class="sid">{_e(p["campaignId"])}</div></td>'
                f'<td class="l">{_e(p["accountLabel"])}</td>'
                f'<td class="l">{_e(p["typeLabel"])}</td>')
        tail = f'<td class="l" title="{_e(_plan_advice(p))}">{_badge(p["tier"])}</td></tr>'
        detail_rows.append(
            f'<tr data-acct="{_e(p["account"])}" data-tier="{_e(p["tier"])}">' + head +
            f'<td class="mono" data-v="{_n(m["cost"])}">{_money(m["cost"])}</td>'
            f'<td class="mono" data-v="{_n(m["amt"])}">{_money(m["amt"])}</td>'
            f'<td class="mono {_roi_cls(roi, be)}" data-v="{roi}">{roi:.2f}</td>'
            f'<td class="mono" data-v="{be}">{_be_txt(be, starred=not p.get("costMapped"))}</td>'
            f'<td class="mono" data-v="{_n(m["ord"])}">{int(_n(m["ord"]))}</td>'
            f'<td class="mono" data-v="{_n(m["cpa"])}">{_num(m["cpa"], 2)}</td>'
            f'<td class="mono" data-v="{_n(m["clk"])}">{int(_n(m["clk"]))}</td>'
            f'<td class="mono" data-v="{_n(m["ctr"])}">{_num(m["ctr"], 2)}%</td>'
            f'<td class="mono" data-v="{_n(m["cpc"])}">{_num(m["cpc"], 2)}</td>' + tail)

        cells = head
        for k in ("w0", "w1", "w2"):
            w = p["wins"][k]
            cells += (f'<td class="mono" data-v="{_n(w["cost"])}">{_money(w["cost"])}</td>'
                      f'<td class="mono {_roi_cls(w["roi"], p["breakeven"])}" '
                      f'data-v="{_n(w["roi"])}">{_n(w["roi"]):.2f}</td>')
        droi = _n(p["wins"]["w2"]["roi"]) - _n(p["wins"]["w0"]["roi"])
        cells += (f'<td class="mono {"up" if droi >= 0 else "down"}" data-v="{droi}">{droi:+.2f}</td>'
                  f'<td data-v="{_n(p["wins"]["w2"]["roi"])}">'
                  f'{_spark([p["wins"][k]["roi"] for k in ("w0", "w1", "w2")], p["breakeven"])}</td>')
        trend_rows.append(f'<tr data-acct="{_e(p["account"])}" data-tier="{_e(p["tier"])}">' + cells + tail)

    achips = "".join(f'<div class="chip{" on" if k == "all" else ""}" data-a="{k}" onclick="applyAcct(this)">{v}</div>'
                     for k, v in [("all", f"全部 {len(plans)}")] + [(a["key"], a["label"]) for a in _data_accs(d)])
    empty_row = ('<tr><td colspan="14" class="l">所选区间没有任何广告投放的计划（可换日期或账号）</td></tr>'
                 if not detail_rows else "")
    empty_trend = ('<tr><td colspan="13" class="l">所选区间没有任何广告投放的计划（可换日期或账号）</td></tr>'
                   if not trend_rows else "")
    return f"""
<div class="card">
  <h2>计划明细 <span class="tagline">概览口径，按账号区分</span>
    <span class="vswitch">
      <button type="button" class="on" data-v="detail" onclick="planView(this,'detail')">区间详细</button>
      <button type="button" data-v="trend" onclick="planView(this,'trend')">三期趋势</button>
    </span>
  </h2>
  <p class="hint">
    「概览」里的计划包含智能化 / 关键词 / 全站智能推广三种类型，口径与智能投放报表略有差异（订单口径）。
    全站营销（单品/新品推广）的 ROI 与订单行是另一套口径，<b>不并入本页</b>，请到「⑤ 全站营销」页单独看。
    放大 {tier_count.get("放大", 0)} 个 · 优化 {tier_count.get("优化", 0)} 个 ·
    止损 {tier_count.get("止损", 0)} 个 · 未投放 {tier_count.get("未投放", 0)} 个。
    默认「区间详细」只看所选区间的花费 / 成交 / ROI；切到「三期趋势」看 w0 / w1 / w2 的环比与走势。
  </p>
  <div class="toolbar" id="planChips">{achips}
    <span style="width:10px"></span>
    <input type="text" class="srch" placeholder="🔍 筛选 计划 / 账号 / 类型…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="applySearch(this)">
    <span class="mini srchcount"></span>
    <span class="mini" style="margin-left:8px">悬停档位看具体建议</span>
  </div>
  <div class="tblwrap" data-pview="detail">
    <table><thead><tr><th class="noSort">#</th><th class="l noSort">计划</th><th class="l noSort">账号</th>
      <th class="l noSort">类型</th>
      <th data-num="1">{_e(cost_label)}</th><th data-num="1">成交额</th>
      <th data-num="1" title="京准通平台报的广告ROI＝广告成交额÷花费">ROI</th>
      <th data-num="1" title="计划内商品按成交额加权的保本 ROI">保本ROI</th>
      <th data-num="1">促成订单</th><th data-num="1">CPA</th>
      <th data-num="1">点击</th><th data-num="1">CTR</th><th data-num="1">CPC</th>
      <th class="l noSort">档位</th>
    </tr></thead><tbody>{''.join(detail_rows) or empty_row}</tbody></table>
  </div>
  <div class="tblwrap" data-pview="trend" style="display:none">
    <table><thead><tr><th class="noSort">#</th><th class="l noSort">计划</th><th class="l noSort">账号</th>
      <th class="l noSort">类型</th>
      <th class="mono noSort">w0花费</th><th class="mono noSort">w0ROI</th>
      <th class="mono noSort">w1花费</th><th class="mono noSort">w1ROI</th>
      <th class="mono noSort">w2花费</th><th class="mono noSort">w2ROI</th>
      <th data-num="1">ROI变化</th><th data-num="1">3周ROI</th><th class="l noSort">档位</th>
    </tr></thead><tbody>{''.join(trend_rows) or empty_trend}</tbody></table>
  </div>
</div>
"""


# ---------------------------------------------------------------- 页面：全站营销
def page_swa(d) -> str:
    """全站营销独立页：平台口径的 SPU 计划 + 生效商品 + 未生效商品。

    不放进商品ROI/计划明细：全站投产比、全站订单行的统计口径与快车/智能投放不同，
    混在一起会让 ROI 和订单数对不上。
    """
    swa = d.get("swa") or {}
    plans = [p for p in (swa.get("plans") or []) if _n(p["wins"]["w2"]["cost"]) > 0]
    accts = swa.get("accounts") or []
    tot_cost = round(sum(_n(p["wins"]["w2"]["cost"]) for p in plans), 2)
    tot_amt = round(sum(_n(p["wins"]["w2"]["amt"]) for p in plans), 2)
    tot_ord = int(sum(_n(p["wins"]["w2"]["ord"]) for p in plans))
    tot_roi = round(tot_amt / tot_cost, 2) if tot_cost else 0.0

    acct_rows = "".join(
        f'<tr><td class="l"><b>{_e(a.get("label"))}</b></td>'
        f'<td class="mono">{_money(a.get("cost"))}</td>'
        f'<td class="mono">{_money(a.get("amt"))}</td>'
        f'<td class="mono up">{a.get("roi", 0):.2f}</td>'
        f'<td class="mono">{int(a.get("ord") or 0)}</td>'
        f'<td class="mono">{int(a.get("newCustomers") or 0)}</td>'
        f'<td class="mono">{int(a.get("plans") or 0)}</td></tr>'
        for a in accts)

    plan_rows = "".join(
        f'<tr><td class="l"><b>{_e(p.get("name"))}</b>'
        f'<div class="sid">SPU {_e(p.get("spu"))} · {_e(p.get("typeLabel"))}</div></td>'
        f'<td class="l">{_e(p.get("accountLabel"))}</td>'
        f'<td class="mono">{_money(p["wins"]["w2"]["cost"])}</td>'
        f'<td class="mono">{_money(p["wins"]["w2"]["amt"])}</td>'
        f'<td class="mono up">{_n(p["wins"]["w2"]["roi"]):.2f}</td>'
        f'<td class="mono">{int(_n(p["wins"]["w2"]["ord"]))}</td>'
        f'<td class="mono">{_num(p["wins"]["w2"]["cpa"], 2)}</td>'
        f'<td class="mono">{int(_n(p["wins"]["w2"]["imp"]))}</td>'
        f'<td class="mono">{int(_n(p["wins"]["w2"]["clk"]))}</td>'
        f'<td class="mono">{_num(p["wins"]["w2"]["ctr"], 2)}%</td>'
        f'<td class="mono">{_num(p["wins"]["w2"]["cpc"], 2)}</td>'
        f'<td class="mono">{int(_n(p.get("newCustomers")))}</td>'
        f'<td class="mono">{int(_n(p.get("skuCount")))}</td></tr>'
        for p in plans)

    blocks = []
    for p in plans:
        mem_rows = "".join(
            f'<tr><td class="l">{_e(x.get("name"))}</td>'
            f'<td class="mono">{_e(x.get("skuId"))}</td>'
            f'<td class="mono">{_money(x.get("szAmt"))}</td>'
            f'<td class="mono">{int(_n(x.get("szOrders")))}</td>'
            f'<td class="mono">{_num(x.get("szQty"), 1)}</td>'
            f'<td class="mono" title="平台只给 SPU 汇总，这里按生效商品均分">{_money(x.get("cost"))}</td>'
            f'<td class="mono" title="按该商品商智成交占比分摊">{_money(x.get("amt"))}</td>'
            f'<td class="mono">{_num(x.get("roi"), 2)}</td></tr>'
            for x in (p.get("members") or []))
        inactive = p.get("inactive") or []
        inact_html = ""
        if inactive:
            inact_html = ("<p class='hint'>未生效商品（黑名单 / 供应商简码不一致等，不参与投放）："
                          + "；".join(f'{_e(x.get("name"))}（{_e(x.get("skuId"))}）'
                                     for x in inactive) + "</p>")
        blocks.append(f"""
<div class="card" style="margin-top:14px">
  <h3>{_e(p.get("name"))} <span class="mini">SPU {_e(p.get("spu"))} · {len(p.get("members") or [])} 个生效商品</span></h3>
  <div class="tblwrap">
    <table><thead><tr>
      <th class="l noSort">生效商品</th><th class="noSort">SKU</th>
      <th data-num="1">商智成交额</th><th data-num="1">商智订单</th><th data-num="1">商智件数</th>
      <th data-num="1">分摊花费<br><span class="mini">生效商品均分</span></th>
      <th data-num="1">分摊成交<br><span class="mini">按商智占比</span></th>
      <th data-num="1">分摊ROI<br><span class="mini">仅参考</span></th>
    </tr></thead><tbody>{mem_rows or '<tr><td class="l" colspan="8">没有拿到该 SPU 的生效商品列表</td></tr>'}</tbody></table>
  </div>
  <p class="hint">分摊值只用于看商品结构；平台没有 SKU 级花费/成交，计划真实效果以上方 SPU 计划行为准。</p>
  {inact_html}
</div>""")

    return f"""
<div class="card">
  <h2>全站营销 <span class="tagline">独立口径，不与快车/智能投放混算</span></h2>
  <div class="warn" style="line-height:1.8">{_e(swa.get("caliber") or "")}</div>
  <p class="hint">
    本页合计：花费 <b>¥{_money(tot_cost)}</b>、全站交易额 <b>¥{_money(tot_amt)}</b>、
    全站投产比 <b>{tot_roi:.2f}</b>、全站订单行 <b>{tot_ord}</b>。
    计划名/推广位展示的只是 SPU 的代表商品，实际可能同时投多个生效商品，
    所以下面按 SPU 计划 + 生效商品两层展示。
  </p>
  <div class="tblwrap">
    <table><thead><tr>
      <th class="l noSort">账号</th><th data-num="1">花费</th><th data-num="1">全站交易额</th>
      <th data-num="1">全站投产比</th><th data-num="1">全站订单行</th>
      <th data-num="1">180天新客</th><th data-num="1">计划数</th>
    </tr></thead><tbody>{acct_rows or '<tr><td class="l" colspan="7">所选区间没有全站营销数据</td></tr>'}</tbody></table>
  </div>
</div>
<div class="card" style="margin-top:14px">
  <h3>SPU 计划明细</h3>
  <p class="hint">全站投产比 = 全站交易额 ÷ 花费；全站订单行是全站归因订单，不要和「④ 计划明细」的促成订单直接相加。</p>
  <div class="tblwrap">
    <table><thead><tr>
      <th class="l noSort">计划 / SPU</th><th class="l noSort">账号</th>
      <th data-num="1">花费</th><th data-num="1">全站交易额</th><th data-num="1">全站投产比</th>
      <th data-num="1">全站订单行</th><th data-num="1">全站订单成本</th>
      <th data-num="1">展现</th><th data-num="1">点击</th><th data-num="1">CTR</th><th data-num="1">CPC</th>
      <th data-num="1">180天新客</th><th data-num="1">生效商品</th>
    </tr></thead><tbody>{plan_rows or '<tr><td class="l" colspan="13">所选区间没有全站营销计划</td></tr>'}</tbody></table>
  </div>
</div>
{''.join(blocks)}
"""


# ---------------------------------------------------------------- 页面：搜索词诊断
def _word_pills(items, kind) -> str:
    if not items:
        return '<span class="mini">无</span>'
    out = []
    for w in items[:40]:
        cls = "b-grow" if kind == "good" else ("b-stop" if kind == "waste" else "b-opt")
        out.append(f'<span class="badge {cls}" style="margin:2px 4px 2px 0;font-weight:600" '
                   f'title="花费 ¥{_money(w["cost"])} · 成交 ¥{_money(w["amt"])} · {w["ord"]}单 · ROI {_n(w["roi"]):.2f}">'
                   f'{_e(w["word"])} <span style="opacity:.75">¥{_money(w["cost"])}/{_n(w["roi"]):.1f}</span></span>')
    return "".join(out)


WLABEL = {"kw": "关键词推广", "smart": "智能化推广", "other": "其他推广"}


def _wtype_of(name, t):
    """把搜索词分组按推广类型归类：关键词推广 / 智能化推广 / 其他。

    智能化(61)与全站智能推广(153)的词由系统自动调控、人工改不了，必须与关键词计划分开看。
    搜索词接口只回计划名（没有 campaignType），所以先拿计划名回查 d["plans"]，
    查不到再按计划名里的「智能 / 关键词 / 快车」兜底判断。
    """
    if t == 2:
        return "kw"
    if t in (61, 153):
        return "smart"
    nm = name or ""
    if "智能" in nm:
        return "smart"
    if "关键词" in nm or "快车" in nm:
        return "kw"
    return "other"


def page_word(d) -> str:
    # 搜索词接口只有计划名、没有 campaignType，用 d["plans"] 的 (账号, 计划名) 回查推广类型
    tmap = {}
    for p in (d.get("plans") or []):
        nm = (p.get("name") or "").strip()
        if nm:
            tmap[(p.get("account"), nm)] = p.get("type")

    def _picked(v):
        """该计划要看的词：优先搜索词；快车关键词计划没有搜索词明细，改用关键词。"""
        if v.get("sw"):
            return v["sw"], "搜索词"
        return (v.get("kw") or []), "关键词"

    out = []
    for a in _data_accs(d):
        k = a["key"]
        wins = d["words"].get(k) or {}
        wk = "w2" if wins.get("w2") else ("w1" if wins.get("w1") else "w0")
        per = wins.get(wk) or {}
        agg = {"good": [], "waste": [], "low": []}
        blocks = []
        counts = {"kw": 0, "smart": 0, "other": 0}
        order = sorted(per.items(), key=lambda x: -sum(w["cost"] for w in _picked(x[1])[0]))[:14]
        for cid, v in order:
            ws, src = _picked(v)
            if not ws:
                continue
            wt = _wtype_of(cid, tmap.get((k, (cid or "").strip())))
            counts[wt] += 1
            g = [w for w in ws if w["kind"] == "good"][:12]
            wa = [w for w in ws if w["kind"] == "waste"][:12]
            lo = [w for w in ws if w["kind"] == "low"][:8]
            agg["good"] += [w for w in ws if w["kind"] == "good"]
            agg["waste"] += [w for w in ws if w["kind"] == "waste"]
            agg["low"] += [w for w in ws if w["kind"] == "low"]
            cost = sum(w["cost"] for w in ws)
            roi = sum(w["amt"] for w in ws) / cost if cost else 0
            scope = "搜索词下" if src == "搜索词" else "关键词下"
            blocks.append(f"""
<div data-wtype="{wt}" style="border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:10px">
  <div style="display:flex;justify-content:space-between;gap:12px;align-items:baseline;flex-wrap:wrap">
    <b>{_e(cid)}</b> <span class="pill">{WLABEL[wt]} · {src}</span>
    <span class="mini">{scope}：花费 ¥{_money(cost)} · ROI {roi:.2f} · 高效 {len(g)} / 废词 {len(wa)} / 低效 {len(lo)}</span>
  </div>
  <div style="margin-top:8px"><span class="mini">✅ 高效（提价/加词）</span><br>{_word_pills(g, "good")}</div>
  <div style="margin-top:8px"><span class="mini">🚫 0 单废词（直接否定）</span><br>{_word_pills(wa, "waste")}</div>
  <div style="margin-top:8px"><span class="mini">⚠️ 低效（降价或精准否定）</span><br>{_word_pills(lo, "low")}</div>
</div>""")
        wa_cost = sum(w["cost"] for w in agg["waste"])
        wa_top = sorted(agg["waste"], key=lambda x: -x["cost"])[:8]
        chips = "".join(
            f'<div class="chip{" on" if ck == "all" else ""}" data-w="{ck}" onclick="applyWordType(this)">{_e(cv)}</div>'
            for ck, cv in [("all", f"全部 {sum(counts.values())}"),
                           ("kw", f"关键词 {counts['kw']}"),
                           ("smart", f"智能化 {counts['smart']}"),
                           ("other", f"其他 {counts['other']}")])
        out.append(f"""
<div class="card">
  <h2>{_e(a["label"])} · 搜索词诊断 <span class="tagline">{_e(wk)} 窗口，按花费排序前 14 个计划</span></h2>
  <p class="hint">
    高效 {len(agg["good"])} 个 · 0单废词 {len(agg["waste"])} 个（浪费 ¥{_money(wa_cost)}）· 低效 {len(agg["low"])} 个。
    判定标准：高效=订单≥2 且 ROI&gt;该计划保本线；废词=花费≥3 且 0 单；低效=花费≥10 且 ROI&lt;该计划保本线。
    关键词推广计划看「关键词」，智能化 / 全站智能推广计划看「搜索词」。
  </p>
  <div class="toolbar" style="margin:2px 0 6px">{chips}</div>
  <p class="mini" style="margin:0 0 10px">智能化 / 全站智能推广计划的词由系统自动调控，<b>不能手工增删</b>；要调词请切到「关键词」。</p>
  <div class="dangerbox"><b>最该否定的词</b>：{'、'.join(f'{_e(w["word"])}(¥{_money(w["cost"])})' for w in wa_top) or '无'}</div>
  {''.join(blocks) or '<p class="hint">该账号本窗口没有搜索词 / 关键词数据。</p>'}
</div>""")
    return "".join(out)


# ---------------------------------------------------------------- 页面：快车 SOP 体检
# 规则全部来自《1小时吃透快车：选词·出价·调整》08 期（吕双庆，2026-04-20）。
# 这一页只做「代码可复算的确定性检查」，不做语义推断；AI 深度解读在上方 AI 卡片。
_SOP_RULES = [
    ("排名", "出价 × 质量分", "出价高 ≠ 排名高；新品质量分低时别硬抢 TOP1"),
    ("扣费", "下一名出价 × 下一名质量分 ÷ 你的质量分 + 0.01", "出价只是参与下一名竞争的筹码"),
    ("质量分", "基础 / 相关性 / 创意(CTR) / 转化(CVR)", "没有后台数值，用「平均点击成本是否持续下降」观测"),
    ("选词", "精准长尾 70% + 品类核心大词 30%", "三级类目下选；建车期 20~50 个词"),
    ("初始出价", "长尾=行业均值×0.8~1.0；核心大词=×1.10~1.20", "先比行业均值，再按词型定档"),
    ("最终出价", "基础出价 × 时间折扣 × 人群溢价 × 抢排名溢价", "乘法链，不是加法；新品期不圈人群、不溢价"),
    ("日预算", "日均点击成本 × 50~100 点击", "主推只放 1 个 SKU，预算才集中"),
    ("调整节奏", "至少跑 3~4 天再动", "单日数据无代表性；四指标分开归因"),
    ("否定词", "关键词 → 计划 → 单元 → 关键词 → 否定词设置", "高消耗 0 产出直接加黑"),
    ("入口限制", "智能化 / 全站智能推广没有否定词入口", "只能改目标投产比/预算/商品黑名单（≤10 SKU）"),
]


def _sop_tone(v: str) -> str:
    """把 SOP 结论映射到颜色：放大=绿，收缩=红，观察=灰，其余=琥珀。"""
    if v == "可放大":
        return "ok"
    if v in ("建议收缩", "需改造"):
        return "bad"
    if v in ("先观察",):
        return "info"
    return "warn"


def _sop_tone2(v: str) -> str:
    """详情卡里的 tone 可能直接是 ok/warn/bad/info，也可能是结论词。"""
    return v if v in ("ok", "warn", "bad", "info") else _sop_tone(v)


def _sop_days(d) -> int:
    from datetime import date
    r = (d.get("meta") or {}).get("range") or {}
    try:
        s = date.fromisoformat(str(r.get("start") or ""))
        e = date.fromisoformat(str(r.get("end") or ""))
        return max((e - s).days + 1, 1)
    except Exception:  # noqa: BLE001
        return 7


def _sop_bank(d, acct, name, wk):
    pv = ((d.get("words") or {}).get(acct) or {}).get(wk, {}).get(name) or {}
    kw, sw = pv.get("kw") or [], pv.get("sw") or []
    if kw:
        return kw, "关键词"
    if sw:
        return sw, "搜索词"
    return [], ""


def _sop_ops(d, acct, cid, name):
    from datetime import date
    out = []
    for o in (d.get("ops") or []):
        if not o.get("manual") or o.get("account") != acct:
            continue
        if str(o.get("targetId") or "") == str(cid):
            out.append(o)
            continue
        t = (o.get("target") or "").strip()
        if t and (t in name or name in t):
            out.append(o)
    days = []
    for o in out:
        try:
            days.append(date.fromisoformat(str(o["time"])[:10]))
        except Exception:  # noqa: BLE001
            pass
    return out, days


def _sop_check(d, p, days: int, end_day) -> dict:
    """一个计划的 SOP 自检：返回 checks / 结论 / 可复制动作。"""
    wk = "w2" if _n(p["wins"]["w2"]["cost"]) > 0 else "w1"
    m = p["wins"][wk]
    be = _n(p.get("breakeven"))
    margin = _n(p.get("planMargin")) or ((1 / be) if be > 0 else 0)
    aov, cvr, cpc = _n(m.get("aov")), _n(m.get("cvr")) / 100.0, _n(m.get("cpc"))
    be_cpc = aov * cvr * margin if (aov > 0 and cvr > 0 and margin > 0) else 0.0
    clicks_day = _n(m.get("clk")) / days
    bank, src = _sop_bank(d, p["account"], p.get("name") or "", wk)
    smart = p.get("type") in (61, 153) or "智能" in (p.get("name") or "")
    waste = [w for w in bank if w.get("kind") == "waste"]
    low = [w for w in bank if w.get("kind") == "low"]
    good = [w for w in bank if w.get("kind") == "good"]
    bad_words = sorted(waste + low, key=lambda x: -_n(x.get("cost")))[:8]
    boost_words = sorted(good, key=lambda x: -_n(x.get("roi")))[:6]
    ops, opdays = _sop_ops(d, p["account"], p["campaignId"], p.get("name") or "")

    checks = []   # (item, status, tone, evidence, action)

    # 1) 日点击（课程：50~100 点击/天）
    if clicks_day <= 0:
        checks.append(("日点击", "无数据", "info", "所选区间没有点击", "先确认计划在投、预算未耗尽"))
    elif clicks_day < 50:
        checks.append(("日点击", "不足", "warn", f"日均 {clicks_day:.0f} 点击（课程建议 50~100）",
                       "先确认 ROI≥保本，再提预算/出价或补词；不要为了凑点击盲加价"))
    else:
        checks.append(("日点击", "达标", "ok", f"日均 {clicks_day:.0f} 点击",
                       "点击量已够，把精力放到词效率与转化率"))

    # 2) 出价空间（保本 CPC = AOV × CVR × 毛利率）
    if be_cpc > 0 and cpc > 0:
        gap = (be_cpc - cpc) / be_cpc
        if gap >= 0.15:
            checks.append(("出价空间", "有提价空间", "ok",
                           f"实际 CPC ¥{cpc:.2f} < 保本 CPC ¥{be_cpc:.2f}（余量 {gap * 100:.0f}%）",
                           "按课程把核心大词抬到行业均值 +10%~20%，或抢排名/单独建计划；"
                           "最终出价 = 基础 × 时间 × 人群 × 抢排名"))
        elif gap >= -0.05:
            checks.append(("出价空间", "接近保本", "warn",
                           f"实际 CPC ¥{cpc:.2f} ≈ 保本 CPC ¥{be_cpc:.2f}（余量 {gap * 100:.0f}%）",
                           "先不加价，观察 3 天；ROI 仍 ≥ 保本再小步提价，优先提高效词"))
        else:
            checks.append(("出价空间", "已超保本", "bad",
                           f"实际 CPC ¥{cpc:.2f} > 保本 CPC ¥{be_cpc:.2f}（超出 {-gap * 100:.0f}%）",
                           "降基础出价/关人群与抢排名溢价；把超出的花费拿去做否定词或降价"))
    else:
        checks.append(("出价空间", "无法计算", "info", "缺 AOV / CVR / 毛利率",
                       "先补齐成本与转化数据，再判断提价空间"))

    # 3) 词量与词结构
    if smart:
        checks.append(("词量", "不适用", "info", "智能化/全站由系统自动选词",
                       "不人工加词；把精力放在商品黑名单、目标投产比与预算"))
    elif bank:
        n = len(bank)
        if n < 20:
            checks.append(("词量", "不足", "warn", f"{src}样本 {n} 个（建车期建议 20~50）",
                           "补精准长尾词：长尾 70% + 品类核心大词 30%，三级类目下选"))
        elif n > 50:
            checks.append(("词量", "偏多", "warn", f"{src}样本 {n} 个（建议 20~50）",
                           "先砍 0 单/低 ROI 词，再补长尾；词太多会摊薄预算"))
        else:
            checks.append(("词量", "达标", "ok", f"{src}样本 {n} 个",
                           "按花费排序每周扫一遍，保持 70% 长尾 / 30% 核心大词"))
    else:
        checks.append(("词量", "无词数据", "info", "本区间没有该计划的搜索词/关键词明细",
                       "换到有词数据的窗口，或先在报表中心抓词"))

    # 4) 否定词 / 词效率
    if bank and (waste or low):
        cost_wa = sum(_n(w.get("cost")) for w in waste + low)
        if smart:
            checks.append(("否定词入口", "不可用", "bad",
                           f"废词 {len(waste)} / 低效 {len(low)} 个，花费 ¥{cost_wa:,.0f}",
                           "智能化/全站智能推广没有否定词入口：改商品黑名单（≤10 SKU），"
                           "或降目标投产比/智能出价；不要承诺否定词"))
        else:
            checks.append(("词效率", "需处理", "warn",
                           f"废词 {len(waste)} / 低效 {len(low)} 个，花费 ¥{cost_wa:,.0f}",
                           "在 关键词→计划→单元→关键词→否定词设置 加黑高消耗 0 产出词；"
                           "先跨 2 个窗口确认，避免误否高效大词"))
    elif bank:
        checks.append(("词效率", "达标", "ok", "样本内没有高消耗 0 产出词",
                       "保持；继续按花费降序每周扫词"))

    # 5) 观察周期（课程：至少 3~4 天再动）
    recent_gap = None
    if opdays:
        last = max(opdays)
        try:
            recent_gap = (end_day - last).days
        except Exception:  # noqa: BLE001
            recent_gap = None
        closing = sorted(opdays)
        gaps = [(closing[i + 1] - closing[i]).days for i in range(len(closing) - 1)]
        if recent_gap is not None and recent_gap < 3:
            checks.append(("观察周期", "不足", "warn",
                           f"最近调整 {last}，距今 {recent_gap} 天",
                           "课程要求至少跑 3~4 天再动；先观察，别继续改出价/预算"))
        else:
            checks.append(("观察周期", "达标", "ok",
                           f"最近调整 {last}，距今 {recent_gap} 天" if recent_gap is not None else f"最近调整 {last}",
                           "已跑够观察期，可按展现/CTR/CVR/ROI 分开归因再决策"))
        if len(opdays) >= 3 and gaps and min(gaps) < 3:
            checks.append(("调整频率", "过频", "warn",
                           f"区间内人工调整 {len(opdays)} 次，最短间隔 {min(gaps)} 天",
                           "同一计划 3 天内反复改会让数据不可归因；固定一个观察窗口再动"))
    else:
        checks.append(("观察周期", "无近期调整", "info", "区间内没有人工操作",
                       "可直接按当前数据决策；改完后至少留 3~4 天观察"))

    # 结论
    tone_rank = {"bad": 3, "warn": 2, "ok": 1, "info": 0}
    worst = max((tone_rank.get(c[2], 0) for c in checks), default=0)
    tier = p.get("tier") or ""
    if recent_gap is not None and recent_gap < 3:
        verdict = "先观察"
    elif tier in ("止损", "严重亏损"):
        verdict = "建议收缩"
    elif tier == "放大" and worst <= 1:
        verdict = "可放大"
    elif worst >= 2:
        verdict = "需改造"
    else:
        verdict = "可优化"

    return {"wk": wk, "m": m, "be": be, "be_cpc": be_cpc, "cpc": cpc,
            "clicks_day": clicks_day, "bank": bank, "src": src, "smart": smart,
            "waste": waste, "low": low, "good": good,
            "bad_words": bad_words, "boost_words": boost_words,
            "ops": ops, "recent_gap": recent_gap,
            "checks": checks, "verdict": verdict}


def page_playbook(d) -> str:
    days = _sop_days(d)
    r = (d.get("meta") or {}).get("range") or {}
    from datetime import date
    try:
        end_day = date.fromisoformat(str(r.get("end") or ""))
    except Exception:  # noqa: BLE001
        end_day = date.today()

    plans = [p for p in (d.get("plans") or [])
             if _n(p["wins"]["w2"]["cost"]) + _n(p["wins"]["w1"]["cost"]) > 0]
    plans.sort(key=lambda p: -(_n(p["wins"]["w2"]["cost"]) + _n(p["wins"]["w1"]["cost"])))
    rows, checks_by = [], {}
    for i, p in enumerate(plans):
        c = _sop_check(d, p, days, end_day)
        checks_by[id(p)] = c
        w = p["wins"][c["wk"]]
        be_cpc = f'¥{c["be_cpc"]:.2f}' if c["be_cpc"] > 0 else "—"
        words_cell = (f'不适用（系统选词）' if c["smart"]
                      else (f'样本 {len(c["bank"])}<div class="mini">好 {len(c["good"])} / 废 {len(c["waste"])} / 低 {len(c["low"])}</div>'
                            if c["bank"] else '无词数据'))
        recent = f'{c["recent_gap"]} 天前' if c["recent_gap"] is not None else "无"
        rows.append(
            f'<tr>'
            f'<td class="l"><b>{_e(p["name"])}</b><div class="sid">{_e(p["accountLabel"])} · {_e(p["campaignId"])}</div></td>'
            f'<td class="l">{_e(p["typeLabel"])}</td>'
            f'<td class="mono">¥{_money(w["cost"])}</td>'
            f'<td class="mono {_roi_cls(w["roi"], p["breakeven"])}">{_n(w["roi"]):.2f}</td>'
            f'<td class="mono">{_be_txt(p["breakeven"])}</td>'
            f'<td class="mono">¥{c["cpc"]:.2f}<div class="mini">保本 {be_cpc}</div></td>'
            f'<td class="mono">{c["clicks_day"]:.0f}</td>'
            f'<td class="l">{words_cell}</td>'
            f'<td class="l">{recent}</td>'
            f'<td class="l"><span class="sopv {_sop_tone(c["verdict"])}">{_e(c["verdict"])}</span></td>'
            f'</tr>')

    n_low_click = sum(1 for p in plans if checks_by[id(p)]["clicks_day"] < 50)
    n_room = sum(1 for p in plans if any(x[1] == "有提价空间" for x in checks_by[id(p)]["checks"]))
    n_smart = sum(1 for p in plans if checks_by[id(p)]["smart"])
    n_recent = sum(1 for p in plans if (checks_by[id(p)]["recent_gap"] or 99) < 3)

    detail = []
    for p in plans[:8]:
        c = checks_by[id(p)]
        m = c["m"]
        items = "".join(
            f'<div class="sopitem"><b class="{_sop_tone2(x[2])}">{_e(x[1])}</b> '
            f'<span class="sopk">{_e(x[0])}</span>'
            f'<div class="mini">{_e(x[3])}</div>'
            f'<div class="sopact">{_e(x[4])}</div></div>'
            for x in c["checks"])
        bad = _word_pills([w for w in c["bad_words"]], "waste")
        good = _word_pills([w for w in c["boost_words"]], "good")
        if c["smart"]:
            neg_block = ('<div class="b"><b>否定词入口：</b>'
                         '<span class="down">不可用</span> —— 智能化/全站智能推广没有否定词设置，'
                         '只能改目标投产比/预算/商品黑名单（≤10 SKU）</div>')
        else:
            neg_block = (f'<div class="b"><b>可否定（高消耗 0 单/低 ROI）：</b>{bad}</div>'
                         f'<div class="b"><b>可提价（高效词）：</b>{good}</div>')
        detail.append(f"""
<div class="sopcard">
  <div class="sophd"><b>{_e(p["name"])}</b>
    <span class="sopv {_sop_tone2(c["verdict"])}">{_e(c["verdict"])}</span>
    <span class="mini">{_e(p["typeLabel"])} · {_e(p["accountLabel"])} · {c["wk"]} 窗口</span>
  </div>
  <div class="sopmetrics">
    <span>花费 <b>¥{_money(m["cost"])}</b></span>
    <span>ROI <b class="{_roi_cls(m["roi"], p["breakeven"])}">{_n(m["roi"]):.2f}</b> / 保本 {_be_txt(p["breakeven"])}</span>
    <span>CTR <b>{_n(m["ctr"]):.2f}%</b></span>
    <span>CVR <b>{_n(m["cvr"]):.2f}%</b></span>
    <span>CPC <b>¥{c["cpc"]:.2f}</b></span>
    <span>点击/天 <b>{c["clicks_day"]:.0f}</b></span>
  </div>
  {neg_block}
  <div class="sopchecks">{items}</div>
</div>""")

    kpis = "".join([
        _kpi("体检计划", f"{len(plans)} 个", f"区间 {days} 天 · 按花费排序"),
        _kpi("日均点击不足 50", f"{n_low_click} 个", "课程建议 50~100 点击/天"),
        _kpi("有提价空间", f"{n_room} 个", "实际 CPC 低于保本 CPC ≥15%"),
        _kpi("智能化无否定入口", f"{n_smart} 个", "只能改目标投产比/预算/黑名单"),
    ])

    rules = "".join(
        f'<tr><td class="l"><b>{_e(a)}</b></td><td class="l">{_e(b)}</td>'
        f'<td class="l">{_e(c)}</td></tr>' for a, b, c in _SOP_RULES)

    return f"""
<div class="card">
  <h2>快车 SOP 体检 <span class="tagline">官方课程硬规则 × 当前区间实抓数据</span></h2>
  <p class="hint">
    本页是<b>确定性自检</b>：阈值与判断由代码按《1小时吃透快车》硬规则计算，不依赖 AI；
    深度取舍与话术见上方「AI 运营解读」。{n_recent} 个计划在最近 3 天内被调整，按课程应先观察、别继续改。
  </p>
  <div class="grid g4">{kpis}</div>
  <div class="tblwrap">
    <table><thead><tr>
      <th class="l noSort">计划</th><th class="l noSort">类型</th><th data-num="1">花费</th>
      <th data-num="1">ROI</th><th data-num="1">保本ROI</th><th data-num="1">CPC / 保本CPC</th>
      <th data-num="1">点击/天</th><th class="l noSort">词样本</th><th class="l noSort">最近调整</th>
      <th class="l noSort">SOP 结论</th>
    </tr></thead><tbody>{''.join(rows) or '<tr><td colspan="10" class="l">当前区间没有在投计划</td></tr>'}</tbody></table>
  </div>
</div>

<div class="card">
  <h2>计划 SOP 明细 <span class="tagline">花费最高的 {len(detail)} 个计划</span></h2>
  <div class="sopgrid">{''.join(detail)}</div>
</div>

<div class="card">
  <h2>运营知识库速查 <span class="tagline">《1小时吃透快车：选词·出价·调整》08 期</span></h2>
  <p class="hint">这张表已随仓库维护，并作为 AI 分析台的系统提示词来源（优先于本机旧版 skill）。</p>
  <div class="tblwrap short">
    <table><thead><tr><th class="l noSort">主题</th><th class="l noSort">硬规则</th><th class="l noSort">落地提醒</th></tr></thead>
    <tbody>{rules}</tbody></table>
  </div>
</div>
"""


# ---------------------------------------------------------------- 页面：行动清单
def page_action(d) -> str:
    adv = d["advice"]
    right = [a for a in d["adjustments"] if a["verdict"] == "正确"]
    wrong = [a for a in d["adjustments"] if a["verdict"] == "有问题"]
    stop = adv["stop"]
    grow = adv["grow"]
    up = adv["upside"]

    stop_rows = "".join(
        f'<tr><td class="l"><b>{_e(s["name"])}</b></td><td class="mono" data-v="{_n(s["cost"])}">¥{_money(s["cost"])}</td>'
        f'<td class="mono down" data-v="{_n(s["roi"])}">{_n(s["roi"]):.2f}</td>'
        f'<td class="mono" data-v="{_n(s["breakeven"])}">'
        f'{_be_txt(s["breakeven"], starred=(s.get("costSource") != "erp"))}</td>'
        f'<td class="mono" data-v="{_n(s["netProfit"])}">¥{_money(s["netProfit"])}</td>'
        f'<td class="l">{_e(_sku_advice(next(x for x in d["skus"] if x["skuId"] == s["skuId"])))}</td></tr>'
        for s in stop)
    grow_rows = "".join(
        f'<tr><td class="l"><b>{_e(s["name"])}</b></td><td class="mono" data-v="{_n(s["cost"])}">¥{_money(s["cost"])}</td>'
        f'<td class="mono up" data-v="{_n(s["roi"])}">{_n(s["roi"]):.2f}</td>'
        f'<td class="mono" data-v="{_n(s["breakeven"])}">'
        f'{_be_txt(s["breakeven"], starred=(s.get("costSource") != "erp"))}</td>'
        f'<td class="mono" data-v="{_n(s.get("growLine"))}">{_n(s.get("growLine")):.2f}</td>'
        f'<td class="mono" data-v="{_n(s.get("grossPerOrder"))}">{_num(s.get("grossPerOrder"), 1)}</td>'
        f'<td class="mono" data-v="{_n(s["cost"]) * 0.3}">¥{_money(_n(s["cost"]) * 0.3)}</td>'
        f'<td class="l">{_e(_sku_advice(next(x for x in d["skus"] if x["skuId"] == s["skuId"])))}</td></tr>'
        for s in grow[:15])
    wrong_html = "".join(
        f'<div class="evt bad"><div class="h"><span class="t">{_e(a["time"])}</span><span class="a">{_e(a["plan"])}</span>'
        f'<span class="mini">{_e(a["accountLabel"])} · {_e(a["content"])}</span></div>'
        f'<div class="mini">{_e(a["note"])}</div></div>' for a in wrong)
    right_html = "".join(
        f'<div class="evt ok"><div class="h"><span class="t">{_e(a["time"])}</span><span class="a">{_e(a["plan"])}</span>'
        f'<span class="mini">{_e(a["accountLabel"])} · {_e(a["content"])}</span></div>'
        f'<div class="mini">{_e(a["note"])}</div></div>' for a in right)

    return f"""
<div class="card">
  <h2>第一步 · 止血 <span class="tagline">所选区间 ROI 低于「各自保本线」的 SKU（标 * = 按全店线判）</span></h2>
  <p class="hint">
    合计花费 <b>¥{_money(up["stopCost"])}</b>，占所选区间总花费
    {_pct(_n(up["stopCost"]) / max(_n(up["lastCost"]), 1) * 100)}。逐个处理，不要一刀切关闭。
  </p>
  <div class="tblwrap short"><table><thead><tr>
    <th class="l noSort">商品</th><th data-num="1">本期花费</th><th data-num="1">ROI</th>
    <th data-num="1">保本ROI</th><th data-num="1">预估净利</th><th class="l noSort">动作</th>
  </tr></thead><tbody>{stop_rows or '<tr><td colspan="6" class="l">没有低于保本线的商品 👍</td></tr>'}</tbody></table></div>
</div>

<div class="card">
  <h2>第二步 · 加投 <span class="tagline">ROI 已到「各自放量线」（保本线 ×{_n(d['meta'].get('growFactor'), 1.25):.2f}）的 SKU，才是增量池</span></h2>
  <p class="hint">按 30% 加预算试探，加完盯 3 天 ROI 是否守住。保本线只是不亏钱，放量线以上加投才划算。</p>
  <div class="tblwrap short"><table><thead><tr>
    <th class="l noSort">商品</th><th data-num="1">本期花费</th><th data-num="1">ROI</th>
    <th data-num="1">保本ROI</th><th data-num="1">放量线</th><th data-num="1">毛利/件</th>
    <th data-num="1">建议加投</th><th class="l noSort">动作</th>
  </tr></thead><tbody>{grow_rows or '<tr><td colspan="8" class="l">暂无明显高效商品</td></tr>'}</tbody></table></div>
</div>

<div class="card">
  <h2>第三步 · 量化收益 <span class="tagline">把低效花费挪到高效 SKU</span></h2>
  <div class="grid g4">
    {_kpi("可腾挪花费", "¥" + _money(up["stopCost"]), "来自低于保本线的 SKU")}
    {_kpi("目标 ROI", f'{_n(up["targetRoi"]):.2f}', "高效 SKU 的加权 ROI")}
    {_kpi("预计多产出", "¥" + _money(up["estGain"]), "同样花费下的增量成交")}
    {_kpi("整体 ROI", f'{_n(adv["combined"]["w2"]["roi"]):.2f} → {_n(up["roiAfter"]):.2f}', "调整后估算")}
  </div>
</div>

<div class="card">
  <h2>第四步 · 调整纠错 <span class="tagline">哪些调整做错了</span></h2>
  <p class="hint">这些调整执行后 7 天，计划 ROI 明显下滑。建议回滚到调整前的出价/投产比目标。</p>
  {wrong_html or '<p class="hint">窗口内没有判定为「有问题」的人工调整。</p>'}
  <h3>做对了的（保持）</h3>
  {right_html or '<p class="hint">—</p>'}
</div>

<div class="card">
  <h2>第五步 · 盯住系统自动加预算</h2>
  <div class="warnbox">
    账号B 的「自动提升预算」在窗口内触发了几十次，把日预算从 200/300 一路抬到 450/675。
    这类加预算由系统按「花得出去」触发，<b>不代表赚得回来</b>。
    建议：对 ROI 已低于保本的计划，<b>关闭自动提升预算 / 稳赚计划</b>，或改成固定日预算。
    操作路径：京准通 → 推广计划 → 计划 → 编辑 → 预算设置。
  </div>
</div>
"""


UI_CSS = """
/* 区间选择器：奶油卡片，分段预设 + 日期输入 */
.rangebar{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin-top:16px;
  background:var(--canvas);border:1px solid var(--hair);border-radius:var(--r-md);padding:12px 14px}
.rangebar label{font-size:12.5px;color:var(--muted);display:inline-flex;align-items:center;gap:6px;font-weight:500}
.rangebar input[type=date]{background:var(--canvas);border:1px solid var(--hair);border-radius:var(--r-sm);
  padding:7px 10px;font-size:13px;color:var(--ink);font-variant-numeric:tabular-nums}
.rangebar input[type=date]:focus{outline:none;border-color:var(--primary);box-shadow:0 0 0 3px rgba(204,120,92,.15)}
.rangebar input[type=checkbox]{accent-color:var(--primary)}
.rangebar .sep{width:1px;height:22px;background:var(--hair);display:inline-block}
.rangebar .pre{padding:6px 13px;border-radius:9999px;border:1px solid var(--hair);
  background:var(--canvas);color:var(--muted);cursor:pointer;font-size:12px;font-weight:500;
  transition:all .15s;line-height:1.4;font-family:inherit}
.rangebar .pre:hover{background:var(--cream);color:var(--ink);border-color:var(--cream)}
.rangebar .pres{display:inline-flex;gap:4px;flex-wrap:wrap}
.rangebar .accts{display:inline-flex;gap:12px;flex-wrap:wrap;align-items:center}
.rangebar .accts label{color:var(--body)}
.rangebar .mini{font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}
.rangebar button[type=submit]{background:var(--primary);color:var(--on-primary);border:1px solid var(--primary);
  border-radius:var(--r-sm);padding:9px 18px;font-weight:500;cursor:pointer;font-size:13px;font-family:inherit;
  transition:background .15s,border-color .15s}
.rangebar button[type=submit]:hover{background:var(--primary-a);border-color:var(--primary-a)}
.rangebar a{color:var(--primary);font-size:12.5px;text-decoration:none;margin-left:6px;font-weight:500}
.rangebar a:hover{text-decoration:underline}
@media(max-width:760px){.rangebar{gap:9px}.rangebar .sep{display:none}}
/* 快车 SOP 体检 */
.sopgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:12px}
.sopcard{border:1px solid var(--hair);border-radius:var(--r-md);background:var(--canvas);padding:14px 16px}
.sophd{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:14px;color:var(--ink);
  padding-bottom:9px;border-bottom:1px solid var(--hair);margin-bottom:10px}
.sophd .mini{margin-left:auto}
.sopv{display:inline-block;border-radius:9999px;padding:2px 9px;font-size:11.5px;font-weight:600;line-height:1.6}
.sopv.ok{background:var(--greenbg);color:var(--greenink)}
.sopv.warn{background:var(--amberbg);color:var(--amberink)}
.sopv.bad{background:var(--redbg);color:var(--redink)}
.sopv.info{background:var(--surface-card);color:var(--muted)}
.sopmetrics{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:12px;color:var(--muted);margin-bottom:9px}
.sopmetrics b{color:var(--ink);font-variant-numeric:tabular-nums}
.sopchecks{display:grid;gap:6px;margin-top:8px}
.sopitem{border-top:1px dashed var(--hair);padding-top:6px;font-size:12.5px;line-height:1.65;color:var(--body)}
.sopitem:first-child{border-top:0;padding-top:0}
.sopitem>b{display:inline-block;min-width:56px;font-size:11.5px}
.sopitem>b.ok{color:var(--greenink)} .sopitem>b.warn{color:var(--amberink)}
.sopitem>b.bad{color:var(--redink)} .sopitem>b.info{color:var(--muted)}
.sopitem .sopk{font-weight:600;color:var(--strong);margin-left:4px}
.sopitem .sopact{color:var(--muted);margin-top:1px}
/* 行业大盘：按账号切换 */
.indtabs{display:flex;gap:6px;flex-wrap:wrap;margin-top:4px}
.indtab{border:1px solid var(--hair);background:var(--canvas);color:var(--muted);
  border-radius:999px;padding:6px 13px;font-size:12.5px;font-weight:600;cursor:pointer;
  font-family:inherit;line-height:1.4;display:inline-flex;align-items:center;gap:6px}
.indtab:hover{border-color:var(--primary);color:var(--primary)}
.indtab.active{background:var(--primary);border-color:var(--primary);color:var(--on-primary)}
.indtab .indmeta{font-size:10.5px;font-weight:400;color:var(--muted2)}
.indtab.active .indmeta{color:rgba(255,255,255,.78)}
.indacct{display:none}
.indacct.active{display:block}
@media(max-width:760px){.indtab{font-size:12px;padding:5px 10px}}
"""


def _data_accs(d) -> list:
    """只含有数据的账号。

    d["accounts"] 现在按「配置里的全部账号」给（没抓数的也占一行，避免看着像丢账号），
    但图表系列、筛选项、口径文案只该算有数据的那些 —— 否则会多出几条 0 线。
    """
    return [a for a in d.get("accounts", []) if a.get("hasData", True)]


def _acct_scope(d) -> str:
    labels = [a["label"] for a in _data_accs(d)]
    if len(labels) == 2:
        return "两账号"
    if len(labels) == 1:
        return labels[0]
    return "、".join(labels) or "全部账号"


def _source_note(d) -> str:
    """当某些窗口的账号总额退化为智能投放口径时提醒一下。"""
    bad = []
    for a in _data_accs(d):
        srcs = {a["totals"][k].get("source") for k in a["totals"] if a["totals"][k].get("source")}
        if srcs and srcs != {"概览"}:
            bad.append(f'{a["label"]}：{"/".join(sorted(srcs))}')
    if not bad:
        return ""
    return ('<div class="warnbox"><b>口径降级</b>：' + "；".join(_e(x) for x in bad) +
            '。缺「概览」数据时会退化为智能投放口径（不含全站智能推广），账号总额会偏小。</div>')


def _cost_block(d) -> str:
    """成本来源面板：每个 SKU 的保本线到底是谁算的、覆盖了多少钱、哪些数还不可信。"""
    m = d.get("meta") or {}
    cov = m.get("costCoverage") or {}
    src = m.get("costSource") or {}
    flat, blend = _n(m.get("breakevenFlat"), 4.00), _n(m.get("breakevenBlend"))
    kind = src.get("kind") or "全店 Excel 口径"
    head = (f'<b>成本来源</b>：{_e(kind)}'
            + (f'（{_e(src.get("detail") or "")}）' if src.get("detail") else '')
            + (f'｜ERP 更新日 {_e(m.get("costUpdatedAt") or "")}' if m.get("costUpdatedAt") else '')
            + '</>')
    if not cov.get("skuErp"):
        cm = m.get("costModel") or {}
        return ('<div class="warnbox">' + head +
                f'还没接入每个 SKU 的真实供货价，全店只用 Excel「计算公式」里那<b>一套</b>假设 —— '
                f'客单价 ¥{_n(cm.get("refPrice"))}、产品成本 ¥{_n(cm.get("product"))}、'
                f'包装 ¥{_n(cm.get("package"))}、运费 ¥{_n(cm.get("shipping"))}，'
                f'得出<b>保本 ROI = {flat:.2f}</b>，所有商品共用这一条线。<br>'
                '生鲜各商品毛利率差好几倍，共用一条线会把「打平」误判成「放大」：'
                '<b>接入各 SKU 真实成本后结论会变</b>（配 JD_COSTS_URL / JD_COSTS_TOKEN 即可自动接入）。</div>')
    parts = [head,
             f'按<b>每个 SKU 自己的保本线</b>判定：本期 {cov.get("skuErp")}/{cov.get("skuTotal")} 个在投 SKU '
             f'命中 ERP 成本，覆盖花费 ¥{_money(cov.get("costErp"))}／¥{_money(cov.get("costTotal"))}'
             f'（<b>{_n(cov.get("costShare")):.0f}%</b>）；'
             f'其余 {cov.get("skuStore")} 个仍按全店 {flat:.2f} 线并标 <b>*</b>。']
    if _n(cov.get("settleRate")) > 0:
        settle_line = ('')
        if blend:
            settle_line = (f'换成到手结算价口径，整店保本线是 <b>{_n(cov.get("breakevenSettle")):.2f}</b>'
                           f'（与前台口径 {blend:.2f} 等价，判定一律用前台口径）。')
        parts.append(
            f'<b>口径提醒：前台件单价 ≠ 我们到手的钱</b>。本期命中 SKU 的前台成交 ¥{_money(cov.get("gmvErp"))}'
            f' → 实际到手结算价 ¥{_money(cov.get("settleAmt"))}（<b>到手率 {_n(cov.get("settleRate")) * 100:.0f}%</b>，'
            f'差额是京东扣点与入仓差价，入仓品常见只有 7 成上下）。'
            f'报表里的毛利率是<b>占前台成交额</b>的比率（所以比 ERP 那个「占到手结算价」的低一截），'
            f'只有这个口径才和京准通报的 ROI 同底 —— 实测广告客单价 ≈ 商智客单价，平台报的就是前台成交额。'
            + settle_line)
    if blend:
        parts.append(f'整店参考线：全店口径 {flat:.2f} → <b>按真实成本加权 {blend:.2f}</b>'
                     f'（加权毛利率 {(1 / blend * 100):.1f}%），放量线 = 保本线 × {_n(m.get("growFactor"), 1.25):.2f}。')
    neg = cov.get("negativeMargin") or []
    if neg:
        parts.append(f'<b class="down">到手结算价低于单件成本（卖一件亏一件，投广告只会放大亏损）</b>：' +
                     "；".join(f'{_e(x.get("name") or x.get("skuId"))}（贡献 ¥{_num(x.get("grossPerOrder"), 2)}/件，'
                               f'本期花费 ¥{_money(x.get("cost"))}）' for x in neg[:6]) + '。')
    warn = cov.get("unitWarn") or []
    if warn:
        parts.append('<b>成本口径待确认</b>（这些 SKU 的 ERP 数字与商智对不上，按 1:1 计算，'
                     '结论请抽查后再落地）：' +
                     "；".join(f'{_e(x.get("name") or x.get("skuId"))} — { _e(x.get("warn"))}' for x in warn[:6]) + '。')
    miss = cov.get("missing") or []
    if miss:
        parts.append(f'<b>未接入真实成本</b>（¥{_money(cov.get("missingCost"))} 花费，按全店线判）：' +
                     "、".join(f'{_e((x.get("name") or "")[:14])} ¥{_money(x.get("cost"))}' for x in miss[:8]) +
                     ('…' if len(miss) > 8 else '') + '。')
    return '<div class="warnbox">' + '<br>'.join(parts) + '</div>'


def _coverage_gaps(d, only_label: str = "") -> list[str]:
    """所选区间里每个账号缺了哪些天（按数据源分开说）。

    广告＝jzt_campaign（花费/成交），商智＝sz_product（店铺成交/净利）。
    两者缺一个都会让页面数字偏低，必须分开报 —— 以前只看广告，
    商智缺半个月也不报警（「雪莲果商智成交偏低」就是这么漏掉的）。
    """
    cov = (d.get("meta") or {}).get("coverage") or {}
    out = []
    for a in d.get("accounts", []):
        if only_label and a["label"] != only_label:
            continue
        if not a.get("hasData", True):
            out.append(f'<b>{_e(a["label"])}</b>：该区间无任何数据（未抓取）')
            continue
        t = (a.get("totals") or {}).get("w2") or {}
        if not _n(t.get("cost")) and not _n(t.get("szAmt")):
            continue                     # 这号本区间没花费也没商智成交，缺天不影响任何数字
        wk = (cov.get(a["key"]) or {}).get("w2") or {}
        srcs = wk.get("sources") or {}
        bad = []
        for name in ("广告", "商智"):
            info = srcs.get(name) or {}
            if info and not info.get("complete"):
                bad.append(f'{name}缺 {_e(info.get("missing") or "全部")}')
        if bad:
            out.append(f'<b>{_e(a["label"])}</b>：' + "、".join(bad))
    return out


def _coverage_gap_text(d) -> str:
    """纯文本缺口，给表头 title 用（HTML 标签放不进 tooltip）。"""
    cov = (d.get("meta") or {}).get("coverage") or {}
    parts = []
    for a in d.get("accounts", []):
        if not a.get("hasData", True):
            parts.append(f'{a["label"]}该区间无任何数据')
            continue
        t = (a.get("totals") or {}).get("w2") or {}
        if not _n(t.get("cost")) and not _n(t.get("szAmt")):
            continue
        srcs = ((cov.get(a["key"]) or {}).get("w2") or {}).get("sources") or {}
        for name in ("广告", "商智"):
            info = srcs.get(name) or {}
            if info and not info.get("complete"):
                parts.append(f'{a["label"]}{name}缺 {info.get("missing") or "全部"}')
    return "；".join(parts)


def _coverage_notice(d) -> str:
    gaps = _coverage_gaps(d)
    if not gaps:
        return ""
    return ('<div class="covbox"><b>数据不完整 —— 未覆盖的日期按 0 计入，本页花费/成交会偏低</b><br>'
            + "；".join(gaps) +
            '<br><span style="color:var(--muted)">补抓：在控制台「立即抓取」选对应区间，或执行 '
            '<code>docker exec jd-roi python -m jd_roi.scrape_day 起 止 --account=账号 '
            '--kinds=sz_product,sz_flow,jzt_campaign</code></span></div>')


# ---------------------------------------------------------------- 组装
TABS = [("p-ov", "① 总结"), ("p-sku", "② 商品ROI"), ("p-adj", "③ 调整复盘"),
        ("p-plan", "④ 计划明细"), ("p-swa", "⑤ 全站营销"), ("p-word", "⑥ 搜索词诊断"),
        ("p-sop", "⑦ 快车SOP体检"), ("p-act", "⑧ 行动清单"), ("p-ind", "⑨ 行业大盘")]


_ECHARTS_CACHE: dict = {"src": None}


def _echarts_src() -> str:
    if _ECHARTS_CACHE["src"] is None:
        src = ""
        if ASSETS.exists():
            ec = ASSETS.read_text(encoding="utf-8").replace("</script", "<\\/script")
            src = "<script>" + ec + "</script>"
        _ECHARTS_CACHE["src"] = src
    return _ECHARTS_CACHE["src"]


AI_CSS = """
/* AI 解读块：奶油卡片 + 珊瑚徽标；深色仅用于「方法论/校验」细节 */
.aicard{border:1px solid var(--hair);border-radius:var(--r-lg);padding:20px 24px;margin:0 0 18px;
  background:var(--surface-card);position:relative;overflow:hidden}
.aicard:before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:var(--primary)}
.aicard.empty{background:var(--soft);border-style:dashed}
.aicard.empty:before{background:var(--muted2)}
.aihd{display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:16px;font-weight:400;
  font-family:var(--serif);color:var(--ink);letter-spacing:-.2px}
.aibadge{display:inline-block;background:var(--primary);color:var(--on-primary);border-radius:6px;
  padding:2px 9px;font-size:11.5px;font-weight:700;font-family:var(--sans);letter-spacing:.6px}
.aibadge.off{background:var(--muted2)}
.aimeta{font-size:12px;color:var(--muted);font-weight:400;font-family:var(--sans);line-height:1.6}
.aiov{margin:12px 0 14px;font-size:13.5px;line-height:1.8;color:var(--body)}
.aihead{font-size:19px;font-weight:400;font-family:var(--serif);color:var(--ink);margin:10px 0 4px;
  line-height:1.5;letter-spacing:-.3px}
.aigrid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:760px){.aigrid{grid-template-columns:1fr}}
.aicol{background:var(--canvas);border:1px solid var(--hair);border-radius:var(--r-md);padding:14px 16px}
.aicol h4{margin:0 0 8px;font-size:13px;color:var(--strong);font-weight:600}
.aicol ul{margin:0;padding-left:18px}
.aicol li{font-size:12.8px;margin:4px 0;line-height:1.65}
.aipri{display:inline-block;border-radius:5px;padding:0 7px;font-size:11.5px;font-weight:700;margin-right:6px}
.aipri.l1{background:var(--redbg);color:var(--redink)}
.aipri.l2{background:var(--amberbg);color:var(--amberink)}
.aipri.l3{background:var(--greenbg);color:var(--greenink)}
.aibtn{margin-left:auto;border:1px solid var(--primary);background:var(--canvas);color:var(--primary);
  border-radius:var(--r-sm);padding:6px 13px;font-size:12.5px;cursor:pointer;font-weight:500;
  font-family:inherit;transition:all .15s;white-space:nowrap}
.aibtn:disabled{opacity:.55;cursor:default}
.aibtn:hover:not(:disabled){background:var(--primary);color:var(--on-primary)}
.aidisc{margin-top:12px;font-size:11.5px;color:var(--muted2);line-height:1.75}
.aidt{margin-top:12px;border-top:1px solid var(--hair);padding-top:10px}
.aidt>summary{cursor:pointer;font-size:13px;font-weight:600;color:var(--primary);list-style:none;
  display:flex;align-items:center;gap:7px;user-select:none}
.aidt>summary::-webkit-details-marker{display:none}
.aidt>summary:before{content:"▸";font-size:11px;transition:transform .18s}
.aidt[open]>summary:before{transform:rotate(90deg)}
.aip{margin:10px 0;padding:12px 14px;background:var(--canvas);border:1px solid var(--hair);border-radius:var(--r-md)}
.aip .t{font-size:13px;font-weight:600;color:var(--ink)}
.aip .b{font-size:12.6px;color:var(--body);margin-top:5px;line-height:1.7}
.aik{display:inline-block;border-radius:4px;padding:0 6px;margin:1px 3px 1px 0;font-size:11.5px;
  font-family:var(--mono)}
.aik.neg{background:var(--redbg);color:var(--redink)}
.aik.boost{background:var(--greenbg);color:var(--greenink)}
.aivd{color:var(--primary);font-weight:600}
.aiacts{margin:8px 0 0;padding-left:18px}
.aiacts li{font-size:12.8px;margin:4px 0;line-height:1.7}
"""


def _ai_block(ai, d, link: bool = True, default_open: bool = False) -> str:
    # /report 页里 AI 只是"摘要"（默认折叠，别把数据表挤下去）；
    # /ai 页里 AI 报告是主体，默认展开。
    opn = " open" if default_open else ""
    meta = d.get("meta") or {}
    rng = meta.get("range") or {}
    start = rng.get("start") or ""
    end = rng.get("end") or ""
    keys = ",".join(a.get("key", "") for a in (meta.get("accounts") or []))
    if not ai:
        return f"""<div class="aicard empty">
  <div class="aihd"><span class="aibadge off">AI</span> AI 运营解读
    <span class="aimeta">当前区间（{_e(start)} ~ {_e(end)}）暂无 AI 解读</span>
    <button class="aibtn" onclick="genAi(this, '{_e(start)}', '{_e(end)}', '{_e(keys)}')">生成本区间解读</button>
  </div>
  <div class="aidisc">每晚自动任务会**贴着本地已抓取的数据**生成 AI 解读（套用《京东快车底层逻辑》+《1小时吃透快车》官方课程知识库）；
也可点按钮即时生成（约 1~2 分钟）。</div>
</div>"""

    a = ai.get("advice") or {}
    v = ai.get("validation") or {}
    n_pj = v.get("n_plan_judgements", v.get("n_plan_actions", 0))
    n_warn = len(v.get("warnings") or []) + len(v.get("issues") or [])
    ok = "通过" if v.get("ok") else "有问题"
    conf = str(a.get("confidence") or "")
    head = (f'<div class="aihd"><span class="aibadge">AI</span> AI 运营解读'
            f'<span class="aimeta">模型 {_e(str(ai.get("model")))} ｜ 生成 {_e(str(ai.get("generatedAt")))} ｜ '
            f'方法论 {_e(str(ai.get("methodology_source")))} ｜ 校验 {ok}'
            f'（{n_pj} 条计划判断/{n_warn} 告警'
            + (f'/置信 {_e(conf)}' if conf else '') + '）</span>'
            f'<button class="aibtn" onclick="genAi(this, \'{_e(start)}\', \'{_e(end)}\', \'{_e(keys)}\')">重新生成</button></div>')

    hd = ""
    if a.get("headline"):
        hd = f'<div class="aihead">{_e(str(a.get("headline")))}</div>'
    h = a.get("health") or {}
    hl = ""
    if h:
        hl = (f'<div class="aiov"><b>健康度：{_e(str(h.get("verdict") or "—"))}'
              f'（{_e(str(h.get("score") or "—"))}/100）</b> —— {_e(str(h.get("reason") or ""))}</div>')

    diags = "".join(
        f'<div class="aip"><div class="t">{_e(str(x.get("aspect") or ""))}</div>'
        f'<div class="b"><b>现象：</b>{_e(str(x.get("finding") or ""))}</div>'
        + (f'<div class="b"><b>方法论：</b>{_e(str(x.get("method") or ""))}</div>' if x.get("method") else "")
        + (f'<div class="b"><b>影响：</b>{_e(str(x.get("impact") or ""))}</div>' if x.get("impact") else "")
        + '</div>'
        for x in (a.get("diagnosis") or []))
    diag = (f'<details class="aidt"{opn}><summary>诊断（套方法论，{len(a.get("diagnosis") or [])} 条）</summary>'
            f'{diags}</details>' if diags else "")

    # 课程 SOP 体检（playbook_audit）：逐计划列出课程硬规则检查结果
    def _sop_t(v):
        if v in ("达标", "有提价空间", "可放大"):
            return "ok"
        if v in ("超限", "已超保本", "建议收缩"):
            return "bad"
        if v in ("不足", "需处理", "不可用", "过频", "接近保本", "需改造"):
            return "warn"
        return "info"

    sop_cards = []
    for x in (a.get("playbook_audit") or []):
        cs = "".join(
            f'<div class="b"><span class="sopv {_sop_t(c.get("status"))}">{_e(str(c.get("status") or ""))}</span> '
            f'<b>{_e(str(c.get("item") or ""))}</b>：{_e(str(c.get("evidence") or ""))}'
            f'<div class="sopact">→ {_e(str(c.get("action") or ""))}</div></div>'
            for c in (x.get("checks") or []))
        sop_cards.append(
            f'<div class="aip"><div class="t">{_e(str(x.get("name") or ""))}'
            f'（{_e(str(x.get("campaignId") or ""))}） · {_e(str(x.get("stage") or ""))} → '
            f'<span class="sopv {_sop_t(x.get("conclusion"))}">{_e(str(x.get("conclusion") or ""))}</span></div>'
            f'{cs}</div>')
    sop_block = (f'<details class="aidt"{opn}><summary>快车 SOP 体检（课程硬规则，'
                 f'{len(sop_cards)} 个计划）</summary>{"".join(sop_cards)}</details>'
                 if sop_cards else "")

    # 质量分四构成
    q_cards = []
    for x in (a.get("quality_diagnosis") or []):
        items = "".join(
            f'<div class="b"><b>{_e(str(it.get("part") or ""))}</b>'
            f'<span class="sopv {_sop_t(str(it.get("level") or ""))}">{_e(str(it.get("level") or ""))}</span> '
            f'{_e(str(it.get("evidence") or ""))}'
            f'<div class="sopact">→ {_e(str(it.get("action") or ""))}</div></div>'
            for it in (x.get("items") or []))
        q_cards.append(f'<div class="aip"><div class="t">{_e(str(x.get("name") or ""))}'
                       f'（{_e(str(x.get("campaignId") or ""))}）</div>{items}'
                       + (f'<div class="b"><b>小结：</b>{_e(str(x.get("summary") or ""))}</div>'
                          if x.get("summary") else "") + '</div>')
    q_block = (f'<details class="aidt"><summary>质量分四构成诊断（{len(q_cards)} 个计划）</summary>'
               f'{"".join(q_cards)}</details>' if q_cards else "")

    # 出价 / 保本 CPC 空间
    bid_rows = "".join(
        f'<tr><td class="l"><b>{_e(str(x.get("name") or ""))}</b>'
        f'<div class="sid">{_e(str(x.get("campaignId") or ""))}</div></td>'
        f'<td class="mono">¥{_num(x.get("current_cpc"), 2)}</td>'
        f'<td class="mono">¥{_num(x.get("breakeven_cpc"), 2)}</td>'
        f'<td class="l"><span class="sopv {_sop_t(x.get("headroom"))}">{_e(str(x.get("headroom") or ""))}</span></td>'
        f'<td class="l">{_e(str(x.get("suggest") or ""))}</td></tr>'
        for x in (a.get("bid_plan") or []))
    bid_block = (f'<details class="aidt"><summary>出价与保本 CPC 空间（{len(a.get("bid_plan") or [])} 个计划）</summary>'
                 f'<div class="tblwrap short"><table><thead><tr>'
                 f'<th class="l noSort">计划</th><th data-num="1">实际CPC</th>'
                 f'<th data-num="1">保本CPC</th><th class="l noSort">判断</th><th class="l noSort">动作</th>'
                 f'</tr></thead><tbody>{bid_rows}</tbody></table></div></details>'
                 if bid_rows else "")

    reads = "".join(f'<li><b>{_e(str(x.get("account")))}</b>：{_e(str(x.get("read")))}</li>'
                    for x in (a.get("account_reads") or []))
    reads_block = (f'<div class="aicol" style="margin-top:12px"><h4>账号特征</h4><ul>{reads}</ul></div>'
                   if reads else "")

    # 未用起来 / 待优化的投放功能（定向人群、地域、时间折扣、测图测词…）
    tpri = {"高": "l1", "中": "l2", "低": "l3"}
    tas = []
    for t in (a.get("targeting_advice") or []):
        pr = tpri.get(str(t.get("priority") or ""), "l2")
        st = str(t.get("status") or "")
        tas.append(
            f'<div class="aip"><div class="t"><span class="aipri {pr}">{_e(str(t.get("priority") or "中"))}</span>'
            f'{_e(str(t.get("feature") or ""))}'
            + (f' <span class="aimeta">· {_e(st)}</span>' if st else "") + '</div>'
            f'<div class="b"><b>证据：</b>{_e(str(t.get("evidence") or ""))}</div>'
            + (f'<div class="b"><b>方法论：</b>{_e(str(t.get("method") or ""))}</div>' if t.get("method") else "")
            + (f'<div class="b"><b>建议：</b>{_e(str(t.get("suggest") or ""))}</div>' if t.get("suggest") else "")
            + '</div>')
    tgt_block = ""
    if tas:
        tgt_block = (f'<details class="aidt"{opn}><summary>未用起来 / 待优化的投放功能'
                     f'（{len(tas)} 条 · 定向人群/地域/时段等）</summary>{"".join(tas)}</details>')

    # 分时（时段）策略：数据只覆盖「最近一天」，标题里标出日期，避免被当成区间结论
    dps = []
    for x in (a.get("dayparting_advice") or []):
        pr = tpri.get(str(x.get("priority") or ""), "l2")
        scope = str(x.get("scope") or "")
        tgt = str(x.get("target") or x.get("campaign") or "")
        dhead = (f'<span class="aipri {pr}">{_e(str(x.get("priority") or "中"))}</span>'
                 + (_e(tgt) if tgt else "账号级")
                 + (f' <span class="aimeta">· {_e(scope)}</span>' if scope else "")
                 + (f' <span class="aimeta">· {_e(str(x.get("hours") or ""))}</span>' if x.get("hours") else "")
                 + (f' <span class="aivd">{_e(str(x.get("direction") or ""))}</span>' if x.get("direction") else ""))
        dps.append(f'<div class="aip"><div class="t">{dhead}</div>'
                   + (f'<div class="b"><b>证据：</b>{_e(str(x.get("evidence") or ""))}</div>' if x.get("evidence") else "")
                   + (f'<div class="b"><b>方法论：</b>{_e(str(x.get("method") or ""))}</div>' if x.get("method") else "")
                   + (f'<div class="b"><b>做法：</b>{_e(str(x.get("suggest") or ""))}</div>' if x.get("suggest") else "")
                   + '</div>')
    dp_block = ""
    if dps:
        hdays: list = []
        for v in (d.get("hourly") or {}).values():
            for dd in (v.get("days") or []):
                if dd not in hdays:
                    hdays.append(dd)
        dp_block = (f'<details class="aidt"{opn}><summary>分时（时段）策略建议（{len(dps)} 条'
                    + (f' · 数据日期 {"、".join(hdays)}' if hdays else " · 无分时数据") + '）</summary>'
                    + "".join(dps) + '</details>')

    ps = []
    for p in (a.get("plan_judgements") or []):
        acts = "".join(f'<li>{_e(str(t))}</li>' for t in (p.get("actions") or []))
        ps.append(f'<div class="aip"><div class="t">{_e(str(p.get("name"))) }'
                  f'（{_e(str(p.get("campaignId")))}） · {_e(str(p.get("stage") or ""))} → '
                  f'<span class="aivd">{_e(str(p.get("verdict") or ""))}</span></div>'
                  f'<div class="b"><b>依据：</b>{_e(str(p.get("why") or ""))}</div>'
                  + (f'<ul class="aiacts">{acts}</ul>' if acts else "")
                  + '</div>')
    dt = (f'<details class="aidt"><summary>逐计划判断（{len(ps)} 条）</summary>{"".join(ps)}</details>'
          if ps else "")

    kws = []
    for k in (a.get("keyword_plan") or []):
        neg = "".join(f'<span class="aik neg" title="{_e(str(w.get("why") or ""))}">{_e(str(w.get("word") or w))}</span>'
                      for w in (k.get("negate") or []))
        boo = "".join(f'<span class="aik boost" title="{_e(str(w.get("why") or ""))}">{_e(str(w.get("word") or w))}</span>'
                      for w in (k.get("boost") or []))
        bits = []
        if neg:
            bits.append(f'<div class="b">否定：{neg}</div>')
        if boo:
            bits.append(f'<div class="b">提价：{boo}</div>')
        if bits:
            kws.append(f'<div class="aip"><div class="t">{_e(str(k.get("campaign") or ""))}</div>'
                       + "".join(bits) + '</div>')
    kw_block = (f'<details class="aidt"><summary>词级建议（候选，需人工确认 · {len(kws)} 个计划）</summary>'
                f'{"".join(kws)}</details>' if kws else "")

    # 行业大盘：AI 对本店 vs 行业、地域、关键词、热词等的观察与待审建议
    inds = []
    for x in (a.get("industry_advice") or []):
        if not isinstance(x, dict):
            continue
        pr = tpri.get(str(x.get("priority") or ""), "l2")
        bits = [f'<div class="t"><span class="aipri {pr}">{_e(str(x.get("priority") or "中"))}</span>'
                f'{_e(str(x.get("topic") or "行业观察"))}</div>',
                f'<div class="b"><b>发现：</b>{_e(str(x.get("finding") or ""))}</div>']
        if x.get("benchmark"):
            bits.append(f'<div class="b"><b>行业基准：</b>{_e(str(x.get("benchmark")))}</div>')
        if x.get("evidence"):
            bits.append(f'<div class="b"><b>依据：</b>{_e(str(x.get("evidence")))}</div>')
        bits.append(f'<div class="b"><b>建议：</b>{_e(str(x.get("suggest") or ""))}</div>')
        inds.append('<div class="aip">' + "".join(bits) + '</div>')
    ind_block = (f'<details class="aidt"{opn}><summary>行业大盘观察与建议'
                 f'（{len(inds)} 条 · 本店 vs 行业/地域/关键词）</summary>{"".join(inds)}</details>'
                 if inds else "")

    ra = a.get("reallocation") or {}
    ra_block = ""
    if ra.get("logic"):
        ra_block = ('<div class="aicol" style="margin-top:12px"><h4>预算再分配</h4><ul>'
                    f'<li>从：{_e("、".join(str(x) for x in (ra.get("from") or [])))}</li>'
                    f'<li>到：{_e("、".join(str(x) for x in (ra.get("to") or [])))}</li>'
                    f'<li>{_e(str(ra.get("logic")))}</li></ul></div>')
    seq_items = "".join(
        f'<li><b>{_e(str(s.get("step", i + 1)))}</b>. {_e(str(s.get("do") or ""))}'
        f' —— <span class="aimeta">{_e(str(s.get("because") or ""))}</span></li>'
        for i, s in enumerate(a.get("sequence") or []))
    seq_block = (f'<div class="aicol" style="margin-top:12px"><h4>执行顺序</h4><ul>{seq_items}</ul></div>'
                 if seq_items else "")
    watch = "".join(f'<li>{_e(str(x))}</li>' for x in (a.get("watchlist") or []))
    watch_block = (f'<div class="aicol" style="margin-top:12px"><h4>观察清单</h4><ul>{watch}</ul></div>'
                   if watch else "")
    risks = "".join(f'<li>{_e(str(r))}</li>' for r in (a.get("risks") or []))
    risk = f'<div class="aicol" style="margin-top:12px"><h4>风险提示</h4><ul>{risks}</ul></div>' if risks else ""

    warns = (v.get("issues") or []) + (v.get("warnings") or [])
    warn = ""
    if warns:
        warn = ('<div class="aicol" style="margin-top:12px;border-color:var(--amber);background:var(--amberbg)">'
                '<h4>校验告警（需人工核对）</h4><ul>'
                + "".join(f"<li>{_e(str(w))}</li>" for w in warns) + "</ul></div>")

    # 账号特征 / 预算再分配 / 执行顺序 / 风险 / 观察清单 —— 收进一个折叠块，避免卡片过高
    _mid_inner = f'{reads_block}<div>{ra_block}{seq_block}{risk}{watch_block}{warn}</div>'
    _mid_has = bool(reads_block or ra_block or seq_block or risk or watch_block or warn)
    mid_block = (
        f'<details class="aidt"{opn}><summary>账号特征 · 预算再分配 · 执行顺序 · 风险提示'
        f'（{len(a.get("account_reads") or [])} 账号 / {len(a.get("sequence") or [])} 步）</summary>'
        f'{_mid_inner}</details>' if _mid_has else "")

    return (f'<div class="aicard">{head}{hd}{hl}{diag}{sop_block}{q_block}{bid_block}'
            f'{mid_block}{dp_block}{tgt_block}{dt}{kw_block}{ind_block}'
            f'<div class="aidisc">AI 套用《京东快车底层逻辑》+《1小时吃透快车》官方课程知识库生成，<b>仅供参考</b>；'
            f'算数与口径由规则层代码保证，执行前请人工复核。'
            + (f'　<a href="/ai?start={_e(start)}&end={_e(end)}&accounts={_e(keys)}">'
               f'打开 AI 分析台（可追问）→</a>' if link else '') + '</div></div>')


AI_JS = """
function genAi(btn, start, end, keys){
  if(btn.disabled) return;
  btn.disabled=true; var old=btn.textContent; btn.textContent='生成中…';
  var qs='start='+encodeURIComponent(start)+'&end='+encodeURIComponent(end)+'&accounts='+encodeURIComponent(keys);
  fetch('/api/ai/run?'+qs,{method:'POST'}).then(function(r){return r.json();}).then(function(j){
    if(!j.ok){ btn.disabled=false; btn.textContent=old; alert('生成失败：'+(j.error||'未知')); return; }
    var t=setInterval(function(){
      fetch('/api/ai/status').then(function(r){return r.json();}).then(function(s){
        if(!s.running){ clearInterval(t); location.reload(); return; }
        // 生成中：显示「思考过程」已产出多少字，用户不空等（生成在服务端跑，离开页面也不中断）
        var jb=s.job||{};
        btn.textContent='思考中… '+(jb.reasoningChars||0)+' 字 / 成文 '+(jb.contentChars||0)+' 字';
      }).catch(function(){ clearInterval(t); btn.disabled=false; btn.textContent=old; });
    }, 4000);
  }).catch(function(e){ btn.disabled=false; btn.textContent=old; alert('请求失败：'+e); });
}
"""

# 行业大盘补齐的「补完自动刷新」：只轮询、且仅在⑨行业大盘页签且用户没在输入时才刷新。
# 以前用 <meta http-equiv="refresh" content="20"> 无条件整页刷新，用户正在搜索框里打字、
# 或者正在看别的页签，20 秒一到页面就被刷掉（输入和滚动位置全丢）。
IND_JS = """
(function(){
  var TIMER=null, TRIES=0, MAX=60, SAW=false;   // 8s x 60 ≈ 8 分钟还没补完就不再等它
  function typing(){
    var a=document.activeElement;
    return !!(a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));
  }
  function onIndTab(){
    var p=document.getElementById('p-ind');
    return !!(p && p.classList.contains('active'));
  }
  function stop(){ if(TIMER){ clearInterval(TIMER); TIMER=null; } }
  function tick(){
    fetch('/api/industry/status').then(function(r){ return r.json(); }).then(function(j){
      TRIES++;
      if(j && j.running){ SAW=true; }
      else{
        stop();
        // 只刷新「亲眼看到它在跑、然后跑完了」的情况：如果切过来时任务早就结束，
        // 就不该把用户从行业大盘页刷回默认页签。
        if(SAW && window.__IND_PENDING && onIndTab() && !typing()) location.reload();
        return;
      }
      if(TRIES>=MAX) stop();               // 补不上（比如该账号接口一直报错）就别死等
    }).catch(function(){ if(++TRIES>=8) stop(); });
  }
  function start(){
    if(!window.__IND_PENDING || TIMER) return;
    TIMER=setInterval(tick, 8000); tick();
  }
  var prev=window.showTab;
  if(typeof prev==='function'){
    window.showTab=function(id, el){
      prev.apply(this, arguments);
      if(id==='p-ind') start();            // 只有真的切到行业大盘才开始轮询
    };
  }
  if(onIndTab()) start();
})();
"""


# ---------------------------------------------------------------- 页面：行业大盘
def _ind_cell(v, num: bool = False) -> str:
    # 容忍历史写法 ((显示值, 原始值), True)：表头已经带 num，单元格这里只取内层
    if (isinstance(v, tuple) and len(v) == 2 and isinstance(v[1], bool)
            and isinstance(v[0], tuple)):
        v = v[0]
    if isinstance(v, tuple):
        disp, raw = v
    else:
        disp, raw = v, v
    cls = "mono" if num else "l"
    dv = f' data-v="{_e(raw)}"' if num else ""
    return f'<td class="{cls}"{dv}>{_e(disp)}</td>'


def _ind_table(headers, rows) -> str:
    if not rows:
        return '<p class="hint">该板块本区间没有数据。</p>'
    ths = "".join(
        f'<th class="{"mono" if num else "l"}" data-num="{1 if num else 0}">{_e(h)}</th>'
        for h, num in headers)
    body = "".join(
        "<tr>" + "".join(_ind_cell(c, num) for c, (_h, num) in zip(row, headers)) + "</tr>"
        for row in rows)
    return (f'<div class="tblwrap short"><table><thead><tr>{ths}</tr></thead>'
            f'<tbody>{body}</tbody></table></div>')


def _industry_pending(ind: dict) -> bool:
    """后台任务是否正在补**本页还缺的账号**（别为其它区间/账号白刷新页面）。"""
    st = ind.get("status") or {}
    need = {str(k) for k in (ind.get("missing") or [])}
    if not st.get("running") or not need:
        return False
    active = {str(k) for k in (st.get("accounts") or [])}
    for q in st.get("queued") or []:
        active.update(str(k) for k in (q.get("accounts") or []))
    return bool(need & active)


def _industry_ai_block(ai) -> str:
    """AI 对行业大盘的观察、总结与建议（没有 AI 解读时明确说明）。"""
    a = (ai or {}).get("advice") or {}
    items = [x for x in (a.get("industry_advice") or []) if isinstance(x, dict)]
    if not items:
        return ('<div class="card"><h2>AI 行业总结与建议</h2>'
                '<p class="hint">本区间暂无 AI 行业解读。在①总结页点「生成本区间解读」，'
                '模型会结合行业基准、地域与关键词缺口给出待审建议；下面的规则层建议始终可用。</p></div>')
    pri = {"高": "l1", "中": "l2", "低": "l3"}
    cards = []
    for x in items:
        p = pri.get(str(x.get("priority") or ""), "l2")
        bits = [f'<div class="t"><span class="aipri {p}">{_e(x.get("priority") or "中")}</span>'
                f'{_e(x.get("topic") or "行业观察")}</div>',
                f'<div class="b"><b>发现：</b>{_e(x.get("finding") or "")}</div>']
        if x.get("benchmark"):
            bits.append(f'<div class="b"><b>行业基准：</b>{_e(x.get("benchmark"))}</div>')
        if x.get("evidence"):
            bits.append(f'<div class="b"><b>依据：</b>{_e(x.get("evidence"))}</div>')
        bits.append(f'<div class="b"><b>建议：</b>{_e(x.get("suggest") or "")}</div>')
        cards.append('<div class="aip">' + "".join(bits) + '</div>')
    return ('<div class="card"><h2>AI 行业总结与建议 '
            '<span class="tagline">只依据本地缓存，待人工审阅</span></h2>'
            + "".join(cards) + '</div>')


def _page_industry_all(d, ai=None) -> str:
    ind = d.get("industry") or {}
    meta = d.get("meta") or {}
    rng = ind.get("range") or meta.get("range") or {}
    start, end = _e(rng.get("start") or ""), _e(rng.get("end") or "")
    keys = ",".join(str(a.get("key") or "") for a in (meta.get("accounts") or []))
    st = ind.get("status") or {}
    refresh = (f'<form method="post" style="display:inline" '
               f'action="/api/industry/refresh?start={start}&end={end}&accounts={_e(keys)}">'
               f'<button class="btn sec mini" type="submit">重新抓取行业大盘</button></form>')
    status_html = ""
    if _industry_pending(ind):
        status_html = (f'<div class="note"><b>正在自动补齐行业大盘</b>：'
                       f'{_e(st.get("done") or 0)}/{_e(st.get("total") or 0)} 个账号，'
                       f'{_e(st.get("message") or "")}。页面每 20 秒自动刷新，补齐后本页直接出表。</div>')
    elif ind.get("missing"):
        retry = ind.get("retryLater") or []
        labels = {str(a.get("key")): str(a.get("label") or a.get("key"))
                  for a in (meta.get("accounts") or [])}
        retry_txt = ""
        if retry:
            retry_txt = ("其中 " + "、".join(_e(labels.get(str(k), str(k))) for k in retry)
                         + " 本次补齐失败，30 分钟内不自动重试；")
        status_html = (f'<div class="warnbox">本区间还缺 {len(ind.get("missing") or [])} 个账号的行业大盘缓存；'
                       + retry_txt
                       + '自动补齐未在运行，可点「重新抓取行业大盘」强制重试。</div>')
    if st.get("error"):
        status_html += f'<div class="warnbox">上次补齐有失败：{_e(st.get("error"))}</div>'
    head = (f'<div class="card"><h2>行业大盘观察 <span class="tagline">{start} ~ {end}</span></h2>'
            f'<p class="hint">{_e(ind.get("caliber") or "")}</p>'
            f'<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px">{refresh}'
            f'<a class="btn ghost mini" href="/cache?kind=industry">缓存管理</a></div>'
            f'{status_html}</div>')
    if not ind.get("enabled", True):
        return head + '<div class="card"><p class="hint">行业大盘功能已关闭（JD_INDUSTRY=0）。</p></div>'
    facts = ind.get("accounts") or []
    if not facts:
        return (head + '<div class="card"><h2>本区间还没有行业大盘数据</h2>'
                '<p class="hint">报表会先读本地缓存；缺数据时后台自动补齐，不需要去别的页面手动抓。'
                '若自动补齐被关闭或登录态正在被别的任务占用，点上面的「重新抓取行业大盘」即可。</p></div>')

    n_unc_region = sum(len(a.get("uncovered_regions") or []) for a in facts)
    n_unc_word = sum(len(a.get("uncovered_words") or []) for a in facts)
    n_word_gap = sum(len(a.get("word_gaps") or []) for a in facts)
    kpis = "".join([
        _kpi("已接入行业大盘账号", f"{len(facts)} / {len(meta.get('accounts') or [])}",
             "按账号 + 区间命中本地缓存"),
        _kpi("行业高潜地域未覆盖", str(n_unc_region), "来自行业展现 TOP8 与本店地域定向的差集"),
        _kpi("行业热词未覆盖", str(n_unc_word), "本店 w2 词库里没有出现过的行业热词"),
        _kpi("本店落后行业词", str(n_word_gap), "CTR / 转化率 / ROI 至少一项明显落后"),
    ])

    compare_rows = []
    for a in facts:
        s = a.get("self_vs_industry") or {}
        compare_rows.append([
            (a.get("label") or a.get("account"), False),
            (a.get("category") or "—", False),
            ((f'{_n(s.get("own_ctr")):.2f}%', s.get("own_ctr")), True),
            ((f'{_n(s.get("industry_ctr")):.2f}%', s.get("industry_ctr")), True),
            ((f'{_n(s.get("ctr_gap_pp")):+.2f}pp', s.get("ctr_gap_pp")), True),
            ((f'{_n(s.get("own_cvr")):.2f}%', s.get("own_cvr")), True),
            ((f'{_n(s.get("industry_cvr")):.2f}%', s.get("industry_cvr")), True),
            ((f'{_n(s.get("cvr_gap_pp")):+.2f}pp', s.get("cvr_gap_pp")), True),
            ((f'{_n(s.get("cart_gap_pp")):+.2f}pp', s.get("cart_gap_pp")), True),
            ((f'¥{_money(s.get("own_cost"))}', s.get("own_cost")), True),
            ((f'{_n(s.get("own_roi")):.2f}', s.get("own_roi")), True),
        ])
    compare = _ind_table(
        [("账号", False), ("三级类目", False), ("本店CTR", True), ("行业CTR", True), ("CTR差", True),
         ("本店转化率", True), ("行业转化率", True), ("转化率差", True), ("加购率差", True),
         ("本店花费", True), ("本店ROI", True)], compare_rows)

    obs = "".join(f'<li>{_e(x)}</li>' for x in (ind.get("observations") or [])[:12])
    pri = {"高": "l1", "中": "l2", "低": "l3"}
    sugg = "".join(
        f'<div class="aip"><div class="t"><span class="aipri {pri.get(str(s.get("priority") or ""), "l2")}">'
        f'{_e(s.get("priority") or "中")}</span>{_e(s.get("label") or s.get("account") or "")} · '
        f'{_e(s.get("topic") or "")}</div><div class="b">{_e(s.get("text") or "")}</div></div>'
        for s in (ind.get("suggestions") or [])[:16])

    blocks = []
    tables = ind.get("tables") or {}
    for a in facts:
        key = a.get("account")
        label, cat = _e(a.get("label") or key), _e(a.get("category") or "")
        t = tables.get(key) or {}
        regions = t.get("regions") or []
        reg_rows = [[(r.get("mappedAreaName") or "—", False),
                     ((f'{_n(r.get("impressionsPercentage")):.2f}%', r.get("impressionsPercentage")), True),
                     ((f'{_n(r.get("orderPercentage")):.2f}%', r.get("orderPercentage")), True),
                     ((f'{_n(r.get("ctr")):.2f}%', r.get("ctr")), True),
                     ((f'{_n(r.get("cvs")):.2f}%', r.get("cvs")), True),
                     (r.get("impressionRank") or "", True), (r.get("orderRank") or "", True)]
                    for r in regions[:12]]
        kw_rows = [[(r.get("keyWord") or "—", False),
                    ((f'{_n(r.get("impressionExponent")):,.0f}', r.get("impressionExponent")), True),
                    ((f'{_n(r.get("clickExponent")):,.0f}', r.get("clickExponent")), True),
                    ((f'{_n(r.get("ctr")):.2f}%', r.get("ctr")), True),
                    ((f'{_n(r.get("cvs")):.2f}%', r.get("cvs")), True),
                    ((f'¥{_num(r.get("kwImpressionBid"))}', r.get("kwImpressionBid")), True)]
                   for r in (t.get("keywords") or [])[:20]]
        comp_rows = []
        for r in (t.get("compete") or [])[:20]:
            s, i = r.get("self") or {}, r.get("industry") or {}
            comp_rows.append([
                (r.get("keyWord") or "—", False),
                ((f'{_n(s.get("roi")):.2f}', s.get("roi")), True),
                ((f'{_n(s.get("ctr")):.2f}%', s.get("ctr")), True),
                ((f'{_n(i.get("ctr")):.2f}%', i.get("ctr")), True),
                ((f'{_n(s.get("cvs")):.2f}%', s.get("cvs")), True),
                ((f'{_n(i.get("cvs")):.2f}%', i.get("cvs")), True),
                ((f'¥{_num(s.get("cpc"))}', s.get("cpc")), True),
                ((f'¥{_num(s.get("kwImpressionBid"))}', s.get("kwImpressionBid")), True),
                ((f'¥{_num(i.get("kwImpressionBid"))}', i.get("kwImpressionBid")), True),
            ])
        word_rows = []
        for tag, rows in (("热词", t.get("hotWords") or []),
                          ("飙升词", t.get("soaringWords") or []),
                          ("新词", t.get("newWords") or []),
                          ("品牌词", t.get("brandWords") or [])):
            for r in rows[:8]:
                word_rows.append([
                    (tag, False), (r.get("keyWord") or "—", False),
                    (r.get("keyWordRank") or "", True),
                    ((f'{_n(r.get("searchExponent")):,.0f}', r.get("searchExponent")), True),
                    ((f'{_n(r.get("riseRate")):+.2f}%' if r.get("riseRate") is not None else "—",
                      r.get("riseRate") or 0), True),
                    ((f'{_n(r.get("kwCompetitiveness")):,.2f}', r.get("kwCompetitiveness")), True),
                ])
        brand_rows = [[(b.get("no") or "", True), (b.get("name") or "—", False),
                       ((f'{_n(b.get("ctr")):.2f}%', b.get("ctr")), True),
                       ((f'{_n(b.get("cvs")):.2f}%', b.get("cvs")), True),
                       ("本店" if int(_n(b.get("selfBrandFlag"))) == 1 else "", False)]
                      for b in (t.get("brands") or [])[:10]]
        cust = t.get("customer") or {}
        ci, cs = cust.get("industry") or {}, cust.get("self") or {}
        cust_rows = [
            [("行业新客占比", False), ((f'{_n(ci.get("newCustomerCntPercentage")):.2f}%',
                                    ci.get("newCustomerCntPercentage")), True),
             ((f'¥{_num(ci.get("newCustomerCost"))}', ci.get("newCustomerCost")), True),
             ((f'{_n(ci.get("oldCustomerCntPercentage")):.2f}%',
               ci.get("oldCustomerCntPercentage")), True)],
            [("本店新客占比", False), ((f'{_n(cs.get("newCustomerCntPercentage")):.2f}%',
                                    cs.get("newCustomerCntPercentage")), True),
             ((f'¥{_num(cs.get("newCustomerCost"))}', cs.get("newCustomerCost")), True),
             ((f'{_n(cs.get("oldCustomerCntPercentage")):.2f}%',
               cs.get("oldCustomerCntPercentage")), True)],
        ]
        blocks.append(f"""
<div class="card"><h2>{label} · 地域分析 <span class="tagline">{cat} · 行业展现 TOP12</span></h2>
  <p class="hint">地域看板不含直投数据；「覆盖率」是本店地域定向花费与行业高潜地域的对照，仅供选地域时用。</p>
  {_ind_table([("省份", False), ("展现占比", True), ("成交占比", True), ("点击率", True),
               ("转化率", True), ("展现排名", True), ("成交排名", True)], reg_rows)}
</div>
<div class="card"><h2>{label} · 行业关键词榜</h2>
  <p class="hint">展现/点击为指数；「参考出价」是行业侧 kwImpressionBid，不等于本店 CPC。</p>
  {_ind_table([("关键词", False), ("展现指数", True), ("点击指数", True), ("点击率", True),
               ("转化率", True), ("行业参考出价", True)], kw_rows)}
</div>
<div class="card"><h2>{label} · 本店 vs 行业词效率</h2>
  {_ind_table([("关键词", False), ("本店ROI", True), ("本店CTR", True), ("行业CTR", True),
               ("本店转化率", True), ("行业转化率", True), ("本店CPC", True),
               ("本店出价", True), ("行业参考出价", True)], comp_rows)}
</div>
<div class="card"><h2>{label} · 热词 / 飙升词 / 新词 / 品牌词</h2>
  {_ind_table([("类型", False), ("词", False), ("排名", True), ("搜索指数", True),
               ("涨幅", True), ("竞争度", True)], word_rows)}
</div>
<div class="card"><h2>{label} · 品牌榜与新客结构</h2>
  {_ind_table([("排名", True), ("品牌", False), ("点击率", True), ("转化率", True), ("标记", False)], brand_rows)}
  <div style="height:12px"></div>
  {_ind_table([("口径", False), ("新客占比", True), ("新客成本", True), ("老客占比", True)], cust_rows)}
</div>""")

    return (head + f'<div class="grid g3">{kpis}</div>'
            + '<div class="card"><h2>本店 vs 行业（只看比率，指数不与金额相加）</h2>'
            + compare + '</div>'
            + '<div class="card"><h2>行业大盘观察</h2><ul class="sum">' + obs + '</ul></div>'
            + '<div class="card"><h2>行业趋势（分日指数）</h2>' + _chart_html("chIndustryTrend") + '</div>'
            + '<div class="card"><h2>行业时段分布（点击指数）</h2>' + _chart_html("chIndustryHour") + '</div>'
            + "".join(blocks)
            + '<div class="card"><h2>规则层建议（代码按事实算好）</h2>' + sugg + '</div>'
            + _industry_ai_block(ai))


def page_industry(d, ai=None) -> str:
    ind = d.get("industry") or {}
    meta = d.get("meta") or {}
    rng = ind.get("range") or meta.get("range") or {}
    start, end = _e(rng.get("start") or ""), _e(rng.get("end") or "")
    keys = ",".join(str(a.get("key") or "") for a in (meta.get("accounts") or []))
    st = ind.get("status") or {}
    refresh = (f'<form method="post" style="display:inline" '
               f'action="/api/industry/refresh?start={start}&end={end}&accounts={_e(keys)}">'
               f'<button class="btn sec mini" type="submit">重新抓取行业大盘</button></form>')
    status_html = ""
    if _industry_pending(ind):
        status_html = (f'<div class="note"><b>正在自动补齐行业大盘</b>：'
                       f'{_e(st.get("done") or 0)}/{_e(st.get("total") or 0)} 个账号，'
                       f'{_e(st.get("message") or "")}。页面每 20 秒自动刷新，补齐后本页直接出表。</div>')
    elif ind.get("missing"):
        retry = ind.get("retryLater") or []
        labels = {str(a.get("key")): str(a.get("label") or a.get("key"))
                  for a in (meta.get("accounts") or [])}
        retry_txt = ""
        if retry:
            retry_txt = ("其中 " + "、".join(_e(labels.get(str(k), str(k))) for k in retry)
                         + " 本次补齐失败，30 分钟内不自动重试；")
        status_html = (f'<div class="warnbox">本区间还缺 {len(ind.get("missing") or [])} 个账号的行业大盘缓存；'
                       + retry_txt
                       + '自动补齐未在运行，可点「重新抓取行业大盘」强制重试。</div>')
    if st.get("error"):
        status_html += f'<div class="warnbox">上次补齐有失败：{_e(st.get("error"))}</div>'
    head = (f'<div class="card"><h2>行业大盘观察 <span class="tagline">{start} ~ {end}</span></h2>'
            f'<p class="hint">{_e(ind.get("caliber") or "")}</p>'
            f'<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px">{refresh}'
            f'<a class="btn ghost mini" href="/cache?kind=industry">缓存管理</a></div>'
            f'{status_html}</div>')
    if not ind.get("enabled", True):
        return head + '<div class="card"><p class="hint">行业大盘功能已关闭（JD_INDUSTRY=0）。</p></div>'
    facts = ind.get("accounts") or []
    if not facts:
        return (head + '<div class="card"><h2>本区间还没有行业大盘数据</h2>'
                '<p class="hint">报表会先读本地缓存；缺数据时后台自动补齐，不需要去别的页面手动抓。'
                '若自动补齐被关闭或登录态正在被别的任务占用，点上面的「重新抓取行业大盘」即可。</p></div>')

    tables = ind.get("tables") or {}
    all_sugg = ind.get("suggestions") or []
    pri = {"高": "l1", "中": "l2", "低": "l3"}

    def _money_cell(v):
        if v is None or v == "":
            return ("—", 0)
        return (f'¥{_num(v)}', _n(v))

    def _kw_table(acts: list) -> str:
        if not acts:
            return '<p class="hint">本账号暂无可匹配的行业词动作。</p>'
        rows = []
        for x in acts:
            rows.append([
                (x.get("word") or "—", False),
                (x.get("status") or "", False),
                ("/".join(x.get("sources") or []), False),
                ((f'{_n(x.get("own_roi")):.2f}', x.get("own_roi")), True),
                ((f'{_n(x.get("own_cvr")):.2f}%', x.get("own_cvr")), True),
                ((f'{_n(x.get("industry_cvr")):.2f}%', x.get("industry_cvr")), True),
                _money_cell(x.get("current_bid")),
                _money_cell(x.get("suggest_bid")),
                (x.get("action") or "", False),
            ])
        return _ind_table([("词", False), ("状态", False), ("行业信号", False), ("本店ROI", True),
                            ("本店转化率", True), ("行业转化率", True), ("当前出价", True),
                            ("建议出价", True), ("动作", False)], rows)

    tabs, sections = [], []
    for idx, a in enumerate(facts):
        key = str(a.get("account") or "")
        label = _e(a.get("label") or key)
        cat = _e(a.get("category") or "")
        t = tables.get(key) or {}
        s = a.get("self_vs_industry") or {}
        acts = a.get("keyword_actions") or []
        ksum = a.get("keyword_summary") or {}
        cat_html = f'<span class="indmeta">{cat}</span>' if cat else ""
        tabs.append(f'<button type="button" class="indtab{" active" if idx == 0 else ""}" '
                    f'data-ind="{_e(key)}" onclick="indShow(this.dataset.ind,this)">'
                    f'{label}{cat_html}</button>')

        kpis = "".join([
            _kpi("本店花费", f'¥{_money(s.get("own_cost"))}', "行业大盘缓存命中"),
            _kpi("本店 / 行业 CTR", f'{_n(s.get("own_ctr")):.2f}% / {_n(s.get("industry_ctr")):.2f}%',
                 f'{_n(s.get("ctr_gap_pp")):+.2f}pp'),
            _kpi("本店 / 行业转化率",
                 f'{_n(s.get("own_cvr")):.2f}% / {_n(s.get("industry_cvr")):.2f}%',
                 f'{_n(s.get("cvr_gap_pp")):+.2f}pp'),
            _kpi("关键词出价动作", str(len(acts)),
                 f'已投 {ksum.get("invested", 0)} / 未投 {ksum.get("uncovered", 0)}'),
        ])

        compare = _ind_table(
            [("三级类目", False), ("本店CTR", True), ("行业CTR", True), ("CTR差", True),
             ("本店转化率", True), ("行业转化率", True), ("转化率差", True), ("加购率差", True),
             ("本店花费", True), ("本店ROI", True)],
            [[(a.get("category") or "—", False),
              ((f'{_n(s.get("own_ctr")):.2f}%', s.get("own_ctr")), True),
              ((f'{_n(s.get("industry_ctr")):.2f}%', s.get("industry_ctr")), True),
              ((f'{_n(s.get("ctr_gap_pp")):+.2f}pp', s.get("ctr_gap_pp")), True),
              ((f'{_n(s.get("own_cvr")):.2f}%', s.get("own_cvr")), True),
              ((f'{_n(s.get("industry_cvr")):.2f}%', s.get("industry_cvr")), True),
              ((f'{_n(s.get("cvr_gap_pp")):+.2f}pp', s.get("cvr_gap_pp")), True),
              ((f'{_n(s.get("cart_gap_pp")):+.2f}pp', s.get("cart_gap_pp")), True),
              ((f'¥{_money(s.get("own_cost"))}', s.get("own_cost")), True),
              ((f'{_n(s.get("own_roi")):.2f}', s.get("own_roi")), True)]])
        obs = "".join(f'<li>{_e(x)}</li>' for x in (a.get("observations") or []))
        obs_html = f'<ul class="sum">{obs}</ul>' if obs else '<p class="hint">本账号暂无行业观察。</p>'
        sugg = "".join(
            f'<div class="aip"><div class="t"><span class="aipri {pri.get(str(x.get("priority") or ""), "l2")}">'
            f'{_e(x.get("priority") or "中")}</span>{_e(x.get("topic") or "")}</div>'
            f'<div class="b">{_e(x.get("text") or "")}</div></div>'
            for x in all_sugg if x.get("account") == key)
        sugg_html = sugg or '<p class="hint">本账号暂无可执行规则建议。</p>'

        regions = t.get("regions") or []
        reg_rows = [[(r.get("mappedAreaName") or "—", False),
                     ((f'{_n(r.get("impressionsPercentage")):.2f}%', r.get("impressionsPercentage")), True),
                     ((f'{_n(r.get("orderPercentage")):.2f}%', r.get("orderPercentage")), True),
                     ((f'{_n(r.get("ctr")):.2f}%', r.get("ctr")), True),
                     ((f'{_n(r.get("cvs")):.2f}%', r.get("cvs")), True),
                     (r.get("impressionRank") or "", True), (r.get("orderRank") or "", True)]
                    for r in regions[:12]]
        kw_rows = [[(r.get("keyWord") or "—", False),
                    ((f'{_n(r.get("impressionExponent")):,.0f}', r.get("impressionExponent")), True),
                    ((f'{_n(r.get("clickExponent")):,.0f}', r.get("clickExponent")), True),
                    ((f'{_n(r.get("ctr")):.2f}%', r.get("ctr")), True),
                    ((f'{_n(r.get("cvs")):.2f}%', r.get("cvs")), True),
                    ((f'¥{_num(r.get("kwImpressionBid"))}', r.get("kwImpressionBid")), True)]
                   for r in (t.get("keywords") or [])[:20]]
        comp_rows = []
        for r in (t.get("compete") or [])[:20]:
            cs, ci = r.get("self") or {}, r.get("industry") or {}
            comp_rows.append([
                (r.get("keyWord") or "—", False),
                ((f'{_n(cs.get("roi")):.2f}', cs.get("roi")), True),
                ((f'{_n(cs.get("ctr")):.2f}%', cs.get("ctr")), True),
                ((f'{_n(ci.get("ctr")):.2f}%', ci.get("ctr")), True),
                ((f'{_n(cs.get("cvs")):.2f}%', cs.get("cvs")), True),
                ((f'{_n(ci.get("cvs")):.2f}%', ci.get("cvs")), True),
                ((f'¥{_num(cs.get("cpc"))}', cs.get("cpc")), True),
                ((f'¥{_num(cs.get("kwImpressionBid"))}', cs.get("kwImpressionBid")), True),
                ((f'¥{_num(ci.get("kwImpressionBid"))}', ci.get("kwImpressionBid")), True),
            ])
        word_rows = []
        for tag, rows in (("热词", t.get("hotWords") or []),
                          ("飙升词", t.get("soaringWords") or []),
                          ("新词", t.get("newWords") or []),
                          ("品牌词", t.get("brandWords") or [])):
            for r in rows[:8]:
                word_rows.append([
                    (tag, False), (r.get("keyWord") or "—", False),
                    (r.get("keyWordRank") or "", True),
                    ((f'{_n(r.get("searchExponent")):,.0f}', r.get("searchExponent")), True),
                    ((f'{_n(r.get("riseRate")):+.2f}%' if r.get("riseRate") is not None else "—",
                      r.get("riseRate") or 0), True),
                    ((f'{_n(r.get("kwCompetitiveness")):,.2f}', r.get("kwCompetitiveness")), True),
                ])
        brand_rows = [[(b.get("no") or "", True), (b.get("name") or "—", False),
                       ((f'{_n(b.get("ctr")):.2f}%', b.get("ctr")), True),
                       ((f'{_n(b.get("cvs")):.2f}%', b.get("cvs")), True),
                       ("本店" if int(_n(b.get("selfBrandFlag"))) == 1 else "", False)]
                      for b in (t.get("brands") or [])[:10]]
        cust = t.get("customer") or {}
        ci, cs = cust.get("industry") or {}, cust.get("self") or {}
        cust_rows = [
            [("行业新客占比", False), ((f'{_n(ci.get("newCustomerCntPercentage")):.2f}%',
                                    ci.get("newCustomerCntPercentage")), True),
             ((f'¥{_num(ci.get("newCustomerCost"))}', ci.get("newCustomerCost")), True),
             ((f'{_n(ci.get("oldCustomerCntPercentage")):.2f}%',
               ci.get("oldCustomerCntPercentage")), True)],
            [("本店新客占比", False), ((f'{_n(cs.get("newCustomerCntPercentage")):.2f}%',
                                    cs.get("newCustomerCntPercentage")), True),
             ((f'¥{_num(cs.get("newCustomerCost"))}', cs.get("newCustomerCost")), True),
             ((f'{_n(cs.get("oldCustomerCntPercentage")):.2f}%',
               cs.get("oldCustomerCntPercentage")), True)],
        ]

        sections.append(f"""
<div class="indacct{' active' if idx == 0 else ''}" data-ind="{_e(key)}">
  <div class="grid g3">{kpis}</div>
  <div class="card"><h2>{label} · 关键词出价建议
    <span class="tagline">结合本店该词 ROI / 转化率 / 当前出价</span></h2>
    <p class="hint">优先看「已投」：行业榜单只给信号，出价用本店真实 ROI 与保本线判断；
      「未投」给的是小预算起测价，不是直接抢头部。</p>
    {_kw_table(acts)}
  </div>
  <div class="card"><h2>{label} · 本店 vs 行业（只看比率，指数不与金额相加）</h2>{compare}</div>
  <div class="card"><h2>{label} · 行业大盘观察</h2>{obs_html}</div>
  <div class="card"><h2>{label} · 行业趋势（分日指数）</h2>{_chart_html(f"chIndTrend{idx}")}</div>
  <div class="card"><h2>{label} · 行业时段分布（点击指数）</h2>{_chart_html(f"chIndHour{idx}")}</div>
  <div class="card"><h2>{label} · 地域分析 <span class="tagline">{cat} · 行业展现 TOP12</span></h2>
    <p class="hint">地域看板不含直投数据；「覆盖率」是本店地域定向花费与行业高潜地域的对照，仅供选地域时用。</p>
    {_ind_table([("省份", False), ("展现占比", True), ("成交占比", True), ("点击率", True),
                 ("转化率", True), ("展现排名", True), ("成交排名", True)], reg_rows)}
  </div>
  <div class="card"><h2>{label} · 行业关键词榜</h2>
    <p class="hint">展现/点击为指数；「参考出价」是行业侧 kwImpressionBid，不等于本店 CPC。</p>
    {_ind_table([("关键词", False), ("展现指数", True), ("点击指数", True), ("点击率", True),
                 ("转化率", True), ("行业参考出价", True)], kw_rows)}
  </div>
  <div class="card"><h2>{label} · 本店 vs 行业词效率</h2>
    {_ind_table([("关键词", False), ("本店ROI", True), ("本店CTR", True), ("行业CTR", True),
                 ("本店转化率", True), ("行业转化率", True), ("本店CPC", True),
                 ("本店出价", True), ("行业参考出价", True)], comp_rows)}
  </div>
  <div class="card"><h2>{label} · 热词 / 飙升词 / 新词 / 品牌词</h2>
    {_ind_table([("类型", False), ("词", False), ("排名", True), ("搜索指数", True),
                 ("涨幅", True), ("竞争度", True)], word_rows)}
  </div>
  <div class="card"><h2>{label} · 品牌榜与新客结构</h2>
    {_ind_table([("排名", True), ("品牌", False), ("点击率", True), ("转化率", True), ("标记", False)], brand_rows)}
    <div style="height:12px"></div>
    {_ind_table([("口径", False), ("新客占比", True), ("新客成本", True), ("老客占比", True)], cust_rows)}
  </div>
  <div class="card"><h2>{label} · 规则层建议（代码按事实算好）</h2>{sugg_html}</div>
</div>""")

    switcher = (f'<div class="card"><h2>按账号查看 <span class="tagline">'
                f'已接入 {len(facts)} / {len(meta.get("accounts") or [])} 个账号</span></h2>'
                '<p class="hint">切换账号只查看该账号的行业对比、关键词出价建议与地域，不再把所有账号纵向罗列。</p>'
                f'<div class="indtabs">{"".join(tabs)}</div></div>')
    return head + '<div class="indwrap">' + switcher + "".join(sections) + '</div>' + _industry_ai_block(ai)


def render(d, ui: str = "", title: str = "京东广告运营分析 · 跨账号 × 按商品 × 调整复盘",
           ai=None) -> str:
    charts = build_charts(d)
    chart_json = json.dumps(charts, ensure_ascii=False).replace("</", "<\\/")
    sku_chart_json = json.dumps(sku_chart_payload(d), ensure_ascii=False).replace("</", "<\\/")
    echarts_src = _echarts_src()
    ind = d.get("industry") or {}
    # 行业大盘补齐时**不能**再用 <meta http-equiv="refresh">：那是整页定时刷新，
    # 会把用户正在输入的搜索框、滚动位置一起刷掉（表现为「打字几秒后页面自己刷新」）。
    # 改成 JS 轮询 + 三重条件：正在看⑨行业大盘、没在输入框里、补齐任务真的结束了才刷新。
    ind_pending = _industry_pending(ind)
    refresh_meta = ""
    tabs = "".join(
        f'<div class="tab{" active" if i == 0 else ""}" onclick="showTab(\'{cid}\',this)">{_e(label)}</div>'
        for i, (cid, label) in enumerate(TABS))
    ai_html = _ai_block(ai, d)
    pages = [
        ("p-ov", ai_html + page_overview(d)),
        ("p-sku", page_sku(d)),
        ("p-adj", page_adj(d)),
        ("p-plan", page_plan(d)),
        ("p-swa", page_swa(d)),
        ("p-word", page_word(d)),
        ("p-sop", page_playbook(d)),
        ("p-act", page_action(d)),
        ("p-ind", page_industry(d, ai)),
    ]
    body = "".join(
        f'<section class="page{" active" if i == 0 else ""}" id="{cid}">{html}</section>'
        for i, (cid, html) in enumerate(pages))
    meta = d["meta"]
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
{refresh_meta}
<title>{_e(title)}</title>
<style>{CSS}{UI_CSS}{AI_CSS}</style>{echarts_src}</head>
<body>
{navtop("/report")}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{SPIKE_SVG}跨账号 · 按商品 · 调整复盘</div>
  <h1>{_e(title)}</h1>
  <div class="metaline">
    <span>账号：{' / '.join(_e(a["label"]) for a in meta["accounts"])}</span><span class="dot"></span>
    <span>区间：{_e((meta.get("range") or {}).get("start") or meta["windows"][2]["start"])}
      ~ {_e((meta.get("range") or {}).get("end") or meta["windows"][2]["end"])}</span><span class="dot"></span>
    <span>对比基准：{_e(meta["windows"][1]["label"])}</span><span class="dot"></span>
    <span>生成 {_e(meta["generatedAt"])}</span>
  </div>
  {ui}
  <div class="tabs">{tabs}</div>
</div></header>
<div class="wrap">{_coverage_notice(d)}{body}
  <div class="foot">
    数据来源：京准通（概览 / 智能投放 / 快车关键词 / 操作日志 / 行业大盘）+ 商智（商品明细 / 流量概况）。<br>
    行业大盘为按三级类目汇总的<b>指数化</b>口径，只用于比率对比，不与本店金额相加。<br>
    「保本ROI」「毛利/件」「预估净利」：已接入的 SKU 用 ERP 每件<b>到手结算价</b>与货款/运费/包材/人工逐件算，
    分母用商智<b>前台件单价</b>（消费者实付，与京准通 ROI 同口径）；
    未接入（标 <b>*</b>）仍按全店 Excel 成本结构推算 —— 均为投放决策参考，不是财务对账数据。<br>
    本页为按天入库后的<b>区间聚合</b>结果，区间由上方选择器决定。
  </div>
</div>
<script>{JS}</script>
<script>{AI_JS}</script>
<script>window.__CHARTS={chart_json};</script>
<script>window.__SKUCHART={sku_chart_json};</script>
<script>window.__IND_PENDING = {'true' if ind_pending else 'false'};</script>
<script>{IND_JS}</script>
</body></html>"""


def main() -> int:
    src = config.BASE_DIR / "data" / "analysis2.json"
    if not src.exists():
        print("[ERR] 未找到 data/analysis2.json，请先运行 python -m jd_roi.analyze2")
        return 1
    d = json.loads(src.read_text(encoding="utf-8"))
    html = render(d)
    out = config.BASE_DIR / "ad_roi_report_v2.html"
    out.write_text(html, encoding="utf-8")
    print(f"[OK] 报告已生成 -> {out}  ({len(html) / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
