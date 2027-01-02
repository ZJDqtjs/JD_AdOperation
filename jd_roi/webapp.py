# -*- coding: utf-8 -*-
"""Web 控制台：任意区间分析与报表。

启动：
    uvicorn jd_roi.webapp:app --host 0.0.0.0 --port 8000

页面：
    /            控制台（区间选择、数据覆盖、立即抓取、扫码登录）
    /report      任意区间的聚合分析报表（自带区间选择器；⑨行业大盘页签）
    /ai          独立 AI 分析台：每日 AI 报告 + 可追问对话框（含思考过程流式展示）
    /paycomm     CPS 花费：按 SKU 看付款佣金金额，可导出 Excel
    /paycomm/spend  京准通花费：按 SKU 看广告花费（智能投放 + 全站智能推广），可导出 Excel
    /price      SKU 前台价：逐日看每个 SKU 的成交均价怎么变（读本地按天入库的商智明细）
    /cashflow    广告费流水：账户余额、充值/消费柱状图、每日消耗（财务记录口径）
    /login       扫码登录

API：
    GET  /api/status            运行状态 / 登录状态 / 最近一次任务
    GET  /api/cps/days          CPS 按天缓存（京东联盟订单明细，完成日口径）
    GET  /api/cps/skus          区间 CPS 的按 SKU 明细（同上，拼按天缓存）
    GET  /api/coverage          按天数据覆盖情况
    GET  /api/analysis          区间分析 JSON
    GET  /api/industry/status   行业大盘缓存补齐进度
    POST /api/industry/run      起后台任务补齐/重抓行业大盘
    POST /api/industry/refresh  报表页「重新抓取」→ 重抓后跳回报表
    GET  /api/run/status        抓取进度 + 抓取锁状态
    POST /api/run               触发抓取（后台线程）
    POST /api/run/cancel        取消当前抓取 / 解锁卡死的抓取锁
    GET  /api/ai/status         AI 生成状态（含当前 job 的思考/成文进度）
    POST /api/ai/run            生成整份 AI 报告（后台线程，返回 jobId）
    POST /api/ai/chat           对话框追问（后台线程，返回 jobId，**立即返回**）
    GET  /api/ai/stream         SSE：某 job 的 phase/reasoning/content/done 事件流（可续传）
    GET  /api/ai/jobs           最近 AI 任务快照（刷新后找回未完成生成）
    GET  /api/compete           SKU 竞品/关键词分析缓存（前台价页右侧面板）
    POST /api/compete/run       后台抓取某个 SKU 的同款/行业词/京东推词
    GET  /api/compete/status    竞品抓取进度
    POST /api/compete/ai        用现有 LLM 配置解读竞品与关键词数据
    POST /api/price/probe       探寻降价商品的前台原因（商品页价 + 活动标识，后台线程）
    GET  /api/price/probe/status 商品页探寻进度
    GET  /api/tasks             任务中心：运行中 + 历史任务
    GET  /api/tasks/{id}        单个任务详情（含完整日志）
    POST /api/tasks/{id}/cancel 取消该任务（仅运行中的可取消）
    POST /api/tasks/{id}/rerun  按原参数重跑
    POST /api/tasks/clear       清空历史任务
    POST /api/login/start       开始扫码登录
    POST /api/login/password    账号密码 / 交互式浏览器登录（容器内 Xvfb + CDP 画面中继）
    GET  /api/login/qr          登录二维码 PNG
    GET  /api/login/screen      交互式登录实时画面 JPEG（HTTP 长轮询，兼容 nginx 反代）
    POST /api/login/input       交互式登录鼠标拖拽与键盘输入转发
    POST /api/login/action      交互式登录快捷操作（刷新 / 重填 / 切密码框）
    WS   /api/login/live        交互式登录 WebSocket 实时画面与输入通道
    GET  /api/login/status      登录状态
    POST /api/login/cancel      取消登录
"""
from __future__ import annotations

import asyncio
import datetime as dt
import html
import io
import json
import os
import re
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import (HTMLResponse, JSONResponse, PlainTextResponse,
                               RedirectResponse, Response, StreamingResponse)

from . import (activity, activity_ui, aijobs, ai_page, analyze2, analyze_ai, cashflow, compete, config,
               dailystore as ds, gmv_spend, industry, itemprobe, llm, login_live, maobao, mc_compete,
               mc_compete_ui, midmonth, mobile_api, paycomm, plan_review, pop_orders, pricewatch,
               profile_lock, profit, report2, scrape_day, settings, unionprice, vs)

settings.ensure_dirs()
app = FastAPI(title="京东广告运营分析服务", docs_url="/api/docs", redoc_url=None)

# ================================================================ 子路径挂载
# 公网 nginx 把本服务反代到子路径（如 http://<ip>/jdfenxi/）时，页面里的根路径
# 链接（href="/login"、fetch('/api/...')）和 302 的 Location 都要补上前缀，
# 否则浏览器会把这些地址解析到主站根路径，跑到别的应用上。
# 前缀按请求决定：nginx 反代时带 X-Forwarded-Prefix（如 /jdfenxi），直连
# （局域网 http://<ip>:8011/）没有该头，回退到环境变量 JD_URL_PREFIX；都为空时
# 行为与原来完全一致。
URL_PREFIX = (os.getenv("JD_URL_PREFIX", "") or "").rstrip("/")

_ATTR_RE = re.compile(r'\b(href|src|action)=(["\'])/(?!/)')
# 只给已知的首段路径补前缀，避免误伤 JS 里的 split('/') 之类的普通字符串
_URL_STR_RE = re.compile(
    r'(["\'])/(?=(?:api|login|report|vs|ai|assets|healthz|favicon\.ico'
    r'|cashflow|paycomm|profit|price|compete-sales|cache|pop|phone)\b)')


@app.middleware("http")
async def _prefix_urls(request: Request, call_next):
    prefix = (request.headers.get("x-forwarded-prefix") or URL_PREFIX or "").rstrip("/")
    resp = await call_next(request)
    if not prefix:
        return resp
    loc = resp.headers.get("location")
    if loc and loc.startswith("/") and not loc.startswith("//"):
        resp.headers["location"] = prefix + loc
    # SSE（/api/ai/stream）等非 HTML 响应原样放行，不能缓冲
    if "text/html" not in resp.headers.get("content-type", ""):
        return resp
    buf = bytearray()
    async for chunk in resp.body_iterator:
        buf += chunk if isinstance(chunk, bytes) else chunk.encode("utf-8")
    text = buf.decode("utf-8", "replace")
    text = _ATTR_RE.sub(lambda m: f"{m.group(1)}={m.group(2)}{prefix}/", text)
    text = _URL_STR_RE.sub(lambda m: f"{m.group(1)}{prefix}/", text)
    headers = {k: v for k, v in resp.headers.items()
               if k.lower() not in ("content-length", "content-type")}
    return Response(content=text.encode("utf-8"), status_code=resp.status_code,
                    headers=headers, media_type="text/html; charset=utf-8")


# ================================================================ 移动端（PWA）
# 手机端单独一套精简界面：接口在 /api/mobile/*，静态资源挂在 /phone。
# 资源目录在仓库根的 mobile/（不进 Python 包），容器里靠 bind mount 到 /app/mobile。
MOBILE_DIR = None
for _cand in (Path("/app/mobile"),
               Path(__file__).resolve().parent.parent / "mobile",
               Path(__file__).resolve().parent / "mobile"):
    if _cand.is_dir():
        MOBILE_DIR = _cand
        break

if MOBILE_DIR is not None:
    from fastapi.staticfiles import StaticFiles

    @app.get("/phone", include_in_schema=False)
    def _phone_root(request: Request):
        """``/phone`` → ``/phone/``（带末尾斜杠）。

        必须带末尾斜杠：页面里用的是相对路径（``app.css`` / ``sw.js``），
        只有在 ``/phone/`` 下才会解析成 ``/phone/app.css``，反代到子路径
        （nginx ``X-Forwarded-Prefix: /jdfenxi``）时也才能自动带上前缀。

        这里不能用 StaticFiles 自带的目录重定向：它生成的是**绝对地址**
        （http://host/phone/），中间的补前缀逻辑只处理以 "/" 开头的 Location，
        反代场景下前缀会被丢掉，浏览器就跳到主站根路径去了。
        """
        prefix = (request.headers.get("x-forwarded-prefix") or URL_PREFIX or "").rstrip("/")
        scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
        host = request.headers.get("x-forwarded-host") or request.url.netloc
        return RedirectResponse(f"{scheme}://{host}{prefix}/phone/", status_code=307)

    @app.get("/phone/manifest.webmanifest", include_in_schema=False)
    def _phone_manifest():
        # 静态挂载也能返回 manifest，但显式声明 Content-Type 更稳
        # （部分安卓浏览器对 application/octet-stream 的 manifest 直接忽略）
        fp = MOBILE_DIR / "manifest.webmanifest"
        if not fp.exists():
            return JSONResponse({"ok": False}, status_code=404)
        return Response(content=fp.read_bytes(),
                        media_type="application/manifest+json")

    @app.get("/api/mobile/version", include_in_schema=False)
    def _mobile_version():
        """当前前端构建号（从 app.js 里的 BUILD 常量读）。

        手机端每次启动会拿它和本地 BUILD 比一次，不一致就强制重载。
        这样「改了代码手机上没变化」的问题就不复存在 —— 不管是 HTTP 缓存
        还是 Service Worker 缓存，服务端说了什么就是什么。
        """
        build = ""
        try:
            fp = MOBILE_DIR / "app.js"
            if fp.exists():
                m = re.search(r"const BUILD = '([^']+)'",
                              fp.read_text(encoding="utf-8"))
                build = m.group(1) if m else ""
        except Exception:  # noqa: BLE001
            build = ""
        return JSONResponse({"ok": True, "build": build},
                            headers={"Cache-Control": "no-store"})

    @app.get("/phone/sw.js", include_in_schema=False)
    def _phone_sw():
        fp = MOBILE_DIR / "sw.js"
        if not fp.exists():
            return PlainTextResponse("", status_code=404)
        # Service Worker 必须每次都拿最新的，否则改了版本号也刷不掉
        return Response(content=fp.read_bytes(), media_type="text/javascript",
                        headers={"Cache-Control": "no-store"})

    app.mount("/phone", StaticFiles(directory=str(MOBILE_DIR), html=True),
              name="mobile")
    print(f"[webapp] 移动端已挂载：/phone （资源目录 {MOBILE_DIR}）", flush=True)
else:
    print("[webapp] 未找到 mobile/ 目录，移动端未挂载", flush=True)


@app.middleware("http")
async def _phone_cache_control(request: Request, call_next):
    """给 /phone 下的静态资源定缓存策略。

    之前这些文件只有 etag/last-modified、**没有 Cache-Control**，浏览器就按
    RFC7234 的「启发式缓存」自己算一个时长（大约是文件存在时长的 10%）。结果：
    改了 mobile/app.js 之后，手机上再怎么刷新、甚至重启容器，浏览器都可能
    直接用本地旧副本，根本不回头问服务器 —— 表现就是「改了没变化」。

    这里给外壳（html/css/js/manifest）加 no-cache：意思是「可以存，但每次
    用之前必须先问服务器校验」，配合 etag 命中时只回 304、不重传 body，
    流量几乎不增加，但改动一定能生效。图标是内容固定的，给长缓存。
    """
    resp = await call_next(request)
    path = request.url.path
    if path.startswith("/phone") and "cache-control" not in resp.headers:
        if path.endswith((".html", ".css", ".js", ".webmanifest")) or path in ("/phone", "/phone/"):
            resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        elif path.endswith((".png", ".svg", ".ico")):
            resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp

mobile_api.register(app)

KINDS_UI = [("jzt_campaign", "概览计划"), ("jst_campaign", "投放计划"),
            ("jst_sku", "投放商品"), ("jst_searchword", "搜索词"),
            ("kw", "关键词"), ("kw_ad", "关键词创意(按品)"),
            ("swa_campaign", "全站营销"), ("sz_product", "商智商品"),
            ("sz_flow", "商智流量"), ("oplog", "操作日志"),
            ("hourly", "分时")]


# ================================================================ 工具
def _e(s) -> str:
    return html.escape(str("" if s is None else s), quote=True)


def _today() -> dt.date:
    # 走 settings 的目标时区；裸 now() 在进程时区被污染成 UTC 时会少一天
    return settings.today()


def _yesterday() -> dt.date:
    return _today() - dt.timedelta(days=1)


def resolve_range(start: str | None, end: str | None, days: int | None) -> tuple:
    """把 (start,end,days) 归一成具体的 [start,end]。默认最近 7 天（到昨天）。"""
    if start and end:
        return ds.norm_day(start), ds.norm_day(end)
    n = int(days) if days else 7
    n = max(n, 1)
    e = _yesterday()
    s = e - dt.timedelta(days=n - 1)
    return s.isoformat(), e.isoformat()


def ui_range(start: str | None, end: str | None, days: int | None,
             default_days: int = 7) -> tuple:
    """界面默认区间：未显式给日期时，**贴着本地已抓取的数据**（最新一天往前 N 天）。

    这样打开报表/看 JSON 默认落在「有数据的区间」，
    也与夜间 AI 解读的区间一致（否则默认区间会跨到还没抓的日期）。
    """
    if start and end:
        return ds.norm_day(start), ds.norm_day(end)
    n = int(days) if days else default_days
    rng = analyze_ai.local_range(settings.ad_accounts(), max(n, 1))
    if rng:
        return rng
    return resolve_range(None, None, n)


def _last_month_range() -> tuple:
    """上个自然月整月（花费一览的默认区间：CPS 佣金结算有滞后，上月最稳）。"""
    today = _today()
    last_end = today.replace(day=1) - dt.timedelta(days=1)
    return last_end.replace(day=1).isoformat(), last_end.isoformat()


def account_list(accounts) -> list:
    """把账号筛选参数归一成账号列表。

    复选框同名提交会变成 `?accounts=main&accounts=b`（多值），
    而 FastAPI 对 `str` 类型只取最后一个值、Starlette 的 `query_params.get` 也是取最后一个，
    结果就是「两个都勾选，只有最后一个生效」。所以这里统一按列表接收，
    同时兼容 `?accounts=main,b` 这种逗号串。空/无效值 = 全部**广告**账号
    （只看订单的 POP 店不参与广告报表，走 /pop 页）。

    注意：以函数方式直接调用接口（测试、脚本）时，FastAPI 的 `Query(None)` 默认值
    会原样传进来，它不是字符串也不是列表 —— 这种情况按「未筛选」处理。
    """
    if isinstance(accounts, str):
        raw = [accounts]
    elif isinstance(accounts, (list, tuple, set)):
        raw = list(accounts)
    else:
        return settings.ad_accounts()
    keys = set()
    for item in raw:
        keys.update(x.strip() for x in str(item).split(",") if x.strip())
    if not keys:
        return settings.ad_accounts()
    got = [a for a in settings.ad_accounts() if a["key"] in keys]
    return got or settings.ad_accounts()


def _ensure_industry(keys: list, start: str, end: str, *, force: bool = False) -> dict:
    """报表/AI 生成前先命中本地缓存；缺的账号起后台补齐，不阻塞页面渲染。"""
    try:
        return industry.ensure(keys, start, end, force=force)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "blocks": {}, "missing": list(keys), "status": {}}


def _range_bar(start: str, end: str, keys: list, action: str = "/report",
               show_accounts: bool = True, extra: str = "") -> str:
    """区间选择器（控制台与报表共用）。"""
    n = (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days + 1
    presets = [("昨天", 1), ("近3天", 3), ("近7天", 7), ("近14天", 14), ("近30天", 30)]
    pre_html = "".join(
        f'<button type="button" class="pre" onclick="setRange({d})">{_e(lab)}</button>'
        for lab, d in presets)
    # 日历口径的快捷区间（与花费/利润页一致）：本月 / 上月 / 上上月
    today = _today()
    first = today.replace(day=1)
    lm_end = first - dt.timedelta(days=1)
    lm_start = lm_end.replace(day=1)
    pm_end = lm_start - dt.timedelta(days=1)
    pm_start = pm_end.replace(day=1)
    # 今天的数据还没出全（商智只到昨天），所以「本月」一律止于昨天；
    # 每月 1 号本月还没有完整一天，此时不显示「本月」，避免点出一个空区间。
    yday = today - dt.timedelta(days=1)
    cal = ([("本月", first, yday)] if first <= yday else []) + [
        ("上月", lm_start, lm_end), ("上上月", pm_start, pm_end)]
    cal_html = "".join(
        f'<button type="button" class="pre" onclick="setSpan(\'{s.isoformat()}\',\'{e.isoformat()}\')">'
        f'{_e(lab)}</button>'
        for lab, s, e in cal)
    acc_html = ""
    if show_accounts:
        boxes = "".join(
            f'<label><input type="checkbox" name="accounts" value="{_e(a["key"])}"'
            f'{" checked" if a["key"] in keys else ""}>{_e(a["label"])}</label>'
            for a in settings.ad_accounts())
        acc_html = f'<span style="width:8px"></span>{boxes}'
    return f"""
<form class="rangebar" method="get" action="{_e(action)}" id="rangeForm">
  <label>起 <input type="date" name="start" id="rbStart" value="{_e(start)}"></label>
  <label>止 <input type="date" name="end" id="rbEnd" value="{_e(end)}"></label>
  <span class="mini" id="rbDays" style="color:var(--muted)">共 {n} 天</span>
  {cal_html}<span class="sep"></span>{pre_html}{acc_html}
  <button type="submit">生成分析</button>
  {extra}
</form>
<script>
function setSpan(a,b){{ rbStart.value=a; rbEnd.value=b; upd(); }}
function setRange(n){{
  var e=new Date(rbEnd.value||"{_e(end)}");
  if(!rbEnd.value) e=new Date("{_e(end)}");
  var s=new Date(e.getTime()-(n-1)*86400000);
  rbStart.value=s.toISOString().slice(0,10);
  rbEnd.value=e.toISOString().slice(0,10);
  upd();
}}
function upd(){{
  var a=new Date(rbStart.value), b=new Date(rbEnd.value);
  if(isNaN(a)||isNaN(b)) return;
  document.getElementById('rbDays').textContent='共 '+(Math.round((b-a)/86400000)+1)+' 天';
}}
(function(){{var s=document.getElementById('rbStart'),e=document.getElementById('rbEnd');
  if(s&&e){{s.addEventListener('change',upd);e.addEventListener('change',upd);upd();}}}})();
</script>"""


# ================================================================ 控制台
# 控制台复用报表页的同一套设计系统（奶油画布 × 珊瑚 × 深墨），只做局部覆盖，
# 避免"两个页面两套风格"的割裂。
DASH_CSS = report2.CSS + """
.wrap{max-width:1300px;padding:0 24px 64px}
header.top{padding:26px 0 0;margin-bottom:24px}
header.top h1{font-size:36px}
.topnav{margin-top:16px;display:flex;gap:8px;flex-wrap:wrap;align-items:center}
/* 覆盖日历 */
.days{display:flex;flex-wrap:wrap;gap:4px;margin-top:8px}
.days i{width:16px;height:16px;border-radius:4px;background:var(--hair);display:block}
.days i.on{background:var(--green)}
/* 数字列 */
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
/* 任务中心弹窗 */
.modal{display:none;position:fixed;inset:0;background:rgba(20,20,19,.5);z-index:80;
  -webkit-backdrop-filter:blur(3px);backdrop-filter:blur(3px);padding:32px 16px;overflow:auto}
.modal.open{display:block}
.modal-card{max-width:1040px;margin:0 auto;background:var(--canvas);border:1px solid var(--hair);
  border-radius:var(--r-lg);box-shadow:var(--shadow-lift);animation:fadeup .22s ease}
.modal-head{display:flex;align-items:center;gap:10px;padding:18px 22px;border-bottom:1px solid var(--hair);
  position:sticky;top:0;background:var(--canvas);border-radius:var(--r-lg) var(--r-lg) 0 0;z-index:2}
.modal-head h2{margin:0;font-size:20px;font-weight:400;font-family:var(--serif);flex:1;color:var(--ink)}
.modal-body{padding:18px 22px;max-height:76vh;overflow:auto}
.tasklog{background:var(--dark);color:var(--on-dark);border-radius:var(--r-sm);padding:12px 14px;
  font-size:12px;line-height:1.75;max-height:200px;overflow:auto;white-space:pre-wrap;
  word-break:break-all;font-family:var(--mono);margin-top:10px}
.tm{display:flex;flex-wrap:wrap;gap:8px 16px;font-size:12.5px;color:var(--body);margin:8px 0}
.tm b{font-weight:600;color:var(--ink)}
.trow{cursor:pointer}
.trow:hover td{background:var(--soft)}
.trow.open td{background:var(--surface-card)}
tbody .det td{background:var(--soft);padding:12px 11px}
/* 登录页 */
.fld{margin-bottom:12px}
.fld input{padding:10px 12px;border-radius:var(--r-sm);border:1px solid var(--hair);font-size:14px;
  width:340px;max-width:82vw;background:var(--canvas);color:var(--ink)}
.fld input:focus{outline:none;border-color:var(--primary);box-shadow:0 0 0 3px rgba(204,120,92,.15)}
.qrbox{background:var(--canvas);border:1px solid var(--hair);border-radius:var(--r-md);padding:16px;
  display:inline-block}
.qrbox img{display:block;max-width:320px;image-rendering:pixelated}
.warn{background:var(--amberbg);border-left:3px solid var(--amber);padding:12px 16px;
  border-radius:0 var(--r-sm) var(--r-sm) 0;font-size:12.5px;color:var(--amberink);margin:12px 0;line-height:1.75}
/* 控制台通栏账号登录状态条 */
.login-strip{margin-top:14px;background:var(--surface-card);border:1px solid var(--hair);
  border-radius:var(--r-md);padding:14px 18px}
.lg-bar{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.lg-bar-l{display:flex;align-items:center;gap:10px;flex-wrap:wrap;min-width:0}
.lg-bar-r{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.lg-ttl{font-size:12px;font-weight:600;color:var(--muted);letter-spacing:.02em}
.lg-head{display:inline-flex;align-items:center;gap:8px;flex-wrap:wrap;line-height:1.2}
.lg-ratio{font-size:13px;font-weight:600;color:var(--strong);font-variant-numeric:tabular-nums}
.lg-dot{width:3px;height:3px;border-radius:50%;background:var(--muted2);flex:none}
.lg-meta{font-size:12px;color:var(--muted);line-height:1.4}
.lg-chips{display:flex;flex-wrap:wrap;align-items:center;gap:7px;margin-top:10px}
.lg-chip{display:inline-flex;align-items:center;gap:6px;padding:4px 11px 4px 9px;border-radius:999px;
  font-size:12.5px;line-height:1.35;background:var(--canvas);border:1px solid var(--hair);
  color:var(--ink);text-decoration:none;transition:border-color .15s,background .15s,transform .12s;white-space:nowrap}
.lg-chip:hover{border-color:var(--primary);text-decoration:none;transform:translateY(-1px)}
.lg-chip i{width:7px;height:7px;border-radius:50%;flex:none;background:#c2bbb0}
.lg-chip.ok i{background:var(--green)}
.lg-chip.bad{border-color:#e8b9b2;background:#fdf2f0;color:var(--red);font-weight:600}
.lg-chip.bad i{background:var(--red)}
.lg-chip.warn{border-color:#e3cf9d;background:var(--amberbg);color:var(--amberink)}
.lg-chip.warn i{background:var(--amber)}
.lg-tag{font-style:normal;font-size:10.5px;padding:0 5px;border-radius:4px;
  background:var(--soft);color:var(--muted);border:1px solid var(--hair);font-weight:500}
.lg-chip.bad .lg-tag{background:rgba(192,57,43,.08);border-color:#e8b9b2;color:var(--red)}
.lg-sep{width:1px;height:18px;background:var(--hair);margin:0 3px;flex:none}
details>summary{cursor:pointer}
"""


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    start, end = resolve_range(request.query_params.get("start"), request.query_params.get("end"), 7)
    cov = ds.coverage()
    st = ds.read_state()
    lr = st.get("lastRun") or {}
    run = scrape_day.runtime_status()
    keys = [a["key"] for a in settings.ad_accounts()]
    lr_html = "尚未执行过抓取"
    if lr.get("start"):
        lr_html = f"{_e(lr.get('start'))} ~ {_e(lr.get('end'))}（完成于 {_e(st.get('lastRunAt') or '-')}）"

    rows = []
    for a in settings.ad_accounts():
        k = a["key"]
        c = cov.get(k) or {}
        d = c.get("days") or {}
        per = c.get("kinds") or {}
        cells = ""
        for kind, label in KINDS_UI:
            info = per.get(kind) or {}
            cnt = info.get("count", 0)
            last = (info.get("last") or "—")[5:]
            cls = "" if cnt else ' style="color:var(--muted2)"'
            cells += (f'<td class="n"{cls}><b>{cnt}</b>'
                      f'<div style="font-size:11px;color:var(--muted2)">{_e(last)}</div></td>')
        rows.append(
            f'<tr><td class="l"><b>{_e(a.get("label"))}</b>'
            f'<div class="mini">{_e(k)} · ID {_e(a.get("account_id"))}</div></td>'
            f'<td class="n"><b>{d.get("count", 0)}</b></td>'
            f'<td class="n mini">{_e(d.get("first") or "—")}<br>{_e(d.get("last") or "—")}</td>'
            f'{cells}</tr>')

    kinds_head = "".join(f'<th class="n">{_e(lab)}'
                         f'<div style="font-weight:400;font-size:10.5px;color:var(--muted2)">'
                         f'天 / 最近</div></th>' for _k, lab in KINDS_UI)

    # 覆盖日历（近 30 天）
    gap = scrape_day.catchup_range()
    gap_html = ("数据已是最新" if gap is None
                else f'库内最新 {_e(scrape_day.newest_day() or "无")}，'
                     f'下次将抓 {_e(gap[0])} ~ {_e(gap[1])}'
                     f'（{len(ds.day_span(gap[0], gap[1]))} 天）')

    cal = ""
    for a in settings.ad_accounts():
        k = a["key"]
        have = set(ds.days_for(k, "jzt_campaign"))
        cells = ""
        for i in range(29, -1, -1):
            day = (_today() - dt.timedelta(days=i)).isoformat()
            on = "on" if day in have else ""
            cells += f'<i class="{on}" title="{day}"></i>'
        cal += (f'<div style="margin:10px 0"><b>{_e(a.get("label"))}</b>'
                f'<span class="hint" style="margin-left:8px">近30天（绿=已入库）</span>'
                f'<div class="days">{cells}</div></div>')

    login_state = _login.snapshot()
    login_html = {
        "idle": '<span class="badge b-idle">未开始</span>',
        "starting": '<span class="badge b-warn">启动中…</span>',
        "waiting": '<span class="badge b-warn">等待登录</span>',
        "need_verify": '<span class="badge b-warn">待人工验证</span>',
        "logged_in": '<span class="badge b-ok">已登录</span>',
        "timeout": '<span class="badge b-bad">超时</span>',
        "error": f'<span class="badge b-bad">失败</span>',
    }.get(login_state.get("state"), '<span class="badge b-idle">—</span>')

    lock = run.get("lock") or {}
    # 任务中心过去只看「日抓取/补数」这一条任务线，团长活动、月度利润、花费抓取
    # 只要占着浏览器登录态，这里仍显示「空闲」，但别的页面会拒绝抓取——两处对不上。
    # 这里把所有会拿同一把 profile 锁的任务都算进来，如实显示谁在占用。
    holders: list[str] = []
    if run.get("active"):
        holders.append("日抓取/补数")
    try:
        if (activity.runtime_status() or {}).get("active"):
            holders.append("团长活动")
    except Exception:  # noqa: BLE001
        pass
    for _runner, _name in ((_profit, "月度利润"), (_paycomm, "CPS 花费"),
                           (_paycomm_spend, "京准通花费")):
        try:
            if (_runner.snapshot() or {}).get("running"):
                holders.append(_name)
        except Exception:  # noqa: BLE001
            pass
    if not holders and lock.get("locked") and lock.get("alive"):
        holders.append("其它抓取")
    busy = ""
    if run.get("active"):
        task_html = '<span class="badge b-warn">运行中</span>'
    elif holders:
        task_html = f'<span class="badge b-warn">占用中（{_e(holders[0])}）</span>'
    elif lock.get("stale"):
        task_html = '<span class="badge b-bad">锁卡死</span>'
    elif run.get("cancelled"):
        task_html = '<span class="badge b-warn">已取消</span>'
    else:
        task_html = '<span class="badge b-ok">空闲</span>'
    if holders:
        task_hint = ("浏览器登录态正被 %s 使用（%s 开始），这期间其它抓取会被拒绝；"
                     "等它结束再查，已有缓存仍可看"
                     % ("、".join(holders), _e(lock.get("acquiredAt") or "-")))
    elif lock.get("stale"):
        task_hint = ('抓取锁被占用（持有者 %s，开始于 %s），但没有存活的任务线程'
                     % (_e(lock.get("thread") or lock.get("name") or "未知"),
                        _e(lock.get("acquiredAt") or "-")))
    else:
        task_hint = _e(run.get("progress") or "")

    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>京东广告运营分析服务</title><style>{DASH_CSS}</style>
<style>{report2.UI_CSS}</style></head><body>
{report2.navtop("/")}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}广告运营控制台</div>
  <h1>京东广告运营分析服务</h1>
  <div class="metaline">
    <span>按天自动入库</span><span class="dot"></span>
    <span>任意区间聚合分析</span><span class="dot"></span>
    <span>每天 {settings.SCHEDULE_HOUR:02d}:{settings.SCHEDULE_MINUTE:02d}
      （±{settings.SCHEDULE_JITTER_MIN} 分钟，{_e(settings.TZ)}）抓取前一天</span>
  </div>
  {_range_bar(start, end, keys, "/report")}
</div></header>
<div class="wrap">

<div class="grid g3">
  <div class="kpi">
    <div class="lbl">最近一次自动抓取</div>
    <div class="val" style="font-size:15px;line-height:1.45">{lr_html}</div>
  </div>
  <div class="kpi click" onclick="openTasks()" title="点击查看任务中心：运行中与历史任务">
    <div class="lbl">当前任务</div>
    <div class="val" style="font-size:17px">{task_html}</div>
    <div class="sub">{task_hint}{busy}</div>
    <div class="sub" style="color:var(--primary);font-weight:600">查看任务中心 →</div>
  </div>
  <div class="kpi">
    <div class="lbl">抓取回刷窗口</div>
    <div class="val">最近 {settings.REFRESH_DAYS} 天</div>
    <div class="sub">每晚重刷以修正归因延迟</div>
  </div>
</div>

<div class="login-strip" id="loginStrip">
  <div class="lg-bar">
    <div class="lg-bar-l">
      <span class="lg-ttl">账号登录状态</span>
      <span class="lg-head" id="loginVal"><span class="badge b-idle">未检查</span></span>
      <span class="lg-dot"></span>
      <span class="lg-meta" id="keepHint">保活状态加载中…</span>
    </div>
    <div class="lg-bar-r">
      <button class="btn sec mini" onclick="checkLogin()">检查全部</button>
      <button class="btn sec mini" onclick="keepNow()">立即续期</button>
      <a class="btn ghost mini" href="/login">账号与登录 →</a>
    </div>
  </div>
  <div class="lg-chips" id="loginChips"></div>
</div>

<div class="card" style="margin-top:18px">
  <h2>数据覆盖 <span class="tagline">按天入库</span>
    <a class="btn ghost mini" style="margin-left:auto" href="/cache">缓存管理 →</a></h2>
  <p class="hint">按天入库；<b>只要某天缺数据，区间分析就会按 0 计入</b>。缺哪几天可以用下方「立即抓取」补。</p>
  <div class="note">补数策略：<b>{gap_html}</b>。定时任务会把「停机期间的空洞」和「最近 {settings.REFRESH_DAYS} 天回刷」合并成一次抓取。</div>
  <div class="grid g2">{cal}</div>
  <div class="tblwrap short" style="margin-top:16px">
    <table><thead><tr><th class="l noSort">账号</th><th class="n noSort">总天数</th>
      <th class="n noSort">区间</th>{kinds_head}</tr></thead>
    <tbody>{''.join(rows)}</tbody></table>
  </div>
</div>

<div class="card">
  <h2>手动抓取 / 补数 <span class="tagline">只补缺失，或强制覆盖</span></h2>
  <p class="hint">选择要抓的日期（只抓缺失的天；勾选「强制」会覆盖重抓）。默认抓昨天。</p>
  <div class="toolbar">
    <label class="mini">从 <input type="date" id="runStart" value="{_e(start)}"></label>
    <label class="mini">到 <input type="date" id="runEnd" value="{_e(end)}"></label>
    <label class="mini"><input type="checkbox" id="runForce"> 强制覆盖</label>
    <button class="btn" onclick="doRun()">立即抓取</button>
    <button class="btn sec" onclick="quickRun(1)">补昨天</button>
    <button class="btn sec" onclick="quickRun(3)">补近3天</button>
    <button class="btn sec" onclick="doCancel()">取消 / 解锁</button>
    <span id="runMsg" class="hint" style="margin:0"></span>
  </div>
  <div class="note">说明：京准通是「点击后 15 天归因」，昨天的数据在未来两周还会增长，所以每晚都会<b>回刷最近 {settings.REFRESH_DAYS} 天</b>。商智数据当天结算后不再变化。</div>
</div>

<div class="card">
  <h2>报表说明 <span class="tagline">区间 → 环比</span></h2>
  <p class="hint">
    顶部选择任意区间 → 「生成分析」。报表会以<b>所选区间</b>为最新一期，自动往前取两个等长区间做<b>环比</b>，
    并包含：商品(SKU)跨账号交叉、计划明细、<b>操作日志复盘</b>（每条调整对应前后 7 天效果）、搜索词诊断、行动清单。
  </p>
  <div class="grid g2">
    <div class="note" style="margin-top:0">示例：选 <code>{_e((_yesterday()-dt.timedelta(days=2)).isoformat())}</code> ~ <code>{_e(_yesterday().isoformat())}</code>
      就是「近 3 天」聚合报告，对比前 3 天与前 6 天。</div>
    <div class="warn" style="margin-top:0">区间越长，越早的日期受归因延迟影响越小；<b>看绝对效率用 7~14 天，看即时反应用 1~3 天</b>。</div>
  </div>
</div>

<div class="foot">
  接口来源：京准通（概览/智能投放/关键词/搜索词/操作日志）+ 商智（商品明细/流量概况）<br>
  数据目录 <code>{_e(settings.DATA_DIR)}</code> ｜ 登录态 <code>{_e(settings.AUTH_DIR)}</code>
</div>
</div>

<div class="modal" id="taskModal" onclick="if(event.target===this)closeTasks()">
  <div class="modal-card">
    <div class="modal-head">
      <h2>任务中心</h2>
      <span class="hint" id="taskMeta" style="margin:0"></span>
      <button class="btn sec mini" onclick="loadTasks()">刷新</button>
      <button class="btn sec mini" onclick="clearTasks()">清理历史</button>
      <button class="btn sec mini" onclick="closeTasks()">关闭</button>
    </div>
    <div class="modal-body">
      <h2 style="font-size:15px;margin:0 0 8px">运行中</h2>
      <div id="taskRunning"></div>
      <h2 style="font-size:15px;margin:22px 0 8px">历史任务</h2>
      <div style="overflow:auto"><table id="taskTable">
        <thead><tr><th>状态</th><th>触发</th><th>区间</th><th>账号</th>
          <th class="n">耗时</th><th>开始时间</th><th>操作</th></tr></thead>
        <tbody id="taskRows"><tr><td colspan="7" class="hint">加载中…</td></tr></tbody>
      </table></div>
    </div>
  </div>
</div>
<script>
function escHtml(s){{
  return String(s==null?'':s).replace(/[&<>"']/g,function(c){{
    return ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}})[c];
  }});
}}
function srcLabel(src){{
  return ({{keepalive:'自动保活', check:'手动检查', login:'刚登录'}})[src] || '';
}}
function fmtAgo(ts){{
  if(!ts) return '—';
  var s=Math.max(0, Math.floor(Date.now()/1000 - ts));
  if(s<60) return s+' 秒前';
  if(s<3600) return Math.floor(s/60)+' 分钟前';
  if(s<86400) return Math.floor(s/3600)+' 小时前';
  return Math.floor(s/86400)+' 天前';
}}
function accShortTag(a){{
  var ps = Array.isArray(a.purposes) && a.purposes.length ? a.purposes : [a.loginType || 'jzt'];
  var m = {{jzt:'京准通', pop:'POP', union:'联盟'}};
  var tags = ps.filter(function(p){{ return p !== 'jzt'; }}).map(function(p){{ return m[p] || p; }});
  if(!tags.length && a.showInReports === false) return '隐藏';
  return tags.join('·');
}}
function renderLogin(j){{
  var val=document.getElementById('loginVal'), chips=document.getElementById('loginChips');
  if(!val) return;
  var allAccs=j.accounts||[];
  var shown=allAccs.filter(function(a){{ return a.showInReports !== false; }});
  var extra=allAccs.filter(function(a){{ return a.showInReports === false; }});
  var okN=0, badN=0, chkN=0, unkN=0;
  allAccs.forEach(function(a){{
    if(a.state==='logged_in') okN++;
    else if(a.state==='logged_out'||a.state==='error') badN++;
    else if(a.state==='checking') chkN++;
    else unkN++;
  }});
  var total=allAccs.length;
  var head='';
  if(j.checkState==='checking' || chkN>0){{
    head='<span class="badge b-warn">检查中</span><span class="lg-ratio">'+okN+'/'+total+'</span>';
  }} else if(!total){{
    head='<span class="badge b-idle">无账号</span>';
  }} else if(badN>0){{
    head='<span class="badge b-bad">'+badN+' 个掉线</span><span class="lg-ratio">'+okN+'/'+total+' 在线</span>';
  }} else if(okN===total){{
    head='<span class="badge b-ok">全部在线</span><span class="lg-ratio">'+okN+'/'+total+'</span>';
  }} else if(okN>0){{
    head='<span class="badge b-ok">在线</span><span class="lg-ratio">'+okN+'/'+total+'（'+unkN+' 待确认）</span>';
  }} else {{
    head='<span class="badge b-idle">待首次保活</span><span class="lg-ratio">0/'+total+'</span>';
  }}
  val.innerHTML=head;

  if(chips){{
    function chipHtml(a, showTag){{
      var cls=a.state==='logged_in'?'ok':((a.state==='logged_out'||a.state==='error')?'bad':(a.state==='checking'?'warn':''));
      var tipParts=[a.label||a.key];
      if(a.message) tipParts.push(a.message);
      else tipParts.push(a.state==='logged_in'?'已登录':'尚未确认');
      if(a.source && srcLabel(a.source)) tipParts.push(srcLabel(a.source));
      if(a.at) tipParts.push(fmtAgo(a.at));
      var tag = showTag ? accShortTag(a) : '';
      var tagHtml = tag ? '<em class="lg-tag">'+escHtml(tag)+'</em>' : '';
      return '<a class="lg-chip '+cls+'" href="/login?account='+encodeURIComponent(a.key)+'" title="'+escHtml(tipParts.join(' · '))+'"><i></i>'+escHtml(a.label||a.key)+tagHtml+'</a>';
    }}
    var parts = shown.map(function(a){{ return chipHtml(a, false); }});
    if(shown.length && extra.length) parts.push('<span class="lg-sep" aria-hidden="true"></span>');
    extra.forEach(function(a){{ parts.push(chipHtml(a, true)); }});
    chips.innerHTML=parts.join('');
  }}
  if(j.keepalive) renderKeep(j.keepalive);
}}
function loadLogin(){{
  fetch('/api/login/accounts').then(r=>r.json()).then(function(j){{
    renderLogin(j);
    if(j.checkState==='checking') setTimeout(loadLogin, 2500);
  }}).catch(function(e){{}});
}}
function checkLogin(){{
  var el=document.getElementById('keepHint');
  if(el) el.textContent='正在检查全部登录态（约 10~30 秒）…';
  fetch('/api/login/check', {{method:'POST'}}).then(r=>r.json()).then(function(j){{
    if(!j.ok && el) el.textContent = j.error||'检查未能开始';
    setTimeout(loadLogin, 1500);
  }}).catch(function(e){{ if(el) el.textContent='请求失败 '+e; }});
}}
function renderKeep(j){{
  var el=document.getElementById('keepHint');
  if(!el) return;
  if(!j.enabled){{ el.textContent='自动保活已关闭（JD_KEEPALIVE=0）'; return; }}
  var mins=Math.round((j.intervalSec||0)/60);
  var popMins=Math.round((j.popIntervalSec||0)/60);
  var st={{running:'自动保活', stopped:'保活已停', error:'保活异常'}}[j.state]||'保活';
  var freq='每'+mins+'分'+(popMins>mins?('/POP '+Math.round(popMins/60)+'小时'):'');
  var ago=j.lastAt ? ('上次 '+fmtAgo(j.lastAt)) : '等待首次保活';
  el.textContent=st+' · '+ago+'（'+freq+'）';
}}
function loadKeep(){{
  fetch('/api/login/keepalive').then(r=>r.json()).then(renderKeep).catch(function(e){{}});
}}
function keepNow(){{
  var el=document.getElementById('keepHint');
  if(el) el.textContent='正在发包续期并确认在线状态…';
  fetch('/api/login/keepalive/now', {{method:'POST'}}).then(r=>r.json()).then(function(j){{
    renderKeep(j); loadLogin();
  }}).catch(function(e){{ if(el) el.textContent='续期失败 '+e; }});
}}
loadLogin();
setInterval(function(){{ if(!document.hidden) loadLogin(); }}, 30000);
function doRun(force, s, e){{
  var qs = new URLSearchParams();
  qs.set('start', s || document.getElementById('runStart').value);
  qs.set('end', e || document.getElementById('runEnd').value);
  if(force === true || document.getElementById('runForce').checked) qs.set('force','1');
  var msg = document.getElementById('runMsg');
  msg.textContent = '已提交，正在后台抓取…';
  fetch('/api/run?'+qs.toString(), {{method:'POST'}}).then(r=>r.json()).then(function(j){{
    msg.textContent = j.ok ? '已开始抓取：'+j.start+' ~ '+j.end : ('失败：'+(j.error||''));
    if(j.ok) setTimeout(poll, 2000);
  }}).catch(function(e){{ msg.textContent='请求失败 '+e; }});
}}
function quickRun(n){{
  var e=new Date('{_e(_yesterday().isoformat())}');
  var s=new Date(e.getTime()-(n-1)*86400000);
  document.getElementById('runStart').value=s.toISOString().slice(0,10);
  document.getElementById('runEnd').value=e.toISOString().slice(0,10);
  doRun(false, s.toISOString().slice(0,10), e.toISOString().slice(0,10));
}}
function doCancel(){{
  var msg = document.getElementById('runMsg');
  msg.textContent = '正在取消…';
  fetch('/api/run/cancel', {{method:'POST'}}).then(r=>r.json()).then(function(j){{
    if(!j.ok){{ msg.textContent = '取消失败：'+(j.error||''); return; }}
    if(j.cancelRequested){{
      msg.textContent = '已请求取消，任务将在当前这一天结束后停止'
        + (j.lockReleased ? '（并已解锁卡死的锁）' : '');
    }} else if(j.lockReleased){{
      msg.textContent = '已解锁卡死的抓取锁，现在可以重新抓取';
    }} else {{
      msg.textContent = '当前没有抓取任务';
    }}
    poll();
  }}).catch(function(e){{ msg.textContent='请求失败 '+e; }});
}}
function poll(){{
  fetch('/api/run/status').then(r=>r.json()).then(function(j){{
    var msg=document.getElementById('runMsg');
    if(j.active){{
      msg.textContent = '抓取中：'+(j.progress||'')
        + (j.cancelRequested ? '（正在取消…）' : '');
      setTimeout(poll, 3000);
      return;
    }}
    if(j.error){{ msg.textContent='失败：'+j.error; return; }}
    if(j.lock && j.lock.stale){{
      msg.textContent='抓取锁卡死（无存活任务），点「取消 / 解锁」即可恢复';
      return;
    }}
    msg.textContent = '已完成 '+(j.finishedAt||'')+(j.cancelled ? '（已取消）' : '');
  }}).catch(function(e){{
    var msg=document.getElementById('runMsg'); msg.textContent='状态查询失败 '+e;
  }});
}}
(function(){{ fetch('/api/run/status').then(r=>r.json()).then(function(j){{
  if(j.active || (j.lock && (j.lock.stale || j.lock.locked))) poll();
}}); }})();

/* ------------------------------------------------ 任务中心 */
var TASK_TIMER = null, TASK_OPEN = [];
var T_STATUS = {{running:['运行中','b-warn'], done:['成功','b-ok'],
                 failed:['失败','b-bad'], cancelled:['已取消','b-idle']}};
var T_TRIGGER = {{manual:'手动', schedule:'定时', rerun:'重跑', cli:'命令行'}};

function esc(s){{ return (s===null||s===undefined) ? '' : String(s)
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }}

function fmtDur(sec){{
  if(sec===null||sec===undefined) return '—';
  var s=Math.max(0,Math.round(sec));
  if(s<60) return s+' 秒';
  var m=Math.floor(s/60);
  if(m<60) return m+' 分 '+(s%60)+' 秒';
  return Math.floor(m/60)+' 时 '+(m%60)+' 分';
}}

function durOf(t){{
  // 耗时一律用服务端算好的秒数：前端拿 startedAt 自己相减会受时区影响
  if(t.elapsedSec===null || t.elapsedSec===undefined) return '—';
  return fmtDur(t.elapsedSec) + (t.status==='running' ? '（进行中）' : '');
}}

function openTasks(){{
  document.getElementById('taskModal').classList.add('open');
  TASK_OPEN = [];
  loadTasks();
  if(TASK_TIMER) clearInterval(TASK_TIMER);
  TASK_TIMER = setInterval(loadTasks, 4000);
}}
function closeTasks(){{
  document.getElementById('taskModal').classList.remove('open');
  if(TASK_TIMER){{ clearInterval(TASK_TIMER); TASK_TIMER=null; }}
}}

function loadTasks(){{
  fetch('/api/tasks').then(r=>r.json()).then(function(j){{
    if(!j.ok) return;
    renderTasks(j);
  }}).catch(function(e){{
    document.getElementById('taskMeta').textContent = '加载失败 '+e;
  }});
}}

function renderTasks(j){{
  document.getElementById('taskMeta').textContent = '共 '+j.count+' 条历史';
  var box = document.getElementById('taskRunning');
  var cur = j.running;
  if(cur){{
    var cancelling = j.cancelRequested ? ' <span class="badge b-warn">正在取消…</span>' : '';
    box.innerHTML =
      '<div class="card" style="margin:0;border-color:var(--amber);background:var(--amberbg)">'
      + '<div class="val" style="font-size:15px"><span class="badge b-warn">运行中</span>'
      + cancelling + ' <b>'+esc(cur.name)+'</b></div>'
      + '<div class="tm"><span>区间 <b>'+esc(cur.start)+' ~ '+esc(cur.end)+'</b></span>'
      + '<span>账号 <b>'+esc((cur.accounts||[]).join(', '))+'</b></span>'
      + '<span>触发 <b>'+esc(T_TRIGGER[cur.trigger]||cur.trigger||'')+'</b></span>'
      + '<span>'+(cur.force?'强制覆盖':'只补缺失')+'</span>'
      + '<span>已运行 <b>'+durOf(cur)+'</b></span>'
      + '<span>开始 <b>'+esc(cur.startedAt)+'</b></span></div>'
      + '<div class="tm"><span>'+esc(cur.progress||'')+'</span></div>'
      + '<button class="btn danger mini" onclick="taskCancel(\\'' + cur.id + '\\')">取消该任务</button>'
      + ' <button class="btn sec mini" onclick="doCancel()">强制解锁（锁卡死时用）</button>'
      + '<pre class="tasklog">'+esc((cur.log||[]).join('\\n') || '（暂无日志）')+'</pre>'
      + '</div>';
  }} else {{
    var lock = j.lock || {{}};
    box.innerHTML = lock.stale
      ? '<div class="warn">没有运行中的任务，但抓取锁被占用（无存活线程）。'
        + '点下方按钮解锁后即可重新抓取。<div style="margin-top:8px">'
        + '<button class="btn danger mini" onclick="doCancel()">解锁</button></div></div>'
      : '<div class="hint">当前没有运行中的任务。</div>';
  }}

  var rows = j.items || [];
  if(!rows.length){{
    document.getElementById('taskRows').innerHTML =
      '<tr><td colspan="7" class="hint">暂无历史任务</td></tr>';
    return;
  }}
  var html = '';
  for(var i=0;i<rows.length;i++){{
    var t = rows[i];
    var st = T_STATUS[t.status] || [t.status,'b-idle'];
    var open = TASK_OPEN.indexOf(t.id) >= 0;
    html += '<tr class="trow'+(open?' open':'')+'" onclick="toggleDetail(\\'' + t.id + '\\')">'
      + '<td><span class="badge '+st[1]+'">'+esc(st[0])+'</span></td>'
      + '<td>'+esc(T_TRIGGER[t.trigger]||t.trigger||'')+'</td>'
      + '<td>'+esc(t.start)+' ~ '+esc(t.end)+'<div class="hint" style="margin:0">'
      + esc(t.days)+' 天</div></td>'
      + '<td>'+esc((t.accounts||[]).join(', '))+'</td>'
      + '<td class="n">'+durOf(t)+'</td>'
      + '<td>'+esc(t.startedAt)+'</td>'
      + '<td onclick="event.stopPropagation()">'
      + '<button class="btn sec mini" onclick="toggleDetail(\\'' + t.id + '\\')">'
      + (open?'收起':'详情')+'</button> '
      + '<button class="btn sec mini" onclick="taskRerun(\\'' + t.id + '\\')">重跑</button></td></tr>';
    if(open) html += '<tr class="det"><td colspan="7" id="det-'+t.id+'">加载详情…</td></tr>';
  }}
  document.getElementById('taskRows').innerHTML = html;
  for(var k=0;k<TASK_OPEN.length;k++) loadDetail(TASK_OPEN[k]);
}}

function toggleDetail(id){{
  var i = TASK_OPEN.indexOf(id);
  if(i>=0) TASK_OPEN.splice(i,1); else TASK_OPEN.push(id);
  loadTasks();
}}

function loadDetail(id){{
  fetch('/api/tasks/'+encodeURIComponent(id)).then(r=>r.json()).then(function(j){{
    var td = document.getElementById('det-'+id);
    if(!td) return;
    if(!j.ok){{ td.textContent = j.error || '任务不存在'; return; }}
    var t = j.task;
    var errs = [];
    var accs = t.summary && t.summary.accounts || {{}};
    for(var k in accs){{ (accs[k].errors||[]).forEach(function(e){{ errs.push(k+': '+e); }}); }}
    var head = '<div class="tm"><span>任务 ID <b>'+esc(t.id)+'</b></span>'
      + '<span>完成 <b>'+esc(t.finishedAt||'—')+'</b></span>'
      + '<span>耗时 <b>'+durOf(t)+'</b></span>'
      + '<span>日志 <b>'+(t.logCount||0)+'</b> 行</span></div>';
    if(t.error) head += '<div class="warn" style="margin:6px 0">失败原因：'+esc(t.error)+'</div>';
    if(errs.length) head += '<div class="warn" style="margin:6px 0">抓取错误 '
      + errs.length+' 条：<br>'+esc(errs.slice(0,10).join('\\n'))+'</div>';
    head += '<pre class="tasklog">'+esc((t.log||[]).join('\\n')||'（无日志）')+'</pre>';
    td.innerHTML = head;
  }});
}}

function taskCancel(id){{
  if(!confirm('确认取消该抓取任务？')) return;
  fetch('/api/tasks/'+encodeURIComponent(id)+'/cancel', {{method:'POST'}})
    .then(r=>r.json()).then(function(j){{
      alert(j.ok ? (j.message||'已请求取消') : ('取消失败：'+(j.error||'')));
      loadTasks();
    }}).catch(function(e){{ alert('请求失败 '+e); }});
}}

function taskRerun(id){{
  if(!confirm('按原参数重新发起一次抓取？')) return;
  fetch('/api/tasks/'+encodeURIComponent(id)+'/rerun', {{method:'POST'}})
    .then(r=>r.json()).then(function(j){{
      if(j.ok){{ alert('已重新发起：'+j.start+' ~ '+j.end); loadTasks(); }}
      else alert('重跑失败：'+(j.error||''));
    }}).catch(function(e){{ alert('请求失败 '+e); }});
}}

function clearTasks(){{
  if(!confirm('清空已结束的历史任务？（正在运行的任务会保留）')) return;
  fetch('/api/tasks/clear', {{method:'POST'}}).then(r=>r.json()).then(function(j){{
    TASK_OPEN = [];
    loadTasks();
  }});
}}
</script>
</body></html>""")


# ================================================================ 报表
@app.get("/report", response_class=HTMLResponse)
def report(request: Request):
    q = request.query_params
    start, end = ui_range(q.get("start"), q.get("end"), q.get("days"), 7)
    accounts = account_list(q.getlist("accounts"))
    keys = [a["key"] for a in accounts]
    _ensure_industry(keys, start, end)
    t0 = time.time()
    try:
        data = analyze2.build(start=start, end=end, accounts=accounts)
    except FileNotFoundError as exc:
        return HTMLResponse(
            f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>缺少数据</title>
<style>{DASH_CSS}</style></head><body><div class="wrap" style="padding-top:40px">
<div class="card"><h2>该区间没有数据</h2>
<div class="warn">{_e(exc)}</div>
<p class="hint">区间 {_e(start)} ~ {_e(end)} 内没有任何一天的京准通数据。</p>
<p><a class="btn" href="/">← 回到控制台</a>
<a class="btn sec" href="/report?start={_e(start)}&end={_e(end)}&days=">重试</a></p></div></div></body></html>""",
            status_code=200)
    ui = _range_bar(start, end, keys, "/report",
                    extra='<a href="/">← 控制台</a>'
                          '<a href="/vs?preset=switch">史上最强vs现代最强 →</a>'
                          '<a href="/ai?start=%s&end=%s&accounts=%s">AI 分析台（可追问）→</a>'
                          '<a href="/api/analysis?start=%s&end=%s&accounts=%s" target="_blank">看 JSON</a>'
                          % (_e(start), _e(end), _e(",".join(keys)),
                             _e(start), _e(end), _e(",".join(keys))))
    title = f"广告运营分析 {start} ~ {end}（{(dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days + 1}天）"
    cached = analyze_ai.load_latest()
    ai = cached if analyze_ai.matches(cached, start, end, keys) else None
    t1 = time.time()
    html_out = report2.render(data, ui=ui, title=title, ai=ai)
    print(f"[report] {start}~{end} 账号={','.join(keys)} build {t1 - t0:.2f}s "
          f"render {time.time() - t1:.2f}s 成本={(settings.COSTS_SOURCE or {}).get('kind')}",
          flush=True)
    return HTMLResponse(html_out)


# ================================================================ 史上最强 vs 现代最强
@app.get("/vs", response_class=HTMLResponse)
def vs_page(request: Request):
    """任意两区间对比：A=史上最强、B=现代最强，统一用商智成交额看费比。"""
    q = request.query_params
    preset = (q.get("preset") or "").strip()
    yday = _today() - dt.timedelta(days=1)
    if preset == "switch":
        a_start, a_end = "2026-11-06", "2026-11-17"
        b_start, b_end = "2026-11-19", "2026-11-22"
    elif preset == "week":
        b_end_d = yday
        b_start_d = b_end_d - dt.timedelta(days=6)
        a_end_d = b_start_d - dt.timedelta(days=1)
        a_start_d = a_end_d - dt.timedelta(days=6)
        a_start, a_end = a_start_d.isoformat(), a_end_d.isoformat()
        b_start, b_end = b_start_d.isoformat(), b_end_d.isoformat()
    else:
        a_start = q.get("a_start") or vs.DEFAULT_A[0]
        a_end = q.get("a_end") or vs.DEFAULT_A[1]
        b_start = q.get("b_start") or vs.DEFAULT_B[0]
        b_end = q.get("b_end") or vs.DEFAULT_B[1]
    a_start, a_end = ds.norm_day(a_start), ds.norm_day(a_end)
    b_start, b_end = ds.norm_day(b_start), ds.norm_day(b_end)
    if a_start > a_end:
        a_start, a_end = a_end, a_start
    if b_start > b_end:
        b_start, b_end = b_end, b_start
    keys = q.getlist("accounts")
    if keys:
        accounts = account_list(keys)
    else:
        # 默认只看做过切换的两个账号；其他账号可在页面上勾选
        accounts = [a for a in settings.ad_accounts() if a.get("key") in ("main", "b")] or settings.ad_accounts()
    try:
        data = vs.build(a_start, a_end, b_start, b_end, accounts)
    except FileNotFoundError as exc:
        return HTMLResponse(vs.error_page(str(exc)), status_code=200)
    return HTMLResponse(vs.render(data, accounts_all=settings.ad_accounts(), preset=preset))


# ================================================================ 成交额与花费（入仓品）
@app.get("/gmv-spend", response_class=HTMLResponse)
def gmv_spend_page(request: Request):
    """入仓品 · 常温/冷冻 · 两区间对比（成交额、广告花费、费比、净利）。"""
    q = request.query_params
    preset = (q.get("preset") or "").strip()
    yday = _today() - dt.timedelta(days=1)
    if preset == "week":
        b_end_d = yday
        b_start_d = b_end_d - dt.timedelta(days=6)
        a_end_d = b_start_d - dt.timedelta(days=1)
        a_start_d = a_end_d - dt.timedelta(days=6)
        a_start, a_end = a_start_d.isoformat(), a_end_d.isoformat()
        b_start, b_end = b_start_d.isoformat(), b_end_d.isoformat()
    elif preset in gmv_spend.PRESETS:
        a_start, a_end, b_start, b_end = gmv_spend.PRESETS[preset]
    else:
        default = gmv_spend.PRESETS[gmv_spend.DEFAULT_PRESET]
        a_start = q.get("a_start") or default[0]
        a_end = q.get("a_end") or default[1]
        b_start = q.get("b_start") or default[2]
        b_end = q.get("b_end") or default[3]
    a_start, a_end = ds.norm_day(a_start), ds.norm_day(a_end)
    b_start, b_end = ds.norm_day(b_start), ds.norm_day(b_end)
    if a_start > a_end:
        a_start, a_end = a_end, a_start
    if b_start > b_end:
        b_start, b_end = b_end, b_start
    keys = q.getlist("accounts")
    if keys:
        accounts = account_list(keys)
    else:
        accounts = ([a for a in settings.ad_accounts() if a.get("key") in ("main", "b")]
                    or settings.ad_accounts())
    try:
        data = gmv_spend.build(a_start, a_end, b_start, b_end, accounts)
    except Exception as exc:  # noqa: BLE001
        return HTMLResponse(gmv_spend.error_page(str(exc)), status_code=200)
    return HTMLResponse(gmv_spend.render(data, accounts_all=settings.ad_accounts(), preset=preset))


@app.post("/api/vs/insight")
def vs_insight(payload: dict | None = None):
    """用现有 LLM 接口解读当前 A/B 对比（同步调用，页面按钮触发）。"""
    p = payload or {}
    a_start = ds.norm_day(p.get("a_start") or vs.DEFAULT_A[0])
    a_end = ds.norm_day(p.get("a_end") or vs.DEFAULT_A[1])
    b_start = ds.norm_day(p.get("b_start") or vs.DEFAULT_B[0])
    b_end = ds.norm_day(p.get("b_end") or vs.DEFAULT_B[1])
    if a_start > a_end:
        a_start, a_end = a_end, a_start
    if b_start > b_end:
        b_start, b_end = b_end, b_start
    keys = p.get("accounts") or ["main", "b"]
    accounts = [settings.get_account(k) for k in keys if settings.get_account(k)]
    if not accounts:
        return JSONResponse({"ok": False, "error": "没有可用账号"}, status_code=400)
    try:
        data = vs.build(a_start, a_end, b_start, b_end, accounts)
        text = llm.chat([
            {"role": "system",
             "content": "你是京东广告投放分析师。只输出中文结论，条目化，不要客套，不要编造数据。"},
            {"role": "user", "content": vs.insight_prompt(data)},
        ], max_tokens=900, timeout=90)
        return {"ok": True, "text": text}
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                            status_code=500)


# ================================================================ AI 分析台
@app.get("/ai", response_class=HTMLResponse)
def ai_console(request: Request):
    """独立 AI 分析台：左侧每日详细 AI 报告，右侧可追问的对话框。"""
    q = request.query_params
    start, end = ui_range(q.get("start"), q.get("end"), q.get("days"), 7)
    accounts = account_list(q.getlist("accounts"))
    keys = [a["key"] for a in accounts]
    _ensure_industry(keys, start, end)
    try:
        data = analyze2.build(start=start, end=end, accounts=accounts)
    except FileNotFoundError as exc:
        return HTMLResponse(
            f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>缺少数据</title>
<style>{DASH_CSS}</style></head><body><div class="wrap" style="padding-top:40px">
<div class="card"><h2>该区间没有数据</h2>
<div class="warn">{_e(exc)}</div>
<p class="hint">区间 {_e(start)} ~ {_e(end)} 内没有任何一天的京准通数据。</p>
<p><a class="btn" href="/">← 回到控制台</a></p></div></div></body></html>""",
            status_code=200)
    ui = _range_bar(start, end, keys, "/ai")
    title = f"AI 运营分析台 {start} ~ {end}"
    cached = analyze_ai.load_latest()
    ai = cached if analyze_ai.matches(cached, start, end, keys) else None
    review = plan_review.build(data)
    tips = analyze_ai.tips_for_range(analyze_ai.load_tips(), start, end)
    return HTMLResponse(ai_page.render(ai, data, ui=ui, title=title, review=review, tips=tips))


# ================================================================ 花费一览
# 两个独立页面（不混在一张表里）：
#   /paycomm        CPS 花费（数据看板 → 商品数据的付款佣金）
#   /paycomm/spend  京准通花费（智能投放 + 全站智能推广，按 SKU）
# 抓取/限速/导出的实现在 jd_roi/paycomm.py，这里只做页面与接口。
PAYCOMM_KINDS = {
    "cps": {
        "nav": "/paycomm",
        "api": "/api/paycomm",
        "title": "CPS 花费",
        "eyebrow": "花费一览 · CPS",
        "metaline": ["京准通「数据看板 → 商品数据」的付款佣金口径",
                     "联盟订单明细按完成日汇总（含团长活动、官方活动）",
                     "请求已限速（每个 SKU 间隔 0.8~1.6 秒）"],
        "switch": ("/paycomm/spend", "看京准通花费 →"),
        "webKeys": ["payCommAmount", "fiOrderCnt", "orderUserCnt", "roi",
                    "payCommRate", "preCommAmount", "clicks", "uv",
                    "orderCnt", "orderGmv"],
        "kpis": [
            {"label": "SKU 数", "key": None, "type": "int"},
            {"label": "付款佣金合计", "key": "payCommAmount", "type": "money",
             "sub": "与页面「商品数据」同口径"},
            {"label": "预估佣金合计", "key": "preCommAmount", "type": "money"},
            {"label": "下单订单金额", "key": "orderGmv", "type": "money"},
        ],
        "sort": "payCommAmount",
        "ratioKeys": ["payCommRate", "orderCvr", "roi"],
        "showUnattr": False,
    },
    "spend": {
        "nav": "/paycomm/spend",
        "api": "/api/paycomm/spend",
        "title": "京准通花费",
        "eyebrow": "花费一览 · 京准通",
        "metaline": ["快车：智能投放 / 关键词 / 全站智能推广（含已删计划）",
                     "全站营销：单品推广按 sxuId",
                     "对不上商品的花费单列「未归因」，不摊到商品",
                     "约 30 秒完成，结果写本地缓存"],
        "grid": "g6",
        "switch": ("/paycomm", "看 CPS 花费 →"),
        "webKeys": ["jztCost", "jztJstCost", "jztKwCost", "jztShopCost", "jztSwaCost"],
        "kpis": [
            {"label": "SKU 数", "key": None, "type": "int"},
            {"label": "京准通花费合计", "key": "jztCost", "type": "money", "subKind": "spend"},
            {"label": "智能投放", "key": "jztJstCost", "type": "money"},
            {"label": "关键词计划", "key": "jztKwCost", "type": "money"},
            {"label": "全站智能推广", "key": "jztShopCost", "type": "money"},
            {"label": "全站营销", "key": "jztSwaCost", "type": "money"},
        ],
        "sort": "jztCost",
        "ratioKeys": [],
        "showUnattr": True,
    },
}

PAYCOMM_NOTES = {
    "cps": """
<p><b>付款佣金金额</b> = 已结算/付款口径的佣金（接口 <code>payCommAmount</code>），与「数据看板 → 商品数据」页面一致；
<b>预估佣金</b>是下单时预估、后续可能因退款变化。</p>
<p>这里是<b>全部 CPS 渠道</b>的已完成订单（团长活动 + 官方活动 + 其他联盟推广），按<b>订单完成日</b>记账；
「团长活动」页那儿的「预估费用」只算指定团长活动、按下单日预估，<b>两者不能互相替代</b>。</p>
<p><b>付款佣金 / 完成订单量</b>来自联盟订单明细（完成日口径，一次抓一天，和「数据看板」付款佣金一致）；
<b>点击 / 引入UV / 下单订单量 / 下单金额 / 预估佣金 / 比率</b>只能按 SKU 从「数据看板 → 商品数据」取，
首次查一个区间会自动补齐这些列（每个 SKU 间隔 0.8~1.6 秒，100 个 SKU 约 2~5 分钟），
补齐后整段落缓存，之后同一区间再查直接秒开。补齐前这些列显示「—」，不会用 0 冒充。</p>
<p>区间内没有任何 CPS 成交的商品不会出现在列表里。抓取按 SKU 串行（每个 SKU 间隔 0.8~1.6 秒），
100 个 SKU 约 2~3 分钟，全程占用浏览器登录态，期间不要同时扫码登录。</p>""",
    "spend": """
<p><b>智能投放</b>：智能投放「商品报表」按 SKU 的花费（<code>/reweb/jst/account/sku/list</code>），含已下线计划。</p>
<p><b>关键词计划</b>：先取快车推广管理的创意接口（<code>/dspad/msa/promolist/item/keyword/ad</code>），
它直接返回每条创意推的 <code>skuId</code>（要进「计划 → 单元 → 创意」才看得到，这里一次拿全）；
拿不到时退回报表中心创意报表（<code>/reweb/msa/base/ad/list</code>）的落地页 SKU，
那个报表<b>包含已删除的计划</b>（例如 8 月有一个已删关键词计划 6,012 元仍在花费）。</p>
<p><b>全站智能推广</b>：以报表中心计划报表（<code>/reweb/msa/base/campaign/list</code>）的计划级金额为准，
<b>含已删除计划</b>。计划按 SPU 投放、SPU 下的 SKU 可拉黑，所以再查推广管理
（<code>/dspad/smartmax/forbidden/list</code>）拿「生效 SKU」（SPU 全部 SKU − 黑名单），花费在生效 SKU 间<b>平分</b>。
拿不到名单的退回整笔记 spuId；已删计划拿不到 spuId 时按同名计划回找。</p>
<p><b>全站营销</b>：报表（<code>/reweb/swa/account/campaign/list</code>）的单品推广只给到 SPU，
真正投放的是该 SPU 下没被拉黑的 SKU——再查推广管理（<code>/swa/ad/list</code> +
<code>/swa/forbidden/list</code>）拿 <code>deliverySkuIds</code>，一个计划投几个 SKU 就<b>平分</b>（尾差给最后一个）。
全店/新品推广没有 SKU，进「未归因」。</p>
<p>快车三路 + 全站营销 = 「京准通花费合计」，应等于京准通首页的「效果广告花费」
（快车 + 全站营销 + 站外广告）。商品名优先用数据看板的商品名；该区间没有 CPS 成交时，
用广告计划名里的商品名兜底显示。定位不到 SKU 的花费一律单列在下方「未归因」表格里，<b>绝不按比例摊到商品上</b>。</p>""",

}

PAYCOMM_CSS = """
.wrap{max-width:1560px}
.pcbar{height:8px;background:var(--hair);border-radius:9999px;overflow:hidden;margin-top:14px}
.pcbar i{display:block;height:100%;width:0;background:var(--primary);transition:width .35s ease}
#pcTable,#pfTable{border-collapse:separate;border-spacing:0}
#pcTable th,#pfTable th{cursor:pointer;user-select:none;white-space:nowrap;padding:8px 9px;font-size:12.5px}
#pcTable td,#pfTable td{padding:8px 9px;font-size:12.5px;white-space:nowrap;font-variant-numeric:tabular-nums}
.tblwrap.long{max-height:72vh;overflow:auto}
.tblwrap.long thead th{position:sticky;top:0;background:var(--canvas);z-index:2}
#pcTable .st1,#pfTable .st1{position:sticky;left:0;z-index:3;background:var(--canvas);
  min-width:116px;width:116px;max-width:116px;box-sizing:border-box}
#pcTable .st2,#pfTable .st2{position:sticky;left:116px;z-index:3;background:var(--canvas);
  min-width:200px;max-width:240px;box-sizing:border-box;
  border-right:1px solid var(--hair);box-shadow:4px 0 8px -4px rgba(0,0,0,.09)}
#pcTable .st1.st-end,#pfTable .st1.st-end{min-width:140px;width:auto;max-width:220px;
  border-right:1px solid var(--hair);box-shadow:4px 0 8px -4px rgba(0,0,0,.09)}
#pcTable thead th.st1,#pcTable thead th.st2,
#pfTable thead th.st1,#pfTable thead th.st2{z-index:5;background:var(--canvas)}
#pcTable tfoot td,#pfTable tfoot td{position:sticky;bottom:0;z-index:4;background:var(--soft);font-weight:700;
  color:var(--ink);border-top:2px solid var(--hair)}
#pcTable tfoot td.st1,#pcTable tfoot td.st2,
#pfTable tfoot td.st1,#pfTable tfoot td.st2{z-index:6;background:var(--soft)}
#pcTable tfoot tr.filtered td,#pcTable tfoot tr.filtered td.st1,#pcTable tfoot tr.filtered td.st2,
#pfTable tfoot tr.filtered td,#pfTable tfoot tr.filtered td.st1,#pfTable tfoot tr.filtered td.st2{background:#f7f1e6}
#pcTable tbody tr:hover td,#pfTable tbody tr:hover td{background:#fbf8f3}
td.nm{max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
td.hot{font-weight:700;color:var(--ink)}
.toolbar .fld{display:inline-flex;align-items:center;gap:6px;margin:0 10px 8px 0}
.pf-scope{display:inline-flex;align-items:center;gap:8px;margin:0 12px 8px 0;font-size:13px;color:var(--muted)}
.pf-scope .seg{display:inline-flex;gap:2px;padding:3px;background:var(--soft);border:1px solid var(--hair);border-radius:9999px}
.pf-scope .seg button{background:none;border:1px solid transparent;padding:5px 14px;border-radius:9999px;cursor:pointer;
  font-size:12.5px;color:var(--muted);font-family:inherit;transition:all .15s}
.pf-scope .seg button:hover{color:var(--ink)}
.pf-scope .seg button.active{background:var(--canvas);color:var(--ink);font-weight:600;border-color:var(--hair);
  box-shadow:0 1px 2px rgba(20,20,19,.06)}
.grid.g5{grid-template-columns:repeat(5,minmax(0,1fr))}
.grid.g6{grid-template-columns:repeat(6,minmax(0,1fr))}
@media(max-width:1100px){.grid.g5,.grid.g6{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:760px){.grid.g5,.grid.g6{grid-template-columns:repeat(2,minmax(0,1fr))}}
"""

# ---------------------------------------------------------------- 毛保诊断表
# 独立页 /maobao 与利润页弹窗共用：筛选条 + 可排序表头
MAOBAO_CSS = """
.mb-tools{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:14px 0 8px}
.mb-tabs{display:inline-flex;gap:4px;padding:4px;background:var(--soft);border:1px solid var(--hair);
  border-radius:9999px}
.mb-tabs button{background:none;border:1px solid transparent;padding:5px 14px;border-radius:9999px;
  cursor:pointer;font-size:12.5px;color:var(--muted);font-family:inherit}
.mb-tabs button:hover{color:var(--ink)}
.mb-tabs button.active{background:var(--canvas);color:var(--ink);font-weight:600;border-color:var(--hair)}
.mb-search{flex:1;min-width:220px;max-width:440px;padding:7px 11px;border-radius:8px;
  border:1px solid var(--hair);font-size:12.5px;background:var(--canvas);color:var(--ink)}
.mb-search:focus{outline:none;border-color:var(--primary);box-shadow:0 0 0 3px rgba(204,120,92,.15)}
.mb-count{font-size:12px;color:var(--muted)}
#mbTable th[data-k]{cursor:pointer;user-select:none;white-space:nowrap}
#mbTable th[data-k]:hover{color:var(--ink)}
#mbTable th .mb-arrow{display:inline-block;margin-left:4px;font-size:10px;color:var(--muted2)}
#mbTable th.asc .mb-arrow::after{content:"▲";color:var(--primary)}
#mbTable th.desc .mb-arrow::after{content:"▼";color:var(--primary)}
#mbTable tfoot td{font-weight:700;background:var(--soft);border-top:2px solid var(--hair)}
"""

MAOBAO_JS = r"""
window.MBWIRE = function(root){
  root = root || document;
  var table = root.querySelector('#mbTable');
  if(!table) return;
  var tbody = table.tBodies[0];
  if(!tbody) return;
  var all = Array.prototype.slice.call(tbody.rows).filter(function(r){
    return r.hasAttribute('data-kind');
  });
  if(!all.length) return;
  var state = {tab:'all', q:'', key:'', dir:-1};
  var tabs = root.querySelectorAll('.mb-tabs button');
  var search = root.querySelector('#mbSearch');
  var count = root.querySelector('#mbCount');
  var ths = table.querySelectorAll('th[data-k]');
  function hay(r){
    return ((r.getAttribute('data-sku')||'') + ' ' + (r.getAttribute('data-name')||'')).toLowerCase();
  }
  /* 多词筛选：「：」同时命中（且），「；」任一命中（或），空格仍表示同一词内同时包含 */
  function matchTokens(h, q){
    if(!q) return true;
    var andGroups = String(q).toLowerCase().split(/[：:]/);
    for(var g=0; g<andGroups.length; g++){
      var part = andGroups[g].trim();
      if(!part) continue;
      var ors = part.split(/[；;|]+/).map(function(x){ return x.trim(); }).filter(Boolean);
      if(!ors.length) continue;
      var anyHit = false;
      for(var o=0; o<ors.length; o++){
        var toks = ors[o].split(/\s+/).filter(Boolean);
        if(!toks.length) continue;
        var allHit = true;
        for(var t=0; t<toks.length; t++){
          if(h.indexOf(toks[t]) < 0){ allHit = false; break; }
        }
        if(allHit){ anyHit = true; break; }
      }
      if(!anyHit) return false;
    }
    return true;
  }
  function match(r){
    if(state.tab === 'bill'){
      if(r.getAttribute('data-bill') !== '1') return false;
    } else if(state.tab !== 'all'){
      if(r.getAttribute('data-kind') !== state.tab) return false;
    }
    var q = state.q.trim().toLowerCase();
    if(!q) return true;
    return matchTokens(hay(r), q);
  }
  function fmtN(v, dec){
    if(v === null || v === undefined || isNaN(v)) return '—';
    return Number(v).toLocaleString('zh-CN', {minimumFractionDigits:dec, maximumFractionDigits:dec});
  }
  function apply(){
    var n = 0;
    var sums = {qty:0, qtyEst:0, sale:0, revenue:0, cost:0, profit:0, shortfall:0};
    all.forEach(function(r){
      var ok = match(r);
      r.style.display = ok ? '' : 'none';
      if(ok){
        n++;
        Object.keys(sums).forEach(function(k){
          var td = r.querySelector('td[data-k="'+k+'"]');
          var v = td ? parseFloat(td.getAttribute('data-v')) : NaN;
          if(!isNaN(v)) sums[k] += v;
        });
      }
    });
    if(count) count.textContent = '显示 ' + n + ' / ' + all.length + ' 个 SKU';
    var tf = table.querySelector('tfoot');
    if(!tf){ tf = document.createElement('tfoot'); table.appendChild(tf); }
    if(!n){ tf.innerHTML = ''; return; }
    var factor = sums.sale > 0 ? sums.revenue / sums.sale : null;
    var unitCost = sums.qtyEst > 0 ? sums.cost / sums.qtyEst : null;
    var margin = sums.revenue > 0 ? sums.profit / sums.revenue : null;
    var lbl = (state.q.trim() || state.tab !== 'all') ? '筛选合计' : '合计';
    tf.innerHTML = '<tr>'
      + '<td class="l"><b>'+lbl+'</b></td>'
      + '<td class="l"></td>'
      + '<td class="l">匹配 '+n+' / '+all.length+' 个 SKU</td>'
      + '<td class="n"><b>'+fmtN(sums.qty, 0)+'</b></td>'
      + '<td class="n"><b>'+fmtN(sums.qtyEst, 0)+'</b></td>'
      + '<td class="n"><b>¥'+fmtN(sums.sale, 2)+'</b></td>'
      + '<td class="n"><b>'+fmtN(factor, 2)+'</b></td>'
      + '<td class="n"><b>¥'+fmtN(sums.revenue, 2)+'</b></td>'
      + '<td class="n"><b>¥'+fmtN(unitCost, 2)+'</b></td>'
      + '<td class="n"><b>¥'+fmtN(sums.cost, 2)+'</b></td>'
      + '<td class="n"><b>¥'+fmtN(sums.profit, 2)+'</b></td>'
      + '<td class="n"><b>'+(margin === null ? '—' : (margin * 100).toFixed(2) + '%')+'</b></td>'
      + '<td class="n"><b>'+fmtN(sums.shortfall, 2)+'</b></td>'
      + '</tr>';
  }
  function val(r, k){
    var td = r.querySelector('td[data-k="'+k+'"]');
    return td ? (td.getAttribute('data-v') || '') : '';
  }
  function sort(key){
    if(state.key === key){ state.dir = -state.dir; }
    else { state.key = key; state.dir = (key==='temp'||key==='skuId'||key==='itemName') ? 1 : -1; }
    var dir = state.dir;
    all.sort(function(a,b){
      var va = val(a,key), vb = val(b,key);
      if(va === '' && vb !== '') return 1;
      if(vb === '' && va !== '') return -1;
      if(va === '' && vb === '') return 0;
      var na = Number(va), nb = Number(vb);
      var c = (!isNaN(na) && !isNaN(nb)) ? (na - nb)
        : String(va).localeCompare(String(vb), 'zh-CN');
      return c * dir;
    });
    all.forEach(function(r){ tbody.appendChild(r); });
    ths.forEach(function(th){
      th.classList.remove('asc','desc');
      if(th.getAttribute('data-k') === key) th.classList.add(dir > 0 ? 'asc' : 'desc');
    });
    apply();
  }
  tabs.forEach(function(b){
    b.addEventListener('click', function(){
      state.tab = b.getAttribute('data-bill') === '1' ? 'bill'
        : (b.getAttribute('data-kind') || 'all');
      tabs.forEach(function(x){ x.classList.toggle('active', x === b); });
      apply();
    });
  });
  if(search){
    search.addEventListener('input', function(){ state.q = search.value || ''; apply(); });
  }
  ths.forEach(function(th){
    th.addEventListener('click', function(){ sort(th.getAttribute('data-k')); });
  });
  apply();
};
"""

# ---------------------------------------------------------------- 快捷区间
# 花费一览（CPS / 京准通）与月度利润共用的时间快捷按钮：昨天 / 本月 / 上月 / 上上月。
# 不放「今天」：花费当天不结算、商智成交只到昨天，这个区间查不出东西。
# 基准日期由服务端注入（window.QRANGE_TODAY），避免浏览器时区或页面开着过夜把日期算错。
QUICK_PRESETS = [("yesterday", "昨天", "昨天一天"),
                 ("month", "本月", "本月 1 号 ~ 昨天（今天数据没出全，不含今天）"),
                 ("lastmonth", "上月", "上个自然月整月"),
                 ("prevmonth", "上上月", "上上个自然月整月")]

QUICK_RANGE_CSS = """
.qrow{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:-4px 0 12px}
.qrow .qlbl{font-size:12px;color:var(--muted);margin-right:2px}
.qrow .chip.on{background:var(--surface-card);color:var(--ink);border-color:var(--cream);font-weight:600}
"""

QUICK_RANGE_JS = r"""
window.QRANGE = (function(){
  var BASE = window.QRANGE_TODAY || '';
  function pad(n){ return (n<10?'0':'')+n; }
  function iso(d){ return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate()); }
  function srvToday(){
    var p = String(BASE).split('-');
    if(p.length !== 3) return null;
    var d = new Date(+p[0], +p[1]-1, +p[2]);
    return isNaN(d) ? null : d;
  }
  function today(){
    var n = new Date();
    var local = new Date(n.getFullYear(), n.getMonth(), n.getDate());
    var srv = srvToday();
    // 页面开着过夜时跟着浏览器当天走；只在浏览器更晚时前进，不倒退
    return (srv && local > srv) ? local : (srv || local);
  }
  function span(k){
    var t = today(), y = t.getFullYear(), m = t.getMonth(), d = t.getDate();
    if(k === 'yesterday') return [iso(new Date(y,m,d-1)), iso(new Date(y,m,d-1))];
    if(k === 'month'){
      // 本月 = 1 号 ~ 昨天：今天数据没出全（商智只到昨天、花费当天不结算）。
      // 每月 1 号本月还没有完整一天，这时退回「昨天」，不给自己点出一个空区间。
      var yday = new Date(y,m,d-1);
      return (d === 1) ? [iso(yday), iso(yday)] : [iso(new Date(y,m,1)), iso(yday)];
    }
    if(k === 'lastmonth') return [iso(new Date(y,m-1,1)), iso(new Date(y,m,0))];
    if(k === 'prevmonth') return [iso(new Date(y,m-2,1)), iso(new Date(y,m-1,0))];
    return null;
  }
  function mark(box, s, e){
    var nodes = document.querySelectorAll(box + ' .chip[data-k]');
    for(var i=0;i<nodes.length;i++){
      var r = span(nodes[i].getAttribute('data-k'));
      nodes[i].className = 'chip' + ((r && s && e && r[0] === s && r[1] === e) ? ' on' : '');
    }
  }
  return {span: span, mark: mark};
})();
"""


def _quick_html(prefix: str) -> str:
    """快捷区间按钮组。prefix 是页面 JS 命名空间（PC / PF）。"""
    out = ['<span class="qlbl">快捷区间</span>']
    for k, lab, hint in QUICK_PRESETS:
        out.append(f'<button type="button" class="chip" data-k="{k}" '
                   f'title="{lab} = {hint}，点一下直接查询（有缓存秒出）" '
                   f'onclick="{prefix}.quick(\'{k}\')">{lab}</button>')
    return f'<div class="qrow" id="{prefix.lower()}Quick">{"".join(out)}</div>'


PAYCOMM_JS = """
(function(){
var INIT = window.PC_INIT || {};
var API = INIT.api || '/api/paycomm';
var FIELDS = INIT.fields || [];
var WEB = INIT.webKeys || [];
var KPIS = INIT.kpis || [];
var RATIO = INIT.ratioKeys || [];
var LBL = {}, TYP = {};
FIELDS.forEach(function(f){ LBL[f[0]] = f[1]; TYP[f[0]] = f[2]; });
var DIM = 'sku', JOB = null, ROWS = [], SPEND = {}, WARN = [],
    SORT = {k: (INIT.sort || 'payCommAmount'), d: -1}, TIMER = null;

function $(id){ return document.getElementById(id); }
function esc(s){ return String(s==null?'':s).replace(/[&<>"']/g, function(c){
  return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]; }); }
function num(v){ if(v===null||v===undefined||v==='') return null; var n=Number(v); return isNaN(n)?null:n; }
function fmt(v,t){ var n=num(v); if(n===null) return '—';
  if(t==='int') return n.toLocaleString('zh-CN');
  return n.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2}); }
function msg(s,kind){ var el=$('pcMsg'); if(!el) return; el.textContent=s||'';
  el.style.color = kind==='bad' ? 'var(--red)' : (kind==='ok' ? 'var(--greenink)' : 'var(--muted)'); }
function kpi(lbl,val,sub){ return '<div class="kpi"><div class="lbl">'+esc(lbl)+'</div><div class="val">'+val+'</div>'
  + (sub?'<div class="sub">'+esc(sub)+'</div>':'') + '</div>'; }

function cols(){
  if(DIM !== 'cat') return WEB;
  return WEB.filter(function(k){ return RATIO.indexOf(k) < 0; });
}
function aggregate(list){
  var map = {}, order = [];
  list.forEach(function(r){
    var k = r.category || '未分类';
    var b = map[k];
    if(!b){
      b = {category: k, __n: 0};
      cols().forEach(function(kk){ b[kk] = 0; });
      map[k] = b; order.push(k);
    }
    b.__n += 1;
    cols().forEach(function(kk){ var v = num(r[kk]); if(v !== null){ b[kk] += v; } });
  });
  return order.map(function(k){
    var b = map[k];
    cols().forEach(function(kk){ b[kk] = Math.round(b[kk]*100)/100; });
    return b;
  });
}
function head(){
  var cat = (DIM === 'cat');
  var h = cat
    ? '<tr><th class="l noSort st1 st-end" data-key="category">品类</th>'
      + '<th class="n noSort" data-key="__n">SKU数</th>'
    : '<tr><th class="l noSort st1" data-key="skuId">SKU</th>'
      + '<th class="l noSort st2" data-key="itemName">商品名称</th>';
  cols().forEach(function(k){
    var mark = SORT.k===k ? (SORT.d<0?' ↓':' ↑') : '';
    h += '<th class="n noSort" data-key="' + k + '">' + esc(LBL[k]||k) + mark + '</th>';
  });
  return h + '</tr>';
}
function rowsHtml(list){
  var cat = (DIM === 'cat');
  var span = cols().length + 2;
  if(!list.length) return '<tr><td colspan="'+span+'" class="l">没有匹配的行</td></tr>';
  return list.map(function(r){
    var tds = cols().map(function(k){
      var hot = (k==='payCommAmount'||k==='jztCost') ? ' hot' : '';
      return '<td class="n'+hot+'">'+fmt(r[k],TYP[k])+'</td>';
    }).join('');
    if(cat){
      return '<tr><td class="l st1 st-end"><b>'+esc(r.category)+'</b></td>'
        + '<td class="n">'+r.__n+'</td>'+tds+'</tr>';
    }
    return '<tr><td class="l st1"><b>'+esc(r.skuId)+'</b></td>'
      + '<td class="l nm st2" title="'+esc(r.itemName)+'">'+esc(r.itemName || '—')+'</td>'+tds+'</tr>';
  }).join('');
}
function footHtml(list, filtered){
  if(!list.length) return '';
  var cat = (DIM === 'cat');
  var cs = cols();
  var sum = {}, sumN = 0;
  cs.forEach(function(k){ sum[k] = 0; });
  list.forEach(function(r){
    if(cat) sumN += (num(r.__n) || 0);
    cs.forEach(function(k){
      if(RATIO.indexOf(k) < 0){
        var v = num(r[k]);
        if(v !== null) sum[k] += v;
      }
    });
  });
  var allSum = {};
  FIELDS.forEach(function(f){
    var k = f[0], s = 0, any = false;
    list.forEach(function(r){ var v = num(r[k]); if(v !== null){ s += v; any = true; } });
    if(any) allSum[k] = s;
  });
  function ratioVal(k){
    if(k === 'payCommRate') return allSum.orderGmv ? allSum.payCommAmount / allSum.orderGmv * 100 : null;
    if(k === 'preCommRate') return allSum.orderGmv ? allSum.preCommAmount / allSum.orderGmv * 100 : null;
    if(k === 'orderCvr') return allSum.uv ? allSum.orderCnt / allSum.uv * 100 : null;
    if(k === 'roi') return allSum.payCommAmount ? allSum.orderGmv / allSum.payCommAmount : null;
    var s = 0, n = 0;
    list.forEach(function(r){ var v = num(r[k]); if(v !== null){ s += v; n++; } });
    return n ? s / n : null;
  }
  var tds = cs.map(function(k){
    var hot = (k === 'payCommAmount' || k === 'jztCost') ? ' hot' : '';
    if(RATIO.indexOf(k) >= 0) return '<td class="n'+hot+'">' + fmt(ratioVal(k), 'num') + '</td>';
    return '<td class="n'+hot+'">' + fmt(sum[k], TYP[k]) + '</td>';
  }).join('');
  var cls = filtered ? ' class="filtered"' : '';
  var lbl = filtered ? '筛选合计' : '合计';
  if(cat){
    return '<tr'+cls+'><td class="l st1 st-end"><b>'+lbl+'（'+list.length+' 个品类）</b></td>'
      + '<td class="n"><b>'+fmt(sumN,'int')+'</b></td>'+tds+'</tr>';
  }
  return '<tr'+cls+'><td class="l st1"><b>'+lbl+'</b></td>'
    + '<td class="l st2">'+(filtered ? ('匹配 '+list.length+' / '+ROWS.length+' 个 SKU') : ('共 '+list.length+' 个 SKU'))+'</td>'
    + tds + '</tr>';
}
function kpisHtml(list){
  var rows = list || ROWS;
  var out = '';
  KPIS.forEach(function(k){
    var val, sub = k.sub || '';
    if(!k.key){
      val = rows.length.toLocaleString('zh-CN');
    } else {
      var s = 0;
      rows.forEach(function(r){ s += num(r[k.key]) || 0; });
      val = (k.type === 'int' ? fmt(s,'int') : ('¥' + fmt(s,'money')));
    }
    if(k.subKind === 'spend'){
      var st = SPEND.totals || {};
      var un = num(st.unattr);
      if(un === null) un = (num(st.keyword) || 0) + (num(st.other) || 0);
      sub = un ? ('未归因 ' + fmt(un,'money') + ' 元（无 SKU）')
               : '全部已按 SKU 归因';
    }
    out += kpi(k.label, val, sub);
  });
  return out;
}
function _matchQ(text, q){
  if(!q) return true;
  var t = String(text||'').toLowerCase();
  var groups = String(q).split(/[：:]/);
  for(var g=0; g<groups.length; g++){
    var part = groups[g].trim();
    if(!part) continue;
    var words = part.split(/[；;]/).map(function(x){return x.trim().toLowerCase();}).filter(function(x){return x;});
    if(!words.length) continue;
    var hit = false;
    for(var w=0; w<words.length; w++){ if(t.indexOf(words[w])>=0){ hit=true; break; } }
    if(!hit) return false;
  }
  return true;
}
function render(){
  var cat = (DIM === 'cat');
  var kw = ($('pcFilter').value||'').trim();
  var base = cat ? aggregate(ROWS) : ROWS;
  var list = base.filter(function(r){
    if(!kw) return true;
    if(cat) return _matchQ(r.category||'', kw);
    return _matchQ(String(r.skuId||'') + ' ' + String(r.itemName||'') + ' ' + String(r.category||''), kw);
  });
  list = list.slice().sort(function(a,b){
    var k = SORT.k;
    if(cat && (k==='skuId' || k==='itemName' || k==='category')){
      return String(a.category||'').localeCompare(String(b.category||''))*SORT.d;
    }
    if(k==='itemName') return String(a[k]||'').localeCompare(String(b[k]||''))*SORT.d;
    if(k==='skuId') return String(a.skuId).localeCompare(String(b.skuId))*SORT.d;
    var x = num(a[k]), y = num(b[k]);
    if(x===null) x = -1e18;
    if(y===null) y = -1e18;
    return (x-y)*SORT.d;
  });
  $('pcHead').innerHTML = head();
  $('pcBody').innerHTML = rowsHtml(list);
  if($('pcFoot')) $('pcFoot').innerHTML = footHtml(list, !!kw);
  var kpiList = kw ? (cat ? ROWS.filter(function(r){ return _matchQ(r.category||'', kw); }) : list) : ROWS;
  $('pcKpis').innerHTML = kpisHtml(kpiList);
  $('pcKpis').style.display = '';
  if($('pcWarn')){
    var ws = (SPEND && SPEND.warnings) || WARN || [];
    if(ws.length){ $('pcWarn').innerHTML = '⚠ ' + ws.map(esc).join('<br>⚠ '); $('pcWarn').style.display=''; }
    else { $('pcWarn').innerHTML = ''; $('pcWarn').style.display='none'; }
  }
  var cnt = cat ? ('共 '+list.length+' 个品类 / '+ROWS.length+' 个 SKU')
                : ('共 '+ROWS.length+' 个 SKU'
                   + (list.length!==ROWS.length ? ('，筛选后 '+list.length+' 行') : ''));
  $('pcCount').textContent = cnt;
  renderUnattr();
}
function renderUnattr(){
  var us = SPEND.unattrRows || [];
  var kws = SPEND.keywordRows || [];
  if(!INIT.showUnattr || (!us.length && !kws.length)){
    if($('pcUnattrCard')) $('pcUnattrCard').style.display = 'none';
    return;
  }
  var uh = '', ut = 0;
  us.forEach(function(u){
    ut += num(u.cost) || 0;
    uh += '<tr><td class="l nm">'+esc(u.name)+'</td><td class="n">'+fmt(u.cost,'money')+'</td></tr>';
  });
  if(us.length){
    uh += '<tr><td class="l"><b>合计</b></td><td class="n"><b>'+fmt(ut,'money')+'</b></td></tr>';
  }
  $('pcUnattrBody').innerHTML = uh;
  var kwBox = $('pcUnattrKw');
  if(kwBox){
    if(kws.length){
      var kh = kws.map(function(c){
        return '<tr><td class="l">'+esc(c.campaignId)+'</td><td class="l nm">'+esc(c.campaignName)
          + '</td><td class="n">'+fmt(c.cost,'money')+'</td></tr>';
      }).join('');
      var kt = 0; kws.forEach(function(c){ kt += num(c.cost)||0; });
      kh += '<tr><td class="l"><b>合计</b></td><td class="l">'+kws.length+' 个创意</td>'
          + '<td class="n"><b>'+fmt(kt,'money')+'</b></td></tr>';
      $('pcUnattrKwBody').innerHTML = kh;
      kwBox.style.display = '';
    } else {
      kwBox.style.display = 'none';
    }
  }
  $('pcUnattrCard').style.display = '';
}
function dim(k){
  DIM = (k === 'cat') ? 'cat' : 'sku';
  $('pcDimSku').className = 'tab' + (DIM === 'sku' ? ' active' : '');
  $('pcDimCat').className = 'tab' + (DIM === 'cat' ? ' active' : '');
  $('pcFilter').placeholder = (DIM === 'cat') ? '筛选品类…' : '筛选 SKU / 商品名 / 品类…';
  if($('pcTableTitle')) $('pcTableTitle').textContent = (DIM === 'cat') ? '品类汇总' : 'SKU 明细';
  if(ROWS.length) render();
}
function showTable(){ $('pcTableCard').style.display=''; $('pcExport').disabled=false; render(); }

var POLL_FAILS = 0;
function poll(silent){
  fetch(API + '/status?rows=1').then(function(r){ return r.json(); }).then(function(j){
    POLL_FAILS = 0;
    if(!j.ok){ msg(j.error||'状态查询失败','bad'); return; }
    if(j.active){
      if(j.jobId) JOB = j.jobId;
      $('pcRun').disabled = true;
      $('pcRefetch').disabled = true;
      $('pcCancel').style.display = '';
      var pct = j.total ? Math.round(j.done*100/j.total) : 0;
      $('pcBar').style.width = pct+'%';
      // 「全部账号」部分命中：先把已有缓存的账号照出来，缺的账号后台补抓，抓完自动整体刷新
      if(j.partial && j.rows && j.rows.length){
        var rg0 = j.range || [];
        if(!rg0.length || (rg0[0] === $('pcStart').value && rg0[1] === $('pcEnd').value)){
          ROWS = j.rows; SPEND = j.spend || {};
          WARN = (SPEND && SPEND.warnings) || j.warnings || [];
          showTable();
        }
      }
      msg((j.message||'抓取中') + (j.total ? ('　'+j.done+'/'+j.total+'（'+pct+'%）') : ''));
      clearTimeout(TIMER); TIMER = setTimeout(poll, 1500);
      return;
    }
    $('pcRun').disabled = false;
    $('pcRefetch').disabled = false;
    $('pcCancel').style.display = 'none';
    $('pcBar').style.width = j.error ? '0' : '100%';
    if(!silent){
      if(j.error){
        msg(j.message || j.error, 'bad');
        // 失败时清掉上一次（可能是别的账号）的 KPI 与表格，避免误读成本账号数据
        ROWS = []; SPEND = {};
        if($('pcKpis')){ $('pcKpis').innerHTML = ''; $('pcKpis').style.display = 'none'; }
        $('pcTableCard').style.display = 'none'; $('pcCount').textContent = '';
      }
      else if(j.message){ msg(j.message, 'ok'); }
    }
    if(j.rows && j.rows.length){
      var rg = j.range || [];
      var same = rg.length ? (rg[0] === $('pcStart').value && rg[1] === $('pcEnd').value) : true;
      if(same){
        JOB = j.jobId; ROWS = j.rows; SPEND = j.spend || {};
        WARN = (SPEND && SPEND.warnings) || j.warnings || [];
        showTable();
      } else {
        msg('本页最近一次结果是 ' + rg[0] + ' ~ ' + rg[1] + '；当前区间点「查询」即可（有缓存秒出）');
      }
    }
  }).catch(function(e){
    POLL_FAILS += 1;
    if(POLL_FAILS <= 4){
      msg('状态查询失败（' + e + '），2 秒后重试…');
      clearTimeout(TIMER); TIMER = setTimeout(poll, 2000);
      return;
    }
    // 连续失败：多半是服务在重启，恢复按钮，别把页面卡死
    $('pcRun').disabled = false;
    $('pcRefetch').disabled = false;
    $('pcCancel').style.display = 'none';
    $('pcBar').style.width = '0';
    msg('与服务端的连接中断了（常见于服务重启）。刷新页面即可恢复；后台任务不受影响。', 'bad');
  });
}
function markQuick(){
  if(!window.QRANGE) return;
  window.QRANGE.mark('#pcQuick', $('pcStart').value, $('pcEnd').value);
}
function quick(k){
  var r = window.QRANGE && window.QRANGE.span(k);
  if(!r) return;
  $('pcStart').value = r[0];
  $('pcEnd').value = r[1];
  markQuick();
  run();
}
function run(force){
  var acc = $('pcAcc').value, s = $('pcStart').value, e = $('pcEnd').value;
  if(!s || !e){ msg('请选择起止日期','bad'); return; }
  if(s > e){ msg('起始日期不能晚于结束日期','bad'); return; }
  ROWS = []; JOB = null; SPEND = {};
  $('pcTableCard').style.display = 'none';
  if($('pcKpis')){ $('pcKpis').innerHTML = ''; $('pcKpis').style.display = 'none'; }
  if($('pcWarn')){ $('pcWarn').style.display = 'none'; $('pcWarn').innerHTML = ''; }
  $('pcCount').textContent = '';
  $('pcExport').disabled = true;
  $('pcRun').disabled = true;
  $('pcRefetch').disabled = true;
  $('pcBar').style.width = '0';
  msg(force ? '正在重新抓取（会覆盖该区间的本地缓存）…' : '查询中（先看本地缓存）…');
  var qs = new URLSearchParams({account: acc, start: s, end: e});
  if(force) qs.set('force', '1');
  fetch(API + '/run?' + qs.toString(), {method:'POST'}).then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){
        msg('失败：'+(j.error||''),'bad');
        $('pcRun').disabled=false; $('pcRefetch').disabled=false; return;
      }
      JOB = j.jobId;
      if(j.cached){
        if(j.partial){
          msg('先用已缓存的 ' + (j.rows||0) + ' 个 SKU 出表；'
              + (j.missing||[]).join('、') + ' 还没有该区间缓存，正在后台补抓（抓完自动刷新）');
        } else {
          msg(j.stitched
            ? ('命中本地缓存拼接：' + (j.pieces||[]).join(' + ') + '（共 ' + (j.rows||0) + ' 个 SKU），未请求京准通')
            : ('命中本地缓存（' + (j.savedAt||'') + ' 抓取，共 ' + (j.rows||0) + ' 个 SKU），未请求京准通'));
        }
      } else {
        msg('该区间没有完整缓存，已开始在后台抓取（约 20 秒 / 或几分钟）；完成后自动写入缓存');
      }
      poll();
    }).catch(function(e){
      msg('请求失败 '+e,'bad');
      $('pcRun').disabled=false; $('pcRefetch').disabled=false;
    });
}
function refetch(){
  var s = $('pcStart').value, e = $('pcEnd').value;
  var tip = '重新抓取 ' + s + ' ~ ' + e + '，会真实请求京准通并覆盖该区间缓存。继续？';
  if(!confirm(tip)) return;
  run(true);
}
function cancel(){
  fetch(API + '/cancel', {method:'POST'}).then(function(r){ return r.json(); })
    .then(function(j){ msg(j.cancelRequested ? '已请求取消，当前 SKU 取完后停止' : '当前没有任务'); });
}
function expView(){
  if(!JOB){ msg('还没有数据，先点「查询」','bad'); return; }
  var qs = new URLSearchParams({job: JOB, account: $('pcAcc').value,
    start: $('pcStart').value, end: $('pcEnd').value, dim: DIM});
  window.location = API + '/export?' + qs.toString();
}
function exp(){
  var s = $('pcStart').value, e = $('pcEnd').value;
  if(!JOB && !s){ msg('还没有数据，先点「查询」','bad'); return; }
  var qs = new URLSearchParams({job: JOB || '', account: $('pcAcc').value, start: s, end: e});
  window.location = API + '/export?' + qs.toString();
}
function sort(k){
  if(SORT.k === k) SORT.d = -SORT.d;
  else SORT = {k: k, d: (k==='itemName'||k==='skuId') ? 1 : -1};
  render();
}
window.PC = {sort: sort, run: run, refetch: refetch, exp: exp, cancel: cancel,
             render: render, dim: dim, expView: expView, quick: quick};
function boot(){
  poll();
  // 从「缓存管理」点「查看」带区间打开：自动查一次，有缓存就直接秒出
  if(INIT.auto) run();
  $('pcTable').addEventListener('click', function(e){
    var th = e.target.closest('th');
    if(!th || !th.getAttribute('data-key')) return;
    sort(th.getAttribute('data-key'));
  });
  $('pcStart').addEventListener('change', markQuick);
  $('pcEnd').addEventListener('change', markQuick);
  markQuick();
}
if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
else boot();
})();
"""


def _paycomm_page(kind: str, request: Request) -> HTMLResponse:
    cfg = PAYCOMM_KINDS[kind]
    q = request.query_params
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = q.get("account") or settings.MAIN_ACCOUNT
    if acc != "all" and acc not in keys:
        acc = settings.MAIN_ACCOUNT
    start, end = _last_month_range()
    if q.get("start") and q.get("end"):
        try:
            start, end = paycomm.norm_range(q.get("start"), q.get("end"))
        except ValueError:
            pass
    opts = ('<option value="all"%s>全部账号（总览）</option>'
            % (" selected" if acc == "all" else "")) + "".join(
        f'<option value="{_e(a["key"])}"{" selected" if a["key"] == acc else ""}>'
        f'{_e(a.get("label"))}</option>' for a in settings.ad_accounts())
    fields = paycomm.FIELDS if kind == "cps" else paycomm.SPEND_FIELDS
    init = {"mode": kind, "api": cfg["api"], "sort": cfg["sort"],
            # 带 start/end 打开（缓存管理点「查看」）：进页面自动查一次，命中缓存直接秒出
            "auto": bool(q.get("start") and q.get("end")),
            "fields": [[k, lab, t] for k, lab, t in fields],
            "webKeys": cfg["webKeys"], "kpis": cfg["kpis"], "showUnattr": cfg["showUnattr"],
            "ratioKeys": cfg.get("ratioKeys", [])}
    unattr_html = """
<div class="card" id="pcUnattrCard" style="display:none">
  <h2>未归因花费 <span class="tagline">定位不到 SKU 的钱单列在这里，绝不按比例摊到商品</span></h2>
  <p class="hint">这些花费已经在合计里（所以能对上京准通），但没有落到具体商品上；
     要缩小这块，只能让计划带上 spuId / 创意带落地页 / 全站营销走单品推广。</p>
  <div class="tblwrap short">
    <table><thead><tr><th class="l noSort">项目</th>
      <th class="n noSort">花费(元)</th></tr></thead><tbody id="pcUnattrBody"></tbody></table>
  </div>
  <div id="pcUnattrKw" style="display:none;margin-top:16px">
    <h2>未归因的关键词创意明细</h2>
    <div class="tblwrap short">
      <table><thead><tr><th class="l noSort">计划ID</th><th class="l noSort">创意/计划名称</th>
        <th class="n noSort">花费(元)</th></tr></thead><tbody id="pcUnattrKwBody"></tbody></table>
    </div>
  </div>
</div>""" if cfg["showUnattr"] else ""
    metaline = "".join(
        f'<span>{_e(t)}</span>'
        + ('<span class="dot"></span>' if i < len(cfg["metaline"]) - 1 else "")
        for i, t in enumerate(cfg["metaline"]))
    quick_html = _quick_html("PC")
    today_iso = _today().isoformat()
    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(cfg["title"])} · 京东广告运营</title>
<style>{DASH_CSS}</style><style>{report2.UI_CSS}</style><style>{PAYCOMM_CSS}</style>
<style>{QUICK_RANGE_CSS}</style>
</head><body>
{report2.navtop(cfg["nav"])}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}{_e(cfg["eyebrow"])}</div>
  <h1>{_e(cfg["title"])}</h1>
  <div class="metaline">{metaline}</div>
  <div class="actions">
    <a class="btn ghost mini" href="{_e(cfg["switch"][0])}">{_e(cfg["switch"][1])}</a>
    <a class="btn ghost mini" href="/cache?kind={kind}">缓存管理 →</a>
    <a class="btn ghost mini" href="/login">登录 / 检查登录态</a>
  </div>
</div></header>
<div class="wrap">

<div class="card">
  <div class="toolbar">
    <label class="fld">账号 <select id="pcAcc">{opts}</select></label>
    <label class="fld">起 <input type="date" id="pcStart" value="{_e(start)}"></label>
    <label class="fld">止 <input type="date" id="pcEnd" value="{_e(end)}"></label>
    <button class="btn" id="pcRun" onclick="PC.run()">查询</button>
    <button class="btn ghost" id="pcRefetch" onclick="PC.refetch()" title="忽略本地缓存，重新请求京准通">重新抓取</button>
    <button class="btn sec" id="pcExport" onclick="PC.exp()" disabled>导出完整 Excel</button>
    <button class="btn ghost" id="pcCancel" onclick="PC.cancel()" style="display:none">取消</button>
  </div>
{quick_html}
  <div class="hint" id="pcMsg" style="min-height:20px">选账号与区间后点「查询」：有缓存直接读本地（不请求京准通），没有才去抓。</div>
  <div class="pcbar" id="pcBarWrap"><i id="pcBar"></i></div>
</div>

<div class="grid {cfg.get("grid", "g4")}" id="pcKpis" style="display:none;margin-top:18px"></div>
<div class="hint" id="pcWarn" style="display:none;margin-top:10px;color:var(--red)"></div>

<div class="card" id="pcCacheCard">
  <h2>本地缓存 <span class="tagline">不自动清理，删除由你决定</span></h2>
  <p class="hint">抓一次存一份：<code>{_e(str(settings.DATA_DIR))}/reports/</code>。
  同一账号 + 同一区间再点「查询」直接读文件，<b>不会请求京准通</b>；需要最新数据时点「重新抓取」覆盖这一份。
  没有任何自动过期、也没有自动清理逻辑。</p>
  <p class="hint">缓存清单（按时间 / 按账号、搜索、删除、旧口径清理）已独立成页：</p>
  <p><a class="btn ghost" href="/cache?kind={kind}">打开缓存管理 →</a></p>
</div>

<div class="card" id="pcTableCard" style="display:none">
  <h2><span id="pcTableTitle">SKU 明细</span> <span class="tagline">点表头可换排序</span></h2>
  <div class="toolbar">
    <span class="tabs" style="margin:0 12px 8px 0">
      <button type="button" class="tab active" id="pcDimSku" onclick="PC.dim('sku')">按 SKU</button>
      <button type="button" class="tab" id="pcDimCat" onclick="PC.dim('cat')">按品类</button>
    </span>
    <input id="pcFilter" placeholder="筛选 SKU / 商品名 / 品类…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="PC.render()"
           style="min-width:260px;padding:7px 10px;border-radius:8px;border:1px solid var(--line)">
    <span class="hint" id="pcCount"></span>
    <button class="btn sec mini" id="pcExportView" onclick="PC.expView()"
            style="margin-left:auto" title="按当前维度导出（SKU 或 品类）">导出当前视图 Excel</button>
  </div>
  <div class="tblwrap long">
    <table id="pcTable"><thead id="pcHead"></thead><tbody id="pcBody"></tbody><tfoot id="pcFoot"></tfoot></table>
  </div>
</div>
{unattr_html}

<div class="note" style="margin-top:18px">{PAYCOMM_NOTES[kind]}
<p><a href="{_e(cfg["switch"][0])}">{_e(cfg["switch"][1])}</a>　·　
<a href="/login">登录 / 检查登录态</a></p>
</div>

</div>
<script>window.QRANGE_TODAY = "{today_iso}";</script>
<script>{QUICK_RANGE_JS}</script>
<script>window.PC_INIT = {json.dumps(init, ensure_ascii=False)};</script>
<script>{PAYCOMM_JS}</script>
</body></html>""")


@app.get("/paycomm", response_class=HTMLResponse)
def paycomm_page(request: Request):
    """CPS 花费：数据看板 → 商品数据的付款佣金（按 SKU）。"""
    return _paycomm_page("cps", request)


@app.get("/paycomm/spend", response_class=HTMLResponse)
def paycomm_spend_page(request: Request):
    """京准通花费：智能投放 + 全站智能推广（按 SKU）。"""
    return _paycomm_page("spend", request)


def _paycomm_other_running(mode: str) -> str | None:
    other = _paycomm_spend if mode == "cps" else _paycomm
    if other.snapshot().get("running"):
        label = "「京准通花费」" if mode == "cps" else "「CPS 花费」"
        return f"{label}任务正在运行，等它结束再查（两者都要占用浏览器登录态）"
    return None


def _paycomm_start(runner, account, start, end, force: bool = False) -> dict:
    """查询入口：默认先吃本地缓存（同账号+同区间），force=1 才重新请求京准通。"""
    acc = account or settings.MAIN_ACCOUNT
    if str(acc).lower() == "all":
        # 「全部账号」：先用已有的缓存秒出总览；缺的账号在后台补抓，抓完前端自动刷新。
        # 一个账号都没有缓存时才整批抓（否则页面白等几分钟）。
        if not force:
            got = runner.all_payload(start, end, allow_missing=True)
            if got is not None and got.get("rows"):
                job_id = f"all-{runner.mode}-{start}_{end}"
                got["jobId"] = job_id
                missing = [settings.get_account(k).get("label") or k
                           for k in (got.get("missing") or [])]
                runner._results[job_id] = got
                runner._state.update(
                    {"running": False, "cached": True, "jobId": job_id, "account": "all",
                     "range": [start, end], "total": len(got["rows"]),
                     "done": len(got["rows"]), "error": None,
                     "finishedAt": settings.now_iso(),
                     "message": ("命中本地缓存：各账号已合并成一张总览" if not missing else
                                 f"先用已有缓存出总览；还有 {len(missing)} 个账号在后台补抓："
                                 f"{'、'.join(missing)}")})
                if not missing:
                    return {"ok": True, "cached": True, "jobId": job_id, "rows": len(got["rows"])}
                out = {"ok": True, "cached": True, "partial": True, "jobId": job_id,
                       "rows": len(got["rows"]), "missing": missing}
                started = runner.run_all_background(
                    start, end,
                    note=f"先用已有缓存出总览，正在补抓缺的 {len(missing)} 个账号…")
                if not started.get("ok"):
                    out["warnings"] = [started.get("error") or "后台补抓没能启动"]
                    return out
                # 补抓任务换了新 jobId：把这份部分结果挂上去，轮询时先显示这批数据
                got["partial"] = True
                got["missing"] = missing[:]
                got["warnings"] = list(got.get("warnings") or [])
                got["warnings"].append(f"以下账号还没有该区间缓存，正在后台补抓："
                                       f"{'、'.join(missing)}（抓完自动刷新）")
                runner._results[started["jobId"]] = got
                out["backfill"] = started["jobId"]
                return out
        note = ("「全部账号」：有账号还没有该区间缓存，正在逐个补抓…" if not force
                else "「全部账号」重新抓取中（会覆盖各账号该区间缓存）…")
        return runner.run_all_background(start, end, note=note)
    thin_note = None
    try:
        if not force:
            # 1) 精确命中（账号+起+止完全一致）  2) 多段相邻缓存拼接（8月 + 9月 → 8/1~9/30）
            for lookup in (runner.use_cache, runner.use_stitched):
                got = lookup(acc, start, end)
                if got is None:
                    continue
                # 只有「联盟订单明细」按天缓存：付款佣金对得上，但点击/UV/下单/预估是空的。
                # 不能把这张半截表当成结果返回，继续走逐 SKU 的数据看板补全（抓完落整段缓存）。
                if runner.mode == "cps" and got.get("metricsMissing"):
                    thin_note = ("该区间只有联盟订单明细的按天缓存（不含点击/UV/下单/预估），"
                                 "正在用「数据看板」逐 SKU 补全看板指标…")
                    break
                return got
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    # 不同账号可并发，同一账号在 PayCommRunner._work 内通过按账号 profile_lock 自动排队
    try:
        note = thin_note or ("该区间没有完整缓存（现有缓存见下方列表），开始抓取…" if not force
                             else "重新抓取中（会覆盖该区间缓存）…")
        return runner.run_background(acc, start, end, note=note)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


def _paycomm_snapshot(runner, rows: int) -> dict:
    snap = runner.snapshot(with_rows=bool(rows))
    snap["ok"] = True
    snap["active"] = snap.pop("running", False)
    return snap


def _paycomm_export(runner, job: str | None, account: str | None = None,
                    start: str | None = None, end: str | None = None,
                    dim: str = "sku"):
    from urllib.parse import quote
    got = runner.export(job, account=account, start=start, end=end, dim=dim)
    if not got:
        return JSONResponse({"ok": False, "error": "没有可导出的结果，请先查询一次"}, status_code=404)
    data, fname = got
    disp = f"attachment; filename=\"paycomm.xlsx\"; filename*=UTF-8''{quote(fname)}"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": disp, "Cache-Control": "no-store"})


@app.post("/api/paycomm/run")
def api_paycomm_run(account: str | None = None, start: str = "", end: str = "", force: int = 0):
    """CPS 花费查询：默认命中缓存直接返回，force=1 才重新抓取。"""
    return _paycomm_start(_paycomm, account, start, end, force=bool(force))


@app.get("/api/paycomm/status")
def api_paycomm_status(rows: int = 0):
    """CPS 花费进度；rows=1 时附带最近一次结果。"""
    return _paycomm_snapshot(_paycomm, rows)


@app.post("/api/paycomm/cancel")
def api_paycomm_cancel():
    return _paycomm.cancel()


@app.get("/api/paycomm/export")
def api_paycomm_export(job: str | None = None, account: str | None = None,
                       start: str | None = None, end: str | None = None,
                       dim: str = "sku"):
    return _paycomm_export(_paycomm, job, account, start, end, dim)


@app.post("/api/paycomm/spend/run")
def api_paycomm_spend_run(account: str | None = None, start: str = "", end: str = "", force: int = 0):
    """京准通花费查询：默认命中缓存直接返回，force=1 才重新抓取。"""
    return _paycomm_start(_paycomm_spend, account, start, end, force=bool(force))


@app.get("/api/paycomm/spend/status")
def api_paycomm_spend_status(rows: int = 0):
    return _paycomm_snapshot(_paycomm_spend, rows)


@app.post("/api/paycomm/spend/cancel")
def api_paycomm_spend_cancel():
    return _paycomm_spend.cancel()


@app.get("/api/paycomm/spend/export")
def api_paycomm_spend_export(job: str | None = None, account: str | None = None,
                             start: str | None = None, end: str | None = None,
                             dim: str = "sku"):
    return _paycomm_export(_paycomm_spend, job, account, start, end, dim)


# ---------------------------------------------------------------- 本地缓存
# 缓存 = data/reports/<mode>_<账号>_<区间>.json，一次抓取一份；
# 不会自动过期、不会自动清理，删除只由用户显式触发。
@app.get("/api/paycomm/cache")
def api_paycomm_cache():
    return {"ok": True, "mode": "cps", "entries": _paycomm.cache_entries()}


@app.post("/api/paycomm/cache/delete")
def api_paycomm_cache_delete(account: str | None = None, start: str = "", end: str = ""):
    if not (account and start and end):
        return {"ok": False, "error": "缺少 account / start / end"}
    return _paycomm.delete_cache(account, start, end)


@app.get("/api/paycomm/spend/cache")
def api_paycomm_spend_cache():
    return {"ok": True, "mode": "spend", "entries": _paycomm_spend.cache_entries()}


@app.post("/api/paycomm/spend/cache/delete")
def api_paycomm_spend_cache_delete(account: str | None = None, start: str = "", end: str = ""):
    if not (account and start and end):
        return {"ok": False, "error": "缺少 account / start / end"}
    return _paycomm_spend.delete_cache(account, start, end)


@app.get("/api/cps/days")
def api_cps_days(start: str = "", end: str = "", account: str = ""):
    """CPS 按天缓存（京东联盟订单明细，完成日口径）——ERP「广告利润」直接读这份。

    与「花费一览 → CPS」的区间缓存不同：这里一次抓一天、按天落盘，任意区间/子区间
    都能拼，不用每换一个区间就整段重抓；夜间任务每天补前一天，所以始终是活的。
    缺天不报错：返回 missing / pending，调用方按已覆盖的天出数并标出缺口。
    """
    s, e = resolve_range(start, end, 30)
    span = ds.day_span(s, e)
    if not span:
        return {"ok": False, "error": "区间为空"}
    if len(span) > 400:
        return {"ok": False, "error": "区间过长（最多 400 天）"}
    keys = [a["key"] for a in settings.ad_accounts()]
    if account:
        if account not in keys:
            return {"ok": False, "error": f"未知账号：{account}"}
        keys = [account]
    accounts = [activity.cps_days_summary(k, s, e) for k in keys]
    return {"ok": True, "mode": "cps", "source": "activity_orders",
            "sourceLabel": "京东联盟 · 订单明细（完成日口径，全部 CPS 渠道）",
            "start": s, "end": e, "days": len(span),
            "today": settings.today().isoformat(),
            "accounts": accounts,
            "total": round(sum(float(a.get("total") or 0) for a in accounts), 2)}


@app.get("/api/cps/skus")
def api_cps_skus(account: str = "", start: str = "", end: str = ""):
    """区间 CPS 的按 SKU 明细（联盟订单明细按天缓存拼出来，完成日口径）。

    ERP 的「成交口径 · SKU」用它把 CPS 拆到 SKU。区间里缺任意一天就整段返回
    ok=False（不让调用方拿别的区间凑数），ERP 会把这段算作没有明细并提示。
    """
    keys = [a["key"] for a in settings.ad_accounts()]
    key = account or (keys[0] if keys else settings.MAIN_ACCOUNT)
    if key not in keys:
        return {"ok": False, "error": f"未知账号：{account}"}
    s, e = resolve_range(start, end, 30)
    if s > e:
        return {"ok": False, "error": "起始日期不能晚于结束日期"}
    data = activity.cps_payload(key, s, e)
    if not data:
        return {"ok": False, "error": "该区间按天缓存不完整"}
    return {"ok": True, "mode": "cps", "source": "activity_orders",
            "sourceLabel": "京东联盟 · 订单明细（完成日口径，全部 CPS 渠道）",
            "account": key, "start": s, "end": e, "total": data.get("total"),
            "rows": [{"sku": str(r.get("skuId") or ""),
                      "name": r.get("itemName") or "",
                      "amount": round(float(r.get("payCommAmount") or 0), 2),
                      "orders": int(r.get("fiOrderCnt") or 0)}
                     for r in data.get("rows") or [] if str(r.get("skuId") or "")]}


# ================================================================ 缓存管理（二级页）
# 四类缓存各自的落盘文件：paycomm_*.json / paycomm_spend_*.json / profit_*.json / industry_*.json
CACHE_KINDS = [("all", "全部"), ("cps", "CPS 花费"), ("spend", "京准通花费"),
               ("profit", "月度利润"), ("industry", "行业大盘"),
               ("cashflow", "广告费流水"), ("mc_compete", "竞品销量")]
CACHE_LABELS = {"cps": "CPS 花费", "spend": "京准通花费",
                "profit": "月度利润", "industry": "行业大盘",
                "cashflow": "广告费流水", "mc_compete": "竞品销量"}
CACHE_HREF = {"cps": "/paycomm", "spend": "/paycomm/spend",
              "profit": "/profit", "industry": "/report",
              "cashflow": "/cashflow", "mc_compete": "/compete-sales"}

CACHE_CSS = """
.cgGrp{margin-bottom:18px}
.cgGrp h3{font-size:14px;margin:0 0 10px;color:var(--ink)}
.cgGrp h3 span{font-weight:400;color:var(--muted);margin-left:10px;font-size:12px}
.cgBadge{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;
  border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.cgBadge.warn{color:var(--red);border-color:var(--red)}
.cgBadge.legacy{border-style:dashed}
.cgTbl tfoot td{font-weight:700;background:var(--soft);border-top:2px solid var(--hair)}
"""

CACHE_JS = r"""
(function(){
var INIT = window.CACHE_INIT || {};
var ALL = [], KIND = INIT.kind || 'all', VIEW = 'time', Q = '';
var LABEL = INIT.labels || {}, HREF = INIT.href || {};
function $(id){ return document.getElementById(id); }
function esc(s){ return String(s==null?'':s).replace(/[&<>"']/g, function(c){
  return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]; }); }
function fmtKB(kb){ var n = Number(kb||0);
  return n >= 1024 ? (n/1024).toFixed(1)+' MB' : (Math.round(n*10)/10)+' KB'; }
function money(v){ var n = Number(v||0);
  return n.toLocaleString('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2}); }
function _matchQ(text, q){
  if(!q) return true;
  var t = String(text||'').toLowerCase();
  var groups = String(q).split(/[：:]/);
  for(var g=0; g<groups.length; g++){
    var part = groups[g].trim();
    if(!part) continue;
    var words = part.split(/[；;]/).map(function(x){return x.trim().toLowerCase();}).filter(function(x){return x;});
    if(!words.length) continue;
    var hit = false;
    for(var w=0; w<words.length; w++){ if(t.indexOf(words[w])>=0){ hit=true; break; } }
    if(!hit) return false;
  }
  return true;
}
function match(en){
  if(KIND !== 'all' && en.kind !== KIND) return false;
  if(!Q) return true;
  return _matchQ([en.kind, en.kindLabel, en.account, en.accountLabel, en.start, en.end].join(' '), Q);
}
function sumKB(list){ var t = 0; list.forEach(function(e){ t += Number(e.sizeKB||0); }); return t; }
function badges(en){
  var out = '';
  if(en.legacy) out += ' <span class="cgBadge legacy" title="旧命名/按账号存的缓存，现在的查询不会命中">旧格式</span>';
  if(en.stale) out += ' <span class="cgBadge warn" title="口径版本已升级，这份缓存不会被命中，需要重算">口径过期</span>';
  return out;
}
function buttons(en){
  return '<button class="btn ghost mini" data-act="open" data-kind="'+esc(en.kind)+'" '
    + 'data-acc="'+esc(en.account||'')+'" data-s="'+esc(en.start)+'" data-e="'+esc(en.end)+'">查看</button> '
    + '<button class="btn danger mini" data-act="del" data-kind="'+esc(en.kind)+'" '
    + 'data-acc="'+esc(en.account||'')+'" data-s="'+esc(en.start)+'" data-e="'+esc(en.end)+'" '
    + 'data-file="'+esc((en.files||[])[0]||'')+'">删除</button>';
}
function rowsHtml(list, withKind){
  return list.map(function(en){
    return '<tr>'
      + (withKind ? '<td class="l"><span class="cgBadge">'+esc(en.kindLabel)+'</span></td>' : '')
      + '<td class="l">'+esc(en.accountLabel || en.account)+badges(en)+'</td>'
      + '<td class="l">'+esc(en.start)+' ~ '+esc(en.end)+'</td>'
      + '<td class="n">'+esc(en.rows)+'</td>'
      + '<td class="n" title="'+(en.kind==='profit'?'净利合计':(en.kind==='cps'?'付款佣金合计':(en.kind==='industry'?'本店广告花费（行业数据为指数，不计费）':(en.kind==='cashflow'?'区间消费合计':'京准通花费合计'))))+'">'
      + money(en.total)+(en.kind==='profit'?' <span class="cgBadge">净利</span>':'')+'</td>'
      + '<td class="l">'+esc(en.savedAt)+'</td>'
      + '<td class="n">'+fmtKB(en.sizeKB)+'</td>'
      + '<td class="n" style="white-space:nowrap">'+buttons(en)+'</td></tr>';
  }).join('');
}
function sumRows(list){ var t = 0; list.forEach(function(e){ t += Number(e.rows || 0); }); return t; }
function sumTotal(list){ var t = 0; list.forEach(function(e){ t += Number(e.total || 0); }); return t; }
function byTime(list, withKind){
  var sameKind = list.length ? list.every(function(e){ return e.kind === list[0].kind; }) : true;
  var amt = sameKind ? ('¥' + money(sumTotal(list))) : '—';
  var amtTip = sameKind ? '' : ' title="不同类型口径不同（净利/佣金/花费/指数），不做混合求和；请切到具体类型查看"';
  var foot = '<tfoot><tr>'
    + (withKind ? '<td></td>' : '')
    + '<td class="l"><b>合计（' + list.length + ' 份）</b></td><td></td>'
    + '<td class="n"><b>' + sumRows(list).toLocaleString('zh-CN') + '</b></td>'
    + '<td class="n"' + amtTip + '><b>' + amt + '</b></td>'
    + '<td></td><td class="n"><b>' + fmtKB(sumKB(list)) + '</b></td><td></td></tr></tfoot>';
  return '<div class="card"><div class="tblwrap long"><table class="cgTbl"><thead><tr>'
    + (withKind ? '<th class="l noSort">类型</th>' : '')
    + '<th class="l noSort">账号</th><th class="l noSort">区间</th><th class="n noSort">行数</th>'
    + '<th class="n noSort">合计(元)</th><th class="l noSort">抓取时间</th>'
    + '<th class="n noSort">大小</th><th class="n noSort">操作</th>'
    + '</tr></thead><tbody>' + rowsHtml(list, withKind) + '</tbody>' + foot + '</table></div></div>';
}
function byAcct(list){
  var groups = {}, order = [];
  list.forEach(function(en){
    var k = en.kind + '|' + (en.account || 'all');
    if(!groups[k]){
      groups[k] = {kind: en.kind, label: en.accountLabel || en.account || '全部账号', items: []};
      order.push(k);
    }
    groups[k].items.push(en);
  });
  return order.map(function(k){
    var g = groups[k];
    var foot = '<tfoot><tr><td class="l"><b>小计</b></td>'
      + '<td class="n"><b>' + sumRows(g.items).toLocaleString('zh-CN') + '</b></td>'
      + '<td class="n"><b>¥' + money(sumTotal(g.items)) + '</b></td>'
      + '<td></td><td class="n"><b>' + fmtKB(sumKB(g.items)) + '</b></td><td></td></tr></tfoot>';
    return '<div class="card cgGrp"><h3>' + esc(g.label)
      + '<span>' + esc(LABEL[g.kind] || g.kind) + ' · ' + g.items.length + ' 份 · '
      + fmtKB(sumKB(g.items)) + ' · 合计(元) ¥' + money(sumTotal(g.items)) + '</span></h3>'
      + '<div class="tblwrap short"><table class="cgTbl"><thead><tr>'
      + '<th class="l noSort">区间</th><th class="n noSort">行数</th><th class="n noSort">合计(元)</th>'
      + '<th class="l noSort">抓取时间</th><th class="n noSort">大小</th><th class="n noSort">操作</th>'
      + '</tr></thead><tbody>' + rowsHtml(g.items, false) + '</tbody>' + foot + '</table></div></div>';
  }).join('');
}
function kindBreak(list){
  var m = {}, order = [];
  list.forEach(function(e){
    var k = e.kindLabel || e.kind;
    if(!m[k]){ m[k] = {label: k, n: 0, total: 0}; order.push(k); }
    m[k].n++; m[k].total += Number(e.total || 0);
  });
  return order.map(function(k){ return m[k]; });
}
function render(){
  var list = ALL.filter(match);
  var stat = '共 ' + list.length + ' 份 · ' + fmtKB(sumKB(list));
  if(list.length){
    stat += ' · 行数 ' + sumRows(list).toLocaleString('zh-CN');
    var kb = kindBreak(list);
    if(kb.length === 1){
      stat += ' · 合计(元) ¥' + money(kb[0].total);
    } else if(kb.length > 1){
      stat += ' · 合计(元)：' + kb.map(function(x){ return x.label + ' ¥' + money(x.total); }).join(' / ');
    }
  }
  if(list.length !== ALL.length) stat += '（全部 ' + ALL.length + ' 份）';
  $('cgStat').textContent = stat;
  if(!list.length){
    $('cgBody').innerHTML = '<div class="card"><p class="hint">没有匹配的缓存：换个类型或清空搜索试试。</p></div>';
    return;
  }
  $('cgBody').innerHTML = (VIEW === 'acct')
    ? byAcct(list)
    : byTime(list, KIND === 'all');
}
function syncTabs(){
  var nodes = document.querySelectorAll('#cgKinds [data-kind]');
  for(var i=0;i<nodes.length;i++){
    nodes[i].className = 'tab' + (nodes[i].getAttribute('data-kind') === KIND ? ' active' : '');
  }
}
function openCache(d){
  var base = HREF[d.kind] || '/';
  var qs = new URLSearchParams({start: d.start, end: d.end});
  if(d.kind === 'industry') qs.set('accounts', d.account || 'all');
  else qs.set('account', d.kind === 'profit' ? 'all' : (d.account || 'all'));
  window.location = base + '?' + qs.toString();
}
function delCache(d){
  var tip = '删除「' + (LABEL[d.kind] || d.kind) + '」' + (d.account || '') + ' '
    + d.start + ' ~ ' + d.end + ' 的本地缓存？\n删掉后下次查询会重新请求京东接口。';
  if(!confirm(tip)) return;
  var qs = new URLSearchParams({kind: d.kind, account: d.account || '',
                                start: d.start, end: d.end, file: d.file || ''});
  fetch('/api/cache/delete?' + qs.toString(), {method:'POST'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      $('cgMsg').textContent = (j.ok && (j.deleted||[]).length)
        ? ('已删除：' + j.deleted.join('、')) : (j.error || '删除失败');
      load();
    }).catch(function(e){ $('cgMsg').textContent = '删除失败：' + e; });
}
function load(){
  fetch('/api/cache/list').then(function(r){ return r.json(); }).then(function(j){
    if(!j.ok){ $('cgMsg').textContent = '读取缓存清单失败' + (j.error ? '：' + j.error : ''); return; }
    ALL = j.entries || [];
    var parts = [];
    ['cps','spend','profit','industry','cashflow'].forEach(function(k){
      var n = (j.counts || {})[k] || 0;
      if(n) parts.push((LABEL[k] || k) + ' ' + n + ' 份');
    });
    $('cgMsg').textContent = parts.length
      ? ('当前：' + parts.join(' · ') + '；删除后下次查询会重新请求京东接口。')
      : '还没有任何缓存，去花费/利润/分析报表页查询一次就会存下来。';
    render();
  }).catch(function(e){ $('cgMsg').textContent = '读取缓存清单失败：' + e; });
}
function kind(k){ KIND = k; syncTabs(); render(); }
function view(v){
  VIEW = (v === 'acct') ? 'acct' : 'time';
  $('cgVTime').className = 'tab' + (VIEW === 'time' ? ' active' : '');
  $('cgVAcc').className = 'tab' + (VIEW === 'acct' ? ' active' : '');
  render();
}
function search(){ Q = ($('cgQ').value || '').trim().toLowerCase(); render(); }
window.CG = {kind: kind, view: view, search: search, load: load};
document.getElementById('cgBody').addEventListener('click', function(ev){
  var b = ev.target.closest ? ev.target.closest('button[data-act]') : null;
  if(!b) return;
  var d = {kind: b.getAttribute('data-kind'), account: b.getAttribute('data-acc') || '',
           start: b.getAttribute('data-s'), end: b.getAttribute('data-e'),
           file: b.getAttribute('data-file') || ''};
  if(b.getAttribute('data-act') === 'open') openCache(d); else delCache(d);
});
load();
})();
"""


@app.get("/api/cache/list")
def api_cache_list():
    """各类缓存合成一张清单：花费两份 + 利润 + 行业大盘 + 广告费流水，条目自带 kind。"""
    entries: list[dict] = []
    for en in _paycomm.cache_entries():
        en["kind"] = "cps"
        entries.append(en)
    for en in _paycomm_spend.cache_entries():
        en["kind"] = "spend"
        entries.append(en)
    for en in profit.cache_entries():
        en["kind"] = "profit"
        entries.append(en)
    for en in industry.cache_entries():
        en["kind"] = "industry"
        entries.append(en)
    for en in cashflow.cache_entries():
        en["kind"] = "cashflow"
        entries.append(en)
    for en in mc_compete.cache_entries():
        en["kind"] = "mc_compete"
        entries.append(en)
    counts = {"cps": 0, "spend": 0, "profit": 0, "industry": 0, "cashflow": 0, "mc_compete": 0}
    for en in entries:
        en["kindLabel"] = CACHE_LABELS.get(en["kind"], en["kind"])
        counts[en["kind"]] = counts.get(en["kind"], 0) + 1
    entries.sort(key=lambda e: e.get("savedAt") or "", reverse=True)
    return {"ok": True, "entries": entries, "count": len(entries), "counts": counts,
            "totalKB": round(sum(float(e.get("sizeKB") or 0) for e in entries), 1)}


@app.post("/api/cache/delete")
def api_cache_delete(kind: str = "", account: str = "", start: str = "",
                     end: str = "", file: str = ""):
    if kind == "cps":
        return _paycomm.delete_cache(account, start, end)
    if kind == "spend":
        return _paycomm_spend.delete_cache(account, start, end)
    if kind == "profit":
        return profit.delete_cache(start, end, file=file)
    if kind == "industry":
        return industry.delete_cache(account, start, end)
    if kind == "cashflow":
        return cashflow.delete_cache(account, start, end)
    if kind == "mc_compete":
        return mc_compete.delete_cache(account, start, end, file=file)
    return {"ok": False,
            "error": "未知的缓存类型（kind 只能是 cps / spend / profit / industry / cashflow / mc_compete）"}


@app.get("/cache", response_class=HTMLResponse)
def cache_page(request: Request):
    """本地缓存管理（二级页）：按时间 / 按账号两种视图，可搜索、可删。"""
    kind = request.query_params.get("kind") or "all"
    if kind not in CACHE_LABELS:
        kind = "all"
    tabs = "".join(
        f'<button type="button" class="tab{" active" if k == kind else ""}" '
        f'data-kind="{k}" onclick="CG.kind(\'{k}\')">{lab}</button>'
        for k, lab in CACHE_KINDS)
    init = {"kind": kind, "labels": CACHE_LABELS, "href": CACHE_HREF}
    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>本地缓存管理 · 京东广告运营</title>
<style>{DASH_CSS}</style><style>{report2.UI_CSS}</style><style>{PAYCOMM_CSS}</style>
<style>{CACHE_CSS}</style>
</head><body>
{report2.navtop("/cache")}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}缓存</div>
  <h1>本地缓存管理</h1>
  <div class="metaline">
    <span>一次抓取 = 一份文件（<code>{_e(str(settings.DATA_DIR))}/reports/</code>）</span><span class="dot"></span>
    <span>不自动过期，删除由你决定</span><span class="dot"></span>
    <span>旧格式 / 口径过期的缓存不会被命中</span>
  </div>
  <div class="actions">
    <a class="btn ghost mini" href="/paycomm">CPS 花费 →</a>
    <a class="btn ghost mini" href="/paycomm/spend">京准通花费 →</a>
    <a class="btn ghost mini" href="/profit">月度利润 →</a>
    <a class="btn ghost mini" href="/report">行业大盘（报表页签）</a>
    <a class="btn ghost mini" href="/cashflow">广告费流水 →</a>
  </div>
</div></header>
<div class="wrap">

<div class="card">
  <div class="toolbar">
    <span class="tabs" id="cgKinds">{tabs}</span>
    <span class="tabs" style="margin-left:16px">
      <button type="button" class="tab active" id="cgVTime" onclick="CG.view('time')">按时间</button>
      <button type="button" class="tab" id="cgVAcc" onclick="CG.view('acct')">按账号</button>
    </span>
    <input id="cgQ" placeholder="搜索账号 / 区间 / 类型…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="CG.search()"
           style="min-width:240px;padding:7px 10px;border-radius:8px;border:1px solid var(--line);margin-left:16px">
    <span class="hint" id="cgStat" style="margin-left:auto"></span>
  </div>
  <div class="hint" id="cgMsg" style="min-height:20px">读取缓存清单…</div>
</div>

<div id="cgBody" style="margin-top:18px"></div>

<div class="note" style="margin-top:18px">
  <p><b>CPS 花费 / 京准通花费</b>：每个「账号 + 区间」一份，点「查看」会带着区间跳到对应页面并直接命中这份缓存。</p>
  <p><b>月度利润</b>：每个区间一份，里面同时装各账号的表；切账号不用重算。口径版本升级后旧文件不再命中，标「口径过期」的可以删掉。</p>
  <p>删除只影响本地文件，京东侧数据不受影响；下次查询会重新抓取一次。</p>
</div>

</div>
<script>window.CACHE_INIT = {json.dumps(init, ensure_ascii=False)};</script>
<script>{CACHE_JS}</script>
</body></html>""")


# ================================================================ 广告费流水
# 数据在 jd_roi/cashflow.py：逐账号抓「账户中心 → 财务记录」的充值/消费/分配/冻结，
# 这里只做页面与接口。页面查询时按天拼接本地缓存（不发请求）；「抓取」只补缓存里
# 缺的日期，缓存清单统一在 /cache 页看。
CASHFLOW_CSS = """
.cfkpi{margin:14px 0 4px}
.cfchart{background:var(--canvas);border:1px solid var(--hair);border-radius:var(--r-md);
  padding:10px 14px 4px;margin-bottom:14px}
.cfchd{display:flex;justify-content:space-between;align-items:center;font-size:13px;
  color:var(--body);margin-bottom:2px}
.cfchd b{font-weight:600}
.cfchd span{color:var(--muted2);font-size:12px}
.cfchd i{display:inline-block;width:10px;height:10px;border-radius:2px;
  margin:0 3px 0 10px;vertical-align:-1px}
.cfchd i.g{background:#2E9E5B}.cfchd i.r{background:#D64545}
.cfchart text.ax{font-size:11px;fill:#9d968b}
.cfchart text.v{font-size:9.5px}
.cfchart text.gv{fill:#2E9E5B}.cfchart text.rv{fill:#D64545}
.cfchart text.empty{fill:#bdb6aa;font-size:12px}
table.cftable{width:100%;border-collapse:collapse;font-size:12.5px}
table.cftable th{background:var(--soft);color:var(--muted);font-weight:600;text-align:right;
  padding:7px 10px;border-bottom:1px solid var(--hair);white-space:nowrap}
table.cftable th:first-child,table.cftable td:first-child{text-align:left}
table.cftable td{padding:6px 10px;border-bottom:1px solid var(--hair2);text-align:right;
  font-variant-numeric:tabular-nums}
table.cftable tbody tr:hover td{background:#fbf8f3}
table.cftable td.dim{color:var(--muted2)}
table.cftable tfoot td{font-weight:600;background:var(--soft);border-top:1px solid var(--hair)}
.cfscroll{max-height:620px;overflow:auto;border:1px solid var(--hair);border-radius:var(--r-md)}
.cfscroll thead th{position:sticky;top:0;z-index:2}
.cfwarn{color:var(--amberink);background:var(--amberbg);border-radius:8px;padding:8px 12px;
  font-size:12.5px;margin:10px 0}
table.cftable tr.cfgrp td{background:#f7f4ee;font-weight:600;border-top:1px solid var(--hair)}
table.cftable tr.cfgrp:hover td{background:#f2eee6}
table.cftable tr.cfsub td{color:var(--body);font-size:12px}
table.cftable tr.cfsub td:first-child{padding-left:24px}
.cftree{color:var(--muted2);margin-right:4px;font-weight:400}
.cftag{display:inline-block;font-size:10.5px;font-weight:500;line-height:1.2;
  padding:1px 6px;border-radius:999px;margin-left:6px;vertical-align:1px;white-space:nowrap}
.cftag.g{background:#e5effa;color:#1f4e79}
.cftag.s{background:#f1ece4;color:#6e6559}
.cftag.m{background:#eaf4ee;color:#2e7d4b}
.cfsubtxt{display:block;font-size:11px;font-weight:400;color:var(--muted2);line-height:1.35;margin-top:1px}
.cfbad{color:var(--redink);font-weight:700}
.cfgap{display:inline-block;font-size:11px;font-weight:500;color:var(--amberink);
  background:var(--amberbg);border-radius:6px;padding:1px 6px;margin-left:4px;white-space:nowrap}
.cfgap-inline{color:var(--amberink);font-weight:600}
"""

CASHFLOW_JS = r"""
(function(){
function $(id){ return document.getElementById(id); }
function msg(s, bad){ var el=$('cfMsg'); if(!el) return; el.textContent=s||'';
  el.style.color = bad ? 'var(--redink)' : 'var(--muted)'; }
function poll(){
  fetch('/api/cashflow/status').then(function(r){return r.json();}).then(function(j){
    if(j.running){
      msg('抓取中 ' + (j.done||0) + '/' + (j.total||0) + '　' + (j.account||'') +
          '　' + (j.message||''));
      setTimeout(poll, 2500);
    } else if(j.error){
      msg('失败：' + j.error, true);
      var b=$('cfRun'); if(b) b.disabled=false;
    } else if(j.finishedAt){
      msg((j.message||'完成') + '，正在刷新页面…');
      setTimeout(function(){ location.reload(); }, 900);
    }
  }).catch(function(){ setTimeout(poll, 4000); });
}
window.CFRUN = function(){
  var bEl = $('cfStart'), eEl = $('cfEnd'), btn = $('cfRun');
  var b = (bEl && bEl.value) || '', e = (eEl && eEl.value) || '';
  if(!b || !e){ msg('请先选好起止日期', true); return; }
  if(b > e){ msg('结束日不能早于开始日', true); return; }
  if(btn) btn.disabled = true;
  msg('已提交（' + b + ' ~ ' + e + '），等待浏览器登录态…');
  fetch('/api/cashflow/run?start=' + encodeURIComponent(b) + '&end=' + encodeURIComponent(e),
        {method:'POST'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){ msg(j.error || '启动失败', true); if(btn) btn.disabled=false; return; }
      if(j.nothing){
        msg(j.message || '该区间每一天都有缓存，无需补抓');
        if(btn) btn.disabled=false;
        return;
      }
      poll();
    })
    .catch(function(e2){ msg('启动失败：' + e2, true); if(btn) btn.disabled=false; });
};
/* 快捷区间：改完日期直接把页面带到该区间（有缓存就秒开） */
window.CFSET = function(days){
  var e = new Date(), s = new Date();
  s.setDate(e.getDate() - (days - 1));
  function iso(d){ return d.getFullYear() + '-' + String(d.getMonth()+1).padStart(2,'0')
    + '-' + String(d.getDate()).padStart(2,'0'); }
  location.href = '/cashflow?start=' + iso(s) + '&end=' + iso(e);
};
window.CFSPAN = function(b, e){
  location.href = '/cashflow?start=' + b + '&end=' + e;
};
/* 查询：按输入框里的区间重新拼缓存（不发请求） */
window.CFQUERY = function(){
  var bEl = $('cfStart'), eEl = $('cfEnd');
  var b = (bEl && bEl.value) || '', e = (eEl && eEl.value) || '';
  if(!b || !e){ msg('请先选好起止日期', true); return; }
  if(b > e){ msg('结束日不能早于开始日', true); return; }
  location.href = '/cashflow?start=' + b + '&end=' + e;
};
if(window.CF_RUNNING) poll();
})();
"""


def _cf_money(v) -> str:
    try:
        return f"{float(v):,.2f}"
    except (TypeError, ValueError):
        return "—"


@app.get("/cashflow", response_class=HTMLResponse)
def cashflow_page(request: Request):
    """广告费流水：余额、充值/消费柱状图、每日流水（读本地缓存，不触发抓取）。

    区间由 URL 的 start/end 决定，默认近 30 天；各账号的缓存分片按天拼接，
    所以查任意区间都能出结果；「抓取」只补缓存里缺的日期。
    """
    q = request.query_params
    d_begin, d_end = cashflow.default_range(30)
    begin = q.get("start") or d_begin
    end = q.get("end") or d_end
    snap = cashflow.snapshot(begin, end)
    begin, end = snap.get("begin") or begin, snap.get("end") or end
    st = _cashflow.status()
    running = bool(st.get("running"))
    # 「上月」快捷区间（与其它页的日历口径一致）
    first = _today().replace(day=1)
    lm_end_d = first - dt.timedelta(days=1)
    lm_start, lm_end = lm_end_d.replace(day=1).isoformat(), lm_end_d.isoformat()

    gap_days = int(snap.get("gapDays") or 0)
    gap_txt = ""
    if gap_days:
        gr = snap.get("gapRange") or []
        gap_txt = (f"{_e(gr[0])} ~ {_e(gr[1])}" if len(gr) == 2 and gr[0] != gr[1]
                   else _e(gr[0]) if gr else "")

    if snap.get("empty"):
        lack = f"还缺 {gap_days} 天数据" if gap_days else "这个区间还没抓过"
        meta = (f"<span>{begin} ~ {end}</span><span class='dot'></span>"
                f"<span>{lack}</span>")
        kpis = ""
        body = ('<div class="card"><p class="hint">该区间还没有流水数据。点右上角「抓取」，'
                f'只补缓存里缺的日期（{begin} ~ {end}），已有的日期不会重抓。</p>'
                '<p class="hint">缓存清单（区间 / 大小 / 删除）都在「缓存」页。</p></div>')
    else:
        accs = snap["accounts"]
        begin, end = snap["begin"], snap["end"]
        totals = snap["totals"]
        groups = snap.get("groups") or []
        day_avg = totals.get("day_avg") or 0.0
        cover = totals.get("cover_days")
        rec_gap = totals.get("reconcile_gap") or 0.0
        gap_kpi = (f' · <span class="cfgap-inline" title="末笔结余 − (期初 + 充值 − 消费)，非 0 通常表示缺未结算日缓存">'
                   f'对账差额 {rec_gap:+,.2f}</span>' if rec_gap else "")
        meta = (f"<span>{begin} ~ {end}</span><span class='dot'></span>"
                f"<span>抓取于 {snap['fetched_at'][:16].replace('T', ' ')}</span>"
                f"<span class='dot'></span><span>来源：京准通 → 账户中心 → 财务记录</span>"
                + (f"<span class='dot'></span><span>还缺 {gap_days} 天</span>"
                   if gap_days else ""))
        kpis = (
            '<div class="grid g4 cfkpi">'
            f'<div class="kpi"><div class="lbl">可用余额合计</div>'
            f'<div class="val">¥ {_cf_money(totals["cash"])}</div>'
            f'<div class="sub">资金户昨结总余 {_cf_money(totals.get("settled"))} · 期初 {_cf_money(totals["begin"])}</div></div>'
            f'<div class="kpi"><div class="lbl">区间充值（去重）</div>'
            f'<div class="val">¥ {_cf_money(totals["recharge"])}</div>'
            f'<div class="sub">{totals.get("recharge_groups", 0)} 个资金户有外部充值</div></div>'
            f'<div class="kpi"><div class="lbl">区间消费（去重）</div>'
            f'<div class="val">¥ {_cf_money(totals["consume"])}</div>'
            f'<div class="sub">日均 {_cf_money(day_avg)}{gap_kpi}</div></div>'
            f'<div class="kpi"><div class="lbl">余额可撑</div>'
            f'<div class="val">{cover if cover is not None else "—"} 天</div>'
            f'<div class="sub">按去重后合计日均消耗估算</div></div>'
            '</div>')

        def _cover_cell(cv) -> str:
            if cv is None:
                return '<td class="dim">—</td>'
            cls = ' class="cfbad"' if cv < 2 else ""
            return f'<td{cls}>{cv:g} 天</td>'

        def _gap_chip(gap) -> str:
            if not gap:
                return ""
            return (f'<span class="cfgap" title="对账差额 = 末笔结余 − (期初 + 充值 − 消费)，'
                    f'通常因为区间内缺少某天未结算记录">差额 {gap:+,.2f}</span>')

        # 账号汇总表（按商家资金户分组，合计严格去重）
        rows = []
        for g in groups:
            if g["kind"] == "group":
                p = g["parent"]
                p_settled = (f'<span class="cfsubtxt">昨结总余 {_cf_money(p["settled_balance"])}</span>'
                             if p.get("settled_balance") is not None else "")
                p_note = _e(p["begin_from"]) + _gap_chip(p.get("reconcile_gap"))
                rows.append(
                    f'<tr class="cfgrp">'
                    f'<td><b>{_e(p["label"])}</b><span class="cftag g">资金户</span></td>'
                    f'<td class="dim">{p["account_id"]}</td>'
                    f'<td>{_cf_money(p.get("group_cash_balance", p["cash_balance"]))}{p_settled}</td>'
                    f'<td>{_cf_money(p["begin_balance"])}</td>'
                    f'<td>{_cf_money(p["recharge_sum"])}</td>'
                    f'<td>{_cf_money(p["consume_sum"])}</td>'
                    f'<td>{_cf_money(p["day_avg"])}</td>'
                    f'{_cover_cell(p.get("group_cover_days"))}'
                    f'<td class="dim">{p_note}</td></tr>')

                sl = p["self_slice"]
                sl_other = sl.get("other_pins") or []
                if sl_other:
                    sl_note = (f'含未接入子号：{_e("、".join(sl_other))}'
                               f'<span class="cfsubtxt">划入 +{sl["other_alloc"]:,.2f}（不单算可撑）</span>')
                else:
                    sl_note = '资金户总消耗 − 已接入子号'
                sl_alloc = (_cf_money(sl["alloc_net"]) if p.get("has_merchant_assign") else "—")
                rows.append(
                    f'<tr class="cfsub">'
                    f'<td><span class="cftree">└</span>{_e(sl["label"])}<span class="cftag m">主投</span></td>'
                    f'<td class="dim">{sl["account_id"]}</td>'
                    f'<td>{_cf_money(sl["cash_balance"])}</td>'
                    f'<td>{_cf_money(sl["begin_balance"]) if sl.get("begin_balance") is not None else "—"}</td>'
                    f'<td class="dim">{sl_alloc}</td>'
                    f'<td>{_cf_money(sl["consume_sum"])}</td>'
                    f'<td>{_cf_money(sl["day_avg"])}</td>'
                    f'{_cover_cell(sl.get("cover_days"))}'
                    f'<td class="dim">{sl_note}</td></tr>')

                for c in g["children"]:
                    dr = c.get("direct_recharge") or 0.0
                    c_in = (_cf_money(c.get("alloc_net"))
                            if (c.get("has_merchant_assign") or c.get("alloc_net"))
                            else _cf_money(c["recharge_sum"]))
                    if dr:
                        c_in += f'<span class="cfsubtxt">含直充 {_cf_money(dr)}</span>'
                    rows.append(
                        f'<tr class="cfsub">'
                        f'<td><span class="cftree">└</span>{_e(c["label"])}<span class="cftag s">子号</span></td>'
                        f'<td class="dim">{c["account_id"]}</td>'
                        f'<td>{_cf_money(c["cash_balance"])}</td>'
                        f'<td>{_cf_money(c["begin_balance"])}</td>'
                        f'<td>{c_in}</td>'
                        f'<td>{_cf_money(c["consume_sum"])}</td>'
                        f'<td>{_cf_money(c["day_avg"])}</td>'
                        f'{_cover_cell(c.get("cover_days"))}'
                        f'<td class="dim">{_e(c["begin_from"])}</td></tr>')
            else:
                a = g["account"]
                a_note = _e(a["begin_from"]) + _gap_chip(a.get("reconcile_gap"))
                rows.append(
                    f'<tr><td><b>{_e(a["label"])}</b></td>'
                    f'<td class="dim">{a["account_id"]}</td>'
                    f'<td>{_cf_money(a["cash_balance"])}</td>'
                    f'<td>{_cf_money(a["begin_balance"])}</td>'
                    f'<td>{_cf_money(a["recharge_sum"])}</td>'
                    f'<td>{_cf_money(a["consume_sum"])}</td>'
                    f'<td>{_cf_money(a["day_avg"])}</td>'
                    f'{_cover_cell(a.get("cover_days"))}'
                    f'<td class="dim">{a_note}</td></tr>')

        tfoot_gap = _gap_chip(rec_gap)
        tfoot = (
            f'<tfoot><tr><td><b>全公司合计（去重）</b></td><td class="dim"></td>'
            f'<td><b>{_cf_money(totals["cash"])}</b></td>'
            f'<td><b>{_cf_money(totals["begin"])}</b></td>'
            f'<td><b>{_cf_money(totals["recharge"])}</b></td>'
            f'<td><b>{_cf_money(totals["consume"])}</b></td>'
            f'<td><b>{_cf_money(day_avg)}</b></td>'
            f'<td><b>{"—" if cover is None else f"{cover:g} 天"}</b></td>'
            f'<td class="dim">仅汇总顶层资金户{tfoot_gap}</td></tr></tfoot>')
        table = (
            '<div class="card"><h2>账号汇总 <span class="tagline">按商家资金户分组 · 合计已去重</span></h2>'
            '<div style="overflow:auto"><table class="cftable"><thead><tr>'
            '<th>账号 / 资金户</th><th>账户ID</th><th>当前可用余额</th><th>区间期初</th>'
            '<th>外部充值 / 划入</th><th>区间消费</th><th>日均消费</th><th>可撑</th>'
            '<th>期初 / 对账口径</th></tr></thead><tbody>' + "".join(rows) + '</tbody>'
            + tfoot + '</table></div>'
            '<p class="hint"><b>资金户</b>汇总行已包含全部子账号充值与消费，'
            '底部合计<b>只汇总资金户与独立账号</b>，绝不重复扣减；'
            '子号行「外部充值 / 划入」列显示来自商家账户的净划入金额。'
            '可撑 = 可用余额 ÷ 日均消费，<b>不足 2 天标红提示补钱</b>。</p></div>')

        # 柱状图
        charts = ('<div class="card"><h2>充值 / 划入 vs 消费 <span class="tagline">绿上红下 · 上下各自独立刻度 · 总图已去重</span></h2>'
                  '<p class="hint">总图与资金户绿柱为外部充值到账，子账号绿柱为商家账户划入；'
                  '红色向下是当日广告消耗。上下两块刻度独立，两向柱高不能直接比（左侧数字是各自的满格值）。'
                  '鼠标悬停柱子可看精确金额。</p>'
                  + cashflow.charts_html(snap) + '</div>')

        # 每日消费（按去重拆分列展示，横向相加 == 当日去重总消费）
        dates = cashflow.date_list(begin, end)
        ds = snap.get("daily_split") or {"columns": [], "by_day": {}, "totals": {}}
        ds_cols = ds.get("columns") or []
        ds_by_day = ds.get("by_day") or {}
        ds_totals = ds.get("totals") or {}
        head = "".join(f"<th>{_e(col['label'])}</th>" for col in ds_cols)
        drows = []
        for d in reversed(dates):
            tot = ds_totals.get(d) or 0.0
            if not tot:
                continue
            rmap = ds_by_day.get(d) or {}
            cells = "".join(
                (f"<td>{_cf_money(rmap.get(col['key']) or 0)}</td>"
                 if (rmap.get(col['key']) or 0) else '<td class="dim">—</td>')
                for col in ds_cols)
            drows.append(f"<tr><td>{d}</td>{cells}<td><b>{_cf_money(tot)}</b></td></tr>")
        daily_table = (
            '<div class="card"><h2>每日消费 <span class="tagline">按消耗日归属 · 主投已扣减子号</span></h2>'
            '<div class="cfscroll"><table class="cftable"><thead><tr>'
            f'<th>日期</th>{head}<th>合计（去重）</th></tr></thead><tbody>'
            + "".join(drows) + '</tbody></table></div>'
            '<p class="hint">每一列互不重叠，横向相加精确等于当日去重总消耗。'
            '次日 08:45 左右批量扣款，逐笔明细（充值/分配/冻结）在导出的 Excel 里。</p></div>')

        body = kpis + table + charts + daily_table
        if gap_days:
            body = (f'<div class="cfwarn">本区间还缺 {gap_days} 天缓存'
                    f'（{gap_txt}），点「抓取」只补这些天，已有日期不会重抓。</div>' + body)

    run_hint = f'<span id="cfMsg" style="font-size:12px;color:var(--muted)">{"抓取中…" if running else ""}</span>'
    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>广告费流水 · 京东广告运营</title>
<style>{DASH_CSS}</style><style>{report2.UI_CSS}</style><style>{CASHFLOW_CSS}</style>
</head><body>
{report2.navtop("/cashflow")}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}财务</div>
  <h1>广告费流水</h1>
  <div class="metaline">{meta}</div>
  <div class="actions">
    <label style="font-size:12px;color:var(--muted)">起
      <input id="cfStart" type="date" value="{begin}"
             style="padding:6px 9px;border-radius:8px;border:1px solid var(--line)"></label>
    <label style="font-size:12px;color:var(--muted)">止
      <input id="cfEnd" type="date" value="{end}"
             style="padding:6px 9px;border-radius:8px;border:1px solid var(--line)"></label>
    <button class="btn ghost mini" onclick="CFSET(7)">近7天</button>
    <button class="btn ghost mini" onclick="CFSET(30)">近30天</button>
    <button class="btn ghost mini" onclick="CFSPAN('{lm_start}','{lm_end}')">上月</button>
    <button class="btn" id="cfRun" onclick="CFRUN()" {"disabled" if running else ""}
            title="只补缓存里缺的日期，已有的日期不重抓">抓取</button>
    <a class="btn ghost mini" href="/api/cashflow/export?start={begin}&end={end}">导出 Excel</a>
    <button class="btn ghost mini" onclick="CFQUERY()"
            title="用已有缓存拼接出这个区间，不发请求">查询</button>
    <a class="btn ghost mini" href="/cache?kind=cashflow">缓存管理 →</a>
    <a class="btn ghost mini" href="/paycomm/spend">京准通花费 →</a>
    {run_hint}
  </div>
</div></header>
<div class="wrap">
{body}
<div class="note" style="margin-top:18px">
  <p><b>1. 主子账号去重</b>：京准通主账号（如梓云茶、蛇吞象水果）的「财务记录」已包含下属全部子账号的充值与消费；
  本页按<b>商家资金户</b>分层展示，全公司合计只统计资金户与独立账号，每日消费列的主投余量已扣除已接入子号，避免重复扣减。</p>
  <p><b>2. 期初与对账差额</b>：资金户总账按「首笔已结算结余」推算真实期初，不再用末笔结余反推掩盖缺口；
  <b>对账差额 = 末笔结余 − (期初 + 充值 − 消费)</b>，非 0 通常表示区间内缺少某个未结算日的缓存。</p>
  <p><b>3. 子账号划入口径</b>：接口不返回子账号结余，子账号按「商家账户 ↔ 该子号」的净划入倒推期初并滚算结余
  （排除 <code>pin ↔ 京东联盟专用账户</code> 的内部口袋挪动）。</p>
  <p><b>4. 缓存拼接</b>：查询任意区间都会用已有缓存按天拼接，不发请求；「抓取」只补缺失日期，
  且抓取当天尚未次日结算的日子会自动标为待补抓。如需强制刷新可去「缓存」页删除对应区间。</p>
</div>
</div>
<script>window.CF_RUNNING = {"true" if running else "false"};</script>
<script>{CASHFLOW_JS}</script>
</body></html>""")


@app.post("/api/cashflow/run")
def api_cashflow_run(start: str = "", end: str = "", days: int = 0):
    """起后台任务抓财务流水（逐账号，约 2~4 分钟）。

    start/end 为 YYYY-MM-DD；只给 days 时按「含今天往前 N 天」换算（兼容老链接）。
    """
    if not (start and end):
        start, end = cashflow.default_range(days or 30)
    return _cashflow.start(start, end)


@app.get("/api/cashflow/status")
def api_cashflow_status():
    return _cashflow.status()


@app.get("/api/cashflow/export")
def api_cashflow_export(start: str = "", end: str = ""):
    """导出与页面同口径的 Excel（汇总/每日/明细/口径/柱状图）。"""
    snap = cashflow.snapshot(start, end)
    if not snap.get("ok"):
        return JSONResponse({"ok": False, "error": "还没有数据，请先抓取一次"}, status_code=404)
    data = cashflow.xlsx_bytes(snap["accounts"], snap["daily"], snap["begin"], snap["end"], snap=snap)
    from urllib.parse import quote
    fname = f"账号广告费流水表_{snap['begin']}_{snap['end']}.xlsx"
    disp = f"attachment; filename=\"cashflow.xlsx\"; filename*=UTF-8''{quote(fname)}"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": disp, "Cache-Control": "no-store"})


# ================================================================ 月度利润分析
# 商智成交件数 × ERP 到手结算价 / 毛利每件，再扣 CPS 与京准通花费 → 净利。
# 取数与计算在 jd_roi/profit.py，这里只做页面与接口。
PROFIT_WEB_KEYS = ["qty", "net", "netRate", "szAmt", "frontPrice", "supply",
                   "arrival", "grossPerOrder", "gross", "cpsCost", "jztCost"]

PROFIT_KPIS = [
    {"label": "SKU 数", "key": None, "type": "int"},
    {"label": "成交件数", "key": "qty", "type": "int"},
    {"label": "商智成交金额", "key": "szAmt", "type": "money", "sub": "商智商品明细 成交金额（消费者实付）"},
    {"label": "到手金额", "key": "arrival", "type": "money", "sub": "件数 × ERP 到手结算价"},
    {"label": "毛利", "key": "gross", "type": "money", "sub": "件数 × 毛利/件（未扣广告）"},
    {"label": "CPS 花费", "key": "cpsCost", "type": "money"},
    {"label": "京准通花费", "key": "jztCost", "type": "money"},
    {"label": "净利", "key": "net", "type": "money", "subKind": "netRate"},
]

PROFIT_JS = r"""
(function(){
var INIT = window.PC_INIT || {};
var API = INIT.api || '/api/profit';
var FIELDS = INIT.fields || [];
var WEB = INIT.webKeys || [];
var KPIS = INIT.kpis || [];
var RATIO = INIT.ratioKeys || [];
var LBL = {}, TYP = {};
FIELDS.forEach(function(f){ LBL[f[0]] = f[1]; TYP[f[0]] = f[2]; });
var DIM = 'sku', JOB = null, ROWS = [], TOTALS = {}, DATA = {}, SORT = {k:'gross', d:-1}, TIMER = null;
var SCOPE = 'all';   // 'all' = 全部商品（默认，含未投放）；'spend' = 仅投放 SKU
var FAILS = 0;

function $(id){ return document.getElementById(id); }
function esc(s){ return String(s==null?'':s).replace(/[&<>"']/g, function(c){
  return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]; }); }
function num(v){ if(v===null||v===undefined||v==='') return null; var n=Number(v); return isNaN(n)?null:n; }
function fmt(v,t){ var n=num(v); if(n===null) return '—';
  if(t==='int') return n.toLocaleString('zh-CN');
  return n.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2}); }
function msg(s,kind){ var el=$('pfMsg'); if(!el) return; el.textContent=s||'';
  el.style.color = kind==='bad' ? 'var(--red)' : (kind==='ok' ? 'var(--greenink)' : 'var(--muted)'); }
function kpi(lbl,val,sub){ return '<div class="kpi"><div class="lbl">'+esc(lbl)+'</div><div class="val">'+val+'</div>'
  + (sub?'<div class="sub">'+esc(sub)+'</div>':'') + '</div>'; }
function cols(){ return (DIM==='cat') ? WEB.filter(function(k){ return RATIO.indexOf(k)<0; }) : WEB; }
var SN_BRANDS = ['京鲜生', '京地达', '沛沛佳'];
function shortName(raw){
  var s = String(raw == null ? '' : raw).trim();
  if(!s) return '';
  var brand = '', rest = s, i;
  for(i = 0; i < SN_BRANDS.length; i++){
    if(rest.indexOf(SN_BRANDS[i]) === 0){
      brand = SN_BRANDS[i]; rest = rest.slice(brand.length); break;
    }
  }
  rest = rest.replace(/^[\s·•]*(?:精选|甄选|惠选)[\s·•]*/, '');
  var specs = [], singleSpecs = [];
  function grabSingle(_, v){
    var val = String(v || '').replace(/\s+/g, '').replace(/克/g, 'g').replace(/起$/g, '+');
    if(val && singleSpecs.indexOf(val) < 0) singleSpecs.push(val);
    return ' ';
  }
  var masked = rest.replace(/(?:单果径?|果径|特大果|超大果|大果|中果|小果|果)\s*(\d+(?:\.\d+)?(?:\s*[-~]\s*\d+(?:\.\d+)?)?\s*(?:g|kg|克|cm|mm)[+起]?)/gi, grabSingle);
  masked = masked.replace(/(\d+(?:\.\d+)?\s*[-~]\s*\d+(?:\.\d+)?\s*(?:cm|mm|g|克)[+起]?)/gi, grabSingle);
  masked = masked.replace(/(\d+(?:\.\d+)?\s*(?:g|克|cm|mm)[+起])/gi, grabSingle);
  var mWt = masked.match(/(?:净重\s*)?(\d+(?:\.\d+)?\s*(?:斤|kg|g|克)(?:\s*[*×x]\s*\d+\s*(?:礼盒|盒|袋|包|罐|瓶)|\s*\/\s*[袋盒包])?)/i);
  if(mWt) specs.push(mWt[1].replace(/\s+/g, '').replace(/克/g, 'g'));
  var mCnt = masked.match(/(\d+\s*[粒个包])(?:装)?/);
  if(mCnt){
    var cval = mCnt[1].replace(/\s+/g, '');
    if((!mWt || /[粒个]$/.test(cval)) && specs.indexOf(cval) < 0) specs.push(cval);
  }
  for(i = 0; i < singleSpecs.length; i++){
    if(specs.indexOf(singleSpecs[i]) < 0) specs.push(singleSpecs[i]);
  }
  if(!singleSpecs.length){
    var mGrade = rest.match(/(特大果|超大果|大果|中果|小果|大片)/);
    if(mGrade) specs.push(mGrade[1]);
  }
  // 品牌之后、首个规格之前的文本才是商品名称，规格之后均为关键词不参与品名提取
  var headSrc = rest.replace(/^\s*1\/4\s*/, '');
  var cutIdx = headSrc.search(/(?:净重|单果径?|果径|特大果|超大果|大果|中果|小果|加冰|\d+(?:\.\d+)?\s*(?:斤|kg|g|克|粒|个|包|cm|mm))/i);
  var head = (cutIdx >= 0 ? headSrc.slice(0, cutIdx) : headSrc).trim();
  if(/\s/.test(head)) head = head.split(/\s+/)[0];
  head = head
    .replace(/^(?:云南昭通小草坝|云南西双版纳|西双版纳|云南版纳|云南高原|云南石屏|云南|山东|广西|东北|安徽|河南焦作|四川|福建|贵州)+/, '')
    .replace(/^(?:当季|新鲜|晒干|精选|甄选|惠选|老味珍珠|老味|速冻|冷冻|野生|原味)+/, '');
  if(head.charAt(0) === '鲜' && head.length >= 4) head = head.slice(1);
  if(head.charAt(0) === '干' && head.length >= 4 && head.indexOf('干货') !== 0) head = head.slice(1);
  head = head
    .replace(/(?:精选干货|油炸半成品|干货|精选|装)+$/, '')
    .replace(/^蒜(?=独头蒜)/, '')
    .replace(/(?:长杆西兰苔|清甜脆嫩).*$/, '');
  var prod = head.trim() || rest.trim().slice(0, 10);
  return [brand, prod].concat(specs).filter(Boolean).join(' ');
}
function accTip(r){
  var L = INIT.labels || {};
  function j(a){ return (a||[]).map(function(k){ return L[k] || k; }).join('、'); }
  var sale = j(r.accts), spend = j(r.spendAccts);
  var nm = r.itemName || '';
  if(!sale && !spend) return nm;
  return nm + ' ｜ 成交账号：' + (sale||'—') + ' ｜ 花费账号：' + (spend||'—');
}

function aggregate(list){
  var map = {}, order = [];
  list.forEach(function(r){
    var k = r.category || '未分类';
    var b = map[k];
    if(!b){ b = {category:k, __n:0}; cols().forEach(function(kk){ b[kk]=0; }); map[k]=b; order.push(k); }
    b.__n += 1;
    cols().forEach(function(kk){ var v = num(r[kk]); if(v!==null) b[kk]+=v; });
  });
  return order.map(function(k){
    var b = map[k];
    cols().forEach(function(kk){ b[kk] = Math.round(b[kk]*100)/100; });
    return b;
  });
}
function head(){
  var cat = (DIM==='cat');
  var h = cat
    ? '<tr><th class="l noSort st1 st-end" data-key="category">品类</th><th class="n noSort" data-key="__n">SKU数</th>'
    : '<tr><th class="l noSort st1" data-key="skuId">SKU</th><th class="l noSort st2" data-key="itemName">商品名称</th>';
  cols().forEach(function(k){
    var mark = SORT.k===k ? (SORT.d<0?' ↓':' ↑') : '';
    h += '<th class="n noSort" data-key="'+k+'">'+esc(LBL[k]||k)+mark+'</th>';
  });
  return h+'</tr>';
}
function rowsHtml(list){
  var cat = (DIM==='cat');
  if(!list.length) return '<tr><td colspan="'+(cols().length+2)+'" class="l">没有匹配的行</td></tr>';
  return list.map(function(r){
    var tds = cols().map(function(k){
      var hot = (k==='net') ? ' hot' : '';
      return '<td class="n'+hot+'">'+fmt(r[k],TYP[k])+'</td>';
    }).join('');
    if(cat){
      return '<tr><td class="l st1 st-end"><b>'+esc(r.category)+'</b></td><td class="n">'+r.__n+'</td>'+tds+'</tr>';
    }
    return '<tr><td class="l st1"><b>'+esc(r.skuId)+'</b></td>'
      + '<td class="l nm st2" title="'+esc(accTip(r))+'">'+esc(shortName(r.itemName)||r.itemName||'—')+'</td>'+tds+'</tr>';
  }).join('');
}
function footHtml(list, filtered){
  if(!list.length) return '';
  var cat = (DIM==='cat');
  var sum = {}, sumN = 0;
  var netWithArr = 0, arrTotal = 0, arrQty = 0;
  var frontAmt = 0, frontQty = 0, grossQty = 0;
  cols().forEach(function(k){ sum[k] = 0; });
  list.forEach(function(r){
    if(cat) sumN += (num(r.__n) || 0);
    var q = num(r.qty) || 0;
    var arr = num(r.arrival) || 0;
    var net = num(r.net);
    var fp = num(r.frontPrice);
    var gr = num(r.gross);
    if(arr > 0){
      arrTotal += arr;
      arrQty += q;
      if(net !== null) netWithArr += net;
    }
    if(fp !== null && q > 0){ frontAmt += fp * q; frontQty += q; }
    if(gr !== null && q > 0){ grossQty += q; }
    cols().forEach(function(k){
      if(RATIO.indexOf(k) < 0){
        var v = num(r[k]);
        if(v !== null) sum[k] += v;
      }
    });
  });
  var tds = cols().map(function(k){
    var hot = (k==='net') ? ' hot' : '';
    if(k === 'netRate'){
      var nr = arrTotal > 0 ? (netWithArr / arrTotal * 100) : null;
      return '<td class="n" title="有结算价 SKU 净利合计 ÷ 到手金额合计">' + fmt(nr, 'num') + '</td>';
    }
    if(k === 'frontPrice'){
      var avgFp = frontQty > 0 ? (frontAmt / frontQty) : null;
      return '<td class="n" title="按成交件数加权均价">' + fmt(avgFp, 'money') + '</td>';
    }
    if(k === 'supply'){
      var avgSp = arrQty > 0 ? (arrTotal / arrQty) : null;
      return '<td class="n" title="到手金额合计 ÷ 有结算价件数">' + fmt(avgSp, 'money') + '</td>';
    }
    if(k === 'grossPerOrder'){
      var avgGr = grossQty > 0 ? (sum.gross / grossQty) : null;
      return '<td class="n" title="毛利合计 ÷ 成交件数">' + fmt(avgGr, 'money') + '</td>';
    }
    return '<td class="n'+hot+'">' + fmt(sum[k], TYP[k]) + '</td>';
  }).join('');
  var cls = filtered ? ' class="filtered"' : '';
  var lbl = filtered ? '筛选合计' : '合计';
  if(cat){
    return '<tr'+cls+'><td class="l st1 st-end">'+lbl+'（'+list.length+' 个品类）</td>'
      + '<td class="n">'+fmt(sumN,'int')+'</td>'+tds+'</tr>';
  }
  return '<tr'+cls+'><td class="l st1">'+lbl+'</td>'
    + '<td class="l st2">'+(filtered ? ('匹配 '+list.length+' / '+ROWS.length+' 个 SKU') : ('共 '+list.length+' 个 SKU'))+'</td>'
    + tds + '</tr>';
}
function kpisHtml(list, filtered){
  var rows = list || ROWS;
  var out = '';
  var sNet = 0, sArr = 0, sGross = 0;
  rows.forEach(function(r){
    sNet += num(r.net) || 0;
    sArr += num(r.arrival) || 0;
    sGross += num(r.gross) || 0;
  });
  KPIS.forEach(function(k){
    var val, sub = k.sub || '';
    if(!k.key){
      val = rows.length.toLocaleString('zh-CN');
      if(filtered) sub = '当前筛选 ' + rows.length + ' 个 SKU';
    } else {
      var s = 0;
      rows.forEach(function(r){ s += num(r[k.key]) || 0; });
      val = (k.type==='int') ? fmt(s,'int') : ('¥' + fmt(s,'money'));
    }
    if(k.subKind === 'netRate'){
      var nr = filtered ? (sArr ? sNet / sArr * 100 : (sGross ? sNet / sGross * 100 : null)) : TOTALS.netRate;
      sub = nr !== null && nr !== undefined ? ('净利率 ' + fmt(nr,'num') + '%') : '净利 = 毛利 − 广告花费';
    }
    out += kpi(k.label, val, sub);
  });
  return out;
}
function _matchQ(text, q){
  if(!q) return true;
  var t = String(text||'').toLowerCase();
  var groups = String(q).split(/[：:]/);
  for(var g=0; g<groups.length; g++){
    var part = groups[g].trim();
    if(!part) continue;
    var words = part.split(/[；;]/).map(function(x){return x.trim().toLowerCase();}).filter(function(x){return x;});
    if(!words.length) continue;
    var hit = false;
    for(var w=0; w<words.length; w++){ if(t.indexOf(words[w])>=0){ hit=true; break; } }
    if(!hit) return false;
  }
  return true;
}
function render(){
  var cat = (DIM==='cat');
  var kw = ($('pfFilter').value||'').trim();
  var base = cat ? aggregate(ROWS) : ROWS;
  var list = base.filter(function(r){
    if(!kw) return true;
    if(cat) return _matchQ(r.category||'', kw);
    return _matchQ(String(r.skuId||'') + ' ' + String(r.itemName||'') + ' ' + String(r.category||''), kw);
  });
  list = list.slice().sort(function(a,b){
    var k = SORT.k;
    if(cat && (k==='skuId'||k==='itemName'||k==='category')){
      return String(a.category||'').localeCompare(String(b.category||''))*SORT.d;
    }
    if(k==='itemName') return String(a[k]||'').localeCompare(String(b[k]||''))*SORT.d;
    if(k==='skuId') return String(a.skuId).localeCompare(String(b.skuId))*SORT.d;
    var x = num(a[k]), y = num(b[k]);
    if(x===null) x = -1e18;
    if(y===null) y = -1e18;
    return (x-y)*SORT.d;
  });
  $('pfHead').innerHTML = head();
  $('pfBody').innerHTML = rowsHtml(list);
  var pfFoot = $('pfFoot');
  if(pfFoot) pfFoot.innerHTML = footHtml(list, !!kw);
  var kpiRows = kw ? (cat
    ? ROWS.filter(function(r){ return _matchQ(r.category||'', kw); })
    : ROWS.filter(function(r){ return _matchQ(String(r.skuId||'') + ' ' + String(r.itemName||'') + ' ' + String(r.category||''), kw); }))
    : ROWS;
  $('pfKpis').innerHTML = kpisHtml(kpiRows, !!kw);
  $('pfKpis').style.display = '';
  $('pfCount').textContent = cat
    ? ('共 ' + list.length + ' 个品类 / ' + ROWS.length + ' 个 SKU')
    : ('共 ' + ROWS.length + ' 个 SKU' + (list.length!==ROWS.length ? ('，筛选后 '+list.length+' 行') : ''));
}
function renderNotes(notes){
  var el = $('pfNotes');
  if(!el) return;
  if(!notes || !notes.length){ el.style.display='none'; el.innerHTML=''; return; }
  el.style.display = '';
  el.innerHTML = '<b>数据提示</b><ul style="margin:6px 0 0 18px;padding:0">'
    + notes.map(function(n){ return '<li>'+esc(n)+'</li>'; }).join('') + '</ul>';
}
function showTable(){ $('pfTableCard').style.display=''; $('pcExportView').disabled=false; render(); }
function scopeBlock(b){
  var all = (SCOPE !== 'spend');
  return {rows: (all ? (b.allRows || b.rows) : b.rows) || [],
          totals: (all ? (b.allTotals || b.totals) : b.totals) || {}};
}
function applyAcc(){
  var b = DATA[$('pfAcc').value];
  if(!b){ return; }
  var v = scopeBlock(b);
  ROWS = v.rows;
  TOTALS = v.totals;
  if(ROWS.length){ showTable(); }
  else {
    $('pfTableCard').style.display='none';
    msg(SCOPE === 'spend' ? '该账号在这个区间没有投放 SKU 的数据，可切到「全部商品」查看' : '该账号在这个区间没有数据');
  }
}
function scope(k){
  SCOPE = (k === 'spend') ? 'spend' : 'all';
  var a = $('pfScopeAll'), sp = $('pfScopeSpend');
  if(a) a.className = (SCOPE === 'all') ? 'active' : '';
  if(sp) sp.className = (SCOPE === 'spend') ? 'active' : '';
  if(Object.keys(DATA).length){ applyAcc(); }
  else if(ROWS.length){ render(); }
}
function switchAcc(){ if(Object.keys(DATA).length){ applyAcc(); } else { poll(); } }

function poll(silent){
  var qs = new URLSearchParams({rows: '1'});
  if(JOB) qs.set('job', JOB);
  fetch(API + '/status?' + qs.toString()).then(function(r){ return r.json(); }).then(function(j){
    FAILS = 0;
    if(!j.ok){ if(!silent){ msg(j.error||'状态查询失败','bad'); } return; }
    if(j.active){
      if(j.jobId) JOB = j.jobId;
      $('pfRun').disabled = true; $('pfRefetch').disabled = true;
      var pct = j.total ? Math.round(j.done*100/j.total) : 0;
      $('pfBar').style.width = pct+'%';
      if(!silent){ msg((j.message||'计算中') + (j.total ? ('　'+j.done+'/'+j.total) : '')); }
      clearTimeout(TIMER); TIMER = setTimeout(poll, 1500);
      return;
    }
    $('pfRun').disabled = false; $('pfRefetch').disabled = false;
    $('pfBar').style.width = j.error ? '0' : '100%';
    if(!silent){
      if(j.error){ msg(j.message || j.error, 'bad'); }
      else if(j.message){ msg(j.message, 'ok'); }
    }
    if(j.rows && j.rows.length){
      var rg = j.range || [];
      var same = rg.length ? (rg[0] === $('pfStart').value && rg[1] === $('pfEnd').value) : true;
      if(!same){
        msg('本页最近一次结果是 ' + rg[0] + ' ~ ' + rg[1] + '；当前区间点「查询」即可（有缓存秒出）');
        return;
      }
      JOB = j.jobId;
      DATA = j.byAccount || {};
      renderNotes(j.notes || []);
      if(Object.keys(DATA).length){
        if(!DATA[$('pfAcc').value]){ $('pfAcc').value = Object.keys(DATA)[0]; }
        applyAcc();
      } else {
        var useAll = (SCOPE !== 'spend');
        ROWS = (useAll ? (j.allRows || j.rows) : j.rows) || [];
        TOTALS = (useAll ? (j.allTotals || j.totals) : j.totals) || {};
        showTable();
      }
    }
  }).catch(function(e){
    FAILS += 1;
    if(FAILS <= 4){ msg('状态查询失败（'+e+'），2 秒后重试…'); clearTimeout(TIMER); TIMER=setTimeout(poll,2000); return; }
    $('pfRun').disabled = false; $('pfRefetch').disabled = false;
    msg('与服务端连接中断（常见于服务重启），刷新页面即可恢复', 'bad');
  });
}
function markQuick(){
  if(!window.QRANGE) return;
  window.QRANGE.mark('#pfQuick', $('pfStart').value, $('pfEnd').value);
}
function quick(k){
  var r = window.QRANGE && window.QRANGE.span(k);
  if(!r) return;
  $('pfStart').value = r[0];
  $('pfEnd').value = r[1];
  markQuick();
  run();
}
function run(force){
  var acc = $('pfAcc').value, s = $('pfStart').value, e = $('pfEnd').value;
  if(!s || !e){ msg('请选择起止日期','bad'); return; }
  if(s > e){ msg('起始日期不能晚于结束日期','bad'); return; }
  ROWS = []; JOB = null; TOTALS = {};
  $('pfTableCard').style.display='none';
  $('pcExportView').disabled = true;
  $('pfRun').disabled = true; $('pfRefetch').disabled = true;
  $('pfBar').style.width = '0';
  msg(force ? '正在重新计算（会覆盖该区间缓存）…' : '查询中（先看本地缓存）…');
  var qs = new URLSearchParams({account: acc, start: s, end: e});
  if(force) qs.set('force','1');
  fetch(API + '/run?' + qs.toString(), {method:'POST'}).then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){ msg('失败：'+(j.error||''),'bad'); $('pfRun').disabled=false; $('pfRefetch').disabled=false; return; }
      JOB = j.jobId;
      if(j.cached){
        var head = j.stitched
          ? ('命中本地缓存拼接：' + (j.pieces||[]).join(' + ') + '（共 ' + (j.rows||0) + ' 个 SKU），未请求商智')
          : ('命中本地缓存（'+(j.savedAt||'')+' 计算，共 '+(j.rows||0)+' 个 SKU），未请求商智');
        msg(head + (j.busy ? '；后台还有任务在跑，本次只读缓存' : ''));
      } else if(j.resumed){
        // 断点续抓：上次算到哪，这次就从哪接着抓，不回头重抓整段
        var rp = j.resumed;
        msg('复用本地 ' + (rp.pieces||[]).join(' + ') + '，只补抓 '
            + rp.tail[0] + ' ~ ' + rp.tail[1] + '…');
      }
      poll();
    }).catch(function(e){ msg('请求失败 '+e,'bad'); $('pfRun').disabled=false; $('pfRefetch').disabled=false; });
}
function reprice(){
  if(!JOB){ msg('还没有结果，先点「查询」','bad'); return; }
  if(!confirm('只重新拉取 ERP 成本并重算到手价/毛利/净利？\n\n会请求上游强制刷新成本快照（约 30 秒）；商智成交与 CPS/京准通花费都沿用本地缓存，不会重新抓。')) return;
  msg('正在重拉 ERP 成本（含上游快照重算，约 30 秒）…');
  $('pfReprice').disabled = true;
  var qs = new URLSearchParams({job: JOB, account: $('pfAcc').value,
    start: $('pfStart').value, end: $('pfEnd').value});
  fetch(API + '/reprice?' + qs.toString(), {method:'POST'}).then(function(r){ return r.json(); })
    .then(function(j){
      $('pfReprice').disabled = false;
      if(!j.ok){ msg('更新失败：'+(j.error||''),'bad'); return; }
      msg('已按最新 ERP 成本重算：' + j.costSku + ' 个 SKU 有成本，'
          + (j.files || 1) + ' 个区间的表已更新，' + j.changed + ' 行发生变化（接口更新于 '
          + (j.costUpdatedAt || '—') + '）', 'ok');
      poll(true);
    }).catch(function(e){ $('pfReprice').disabled = false; msg('更新失败 '+e,'bad'); });
}
function refetch(){
  if(!confirm('重新计算 ' + $('pfStart').value + ' ~ ' + $('pfEnd').value + '？\n\n会真实请求商智并覆盖该区间缓存。')) return;
  run(true);
}
function exp(){
  if(!JOB){ msg('还没有数据，先点「查询」','bad'); return; }
  var qs = new URLSearchParams({job: JOB, account: $('pfAcc').value,
    start: $('pfStart').value, end: $('pfEnd').value, dim: DIM, scope: SCOPE});
  window.location = API + '/export?' + qs.toString();
}
function expView(){ exp(); }
function dim(k){
  DIM = (k === 'cat') ? 'cat' : 'sku';
  $('pfDimSku').className = 'tab' + (DIM==='sku' ? ' active' : '');
  $('pfDimCat').className = 'tab' + (DIM==='cat' ? ' active' : '');
  $('pfTableTitle').textContent = (DIM==='cat') ? '品类汇总' : 'SKU 明细';
  if(ROWS.length) render();
}
function sort(k){
  if(SORT.k === k) SORT.d = -SORT.d;
  else SORT = {k:k, d:(k==='itemName'||k==='skuId'||k==='category')?1:-1};
  render();
}

/* ---------------- 毛保诊断（京东毛保） ---------------- */
/* ---------------- 毛保诊断（京东毛保） ---------------- */
function mbPct(v){
  var n = num(v); if(n===null) return '—';
  return (n*100).toFixed(2) + '%';
}
function mbCard(g){
  var line = (g.threshold==null) ? '未配置' : mbPct(g.threshold);
  var verdict = (g.threshold==null) ? '<span class="badge b-idle">未配置毛保线</span>'
    : ((g.revenue||0)<=0) ? '<span class="badge b-idle">无收入数据</span>'
    : g.triggered ? '<span class="badge b-bad">触发毛保</span>'
    : '<span class="badge b-ok">达标</span>';
  var sf = g.triggered ? '<span>预估补差 <b style="color:var(--redink)">¥'+fmt(g.shortfall,'money')+'</b></span>' : '';
  return '<div class="card" style="margin-top:0"><h2 style="margin:0 0 10px;font-size:16px">'
    + esc(g.label||'') + ' <span class="tagline">毛保线 '+esc(line)+'</span> '+verdict+'</h2>'
    + '<div class="tm" style="margin:0">'
    + '<span>成交件数 <b>'+fmt(g.qty,'int')+'</b></span>'
    + '<span>商智成交额 <b>¥'+fmt(g.sale,'money')+'</b></span>'
    + '<span>预估毛保收入 <b>¥'+fmt(g.revenue,'money')+'</b></span>'
    + '<span>扣点前采购额 <b>¥'+fmt(g.cost,'money')+'</b></span>'
    + '<span>京东毛利额 <b>¥'+fmt(g.profit,'money')+'</b></span>'
    + '<span>京东毛利率 <b>'+mbPct(g.margin)+'</b></span>' + sf
    + '</div></div>';
}
function mbTable(groups){
  var rows=[];
  (groups||[]).forEach(function(g){ (g.items||[]).forEach(function(it){ rows.push(it); }); });
  if(!rows.length) return '<div class="hint" style="padding:12px 0">没有可用于测算的 SKU。</div>';
  var tl={frozen:'冷冻',normal:'常温'}, seen={}, order=[], hasBill=false;
  rows.forEach(function(it){
    var k=it.tempKind||it.temp||'normal';
    if(k!=='frozen'&&k!=='normal') k='normal';
    if(!seen[k]){ seen[k]=1; order.push(k); }
    if(it.temp==='bill') hasBill=true;
  });
  var tabs='<button type="button" class="active" data-kind="all">全部</button>'
    + order.map(function(k){
        return '<button type="button" data-kind="'+esc(k)+'">'+esc(tl[k]||k)+'</button>';
      }).join('')
    + (hasBill ? '<button type="button" data-bill="1">返利单</button>' : '');
  var h='<div class="mb-tools"><div class="mb-tabs" id="mbTabs">'+tabs+'</div>'
    + '<input class="mb-search" id="mbSearch" type="search" '
    + 'placeholder="搜索 SKU / 商品名…（「；」任一命中，「：」同时命中）" '
    + 'title="多词筛选：「；」任一命中，「：」同时命中" aria-label="搜索 SKU 或商品名">'
    + '<span class="mb-count" id="mbCount">共 '+rows.length+' 个 SKU</span></div>'
    + '<div class="tblwrap long" style="margin-top:10px"><table id="mbTable"><thead><tr>'
    + '<th class="l" data-k="temp">温层<span class="mb-arrow"></span></th>'
    + '<th class="l" data-k="skuId">SKU<span class="mb-arrow"></span></th>'
    + '<th class="l" data-k="itemName">商品名称<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="qty">商智件数<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="qtyEst">预估结算件数<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="sale">商智成交额<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="factor">收入系数<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="revenue">预估毛保收入<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="unitCost">结算单价<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="cost">采购额<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="profit">京东毛利<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="margin">毛利率<span class="mb-arrow"></span></th>'
    + '<th class="n" data-k="shortfall">单SKU缺口<span class="mb-arrow"></span></th>'
    + '</tr></thead><tbody>';
  function dv(x){ return (x===null||x===undefined)?'':String(x); }
  rows.forEach(function(it){
    var k=it.tempKind||it.temp||'normal';
    if(k!=='frozen'&&k!=='normal') k='normal';
    var klab=tl[k]||'常温', isBill=(it.temp==='bill');
    var nm=it.itemName||'', en=it.erpName||'', sn=(nm+' '+en).trim();
    var tt=en ? (nm+'（ERP：'+en+'）') : nm;
    var kh=esc(klab)+(isBill?' <span style="font-size:11px;color:var(--muted)">返利单</span>':'');
    h += '<tr data-kind="'+esc(k)+'" data-bill="'+(isBill?1:0)+'" data-sku="'+esc(it.skuId)+'" data-name="'+esc(sn)+'">'
      + '<td class="l" data-k="temp" data-v="'+esc(klab)+'">'+kh+'</td>'
      + '<td class="l" data-k="skuId" data-v="'+esc(it.skuId)+'"><b>'+esc(it.skuId)+'</b></td>'
      + '<td class="l nm" data-k="itemName" data-v="'+esc(nm)+'" title="'+esc(tt)+'">'+esc(nm||'—')+'</td>'
      + '<td class="n" data-k="qty" data-v="'+dv(it.qty)+'">'+fmt(it.qty,'int')+'</td>'
      + '<td class="n" data-k="qtyEst" data-v="'+dv(it.qtyEst)+'">'+fmt(it.qtyEst,'int')+'</td>'
      + '<td class="n" data-k="sale" data-v="'+dv(it.sale)+'">¥'+fmt(it.sale,'money')+'</td>'
      + '<td class="n" data-k="factor" data-v="'+dv(it.factor)+'">'+fmt(it.factor)+'</td>'
      + '<td class="n" data-k="revenue" data-v="'+dv(it.revenue)+'">¥'+fmt(it.revenue,'money')+'</td>'
      + '<td class="n" data-k="unitCost" data-v="'+dv(it.unitCost)+'">¥'+fmt(it.unitCost,'money')+'</td>'
      + '<td class="n" data-k="cost" data-v="'+dv(it.cost)+'">¥'+fmt(it.cost,'money')+'</td>'
      + '<td class="n" data-k="profit" data-v="'+dv(it.profit)+'">¥'+fmt(it.profit,'money')+'</td>'
      + '<td class="n" data-k="margin" data-v="'+dv(it.margin)+'">'+mbPct(it.margin)+'</td>'
      + '<td class="n" data-k="shortfall" data-v="'+dv(it.shortfall)+'">'+fmt(it.shortfall,'money')+'</td></tr>';
  });
  return h+'</tbody></table></div>';
}
function mbActualCard(a, estimate){
  if(!a) return '<div class="card" style="margin-top:14px;border-left:4px solid var(--amber)">'
    + '<h2 style="margin:0 0 8px;font-size:16px">实际毛保：尚未导入返利单</h2>'
    + '<div class="hint" style="margin:0">返利单次月下传。上面是<b>预警预估</b>；收到后到「毛保诊断」页导入返利单，'
    + '页面会自动重算实际补差并校准收入系数。</div></div>';
  var t=a.total||{}, tw=a.totalWarehouse||{}, tn=a.totalNonWarehouse||{};
  var diff=((tw.shortfall!=null?tw.shortfall:t.shortfall)||0)-(estimate||0);
  var split=(tw.shortfall!=null)
    ? '<span>入仓部分 <b>¥'+fmt(tw.shortfall,'money')+'</b></span>'
      + '<span>非入仓部分 <b>¥'+fmt(tn.shortfall,'money')+'</b></span>' : '';
  return '<div class="card" style="margin-top:14px;border-left:4px solid var(--redink)">'
    + '<h2 style="margin:0 0 8px;font-size:16px">实际毛保 · 返利单 '+esc(a.billNo||'')
    + ' <span class="tagline">'+esc(a.start||'')+' ~ '+esc(a.end||'')+'</span></h2>'
    + '<div class="tm" style="margin:0">'
    + '<span>收入 <b>¥'+fmt(t.revenue,'money')+'</b></span>'
    + '<span>成本 <b>¥'+fmt(t.cost,'money')+'</b></span>'
    + '<span>毛利 <b>¥'+fmt(t.profit,'money')+'</b></span>'
    + '<span>毛利率 <b>'+mbPct(t.margin)+'</b></span>'
    + '<span>合计补差 <b style="color:var(--redink)">¥'+fmt(t.shortfall,'money')+'</b></span>'
    + '<span>与入仓预估差 <b>¥'+fmt(diff,'money')+'</b></span>'+split+'</div></div>';
}
function maobao(){
  if(!ROWS.length){ msg('先查询出利润明细，再做毛保诊断','bad'); return; }
  var acc=$('pfAcc').value, s=$('pfStart').value, e=$('pfEnd').value;
  if(acc === 'all'){
    var mr = (INIT.maobao || {}).rules || {};
    acc = Object.keys(mr)[0] || '';
  }
  $('mbMeta').textContent = (((INIT.labels||{})[acc]||acc) || '自动选择配置毛保线的账号') + ' · ' + s + ' ~ ' + e;
  $('mbBody').innerHTML = '<div class="hint">正在按京东口径测算…</div>';
  $('mbModal').classList.add('open');
  fetch('/api/maobao/diagnose?account='+encodeURIComponent(acc)
        + '&start='+encodeURIComponent(s)+'&end='+encodeURIComponent(e))
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(!d.ok){ $('mbBody').innerHTML='<div class="warn">'+esc(d.error||'测算失败')+'</div>'; return; }
      if(d.accountLabel){ $('mbMeta').textContent = d.accountLabel + ' · ' + s + ' ~ ' + e; }
      var groups=d.groups||[], tot=d.total||{};
      var estimate=0; groups.forEach(function(g){ estimate += (g.shortfall||0); });
      var basisTxt=(d.basis&&d.basis.billNo)
        ? '<span>校准基准 <b>返利单 '+esc(d.basis.billNo)+'（'+esc(String(d.basis.start||'').slice(0,7))+'，后续月份按此测）</b></span>' : '';
      var scopeNote=(d.actual ? '本月返利单已下传：预估按本月反推，用于对账；后续月份按 '
          : '本月返利单未下传：按 ')+(d.basis&&d.basis.start?esc(String(d.basis.start).slice(0,7)):'锁定')
          +' 基准预估。';
      var hasRules = !!(d.rules && Object.keys(d.rules).length);
      var estCard = hasRules
        ? '<div class="card" style="margin-top:0;border-left:4px solid var(--amber)">'
          + '<h2 style="margin:0 0 8px;font-size:16px">毛保预估（本月可提前看到）</h2>'
          + '<div class="tm" style="margin:0">'
          + '<span>预估补差 <b style="color:var(--redink)">¥'+fmt(estimate,'money')+'</b></span>'
          + '<span>收入系数 <b>'+fmt(d.defaultFactor)+'</b>（默认，逐 SKU 见表）</span>'
          + '<span>成本口径 <b>扣点前供货价 / 返利单结算单价（已校准）</b></span>'
          + '<span>范围 <b>仅入仓品</b></span>' + basisTxt + '</div>'
          + '<div class="hint" style="margin:8px 0 0">天麻/芦笋等非入仓品不进入仓毛保预估。' + scopeNote + '</div></div>'
        : '<div class="card" style="margin-top:0;border-left:4px solid var(--amber)">'
          + '<h2 style="margin:0 0 8px;font-size:16px">毛保预估</h2>'
          + '<div class="hint" style="margin:0">该账号没有登记毛保线，只测算京东毛利，不判定补差。</div></div>';
      $('mbBody').innerHTML = estCard
        + ((hasRules || d.actual) ? mbActualCard(d.actual, estimate) : '')
        + '<div class="grid g2" style="margin-top:14px">'+groups.map(mbCard).join('')+'</div>'
        + '<div class="tm" style="margin-top:14px"><span>合计：成交 <b>'+fmt(tot.qty,'int')+'</b> 件</span>'
        + '<span>商智成交额 <b>¥'+fmt(tot.sale,'money')+'</b></span>'
        + '<span>预估毛保收入 <b>¥'+fmt(tot.revenue,'money')+'</b></span>'
        + '<span>扣点前采购额 <b>¥'+fmt(tot.cost,'money')+'</b></span>'
        + '<span>京东毛利 <b>¥'+fmt(tot.profit,'money')+'</b></span>'
        + '<span>毛利率 <b>'+mbPct(tot.margin)+'</b></span>'
        + (hasRules ? '<span>预估补差合计 <b>¥'+fmt(estimate,'money')+'</b></span>' : '')
        + '</div>'
        + mbTable(groups);
      if(window.MBWIRE) MBWIRE($('mbBody'));
      msg(hasRules ? '毛保诊断：预估补差 ¥'+fmt(estimate,'money') : '毛保诊断：该账号未配置毛保线');
    })
    .catch(function(err){ $('mbBody').innerHTML='<div class="warn">'+esc(String(err))+'</div>'; });
}
function closeMaobao(){ var m = $('mbModal'); if(m) m.classList.remove('open'); }
window.PF = {run:run, refetch:refetch, exp:exp, expView:expView, dim:dim, sort:sort,
             render:render, switchAcc:switchAcc, scope:scope, reprice:reprice, quick:quick,
             maobao:maobao, closeMaobao:closeMaobao};
function boot(){
  poll();
  // 从「缓存管理」点「查看」带区间打开：自动查一次，有缓存就直接秒出
  if(INIT.auto) run();
  $('pfTable').addEventListener('click', function(e){
    var th = e.target.closest('th');
    if(!th || !th.getAttribute('data-key')) return;
    sort(th.getAttribute('data-key'));
  });
  $('pfStart').addEventListener('change', markQuick);
  $('pfEnd').addEventListener('change', markQuick);
  markQuick();
}
if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
else boot();
})();
"""


@app.get("/profit", response_class=HTMLResponse)
def profit_page(request: Request):
    q = request.query_params
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = q.get("account") or "all"
    if acc != "all" and acc not in keys:
        acc = "all"
    start, end = _last_month_range()
    if q.get("start") and q.get("end"):
        try:
            start, end = profit.norm_range(q.get("start"), q.get("end"))
        except ValueError:
            pass
    opts = ('<option value="all"%s>全部账号（总览）</option>'
            % (" selected" if acc == "all" else "")) + "".join(
        f'<option value="{_e(a["key"])}"{" selected" if a["key"] == acc else ""}>'
        f'{_e(a.get("label"))}</option>' for a in settings.ad_accounts())
    init = {"api": "/api/profit", "fields": [[k, lab, t] for k, lab, t in profit.FIELDS],
            # 带 start/end 打开（缓存管理点「查看」）：进页面自动查一次，命中缓存直接秒出
            "auto": bool(q.get("start") and q.get("end")),
            "labels": {a["key"]: (a.get("label") or a["key"]) for a in settings.ad_accounts()},
            "webKeys": PROFIT_WEB_KEYS, "kpis": PROFIT_KPIS,
            "ratioKeys": ["frontPrice", "supply", "grossPerOrder", "netRate"],
            "maobao": maobao.page_rules(settings.ad_accounts())}
    quick_html = _quick_html("PF")
    today_iso = _today().isoformat()
    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>月度利润分析 · 京东广告运营</title>
<style>{DASH_CSS}</style><style>{report2.UI_CSS}</style><style>{PAYCOMM_CSS}</style>
<style>{QUICK_RANGE_CSS}</style><style>{MAOBAO_CSS}</style>
</head><body>
{report2.navtop("/profit")}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}利润</div>
  <h1>月度利润分析</h1>
  <div class="metaline">
    <span>成交件数：商智商品明细</span><span class="dot"></span>
    <span>到手结算价：ERP 成本接口</span><span class="dot"></span>
    <span>毛利/件：报表分析口径（未扣广告）</span>
  </div>
  <div class="actions">
    <a class="btn ghost mini" href="/midmonth">月中复盘 →</a>
    <a class="btn ghost mini" href="/paycomm">CPS 花费 →</a>
    <a class="btn ghost mini" href="/paycomm/spend">京准通花费 →</a>
    <a class="btn ghost mini" href="/cache?kind=profit">缓存管理 →</a>
    <a class="btn ghost mini" href="/login">登录 / 检查登录态</a>
  </div>
</div></header>
<div class="wrap">

<div class="card">
  <div class="toolbar">
    <label class="fld">账号 <select id="pfAcc" onchange="PF.switchAcc()">{opts}</select></label>
    <label class="fld">起 <input type="date" id="pfStart" value="{_e(start)}"></label>
    <label class="fld">止 <input type="date" id="pfEnd" value="{_e(end)}"></label>
    <span class="pf-scope" title="切换行集口径：全部商品 = 商智全店成交商品 + 本账号有广告花费的 SKU；仅投放 SKU = 本账号京准通有投放的商品">
      商品范围
      <span class="seg">
        <button type="button" class="active" id="pfScopeAll" onclick="PF.scope('all')">全部商品</button>
        <button type="button" id="pfScopeSpend" onclick="PF.scope('spend')">仅投放 SKU</button>
      </span>
    </span>
    <button class="btn" id="pfRun" onclick="PF.run()">查询</button>
    <button class="btn ghost" id="pfRefetch" onclick="PF.refetch()" title="忽略缓存，重新请求商智">重新计算</button>
    <button class="btn sec" id="pfReprice" onclick="PF.reprice()"
            title="只重拉 ERP 成本，商智与花费不动">只更新 ERP 成本</button>
    <button class="btn sec mini" id="pcExportView" onclick="PF.expView()" style="margin-left:auto"
            title="按当前维度导出（SKU 或 品类）" disabled>导出当前视图 Excel</button>
  </div>
{quick_html}
  <div class="hint" id="pfMsg" style="min-height:20px">选账号与区间后点「查询」：有缓存直接读本地，没有才去商智取数。</div>
  <div class="pcbar"><i id="pfBar"></i></div>
</div>

<div class="grid g4" id="pfKpis" style="display:none;margin-top:18px"></div>

<div class="card" id="pfTableCard" style="display:none">
  <h2><span id="pfTableTitle">SKU 明细</span> <span class="tagline">点表头可换排序</span>
    <button class="btn sec mini" id="pfMaobao" onclick="PF.maobao()"
            style="margin-left:12px"
            title="按「平均前台价 − 扣点后采购价」测算京东毛利，判断是否触发毛保">毛保诊断</button>
  </h2>
  <div class="toolbar">
    <span class="tabs" style="margin:0 12px 8px 0">
      <button type="button" class="tab active" id="pfDimSku" onclick="PF.dim('sku')">按 SKU</button>
      <button type="button" class="tab" id="pfDimCat" onclick="PF.dim('cat')">按品类</button>
    </span>
    <input id="pfFilter" placeholder="筛选 SKU / 商品名 / 品类…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="PF.render()"
           style="min-width:240px;padding:7px 10px;border-radius:8px;border:1px solid var(--line)">
    <span class="hint" id="pfCount"></span>
  </div>
  <div class="tblwrap long">
    <table id="pfTable"><thead id="pfHead"></thead><tbody id="pfBody"></tbody><tfoot id="pfFoot"></tfoot></table>
  </div>
</div>

<div class="note" id="pfNotes" style="display:none;margin-top:16px"></div>

<div class="modal" id="mbModal" onclick="if(event.target===this)PF.closeMaobao()">
  <div class="modal-card" style="max-width:1120px">
    <div class="modal-head">
      <h2>毛保诊断 · 京东毛保测算</h2>
      <span class="hint" id="mbMeta" style="margin:0"></span>
      <button class="btn sec mini" onclick="PF.closeMaobao()">关闭</button>
    </div>
    <div class="modal-body" id="mbBody"></div>
  </div>
</div>

<div class="note" style="margin-top:18px">
  <p><b>商智成交金额</b> = 商智「商品明细」的成交金额（消费者实付，已含券/满减；= 前台件单价 × 成交件数）。</p>
  <p><b>到手金额</b> = 商智成交件数 × ERP「到手结算价 supply」（京东结算给我们的每件金额，已扣点）。</p>
  <p><b>前台价 ≠ 到手结算价</b>：前台价 = 商智成交额 ÷ 件数，是<b>消费者实付</b>（可能已扣平台券）；
     到手结算价是<b>京东结算给我们的钱</b>（可能含平台补贴）。有平台补贴的商品，到手结算价会高于前台价，
     这不是抓错数，利润本来就按到手结算价算。</p>
  <p><b>毛利</b> = 成交件数 × 「毛利/件」= 到手结算价 − 货款 − 运费 − 包材 − 人工（<b>未扣广告</b>），
     与「分析报表」里的同一列完全同口径。</p>
  <p><b>净利</b> = 毛利 − CPS 花费（付款佣金）− 京准通花费（快车：智能投放 / 关键词 / 全站智能推广 + 全站营销）。
     两个花费都只读「花费一览」的本地缓存，本页不会额外抓取；缺失时会在上方提示，去对应页面抓一次即可。</p>
  <p><b>商品范围开关（默认「全部商品」）</b>：「全部商品」列出本账号商智全部有成交的商品 + 本账号有京准通/CPS
     花费的 SKU，包含没有投放广告的自然成交商品（成交件数合计 = 商智全店合计）；切到「仅投放 SKU」时只列
     本账号京准通有投放的商品（商智里有成交但本账号没投的商品不列，它属于投放它的那个账号或没投广告）。
     两种视图下「京准通花费」合计都等于该账号「京准通花费」页的合计。</p>
  <p><b>成交按 SKU 取</b>：成交件数、前台价、成交额是「这个 SKU 卖了多少」，不属于某个账号，
     所以会把两个账号的商智合成一张 SKU 表——本账号投的商品即使卖在另一个账号的店铺里，
     这里也能看到件数与毛利（悬停可看「成交账号」）。两个账号的商智都没有它时，才是 0 件数、毛利 0 的纯花费行。</p>
  <p>注意：同一个 SKU 若两个账号都在投，会同时出现在两张表里且各自带全额成交，跨账号相加会重复计成交与毛利，
     按账号单独看才准。</p>
  <p><b>毛保诊断</b>（「SKU 明细」右侧按钮）：京东毛利 = 平均前台价 − 扣点后采购价，
     毛利率 = 京东毛利合计 ÷ 结算给我们的扣点后采购价合计。雨润禾账号常温品低于 10%、冷冻品低于 18% 触发毛保，
     诊断里给出触发温层与需补利润（= 毛保线 × 结算采购额 − 实际毛利额）。</p>
</div>

</div>
<script>window.QRANGE_TODAY = "{today_iso}";</script>
<script>{QUICK_RANGE_JS}</script>
<script>window.PC_INIT = {json.dumps(init, ensure_ascii=False)};</script>
<script>{MAOBAO_JS}</script>
<script>{PROFIT_JS}</script>
</body></html>""")


def _mb_num(v, kind: str = "money") -> str:
    if v is None or v == "":
        return "—"
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "—"
    if kind == "int":
        return f"{int(n):,}"
    if kind == "pct":
        return f"{n * 100:.2f}%"
    return f"{n:,.2f}"


def _mb_dv(v) -> str:
    """排序用的原始值（None/空 → 空串，前端把空值排最后）。"""
    return "" if v is None else str(v)


def _mb_group_card(g: dict) -> str:
    threshold = g.get("threshold")
    if threshold is None:
        badge = '<span class="badge b-idle">未配置毛保线</span>'
    elif (g.get("revenue") or 0) <= 0:
        badge = '<span class="badge b-idle">无收入数据</span>'
    elif g.get("triggered"):
        badge = '<span class="badge b-bad">触发毛保</span>'
    else:
        badge = '<span class="badge b-ok">达标</span>'
    line = _mb_num(threshold, "pct") if threshold is not None else "未配置"
    shortfall = (f'<span>预估补差 <b style="color:var(--redink)">¥{_mb_num(g.get("shortfall"))}</b></span>'
                 if g.get("triggered") else "")
    return (
        '<div class="card" style="margin-top:0">'
        f'<h2 style="margin:0 0 10px;font-size:16px">{_e(g.get("label"))}'
        f' <span class="tagline">毛保线 {_e(line)}</span> {badge}</h2>'
        '<div class="tm" style="margin:0">'
        f'<span>成交件数 <b>{_mb_num(g.get("qty"), "int")}</b></span>'
        f'<span>商智成交额 <b>¥{_mb_num(g.get("sale"))}</b></span>'
        f'<span>预估毛保收入 <b>¥{_mb_num(g.get("revenue"))}</b></span>'
        f'<span>扣点前采购额 <b>¥{_mb_num(g.get("cost"))}</b></span>'
        f'<span>京东毛利额 <b>¥{_mb_num(g.get("profit"))}</b></span>'
        f'<span>京东毛利率 <b>{_mb_num(g.get("margin"), "pct")}</b></span>'
        f'{shortfall}</div></div>'
    )


def _mb_bill_card(actual: dict, estimate: float) -> str:
    if not actual:
        return ('<div class="card" style="margin-top:14px;border-left:4px solid var(--amber)">'
                '<h2 style="margin:0 0 8px;font-size:16px">实际毛保：尚未导入返利单</h2>'
                '<div class="hint" style="margin:0">返利单次月才下传。下面金额是用商智 + ERP 成本做的'
                '<b>预警预估</b>；收到返利单后点「导入返利单」，页面会自动重算实际补差并校准收入系数。</div></div>')
    t = actual.get("total") or {}
    tw = actual.get("totalWarehouse") or {}
    tn = actual.get("totalNonWarehouse") or {}
    diff = float((tw or t).get("shortfall") or 0) - float(estimate or 0)
    items = actual.get("items") or []
    top = "".join(
        f'<tr><td class="l">{"入仓" if it.get("channel") == "warehouse" else "非入仓"}</td>'
        f'<td class="l"><b>{_e(it.get("skuId"))}</b></td>'
        f'<td class="l nm" title="{_e(it.get("itemName"))}">{_e(it.get("itemName") or "—")}</td>'
        f'<td class="n">{_mb_num(it.get("qty"), "int")}</td>'
        f'<td class="n">¥{_mb_num(it.get("revenue"))}</td>'
        f'<td class="n">¥{_mb_num(it.get("cost"))}</td>'
        f'<td class="n">{_mb_num(it.get("margin"), "pct")}</td>'
        f'<td class="n">¥{_mb_num(it.get("shortfall"))}</td></tr>'
        for it in items[:10])
    split = ""
    if tw or tn:
        split = ('<div class="tm" style="margin:8px 0 0">'
                 f'<span>入仓部分 <b>¥{_mb_num(tw.get("shortfall"))}</b></span>'
                 f'<span>非入仓部分 <b>¥{_mb_num(tn.get("shortfall"))}</b></span>'
                 '<span class="tagline">天麻/芦笋等非入仓品单独列示，不混进入仓毛保</span></div>')
    return (
        '<div class="card" style="margin-top:14px;border-left:4px solid var(--redink)">'
        f'<h2 style="margin:0 0 8px;font-size:16px">实际毛保 · 返利单 {_e(actual.get("billNo"))}'
        f' <span class="tagline">{_e(actual.get("start"))} ~ {_e(actual.get("end"))}</span></h2>'
        '<div class="tm" style="margin:0">'
        f'<span>收入 <b>¥{_mb_num(t.get("revenue"))}</b></span>'
        f'<span>成本 <b>¥{_mb_num(t.get("cost"))}</b></span>'
        f'<span>毛利 <b>¥{_mb_num(t.get("profit"))}</b></span>'
        f'<span>毛利率 <b>{_mb_num(t.get("margin"), "pct")}</b></span>'
        f'<span>合计补差 <b style="color:var(--redink)">¥{_mb_num(t.get("shortfall"))}</b></span>'
        f'<span>与入仓预估差 <b>¥{_mb_num(diff)}</b></span></div>'
        + split
        + ('<div class="tblwrap long" style="margin-top:12px"><table><thead><tr>'
           '<th class="l">渠道</th><th class="l">SKU</th><th class="l">商品名称</th><th class="n">件数</th>'
           '<th class="n">收入</th><th class="n">成本</th><th class="n">毛利率</th>'
           f'<th class="n">{_mb_num(t.get("threshold"), "pct")} 缺口</th></tr></thead><tbody>' + top
           + '</tbody></table></div>' if top else '')
        + '</div>')


def _mb_html(diag: dict, acc_label: str, start: str, end: str, saved_at: str = "",
             acc_key: str = "") -> str:
    groups = diag.get("groups") or []
    total = diag.get("total") or {}
    skipped = diag.get("skipped") or []
    estimate = sum(float(g.get("shortfall") or 0) for g in groups)
    actual = diag.get("actual")
    factor = diag.get("defaultFactor") or 1.0
    basis = diag.get("basis") or {}
    basis_txt = (f'<span>校准基准 <b>返利单 {_e(basis.get("billNo"))}'
                 f'（{_e(str(basis.get("start") or "")[:7])}，后续月份按此测）</b></span>'
                 if basis else '')
    bm = str(basis.get("start") or "")[:7] if basis else ""
    scope_note = (f"本月返利单已下传：预估按本月收入/件数/单价反推，用于对账；后续月份按 {bm} 基准预估。"
                  if actual else
                  f"本月返利单未下传：按 {bm or '锁定'} 基准（返利单 {basis.get('billNo') or '—'}）预估，收到本月返利单后会自动校准。")

    warn = ""
    if not diag.get("rules"):
        warn = ('<div class="warn">当前账号「' + _e(acc_label) + '」没有配置毛保线，下面只测算京东毛利，不判定触发。</div>')
    elif skipped:
        names = "、".join(f'{_e(x.get("skuId"))} {_e(str(x.get("itemName") or "")[:16])}'
                         for x in skipped[:5])
        warn = (f'<div class="warn">{len(skipped)} 个 SKU 缺平均前台价或扣点前供货价，未计入测算：'
                f'{names}{" 等" if len(skipped) > 5 else ""}。可先到「月度利润」点「只更新 ERP 成本」再试。</div>')

    kind_labels = {"frozen": "冷冻", "normal": "常温"}
    rows = []
    seen_kinds: list[str] = []
    has_bill = False
    for g in groups:
        for it in (g.get("items") or []):
            temp = str(it.get("temp") or "normal")
            kind = str(it.get("tempKind") or "")
            if kind not in kind_labels:
                kind = maobao.temp_of(it.get("skuId"), it.get("itemName") or "")
            if kind not in seen_kinds:
                seen_kinds.append(kind)
            is_bill = temp == "bill"
            if is_bill:
                has_bill = True
            kind_label = kind_labels.get(kind, kind)
            kind_html = _e(kind_label)
            if is_bill:
                kind_html += ' <span style="font-size:11px;color:var(--muted)">返利单</span>'
            nm = str(it.get("itemName") or "")
            en = str(it.get("erpName") or "")
            search_name = f"{nm} {en}".strip()
            title = f"{nm}（ERP：{en}）" if en else nm
            rows.append(
                f'<tr data-kind="{_e(kind)}" data-bill="{1 if is_bill else 0}" '
                f'data-sku="{_e(it.get("skuId"))}" data-name="{_e(search_name)}">'
                f'<td class="l" data-k="temp" data-v="{_e(kind_label)}">{kind_html}</td>'
                f'<td class="l" data-k="skuId" data-v="{_e(it.get("skuId"))}"><b>{_e(it.get("skuId"))}</b></td>'
                f'<td class="l nm" data-k="itemName" data-v="{_e(nm)}" '
                f'title="{_e(title)}">{_e(nm or "—")}</td>'
                f'<td class="n" data-k="qty" data-v="{_mb_dv(it.get("qty"))}">{_mb_num(it.get("qty"), "int")}</td>'
                f'<td class="n" data-k="qtyEst" data-v="{_mb_dv(it.get("qtyEst"))}">{_mb_num(it.get("qtyEst"), "int")}</td>'
                f'<td class="n" data-k="sale" data-v="{_mb_dv(it.get("sale"))}">¥{_mb_num(it.get("sale"))}</td>'
                f'<td class="n" data-k="factor" data-v="{_mb_dv(it.get("factor"))}">{_mb_num(it.get("factor"))}</td>'
                f'<td class="n" data-k="revenue" data-v="{_mb_dv(it.get("revenue"))}">¥{_mb_num(it.get("revenue"))}</td>'
                f'<td class="n" data-k="unitCost" data-v="{_mb_dv(it.get("unitCost"))}">¥{_mb_num(it.get("unitCost"))}</td>'
                f'<td class="n" data-k="cost" data-v="{_mb_dv(it.get("cost"))}">¥{_mb_num(it.get("cost"))}</td>'
                f'<td class="n" data-k="profit" data-v="{_mb_dv(it.get("profit"))}">¥{_mb_num(it.get("profit"))}</td>'
                f'<td class="n" data-k="margin" data-v="{_mb_dv(it.get("margin"))}">{_mb_num(it.get("margin"), "pct")}</td>'
                f'<td class="n" data-k="shortfall" data-v="{_mb_dv(it.get("shortfall"))}">{_mb_num(it.get("shortfall"))}</td>'
                '</tr>')
    tab_order = [k for k in ("normal", "frozen") if k in seen_kinds]
    tabs = '<button type="button" class="active" data-kind="all">全部</button>' + "".join(
        f'<button type="button" data-kind="{_e(k)}">{_e(kind_labels[k])}</button>'
        for k in tab_order)
    if has_bill:
        tabs += '<button type="button" data-bill="1">返利单</button>'
    tools = (
        '<div class="mb-tools">'
        f'<div class="mb-tabs" id="mbTabs">{tabs}</div>'
        '<input class="mb-search" id="mbSearch" type="search" '
        'placeholder="搜索 SKU / 商品名…（「；」任一命中，「：」同时命中）" '
        'title="多词筛选：「；」任一命中，「：」同时命中" '
        'aria-label="搜索 SKU 或商品名">'
        f'<span class="mb-count" id="mbCount">共 {len(rows)} 个 SKU</span>'
        '</div>')
    head = (
        '<tr>'
        '<th class="l" data-k="temp">温层<span class="mb-arrow"></span></th>'
        '<th class="l" data-k="skuId">SKU<span class="mb-arrow"></span></th>'
        '<th class="l" data-k="itemName">商品名称<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="qty">商智件数<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="qtyEst">预估结算件数<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="sale">商智成交额<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="factor">收入系数<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="revenue">预估毛保收入<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="unitCost">结算单价<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="cost">采购额<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="profit">京东毛利<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="margin">毛利率<span class="mb-arrow"></span></th>'
        '<th class="n" data-k="shortfall">单SKU缺口<span class="mb-arrow"></span></th>'
        '</tr>')
    table = (tools + '<div class="tblwrap long" style="margin-top:10px"><table id="mbTable"><thead>'
             + head + '</thead><tbody>'
             + ("".join(rows) or '<tr><td class="l" colspan="13">没有可用于测算的 SKU</td></tr>')
             + '</tbody></table></div>')

    upload = (
        '<form method="post" action="/maobao/bill" enctype="multipart/form-data" style="margin-top:14px">'
        f'<input type="hidden" name="account" value="{_e(acc_key)}">'
        f'<input type="hidden" name="start" value="{_e(start)}">'
        f'<input type="hidden" name="end" value="{_e(end)}">'
        '<label class="fld">导入返利单 <input type="file" name="file" accept=".xlsx" required></label>'
        '<button class="btn mini" type="submit">导入并校准</button></form>')

    est_card = (
        '<div class="card" style="margin-top:0;border-left:4px solid var(--amber)">'
        '<h2 style="margin:0 0 8px;font-size:16px">毛保预估（本月可提前看到）</h2>'
        '<div class="tm" style="margin:0">'
        f'<span>预估补差 <b style="color:var(--redink)">¥{_mb_num(estimate)}</b></span>'
        f'<span>收入系数 <b>{_mb_num(factor)}</b>（默认，逐 SKU 见表）</span>'
        f'<span>成本口径 <b>扣点前供货价 / 返利单结算单价（已校准）</b></span>'
        '<span>范围 <b>仅入仓品</b></span>' + basis_txt + '</div>'
        '<div class="hint" style="margin:8px 0 0">天麻/芦笋等非入仓品不进入仓毛保预估。'
        + _e(scope_note) + '</div></div>')
    no_rule_card = (
        '<div class="card" style="margin-top:0;border-left:4px solid var(--amber)">'
        '<h2 style="margin:0 0 8px;font-size:16px">毛保预估</h2>'
        '<div class="hint" style="margin:0">该账号没有登记毛保线，只测算京东毛利，不判定补差。'
        '需要判定时，在 <code>jd_roi/maobao.py</code> 的 <code>ACCOUNT_RULES</code> / '
        '<code>LABEL_RULES</code> 里补上温层毛保线即可。</div></div>')

    return (
        f'<div class="hint" style="margin:0 0 12px">{_e(acc_label)} · {_e(start)} ~ {_e(end)}'
        + (f' · 利润缓存 {_e(saved_at)}' if saved_at else '') + '</div>'
        + warn
        + (est_card if diag.get("rules") else no_rule_card)
        + (_mb_bill_card(actual, estimate) if (diag.get("rules") or actual) else "")
        + '<div class="grid g2" style="margin-top:14px">' + "".join(_mb_group_card(g) for g in groups) + '</div>'
        + '<div class="tm" style="margin-top:14px">'
        f'<span>合计：成交 <b>{_mb_num(total.get("qty"), "int")}</b> 件</span>'
        f'<span>商智成交额 <b>¥{_mb_num(total.get("sale"))}</b></span>'
        f'<span>预估毛保收入 <b>¥{_mb_num(total.get("revenue"))}</b></span>'
        f'<span>扣点前采购额 <b>¥{_mb_num(total.get("cost"))}</b></span>'
        f'<span>京东毛利额 <b>¥{_mb_num(total.get("profit"))}</b></span>'
        f'<span>京东毛利率 <b>{_mb_num(total.get("margin"), "pct")}</b></span>'
        + (f'<span>预估补差合计 <b>¥{_mb_num(estimate)}</b></span>' if diag.get("rules") else "")
        + '</div>'
        + table + upload
    )


def _maobao_rows(acc: str, start: str, end: str, data: dict, costs: dict,
                 rules: dict | None, all_rows: list[dict] | None = None) -> list[dict]:
    """毛保诊断的行集。

    毛保按「入仓范围」算，不是按「谁投了广告」算：本账号利润表只列京准通有投放的
    SKU，会漏掉自然成交、或由别的账号投放的入仓品（实测雨润禾常温只出 4 个，
    漏了花糯礼盒/白拇指礼盒/甜玉米粒/玉米段 4 个）。配了毛保线的账号改用
    「全账号按 SKU 合并后的全部入仓品」；没配毛保线的账号保持原样（只算本账号利润行）。
    """
    rows = list(data.get("rows") or [])
    if not rules:
        return rows
    if all_rows is None:
        all_data = _profit.load_cached("all", start, end)
        all_rows = (all_data or {}).get("rows") or []
    skus = (costs or {}).get("skus") or {}
    by_id: dict[str, dict] = {str(r.get("skuId")): r for r in rows}
    for r in all_rows or []:
        sid = str(r.get("skuId"))
        if ((skus.get(sid) or {}).get("_source") == "warehouse"
                or sid in maobao.SKU_TEMP):
            by_id[sid] = r
    return list(by_id.values())


def _maobao_diag(acc: str, start: str, end: str) -> dict | None:
    data = _profit.load_cached(acc, start, end)
    if not data:
        return None
    costs = settings.load_costs(start, end)
    rules = maobao.rules_for(acc, data.get("accountLabel"))
    rows = _maobao_rows(acc, start, end, data, costs, rules)
    rate = float((rules or {}).get("normal") or 0.10)
    maobao.scan_docs_bills(account_key=acc, rate=rate,
                           rows=rows,
                           costs=(costs or {}).get("skus") or {})
    maobao.ensure_calibration(acc, rows, start, end)
    return maobao.diagnose(rows, acc, data.get("accountLabel"), costs, start, end)


@app.get("/maobao", response_class=HTMLResponse)
def maobao_page(request: Request):
    """毛保诊断（京东毛保）独立页：预估用商智+ERP，实际用已导入返利单。"""
    q = request.query_params
    keys = [a["key"] for a in settings.ad_accounts()]
    labels = {a["key"]: (a.get("label") or a["key"]) for a in settings.ad_accounts()}
    acc = q.get("account") or next((k for k in keys if maobao.rules_for(k)), settings.MAIN_ACCOUNT)
    if acc not in keys:
        acc = settings.MAIN_ACCOUNT
    start, end = _last_month_range()
    if q.get("start") and q.get("end"):
        try:
            start, end = profit.norm_range(q.get("start"), q.get("end"))
        except ValueError:
            pass

    opts = "".join(
        f'<option value="{_e(k)}"{" selected" if k == acc else ""}>{_e(labels[k])}'
        f'{"（未配置毛保线）" if not maobao.rules_for(k) else ""}</option>'
        for k in keys)

    diag = _maobao_diag(acc, start, end)
    if not diag:
        body = ('<div class="warn">本地没有 '
                f'{_e(start)} ~ {_e(end)} 的 {_e(labels.get(acc, acc))} 利润缓存。先到 '
                f'<a href="/profit?account={_e(acc)}&start={_e(start)}&end={_e(end)}">月度利润</a>'
                ' 查询这个区间（有缓存秒出），再回本页诊断。</div>')
    else:
        cached = _profit.load_cached(acc, start, end) or {}
        body = _mb_html(diag, cached.get("accountLabel") or labels.get(acc, acc),
                        start, end, cached.get("savedAt") or "", acc)

    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>毛保诊断 · 京东广告运营</title>
<style>{DASH_CSS}</style><style>{report2.UI_CSS}</style><style>{PAYCOMM_CSS}</style><style>{MAOBAO_CSS}</style>
</head><body>
{report2.navtop("/maobao")}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}毛保</div>
  <h1>毛保诊断 · 京东毛保测算</h1>
  <div class="metaline">
    <span>毛保 = 毛保线 × 收入 −（收入 − 扣点前供货价）</span><span class="dot"></span>
    <span>返利单次月下传，本月先给预警预估</span>
  </div>
  <div class="actions">
    <a class="btn ghost mini" href="/profit?account={_e(acc)}&start={_e(start)}&end={_e(end)}">月度利润 →</a>
    <a class="btn ghost mini" href="/cache?kind=profit">缓存管理 →</a>
  </div>
</div></header>
<div class="wrap">

<div class="card">
  <form class="toolbar" method="get" action="/maobao">
    <label class="fld">账号 <select name="account" onchange="this.form.submit()">{opts}</select></label>
    <label class="fld">起 <input type="date" name="start" value="{_e(start)}"></label>
    <label class="fld">止 <input type="date" name="end" value="{_e(end)}"></label>
    <button class="btn" type="submit">查询</button>
  </form>
  <div class="hint" style="margin-bottom:0">只读本地缓存，不触发抓取；缓存缺失或过期时去「月度利润」重算。</div>
</div>

<div style="margin-top:18px">{body}</div>

<div class="note" style="margin-top:18px">
  <p><b>口径</b>：预估收入 = 商智成交额 × 收入系数（导入返利单后按「返利单收入 ÷ 商智成交额」逐 SKU 校准，默认 0.94）；
     预估结算件数 = 商智件数 × 件数系数（返利单结算件数 ÷ 商智件数）；
     成本 = 预估结算件数 × 结算单价（返利单成本 ÷ 结算件数；未校准时用扣点前供货价 supplyGross）。
     京东毛利率 = 毛利 ÷ 收入；补差 = 毛保线 × 收入 − 毛利。</p>
  <p><b>毛保线</b>：雨润禾常温品 10%、冷冻品 18%，按温层分别汇总判定，高毛利 SKU 可抵低毛利 SKU。</p>
  <p><b>行集口径</b>：配了毛保线的账号按「全账号合并后的全部入仓品」测算（成本表 _source=warehouse），
     不只看本账号京准通投放的 SKU——自然成交、或别的账号在投的入仓品（如花糯礼盒、白拇指礼盒、甜玉米粒、玉米段）也会计入；
     未配毛保线的账号仍只列本账号利润行。</p>
  <p><b>为什么预估会偏低</b>：商智成交额多为券前/含补贴价，返利单收入是券后实际销售金额，双11 期间差距可达 15%+；
     返利单只包含特定采销范围，程序按温层全量预估，范围也可能不同。收到返利单后请导入，以实际金额为准。</p>
</div>

</div>
<script>{MAOBAO_JS}</script>
<script>MBWIRE(document);</script>
</body></html>""")


@app.get("/api/maobao/diagnose")
def api_maobao_diagnose(account: str = "", start: str = "", end: str = ""):
    """利润页「毛保诊断」弹窗走同一套后端口径，避免 JS 再算一遍旧公式。"""
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = str(account or "").strip()
    if acc == "all" or acc not in keys:
        acc = next((k for k in keys if maobao.rules_for(k)), settings.MAIN_ACCOUNT)
    d1, d2 = _last_month_range()
    try:
        s, e = profit.norm_range(start or d1, end or d2)
    except ValueError:
        s, e = d1, d2
    diag = _maobao_diag(acc, s, e)
    if not diag:
        return JSONResponse({"ok": False, "error": "该区间没有利润缓存，请先到「月度利润」查询"}, status_code=404)
    diag["account"] = acc
    diag["accountLabel"] = settings.get_account(acc).get("label") or acc
    return JSONResponse(diag)


@app.post("/maobao/bill")
async def maobao_import_bill(request: Request):
    """上传返利单明细 xlsx：按业务时间归档、重算实际补差并校准收入系数。"""
    form = await request.form()
    upload = form.get("file")
    acc = str(form.get("account") or "")
    start = str(form.get("start") or "")
    end = str(form.get("end") or "")
    # account 直接进文件名，必须是已配置的账号 key，否则会把路径写歪
    keys = [a["key"] for a in settings.ad_accounts()]
    if acc not in keys:
        print(f"[毛保] 忽略非法账号的上传: {acc!r}")
        return RedirectResponse("/maobao", status_code=303)
    back = f"/maobao?account={acc}&start={start}&end={end}"
    if not upload or not hasattr(upload, "read"):
        return RedirectResponse(back, status_code=303)
    raw = await upload.read()
    if not raw or len(raw) > 15 * 1024 * 1024:
        print(f"[毛保] 返利单为空或超过 15MB（{len(raw or b'')} 字节），已忽略")
        return RedirectResponse(back, status_code=303)
    suffix = Path(str(getattr(upload, "filename", "") or "bill.xlsx")).suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        suffix = ".xlsx"
    path = settings.TMP_DIR / f"maobao_bill_{acc}_{int(time.time())}{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    rules = maobao.rules_for(acc)
    rate = float((rules or {}).get("normal") or 0.10)
    cached = _profit.load_cached(acc, start, end) or {}
    try:
        costs = settings.load_costs(start, end)
        out = maobao.import_bill(path, rows=cached.get("rows") or [],
                                 account_key=acc, rate=rate,
                                 costs=(costs or {}).get("skus") or {})
        s, e = out.get("start"), out.get("end")
        if s and e:
            start, end = s, e
    except Exception as exc:  # noqa: BLE001
        print(f"[毛保] 导入返利单失败: {exc}")
        try:  # 坏文件不留在 tmp 里
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return RedirectResponse(f"/maobao?account={acc}&start={start}&end={end}", status_code=303)


@app.post("/api/profit/run")
def api_profit_run(account: str | None = None, start: str = "", end: str = "", force: int = 0,
                   accounts: str = ""):
    """按 SKU 跨账号合并（花费跟着投放账号走）。

    默认「全部账号」：把全部账号都抓一遍并合成一张总览表；下拉选了某个账号时，
    它排第一（结果默认展示它），其余账号仍一起抓，用于跨账号归集成交/花费。
    """
    try:
        wanted = [x for x in (accounts or "").split(",") if x.strip()]
        all_keys = [a["key"] for a in settings.ad_accounts()]
        if wanted:
            keys = [k for k in all_keys if k in wanted] or wanted
        elif account and account in all_keys:
            keys = [account] + [k for k in all_keys if k != account]
        else:
            keys = all_keys
        if not keys:
            return {"ok": False, "error": "没有可用的账号"}
        first = keys[0] if len(keys) == 1 else "all"
        return _profit.run_background(first, start, end, force=bool(force), accounts=keys)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/profit/status")
def api_profit_status(rows: int = 0, job: str | None = None):
    snap = _profit.snapshot(with_rows=bool(rows), job=job)
    snap["ok"] = True
    snap["active"] = snap.pop("running", False)
    return snap


@app.post("/api/profit/reprice")
def api_profit_reprice(job: str | None = None, account: str | None = None,
                       start: str | None = None, end: str | None = None,
                       refresh: int = 1):
    """只重拉 ERP 成本并重算利润；商智成交与 CPS/京准通花费沿用缓存。

    refresh=1（默认）带上游 refresh=1 强制重算快照（约 30s），改完商品编码/店铺可立即生效。
    """
    return _profit.reprice(job, account, start, end, refresh=bool(refresh))


@app.get("/api/profit/export")
def api_profit_export(job: str | None = None, account: str | None = None,
                      start: str | None = None, end: str | None = None,
                      dim: str = "sku", scope: str = "all"):
    from urllib.parse import quote
    got = _profit.export(job, account=account, start=start, end=end, dim=dim, scope=scope)
    if not got:
        return JSONResponse({"ok": False, "error": "没有可导出的结果，请先查询一次"}, status_code=404)
    data, fname = got
    disp = f"attachment; filename=\"profit.xlsx\"; filename*=UTF-8''{quote(fname)}"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": disp, "Cache-Control": "no-store"})


# ================================================================ 月中利润复盘
# 每月 15 号自动统计「本月 1 号 ~ 昨天」：各账号月度利润 + 毛保诊断。
# 复用月度利润的缓存/断点续抓，只补抓缺的几天；结果落 data/reports/midmonth_*.html。
_midmonth_state = {"running": False, "queued": False, "start": None, "end": None,
                   "message": "", "error": None, "finishedAt": None, "file": None}


def _midmonth_done(payload: dict | None, release: bool = False) -> None:
    """利润任务结束回调：算毛保、落月中复盘快照。release=True 时释放抓取锁。"""
    try:
        if not payload or not payload.get("rows"):
            _midmonth_state.update(
                running=False, queued=False, message="月中复盘没有生成：利润表为空",
                error="本次没有拿到任何利润行（商智/花费可能还没结算，稍后重试）")
            return
        start, end = payload.get("start") or "", payload.get("end") or ""
        costs = settings.load_costs(start, end)
        all_rows = ((payload.get("byAccount") or {}).get("all") or {}).get("rows") or []
        diag: dict[str, dict] = {}
        for acc in payload.get("accounts") or []:
            block = (payload.get("byAccount") or {}).get(acc) or {}
            label = block.get("label") or settings.get_account(acc).get("label") or acc
            rules = maobao.rules_for(acc, label)
            if not rules:
                continue
            rows = _maobao_rows(acc, start, end, block, costs, rules, all_rows=all_rows)
            try:
                maobao.scan_docs_bills(account_key=acc, rate=float(rules.get("normal") or 0.10),
                                       rows=rows, costs=(costs or {}).get("skus") or {})
                maobao.ensure_calibration(acc, rows, start, end)
            except Exception:  # noqa: BLE001  毛保校准失败不影响利润快照
                pass
            diag[acc] = maobao.diagnose(rows, acc, label, costs, start, end)
        snap = midmonth.build(payload, diag)
        _jp, hp = midmonth.save(snap)
        total = snap.get("total") or {}
        _midmonth_state.update(
            running=False, queued=False, error=None, finishedAt=settings.now_iso(),
            message=f"完成：{start} ~ {end}，全部账号净利 {float(total.get('net') or 0):,.2f} 元",
            file=str(hp), start=start, end=end)
        _log_progress(f"[月中复盘] {start} ~ {end} 已生成：净利 {float(total.get('net') or 0):,.2f} 元")
    except Exception as exc:  # noqa: BLE001
        _midmonth_state.update(running=False, queued=False,
                               error=f"{type(exc).__name__}: {exc}", message="月中复盘生成失败")
        _log_progress(f"[月中复盘] 生成失败：{type(exc).__name__}: {exc}")


def _midmonth_worker(force: bool, wait: int) -> None:
    start, end = midmonth.month_range()
    keys = [a["key"] for a in settings.ad_accounts()]
    _midmonth_state.update(start=start, end=end, message="正在统计（复用缓存，只补抓缺的几天）…")
    try:
        res = _profit.run_background(keys[0], start, end, force=force,
                                     accounts=keys,
                                     after=lambda p: _midmonth_done(p, release=False))
    except Exception as exc:  # noqa: BLE001
        _midmonth_state.update(running=False, queued=False, message="",
                               error=f"启动利润任务失败：{type(exc).__name__}: {exc}")
        return
    if not res.get("ok"):
        _midmonth_state.update(running=False, queued=False, message="",
                               error=res.get("error") or "利润任务启动失败")


def _midmonth_run(force: bool = False, wait: int = 0) -> dict:
    if _midmonth_state.get("running") or _midmonth_state.get("queued"):
        return {"ok": False, "error": "月中复盘已在统计中，请等它完成"}
    start, end = midmonth.month_range()
    keys = [a["key"] for a in settings.ad_accounts()]
    if not force:
        # 已经有整段月度利润缓存：直接读文件生成，不碰浏览器，也不用等抓取锁
        try:
            cached = _profit.load_cached("all", start, end, need=keys)
        except Exception:  # noqa: BLE001
            cached = None
        if cached and cached.get("rows"):
            _midmonth_state.update(running=True, queued=True, error=None, finishedAt=None,
                                   start=start, end=end,
                                   message="命中本地月度利润缓存，正在生成复盘…")
            threading.Thread(target=_midmonth_done, args=(cached,), name="midmonth-cache",
                             daemon=True).start()
            return {"ok": True, "cached": True}
    _midmonth_state.update(running=True, queued=True, error=None, finishedAt=None,
                           start=start, end=end, message="已提交，正在等待抓取锁…")
    threading.Thread(target=_midmonth_worker, args=(bool(force), int(wait)),
                     name="midmonth", daemon=True).start()
    return {"ok": True, "queued": True}


def _midmonth_job() -> None:
    """每月 N 号的定时任务：正常不 force，复用已算好的月度利润缓存。"""
    res = _midmonth_run(force=False, wait=3600)
    if not res.get("ok"):
        _log_progress(f"[月中复盘] 定时任务未启动：{res.get('error')}")


def _midmonth_catchup() -> None:
    """启动补跑：到了月中那天之后还没有本月快照（例如当天服务没开），补一次。"""
    now = settings.now()
    if now.day < settings.MIDMONTH_DAY:
        return
    start, _end = midmonth.month_range()
    snap = midmonth.latest()
    if snap and (snap.get("start") or "") == start:
        return
    threading.Timer(120, lambda: _midmonth_run(force=False, wait=1800)).start()
    print(f"[webapp] 月中复盘补跑：{start} ~ 昨天还没有快照，2 分钟后开始", flush=True)


@app.get("/midmonth", response_class=HTMLResponse)
def midmonth_page():
    snap = midmonth.latest()
    return HTMLResponse(midmonth.render(snap, nav=True, state=_midmonth_state))


@app.post("/api/midmonth/run")
def api_midmonth_run(force: int = 0):
    return JSONResponse(_midmonth_run(bool(force)))


@app.get("/api/midmonth/status")
def api_midmonth_status():
    st = dict(_midmonth_state)
    st["ok"] = True
    st["active"] = st.get("running", False)
    return JSONResponse(st)


@app.get("/api/midmonth/latest")
def api_midmonth_latest():
    snap = midmonth.latest()
    if not snap:
        return JSONResponse({"ok": False, "error": "还没有月中复盘"}, status_code=404)
    return JSONResponse(snap)


# ================================================================ 团长招商活动
@app.get("/activity", response_class=HTMLResponse)
def activity_page(request: Request):
    return HTMLResponse(
        activity_ui.render_page(dict(request.query_params), DASH_CSS),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/activity/view")
def api_activity_view(request: Request):
    """工作台 AJAX 局部刷新：切换 Tab / 时间 / 账号 / 团长 / 活动详情时只返回主体片段。"""
    return JSONResponse(
        activity_ui.render_view_json(dict(request.query_params)),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/activity/config")
def api_activity_config_get():
    hints = activity.account_activity_hints()
    return JSONResponse(
        {"ok": True, "accounts": hints,
         "enabled": activity.get_scrape_account_keys(),
         "autoRealtime": activity.get_auto_realtime(),
         "total": len(hints)},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/activity/config")
async def api_activity_config_set(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    keys = body.get("accounts") if isinstance(body, dict) else []
    auto_rt = body.get("autoRealtime") if isinstance(body, dict) and "autoRealtime" in body else None
    try:
        saved = activity.set_scrape_account_keys(
            keys if isinstance(keys, list) else [],
            auto_realtime=bool(auto_rt) if auto_rt is not None else None,
        )
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    total = len(settings.ad_accounts())
    return JSONResponse({"ok": True, "accounts": saved,
                         "autoRealtime": activity.get_auto_realtime(), "total": total})


@app.post("/api/activity/run")
def api_activity_run(start: str = "", end: str = "", days: int = 0, perf_days: int = 0,
                     mode: str = "incremental", force: int = 0, account: str = ""):
    s, e = None, None
    if start and end:
        s, e = ds.norm_day(start), ds.norm_day(end)
    elif days:
        e = _today().isoformat()
        s = (_today() - dt.timedelta(days=max(int(days), 1) - 1)).isoformat()
    pd = min(max(int(perf_days), 1), 90) if perf_days else None
    mode_norm = mode if mode in ("realtime", "incremental", "full") else "incremental"
    if account:
        hit = [a for a in settings.ad_accounts() if a.get("key") == account]
        accs = hit or activity.configured_accounts()
    else:
        accs = activity.configured_accounts()
    return activity.run_background(accounts=accs, start=s, end=e, perf_days=pd,
                                   log=_log_progress, force=bool(force), mode=mode_norm)


@app.get("/api/activity/status")
def api_activity_status():
    return activity.runtime_status()


@app.get("/api/activity/effect")
def api_activity_effect(request: Request):
    """兼容旧局部刷新接口，直接返回当前视图主体 HTML。"""
    data = activity_ui.render_view_json(dict(request.query_params))
    return HTMLResponse(data.get("html") or "", headers={"Cache-Control": "no-store"})


# ================================================================ SKU 前台价
# 数据只读本地按天入库的商智商品明细（jd_roi/pricewatch.py），不发任何请求。
# 前台件单价 = 成交金额 ÷ 成交件数，所以「有成交才有价」：某天 0 件，这天就没有价。
PRICE_CSS = """
.wrap{max-width:1440px}
#pwTable{width:100%}
#pwTable td.l{text-align:left;max-width:268px}
/* 11 列要塞进一屏：单元格留白收窄一点，并禁止「↑ 0.22%」被折成两行 */
#pwTable th,#pwTable td{padding:8px 6px;font-size:12.5px}
#pwTable th{white-space:nowrap}
#pwTable td{white-space:nowrap}
#pwTable tfoot td{position:sticky;bottom:0;z-index:4;background:var(--soft);font-weight:700;
  color:var(--ink);border-top:2px solid var(--hair)}
#pwTable tfoot td.l{text-align:left}
.qrow{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.tblwrap.long{max-height:74vh}
/* 页头快捷链接：不让「→」被挤到下一行 */
.pagehead .actions a.btn{white-space:nowrap}
.pwsku{display:flex;align-items:center;gap:7px;min-width:0}
.pwsku img,.pwsku .pwph{width:32px;height:32px;border-radius:6px;object-fit:cover;
  background:var(--soft);flex:0 0 32px;display:block}
.pwsku .nm{font-size:12.5px;line-height:1.35;color:var(--ink);max-width:190px;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}
.pwsku .id{font-size:11px;color:var(--muted2);font-family:var(--mono)}
.pwcur{font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums}
.pwrt{color:var(--primary);font-weight:600}
.pwq{display:inline-block;width:11px;height:11px;line-height:11px;text-align:center;
  font-size:8px;border-radius:50%;background:var(--hair);color:var(--muted2);
  cursor:help;vertical-align:1px}
.skulink{color:var(--muted2);text-decoration:none;border-bottom:1px dashed var(--hair)}
.skulink:hover{color:var(--primary);border-bottom-color:var(--primary)}
.pwrtlist{max-height:302px;overflow:auto;border:1px solid var(--hair);
  border-radius:var(--r-md);margin-top:10px}
.pwrtlist thead th{position:sticky;top:0;z-index:2;background:var(--soft)}
.pwrtsplit{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin-top:10px}
.pwrtsplit .pwrtcol{min-width:0}
.pwrtsplit .pwrthead{display:flex;align-items:baseline;justify-content:space-between;gap:8px;
  font-size:12.5px;font-weight:600;margin-bottom:6px;padding:0 2px}
.pwrtsplit .pwrthead .sub{font-size:11.5px;font-weight:400;color:var(--muted2)}
.pwrtsplit .pwrtlist{margin-top:0}
.pwrtsplit .pwrtlist table{width:100%}
.pwrtsplit .pwrtlist th,.pwrtsplit .pwrtlist td{padding:6px 5px;font-size:11.5px;white-space:nowrap}
.pwrtsplit .pwrtlist td.l{white-space:normal}
.pwrtsplit .pwrtlist .nm{max-width:175px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
  font-size:12px;line-height:1.35}
.pwrtsplit .pwrtlist .id{font-size:10.5px;color:var(--muted2);font-family:var(--mono)}
.pwrtsplit .pwbadge{font-size:10px;line-height:16px;padding:0 5px}
.pwrtsplit .pwbadges{gap:3px;flex-wrap:wrap}
.pwrtsplit .pwrtempty{padding:24px 12px;text-align:center;color:var(--muted2);font-size:12px;
  border:1px solid var(--hair);border-radius:var(--r-md);background:var(--soft)}
@media(max-width:1100px){.pwrtsplit{grid-template-columns:1fr}}
.pwitemcell{display:flex;align-items:center;gap:6px;min-width:0}
.pwitemcell .pwitemtxt{min-width:0;flex:1}
.pwcopy{flex:0 0 auto;width:22px;height:22px;padding:0;border-radius:6px;
  border:1px solid var(--hair);background:var(--canvas);color:var(--muted);
  font-size:12px;font-weight:600;line-height:20px;text-align:center;cursor:pointer;
  transition:all .15s}
.pwcopy:hover{border-color:var(--primary);color:var(--primary);background:var(--soft)}
.pwcopy.ok{border-color:#2E9E5B;color:#2E9E5B;background:#eefaf2}
.pwwatch{flex:0 0 auto;width:22px;height:22px;padding:0;border-radius:6px;
  border:1px solid var(--hair);background:var(--canvas);color:var(--muted2);
  font-size:13px;line-height:20px;text-align:center;cursor:pointer;transition:all .15s}
.pwwatch:hover{border-color:#d97706;color:#d97706;background:#fffbeb}
.pwwatch.on{border-color:#f59e0b;color:#d97706;background:#fef3c7}
.wl-addwrap{position:relative;flex:1;min-width:240px;max-width:420px}
.wl-addwrap input{width:100%;box-sizing:border-box;padding:7px 10px;border-radius:8px;
  border:1px solid var(--line);background:var(--canvas);font-size:12.5px}
.wl-drop{position:absolute;left:0;right:0;top:100%;margin-top:4px;z-index:30;
  background:var(--canvas);border:1px solid var(--line);border-radius:10px;
  box-shadow:0 10px 28px rgba(0,0,0,.12);max-height:280px;overflow:auto;display:none}
.wl-drop.on{display:block}
.wl-opt{display:flex;align-items:center;gap:8px;padding:7px 10px;cursor:pointer;
  font-size:12px;border-bottom:1px solid var(--hair)}
.wl-opt:last-child{border-bottom:none}
.wl-opt:hover{background:var(--soft)}
.wl-opt .wlo-nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.wl-opt .wlo-id{font-family:var(--mono);font-size:11px;color:var(--muted2)}
.wl-opt .wlo-tag{font-size:11px;color:#d97706;font-weight:600}
.wl-src{display:inline-block;padding:0 5px;border-radius:4px;font-size:10px;line-height:16px;
  background:var(--soft);color:var(--muted);border:1px solid var(--hair);vertical-align:middle}
.wl-src.u{background:#eefaf2;color:#1e6b3a;border-color:#bfe6cc}
.wl-diff{font-size:11.5px;font-weight:600}
.wl-diff.save{color:#2E9E5B}
.wl-diff.high{color:#d64545}
.tpbar{margin-top:8px;padding:7px 11px;border-radius:8px;background:var(--soft);
  border:1px solid var(--hair);display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;
  font-size:12px;color:var(--muted)}
.tpbar .tp-msg{color:var(--body);font-weight:500}
.tpbar .tp-pills{display:inline-flex;flex-wrap:wrap;gap:5px;align-items:center}
.tp-pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;
  background:var(--canvas);border:1px solid var(--hair);color:var(--muted)}
.tp-pill.run{border-color:var(--primary);color:var(--primary);background:#fff7ed}
.tp-pill.done{border-color:#bfe6cc;color:#1e6b3a;background:#eefaf2}
.tp-pill.bad{border-color:#f6c9c9;color:#b42318;background:#fdeaea}
.tp-cfg{margin-top:6px;padding:8px 11px;border-radius:8px;background:var(--canvas);
  border:1px solid var(--hair);display:none;flex-wrap:wrap;gap:10px;align-items:center;font-size:12px}
.tp-cfg.on{display:flex}
.tp-cfg input[type=number]{width:62px;padding:4px 6px;border-radius:6px;border:1px solid var(--line);
  font-family:var(--mono);font-size:12px}
.pwsub{font-size:11px;color:var(--muted2);font-variant-numeric:tabular-nums;line-height:1.5;
  white-space:nowrap}
.pwspark{width:86px;height:26px;display:block;margin-left:auto}
tr.pwrow{cursor:pointer}
tr.pwrow:hover td{background:#fbf8f3}
tr.pwrow.on td{background:var(--surface-card)}
#pwChart{height:260px;width:100%}
#pwModalChart{height:320px;width:100%}
.pwcover{display:flex;gap:8px 18px;flex-wrap:wrap;align-items:center;font-size:12px;
  color:var(--muted);margin:2px 0 0}
.pwcover b{color:var(--ink)}
.pwempty{color:var(--muted);font-size:13px;padding:26px 0;text-align:center}
/* 精简顶部概览条：替代 4 张高 KPI 卡片 */
.pwKpiStrip{display:flex;flex-wrap:wrap;gap:10px 24px;align-items:center;
  margin-top:10px;padding-top:10px;border-top:1px solid var(--hair);font-size:12.5px;color:var(--muted)}
.pwKpiStrip .kp{display:inline-flex;align-items:baseline;gap:6px}
.pwKpiStrip .kp .l{color:var(--muted2);font-size:12px}
.pwKpiStrip .kp .v{font-weight:700;color:var(--ink);font-size:14px;font-variant-numeric:tabular-nums}
.pwKpiStrip .kp .s{color:var(--muted2);font-size:11.5px}
/* 主工作区页签：避免页面无止境向下堆砌 */
.pwTabs{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:14px}
.pwTab{display:inline-flex;align-items:center;gap:7px;padding:9px 16px;border-radius:10px;
  border:1px solid var(--hair);background:var(--canvas);color:var(--muted);
  font-size:13.5px;font-weight:600;cursor:pointer;transition:all .15s}
.pwTab:hover{color:var(--ink);border-color:var(--cream);background:var(--soft)}
.pwTab.on{background:var(--dark);color:var(--on-dark);border-color:var(--dark)}
.pwTab .pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;
  font-weight:600;background:var(--soft);color:var(--muted);font-variant-numeric:tabular-nums}
.pwTab.on .pill{background:rgba(255,255,255,.16);color:#fff}
.pwTab .pill.hot{background:#fdeaea;color:#c0272d}
.pwTab.on .pill.hot{background:#e0564b;color:#fff}
.pwPane{display:none;margin-top:14px}
.pwPane.on{display:block}
/* 折叠条：夜间自动核算与口径说明 */
details.pwfold{margin-top:14px;background:var(--canvas);border:1px solid var(--hair);
  border-radius:var(--r-lg);padding:11px 16px}
details.pwfold summary{cursor:pointer;display:flex;align-items:center;gap:10px;flex-wrap:wrap;
  list-style:none;font-size:13px;color:var(--ink)}
details.pwfold summary::-webkit-details-marker{display:none}
details.pwfold summary .chev{display:inline-block;font-size:11px;color:var(--muted2);transition:transform .15s}
details.pwfold[open] summary .chev{transform:rotate(90deg)}
details.pwfold .pwfold-body{margin-top:10px;padding-top:10px;border-top:1px solid var(--hair)}
/* 秒杀预测日历与标签 */
.skcal{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:8px;margin-top:12px}
@media(max-width:960px){.skcal{grid-template-columns:repeat(4,minmax(0,1fr))}}
@media(max-width:600px){.skcal{grid-template-columns:repeat(2,minmax(0,1fr))}}
.skday{padding:10px 12px;border-radius:10px;border:1px solid var(--hair);background:var(--soft);
  cursor:pointer;transition:all .15s;text-align:left}
.skday:hover{border-color:var(--primary);background:var(--canvas)}
.skday.on{border-color:var(--primary);background:#fdf5f1;box-shadow:0 0 0 1px var(--primary)}
.skday .top{display:flex;justify-content:space-between;align-items:baseline;font-size:12px;color:var(--muted)}
.skday .top b{color:var(--ink);font-size:13px}
.skday .cnt{margin-top:6px;font-size:20px;font-weight:700;color:var(--ink);font-variant-numeric:tabular-nums;line-height:1.1}
.skday .cnt span{font-size:11.5px;font-weight:500;color:var(--muted2);margin-left:3px}
.skday .sub{margin-top:3px;font-size:11px;color:var(--muted2)}
.skday.today .top b{color:#c0272d}
.skst{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;white-space:nowrap}
.skst-active{background:#fdeaea;color:#c0272d;border:1px solid #f6c9c9}
.skst-preview,.skst-preview_today{background:#fff4e5;color:#b45309;border:1px solid #f5c88a}
.skst-today{background:#fff0e6;color:#c4511a;border:1px solid #f4cfb8}
.skst-pending{background:#fffaf0;color:#9a6700;border:1px dashed #e2c574}
.skst-missed{background:var(--soft);color:var(--muted2);border:1px solid var(--hair)}
.skst-tomorrow{background:#fef7e6;color:#a86b08;border:1px solid #f1dfae}
.skst-upcoming{background:var(--soft);color:var(--muted);border:1px solid var(--hair)}
.skprobe-mini{padding:1px 6px;border-radius:4px;border:1px solid var(--hair);background:var(--canvas);
  color:var(--muted);font-size:10.5px;cursor:pointer;margin-left:4px}
.skprobe-mini:hover{border-color:var(--primary);color:var(--primary);background:var(--soft)}
.skpaused{margin-top:12px;padding:10px 14px;border-radius:10px;background:var(--soft);
  border:1px solid var(--hair);font-size:12px;color:var(--muted)}
.skpaused summary{cursor:pointer;font-weight:600;color:var(--ink)}
.skpaused-list{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.skpaused-item{display:inline-flex;align-items:center;gap:6px;padding:4px 9px;border-radius:8px;
  background:var(--canvas);border:1px solid var(--hair);cursor:pointer;font-size:11.5px;color:var(--ink)}
.skpaused-item:hover{border-color:var(--primary)}
.skconf{display:inline-block;padding:1px 6px;border-radius:4px;font-size:10.5px;font-weight:600;margin-left:4px}
.skconf-hi{background:#eaf7ef;color:#207544}
.skconf-mid{background:var(--soft);color:var(--muted)}
.skver{display:inline-block;padding:1px 6px;border-radius:4px;font-size:10.5px;font-weight:600;
  margin-left:4px;background:#fdeaea;color:#c0272d}
.skchips{display:inline-flex;gap:4px;flex-wrap:nowrap;align-items:center}
.skchip{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-family:var(--mono);
  background:var(--soft);color:var(--muted);border:1px solid var(--hair);white-space:nowrap}
.skchip.today{background:#fdeaea;color:#c0272d;border-color:#f6c9c9;font-weight:600}
.sktbl th,.sktbl td{white-space:nowrap;padding:9px 10px;vertical-align:middle}
.sktbl .sk-nm-cell{white-space:normal;min-width:220px;max-width:290px}
.skprice-main{font-size:15px;font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-0.01em}
.skprice-tag{display:inline-block;padding:0 5px;border-radius:4px;font-size:10.5px;line-height:17px;
  font-weight:600;margin-left:4px;vertical-align:1px}
.sktag-off{background:#fdeaea;color:#c0272d;border:1px solid #f6c9c9}
.sktag-pre{background:#fff4e5;color:#b45309;border:1px solid #f5c88a}
.sktag-est{background:var(--soft);color:var(--muted);border:1px solid var(--hair)}
.sksess-row{display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
.sksess-dt{font-weight:700;font-size:13px;font-variant-numeric:tabular-nums}
.skbanner{margin-top:8px;padding:8px 12px;border-radius:8px;background:#fdf5f1;border:1px solid #f2d7c9;
  font-size:12px;color:var(--ink);display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center}
/* 曲线弹窗：在今日盯盘/秒杀预测里点击 SKU 不必跳转或滚屏 */
.pwmodal{display:none;position:fixed;inset:0;z-index:80;background:rgba(28,26,23,.48);
  padding:28px 18px;overflow:auto;align-items:flex-start;justify-content:center}
.pwmodal.on{display:flex}
.pwmodal-card{width:100%;max-width:960px;margin:24px auto;background:var(--canvas);
  border:1px solid var(--hair);border-radius:14px;padding:20px 22px;box-shadow:0 18px 50px rgba(0,0,0,.18)}
.pwmodal-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.pwmodal-head h3{margin:0;font-size:16px;flex:1;min-width:200px}
/* 商品页探寻：只保留秒杀图标 */
.pwbadges{display:inline-flex;gap:3px;flex-wrap:wrap;vertical-align:middle}
.pwbadge{display:inline-block;padding:0 6px;border-radius:4px;font-size:10.5px;line-height:17px;
  font-weight:600;border:1px solid transparent;white-space:nowrap}
.pb-seckill{background:#fdeaea;color:#c0272d;border-color:#f6c9c9}
.pb-coupon{background:#fff4e5;color:#b85a00;border-color:#f4d3a1}
.pb-invert{background:#dc2626;color:#fff;border-color:#dc2626}
.pr-neg{color:#dc2626;font-weight:700;font-variant-numeric:tabular-nums}
.pr-low{color:#b85a00;font-weight:600;font-variant-numeric:tabular-nums}
.pr-rk{display:inline-block;min-width:20px;text-align:center;font-weight:700;font-size:11.5px;
  color:var(--muted2);font-family:var(--mono)}
.pr-rk.top{color:#dc2626}
.un-steps{background:var(--soft);border:1px solid var(--hair);border-radius:10px;
  padding:12px 14px;font-size:12.5px;line-height:1.75;color:var(--body);margin:10px 0}
.un-steps a{color:var(--primary);font-weight:600}
.un-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:10px 0}
@media(max-width:720px){.un-grid{grid-template-columns:1fr}}
.un-fld label{display:block;font-size:12px;color:var(--muted);margin-bottom:4px}
.un-fld input{width:100%;box-sizing:border-box;padding:8px 10px;border-radius:8px;
  border:1px solid var(--line);background:var(--canvas);font-family:var(--mono);font-size:12.5px}
.un-msg{margin-top:10px;padding:9px 12px;border-radius:8px;background:var(--soft);
  border:1px solid var(--hair);font-size:12px;line-height:1.6;white-space:pre-wrap;display:none}
.un-msg.ok{background:#eefaf2;border-color:#bfe6cc;color:#1e6b3a;display:block}
.un-msg.bad{background:#fdeaea;border-color:#f6c9c9;color:#b42318;display:block}
.un-msg.info{display:block;color:var(--body)}
.un-subtabs{display:flex;gap:8px;margin:12px 0 4px}
.un-pane{display:none}.un-pane.on{display:block}
.pwreason{font-size:11.5px;line-height:1.5;color:var(--body);white-space:normal;max-width:260px}
.pwreason .bad{color:var(--redink)}
"""

PRICE_JS = r"""
(function(){
var INIT = window.PW_INIT || {};
var API = INIT.api || '/api/price';
var DAYS = [], ROWS = [], TOT = {}, SEL = null, LAST = null, CH = null, MCH = null;
var RT = null, SNAP = null, PROBE_BUSY = false;
var SK = null, SK_MAP = {}, SK_FILTER = 'all', SK_DAY = '', SK_SORT = {k:'eta', d:1};
var WATCH_LIST = (INIT.watchlist || []).slice(), WATCH_SET = {};
WATCH_LIST.forEach(function(s){ WATCH_SET[String(s)] = true; });
var WATCH_ONLY = false, WATCH_TODAY = {}, WATCH_ACC_LABEL = INIT.watchAccountLabel || 'ZJD京东联盟', WATCH_POLLING = false;
var WATCH_ACCS = (INIT.watchAccounts || []).slice(), WATCH_ACC_KEY = INIT.watchAccount || '';
var SUPER = null, SUPER_ST = null, SUPER_POLLING = false;
var WATCH_CUR = '', WATCH_QUEUE = [], WATCH_LOGIN_EXPIRED = false;
var TOP_POLLING = false, TOP_ST = null;
var PROMO_FILTER = 'promo', PROMO_SORT = {k:'diff', d:1};
var CUR_TAB = INIT.tab || 'live';
var PENDING = [], PENDING_FORCE = false;
// 默认排序：商智价格更新时间（latestDay）降序优先，其次成交金额（amt）降序
var SORT = {k:'latestDay', d:-1};

var COLS = [
  {k:'__item',  t:'商品',      l:1},
  {k:'priceLatest', t:'最新前台价', hint:'默认按下方商智价格更新时间 ↓、再按成交金额 ↓ 排序；点列头可按价格排序'},
  {k:'supplyGross', t:'采购价', hint:'OpenAPI 扣点前供货价（supplyGross）'},
  {k:'changeDodPct', t:'较上日',
   hint:'真的是紧邻的上一天：今天对比昨天同一时刻；中间有 0 成交的天就不给涨跌幅'},
  {k:'changePct', t:'较区间初'},
  {k:'priceAvg', t:'区间均价'},
  {k:'__band',  t:'区间价带'},
  {k:'qty',     t:'成交件数'},
  {k:'amt',     t:'成交金额'},
  {k:'uv',      t:'访客数'},
  {k:'__spark', t:'走势'}
];

function $(id){ return document.getElementById(id); }
function esc(s){ return String(s==null?'':s).replace(/[&<>"']/g, function(c){
  return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]; }); }
function num(v){ if(v===null||v===undefined||v==='') return null; var n=Number(v);
  return isNaN(n)?null:n; }
function fx(v,dec){ var n=num(v); if(n===null) return '—';
  return n.toLocaleString('zh-CN',{minimumFractionDigits:dec,maximumFractionDigits:dec}); }
function money(v){ var n=num(v); return n===null?'—':('¥'+fx(n,2)); }
function cnt(v){ var n=num(v); return n===null?'—':n.toLocaleString('zh-CN'); }
/* SKU 编号 → 京东商品页；新标签打开，且不触发行点击（行点击是看曲线） */
function skuLink(sid){
  var s = String(sid == null ? '' : sid);
  return '<a class="skulink" href="https://item.jd.com/' + esc(s) + '.html"'
       + ' target="_blank" rel="noopener noreferrer"'
       + ' onclick="event.stopPropagation()" title="在新标签打开京东商品页">'
       + esc(s) + '</a>';
}
/* 分词精简商品名：品牌名 + 商品 + 规格（品牌后、首个规格前为品名，规格后关键词忽略） */
var SN_BRANDS = ['京鲜生', '京地达', '沛沛佳'];
function shortName(raw){
  var s = String(raw == null ? '' : raw).trim();
  if(!s) return '';
  var brand = '', rest = s, i;
  for(i = 0; i < SN_BRANDS.length; i++){
    if(rest.indexOf(SN_BRANDS[i]) === 0){
      brand = SN_BRANDS[i]; rest = rest.slice(brand.length); break;
    }
  }
  rest = rest.replace(/^[\s·•]*(?:精选|甄选|惠选)[\s·•]*/, '');
  var specs = [], singleSpecs = [];
  function grabSingle(_, v){
    var val = String(v || '').replace(/\s+/g, '').replace(/克/g, 'g').replace(/起$/g, '+');
    if(val && singleSpecs.indexOf(val) < 0) singleSpecs.push(val);
    return ' ';
  }
  var masked = rest.replace(/(?:单果径?|果径|特大果|超大果|大果|中果|小果|果)\s*(\d+(?:\.\d+)?(?:\s*[-~]\s*\d+(?:\.\d+)?)?\s*(?:g|kg|克|cm|mm)[+起]?)/gi, grabSingle);
  masked = masked.replace(/(\d+(?:\.\d+)?\s*[-~]\s*\d+(?:\.\d+)?\s*(?:cm|mm|g|克)[+起]?)/gi, grabSingle);
  masked = masked.replace(/(\d+(?:\.\d+)?\s*(?:g|克|cm|mm)[+起])/gi, grabSingle);
  var mWt = masked.match(/(?:净重\s*)?(\d+(?:\.\d+)?\s*(?:斤|kg|g|克)(?:\s*[*×x]\s*\d+\s*(?:礼盒|盒|袋|包|罐|瓶)|\s*\/\s*[袋盒包])?)/i);
  if(mWt) specs.push(mWt[1].replace(/\s+/g, '').replace(/克/g, 'g'));
  var mCnt = masked.match(/(\d+\s*[粒个包])(?:装)?/);
  if(mCnt){
    var cval = mCnt[1].replace(/\s+/g, '');
    if((!mWt || /[粒个]$/.test(cval)) && specs.indexOf(cval) < 0) specs.push(cval);
  }
  for(i = 0; i < singleSpecs.length; i++){
    if(specs.indexOf(singleSpecs[i]) < 0) specs.push(singleSpecs[i]);
  }
  if(!singleSpecs.length){
    var mGrade = rest.match(/(特大果|超大果|大果|中果|小果|大片)/);
    if(mGrade) specs.push(mGrade[1]);
  }
  var headSrc = rest.replace(/^\s*1\/4\s*/, '');
  var cutIdx = headSrc.search(/(?:净重|单果径?|果径|特大果|超大果|大果|中果|小果|加冰|\d+(?:\.\d+)?\s*(?:斤|kg|g|克|粒|个|包|cm|mm))/i);
  var head = (cutIdx >= 0 ? headSrc.slice(0, cutIdx) : headSrc).trim();
  if(/\s/.test(head)) head = head.split(/\s+/)[0];
  head = head
    .replace(/^(?:云南昭通小草坝|云南西双版纳|西双版纳|云南版纳|云南高原|云南石屏|云南|山东|广西|东北|安徽|河南焦作|四川|福建|贵州)+/, '')
    .replace(/^(?:当季|新鲜|晒干|精选|甄选|惠选|老味珍珠|老味|速冻|冷冻|野生|原味)+/, '');
  if(head.charAt(0) === '鲜' && head.length >= 4) head = head.slice(1);
  if(head.charAt(0) === '干' && head.length >= 4 && head.indexOf('干货') !== 0) head = head.slice(1);
  head = head
    .replace(/(?:精选干货|油炸半成品|干货|精选|装)+$/, '')
    .replace(/^蒜(?=独头蒜)/, '')
    .replace(/(?:长杆西兰苔|清甜脆嫩).*$/, '');
  var prod = head.trim() || rest.trim().slice(0, 10);
  return [brand, prod].concat(specs).filter(Boolean).join(' ');
}
/* 行首 @ 复制按钮：一键复制链接 / 商品名 / 前台价 / 拥服（取最近一次团长活动，无则 12+3） */
function copyBtn(sku, name, price){
  var s = String(sku == null ? '' : sku);
  var nm = String(name == null ? '' : name);
  var p = num(price);
  var rate = (INIT.rates && INIT.rates[s]) ? INIT.rates[s] : '12+3';
  return '<button type="button" class="pwcopy"'
    + ' data-sku="' + esc(s) + '"'
    + ' data-name="' + esc(nm) + '"'
    + ' data-price="' + (p !== null ? esc(String(Number(p.toFixed(2)))) : '') + '"'
    + ' title="复制商品信息（拥服 ' + esc(rate) + '）"'
    + ' onclick="PW.copy(this,event)">@</button>';
}
/* 观察池星标按钮：一键加入/移出观察池（仅对观察池商品逐个去京东联盟查含券到手价） */
function watchBtn(sku){
  var s = String(sku == null ? '' : sku);
  var on = !!WATCH_SET[s];
  return '<button type="button" class="pwwatch' + (on ? ' on' : '') + '"'
    + ' data-wsku="' + esc(s) + '"'
    + ' title="' + (on ? '已在观察池（点击移出）' : '加入观察池（去京东联盟查含券到手价）') + '"'
    + ' onclick="PW.toggleWatch(this,event)">' + (on ? '★' : '☆') + '</button>';
}
function fallbackCopy(txt){
  try {
    var ta = document.createElement('textarea');
    ta.value = txt;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    ta.style.top = '0';
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, txt.length);
    var ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return !!ok;
  } catch(e) { return false; }
}
function copyText(txt, done){
  if(navigator.clipboard && window.isSecureContext){
    navigator.clipboard.writeText(txt).then(function(){ done(true); }, function(){
      done(fallbackCopy(txt));
    });
  } else {
    done(fallbackCopy(txt));
  }
}
/* 活动图标：秒杀 + 券后到手价/满减券 */
var PB_LBL = {seckill:'秒杀'};
function badges(list, ms){
  list = (list || []).filter(function(b){ return b && b.key === 'seckill'; });
  var sp = (ms && num(ms.price) !== null) ? num(ms.price) : null;
  if(!list.length && sp === null) return '<span class="flat">—</span>';
  if(!list.length) list = [{key:'seckill', label:'秒杀', text:'京东秒杀'}];
  return '<span class="pwbadges">' + list.map(function(b){
    return '<span class="pwbadge pb-seckill" title="'
      + esc((b.text || b.label || '') + (sp !== null ? (' · 秒杀价 ¥' + fx(sp,2)) : '')) + '">'
      + esc(b.label || PB_LBL[b.key] || b.key)
      + (sp !== null ? ' ¥' + fx(sp,2) : '') + '</span>';
  }).join('') + '</span>';
}
function realPriceOf(r){
  var up = num(r.unionPrice);
  if(up !== null) return up;
  var pp = num(r.probePrice);
  if(pp !== null) return pp;
  var lp = num(r.priceLatest);
  if(lp !== null) return lp;
  return num(r.price);
}
function priceTags(r){
  var out = [];
  var usk = r.unionSeckill || {};
  var psk = r.probeSeckill || {};
  var hasSk = !!(usk.on || psk.on || (r.probeBadges || []).some(function(b){ return b && b.key === 'seckill'; }));
  var hasPreview = !hasSk && !!(usk.upcoming || psk.upcoming);
  if(hasSk){
    var skp = num(usk.price) !== null ? num(usk.price) : num(psk.price);
    out.push('<span class="pwbadge pb-seckill">秒杀' + (skp !== null ? (' ¥'+fx(skp,2)) : '') + '</span>');
  } else if(hasPreview){
    var pvp = num(usk.price) !== null ? num(usk.price) : num(psk.price);
    out.push('<span class="pwbadge pb-coupon" title="京东商品页已挂秒杀预告（尚未开场）">秒杀预告' + (pvp !== null ? (' ¥'+fx(pvp,2)) : '') + '</span>');
  }
  var cpn = r.unionCoupon || r.probeCoupon || '';
  if(cpn){
    var tip = r.unionSource === 'cart' ? '购物车同步真实到手价'
      : (r.unionSource === 'browser' ? '油猴商品页同步真实到手价'
      : (r.unionSource === 'union_web' ? '京东联盟推广页搜索实时到手价'
      : (r.unionSource === 'item_page' ? '京东商品页兜底实时到手价' : '京东联盟含券到手价')));
    out.push('<span class="pwbadge pb-coupon" title="'+esc(tip)+'">'+esc(cpn)+'</span>');
  } else if(!hasSk && num(r.unionPrice) !== null){
    var refP = num(r.priceLatest) !== null ? num(r.priceLatest) : num(r.price);
    if(refP !== null && num(r.unionPrice) < refP - 0.2){
      out.push('<span class="pwbadge pb-coupon" title="联盟/商品页实时含券到手价">到手价</span>');
    }
  }
  return out.length ? ('<span class="pwbadges">' + out.join('') + '</span>') : '';
}
/* 探寻原因：秒杀标识 + 商品页价与昨日同刻的价差 */
function probeReason(r){
  if(r.probeError) return '<span class="bad">' + esc(r.probeError) + '</span>';
  if(!r.probeAt) return '<span class="flat">未探寻</span>';
  var pp = num(r.probePrice), cp = num(r.cmpPrice), bits = [];
  var ms = r.probeSeckill || {};
  var acts = (r.probeBadges || []).filter(function(b){ return b.key === 'seckill'; })
    .map(function(b){ return b.label; });
  if(acts.length) bits.push(acts.join(' + '));
  if(ms.on){
    var sp = num(ms.price);
    var remLive = ms.endTime ? Math.max(0, (Number(ms.endTime) - Date.now()) / 1000) : Number(ms.remainSeconds || 0);
    bits.push('秒杀价 ' + (sp !== null ? money(sp) : '—')
      + (num(ms.finalPrice) !== null && num(ms.finalPrice) !== sp
          ? ('（到手 ' + money(ms.finalPrice) + '）') : '')
      + (remLive > 0 ? ('，距结束 ' + fx(remLive / 3600, 1) + ' 小时') : ''));
  } else if(ms.upcoming){
    var psp = num(ms.price);
    var remPre = ms.startTime ? Math.max(0, (Number(ms.startTime) - Date.now()) / 1000) : Number(ms.remainSeconds || 0);
    bits.push('秒杀预告价 ' + (psp !== null ? money(psp) : '—')
      + (remPre > 0 ? ('，距开场 ' + fx(remPre / 3600, 1) + ' 小时') : ''));
  }
  if(pp !== null && cp !== null && cp){
    var d = pp - cp;
    if(d < -0.01){
      bits.push('商品页价较昨日同刻低 ' + money(-d) + '（' + fx(d / cp * 100, 1) + '%）');
    } else if(d > 0.01){
      bits.push('商品页价较昨日同刻高 ' + money(d));
    } else {
      bits.push('商品页价与昨日同刻持平');
    }
  }
  return bits.join('；') || '—';
}
function msg(s,bad){ var el=$('pwMsg'); if(!el) return; el.textContent=s||'';
  el.style.color = bad ? 'var(--redink)' : 'var(--muted)'; }

function pctCell(v, extra){
  var n = num(v);
  if(n===null) return '<span class="flat">—</span>'+(extra?'<div class="pwsub">'+extra+'</div>':'');
  // ±0.05% 以内算平稳：显示 0.00% 却配个红绿箭头会让人误判
  var c = n > 0.05 ? 'up' : (n < -0.05 ? 'down' : 'flat');
  var a = n > 0.05 ? '↑' : (n < -0.05 ? '↓' : '·');
  return '<span class="delta '+c+'">'+a+' '+fx(Math.abs(n),2)+'%</span>'
       + (extra?'<div class="pwsub">'+extra+'</div>':'');
}
/* 行内走势：商智淡灰底线 + 每日拉取的真实到手价主色叠加（没有价的天断开，不插值） */
function spark(arr, realArr){
  arr = arr || [];
  realArr = realArr || [];
  var nLen = Math.max(arr.length, realArr.length);
  var vals = [], realVals = [], i;
  for(i=0;i<arr.length;i++){ if(num(arr[i])!==null) vals.push(+arr[i]); }
  for(i=0;i<realArr.length;i++){ if(num(realArr[i])!==null) realVals.push(+realArr[i]); }
  var allV = vals.concat(realVals);
  if(allV.length < 1 || (vals.length < 2 && realVals.length < 1)) return '<span class="pwsub" style="display:block;text-align:right">—</span>';
  var min = Math.min.apply(null, allV), max = Math.max.apply(null, allV);
  var span = (max - min) || 1, W = 118, H = 26, P = 3;
  function x(idx){ return P + (W-2*P) * (nLen<2 ? 0.5 : idx/(nLen-1)); }
  function y(v){ return P + (H-2*P) * (1 - (v-min)/span); }
  function buildPath(src){
    var segs = [], cur = [];
    for(var k=0;k<src.length;k++){
      var v = num(src[k]);
      if(v===null){ if(cur.length){ segs.push(cur); cur = []; } }
      else { cur.push([k, +v]); }
    }
    if(cur.length) segs.push(cur);
    return segs.map(function(s){
      return s.map(function(p,j){ return (j?'L':'M') + x(p[0]).toFixed(1) + ' ' + y(p[1]).toFixed(1); }).join('');
    }).join('');
  }
  var hasReal = realVals.length > 0;
  var szCol = hasReal ? '#b8bec8' : (vals.length >= 2 ? (vals[vals.length-1] > vals[0] ? '#2E9E5B' : (vals[vals.length-1] < vals[0] ? '#D64545' : '#8e8b82')) : '#b8bec8');
  var szPath = buildPath(arr);
  var realPath = hasReal ? buildPath(realArr) : '';
  var realDots = '';
  if(hasReal){
    for(i=0;i<realArr.length;i++){
      var rv = num(realArr[i]);
      if(rv !== null){
        realDots += '<circle cx="'+x(i).toFixed(1)+'" cy="'+y(rv).toFixed(1)+'" r="'+(realVals.length<=3?2.3:1.8)+'" fill="#cc785c"/>';
      }
    }
  } else {
    var lastPt = null;
    for(i=arr.length-1;i>=0;i--){ if(num(arr[i])!==null){ lastPt = [i, +arr[i]]; break; } }
    if(lastPt) realDots = '<circle cx="'+x(lastPt[0]).toFixed(1)+'" cy="'+y(lastPt[1]).toFixed(1)+'" r="2.1" fill="'+szCol+'"/>';
  }
  return '<svg class="pwspark" viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="none" aria-hidden="true">'
    + (szPath ? '<path d="'+szPath+'" fill="none" stroke="'+szCol+'" stroke-width="'+(hasReal?'1.1':'1.4')+'"'+(hasReal?' stroke-dasharray="2.5 2"':'')+' stroke-linejoin="round"/>' : '')
    + (realPath ? '<path d="'+realPath+'" fill="none" stroke="#cc785c" stroke-width="1.7" stroke-linejoin="round"/>' : '')
    + realDots + '</svg>';
}

function head(){
  var h = '<tr>';
  COLS.forEach(function(c){
    var mark = (SORT.k === c.k) ? (SORT.d<0 ? ' ↓' : ' ↑') : '';
    h += '<th class="'+(c.l?'l ':'')+'noSort" data-key="'+c.k+'"'
       + (c.hint ? ' title="'+esc(c.hint)+'"' : '')
       + ' onclick="PW.sort(\''+c.k+'\')">'
       + esc(c.t) + (c.hint ? ' <span class="pwq">?</span>' : '') + mark + '</th>';
  });
  return h + '</tr>';
}

function rowHtml(r){
  var on = (SEL === r.skuId) ? ' on' : '';
  var img = r.img ? '<img src="'+esc(r.img)+'" alt="" loading="lazy">' : '<span class="pwph"></span>';
  var dod = num(r.changeDod), chg = num(r.change);
  var dodExtra = dod===null ? '' : ((dod>0?'+':'')+fx(dod,2)+' 元');
  var chgExtra = chg===null ? '' : ((chg>0?'+':'')+fx(chg,2)+' 元');
  var dodSub = r.prevSameTime ? 'vs 昨天同刻'
             : (dod !== null ? 'vs ' + String(r.prevDay||'').slice(5)
                             : (r.prevDay ? '上次有价 ' + String(r.prevDay).slice(5) : '仅 1 天有价'));
  // 价格优先级：联盟/浏览器真实含券到手价 > 商品页探寻价 > 商智成交均价
  var up = num(r.unionPrice), pp = num(r.probePrice);
  var showPrice = realPriceOf(r);
  var tagHtml = priceTags(r);
  var szDiff = (up !== null && num(r.priceLatest) !== null && Math.abs(up - num(r.priceLatest)) > 0.15)
    ? (' · 商智 ' + money(r.priceLatest)) : '';
  var staleCut = (LAST && LAST.staleCutoff) ? String(LAST.staleCutoff) : '';
  var isStale = !!(staleCut && r.latestDay && String(r.latestDay) < staleCut);
  return '<tr class="pwrow'+on+'" data-sku="'+esc(r.skuId)+'" onclick="PW.pick(this)"'
    + (isStale ? ' style="opacity:.72"' : '') + '>'
    + '<td class="l"><div class="pwsku">'+copyBtn(r.skuId, r.itemName, showPrice)+watchBtn(r.skuId)+img
      + '<div><div class="nm" title="'+esc(r.itemName)+'">'+esc(shortName(r.itemName)||r.itemName||'—')+'</div>'
      + '<div class="id">'+skuLink(r.skuId)+'</div></div></div></td>'
    + '<td><span class="pwcur">'+money(showPrice)+'</span>'
      + (tagHtml ? ' '+tagHtml : '')
      + '<div class="pwsub">'+esc(String(r.latestDay||'').slice(5))
      + (r.realtime ? ' <span class="pwrt">实时</span>' : '')
      + (isStale ? ' <span class="wl-src" title="商智已连续 2 天以上无该 SKU 数据（可能已转供或下架，仅保留历史记录，自动查价已跳过）">2天+无商智</span>' : '')
      + szDiff + ' · '+cnt(r.priceDays)+'天</div></td>'
    + '<td>'+money(r.supplyGross)+'</td>'
    + '<td>'+pctCell(r.changeDodPct, dodExtra)
      + '<div class="pwsub">'+esc(dodSub)+'</div></td>'
    + '<td>'+pctCell(r.changePct, chgExtra)+'</td>'
    + '<td>'+money(r.priceAvg)+'</td>'
    + '<td>'+money(r.priceMin)+'~'+money(r.priceMax)
      + '<div class="pwsub">振幅 '+fx(r.swingPct,1)+'%</div></td>'
    + '<td>'+cnt(r.qty)+'</td>'
    + '<td>'+money(r.amt)+'</td>'
    + '<td>'+cnt(r.uv)+'</td>'
    + '<td>'+spark(r.spark, r.sparkReal)+'</td>'
    + '</tr>';
}

function sortVal(r, k){
  if(k==='__item') return String(r.itemName||'');
  if(k==='latestDay') return String(r.latestDay||'');
  if(k==='__band') return num(r.swingPct);
  if(k==='__spark') return num(r.changePct);
  return num(r[k]);
}

function _matchQ(text, q){
  if(!q) return true;
  var t = String(text||'').toLowerCase();
  var groups = String(q).split(/[：:]/);
  for(var g=0; g<groups.length; g++){
    var part = groups[g].trim();
    if(!part) continue;
    var words = part.split(/[；;]/).map(function(x){return x.trim().toLowerCase();}).filter(function(x){return x;});
    if(!words.length) continue;
    var hit = false;
    for(var w=0; w<words.length; w++){ if(t.indexOf(words[w])>=0){ hit=true; break; } }
    if(!hit) return false;
  }
  return true;
}

function wAvg(list, key, wkey){
  var s = 0, w = 0, vsum = 0, n = 0;
  list.forEach(function(r){
    var v = num(r[key]); if(v === null) return;
    vsum += v; n++;
    var ww = wkey ? num(r[wkey]) : null;
    if(ww !== null && ww > 0){ s += v * ww; w += ww; }
  });
  if(w > 0) return s / w;
  return n ? vsum / n : null;
}
function pwFootHtml(list, filtered){
  if(!list.length) return '';
  var qtySum = 0, amtSum = 0, uvSum = 0;
  var bandMin = null, bandMax = null;
  list.forEach(function(r){
    qtySum += num(r.qty) || 0;
    amtSum += num(r.amt) || 0;
    uvSum += num(r.uv) || 0;
    var lo = num(r.priceMin), hi = num(r.priceMax);
    if(lo !== null && (bandMin === null || lo < bandMin)) bandMin = lo;
    if(hi !== null && (bandMax === null || hi > bandMax)) bandMax = hi;
  });
  var avgLatest = wAvg(list, 'priceLatest', 'qty');
  var avgSup = wAvg(list, 'supplyGross', 'qty');
  var avgDod = wAvg(list, 'changeDodPct', 'qty');
  var avgChg = wAvg(list, 'changePct', 'qty');
  var avgPrice = qtySum > 0 ? amtSum / qtySum : wAvg(list, 'priceAvg', 'qty');
  function pctTxt(v){
    if(v === null) return '—';
    var c = v > 0.05 ? 'up' : (v < -0.05 ? 'down' : 'flat');
    return '<span class="delta '+c+'">' + (v > 0 ? '+' : '') + fx(v, 2) + '%</span>';
  }
  var lbl = filtered ? '筛选合计' : '合计';
  return '<tr class="'+(filtered ? 'filtered' : '')+'">'
    + '<td class="l"><b>'+lbl+'</b>（'+list.length+(filtered ? ' / '+ROWS.length : '')+' 个 SKU）</td>'
    + '<td>'+money(avgLatest)+'</td>'
    + '<td>'+money(avgSup)+'</td>'
    + '<td>'+pctTxt(avgDod)+'</td>'
    + '<td>'+pctTxt(avgChg)+'</td>'
    + '<td>'+money(avgPrice)+'</td>'
    + '<td>'+((bandMin !== null && bandMax !== null) ? (money(bandMin)+'~'+money(bandMax)) : '—')+'</td>'
    + '<td>'+cnt(qtySum)+'</td>'
    + '<td>'+money(amtSum)+'</td>'
    + '<td>'+cnt(uvSum)+'</td>'
    + '<td></td></tr>';
}

function render(){
  var kw = ($('pwFilter') ? $('pwFilter').value : '').trim();
  var list = ROWS.filter(function(r){
    if(WATCH_ONLY && !WATCH_SET[String(r.skuId)]) return false;
    if(!kw) return true;
    return _matchQ(String(r.skuId||'') + ' ' + String(r.itemName||''), kw);
  });
  list = list.slice().sort(function(a,b){
    if(SORT.k === 'latestDay'){
      var da = String(a.latestDay || ''), db = String(b.latestDay || '');
      if(da !== db) return da.localeCompare(db) * SORT.d;
      // 价格更新时间相同时，按商智成交金额降序
      return ((num(b.amt) || 0) - (num(a.amt) || 0));
    }
    var x = sortVal(a, SORT.k), y = sortVal(b, SORT.k);
    if(typeof x === 'string' || typeof y === 'string'){
      return String(x||'').localeCompare(String(y||'')) * SORT.d;
    }
    if(x===null) x = -1e18;
    if(y===null) y = -1e18;
    return (x-y) * SORT.d;
  });
  var sdBtn = $('pwSortDateChip');
  if(sdBtn){
    sdBtn.classList.toggle('on', SORT.k === 'latestDay');
    sdBtn.textContent = SORT.k === 'latestDay'
      ? ('价格更新 ' + (SORT.d < 0 ? '↓' : '↑') + ' · 成交额 ↓')
      : '按价格更新时间优先';
  }
  $('pwHead').innerHTML = head();
  $('pwBody').innerHTML = list.map(rowHtml).join('')
    || '<tr><td colspan="'+COLS.length+'" class="l pwempty">'
       + (WATCH_ONLY ? '观察池里暂无匹配商品（点商品行左侧 ☆ 可加入观察池）' : '没有匹配的商品') + '</td></tr>';
  if($('pwFoot')) $('pwFoot').innerHTML = pwFootHtml(list, !!(kw || WATCH_ONLY));
  var qtyS = 0, amtS = 0;
  list.forEach(function(r){ qtyS += num(r.qty) || 0; amtS += num(r.amt) || 0; });
  $('pwCount').textContent = '共 ' + ROWS.length + ' 个有成交的 SKU'
    + (list.length !== ROWS.length ? ('，当前显示 ' + list.length + ' 行') : '')
    + (list.length ? (' · 成交合计 ' + money(amtS) + '（' + cnt(qtyS) + ' 件）') : '');
}

function kpiBox(label, val, sub){
  return '<div class="kpi"><div class="lbl">'+esc(label)+'</div><div class="val">'+val+'</div>'
    + (sub?'<div class="sub">'+sub+'</div>':'') + '</div>';
}

function kpis(){
  var up = 0, down = 0, flat = 0, best = null, worst = null;
  ROWS.forEach(function(r){
    var n = num(r.changePct);
    if(n===null) return;
    if(n > 0.5){
      up++; if(r.qty >= 10 && (!best || n > +best.changePct)) best = r;
    } else if(n < -0.5){
      down++; if(r.qty >= 10 && (!worst || n < +worst.changePct)) worst = r;
    } else { flat++; }
  });
  var t = TOT || {};
  var html = ''
    + '<span class="kp"><span class="l">有价 SKU</span><span class="v">'+cnt(t.skuCount)+'</span>'
      + '<span class="s">('+cnt(t.dataDays)+'/'+cnt(t.rangeDays)+'天)</span></span>'
    + '<span class="kp"><span class="l">全店均价</span><span class="v">'+money(t.avgPrice)+'</span>'
      + '<span class="s">'+cnt(t.qty)+'件 · '+money(t.amt)+'</span></span>'
    + '<span class="kp"><span class="l">较区间初</span><span class="v"><span class="up">涨 '+up+'</span> / <span class="down">跌 '+down+'</span></span>'
      + '<span class="s">平稳 '+flat+'</span></span>';
  if(best){
    html += '<span class="kp"><span class="l">最大涨幅</span><span class="v up">+'+fx(best.changePct,1)+'%</span>'
      + '<span class="s">'+esc(shortName(best.itemName)||best.skuId)+' ('+money(best.priceFirst)+'→'+money(best.priceLatest)+')</span></span>';
  } else if(worst){
    html += '<span class="kp"><span class="l">最大跌幅</span><span class="v down">'+fx(worst.changePct,1)+'%</span>'
      + '<span class="s">'+esc(shortName(worst.itemName)||worst.skuId)+'</span></span>';
  }
  var el = $('pwKpis');
  if(el){ el.innerHTML = html; el.style.display = ''; }
  var b = $('tabBadgeTable');
  if(b) b.textContent = cnt(t.skuCount);
}

function cover(){
  var t = TOT || {}, bits = [];
  bits.push('区间 <b>'+esc(LAST.start)+' ~ '+esc(LAST.end)+'</b>');
  bits.push('商智明细已入库 <b>'+cnt(t.dataDays)+'</b>/'+cnt(t.rangeDays)+' 天');
  if(LAST.realtimeDay){
    bits.push('今天 <b>'+esc(String(LAST.realtimeDay).slice(5))+'</b> 用实时快照（未结算）');
  }
  var miss = (LAST.missingDays || []), empty = (LAST.emptyDays || []);
  if(miss.length){
    bits.push('缺 <b>'+miss.length+'</b> 天未抓：'+esc(miss.slice(0,4).join('、'))
      + (miss.length>4?' …':''));
  }
  if(empty.length){
    bits.push('<b>'+empty.length+'</b> 天 0 行（抓早了，商智还没出数）');
  }
  var html = bits.join(' <span class="dot" style="display:inline-block;width:3px;height:3px;'
    + 'border-radius:50%;background:var(--muted2);margin:0 4px;vertical-align:middle"></span> ');
  if(miss.length || empty.length){
    html += ' <button class="btn sec mini" style="margin-left:8px" onclick="PW.sync()">'
      + '补齐缺失天数</button>';
  }
  $('pwCover').innerHTML = html;
}

function skRemainTxt(psk){
  if(!psk) return '';
  var nowMs = Date.now(), sec = 0;
  if(psk.on){
    sec = psk.endTime ? Math.max(0, (Number(psk.endTime) - nowMs) / 1000) : Number(psk.remainSeconds || 0);
    if(sec <= 0) return '';
    return sec >= 3600 ? ('距结束 ' + fx(sec / 3600, 1) + 'h') : ('距结束 ' + Math.max(1, Math.round(sec / 60)) + 'm');
  }
  if(psk.upcoming){
    sec = psk.startTime ? Math.max(0, (Number(psk.startTime) - nowMs) / 1000) : Number(psk.remainSeconds || 0);
    if(sec <= 0) return '';
    return sec >= 3600 ? ('距开场 ' + fx(sec / 3600, 1) + 'h') : ('距开场 ' + Math.max(1, Math.round(sec / 60)) + 'm');
  }
  return '';
}

function skStatusLabel(sk){
  if(!sk) return '';
  var md = (sk.targetDate || '').slice(5);
  if(sk.status === 'active') return (sk.probeSeckill && sk.probeSeckill.on) ? '秒杀进行中' : '今日已降价';
  if(sk.status === 'preview_today') return '今日预告 待开场';
  if(sk.status === 'preview') return sk.eta === 1 ? ('明日预告 ' + md) : (md + ' 预告已出');
  if(sk.status === 'today') return '预计今日';
  if(sk.status === 'pending') return '今日暂常规价';
  if(sk.status === 'tomorrow') return '预计明日 ' + md;
  if(sk.status === 'missed') return '今日未开 → ' + md;
  if(sk.eta === 2) return '预计后天 ' + md;
  return '预计 ' + sk.eta + '天后 ' + md;
}

function skBannerHtml(sk){
  if(!sk) return '';
  var md = (sk.targetDate || '').slice(5);
  var stTxt = sk.status === 'active' ? ((sk.probeSeckill && sk.probeSeckill.on) ? '秒杀进行中' : '今日已降价（命中周期）')
    : (sk.status === 'preview_today' ? ('今日秒杀预告（' + (sk.previewStartStr || '待开场') + '）')
    : (sk.status === 'preview' ? ('官方秒杀预告已出（' + (sk.previewStartStr || md) + '）')
    : (sk.status === 'today' ? '预计今日秒杀'
    : (sk.status === 'pending' ? '今日暂常规价（晚场或轮空）'
    : (sk.status === 'missed' ? ('今日未开 → 下轮 ' + md)
    : (sk.status === 'tomorrow' ? ('预计明日秒杀 (' + md + ')')
    : ('预计 ' + sk.eta + ' 天后秒杀 (' + md + ')')))))));
  var tgtPrice = num(sk.realSeckillPrice) !== null ? sk.realSeckillPrice
    : (num(sk.officialPrice) !== null ? sk.officialPrice : sk.estSeckillPrice);
  var hasCouponReal = (sk.status === 'active' && num(sk.officialPrice) !== null && num(tgtPrice) !== null && tgtPrice < sk.officialPrice - 0.05);
  var tgtLbl = hasCouponReal ? '券后真实到手价'
    : (num(sk.officialPrice) !== null ? (sk.status === 'active' ? '秒杀价' : '官方预告价') : '预计秒杀价');
  return '<div class="skbanner">'
    + '<span class="skst skst-'+sk.status+'">'+stTxt+'</span>'
    + '<span>周期 <b>每 '+sk.period+' 天</b>（近 '+sk.totalGaps+' 次命中 '+sk.exactHits+' 次 · '+sk.confidence+'置信度'
    + (sk.qtyRatio >= 1.2 ? (' · 销量 '+fx(sk.qtyRatio,1)+'×') : '') + '）</span>'
    + (sk.probeVerified ? '<span class="skver">商品页已验证</span>' : '')
    + '<span>常规价 <b>'+money(sk.normalPrice)+'</b> → '+tgtLbl+' <b class="down">'+money(tgtPrice)+'</b>'
    + (sk.probeCoupon && sk.status === 'active' ? (' <span class="pwbadge pb-coupon">'+esc(sk.probeCoupon)+'</span>') : '')
    + (hasCouponReal ? ('（秒杀标价 '+money(sk.officialPrice)+'）') : '')
    + '（'+fx(sk.dropPct,1)+'%）</span>'
    + '<span>下轮周期 <b>'+esc((sk.nextDate||'').slice(5))+'</b></span>'
    + '</div>';
}

function detail(r){
  $('pwDetail').style.display = '';
  $('pwDTitle').textContent = shortName(r.itemName) || r.itemName || r.skuId;
  $('pwDTitle').title = r.itemName || '';
  var dpBtn = $('pwDetailProbe');
  if(dpBtn) dpBtn.setAttribute('data-sku', String(r.skuId));
  var up = num(r.unionPrice), pp = num(r.probePrice);
  var showP = realPriceOf(r);
  var sk = SK_MAP[String(r.skuId)] || null;
  var srcLbl = up !== null ? (r.unionSource === 'cart' ? '购物车到手价 · ' : (r.unionSource === 'browser' ? '商品页到手价 · ' : '联盟到手价 · '))
             : (pp !== null ? '商品页 · ' : '');
  $('pwDSub').innerHTML = 'SKU '+skuLink(r.skuId)
    + '　最新 <b>'+money(showP)+'</b>'
    + '（'+srcLbl+esc(r.latestDay||'—')
    + (r.realtime ? ' 实时' : '') + '）'
    + (priceTags(r) ? ('　'+priceTags(r)) : '')
    + (up !== null && num(r.priceLatest) !== null ? ('　商智均价 '+money(r.priceLatest)) : '')
    + '　区间均价 <b>'+money(r.priceAvg)+'</b>'
    + '　区间价带 '+money(r.priceMin)+' ~ '+money(r.priceMax)
    + '　成交 '+cnt(r.qty)+' 件 / '+money(r.amt)
    + '　访客 '+cnt(r.uv)
    + (pp!==null && up===null
        ? ('　<span class="pwsub">'+probeReason(r)+'</span>')
        : (r.probeError ? ('　商品页：<span class="down">'+esc(r.probeError)+'</span>') : ''))
    + skBannerHtml(sk);
  drawChartOn($('pwChart'), false, DAYS, r.spark, r.sparkQty, r.priceAvg, sk, r.sparkReal, r.sparkCoupon);
}

function drawChartOn(box, isModal, baseDays, basePrices, baseQtys, avgPrice, sk, baseRealPrices, baseCoupons){
  if(!box || !window.echarts) return;
  var inst = isModal ? MCH : CH;
  if(!inst){
    inst = echarts.init(box);
    if(isModal) MCH = inst; else CH = inst;
  }
  var allDays = (baseDays || []).slice();
  var prices = (basePrices || []).slice();
  var realPrices = (baseRealPrices || []).slice();
  var coupons = (baseCoupons || []).slice();
  while(realPrices.length < allDays.length) realPrices.push(null);
  while(coupons.length < allDays.length) coupons.push('');
  var qtys = (baseQtys || []).slice();
  var predSeries = prices.map(function(){ return null; });
  var markLines = [];
  if(num(avgPrice) !== null){
    markLines.push({yAxis: avgPrice, lineStyle:{type:'dashed', color:'#b8bec8'},
      label:{formatter:'商智均价 '+avgPrice, position:'insideEndTop', fontSize:10, color:'#8e8b82'}});
  }
  // 若该 SKU 识别到周期秒杀规律，向后延展未来 10 天并标注预测秒杀日
  if(sk && sk.futureDates && sk.futureDates.length && allDays.length){
    var lastDayStr = allDays[allDays.length - 1];
    var lastDt = parseIso(lastDayStr);
    if(lastDt){
      var extDays = 10;
      for(var k = 1; k <= extDays; k++){
        var nd = new Date(lastDt.getFullYear(), lastDt.getMonth(), lastDt.getDate() + k);
        var ndStr = iso(nd);
        allDays.push(ndStr);
        prices.push(null);
        realPrices.push(null);
        coupons.push('');
        qtys.push(null);
        predSeries.push(sk.futureDates.indexOf(ndStr) >= 0
          ? ((ndStr === sk.targetDate && num(sk.officialPrice) !== null) ? sk.officialPrice : sk.estSeckillPrice)
          : null);
      }
    }
    sk.futureDates.forEach(function(fd){
      var idx = allDays.indexOf(fd);
      if(idx >= 0){
        if(fd > lastDayStr){
          var isOffPrev = (fd === sk.targetDate && (sk.status === 'preview' || sk.status === 'preview_today'));
          markLines.push({xAxis: idx, lineStyle:{type: isOffPrev ? 'solid' : 'dashed', color:'#e07a38', width:1.5},
            label:{formatter:(isOffPrev ? '官方预告 ' : '预计秒杀 ') + fd.slice(5), position:'insideEndTop', fontSize:10, color:'#c4511a'}});
        }
      }
    });
  }
  // 历史低谷标红点（商智参考线上）
  var dipSet = {};
  if(sk && sk.historyDips){
    sk.historyDips.forEach(function(h){ dipSet[h.day] = true; });
  }
  var szPriceData = prices.map(function(v, idx){
    if(v === null || v === undefined) return null;
    if(dipSet[allDays[idx]]){
      return {value: v, itemStyle:{color:'#d64545', borderColor:'#fff', borderWidth:1.2}, symbolSize:6};
    }
    return v;
  });
  var realPriceData = realPrices.map(function(v, idx){
    if(v === null || v === undefined) return null;
    return {
      value: v,
      coupon: coupons[idx] || '',
      itemStyle: coupons[idx]
        ? {color:'#cc785c', borderColor:'#fff', borderWidth:1.8}
        : {color:'#cc785c', borderColor:'#fff', borderWidth:1.5}
    };
  });
  var xs = allDays.map(function(d){
    return String(d).slice(5) + (LAST && d === LAST.realtimeDay ? '*' : '');
  });
  var series = [
    // 主线：每天实测拉取的真实到手价（主色暖砖红、实线、置顶显示）
    {name:'真实到手价', type:'line', data:realPriceData, connectNulls:false,
     symbol:'circle', symbolSize:6.5, showAllSymbol:true, z:5,
     lineStyle:{width:2.4, color:'#cc785c'}, itemStyle:{color:'#cc785c'},
     areaStyle:{color:'rgba(204,120,92,.09)'}},
    // 次线：商智成交均价（低调淡灰虚线，保留历史参照不抢主色）
    {name:'商智均价', type:'line', data:szPriceData, connectNulls:false,
     symbol:'circle', symbolSize:3.5, z:3,
     lineStyle:{width:1.4, type:'dashed', color:'rgba(148,163,184,.82)'},
     itemStyle:{color:'rgba(148,163,184,.85)'},
     markLine:{silent:true, symbol:'none', data:markLines}},
    {name:'成交件数', type:'bar', yAxisIndex:1, data:qtys, z:1,
     barMaxWidth:14, itemStyle:{color:'rgba(108,106,100,.14)'}}
  ];
  if(sk && predSeries.some(function(x){ return x !== null; })){
    series.push({
      name:'预计秒杀价', type:'scatter', data:predSeries, symbol:'diamond', symbolSize:10, z:6,
      itemStyle:{color:'#e07a38', borderColor:'#fff', borderWidth:1.5}
    });
  }
  inst.setOption({
    animationDuration: 240,
    grid:{left:54, right:54, top:34, bottom:32},
    tooltip:{trigger:'axis', formatter:function(ps){
      if(!ps || !ps.length) return '';
      var di = ps[0].dataIndex;
      var dStr = allDays[di] || '';
      var out = dStr + (dipSet[dStr] ? ' <span style="color:#d64545;font-weight:600">· 历史秒杀/降价日</span>' : '');
      if(sk && sk.futureDates && sk.futureDates.indexOf(dStr) >= 0 && dStr >= (SK && SK.today || '')){
        out += ' <span style="color:#c4511a;font-weight:600">· 预计秒杀日</span>';
      }
      ps.forEach(function(p){
        var v = (p.value && typeof p.value === 'object') ? p.value.value : p.value;
        if(v === null || v === undefined) return;
        var cpn = (p.value && typeof p.value === 'object' && p.value.coupon) ? ('（' + esc(p.value.coupon) + '）') : '';
        out += '<br>' + p.marker + p.seriesName + '：'
          + (p.seriesName === '成交件数' ? (v + ' 件') : (v + ' 元/件')) + cpn;
      });
      return out;
    }},
    legend:{top:0, right:54, itemWidth:12, itemHeight:8, textStyle:{fontSize:11, color:'#6c6a64'}},
    xAxis:{type:'category', data:xs,
      axisLabel:{fontSize:10, color:'#8e8b82', showMaxLabel:true},
      axisLine:{lineStyle:{color:'#e6dfd8'}}, axisTick:{show:false}},
    yAxis:[
      {type:'value', name:'元/件', scale:true, nameTextStyle:{fontSize:10, color:'#8e8b82'},
       axisLabel:{fontSize:10, color:'#8e8b82'}, splitLine:{lineStyle:{color:'#f1ece4'}}},
      {type:'value', name:'件', nameTextStyle:{fontSize:10, color:'#8e8b82'},
       axisLabel:{fontSize:10, color:'#8e8b82'}, splitLine:{show:false}}
    ],
    series: series
  }, true);
  inst.resize();
}

function clearDetail(){
  SEL = null;
  var el = $('pwDetail');
  if(el) el.style.display = 'none';
}

/* 弹窗查看任意 SKU 的价格走势 + 秒杀预测（从今日盯盘/秒杀预测点入时不跳页、不丢滚动位置） */
function openChartModal(sid){
  sid = String(sid || '');
  var r = null, sk = SK_MAP[sid] || null;
  ROWS.forEach(function(x){ if(String(x.skuId) === sid) r = x; });
  if(!r && !sk){
    msg('当前数据里未找到该 SKU 走势', true);
    return;
  }
  var modal = $('pwChartModal');
  if(!modal) return;
  var name = (r && r.itemName) || (sk && sk.itemName) || sid;
  var showP = r ? realPriceOf(r) : (sk ? sk.latestPrice : null);
  $('pwModalTitle').textContent = shortName(name) || name;
  $('pwModalTitle').title = name;
  $('pwModalCopy').innerHTML = copyBtn(sid, name, showP);
  $('pwModalJump').setAttribute('data-sku', sid);
  var mpBtn = $('pwModalProbe');
  if(mpBtn) mpBtn.setAttribute('data-sku', sid);
  var subBits = ['SKU ' + skuLink(sid)];
  if(r){
    subBits.push('最新 <b>' + money(showP) + '</b>（' + esc(r.latestDay || '—') + '）');
    subBits.push('区间均价 <b>' + money(r.priceAvg) + '</b>');
    subBits.push('价带 ' + money(r.priceMin) + ' ~ ' + money(r.priceMax));
    subBits.push('成交 ' + cnt(r.qty) + ' 件');
  } else if(sk){
    subBits.push('最新 <b>' + money(sk.latestPrice) + '</b>（' + esc(sk.latestDay || '—') + '）');
    subBits.push('近 60 天成交 ' + cnt(sk.qty) + ' 件');
  }
  $('pwModalSub').innerHTML = subBits.join('　') + skBannerHtml(sk);
  modal.classList.add('on');
  // 优先用秒杀预测里近 35 天完整走势（更清晰看周期），否则用当前区间
  var useSkDays = sk && SK && SK.days && sk.spark && sk.spark.length >= (DAYS ? DAYS.length : 0);
  var cDays = useSkDays ? SK.days : DAYS;
  var cPrices = useSkDays ? sk.spark : (r ? r.spark : []);
  var cReal = useSkDays ? (sk.sparkReal || []) : (r ? (r.sparkReal || []) : []);
  var cCpns = useSkDays ? (sk.sparkCoupon || []) : (r ? (r.sparkCoupon || []) : []);
  var cQtys = useSkDays ? sk.sparkQty : (r ? r.sparkQty : []);
  var cAvg = r ? r.priceAvg : (sk ? sk.normalPrice : null);
  setTimeout(function(){
    drawChartOn($('pwModalChart'), true, cDays, cPrices, cQtys, cAvg, sk, cReal, cCpns);
  }, 20);
}
function closeChartModal(){
  var modal = $('pwChartModal');
  if(modal) modal.classList.remove('on');
}

function poll(){
  fetch('/api/run/status').then(function(r){ return r.json(); }).then(function(j){
    if(j.active){
      msg('补抓中：' + (j.progress || '') + (j.account ? ('　' + j.account) : ''));
      setTimeout(poll, 3000);
    } else if(j.error){
      msg('补抓失败：' + String(j.error).slice(0, 300), true);
    } else {
      msg('补抓完成，正在刷新…');
      setTimeout(function(){ location.reload(); }, 800);
    }
  }).catch(function(){ setTimeout(poll, 5000); });
}

function syncUrl(acc, s, e, isCustom){
  var qs = '?account=' + encodeURIComponent(acc) + '&tab=' + encodeURIComponent(CUR_TAB);
  if(isCustom && s && e){
    qs += '&custom=1&start=' + encodeURIComponent(s) + '&end=' + encodeURIComponent(e);
  }
  try { history.replaceState(null, '', location.pathname + qs); } catch(err) {}
}

function load(acc, s, e, isCustom){
  msg('读取本地商智明细…');
  LAST = null; ROWS = []; DAYS = []; TOT = {}; clearDetail();
  $('pwKpis').style.display = 'none';
  fetch(API + '?account=' + encodeURIComponent(acc)
        + '&start=' + encodeURIComponent(s) + '&end=' + encodeURIComponent(e),
        {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){ msg(j.error || '读取失败', true); loadSnap(acc); loadForecast(acc); return; }
      LAST = j; DAYS = j.days || []; ROWS = j.rows || []; TOT = j.totals || {};
      if(!ROWS.length){
        msg('该区间没有有成交的商品：可能还没抓这几天的商智明细（见下方覆盖提示）', true);
      } else {
        msg('已读取本地商智明细（未请求京东）。点任意商品看逐日曲线与秒杀规律。');
      }
      if(j.watchlist){
        WATCH_LIST = j.watchlist.slice();
        WATCH_SET = {};
        WATCH_LIST.forEach(function(s){ WATCH_SET[String(s)] = true; });
      }
      render(); kpis(); cover();
      renderWatch();
      renderPromo();
      loadSuper();
      loadRt(acc);
      loadSnap(acc);
      loadForecast(acc);
      syncUrl(acc, s, e, isCustom);
    })
    .catch(function(err){ msg('读取失败：' + err, true); loadRt(acc); loadSnap(acc); loadForecast(acc); });
}

/* 秒杀周期预测：基于近 60 天逐日前台价自动识别规律性秒杀并预测未来 7 天 */
function loadForecast(acc){
  var m = $('pwSkMsg'), box = $('pwSkBody'), cal = $('pwSkCal');
  if(!m || !box) return;
  m.textContent = '分析近 60 天价格周期中…';
  fetch('/api/price/seckill?account=' + encodeURIComponent(acc || $('pwAcc').value), {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){ m.textContent = j.error || '秒杀预测加载失败'; return; }
      SK = j; SK_MAP = {};
      (j.rows || []).forEach(function(x){ SK_MAP[String(x.skuId)] = x; });
      var sm = j.summary || {};
      m.innerHTML = '基于近 <b>' + cnt(j.lookback) + '</b> 天局部 V 型降价 + 销量放量识别，筛出 <b>' + cnt(sm.total) + '</b> 个真周期秒杀 SKU'
        + '（高置信 <b>' + cnt(sm.high) + '</b> 个 · 商品页已验证 <b>' + cnt(sm.verified) + '</b> 个'
        + (sm.paused ? (' · 已剔除近期改价 <b>' + cnt(sm.paused) + '</b> 个') : '') + '）'
        + '　今日 <b class="down">' + cnt(sm.today) + '</b> 个（进行中 ' + cnt(sm.active) + '）'
        + ' · 明日 <b style="color:#b45309">' + cnt(sm.tomorrow) + '</b> 个'
        + (sm.tomorrowPreview ? ('（官方预告已出 ' + cnt(sm.tomorrowPreview) + '）') : '');
      var tb = $('tabBadgeSk');
      if(tb){
        if(sm.today){
          tb.textContent = '今日 ' + sm.today + (sm.tomorrow ? (' · 明' + sm.tomorrow) : '');
          tb.className = 'pill hot';
        } else if(sm.tomorrow){
          tb.textContent = '明日 ' + sm.tomorrow;
          tb.className = 'pill hot';
        } else {
          tb.textContent = String(sm.total || 0);
          tb.className = 'pill';
        }
      }
      renderForecast();
    })
    .catch(function(){ m.textContent = '秒杀预测加载失败'; });
}

function renderForecast(){
  var cal = $('pwSkCal'), box = $('pwSkBody');
  if(!cal || !box || !SK) return;
  cal.innerHTML = (SK.calendar || []).map(function(c, idx){
    var on = (SK_DAY === c.day) ? ' on' : '';
    var td = (idx === 0) ? ' today' : '';
    var subBits = [];
    if(idx === 0 && c.activeCount) subBits.push('进行中 ' + c.activeCount);
    if(c.previewCount) subBits.push('<span style="color:#b45309;font-weight:600">预告已出 ' + c.previewCount + '</span>');
    subBits.push('高置信 ' + cnt(c.highCount));
    return '<button type="button" class="skday'+on+td+'" onclick="PW.skDay(\''+esc(c.day)+'\')">'
      + '<div class="top"><b>'+esc(c.label)+'</b><span>'+esc(c.md)+' '+esc(c.weekday)+'</span></div>'
      + '<div class="cnt">'+cnt(c.count)+'<span>个</span></div>'
      + '<div class="sub">'+subBits.join(' · ')+'</div></button>';
  }).join('');

  var kw = ($('pwSkSearch') ? $('pwSkSearch').value : '').trim();
  var list = (SK.rows || []).filter(function(x){
    if(SK_DAY && (!x.futureDates || x.futureDates.indexOf(SK_DAY) < 0)) return false;
    if(SK_FILTER === 'today' && x.eta !== 0) return false;
    if(SK_FILTER === 'tomorrow' && x.eta !== 1) return false;
    if(SK_FILTER === 'd3' && x.eta > 3) return false;
    if(SK_FILTER === 'high' && x.confidence !== '高') return false;
    if(SK_FILTER === 'verified' && !x.probeVerified) return false;
    if(kw && !_matchQ(String(x.skuId) + ' ' + String(x.itemName), kw)) return false;
    return true;
  }).slice();

  // 默认按临近时间（eta 升序 → 进行中/官方预告优先 → 结束/开场时刻）排序，也支持点表头切换
  var realP = function(x){
    if(num(x.realSeckillPrice) !== null) return x.realSeckillPrice;
    if(num(x.officialPrice) !== null) return x.officialPrice;
    return num(x.estSeckillPrice);
  };
  if(SK_SORT && (SK_SORT.k !== 'eta' || SK_SORT.d !== 1)){
    list.sort(function(a, b){
      var ka = 0, kb = 0;
      if(SK_SORT.k === 'eta'){
        ka = Number(a.eta || 0); kb = Number(b.eta || 0);
      } else if(SK_SORT.k === 'dropPct'){
        ka = Number(a.dropPct || 0); kb = Number(b.dropPct || 0);
      } else if(SK_SORT.k === 'spread'){
        var pa = realP(a), pb = realP(b);
        ka = (pa !== null && num(a.supplyGross) !== null) ? (pa - a.supplyGross) : 99999;
        kb = (pb !== null && num(b.supplyGross) !== null) ? (pb - b.supplyGross) : 99999;
      } else if(SK_SORT.k === 'period'){
        ka = Number(a.period || 99); kb = Number(b.period || 99);
      }
      if(ka !== kb) return (ka - kb) * SK_SORT.d;
      return (Number(a.eta || 0) - Number(b.eta || 0)) || ((Number(b.amt || 0)) - (Number(a.amt || 0)));
    });
  }

  var cntEl = $('pwSkCount');
  if(cntEl){
    var dSum = 0, dN = 0, spSum = 0, spN = 0;
    list.forEach(function(x){
      var dp = num(x.dropPct);
      if(dp !== null){ dSum += dp; dN++; }
      var rp = realP(x), sg = num(x.supplyGross);
      if(rp !== null && sg !== null){ spSum += (rp - sg); spN++; }
    });
    cntEl.textContent = '显示 ' + list.length + ' / ' + (SK.rows || []).length + ' 个'
      + (dN ? (' · 平均较常规 ' + fx(dSum / dN, 1) + '%') : '')
      + (spN ? (' · 平均价差 ' + money(spSum / spN)) : '')
      + (SK_DAY ? ('（已按 ' + SK_DAY.slice(5) + ' 筛选，再点一次取消）') : '');
  }
  if(!list.length){
    box.innerHTML = '<div class="pwempty">当前筛选条件下没有符合的周期秒杀 SKU。</div>';
    return;
  }
  var arw = function(k){ return SK_SORT.k === k ? (SK_SORT.d > 0 ? ' ↑' : ' ↓') : ''; };
  box.innerHTML = '<div class="tblwrap long" style="margin-top:10px"><table class="sktbl"><thead><tr>'
    + '<th class="l noSort">商品</th>'
    + '<th class="l" style="cursor:pointer" onclick="PW.skSort(\'eta\')" title="默认按最近一场秒杀的临近时间由近到远排序">状态 / 最近场次' + arw('eta') + '</th>'
    + '<th class="n" style="cursor:pointer" onclick="PW.skSort(\'dropPct\')" title="优先展示真实券后到手价，点击按相对常规价降幅排序">真实到手 / 秒杀价' + arw('dropPct') + '</th>'
    + '<th class="n" style="cursor:pointer" onclick="PW.skSort(\'spread\')" title="按真实到手价 - 采购价排序，负数倒挂越靠前">采购 / 价差' + arw('spread') + '</th>'
    + '<th class="l" style="cursor:pointer" onclick="PW.skSort(\'period\')" title="点击按周期天数排序">周期规律与依据' + arw('period') + '</th>'
    + '<th class="l noSort">近期历史秒杀日</th>'
    + '</tr></thead><tbody>'
    + list.map(function(x){
        var img = x.img ? '<img src="'+esc(x.img)+'" alt="" loading="lazy">' : '<span class="pwph"></span>';
        var psk = x.probeSeckill || null;
        var tMd = (x.targetDate || '').slice(5);
        var nMd = (x.nextDate || '').slice(5);

        // 1) 状态 / 最近场次（紧凑两行：徽章 + 场次日期；副行动态倒计时 + 下轮周期）
        var stPill = x.status === 'active' ? '秒杀中'
          : (x.status === 'preview_today' ? '今日预告'
          : (x.status === 'preview' ? '明日预告'
          : (x.status === 'today' ? '预计今日'
          : (x.status === 'pending' ? '暂常规价'
          : (x.status === 'missed' ? '今日轮空'
          : (x.status === 'tomorrow' ? '预计明日' : '周期预测'))))));
        var dtTxt = x.eta === 0 ? ('今天 ' + tMd)
          : (x.eta === 1 ? ('明天 ' + tMd)
          : (x.eta === 2 ? ('后天 ' + tMd)
          : (x.eta + '天后 ' + tMd)));
        var dtCls = x.eta === 0 ? ' down' : '';
        var dtStyle = x.eta === 1 ? ' style="color:#b45309"' : '';
        var remTxt = skRemainTxt(psk);
        var sessSubBits = [];
        if(psk && psk.on && remTxt) sessSubBits.push(remTxt);
        else if(psk && psk.upcoming){
          if(x.previewStartStr) sessSubBits.push(x.previewStartStr + ' 开');
          if(remTxt) sessSubBits.push(remTxt);
        } else if(x.missedToday){
          sessSubBits.push('今日实测未开');
        }
        sessSubBits.push('下轮 ' + nMd);
        var needProbeBtn = !psk && x.eta <= 1;
        var sessHtml = '<div class="sksess-row"><span class="skst skst-'+x.status+'">'+stPill+'</span>'
          + '<span class="sksess-dt'+dtCls+'"'+dtStyle+'>'+esc(dtTxt)+'</span>'
          + (needProbeBtn ? '<button type="button" class="skprobe-mini" data-sku="'+esc(x.skuId)+'" onclick="event.stopPropagation();PW.probeOne(this)" title="打开京东商品页实时核验秒杀或明日预告">核验</button>' : '')
          + '</div><div class="pwsub">' + esc(sessSubBits.join(' · ')) + '</div>';

        // 2) 真实到手 / 秒杀价（直接把真正消费者到手价放最大最醒目位置！）
        var mainP = realP(x);
        var offP = num(x.officialPrice);
        var curP = num(x.curRealPrice) !== null ? x.curRealPrice : num(x.probePrice);
        var hasCpn = !!(x.probeCoupon && x.status === 'active');
        var hasLowerCoupon = (x.status === 'active' && offP !== null && mainP !== null && mainP < offP - 0.05);
        var tagHtml = '';
        if(x.status === 'active'){
          if(hasCpn) tagHtml = '<span class="pwbadge pb-coupon" style="margin-left:4px">'+esc(x.probeCoupon)+'</span>';
          else if(hasLowerCoupon) tagHtml = '<span class="pwbadge pb-coupon" style="margin-left:4px">券后到手</span>';
          else if(offP !== null) tagHtml = '<span class="skprice-tag sktag-off">秒杀价</span>';
          else tagHtml = '<span class="skprice-tag sktag-off">已降价</span>';
        } else if(x.status === 'preview' || x.status === 'preview_today'){
          tagHtml = '<span class="skprice-tag sktag-pre">预告价</span>';
        } else {
          tagHtml = '<span class="skprice-tag sktag-est">预计</span>';
        }
        var priceSubBits = [];
        if(hasLowerCoupon){
          priceSubBits.push('秒杀标价 ' + money(offP));
        } else if(x.status !== 'active' && curP !== null){
          priceSubBits.push('当前 ' + money(curP) + (x.probeCoupon ? (' ' + x.probeCoupon) : ''));
        } else if(x.status !== 'active' && num(x.todayPrice) !== null){
          priceSubBits.push('今日均 ' + money(x.todayPrice));
        }
        priceSubBits.push('常规 ' + money(x.normalPrice) + ' (' + fx(x.dropPct, 1) + '%)');
        var priceColor = (x.status === 'preview' || x.status === 'preview_today') ? ' style="color:#b45309"' : '';
        var priceCls = (x.status === 'preview' || x.status === 'preview_today') ? 'skprice-main' : 'skprice-main down';
        var priceHtml = '<div><span class="'+priceCls+'"'+priceColor+'>'+money(mainP)+'</span>'+tagHtml+'</div>'
          + '<div class="pwsub">' + esc(priceSubBits.join(' · ')) + '</div>';

        // 3) 采购 / 价差（严格用真实到手价 - 采购价，真实倒挂一目了然！）
        var sup = num(x.supplyGross);
        var supHtml = '<span class="flat">—</span>';
        if(sup !== null && sup > 0){
          var spDiff = mainP !== null ? Number((mainP - sup).toFixed(2)) : null;
          if(spDiff !== null && spDiff < 0){
            supHtml = '<span>' + money(sup) + '</span>'
              + '<div class="pwsub"><span class="pwbadge pb-invert" title="真实到手价低于采购价，采销亏本补贴">倒挂 ' + fx(spDiff, 2) + '元</span></div>';
          } else if(spDiff !== null){
            supHtml = '<span>' + money(sup) + '</span>'
              + '<div class="pwsub">差 +' + fx(spDiff, 2) + '元</div>';
          } else {
            supHtml = '<span>' + money(sup) + '</span>';
          }
        }

        // 4) 周期规律与依据（单行主标不折行）
        var evSub = [];
        if(x.qtyRatio >= 1.2) evSub.push('销量 ' + fx(x.qtyRatio, 1) + '×');
        if(x.dipSpreadPct !== null && x.dipSpreadPct !== undefined) evSub.push('波动 ±' + fx(x.dipSpreadPct, 1) + '%');
        var cycHtml = '<div><b>每 '+x.period+' 天</b>'
          + '<span class="skconf '+(x.confidence==='高'?'skconf-hi':'skconf-mid')+'">'+x.confidence+' '+x.exactHits+'/'+x.totalGaps+'</span>'
          + (x.probeVerified ? '<span class="skver" title="商品页已验证京东秒杀/官方预告：'+esc((x.probeDates||[]).join('、') || tMd)+'">已验证</span>' : '')
          + '</div>'
          + (evSub.length ? '<div class="pwsub">'+evSub.join(' · ')+'</div>' : '');

        // 5) 近期历史秒杀日（固定单行横排最近 5 次，彻底杜绝竖向堆叠）
        var recDips = (x.historyDips || []).slice(-5);
        var chips = recDips.map(function(h){
          var isTd = (h.day === SK.today);
          return '<span class="skchip'+(isTd?' today':'')+'" title="'+esc(h.day)+' 商智均价 '+money(h.price)+'（'+fx(h.dropPct,1)+'%）">'
            + esc(h.day.slice(5)) + '</span>';
        }).join('');

        var copyP = (x.status === 'active' && mainP !== null) ? mainP
                  : (curP !== null ? curP
                  : (num(x.todayPrice) !== null ? x.todayPrice
                  : (num(x.latestPrice) !== null ? x.latestPrice : x.normalPrice)));

        return '<tr class="pwrow" data-sku="'+esc(x.skuId)+'" onclick="PW.openModal(\''+esc(x.skuId)+'\')">'
          + '<td class="l sk-nm-cell"><div class="pwsku">'+copyBtn(x.skuId, x.itemName, copyP)+watchBtn(x.skuId)+img
            + '<div><div class="nm" title="'+esc(x.itemName)+'">'+esc(shortName(x.itemName)||x.skuId)+'</div>'
            + '<div class="id">'+skuLink(x.skuId)+'</div></div></div></td>'
          + '<td class="l">'+sessHtml+'</td>'
          + '<td>'+priceHtml+'</td>'
          + '<td>'+supHtml+'</td>'
          + '<td class="l">'+cycHtml+'</td>'
          + '<td class="l"><div class="skchips">'+chips+'</div></td>'
          + '</tr>';
      }).join('')
    + '</tbody></table></div>';
  // 近期已改常规价而自动剔除的 SKU 透明展示（折叠条）
  var paused = SK.paused || [];
  if(paused.length){
    box.innerHTML += '<details class="skpaused"><summary>已自动移出 ' + paused.length
      + ' 个「近期改常规价 / 原周期暂停」的商品（点击查看）</summary>'
      + '<div class="skpaused-list">'
      + paused.map(function(p){
          return '<span class="skpaused-item" onclick="PW.openModal(\''+esc(p.skuId)+'\')" title="'+esc(p.itemName)+'｜'+esc(p.reason)+'">'
            + '<b>'+esc(shortName(p.itemName)||p.skuId)+'</b>'
            + '<span class="pwsub">原每'+p.period+'天 · '+money(p.oldBase)+' → 常态 '+money(p.newBase)+'</span></span>';
        }).join('')
      + '</div></details>';
  }
}

/* 今日实时：商智 realtime 口径（今天 00:00 到此刻，对比昨天同一时刻）
   降价的行会自动去前台商品页探寻原因；商品页展示价带回后当作「今日前台价」，
   商智成交均价作为小字对照，活动标识（秒杀/百补/便宜包邮…）单独一列。 */
function loadRt(acc){
  var m = $('pwRtMsg'), box = $('pwRtBody');
  if(!m || !box) return;
  var qm = $('pwQtyMsg'), qb = $('pwQtyBody');
  m.textContent = '读取今日实时…';
  box.innerHTML = '';
  if(qm) qm.textContent = '读取今日实时…';
  if(qb) qb.innerHTML = '';
  fetch('/api/price/realtime?account=' + encodeURIComponent(acc || $('pwAcc').value),
        {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){ m.textContent = j.error || '今天还没有实时数据'; qtyRank(j); return; }
      RT = j;
      var diff = '';
      var a = num(j.avgPrice), b = num(j.cmpAvgPrice);
      if(a !== null && b){
        var p = (a - b) / b * 100;
        var cls = p > 0.05 ? 'up' : (p < -0.05 ? 'down' : 'flat');
        diff = '（昨日同刻 ' + money(b) + '，<span class="' + cls + '">'
             + (p > 0 ? '↑' : (p < 0 ? '↓' : '·')) + ' ' + fx(Math.abs(p), 2) + '%</span>）';
      }
      m.innerHTML = (j.account === 'all' ? '<b>全部账号</b>　' : '')
        + '截至 <b>' + esc(j.at || '—') + '</b>'
        + '　成交 <b>' + cnt(j.qty) + '</b> 件 / ' + money(j.amt)
        + '　全店均价 <b>' + money(j.avgPrice) + '</b>' + diff
        + '　涨 <span class="up">' + cnt(j.up) + '</span> / 跌 <span class="down">' + cnt(j.down) + '</span>'
        + (j.probe && j.probe.count
            ? '　商品页已探寻 <b>' + cnt(j.probe.count) + '</b> 个' : '');
      var tbLive = $('tabBadgeLive');
      if(tbLive) tbLive.textContent = '涨' + cnt(j.up) + '/跌' + cnt(j.down);
      qtyRank(j);
      var list = (j.rows || []).filter(function(r){
        var p = num(r.price), c = num(r.cmpPrice);
        return p !== null && c !== null && Math.abs(p - c) > 1;
      });
      function frontOf(r){
        var up = num(r.unionPrice);
        if(up !== null) return up;
        var pp = num(r.probePrice);
        return pp !== null ? pp : num(r.price);
      }
      function diffOf(r){
        var f = frontOf(r), c = num(r.cmpPrice);
        return (f !== null && c !== null) ? (f - c) : (num(r.price) - c);
      }
      list.sort(function(a2, b2){
        return Math.abs(diffOf(b2)) - Math.abs(diffOf(a2));
      });
      if(!list.length){
        box.innerHTML = '<div class="pwsub">今天还没有「变动超过 ¥1」的 SKU。</div>';
        return;
      }
      var downList = [], upList = [];
      list.forEach(function(r){
        var d = diffOf(r);
        if(d < 0 || (d === 0 && num(r.price) < num(r.cmpPrice))) downList.push(r);
        else upList.push(r);
      });
      function renderRtSide(title, cls, items, emptyTxt){
        var head = '<div class="pwrthead"><span class="' + cls + '">' + title + '</span>'
          + '<span class="sub">变动超过 ¥1 的 ' + items.length + ' 个 · 按变动金额排序</span></div>';
        if(!items.length){
          return '<div class="pwrtcol">' + head + '<div class="pwrtempty">' + emptyTxt + '</div></div>';
        }
        return '<div class="pwrtcol">' + head
          + '<div class="pwrtlist"><table><thead><tr>'
          + '<th class="l noSort">商品</th>'
          + '<th class="n noSort">今日前台价</th><th class="n noSort">昨日同刻</th>'
          + '<th class="n noSort">变动</th><th class="l noSort">活动图标</th>'
          + '<th class="n noSort">今日件数</th>'
          + '</tr></thead><tbody>'
          + items.map(function(r){
              var front = frontOf(r);
              var cmp = num(r.cmpPrice);
              var d = (front !== null && cmp !== null) ? front - cmp : null;
              var extra = d === null ? '' : ((d > 0 ? '+' : '') + fx(d, 2) + ' 元');
              var pct = (d !== null && cmp) ? (d / cmp * 100) : r.changePct;
              var tag = priceTags(r) || badges(r.probeBadges, r.probeSeckill);
              return '<tr class="pwrow" data-sku="' + esc(r.skuId)
                + '" onclick="PW.pickSku(this.getAttribute(\'data-sku\'))">'
                + '<td class="l"><div class="pwitemcell">'
                + copyBtn(r.skuId, r.itemName, front) + watchBtn(r.skuId)
                + '<div class="pwitemtxt"><div class="nm" title="' + esc(r.itemName) + '">'
                + esc(shortName(r.itemName) || r.skuId) + '</div>'
                + '<div class="id">' + skuLink(r.skuId) + '</div></div></div></td>'
                + '<td title="' + esc(r.probePriceText || '') + '">'
                + '<span class="pwcur">' + money(front) + '</span>'
                + '</td>'
                + '<td>' + money(r.cmpPrice) + '</td>'
                + '<td>' + pctCell(pct, extra) + '</td>'
                + '<td class="l">' + tag + '</td>'
                + '<td>' + cnt(r.qty) + '</td></tr>';
            }).join('')
          + '</tbody></table></div></div>';
      }
      box.innerHTML = '<div class="pwrtsplit">'
        + renderRtSide('降价榜', 'down', downList, '今天还没有降价超过 ¥1 的 SKU')
        + renderRtSide('涨价榜', 'up', upList, '今天还没有涨价超过 ¥1 的 SKU')
        + '</div>';
      // 降价的行自动探寻一次（每次会话只自动跑一次，结果当天复用）；
      // 如果服务端已经有探寻任务在跑（刷新页面 / 另一个标签），接着显示进度
      var drops = list.filter(function(r){
        var p = num(r.price), c = num(r.cmpPrice);
        return p !== null && c !== null && p < c - 0.01;
      });
      fetch('/api/price/probe/status', {cache:'no-store'})
        .then(function(r){ return r.json(); })
        .then(function(s){
          if(s.active && !PROBE_BUSY){ PROBE_BUSY = true; pollProbe(); return; }
          maybeAutoProbe(drops);
        })
        .catch(function(){ maybeAutoProbe(drops); });
    })
    .catch(function(){ m.textContent = '读取今日实时失败'; });
}

/* 销量变动榜：今日 00:00 到此刻 vs 昨天同一时刻，按件数变动排序 */
function qtyRank(j){
  var m = $('pwQtyMsg'), box = $('pwQtyBody');
  if(!m || !box) return;
  if(!j || !j.ok){
    m.textContent = (j && j.error) || '今天还没有实时数据';
    box.innerHTML = '';
    return;
  }
  var all = [];
  (j.rows || []).forEach(function(r){
    var q = num(r.qty), c = num(r.cmpQty);
    if(q === null) q = 0;
    if(c === null) c = 0;
    // 件数太少的榜噪声大：今日、昨日同刻都不到 3 件的不进榜
    if(Math.max(q, c) < 3) return;
    all.push({r: r, q: q, c: c, d: q - c, pct: c > 0 ? (q - c) / c * 100 : null});
  });
  var up = 0, down = 0;
  all.forEach(function(x){ if(x.d > 0) up++; else if(x.d < 0) down++; });
  m.innerHTML = (j.account === 'all' ? '<b>全部账号</b>　' : '')
    + '截至 <b>' + esc(j.at || '—') + '</b>'
    + '　件数增加 <span class="up">' + cnt(up) + '</span> / 减少 <span class="down">' + cnt(down) + '</span>'
    + '　<span class="flat">只列今日/昨日同刻件数 ≥3 的 SKU，按变动件数排序</span>';
  var cmpQtyItem = function(a, b){
    var x = Math.abs(b.d) - Math.abs(a.d);
    if(x !== 0) return x;
    return Math.abs(b.pct || 0) - Math.abs(a.pct || 0);
  };
  var downAll = all.filter(function(x){ return x.d < 0; }).sort(cmpQtyItem);
  var upAll = all.filter(function(x){ return x.d > 0; }).sort(cmpQtyItem);
  if(!downAll.length && !upAll.length){
    box.innerHTML = '<div class="pwsub">今天还没有可比的销量数据。</div>';
    return;
  }
  function renderQtySide(title, cls, items, total, emptyTxt){
    var head = '<div class="pwrthead"><span class="' + cls + '">' + title + '</span>'
      + '<span class="sub">前 ' + items.length + ' / 共 ' + total + ' 个 · 按变动件数排序</span></div>';
    if(!items.length){
      return '<div class="pwrtcol">' + head + '<div class="pwrtempty">' + emptyTxt + '</div></div>';
    }
    return '<div class="pwrtcol">' + head
      + '<div class="pwrtlist"><table><thead><tr>'
      + '<th class="l noSort">商品</th>'
      + '<th class="n noSort">今日</th><th class="n noSort">昨日</th>'
      + '<th class="n noSort">变动</th><th class="n noSort">今日价</th>'
      + '<th class="l noSort">活动图标</th></tr></thead><tbody>'
      + items.map(function(x){
          var r = x.r;
          var front = realPriceOf(r);
          var dcls = x.d > 0 ? 'up' : (x.d < 0 ? 'down' : 'flat');
          var dtxt = (x.d > 0 ? '+' : '') + cnt(x.d);
          var pctTxt = '';
          if(x.pct === null){
            pctTxt = '新增';
          } else {
            var ap = Math.abs(x.pct);
            var arw = x.pct > 0.05 ? '↑ ' : (x.pct < -0.05 ? '↓ ' : '· ');
            pctTxt = arw + (ap >= 100 ? cnt(Math.round(ap)) : fx(ap, 1)) + '%';
          }
          var chgCell = '<span class="delta ' + dcls + '">' + dtxt + '</span>'
            + '<div class="pwsub">' + pctTxt + '</div>';
          var tag = priceTags(r) || '<span class="flat">—</span>';
          return '<tr class="pwrow" data-sku="' + esc(r.skuId) + '" onclick="PW.pickSku(this.getAttribute(\'data-sku\'))">'
            + '<td class="l"><div class="pwitemcell">'
            + copyBtn(r.skuId, r.itemName, front) + watchBtn(r.skuId)
            + '<div class="pwitemtxt"><div class="nm" title="' + esc(r.itemName) + '">' + esc(shortName(r.itemName) || r.skuId) + '</div>'
            + '<div class="id">' + skuLink(r.skuId) + '</div></div></div></td>'
            + '<td><b>' + cnt(x.q) + '</b></td><td>' + cnt(x.c) + '</td>'
            + '<td>' + chgCell + '</td>'
            + '<td><span class="pwcur">' + money(front) + '</span></td>'
            + '<td class="l">' + tag + '</td></tr>';
        }).join('')
      + '</tbody></table></div></div>';
  }
  box.innerHTML = '<div class="pwrtsplit">'
    + renderQtySide('销量下降榜', 'down', downAll.slice(0, 10), downAll.length, '暂无销量下降的 SKU')
    + renderQtySide('销量上涨榜', 'up', upAll.slice(0, 10), upAll.length, '暂无销量上涨的 SKU')
    + '</div>';
}

/* 自动探寻：本会话只触发一次，跳过 15 分钟内已探过的 SKU（服务端也会再筛一遍） */
function maybeAutoProbe(drops){
  if(PROBE_BUSY || !drops.length) return;
  var key = 'pwProbe:' + String(INIT.today || '');
  try {
    if(sessionStorage.getItem(key) === '1') return;
    sessionStorage.setItem(key, '1');
  } catch(e) {}
  var todo = drops.filter(function(r){ return !r.probeAt; });
  if(!todo.length) return;
  // 自动只探前 15 个（按变动金额已排序），避免一开页面就占用浏览器好几分钟
  startProbe(todo.slice(0, 15).map(function(r){ return r.skuId; }).join(','), false);
}

function startProbe(skus, force){
  var m = $('pwRtMsg');
  var ids = String(skus || '').split(',').filter(Boolean);
  if(!ids.length){ if(m) m.textContent = '没有需要探寻的 SKU'; return; }
  // 直接发给服务端队列：若已有商品页探寻在跑或热保活中，服务端自动追加到同一浏览器会话连续执行，绝不冲突、不重开浏览器
  var wasBusy = PROBE_BUSY;
  PROBE_BUSY = true;
  if(m){
    m.textContent = wasBusy
      ? ('已追加 ' + ids.length + ' 个 SKU 到商品页探寻队列（复用同一浏览器）…')
      : ('正在前往商品页探寻 ' + ids.length + ' 个 SKU（复用单浏览器队列，每个约 3~5 秒）…');
  }
  fetch('/api/price/probe?skus=' + encodeURIComponent(ids.join(','))
        + '&account=' + encodeURIComponent($('pwAcc').value)
        + (force ? '&force=1' : ''), {method:'POST'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){
        if(!wasBusy) PROBE_BUSY = false;
        if(m) m.textContent = '探寻未启动：' + (j.error || '');
        return;
      }
      if(!j.total && !j.queued){ PROBE_BUSY = false; afterProbe(); return; }
      if(!wasBusy) pollProbe();
    })
    .catch(function(err){ if(!wasBusy) PROBE_BUSY = false; if(m) m.textContent = '探寻启动失败：' + err; });
}

/* 一轮探寻队列清空：刷新今日实时、夜间核算与秒杀预测卡片 */
function afterProbe(){
  loadRt($('pwAcc').value);
  loadSnap($('pwAcc').value);
  loadForecast($('pwAcc').value);
}

function pollProbe(){
  var m = $('pwRtMsg'), sm = $('pwSkMsg');
  fetch('/api/price/probe/status', {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(s){
      if(s.active){
        var qTxt = s.queueLen ? (' · 队列余 ' + cnt(s.queueLen) + ' 个') : '';
        var txt = '商品页核验中 ' + cnt(s.done) + '/' + cnt(s.total)
          + '（成功 ' + cnt(s.okCount) + ' / 失败 ' + cnt(s.failCount) + '）'
          + (s.current ? (' · ' + s.current) : '') + qTxt + '…';
        if(m) m.textContent = txt;
        if(sm && CUR_TAB === 'seckill') sm.textContent = txt;
        setTimeout(pollProbe, 2200);
        return;
      }
      PROBE_BUSY = false;
      if(s.error){
        if(m) m.textContent = '探寻失败：' + String(s.error).slice(0, 200)
          + '（可点「探寻今日价」重试）';
        return;
      }
      afterProbe();
    })
    .catch(function(){ setTimeout(pollProbe, 3000); });
}

/* 夜间核算卡片固定看「核算日变动最大的 6 个」 */
function snapList(j){
  var list = (j.rows || []).filter(function(r){
    var n = num(r.changeDodPct);
    return n !== null && Math.abs(n) >= 2 && num(r.qty) >= 5;
  });
  list.sort(function(a, b){
    return Math.abs(num(b.changeDodPct)) - Math.abs(num(a.changeDodPct));
  });
  return list.slice(0, 6);
}

/* 夜间自动核算：折叠为单行摘要条，按需展开，不再占主屏空间也不自动抢浏览器探寻 */
function loadSnap(acc){
  var m = $('pwAutoMsg'), box = $('pwAutoBody'), sum = $('pwAutoSum');
  if(!m || !box) return;
  SNAP = null;
  m.textContent = '读取最近一次夜间核算…';
  if(sum) sum.textContent = '读取中…';
  box.innerHTML = '';
  fetch('/api/price/snapshot?account=' + encodeURIComponent(acc || $('pwAcc').value),
        {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){
        m.textContent = j.error || '还没有核算记录';
        if(sum) sum.textContent = j.error || '暂无核算记录';
        return;
      }
      SNAP = j;
      var allMode = !!(j.all && j.all.length);
      var at = String(j.generatedAt || '').replace('T', ' ').slice(0, 16);
      var list = snapList(j);
      if(sum){
        sum.innerHTML = '最近核算 <b>' + esc(j.day) + '</b>'
          + ' · 涨 <span class="up">' + cnt(j.up) + '</span> / 跌 <span class="down">' + cnt(j.down) + '</span>'
          + ' · 均价 <b>' + money(j.avgPrice) + '</b>'
          + ' · 异动 <b>' + list.length + '</b> 个（点击展开）';
      }
      m.innerHTML = (allMode ? '<b>全部账号（按 SKU 合并）</b>　' : '') + '最近核算 <b>' + esc(j.day) + '</b>'
        + (at ? '（' + esc(at) + '）' : '')
        + '　核算日有成交 <b>' + cnt(j.skuCount) + '</b> 个 SKU'
        + '　涨 <span class="up">' + cnt(j.up) + '</span> / 跌 <span class="down">' + cnt(j.down) + '</span>'
        + '　核算日均价 <b>' + money(j.avgPrice) + '</b>（成交 ' + cnt(j.qty) + ' 件）';
      var y = parseIso(INIT.today);
      if(y){
        y.setDate(y.getDate() - 1);
        if(j.day < iso(y)){
          m.innerHTML += '　<span class="flat">（' + iso(y)
            + ' 的商智还没出数，白天会自动补抓后重算）</span>';
        }
      }
      if(!list.length){
        box.innerHTML = '<div class="pwsub">核算日没有「变动 ≥2% 且件数 ≥5」的 SKU。</div>';
        return;
      }
      box.innerHTML = '<div class="tblwrap short" style="margin-top:8px"><table><thead><tr>'
        + '<th class="l noSort">商品（核算日变动最大的 6 个）</th>'
        + '<th class="n noSort">今日前台价</th><th class="n noSort">核算日前台价</th>'
        + '<th class="n noSort">今日变动</th><th class="n noSort">核算日件数</th>'
        + '</tr></thead><tbody>'
        + list.map(function(r){
            var tp = num(r.todayPrice);
            var fromProbe = num(r.probePrice) !== null;
            var hasBadge = (r.probeBadges && r.probeBadges.length)
              || (r.probeSeckill && num(r.probeSeckill.price) !== null);
            var todayCell = tp !== null
              ? ('<span class="pwcur">' + money(tp) + '</span> '
                 + (fromProbe && hasBadge ? badges(r.probeBadges, r.probeSeckill) : '')
                 + '<div class="pwsub">' + (fromProbe ? '商品页' : '商智实时') + '</div>')
              : '<span class="flat">待探寻</span>';
            var snapSub = num(r.changeDodPct) !== null
              ? ('核算日较上次 ' + fx(r.changeDodPct, 1) + '%') : '';
            var chg = num(r.todayChangePct);
            var chgExtra = num(r.todayChange) !== null
              ? ((r.todayChange > 0 ? '+' : '') + fx(r.todayChange, 2) + ' 元') : '';
            return '<tr class="pwrow" data-sku="' + esc(r.skuId) + '" onclick="PW.pickSku(this.getAttribute(\'data-sku\'))">'
              + '<td class="l"><div class="pwitemcell">'
              + copyBtn(r.skuId, r.itemName, tp !== null ? tp : r.priceLatest)
              + '<div class="pwitemtxt"><div class="nm" title="' + esc(r.itemName) + '">' + esc(shortName(r.itemName) || r.skuId) + '</div>'
              + '<div class="id">' + skuLink(r.skuId) + '</div></div></div></td>'
              + '<td>' + todayCell + '</td>'
              + '<td>' + money(r.priceLatest)
                + (snapSub ? '<div class="pwsub">' + snapSub + '</div>' : '') + '</td>'
              + '<td>' + (chg !== null ? pctCell(chg, chgExtra) : '<span class="flat">—</span>') + '</td>'
              + '<td>' + cnt(r.qty) + '</td></tr>';
          }).join('')
        + '</tbody></table></div>';
    })
    .catch(function(){
      m.textContent = '读取夜间核算记录失败';
      if(sum) sum.textContent = '读取失败';
    });
}

function setTab(name){
  if(['live', 'promo', 'watch', 'seckill', 'table', 'super'].indexOf(name) < 0) name = 'live';
  CUR_TAB = name;
  var tabs = document.querySelectorAll('.pwTab');
  for(var i = 0; i < tabs.length; i++){
    tabs[i].classList.toggle('on', tabs[i].getAttribute('data-tab') === name);
  }
  var panes = document.querySelectorAll('.pwPane');
  for(var j = 0; j < panes.length; j++){
    panes[j].classList.toggle('on', panes[j].getAttribute('data-pane') === name);
  }
  try { sessionStorage.setItem('pwTab', name); } catch(e) {}
  if(name === 'table' && CH){ setTimeout(function(){ CH.resize(); }, 20); }
  if(name === 'watch'){ renderWatch(); loadWatchStatus(); }
  if(name === 'promo'){ renderPromo(); }
  if(name === 'super'){ renderSuper(); loadSuper(); }
  if(LAST) syncUrl($('pwAcc').value, $('pwStart').value, $('pwEnd').value, !!INIT.custom);
}

/* ---------------------------------------------------------------- 超补爆品（京东联盟「超补爆品」标签） */
function renderSuperStatus(){
  var st = SUPER_ST || {};
  var last = st.last || {};
  var el = $('superCfgStatus');
  if(el){
    var bits = [];
    if(last.updatedAt){
      bits.push('最近扫描 <b>' + esc(String(last.updatedAt).replace('T',' ').slice(0,16)) + '</b>');
      bits.push('范围 <b>' + esc((last.accountLabels || last.accounts || []).join('、') || '—') + '</b>');
      bits.push('已查 <b>' + cnt(last.checked) + '/' + cnt(last.total) + '</b>');
      bits.push('超补爆品 <b style="color:#dc2626">' + cnt(last.matched) + '</b> 个');
    } else {
      bits.push('还没有扫描记录');
    }
    if(st.active){
      bits.push('<b style="color:var(--primary)">' + esc(st.message || '扫描中…') + '</b>');
    } else if(st.error){
      bits.push('<span style="color:var(--redink)">上次失败：' + esc(st.error) + '</span>');
    }
    el.innerHTML = bits.join(' · ');
  }
  var msgEl = $('superMsg');
  if(msgEl && !st.active && st.message && !st.error){
    msgEl.className = 'un-msg ok';
    msgEl.textContent = st.message;
  }
  var rb = $('superRunBtn'), sb = $('superStopBtn'), tabRun = $('pwSuperRunBtn');
  if(rb){ rb.style.display = st.active ? 'none' : ''; }
  if(tabRun){ tabRun.style.display = st.active ? 'none' : ''; }
  if(sb){ sb.style.display = st.active ? '' : 'none'; }
}
function renderSuperCfg(){
  var st = SUPER_ST || {};
  var cfg = st.config || {};
  var scopes = st.scopeOptions || [];
  var accs = st.accountOptions || [];
  var box = $('superScopeBox');
  if(box){
    var sel = cfg.accounts || [];
    box.innerHTML = scopes.length ? scopes.map(function(a){
      var on = sel.indexOf(a.key) >= 0;
      return '<label class="purp-chk p-jzt' + (on ? ' on' : '') + '" title="勾选后扫描该账号近 30 天有成交的 SKU">'
        + '<input type="checkbox" value="' + esc(a.key) + '"' + (on ? ' checked' : '') + '>' + esc(a.label) + '</label>';
    }).join('') : '<span class="hint" style="margin:0">没有可选的商智账号</span>';
    var cbs = box.querySelectorAll('input[type=checkbox]');
    for(var i=0;i<cbs.length;i++){
      cbs[i].addEventListener('change', function(){
        this.parentNode.classList.toggle('on', this.checked);
      });
    }
  }
  var selEl = $('superUnionAcc');
  if(selEl){
    selEl.innerHTML = accs.map(function(a){
      return '<option value="' + esc(a.key) + '"' + (a.key === cfg.account ? ' selected' : '') + '>' + esc(a.label) + '</option>';
    }).join('');
    if(cfg.account) selEl.value = cfg.account;
  }
  if($('superAuto')) $('superAuto').checked = cfg.auto !== false;
  renderSuperStatus();
}
function superCfgFromUi(){
  var box = $('superScopeBox');
  var accounts = [];
  var hasBox = !!(box && box.querySelectorAll('input[type=checkbox]').length);
  if(hasBox){
    var cbs = box.querySelectorAll('input[type=checkbox]');
    for(var i=0;i<cbs.length;i++){ if(cbs[i].checked) accounts.push(cbs[i].value); }
  }
  var account = $('superUnionAcc') ? $('superUnionAcc').value : '';
  var auto = $('superAuto') ? !!$('superAuto').checked : true;
  if(!hasBox && SUPER_ST && SUPER_ST.config){
    accounts = (SUPER_ST.config.accounts || []).slice();
    if(!account) account = SUPER_ST.config.account || '';
  }
  return {accounts: accounts, account: account, auto: auto};
}
function renderSuper(){
  var box = $('pwSuperBody'), msgEl = $('pwSuperMsg'), cntEl = $('pwSuperCount'), tb = $('tabBadgeSuper');
  var data = (SUPER && SUPER.data) || {};
  var rowsAll = data.rows || [];
  var matched = rowsAll.filter(function(x){ return x.isChaoBu; });
  var superCnt = rowsAll.filter(function(x){ return x.isSuperSubsidy; }).length;
  if(tb){
    tb.textContent = String(matched.length);
    tb.className = 'pill' + (matched.length ? ' hot' : '');
  }
  var accLbl = data.accountLabel || ((SUPER && SUPER.config && SUPER.config.account) || '—');
  var accEl = $('pwSuperAcc');
  if(accEl) accEl.textContent = '联盟账号：' + accLbl;
  if(msgEl){
    if(!data.updatedAt){
      msgEl.innerHTML = '还没有超补爆品扫描记录：点右上角「超补抓取设置」选择范围后「立即扫描」。'
        + ((SUPER && SUPER.error) ? (' <span style="color:var(--redink)">上次扫描失败：' + esc(SUPER.error) + '</span>') : '');
    } else {
      var scope = (data.accountLabels || data.accounts || []).join('、');
      var bits = '最近扫描 <b>' + esc(String(data.updatedAt).replace('T',' ').slice(0,16)) + '</b>'
        + ' · 范围 <b>' + esc(scope || '—') + '</b>'
        + ' · 已查 <b>' + cnt(data.checked) + '/' + cnt(data.total) + '</b> 个 SKU'
        + ' · 超补爆品 <b style="color:#dc2626">' + cnt(matched.length) + '</b> 个'
        + ' · 同时超级补贴 <b>' + cnt(superCnt) + '</b> 个';
      if(data.failedCount) bits += ' · 未匹配 <b>' + cnt(data.failedCount) + '</b> 个';
      if(data.source && String(data.source).indexOf('openapi') >= 0){
        bits += ' · <span title="联盟页按 SKU 查询临时限流，当前用联盟 OpenAPI 超级补贴商品池按标题精确匹配；恢复后点「立即扫描」会按 SKU 精确复核">来源：联盟 OpenAPI 商品池（标题匹配）</span>';
      }
      var errNow = (SUPER && SUPER.error) || data.error;
      if(errNow) bits += ' · <span style="color:var(--redink)">' + esc(errNow) + '</span>';
      msgEl.innerHTML = bits;
    }
  }
  if(!box) return;
  var kw = ($('pwSuperSearch') ? $('pwSuperSearch').value : '').trim();
  var list = matched.filter(function(x){
    if(kw && !_matchQ(String(x.skuId) + ' ' + String(x.name || '') + ' ' + (x.tags || []).join(' '), kw)) return false;
    return true;
  });
  list.sort(function(a, b){
    var va = Number(a.amt || 0), vb = Number(b.amt || 0);
    if(va !== vb) return vb - va;
    return Number(b.commission || 0) - Number(a.commission || 0);
  });
  if(cntEl) cntEl.textContent = '显示 ' + list.length + ' / ' + matched.length + ' 个超补爆品';
  if(!list.length){
    box.innerHTML = '<div class="pwempty">' + (data.updatedAt ? '当前筛选下没有超补爆品商品。' : '还没有扫描记录，点右上角「立即扫描」。') + '</div>';
    return;
  }
  var html = '<div class="tblwrap long"><table class="sktbl"><thead><tr>'
    + '<th class="l noSort">商品</th>'
    + '<th class="l noSort">超补标签</th>'
    + '<th class="n noSort">联盟到手价 / 券</th>'
    + '<th class="n noSort">佣金</th>'
    + '<th class="n noSort">商智最新价</th>'
    + '<th class="n noSort">采购 / 价差</th>'
    + '<th class="n noSort">成交件数 / 金额</th>'
    + '</tr></thead><tbody>';
  list.forEach(function(x){
    var sid = String(x.skuId || '');
    var r = null;
    ROWS.forEach(function(z){ if(String(z.skuId) === sid) r = z; });
    var img = x.imageUrl ? '<img src="'+esc(x.imageUrl)+'" alt="" loading="lazy">'
      : (r && r.img ? '<img src="'+esc(r.img)+'" alt="" loading="lazy">' : '<span class="pwph"></span>');
    var name = x.name || (r && r.itemName) || sid;
    var tags = (x.tags || []).map(function(t){
      var s = String(t || '');
      var cls = (s.indexOf('超补爆品') >= 0 || s.indexOf('超级补贴') >= 0) ? 'pwbadge pb-coupon' : 'pwbadge';
      return '<span class="'+cls+'">'+esc(s)+'</span>';
    }).join(' ');
    var priceSub = [];
    if(x.listPrice && x.finalPrice && Number(x.listPrice) > Number(x.finalPrice)) priceSub.push('原价 ' + money(x.listPrice));
    if(x.couponLabel) priceSub.push(x.couponLabel);
    if(x.shopName) priceSub.push(x.shopName);
    var comm = num(x.commissionShare);
    var commHtml = (comm !== null ? fx(comm, 1) + '%' : '<span class="flat">—</span>')
      + (num(x.commission) !== null ? '<div class="pwsub">预估 ¥' + fx(x.commission, 2) + '</div>' : '');
    var sz = num(r ? r.priceLatest : x.priceLatest);
    var szHtml = sz !== null ? money(sz) : '<span class="flat">—</span>';
    if(r && r.latestDay) szHtml += '<div class="pwsub">' + esc(String(r.latestDay).slice(5)) + '</div>';
    var sup = num(r ? r.supplyGross : x.supplyGross);
    var supHtml = '<span class="flat">—</span>';
    if(sup !== null && sup > 0){
      var front = num(r ? realPriceOf(r) : x.finalPrice);
      var diff = front !== null ? Number((front - sup).toFixed(2)) : null;
      supHtml = money(sup);
      if(diff !== null && diff < 0) supHtml += '<div class="pwsub"><span class="pwbadge pb-invert">倒挂 ' + fx(Math.abs(diff), 2) + '元</span></div>';
      else if(diff !== null) supHtml += '<div class="pwsub">差 +' + fx(diff, 2) + '元</div>';
    }
    var qty = r ? r.qty : x.qty, amt = r ? r.amt : x.amt;
    html += '<tr class="pwrow" data-sku="'+esc(sid)+'" onclick="PW.openModal(\''+esc(sid)+'\')">'
      + '<td class="l sk-nm-cell"><div class="pwsku">'+copyBtn(sid, name, x.finalPrice)+watchBtn(sid)+img
      + '<div><div class="nm" title="'+esc(name)+'">'+esc(shortName(name)||sid)+'</div>'
      + '<div class="id">'+skuLink(sid)+'</div></div></div></td>'
      + '<td class="l"><div class="pwbadges">'+tags+'</div></td>'
      + '<td><span class="pwcur">'+money(x.finalPrice)+'</span>'
        + (priceSub.length ? '<div class="pwsub">'+esc(priceSub.join(' · '))+'</div>' : '') + '</td>'
      + '<td>'+commHtml+'</td>'
      + '<td>'+szHtml+'</td>'
      + '<td>'+supHtml+'</td>'
      + '<td>'+cnt(qty)+'<div class="pwsub">'+money(amt)+'</div></td>'
      + '</tr>';
  });
  html += '</tbody></table></div>';
  box.innerHTML = html;
}
function loadSuper(){
  fetch('/api/price/super-subsidy', {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j || !j.ok) return;
      SUPER = j;
      SUPER_ST = j;
      renderSuperCfg();
      renderSuper();
      if(j.active && !SUPER_POLLING){ SUPER_POLLING = true; pollSuper(); }
    }).catch(function(){});
}
function pollSuper(){
  setTimeout(function(){
    fetch('/api/price/super-subsidy/status', {cache:'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if(!j || !j.ok){ SUPER_POLLING = false; return; }
        SUPER_ST = j;
        renderSuperStatus();
        if(j.active){ pollSuper(); return; }
        SUPER_POLLING = false;
        loadSuper();
      }).catch(function(){ SUPER_POLLING = false; });
  }, 2000);
}

/* ---------------------------------------------------------------- 优惠力度榜（前台价 - 采购价越小力度越大） */
function renderPromo(){
  var box = $('pwPromoBody'), msgEl = $('pwPromoMsg'), cntEl = $('pwPromoCount'), tb = $('tabBadgePromo');
  var staleCut = (LAST && LAST.staleCutoff) ? String(LAST.staleCutoff) : '';
  var allItems = [];
  ROWS.forEach(function(r){
    var sid = String(r.skuId || '');
    // 自动跳过连续 2 天以上无商智数据的旧链接（观察池内除外）
    if(staleCut && r.latestDay && String(r.latestDay) < staleCut && !WATCH_SET[sid]) return;
    var front = realPriceOf(r);
    var sup = num(r.supplyGross);
    var sz = num(r.priceLatest);
    var cpn = r.unionCoupon || r.probeCoupon || '';
    var usk = r.unionSeckill || {}, psk = r.probeSeckill || {};
    var hasSk = !!(usk.on || psk.on || (r.probeBadges || []).some(function(b){ return b && b.key === 'seckill'; }));
    var hasSub = !!(num(r.unionPrice) !== null && sz !== null && num(r.unionPrice) < sz - 0.5);
    var hasPromo = !!(cpn || hasSk || hasSub);
    var diff = (front !== null && sup !== null) ? Number((front - sup).toFixed(2)) : null;
    var diffPct = (diff !== null && sup > 0) ? (diff / sup * 100) : null;
    allItems.push({
      r: r, sid: sid, front: front, sup: sup, sz: sz,
      cpn: cpn, hasSk: hasSk, hasSub: hasSub, hasPromo: hasPromo,
      diff: diff, diffPct: diffPct, isInvert: (diff !== null && diff < 0),
      amt: num(r.amt) || 0, qty: num(r.qty) || 0
    });
  });

  var promoAll = allItems.filter(function(x){ return x.hasPromo; });
  var invertPromo = promoAll.filter(function(x){ return x.isInvert; });
  var skPromo = promoAll.filter(function(x){ return x.hasSk; });
  var cpnPromo = promoAll.filter(function(x){ return !!x.cpn; });

  if(tb){
    if(invertPromo.length){
      tb.textContent = '倒挂 ' + invertPromo.length;
      tb.className = 'pill hot';
    } else {
      tb.textContent = String(promoAll.length);
      tb.className = 'pill';
    }
  }
  if(msgEl){
    msgEl.innerHTML = '当前活跃在售 SKU 中识别出 <b>' + cnt(promoAll.length) + '</b> 个活动品'
      + '（<b style="color:#dc2626">采销倒挂/负差价 ' + cnt(invertPromo.length) + '</b> 个 · '
      + '满减券 <b>' + cnt(cpnPromo.length) + '</b> 个 · 秒杀 <b>' + cnt(skPromo.length) + '</b> 个）'
      + '　按 <b>最新前台价 − 采购价</b> 升序排列（越小力度越大，负数为采销亏本补贴）';
  }
  if(!box) return;

  var kw = ($('pwPromoSearch') ? $('pwPromoSearch').value : '').trim();
  var list = allItems.filter(function(x){
    if(PROMO_FILTER === 'promo' && !x.hasPromo) return false;
    if(PROMO_FILTER === 'invert' && !(x.hasPromo && x.isInvert)) return false;
    if(PROMO_FILTER === 'coupon' && !x.cpn) return false;
    if(PROMO_FILTER === 'seckill' && !x.hasSk) return false;
    if(kw && !_matchQ(x.sid + ' ' + String(x.r.itemName || '') + ' ' + x.cpn, kw)) return false;
    return true;
  });

  list.sort(function(a, b){
    var k = PROMO_SORT.k, d = PROMO_SORT.d;
    var va = a[k], vb = b[k];
    if(va === null || va === undefined) va = (d > 0 ? 1e18 : -1e18);
    if(vb === null || vb === undefined) vb = (d > 0 ? 1e18 : -1e18);
    if(va !== vb) return (va - vb) * d;
    return b.amt - a.amt;
  });

  if(cntEl){
    var sumAmt = 0, sumQty = 0, diffSum = 0, diffN = 0, invN = 0;
    list.forEach(function(x){
      sumAmt += x.amt || 0;
      sumQty += x.qty || 0;
      if(x.diff !== null){ diffSum += x.diff; diffN++; }
      if(x.isInvert) invN++;
    });
    cntEl.textContent = '共 ' + list.length + ' 个商品'
      + ' · 近30天成交 ' + money(sumAmt) + '（' + cnt(sumQty) + ' 件）'
      + (diffN ? (' · 平均价差 ' + fx(diffSum / diffN, 2) + ' 元') : '')
      + (invN ? (' · 倒挂 ' + invN + ' 个') : '');
  }
  if(!list.length){
    box.innerHTML = '<div class="pwempty">当前筛选下暂无符合条件的活动商品（可切到「全部在售品」或点右上角「查价设置」查下一批商品页获取更多券信息）。</div>';
    return;
  }

  var pCols = [
    {k:'__item', t:'排名 / 商品', l:1, nosort:1},
    {k:'__act',  t:'活动标签', l:1, nosort:1},
    {k:'front',  t:'最新前台价'},
    {k:'sup',    t:'采购价'},
    {k:'diff',   t:'前台 − 采购（力度）'},
    {k:'diffPct',t:'较采购幅度'},
    {k:'sz',     t:'商智均价'},
    {k:'amt',    t:'近30天成交'}
  ];
  var th = '<tr>' + pCols.map(function(c){
    var mk = (!c.nosort && PROMO_SORT.k === c.k) ? (PROMO_SORT.d > 0 ? ' ↑' : ' ↓') : '';
    var oc = c.nosort ? '' : (' onclick="PW.promoSort(\'' + c.k + '\')"');
    return '<th class="' + (c.l ? 'l ' : '') + 'noSort"' + oc + '>' + esc(c.t) + mk + '</th>';
  }).join('') + '</tr>';

  var rowsHtml = list.map(function(x, idx){
    var r = x.r;
    var img = r.img ? '<img src="'+esc(r.img)+'" alt="" loading="lazy">' : '<span class="pwph"></span>';
    var actTags = [];
    if(x.isInvert) actTags.push('<span class="pwbadge pb-invert" title="前台到手价低于采购供货价，采销亏本补贴做活动">倒挂补贴</span>');
    var pt = priceTags(r);
    if(pt) actTags.push(pt);
    if(!pt && x.hasSub) actTags.push('<span class="pwbadge pb-coupon">平台补贴</span>');
    var actHtml = actTags.length ? ('<span class="pwbadges">' + actTags.join('') + '</span>') : '<span class="flat">—</span>';

    var diffHtml = '<span class="flat">—</span>';
    var pctHtml = '<span class="flat">—</span>';
    if(x.diff !== null){
      var dStr = (x.diff > 0 ? '+' : '') + fx(x.diff, 2) + ' 元';
      if(x.diff < 0){
        diffHtml = '<span class="pr-neg">' + dStr + '</span><div class="pwsub" style="color:#dc2626">超大力度 · 亏本补贴</div>';
      } else if(x.diff <= 2){
        diffHtml = '<span class="pr-low">' + dStr + '</span><div class="pwsub">高力度 · 贴近成本</div>';
      } else {
        diffHtml = '<span>' + dStr + '</span>';
      }
      if(x.diffPct !== null){
        var pCls = x.diff < 0 ? 'pr-neg' : (x.diff <= 2 ? 'pr-low' : '');
        pctHtml = '<span class="' + pCls + '">' + (x.diffPct > 0 ? '+' : '') + fx(x.diffPct, 1) + '%</span>';
      }
    }
    var saveSub = (x.front !== null && x.sz !== null && x.sz - x.front > 0.2)
      ? ('比商智省 ' + money(x.sz - x.front)) : esc(String(r.latestDay || '').slice(5));
    return '<tr class="pwrow" data-sku="' + esc(x.sid) + '" onclick="PW.openModal(\'' + esc(x.sid) + '\')">'
      + '<td class="l"><div class="pwsku">'
        + '<span class="pr-rk' + (idx < 3 ? ' top' : '') + '">' + (idx + 1) + '</span>'
        + copyBtn(x.sid, r.itemName, x.front) + watchBtn(x.sid) + img
        + '<div><div class="nm" title="' + esc(r.itemName) + '">' + esc(shortName(r.itemName) || r.itemName || '—') + '</div>'
        + '<div class="id">' + skuLink(x.sid) + '</div></div></div></td>'
      + '<td class="l">' + actHtml + '</td>'
      + '<td><span class="pwcur">' + money(x.front) + '</span><div class="pwsub">' + saveSub + '</div></td>'
      + '<td>' + money(x.sup) + '</td>'
      + '<td>' + diffHtml + '</td>'
      + '<td>' + pctHtml + '</td>'
      + '<td>' + money(x.sz) + '<div class="pwsub">' + esc(String(r.latestDay || '').slice(5)) + '</div></td>'
      + '<td>' + money(x.amt) + '<div class="pwsub">' + cnt(x.qty) + ' 件</div></td>'
      + '</tr>';
  }).join('');

  box.innerHTML = '<div class="tblwrap long"><table><thead>' + th + '</thead><tbody>' + rowsHtml + '</tbody></table></div>';
}

/* ---------------------------------------------------------------- 观察池（京东联盟逐个查含券到手价） */
function syncWatchBadges(){
  var n = WATCH_LIST.length;
  var tb = $('tabBadgeWatch');
  if(tb){ tb.textContent = String(n); tb.className = 'pill' + (n ? ' hot' : ''); }
  var fc = $('pwWatchFilterChip');
  if(fc){ fc.textContent = '★ 只看观察池 (' + n + ')'; fc.classList.toggle('on', WATCH_ONLY); }
  var topBtn = $('pwWatchTopBtn');
  if(topBtn){ topBtn.textContent = '查观察池到手价 (' + n + ')'; }
  var stars = document.querySelectorAll('button.pwwatch[data-wsku]');
  for(var i = 0; i < stars.length; i++){
    var sid = stars[i].getAttribute('data-wsku');
    var on = !!WATCH_SET[sid];
    stars[i].classList.toggle('on', on);
    stars[i].textContent = on ? '★' : '☆';
    stars[i].title = on ? '已在观察池（点击移出）' : '加入观察池（去京东联盟查含券到手价）';
  }
}

function renderWatch(){
  syncWatchBadges();
  var box = $('pwWatchBody'), accSel = $('pwWatchAccSel');
  if(accSel){
    var opts = WATCH_ACCS.length ? WATCH_ACCS : (WATCH_ACC_KEY ? [{key:WATCH_ACC_KEY, label:WATCH_ACC_LABEL}] : []);
    accSel.innerHTML = opts.map(function(a){
      return '<option value="' + esc(a.key) + '">' + esc(a.label) + '</option>';
    }).join('');
    if(WATCH_ACC_KEY) accSel.value = WATCH_ACC_KEY;
  }
  if(!box) return;
  if(!WATCH_LIST.length){
    box.innerHTML = '<div class="pwempty">观察池还是空的。可在上方输入商品名/SKU 添加，或在「价格变化 / 今日盯盘」任意行点击左侧 ☆ 加入。</div>';
    return;
  }
  var rowMap = {};
  ROWS.forEach(function(r){ rowMap[String(r.skuId)] = r; });
  var html = '<div class="tblwrap"><table><thead><tr>'
    + '<th class="l noSort">观察商品</th>'
    + '<th class="n noSort">联盟真实到手价</th>'
    + '<th class="n noSort">原价 / 标价</th>'
    + '<th class="n noSort">商智成交均价</th>'
    + '<th class="n noSort">券差价</th>'
    + '<th class="n noSort">采购价</th>'
    + '<th class="n noSort">区间件数</th>'
    + '<th class="n noSort">操作</th>'
    + '</tr></thead><tbody>';
  WATCH_LIST.forEach(function(sid){
    var s = String(sid);
    var r = rowMap[s] || {};
    var td = WATCH_TODAY[s] || null;
    var name = r.itemName || (td && td.name) || ('SKU ' + s);
    var img = r.img ? '<img src="'+esc(r.img)+'" alt="" loading="lazy">' : '<span class="pwph"></span>';
    var up = td ? num(td.finalPrice) : num(r.unionPrice);
    var lp = td ? num(td.listPrice) : num(r.unionListPrice);
    var cpn = (td && td.couponLabel) || r.unionCoupon || r.probeCoupon || '';
    var src = (td && td.source) || r.unionSource || '';
    var uat = (td && td.at) || r.unionAt || '';
    var sz = num(r.priceLatest);
    var front = up !== null ? up : (num(r.probePrice) !== null ? num(r.probePrice) : sz);
    var diff = (up !== null && sz !== null) ? (up - sz) : null;
    var diffHtml = '<span class="flat">—</span>';
    if(diff !== null){
      if(diff < -0.05) diffHtml = '<span class="wl-diff save">' + fx(diff, 2) + ' 元</span>';
      else if(diff > 0.05) diffHtml = '<span class="wl-diff high">+' + fx(diff, 2) + ' 元</span>';
      else diffHtml = '<span class="flat">持平</span>';
    }
    var srcTag = '';
    if(src === 'union_web') srcTag = '<span class="wl-src u">联盟页</span>';
    else if(src === 'item_page') srcTag = '<span class="wl-src">商品页</span>';
    else if(src === 'cart') srcTag = '<span class="wl-src u">购物车</span>';
    else if(src === 'browser') srcTag = '<span class="wl-src u">油猴</span>';
    var stateTag = '';
    if(s === WATCH_CUR) stateTag = ' <span class="wl-src u">查询中…</span>';
    else if(WATCH_QUEUE.indexOf(s) >= 0) stateTag = ' <span class="wl-src">排队中</span>';
    var priceHtml = up !== null
      ? ('<span class="pwcur">' + money(up) + '</span>'
         + (cpn ? (' <span class="pwbadge pb-coupon">' + esc(cpn) + '</span>') : '')
         + stateTag
         + '<div class="pwsub">' + srcTag + (uat ? (' ' + esc(String(uat).slice(11, 16))) : '') + '</div>')
      : (stateTag
         ? ('<span class="flat">' + (s === WATCH_CUR ? '查询中…' : '已入队等待') + '</span><div class="pwsub">同页面自动连续查询</div>')
         : '<span class="flat">今日未查</span><div class="pwsub">点右侧「查价」</div>');
    html += '<tr class="pwrow" data-sku="' + esc(s) + '" onclick="PW.openModal(\'' + esc(s) + '\')">'
      + '<td class="l"><div class="pwsku">' + copyBtn(s, name, front) + watchBtn(s) + img
      + '<div><div class="nm" title="' + esc(name) + '">' + esc(shortName(name) || name) + '</div>'
      + '<div class="id">' + skuLink(s) + '</div></div></div></td>'
      + '<td>' + priceHtml + '</td>'
      + '<td>' + (lp !== null ? money(lp) : '<span class="flat">—</span>') + '</td>'
      + '<td>' + (sz !== null ? money(sz) : '<span class="flat">—</span>')
        + (r.latestDay ? ('<div class="pwsub">' + esc(String(r.latestDay).slice(5)) + '</div>') : '') + '</td>'
      + '<td>' + diffHtml + '</td>'
      + '<td>' + money(r.supplyGross) + '</td>'
      + '<td>' + cnt(r.qty) + '</td>'
      + '<td onclick="event.stopPropagation()">'
        + '<button type="button" class="btn sec mini" onclick="PW.syncWatch(\'' + esc(s) + '\')">查价</button> '
        + '<button type="button" class="btn ghost mini" onclick="PW.removeWatch(\'' + esc(s) + '\')">移出</button>'
      + '</td></tr>';
  });
  html += '</tbody></table></div>';
  box.innerHTML = html;
}

function loadWatchStatus(){
  fetch('/api/price/watchlist/status', {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j) return;
      if(Array.isArray(j.watchlist)){
        WATCH_LIST = j.watchlist.slice();
        WATCH_SET = {};
        WATCH_LIST.forEach(function(s){ WATCH_SET[String(s)] = true; });
      }
      if(j.todayRows) WATCH_TODAY = j.todayRows;
      if(Array.isArray(j.accounts)) WATCH_ACCS = j.accounts.slice();
      if(j.account) WATCH_ACC_KEY = j.account;
      if(j.accountLabel) WATCH_ACC_LABEL = j.accountLabel;
      WATCH_CUR = j.current || '';
      WATCH_QUEUE = Array.isArray(j.queue) ? j.queue.slice() : [];
      WATCH_LOGIN_EXPIRED = !!j.loginExpired;
      var wm = $('pwWatchMsg');
      if(wm){
        var expHtml = WATCH_LOGIN_EXPIRED ? ' · 提示：「' + WATCH_ACC_LABEL + '」登录态已过期，当前由主账号商品页自动兜底（可去控制台重新扫码恢复联盟页）' : '';
        if(j.active){
          wm.textContent = (j.message || ('正在查询 ' + cnt(j.done) + '/' + cnt(j.total) + '…')) + expHtml;
          wm.style.color = 'var(--primary)';
        } else if(j.error){
          wm.textContent = '上次查询出错：' + j.error;
          wm.style.color = 'var(--redink)';
        } else if(j.message){
          wm.textContent = j.message + (j.finishedAt ? ('（' + String(j.finishedAt).slice(11, 16) + '）') : '') + expHtml;
          wm.style.color = WATCH_LOGIN_EXPIRED ? '#b85a00' : 'var(--muted)';
        } else {
          wm.textContent = '共 ' + WATCH_LIST.length + ' 个观察商品，今日已查 ' + cnt(j.todayMatched) + ' 个。加入观察池后会自动入队查价，连续点多个商品将在同一页面依次查完，无需等待。';
          wm.style.color = 'var(--muted)';
        }
      }
      renderWatch();
      if(j.active && !WATCH_POLLING){
        WATCH_POLLING = true;
        pollWatch();
      }
    }).catch(function(){});
}

function pollWatch(){
  setTimeout(function(){
    fetch('/api/price/watchlist/status', {cache:'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if(j.todayRows) WATCH_TODAY = j.todayRows;
        WATCH_CUR = j.current || '';
        WATCH_QUEUE = Array.isArray(j.queue) ? j.queue.slice() : [];
        WATCH_LOGIN_EXPIRED = !!j.loginExpired;
        var wm = $('pwWatchMsg');
        if(j.active){
          if(wm){ wm.textContent = j.message || ('查询中 ' + cnt(j.done) + '/' + cnt(j.total) + '…'); wm.style.color = 'var(--primary)'; }
          msg(j.message || '正在队列查询观察池商品…');
          renderWatch();
          pollWatch();
          return;
        }
        WATCH_POLLING = false;
        WATCH_CUR = '';
        WATCH_QUEUE = [];
        if(wm){
          var expTip = WATCH_LOGIN_EXPIRED ? '（提示：联盟账号登录已过期，可到控制台重新扫码）' : '';
          wm.textContent = j.error ? ('查询失败：' + j.error) : ((j.message || '观察池查询完成') + expTip);
          wm.style.color = j.error ? 'var(--redink)' : (WATCH_LOGIN_EXPIRED ? '#b85a00' : '#1e6b3a');
        }
        msg(j.error ? ('观察池查价失败：' + j.error) : (j.message || '观察池到手价已更新'), !!j.error);
        refreshUnionBtn();
        // 刷新主数据让「价格变化」「今日盯盘」「观察池」全部带上最新券后价
        window.PW.run(!!INIT.custom);
      })
      .catch(function(){ WATCH_POLLING = false; });
  }, 1800);
}

/* ---------------------------------------------------------------- 按天分批多账号查全店 */
function renderTopProbe(j){
  TOP_ST = j || null;
  if(!j) return;
  var cfg = j.config || {};
  var cov = j.coverage || {};
  var accts = j.accounts || [];
  var btn = $('pwProbeCfgBtn'), stopBtn = $('pwTopStopBtn');
  var bs = cfg.batchSize || 30;
  if(btn){
    if(j.active){
      btn.textContent = j.stopping
        ? '正在停止…'
        : ('查价中 ' + cnt(j.done) + '/' + cnt(j.total));
    } else if(cov.totalPool){
      btn.textContent = '查价设置 · 今日 ' + cnt(cov.doneToday) + '/' + cnt(cov.totalPool);
    } else {
      btn.textContent = '查价设置';
    }
  }
  if(stopBtn){
    stopBtn.style.display = j.active ? '' : 'none';
    stopBtn.textContent = j.stopping ? '停止中…' : '■ 停止';
  }
  // 弹窗内实时进度 & 分片状态
  var mMsg = $('tpModalMsg'), mPills = $('tpModalPills'), mCov = $('tpModalCov');
  var mRun = $('tpModalRunBtn'), mStop = $('tpModalStopBtn');
  if(mCov){
    var nextTxt = '';
    if(cfg.enabled){
      if(cov.allDone){
        nextTxt = ' · 今日全店已查完' + (j.nextRunAt ? ('，明日预计 ' + esc(String(j.nextRunAt).slice(5, 16)) + ' 抖动起步') : '');
      } else if(j.nextRunAt){
        nextTxt = ' · 下一批预计 ' + esc(String(j.nextRunAt).slice(11, 16)) + '（随机抖动）';
      } else {
        nextTxt = ' · 每日 ' + (cfg.startHour != null ? cfg.startHour : 2) + ':00 后抖动起步，每 ~' + (cfg.batchIntervalMin || 60) + ' 分钟顺延查 ' + bs + ' 个';
      }
    } else {
      nextTxt = ' · 自动查价已关闭';
    }
    var staleTxt = cov.staleSkipped ? (' · 已跳过 ' + cnt(cov.staleSkipped) + ' 个连续2天无商智旧链接') : '';
    mCov.innerHTML = '今日活跃池：已查 <b>' + cnt(cov.doneToday) + ' / ' + cnt(cov.totalPool) + '</b> 个在售 SKU'
      + '（成功 <b>' + cnt(cov.okToday) + '</b> · 剩余 <b>' + cnt(cov.remaining) + '</b> · ' + accts.length + ' 账号分摊' + staleTxt + '）'
      + nextTxt;
  }
  if(mMsg){
    if(j.active){
      mMsg.className = 'un-msg info';
      mMsg.textContent = j.message || ('分片查价中 ' + cnt(j.done) + '/' + cnt(j.total) + '…');
    } else if(j.error){
      mMsg.className = 'un-msg bad';
      mMsg.textContent = '上次出错：' + j.error;
    } else if(j.message){
      mMsg.className = 'un-msg ok';
      mMsg.textContent = j.message + (j.finishedAt ? ('（' + String(j.finishedAt).slice(11, 16) + '）') : '');
    } else {
      mMsg.className = 'un-msg';
      mMsg.textContent = '';
    }
  }
  if(mPills){
    var pills = (j.shards || []).map(function(s){
      var cls = s.state === 'done' ? ' done' : (s.state === 'running' ? ' run' : ((s.state === 'expired' || s.state === 'error') ? ' bad' : ''));
      var mark = s.state === 'done' ? ' ✓' : (s.state === 'running' ? ' …' : (s.state === 'expired' ? ' 失效' : (s.state === 'stopped' ? ' 已停' : '')));
      return '<span class="tp-pill' + cls + '" title="' + esc(s.error || (s.current ? ('当前 ' + s.current) : '')) + '">'
        + esc(s.label || s.account) + ' ' + cnt(s.done) + '/' + cnt(s.total) + mark + '</span>';
    }).join('');
    mPills.innerHTML = pills;
    mPills.style.display = pills ? 'flex' : 'none';
  }
  if(mRun){
    mRun.style.display = j.active ? 'none' : '';
    mRun.textContent = cov.allDone ? '重新从第 1 位查一批' : ('立即查下一批（' + bs + '个）');
  }
  if(mStop){
    mStop.style.display = j.active ? '' : 'none';
    mStop.textContent = j.stopping ? '停止中…' : '■ 停止查价';
  }
  if($('tpEnabled') && !document.activeElement.id.startsWith('tp')){
    $('tpEnabled').checked = !!cfg.enabled;
    if($('tpStartHour')) $('tpStartHour').value = cfg.startHour != null ? cfg.startHour : 2;
    if($('tpBatchSize')) $('tpBatchSize').value = bs;
    if($('tpPerAcc')) $('tpPerAcc').value = cfg.perAccount || 6;
    if($('tpIntMin')) $('tpIntMin').value = cfg.batchIntervalMin || 60;
    if($('tpMaxDaily')) $('tpMaxDaily').value = cfg.maxDailySkus || 0;
  }
}

function loadTopProbe(){
  fetch('/api/price/top-probe/status', {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j || !j.ok) return;
      renderTopProbe(j);
      if(j.active && !TOP_POLLING){
        TOP_POLLING = true;
        pollTopProbe();
      }
    }).catch(function(){});
}

function pollTopProbe(){
  setTimeout(function(){
    fetch('/api/price/top-probe/status', {cache:'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if(!j) { TOP_POLLING = false; return; }
        renderTopProbe(j);
        if(j.active){
          pollTopProbe();
          return;
        }
        TOP_POLLING = false;
        msg(j.error ? ('Top 分账号查价失败：' + j.error) : (j.message || 'Top 分账号查价完成'), !!j.error);
        refreshUnionBtn();
        window.PW.run(!!INIT.custom);
      })
      .catch(function(){ TOP_POLLING = false; });
  }, 2000);
}

window.PW = {
  tab: setTab,
  run: function(isCustom){
    var acc = $('pwAcc').value, s = $('pwStart').value, e = $('pwEnd').value;
    if(!s || !e){ msg('请先选好起止日期', true); return; }
    if(s > e){ msg('结束日不能早于开始日', true); return; }
    INIT.custom = !!isCustom;
    load(acc, s, e, !!isCustom);
  },
  sort: function(k){
    if(SORT.k === k) SORT.d = -SORT.d;
    else { SORT.k = k; SORT.d = (k==='__item') ? 1 : -1; }
    render();
  },
  sortByDate: function(){
    if(SORT.k === 'latestDay') SORT.d = -SORT.d;
    else { SORT.k = 'latestDay'; SORT.d = -1; }
    render();
  },
  pick: function(tr){
    var sid = tr.getAttribute('data-sku');
    var r = null;
    ROWS.forEach(function(x){ if(String(x.skuId) === String(sid)) r = x; });
    if(!r) return;
    SEL = r.skuId;
    var all = document.querySelectorAll('#pwTable tr.pwrow');
    for(var i=0;i<all.length;i++){
      all[i].className = 'pwrow' + (all[i].getAttribute('data-sku') === String(sid) ? ' on' : '');
    }
    detail(r);
    if(window.CMP) CMP.show(r.skuId, r.itemName, r.priceLatest);
  },
  /* 从今日盯盘/夜间核算/秒杀预测点某个 SKU：直接弹窗看曲线与秒杀预测，不丢当前页面位置 */
  pickSku: function(sid){ openChartModal(sid); },
  openModal: openChartModal,
  closeModal: closeChartModal,
  closeDetail: clearDetail,
  jumpToTable: function(btn){
    var sid = btn.getAttribute('data-sku') || '';
    closeChartModal();
    setTab('table');
    setTimeout(function(){
      var tr = document.querySelector('#pwBody tr.pwrow[data-sku="' + String(sid) + '"]');
      if(tr){
        window.PW.pick(tr);
        tr.scrollIntoView({behavior:'smooth', block:'center'});
      }
    }, 30);
  },
  skFilter: function(f, btn){
    SK_FILTER = f || 'all';
    if(f !== 'all') SK_DAY = '';
    var chips = document.querySelectorAll('#pwSkFilters .chip');
    for(var i = 0; i < chips.length; i++){
      chips[i].classList.toggle('on', chips[i].getAttribute('data-f') === SK_FILTER);
    }
    renderForecast();
  },
  skDay: function(d){
    SK_DAY = (SK_DAY === d) ? '' : d;
    renderForecast();
  },
  skSort: function(k){
    if(SK_SORT.k === k){
      SK_SORT.d = -SK_SORT.d;
    } else {
      SK_SORT = {k: k, d: 1};
    }
    renderForecast();
  },
  renderForecast: renderForecast,
  renderPromo: renderPromo,
  promoFilter: function(f, btn){
    PROMO_FILTER = f || 'promo';
    var chips = document.querySelectorAll('#pwPromoFilters .chip');
    for(var i = 0; i < chips.length; i++){
      chips[i].classList.toggle('on', chips[i].getAttribute('data-pf') === PROMO_FILTER);
    }
    renderPromo();
  },
  promoSort: function(k){
    if(PROMO_SORT.k === k) PROMO_SORT.d = -PROMO_SORT.d;
    else { PROMO_SORT.k = k; PROMO_SORT.d = (k === 'diff' || k === 'diffPct' || k === 'front') ? 1 : -1; }
    renderPromo();
  },
  render: render,
  toggleWatch: function(btn, ev){
    if(ev) ev.stopPropagation();
    var sid = btn.getAttribute('data-wsku') || '';
    if(!sid) return;
    fetch('/api/price/watchlist/toggle', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({skuId: sid})
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){ msg(j.error || '操作失败', true); return; }
      WATCH_LIST = (j.skus || []).slice();
      WATCH_SET = {};
      WATCH_LIST.forEach(function(s){ WATCH_SET[String(s)] = true; });
      if(j.inPool && WATCH_QUEUE.indexOf(sid) < 0) WATCH_QUEUE.push(sid);
      syncWatchBadges();
      renderWatch();
      if(WATCH_ONLY) render();
      if(j.inPool){
        var qn = (j.sync && j.sync.queueLen) ? j.sync.queueLen : WATCH_QUEUE.length;
        msg('已加入观察池并自动入队查价：SKU ' + sid + (qn > 1 ? ('（队列共 ' + qn + ' 个，同页面连续查询）') : ''));
        if(!WATCH_POLLING){ WATCH_POLLING = true; pollWatch(); }
      } else {
        msg('已移出观察池：SKU ' + sid);
      }
    }).catch(function(e){ msg('观察池更新失败：' + e, true); });
  },
  addWatch: function(sku){
    var inp = $('pwWatchAdd'), drop = $('pwWatchDrop');
    var raw = sku || (inp ? inp.value.trim() : '');
    if(!raw){ msg('请输入 SKU 编号或从下拉列表选择商品', true); return; }
    var sid = raw;
    if(!/^\d+$/.test(sid)){
      // 按关键词匹配第一条本店 SKU
      var hit = null;
      for(var i = 0; i < ROWS.length; i++){
        if(_matchQ(String(ROWS[i].skuId) + ' ' + String(ROWS[i].itemName || ''), raw)){
          hit = ROWS[i]; break;
        }
      }
      if(!hit){ msg('未找到匹配的商品：' + raw, true); return; }
      sid = String(hit.skuId);
    }
    fetch('/api/price/watchlist/add', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({skuId: sid})
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){ msg(j.error || '加入失败', true); return; }
      WATCH_LIST = (j.skus || []).slice();
      WATCH_SET = {};
      WATCH_LIST.forEach(function(s){ WATCH_SET[String(s)] = true; });
      if(WATCH_QUEUE.indexOf(sid) < 0) WATCH_QUEUE.push(sid);
      if(inp) inp.value = '';
      if(drop) drop.classList.remove('on');
      renderWatch();
      var qn = (j.sync && j.sync.queueLen) ? j.sync.queueLen : WATCH_QUEUE.length;
      var wm = $('pwWatchMsg');
      if(wm){
        wm.textContent = '已加入观察池并自动入队查价：SKU ' + sid + (qn > 1 ? ('（队列共 ' + qn + ' 个，同页面连续查完）') : '…');
        wm.style.color = 'var(--primary)';
      }
      msg('已加入观察池并自动入队查价：SKU ' + sid);
      if(!WATCH_POLLING){ WATCH_POLLING = true; pollWatch(); }
    }).catch(function(e){ msg('加入观察池失败：' + e, true); });
  },
  removeWatch: function(sku){
    fetch('/api/price/watchlist/remove', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({skuId: String(sku || '')})
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){ msg(j.error || '移出失败', true); return; }
      WATCH_LIST = (j.skus || []).slice();
      WATCH_SET = {};
      WATCH_LIST.forEach(function(s){ WATCH_SET[String(s)] = true; });
      renderWatch();
      if(WATCH_ONLY) render();
      msg('已从观察池移出：SKU ' + sku);
    }).catch(function(e){ msg('移出失败：' + e, true); });
  },
  watchSuggest: function(){
    var inp = $('pwWatchAdd'), drop = $('pwWatchDrop');
    if(!inp || !drop) return;
    var q = inp.value.trim();
    if(!q){ drop.classList.remove('on'); drop.innerHTML = ''; return; }
    var hits = ROWS.filter(function(r){
      return _matchQ(String(r.skuId || '') + ' ' + String(r.itemName || ''), q);
    }).slice(0, 10);
    if(!hits.length){
      if(/^\d{5,}$/.test(q)){
        drop.innerHTML = '<div class="wl-opt" onclick="PW.addWatch(\'' + esc(q) + '\')">'
          + '<span class="wlo-nm">直接加入 SKU ' + esc(q) + '</span>'
          + '<span class="wlo-tag">+ 加入</span></div>';
        drop.classList.add('on');
      } else {
        drop.classList.remove('on');
      }
      return;
    }
    drop.innerHTML = hits.map(function(r){
      var s = String(r.skuId);
      var on = !!WATCH_SET[s];
      return '<div class="wl-opt" onclick="PW.addWatch(\'' + esc(s) + '\')">'
        + '<span class="wlo-nm" title="' + esc(r.itemName) + '">' + esc(shortName(r.itemName) || r.itemName) + '</span>'
        + '<span class="wlo-id">' + esc(s) + '</span>'
        + '<span class="wlo-tag">' + (on ? '已在池中' : '+ 加入') + '</span></div>';
    }).join('');
    drop.classList.add('on');
  },
  toggleWatchFilter: function(){
    WATCH_ONLY = !WATCH_ONLY;
    syncWatchBadges();
    render();
  },
  watchAccChange: function(key){
    if(!key) return;
    var wm = $('pwWatchMsg');
    fetch('/api/price/watchlist/account', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({account: key})
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){ msg(j.error || '切换联盟账号失败', true); return; }
      WATCH_ACC_KEY = j.account || key;
      WATCH_ACC_LABEL = j.accountLabel || key;
      if(Array.isArray(j.accounts)) WATCH_ACCS = j.accounts.slice();
      renderWatch();
      msg('观察池联盟查价账号已切换为「' + WATCH_ACC_LABEL + '」');
    }).catch(function(e){ msg('切换失败：' + e, true); });
  },
  syncWatch: function(singleSku){
    var payload = singleSku ? {skus: [String(singleSku)]} : {};
    var wm = $('pwWatchMsg');
    if(singleSku){
      if(WATCH_QUEUE.indexOf(String(singleSku)) < 0 && WATCH_CUR !== String(singleSku)){
        WATCH_QUEUE.push(String(singleSku));
      }
      renderWatch();
    }
    if(wm){
      wm.textContent = singleSku
        ? ('已入队查价：SKU ' + singleSku + '（同页面连续执行，无需等待）…')
        : ('正在将观察池全部 ' + WATCH_LIST.length + ' 个商品入队查价…');
      wm.style.color = 'var(--primary)';
    }
    msg(singleSku ? ('已入队查价：SKU ' + singleSku) : '已将观察池全部商品入队查价…');
    fetch('/api/price/watchlist/sync', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(payload)
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){
        if(wm){ wm.textContent = j.error || '启动失败'; wm.style.color = 'var(--redink)'; }
        msg('观察池查价未启动：' + (j.error || ''), true);
        return;
      }
      if(wm){
        wm.textContent = j.queued
          ? ('已追加 ' + cnt(j.added) + ' 个入队（队列共 ' + cnt(j.queueLen) + ' 个，同一页面连续查完）…')
          : ((j.reusedSession ? '复用已打开的联盟页面，' : '正在用「' + (j.accountLabel || WATCH_ACC_LABEL) + '」') + '连续查询 ' + cnt(j.total) + ' 个观察商品…');
      }
      if(!WATCH_POLLING){ WATCH_POLLING = true; pollWatch(); }
    }).catch(function(e){
      if(wm){ wm.textContent = '启动失败：' + e; wm.style.color = 'var(--redink)'; }
      msg('观察池查价启动失败：' + e, true);
    });
  },
  runTopProbe: function(forceReset){
    var allDone = !!(TOP_ST && TOP_ST.coverage && TOP_ST.coverage.allDone);
    msg(allDone || forceReset ? '正在重新启动一批分账号查价…' : '正在将下一批未查 SKU 分片给多个账号查商品页到手价…');
    fetch('/api/price/top-probe/run', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({forceReset: !!(forceReset || allDone)})
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){ msg('分账号查价未启动：' + (j.error || ''), true); return; }
      if(j.allDoneToday){ msg(j.message || '今日全店已查完'); loadTopProbe(); return; }
      loadTopProbe();
      if(!TOP_POLLING){ TOP_POLLING = true; pollTopProbe(); }
    }).catch(function(e){ msg('分账号查价启动失败：' + e, true); });
  },
  stopTopProbe: function(){
    msg('正在停止分账号查价…');
    fetch('/api/price/top-probe/stop', {method:'POST'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if(j && j.ok){
          renderTopProbe(j);
          msg(j.wasActive ? '已发送停止指令，当前页完成后立即退出' : '当前没有运行中的分片查价任务');
          if(j.active && !TOP_POLLING){ TOP_POLLING = true; pollTopProbe(); }
        }
      }).catch(function(e){ msg('停止失败：' + e, true); });
  },
  saveTopCfg: function(){
    var payload = {
      enabled: $('tpEnabled') ? $('tpEnabled').checked : true,
      startHour: Number($('tpStartHour') ? $('tpStartHour').value : 2),
      batchSize: Number($('tpBatchSize') ? $('tpBatchSize').value : 30) || 30,
      perAccount: Number($('tpPerAcc') ? $('tpPerAcc').value : 6) || 6,
      batchIntervalMin: Number($('tpIntMin') ? $('tpIntMin').value : 60) || 60,
      maxDailySkus: Number($('tpMaxDaily') ? $('tpMaxDaily').value : 0) || 0
    };
    fetch('/api/price/top-probe/config', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(payload)
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){ msg('保存设置失败：' + (j.error || ''), true); return; }
      var mMsg = $('tpModalMsg');
      if(mMsg){
        mMsg.className = 'un-msg ok';
        mMsg.textContent = '已保存设置！每日 ' + j.config.startHour + ':00 后随机抖动起步，每 ~' + j.config.batchIntervalMin + ' 分钟（±25% 随机抖动）顺延查 ' + j.config.batchSize + ' 个，全店查完自动停止。';
      }
      msg('已保存每日分批查价设置');
      loadTopProbe();
    }).catch(function(e){ msg('保存设置失败：' + e, true); });
  },
  saveSuperCfg: function(){
    var p = superCfgFromUi();
    var box = $('superMsg');
    if(!p.accounts.length){
      if(box){ box.className='un-msg bad'; box.textContent='超补爆品抓取范围至少选择一个账号'; }
      return;
    }
    if(box){ box.className='un-msg info'; box.textContent='正在保存…'; }
    fetch('/api/price/super-subsidy/config', {
      method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(p)
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){ if(box){ box.className='un-msg bad'; box.textContent=j.error || '保存失败'; } return; }
      SUPER_ST = j;
      renderSuperCfg();
      var lbls = (j.scopeOptions || []).filter(function(a){ return p.accounts.indexOf(a.key) >= 0; })
        .map(function(a){ return a.label; });
      if(box){ box.className='un-msg ok'; box.textContent='已保存超补爆品抓取范围：' + lbls.join('、') + (p.auto ? '（每日 08:30 自动扫描）' : '（仅手动扫描）'); }
      loadSuper();
    }).catch(function(e){ if(box){ box.className='un-msg bad'; box.textContent='保存失败：' + e; } });
  },
  runSuper: function(){
    var p = superCfgFromUi();
    var box = $('superMsg');
    if(!p.accounts.length){
      if(box){ box.className='un-msg bad'; box.textContent='超补爆品抓取范围至少选择一个账号'; }
      msg('请先在「查价设置 → ④ 超补爆品抓取」里勾选抓取范围', true);
      return;
    }
    if(box){ box.className='un-msg info'; box.textContent='正在启动超补爆品扫描…'; }
    fetch('/api/price/super-subsidy/run', {
      method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(p)
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){
        if(box){ box.className='un-msg bad'; box.textContent=j.error || '启动失败'; }
        msg('超补爆品扫描未启动：' + (j.error || ''), true);
        return;
      }
      if(box){ box.className='un-msg info'; box.textContent='正在扫描超补爆品（京东联盟批量按 SKU 查询）…'; }
      msg('已开始扫描超补爆品…');
      if(!SUPER_POLLING){ SUPER_POLLING = true; pollSuper(); }
    }).catch(function(e){ if(box){ box.className='un-msg bad'; box.textContent='启动失败：' + e; } });
  },
  stopSuper: function(){
    fetch('/api/price/super-subsidy/stop', {method:'POST'}).then(function(r){ return r.json(); });
  },
  copy: function(btn, ev){
    if(ev) ev.stopPropagation();
    var sku = btn.getAttribute('data-sku') || '';
    var name = btn.getAttribute('data-name') || sku;
    var price = btn.getAttribute('data-price') || '—';
    var rate = (INIT.rates && INIT.rates[sku]) ? INIT.rates[sku] : '12+3';
    var txt = 'https://item.jd.com/' + sku + '.html\n'
      + name + '\n'
      + '前台价' + price + '\n'
      + '拥服' + rate;
    copyText(txt, function(ok){
      if(!ok){ msg('复制失败，请检查浏览器剪贴板权限', true); return; }
      btn.classList.add('ok');
      btn.textContent = '✓';
      clearTimeout(btn._t);
      btn._t = setTimeout(function(){
        btn.classList.remove('ok');
        btn.textContent = '@';
      }, 1200);
    });
  },
  /* 立刻抓一次今日实时（只抓商智这一个报表） */
  rtFetch: function(){
    var m = $('pwRtMsg');
    if(m) m.textContent = '正在抓取今日实时（需要浏览器登录态，约 1 分钟）…';
    fetch('/api/price/realtime/fetch', {method:'POST'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if(!j.ok){ if(m) m.textContent = '刷新失败：' + (j.error || ''); return; }
        (function wait(n){
          if(n <= 0){ if(m) m.textContent = '刷新超时，稍后再试一次'; return; }
          setTimeout(function(){
            fetch('/api/run/status', {cache:'no-store'})
              .then(function(r){ return r.json(); })
              .then(function(s){
                if(s.active){
                  if(m) m.textContent = '刷新中：' + (s.progress || '');
                  wait(n - 1);
                  return;
                }
                if(s.error){
                  if(m) m.textContent = '刷新失败：' + String(s.error).slice(0, 160);
                  return;
                }
                loadRt($('pwAcc').value);
              })
              .catch(function(){ wait(n - 1); });
          }, 3000);
        })(40);
      })
      .catch(function(err){ if(m) m.textContent = '刷新失败：' + err; });
  },
  /* 夜间核算卡片：手动刷新这 6 个 SKU 的今日商品页价 */
  snapProbe: function(){
    var list = SNAP ? snapList(SNAP) : [];
    if(!list.length){ msg('夜间核算卡片里没有可探寻的 SKU'); return; }
    startProbe(list.map(function(r){ return r.skuId; }).join(','), true);
  },
  /* 按本地现有数据立刻重算一次核算（补完商智后不用等夜里） */
  snapRun: function(){
    var m = $('pwAutoMsg');
    if(m) m.textContent = '正在按本地数据重算…';
    fetch('/api/price/snapshot/run', {method:'POST'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if(!j.ok){ if(m) m.textContent = '重算失败：' + (j.error || ''); return; }
        loadSnap($('pwAcc').value);
      })
      .catch(function(err){ if(m) m.textContent = '重算失败：' + err; });
  },
  /* 手动探寻单个 SKU 的商品页真实到手价 */
  probeOne: function(btn){
    var sid = btn.getAttribute('data-sku') || '';
    if(!sid) return;
    startProbe(sid, true);
    var sm = $('pwSkMsg');
    if(sm && CUR_TAB === 'seckill') sm.textContent = '正在打开京东商品页核验 SKU ' + sid + '（约 5 秒）…';
    msg('正在探寻 SKU ' + sid + ' 的商品页真实到手价（约 5 秒）…');
  },
  /* 一键核验今日与明日秒杀 SKU（京东商品页提前 24 小时挂出明日秒杀预告，一次核验今明两天） */
  probeSeckill: function(){
    var list = ((SK && SK.rows) || []).filter(function(x){ return x.eta <= 1; });
    if(!list.length){
      var sm = $('pwSkMsg');
      if(sm) sm.textContent = '今明两天没有待核验的预测秒杀 SKU';
      return;
    }
    var ids = list.map(function(x){ return x.skuId; }).join(',');
    var sm = $('pwSkMsg');
    if(sm) sm.textContent = '正在核验今明两天 ' + list.length + ' 个预测 SKU 的商品页实时秒杀与明日预告…';
    startProbe(ids, true);
  },
  /* 前台查价统一设置弹窗（按天分批查全店 + 油猴 + OpenAPI） */
  openUnion: function(tab){
    var m = $('pwUnionModal');
    if(!m) return;
    m.classList.add('on');
    window.PW.unionTab(tab || 'daily');
    loadTopProbe();
    loadSuper();
    fetch('/api/price/union/config', {cache:'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if(!j.ok) return;
        if($('unAppKey')) $('unAppKey').value = j.appKey || '';
        if($('unAppSecret')){
          $('unAppSecret').value = '';
          $('unAppSecret').placeholder = j.hasSecret ? ('已保存：' + j.appSecretMasked + '（留空保持不变）') : '填入开放平台应用的 AppSecret';
        }
      }).catch(function(){});
  },
  closeUnion: function(){
    var m = $('pwUnionModal');
    if(m) m.classList.remove('on');
  },
  unionTab: function(t){
    var btns = document.querySelectorAll('#pwUnionModal .un-subtabs .chip');
    for(var i = 0; i < btns.length; i++) btns[i].classList.toggle('on', btns[i].getAttribute('data-ut') === t);
    var panes = document.querySelectorAll('#pwUnionModal .un-pane');
    for(var j = 0; j < panes.length; j++) panes[j].classList.toggle('on', panes[j].getAttribute('data-up') === t);
  },
  saveUnion: function(andTest){
    var ak = ($('unAppKey').value || '').trim();
    var sec = ($('unAppSecret').value || '').trim();
    var box = $('unMsg');
    if(!ak){ box.className='un-msg bad'; box.textContent='请先填写 AppKey'; return; }
    box.className='un-msg info'; box.textContent='正在保存配置…';
    fetch('/api/price/union/config', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({appKey: ak, appSecret: sec, account: '', enabled: true})
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){ box.className='un-msg bad'; box.textContent='保存失败：'+(j.error||''); return; }
      refreshUnionBtn();
      if(andTest){ window.PW.testUnion(); }
      else { box.className='un-msg ok'; box.textContent='已保存配置！可以点击「测试连接」或「立即全店同步」。'; }
    }).catch(function(e){ box.className='un-msg bad'; box.textContent='保存失败：'+e; });
  },
  testUnion: function(){
    var box = $('unMsg');
    box.className='un-msg info'; box.textContent='正在用样本 SKU 100153951475（西兰苔 2.5斤）测试联盟 OpenAPI…';
    fetch('/api/price/union/test', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({appKey: ($('unAppKey').value||'').trim(), appSecret: ($('unAppSecret').value||'').trim()})
    }).then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){
        box.className='un-msg bad';
        box.textContent='测试失败：' + (j.error || '')
          + (j.authOk ? '' : '\n提示：请确认填写的是京东联盟「导购媒体 / 开放平台应用」的 AppKey 与 AppSecret。');
        return;
      }
      var s = j.sample || {};
      box.className='un-msg ok';
      box.textContent = '连接成功（' + j.elapsed + 's）· ' + (j.note || '')
        + (s.finalPrice ? ('\n样本 西兰苔(100153951475)：到手价 ¥' + s.finalPrice
            + ' / 标价 ¥' + s.listPrice + (s.couponLabel ? (' / 券 ' + s.couponLabel) : '')) : '');
    }).catch(function(e){ box.className='un-msg bad'; box.textContent='测试失败：'+e; });
  },
  syncUnion: function(){
    var box = $('unMsg');
    if(box){ box.className='un-msg info'; box.textContent='正在通过京东联盟 OpenAPI 批量同步全店 SKU 含券到手价（约 2~3 秒）…'; }
    msg('正在同步京东联盟含券到手价…');
    fetch('/api/price/union/sync?account=' + encodeURIComponent($('pwAcc').value), {method:'POST'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if(!j.ok){
          if(box){ box.className='un-msg bad'; box.textContent = j.error || '同步失败'; }
          msg('联盟同步失败：' + (j.error || ''), true);
          return;
        }
        if(box){ box.className='un-msg ok'; box.textContent = j.message || ('同步完成：' + j.saved + ' 个 SKU'); }
        msg(j.message || '联盟含券到手价已同步');
        refreshUnionBtn();
        window.PW.run(!!INIT.custom);
      })
      .catch(function(e){
        if(box){ box.className='un-msg bad'; box.textContent = '同步失败：' + e; }
        msg('联盟同步失败：' + e, true);
      });
  },
  copyUserscript: function(btn){
    fetch('/api/price/userscript.user.js', {cache:'no-store'})
      .then(function(r){ return r.text(); })
      .then(function(code){
        copyText(code, function(ok){
          if(ok){
            var old = btn.textContent;
            btn.textContent = '✓ 已复制油猴脚本';
            setTimeout(function(){ btn.textContent = old; }, 1600);
          }
        });
      });
  },
  /* 手动探寻：把当前「今日实时」里所有降价的 SKU 重新去商品页看一遍 */
  probeDrops: function(){
    var drops = ((RT && RT.rows) || []).filter(function(r){
      var p = num(r.price), c = num(r.cmpPrice);
      return p !== null && c !== null && p < c - 0.5;
    });
    if(!drops.length){ msg('当前没有降价的 SKU 需要探寻'); return; }
    startProbe(drops.map(function(r){ return r.skuId; }).join(','), true);
  },
  sync: function(){
    if(!LAST) return;
    var days = (LAST.missingDays || []).concat(LAST.emptyDays || []).sort();
    if(!days.length){ msg('没有缺失的天'); return; }
    var s = days[0], e = days[days.length-1];
    msg('正在补抓商智明细 ' + s + ' ~ ' + e + '（会占用浏览器登录态，只抓商智）…');
    fetch('/api/price/backfill?account=' + encodeURIComponent(LAST.account)
          + '&start=' + encodeURIComponent(s) + '&end=' + encodeURIComponent(e),
          {method:'POST'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if(!j.ok){ msg(j.error || '启动失败', true); return; }
        // 等后台线程真的把 _RUNNING 置成 active 再轮询，否则第一次会误判成「已完成」
        setTimeout(poll, 2500);
      })
      .catch(function(err){ msg('启动失败：' + err, true); });
  }
};

function parseIso(s){
  var p = String(s || '').split('-');
  return (p.length === 3) ? new Date(+p[0], +p[1]-1, +p[2]) : null;
}
function iso(d){
  function pad(n){ return (n<10?'0':'') + n; }
  return d.getFullYear() + '-' + pad(d.getMonth()+1) + '-' + pad(d.getDate());
}
function latestToday(){
  var srv = parseIso(INIT.today);
  var now = new Date();
  var loc = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  return (srv && srv > loc) ? srv : loc;
}
window.PWQUICK = function(k){
  var t = latestToday();
  var end = new Date(t.getFullYear(), t.getMonth(), t.getDate());   // 含今天（有实时快照）
  var start, isCustom = false;
  if(k === 'd7'){ start = new Date(end.getFullYear(), end.getMonth(), end.getDate()-6); }
  else if(k === 'd14'){ start = new Date(end.getFullYear(), end.getMonth(), end.getDate()-13); }
  else if(k === 'd30'){ start = new Date(end.getFullYear(), end.getMonth(), end.getDate()-29); }
  else if(k === 'month'){
    start = new Date(t.getFullYear(), t.getMonth(), 1);
  }
  else if(k === 'lastmonth'){
    end = new Date(t.getFullYear(), t.getMonth(), 0);
    start = new Date(end.getFullYear(), end.getMonth(), 1);
    isCustom = true;
  }
  if(!start) return;
  $('pwStart').value = iso(start);
  $('pwEnd').value = iso(end);
  window.PW.run(isCustom);
};

window.addEventListener('resize', function(){
  if(CH) CH.resize();
  if(MCH) MCH.resize();
});
document.addEventListener('keydown', function(e){
  if(e.key === 'Escape'){ closeChartModal(); window.PW.closeUnion(); }
});
function refreshUnionBtn(){
  var btn = $('pwUnionBtn');
  syncWatchBadges();
  if(!btn) return;
  fetch('/api/price/union/config', {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok) return;
      btn.textContent = j.todayCount ? ('油猴/API · 已缓存 ' + j.todayCount) : '油猴 / API';
    }).catch(function(){});
}
refreshUnionBtn();
loadWatchStatus();
loadTopProbe();
document.addEventListener('click', function(e){
  var drop = $('pwWatchDrop'), wrap = $('pwWatchAddWrap');
  if(drop && wrap && !wrap.contains(e.target)) drop.classList.remove('on');
});
try {
  var savedTab = INIT.tab || sessionStorage.getItem('pwTab') || 'live';
  setTab(savedTab);
} catch(e) { setTab('live'); }
window.PW.run(!!INIT.custom);
})();
"""


# ---------------------------------------------------------------- 竞品与关键词面板
COMPETE_CSS = """
.pwSplit{display:grid;grid-template-columns:minmax(0,1fr) minmax(360px,430px);gap:18px;
  align-items:start}
.pwSplit.collapsed{grid-template-columns:minmax(0,1fr)}
.pwSplit.collapsed #cmpPanel{display:none}
.pwSplit #pwTableCard{min-width:0}
#cmpPanel{margin-top:18px;position:sticky;top:75px;max-height:calc(100vh - 87px);overflow:auto}
@media(max-width:1280px){
  .pwSplit{grid-template-columns:1fr}
  #cmpPanel{position:static;max-height:none}
}
.cmp h2{margin-bottom:6px}
.cmp h3{margin:16px 0 8px;font-size:14px;font-weight:600;color:var(--ink);
  display:flex;align-items:center;gap:8px}
.cmp h3 .tagline{margin-left:auto;font-weight:400}
.cmp table{font-size:12px}
.cmp th,.cmp td{padding:6px 7px}
.cmp .cmpname{font-size:13px;line-height:1.5;color:var(--ink);margin:0 0 8px;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.cmp .cmptools{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px}
.cmp .cmpsku{font-family:var(--mono);font-size:11.5px;color:var(--muted2)}
.cmp .cmpchips{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 2px}
.cmp .cmpchip{background:var(--soft);border:1px solid var(--hair);border-radius:999px;
  padding:3px 9px;font-size:12px;color:var(--body);white-space:nowrap}
.cmp .cmpchip b{font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums}
.cmp .cmpai{font-size:13px;line-height:1.8;color:var(--body);white-space:pre-wrap;
  background:var(--soft);border:1px solid var(--hair);border-radius:var(--r-md);
  padding:12px;max-height:46vh;overflow:auto}
.cmp .cmpai .think{color:var(--muted2)}
.cmp .cmpempty{font-size:12.5px;color:var(--muted);line-height:1.7;padding:6px 0}
.cmp .pwsub{white-space:normal}
"""

COMPETE_JS = r"""
(function(){
var CUR = null, POLL = null, ES = null, RAW = '', TRIED = {};

function $(id){ return document.getElementById(id); }
function esc(s){ return String(s==null?'':s).replace(/[&<>"']/g, function(c){
  return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]; }); }
function num(v){ if(v===null||v===undefined||v==='') return null;
  var n=Number(v); return isNaN(n)?null:n; }
function fx(v,d){ var n=num(v); if(n===null) return '—';
  return n.toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d}); }
function money(v){ var n=num(v); return n===null?'—':('¥'+fx(n,2)); }
function cnt(v){ var n=num(v); return n===null?'—':n.toLocaleString('zh-CN'); }
function acc(){ var e=$('pwAcc'); return e ? e.value : ''; }
function msg(s,bad){ var e=$('cmpMsg'); if(!e) return; e.textContent=s||'';
  e.style.color = bad ? 'var(--redink)' : 'var(--muted)'; }
function skuLink(s){
  return '<a class="skulink" href="https://item.jd.com/'+esc(s)+'.html" target="_blank"'
    + ' rel="noopener noreferrer" title="在新标签打开京东商品页">'+esc(s)+'</a>';
}
function section(title, sub, body){
  return '<h3>'+esc(title)+(sub?'<span class="tagline">'+sub+'</span>':'')+'</h3>'+body;
}
function table(head, rows){
  return '<div class="tblwrap short"><table><thead><tr>'+head+'</tr></thead><tbody>'
    + rows + '</tbody></table></div>';
}

function render(d){
  var own = num(d.price);
  var band = d.priceBand || {};
  var cps = (d.competitorShown || []).slice(0, 8);
  var html = '';

  var adv = (band.adCount !== undefined && band.adCount !== null)
    ? band.adCount : cps.filter(function(x){ return x.ad; }).length;
  if(cps.length){
    html += section('同款竞品', '共 '+cnt((d.competitors||[]).length)+' 个 · 广告 '+cnt(adv)+' 个',
      table('<th class="l noSort">商品</th><th class="n noSort">价格</th>'
            + '<th class="n noSort">较你</th>',
        cps.map(function(x){
          var p = num(x.price);
          var diff = (p!==null && own!==null) ? (p-own) : null;
          return '<tr><td class="l">'
            + '<div class="pwsub" style="color:var(--ink)">'
            + esc(String(x.title||'').slice(0,44))+'</div>'
            + '<div class="pwsub">'+skuLink(x.sku)
            + (x.ad ? ' · <span style="color:var(--primary)">广告</span>' : '')
            + (x.shop ? ' · '+esc(x.shop) : '')+'</div></td>'
            + '<td>'+money(p)+'</td>'
            + '<td>'+(diff===null?'—':((diff>0?'+':'')+fx(diff,2)))+'</td></tr>';
        }).join('')));
  } else {
    html += section('同款竞品', '', '<div class="cmpempty">没有抓到同款，换个核心词或稍后重试。</div>');
  }
  if(band.count){
    html += '<div class="pwsub" style="margin-top:6px">竞品价带 '
      + money(band.min)+' ~ '+money(band.max)+'，中位 '+money(band.median)
      + (band.basis ? ('（'+esc(band.basis)+'）') : '')
      + (band.ownRank ? ('；你在第 '+band.ownRank+' 低（共 '+(band.count+1)+' 个）') : '')
      + '</div>';
  }

  var tr = d.trends || [];
  if(tr.length){
    html += section('行业关键词', '近7天 · 指数口径',
      table('<th class="l noSort">词</th><th class="n noSort">展现</th>'
            + '<th class="n noSort">点击</th><th class="n noSort">CTR</th>'
            + '<th class="n noSort">CVR</th><th class="n noSort">出价</th>',
        tr.map(function(x){
          return '<tr><td class="l">'+esc(x.word)+'</td><td>'+cnt(x.imp)+'</td>'
            + '<td>'+cnt(x.clicks)+'</td><td>'+fx(x.ctr,2)+'%</td>'
            + '<td>'+fx(x.cvr,2)+'%</td><td>'+money(x.bid)+'</td></tr>';
        }).join('')));
  }

  var recs = d.recs || {}, order = ['热搜词','潜力词','竞品词','竞品争夺词'], chips = '';
  order.forEach(function(k){
    var arr = (recs[k]||[]).slice(0, k==='竞品词' ? 8 : 6);
    if(!arr.length) return;
    chips += '<div class="pwsub" style="margin:7px 0 2px">'+esc(k)+'</div>'
      + '<div class="cmpchips">' + arr.map(function(x){
          return '<span class="cmpchip" title="搜索量 '+cnt(x.pv)+' · 建议出价 '
            + money(x.bid)+'">'+esc(x.word)+' <b>'+cnt(x.pv)+'</b></span>';
        }).join('') + '</div>';
  });
  if(chips) html += section('京东推词', '搜索量 + 建议出价', chips);

  var own2 = d.ownTerms || [];
  if(own2.length){
    html += section('本店搜索词', '近30天 · 按花费',
      table('<th class="l noSort">词</th><th class="n noSort">花费</th>'
            + '<th class="n noSort">订单</th><th class="n noSort">ROI</th>',
        own2.map(function(x){
          return '<tr><td class="l">'+esc(x.word)+'</td><td>'+money(x.cost)+'</td>'
            + '<td>'+cnt(x.orders)+'</td><td>'+fx(x.roi,2)+'</td></tr>';
        }).join('')));
  }

  html += '<div class="pwsub" style="margin-top:12px">抓取于 '
    + esc(String(d.fetchedAt||'').replace('T',' ').slice(0,16))
    + ' · 账号 '+esc(d.accountLabel || d.account || '')
    + ' · 核心词「'+esc(d.keyword||'')+'」</div>'
    + '<div class="pwsub" style="margin-top:4px">'+esc(d.caliber||'')+'</div>';

  $('cmpContent').innerHTML = html;
}

function paint(){
  var b = $('cmpAi'); if(!b) return;
  var txt = (RAW || 'AI 正在思考…')
    .replace(/\*\*/g, '')
    .replace(/^#{1,6}\s*/gm, '')
    .replace(/^[-*_]{3,}\s*$/gm, '');
  b.textContent = txt;
  b.scrollTop = b.scrollHeight;
  var p = $('cmpPanel');
  if(p) p.scrollTop = p.scrollHeight;
}

function start(){
  if(!CUR) return;
  msg('开始抓取（约 30~60 秒，期间占用浏览器登录态）…');
  var q = 'sku='+encodeURIComponent(CUR.sku)
        + '&account='+encodeURIComponent(acc())
        + '&name='+encodeURIComponent(CUR.name||'');
  if(CUR.price !== null && CUR.price !== undefined && CUR.price !== ''){
    q += '&price='+encodeURIComponent(CUR.price);
  }
  fetch('/api/compete/run?'+q, {method:'POST'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){ msg(j.error||'启动失败', true); return; }
      poll();
    })
    .catch(function(e){ msg('启动失败：'+e, true); });
}

function poll(){
  clearTimeout(POLL);
  if(!CUR) return;
  fetch('/api/compete/status?sku='+encodeURIComponent(CUR.sku)
        + '&account='+encodeURIComponent(acc()), {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(j.running){ msg(j.progress||'抓取中…'); POLL = setTimeout(poll, 2000); return; }
      if(j.error){ msg('抓取失败：'+j.error, true); return; }
      load(true);
    })
    .catch(function(){ POLL = setTimeout(poll, 2500); });
}

function load(afterRun){
  if(!CUR) return;
  var sku = CUR.sku;
  if(!afterRun) msg('读取缓存…');
  fetch('/api/compete?sku='+encodeURIComponent(sku)
        + '&account='+encodeURIComponent(acc()), {cache:'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(j.ok && j.data){
        if(!j.data.name && CUR.name) j.data.name = CUR.name;
        // 价格以左侧表格当前值为准（缓存里的价格可能是上次抓取时的）
        if(CUR.price !== null && CUR.price !== undefined && CUR.price !== ''){
          j.data.price = CUR.price;
        }
        render(j.data);
        msg(j.fresh ? '缓存 ' + String(j.data.fetchedAt||'').replace('T',' ').slice(0,16)
              : '缓存已过期，可点「重新抓取」');
        return;
      }
      if(afterRun){
        msg('抓取完成但没有数据，请稍后重试', true);
        return;
      }
      if(TRIED[sku]){ msg('没有可用数据，可点「重新抓取」', true); return; }
      TRIED[sku] = 1;
      start();
    })
    .catch(function(e){ msg('读取失败：'+e, true); });
}

function show(sku, name, price){
  CUR = {sku:String(sku), name:name||'', price:price};
  $('cmpEmpty').style.display = 'none';
  $('cmpBody').style.display = '';
  $('cmpTag').textContent = 'SKU '+sku;
  $('cmpName').textContent = name || ('SKU '+sku);
  $('cmpSku').innerHTML = skuLink(sku);
  $('cmpContent').innerHTML = '';
  $('cmpAiBox').style.display = 'none';
  $('cmpAi').textContent = '';
  if(ES){ try{ ES.close(); }catch(e){} ES = null; }
  load(false);
}

function refresh(){
  if(!CUR) return;
  delete TRIED[CUR.sku];
  start();
}

function togglePanel(){
  var sp = document.querySelector('.pwSplit');
  if(!sp) return;
  sp.classList.toggle('collapsed');
  try{ localStorage.setItem('cmpCollapsed', sp.classList.contains('collapsed') ? '1' : '0'); }catch(e){}
}

function ai(){
  if(!CUR) return;
  if(ES){ try{ ES.close(); }catch(e){} ES = null; }
  RAW = '';
  $('cmpAiBox').style.display = '';
  $('cmpAi').textContent = 'AI 正在读取数据…';
  var panel = $('cmpPanel');
  if(panel) panel.scrollTop = panel.scrollHeight;
  fetch('/api/compete/ai?sku='+encodeURIComponent(CUR.sku)
        + '&account='+encodeURIComponent(acc()), {method:'POST'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){ $('cmpAi').textContent = j.error || 'AI 启动失败'; return; }
      var es = new EventSource('/api/ai/stream?job='+encodeURIComponent(j.jobId));
      ES = es;
      es.addEventListener('content', function(e){
        var d = JSON.parse(e.data); RAW += d.t; paint();
      });
      es.addEventListener('reasoning', function(){ if(!RAW) paint(); });
      es.addEventListener('phase', function(e){
        if(RAW) return;
        var d = JSON.parse(e.data);
        $('cmpAi').textContent = d.t || 'AI 正在思考…';
      });
      es.addEventListener('error', function(e){
        try{ var d = JSON.parse(e.data); RAW += '\n[出错] '+(d.t||''); paint(); }catch(_){}
      });
      es.addEventListener('done', function(){
        try{ es.close(); }catch(e){}
        ES = null; paint();
      });
    })
    .catch(function(e){ $('cmpAi').textContent = 'AI 启动失败：'+e; });
}

window.CMP = {show: show, refresh: refresh, ai: ai, togglePanel: togglePanel};
try{
  if(localStorage.getItem('cmpCollapsed') === '1'){
    var sp = document.querySelector('.pwSplit');
    if(sp) sp.classList.add('collapsed');
  }
}catch(e){}
})();
"""


def _latest_cp_rates(keys: list[str]) -> dict[str, str]:
    """从团长活动历史报名明细里提取每个 SKU 最近一次的「佣金+服务费」（如 '12+3'）。"""
    def _fmt(v) -> str:
        f = float(v)
        return str(int(f)) if f == int(f) else f"{f:.2f}".rstrip("0").rstrip(".")

    rates: dict[str, str] = {}
    try:
        rows = activity.load_signups(keys)
    except Exception:  # noqa: BLE001
        return rates
    for r in rows:
        sku = str(r.get("skuId") or "").strip()
        if not sku or sku in rates:
            continue
        comm = r.get("commission")
        fee = r.get("serviceFee")
        if comm is None or fee is None:
            continue
        try:
            rates[sku] = f"{_fmt(comm)}+{_fmt(fee)}"
        except (TypeError, ValueError):
            continue
    return rates


@app.get("/price", response_class=HTMLResponse)
def price_page(request: Request):
    """SKU 前台价：逐日看每个 SKU 的「成交金额 ÷ 成交件数」怎么变。

    只读本地按天入库的商智商品明细（不发请求），所以打开即出数；
    缺天 / 0 行天会在页面上点名，并可一键补抓（只抓 sz_product）。
    """
    q = request.query_params
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = q.get("account") or "all"
    if acc != "all" and acc not in keys:
        acc = "all"
    end = _today()
    start = end - dt.timedelta(days=29)
    is_custom = q.get("custom") == "1"
    if q.get("start") and q.get("end"):
        try:
            s0, e0 = dt.date.fromisoformat(ds.norm_day(q.get("start"))), \
                dt.date.fromisoformat(ds.norm_day(q.get("end")))
            # 修复旧版 replaceState 把历史日期焊死在 URL 里导致刷新永远停在旧日期的问题：
            # 只有显式传 custom=1（用户手动选历史区间）或结束日 >= 今天时才采用 URL 日期，否则自动滚动到今天
            if s0 <= e0 and (is_custom or e0 >= end):
                start, end = s0, e0
        except ValueError:
            pass
    tab = q.get("tab") or ""
    if tab not in ("live", "promo", "watch", "seckill", "table", "super"):
        tab = ""
    opts = ('<option value="all"%s>全部账号（总览）</option>'
            % (" selected" if acc == "all" else "")) + "".join(
        f'<option value="{_e(a["key"])}"{" selected" if a["key"] == acc else ""}>'
        f'{_e(a.get("label"))}</option>' for a in settings.ad_accounts())
    wl_info = unionprice.load_watchlist()
    init = {"api": "/api/price", "account": acc, "today": _today().isoformat(),
            "start": start.isoformat(), "end": end.isoformat(),
            "custom": is_custom, "tab": tab,
            "watchlist": wl_info.get("skus") or [],
            "watchAccount": wl_info.get("account") or "",
            "watchAccountLabel": wl_info.get("accountLabel") or "ZJD京东联盟",
            "watchAccounts": wl_info.get("accounts") or [],
            "rates": _latest_cp_rates(keys)}
    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SKU 前台价 · 京东广告运营</title>
<style>{DASH_CSS}</style><style>{report2.UI_CSS}</style><style>{PRICE_CSS}</style><style>{COMPETE_CSS}</style>
</head><body>
{report2.navtop("/price")}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}价格</div>
  <h1>SKU 前台价走势</h1>
  <div class="metaline">
    <span>前台件单价 = 商智成交金额 ÷ 成交件数</span><span class="dot"></span>
    <span>自动识别周期秒杀规律</span><span class="dot"></span>
    <span>按页签分栏展示，点击商品直接看曲线</span>
  </div>
  <div class="actions">
    <a class="btn ghost mini" href="/compete-sales">竞品销量 →</a>
    <a class="btn ghost mini" href="/profit">月度利润 →</a>
    <a class="btn ghost mini" href="/report">分析报表 →</a>
    <a class="btn ghost mini" href="/cache?kind=sz_product">缓存管理 →</a>
  </div>
</div></header>
<div class="wrap">

<div class="card">
  <div class="toolbar">
    <label class="fld">账号 <select id="pwAcc" onchange="PW.run(false)">{opts}</select></label>
    <label class="fld">起 <input type="date" id="pwStart" value="{_e(start.isoformat())}"></label>
    <label class="fld">止 <input type="date" id="pwEnd" value="{_e(end.isoformat())}"></label>
    <button class="btn" onclick="PW.run(true)">查询</button>
    <span class="qrow" style="margin:0">
      <button type="button" class="chip" onclick="PWQUICK('d7')">近 7 天</button>
      <button type="button" class="chip" onclick="PWQUICK('d14')">近 14 天</button>
      <button type="button" class="chip" onclick="PWQUICK('d30')">近 30 天</button>
      <button type="button" class="chip" onclick="PWQUICK('month')">本月</button>
      <button type="button" class="chip" onclick="PWQUICK('lastmonth')">上月</button>
    </span>
    <span style="margin-left:auto;display:inline-flex;gap:6px;align-items:center">
      <button type="button" class="btn mini" id="pwTopStopBtn" style="display:none;background:#d64545;border-color:#d64545"
              onclick="PW.stopTopProbe()" title="立刻停止当前分批查价任务">■ 停止</button>
      <button type="button" class="btn sec mini" id="pwProbeCfgBtn"
              onclick="PW.openUnion('daily')" title="按天分批多账号自动查价、油猴脚本与联盟 API 设置">查价设置</button>
    </span>
  </div>
  <div class="hint" id="pwMsg" style="min-height:18px;margin-bottom:2px">读取本地商智商品明细…</div>
  <div class="pwcover" id="pwCover"></div>
  <div class="pwKpiStrip" id="pwKpis" style="display:none"></div>
</div>

<div class="pwTabs" role="tablist">
  <button type="button" class="pwTab on" data-tab="live" onclick="PW.tab('live')">
    今日盯盘 <span class="pill" id="tabBadgeLive">—</span>
  </button>
  <button type="button" class="pwTab" data-tab="table" onclick="PW.tab('table')">
    价格变化 <span class="pill" id="tabBadgeTable">—</span>
  </button>
  <button type="button" class="pwTab" data-tab="watch" onclick="PW.tab('watch')">
    ★ 观察池 <span class="pill" id="tabBadgeWatch">0</span>
  </button>
  <button type="button" class="pwTab" data-tab="seckill" onclick="PW.tab('seckill')">
    秒杀预测 <span class="pill" id="tabBadgeSk">—</span>
  </button>
  <button type="button" class="pwTab" data-tab="promo" onclick="PW.tab('promo')">
    优惠力度榜 <span class="pill" id="tabBadgePromo">—</span>
  </button>
  <button type="button" class="pwTab" data-tab="super" onclick="PW.tab('super')">
    超补爆品 <span class="pill" id="tabBadgeSuper">—</span>
  </button>
</div>

<!-- 页签 1：今日盯盘（今日实时 + 销量变动榜 + 可折叠夜间自动核算） -->
<div class="pwPane on" data-pane="live">
  <div class="card" id="pwRtCard">
    <h2>今日实时 <span class="tagline">商智实时口径 · 对比昨天同一时刻 · 点商品直接弹窗看走势</span>
      <button class="btn sec mini" style="margin-left:auto" onclick="PW.probeDrops()"
              title="把今天降价的 SKU 逐个打开京东商品页，带回页面展示价和活动标识">探寻降价原因</button>
      <button class="btn sec mini" style="margin-left:6px" onclick="PW.rtFetch()"
              title="立刻抓一次今天的商智实时商品明细（只抓这一个报表）">刷新今日实时</button></h2>
    <div class="hint" id="pwRtMsg" style="margin-bottom:0">读取今日实时…</div>
    <div id="pwRtBody"></div>
  </div>

  <div class="card" id="pwQtyCard" style="margin-top:14px">
    <h2>销量变动榜 <span class="tagline">今日 00:00 到此刻 vs 昨天同一时刻 · 按件数变动排序</span></h2>
    <div class="hint" id="pwQtyMsg" style="margin-bottom:0">读取今日实时…</div>
    <div id="pwQtyBody"></div>
  </div>

  <details class="pwfold" id="pwAutoFold">
    <summary>
      <span class="chev">▶</span>
      <b>夜间自动核算</b>
      <span class="hint" id="pwAutoSum" style="margin:0">读取最近一次夜间核算…</span>
      <span style="margin-left:auto;display:inline-flex;gap:6px" onclick="event.stopPropagation()">
        <button type="button" class="btn sec mini" onclick="PW.snapProbe()"
                title="把这 6 个 SKU 逐个打开京东商品页，取今天的展示价">探寻今日价</button>
        <button type="button" class="btn sec mini" onclick="PW.snapRun()"
                title="按本地现有数据立刻重算一次">立即重算</button>
      </span>
    </summary>
    <div class="pwfold-body">
      <div class="hint" id="pwAutoMsg" style="margin-bottom:0">读取最近一次夜间核算…</div>
      <div id="pwAutoBody"></div>
    </div>
  </details>
</div>

<!-- 页签 1.2：优惠力度榜（有券/秒杀等活动商品，按「最新前台价 - 采购价」升序排，负数为采销倒挂超大力度） -->
<div class="pwPane" data-pane="promo">
  <div class="card" id="pwPromoCard">
    <h2>优惠力度榜
      <span class="tagline">按「最新前台价 − 采购价」升序排 · 越小力度越大 · 负数为采销亏本补贴（自动排除2天+无商智旧品）</span></h2>
    <div class="hint" id="pwPromoMsg" style="margin-bottom:0">分析活动力度中…</div>
    <div class="toolbar" id="pwPromoFilters" style="margin-top:10px">
      <button type="button" class="chip on" data-pf="promo" onclick="PW.promoFilter('promo',this)">全部活动品（券/秒杀/补贴）</button>
      <button type="button" class="chip" data-pf="invert" onclick="PW.promoFilter('invert',this)">采销倒挂（负差价）</button>
      <button type="button" class="chip" data-pf="coupon" onclick="PW.promoFilter('coupon',this)">有满减券</button>
      <button type="button" class="chip" data-pf="seckill" onclick="PW.promoFilter('seckill',this)">秒杀中</button>
      <button type="button" class="chip" data-pf="all" onclick="PW.promoFilter('all',this)">全部在售品（含无券）</button>
      <input id="pwPromoSearch" placeholder="筛选 SKU / 商品名 / 券…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="PW.renderPromo()"
             style="min-width:220px;padding:6px 10px;border-radius:8px;border:1px solid var(--line);margin-left:auto">
      <span class="hint" id="pwPromoCount" style="margin:0"></span>
    </div>
    <div id="pwPromoBody" style="margin-top:10px"></div>
  </div>
</div>

<!-- 页签 1.3：超补爆品（京东联盟「超补爆品」标签 / 超级补贴） -->
<div class="pwPane" data-pane="super">
  <div class="card" id="pwSuperCard">
    <h2>超补爆品
      <span class="tagline">京东联盟「超补爆品」标签（超级补贴）· 按 SKU 批量查询 · 只扫描抓取设置里勾选的商智账号</span>
      <span class="wl-src" id="pwSuperAcc" style="margin-left:auto">联盟账号：—</span>
      <button type="button" class="btn sec mini" style="margin-left:6px" onclick="PW.openUnion('super')">超补抓取设置</button>
      <button type="button" class="btn mini" style="margin-left:6px" id="pwSuperRunBtn" onclick="PW.runSuper()">立即扫描</button></h2>
    <div class="hint" id="pwSuperMsg" style="margin-bottom:8px">读取超补爆品扫描结果…</div>
    <div class="toolbar" style="margin-top:8px">
      <input id="pwSuperSearch" placeholder="筛选 SKU / 商品名 / 标签…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="PW.renderSuper()"
             style="min-width:220px;padding:6px 10px;border-radius:8px;border:1px solid var(--line)">
      <span class="hint" id="pwSuperCount" style="margin:0"></span>
    </div>
    <div id="pwSuperBody" style="margin-top:10px"></div>
  </div>
</div>

<!-- 页签 1.5：观察池（仅对加入观察池的 SKU 逐个去京东联盟页面查真实含券到手价） -->
<div class="pwPane" data-pane="watch">
  <div class="card" id="pwWatchCard">
    <h2>★ 观察池 · 京东联盟逐个查到手价
      <span class="tagline">只查加入观察池的商品 · 逐个间隔 4 秒防风控 · 联盟限流时自动切商品页兜底</span>
      <span class="wl-src" id="pwWatchAcc" style="margin-left:auto;display:inline-flex;align-items:center;gap:4px">账号：
        <select id="pwWatchAccSel" onchange="PW.watchAccChange(this.value)"
                title="选择用于京东联盟页查价的账号（需有「京东联盟」用途）"
                style="border:1px solid var(--hair);border-radius:6px;padding:2px 6px;font-size:12px;background:var(--canvas);color:var(--ink);font-family:inherit"></select>
      </span>
      <button type="button" class="btn mini" style="margin-left:8px" onclick="PW.syncWatch()"
              title="使用所选账号的京东联盟登录态逐个搜索观察池里的 SKU，带回真实含券到手价和满减券">去京东联盟查全部</button></h2>
    <div class="hint" id="pwWatchMsg" style="margin-bottom:10px">读取观察池状态…</div>
    <div class="toolbar" style="margin-bottom:10px">
      <div class="wl-addwrap" id="pwWatchAddWrap">
        <input id="pwWatchAdd" placeholder="输入商品名（如 黑牛肝 / 西兰苔）或 SKU 编号加入观察池…"
               oninput="PW.watchSuggest()" onkeydown="if(event.key==='Enter'){{PW.addWatch();}}">
        <div class="wl-drop" id="pwWatchDrop"></div>
      </div>
      <button type="button" class="btn sec mini" onclick="PW.addWatch()">+ 加入观察池</button>
      <span class="hint" style="margin:0 0 0 6px">也可在「价格变化 / 今日盯盘」任意商品行左侧点 <b>☆</b> 一键加入</span>
    </div>
    <div id="pwWatchBody"></div>
  </div>
</div>

<!-- 页签 2：秒杀预测 -->
<div class="pwPane" data-pane="seckill">
  <div class="card" id="pwSkCard">
    <h2>秒杀周期预测 <span class="tagline">局部 V 型降价 + 销量放量 + 官方预告校准 · 按临近场次排序，点任意行看走势</span>
      <button type="button" class="btn sec mini" style="margin-left:auto" onclick="PW.probeSeckill()"
              title="京东商品页会提前 24h 挂出秒杀预告，一键核验今天进行中与明天待开场的秒杀 SKU">核验今明秒杀</button></h2>
    <div class="hint" id="pwSkMsg" style="margin-bottom:0">分析近 60 天价格周期中…</div>
    <div class="skcal" id="pwSkCal"></div>
    <div class="toolbar" id="pwSkFilters" style="margin-top:12px">
      <button type="button" class="chip on" data-f="all" onclick="PW.skFilter('all',this)">全部</button>
      <button type="button" class="chip" data-f="today" onclick="PW.skFilter('today',this)">今日进行中 / 预计今日</button>
      <button type="button" class="chip" data-f="tomorrow" onclick="PW.skFilter('tomorrow',this)">明日预告</button>
      <button type="button" class="chip" data-f="d3" onclick="PW.skFilter('d3',this)">近 3 天</button>
      <button type="button" class="chip" data-f="high" onclick="PW.skFilter('high',this)">高置信度</button>
      <button type="button" class="chip" data-f="verified" onclick="PW.skFilter('verified',this)">商品页已验证</button>
      <input id="pwSkSearch" placeholder="筛选 SKU / 商品名…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="PW.renderForecast()"
             style="min-width:220px;padding:6px 10px;border-radius:8px;border:1px solid var(--line);margin-left:auto">
      <span class="hint" id="pwSkCount" style="margin:0"></span>
    </div>
    <div id="pwSkBody"></div>
  </div>
</div>

<!-- 页签 3：价格变化主表 + 顶部内联曲线 + 竞品面板 -->
<div class="pwPane" data-pane="table">
  <div class="card" id="pwDetail" style="display:none;margin-bottom:14px">
    <h2><span id="pwDTitle">—</span>
      <span class="tagline">主线：每日实测真实到手价 · 淡灰虚线：商智成交均价 · 橙竖线：秒杀预测日</span>
      <button type="button" class="btn sec mini" id="pwDetailProbe" data-sku="" style="margin-left:auto"
              onclick="PW.probeOne(this)" title="只打开这 1 个商品页核验当前含券到手价">查当前前台价</button>
      <button type="button" class="btn ghost mini" style="margin-left:6px" onclick="PW.closeDetail()">× 收起曲线</button></h2>
    <div class="hint" id="pwDSub"></div>
    <div id="pwChart"></div>
  </div>

  <div class="pwSplit">
  <div class="card" id="pwTableCard">
    <h2>价格变化 <span class="tagline">点任意一行在上方展开逐日曲线与秒杀预测</span>
      <button type="button" class="btn sec mini" style="margin-left:auto"
              onclick="CMP.togglePanel()">竞品面板</button></h2>
    <div class="toolbar">
      <input id="pwFilter" placeholder="筛选 SKU / 商品名…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="PW.render()"
             style="min-width:220px;padding:7px 10px;border-radius:8px;border:1px solid var(--line)">
      <button type="button" class="chip on" id="pwSortDateChip" onclick="PW.sortByDate()"
              title="默认第一优先级按商智价格更新时间降序，第二优先级按成交金额降序">价格更新 ↓ · 成交额 ↓</button>
      <button type="button" class="chip" id="pwWatchFilterChip" onclick="PW.toggleWatchFilter()"
              title="只显示已加入观察池的商品">★ 只看观察池 (0)</button>
      <span class="hint" id="pwCount" style="margin:0"></span>
    </div>
    <div class="tblwrap long">
      <table id="pwTable"><thead id="pwHead"></thead><tbody id="pwBody"></tbody><tfoot id="pwFoot"></tfoot></table>
    </div>
  </div>

  <aside class="card cmp" id="cmpPanel" style="margin-top:0">
    <h2>竞品与关键词 <span class="tagline" id="cmpTag">点左侧 SKU 行开始</span></h2>
    <div class="cmpempty" id="cmpEmpty">选一个 SKU，自动分析同款竞品、价格带、行业关键词和京东推词；
      也可以让 AI 基于这些数据给出投放动作。</div>
    <div id="cmpBody" style="display:none">
      <div class="cmpname" id="cmpName"></div>
      <div class="cmptools">
        <span class="cmpsku" id="cmpSku"></span>
        <button class="btn ghost mini" onclick="CMP.togglePanel()">收起</button>
        <button class="btn sec mini" onclick="CMP.refresh()">重新抓取</button>
        <button class="btn mini" onclick="CMP.ai()">AI 解读</button>
      </div>
      <div class="hint" id="cmpMsg" style="min-height:18px;margin:0 0 4px"></div>
      <div id="cmpContent"></div>
      <div id="cmpAiBox" style="display:none">
        <h3>AI 解读<span class="tagline">基于本面板数据</span></h3>
        <div class="cmpai" id="cmpAi"></div>
      </div>
    </div>
  </aside>
  </div>
</div>

<!-- 曲线弹窗：今日盯盘 / 秒杀预测里点任意 SKU 直接看走势，不跳页不滚屏 -->
<div class="pwmodal" id="pwChartModal" onclick="if(event.target===this)PW.closeModal()">
  <div class="pwmodal-card">
    <div class="pwmodal-head">
      <span id="pwModalCopy"></span>
      <h3 id="pwModalTitle">—</h3>
      <button type="button" class="btn sec mini" id="pwModalProbe" data-sku="" onclick="PW.probeOne(this)"
              title="只打开这 1 个商品页核验当前真实到手价">查当前前台价</button>
      <button type="button" class="btn sec mini" id="pwModalJump" data-sku="" onclick="PW.jumpToTable(this)">在价格表 / 竞品面板中查看 →</button>
      <button type="button" class="btn ghost mini" onclick="PW.closeModal()">× 关闭</button>
    </div>
    <div class="hint" id="pwModalSub" style="margin-top:6px"></div>
    <div id="pwModalChart"></div>
  </div>
</div>

<!-- 统一查价设置弹窗：按天分批查全店 + 油猴同步 + 联盟 OpenAPI -->
<div class="pwmodal" id="pwUnionModal" onclick="if(event.target===this)PW.closeUnion()">
  <div class="pwmodal-card" style="max-width:740px">
    <div class="pwmodal-head">
      <h3>前台真实含券到手价 · 查价设置</h3>
      <button type="button" class="btn ghost mini" onclick="PW.closeUnion()">× 关闭</button>
    </div>
    <div class="un-subtabs">
      <button type="button" class="chip on" data-ut="daily" onclick="PW.unionTab('daily')">① 按天分批查全店（推荐）</button>
      <button type="button" class="chip" data-ut="script" onclick="PW.unionTab('script')">② 浏览器油猴同步</button>
      <button type="button" class="chip" data-ut="openapi" onclick="PW.unionTab('openapi')">③ 京东联盟 OpenAPI</button>
      <button type="button" class="chip" data-ut="super" onclick="PW.unionTab('super')">④ 超补爆品抓取</button>
    </div>
    <div class="un-pane on" data-up="daily">
      <div class="un-steps" style="margin-bottom:10px">
        <div id="tpModalCov" style="font-size:13px;color:var(--ink);margin-bottom:6px">读取今日查价进度…</div>
        <b>工作原理（按天分批 + 随机抖动，早上 9 点上班前自动查完全店）：</b><br>
        每天在设定的开始时间后随机抖动 5~25 分钟起步，按商智成交额从高到低分批查（第 1 批查第 1~30 位、约 1 小时后随机抖动查第 31~60 位、再查 61~90 位……），由 6 个已登录账号均摊（每账号仅查 5~6 个，最多 2 浏览器并发）。<b>当天全店查完即自动停止</b>，次日凌晨重新开始。
      </div>
      <div id="tpModalPills" class="tp-pills" style="display:none;flex-wrap:wrap;gap:6px;margin:8px 0"></div>
      <div class="un-grid" style="margin-top:8px">
        <div class="un-fld">
          <label>每日最早开始时间（小时，0~23）</label>
          <input id="tpStartHour" type="number" min="0" max="23" value="2">
        </div>
        <div class="un-fld">
          <label>每批顺延查 SKU 数（6~60，默认 30）</label>
          <input id="tpBatchSize" type="number" min="6" max="60" value="30">
        </div>
        <div class="un-fld">
          <label>每账号每批上限（2~10，默认 6）</label>
          <input id="tpPerAcc" type="number" min="2" max="10" value="6">
        </div>
        <div class="un-fld">
          <label>批次间隔基准（分钟，自动 ±25% 随机抖动）</label>
          <input id="tpIntMin" type="number" min="30" max="240" step="5" value="60">
        </div>
        <div class="un-fld">
          <label>每日查价上限（0 = 全店所有有成交 SKU）</label>
          <input id="tpMaxDaily" type="number" min="0" max="500" step="10" value="0">
        </div>
        <div class="un-fld" style="display:flex;align-items:flex-end;padding-bottom:8px">
          <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;margin:0;color:var(--ink);font-size:13px">
            <input type="checkbox" id="tpEnabled" checked style="width:auto"> 开启每日分批自动查价
          </label>
        </div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
        <button type="button" class="btn" onclick="PW.saveTopCfg()">保存设置</button>
        <button type="button" class="btn sec" id="tpModalRunBtn" onclick="PW.runTopProbe(false)">立即查下一批（30个）</button>
        <button type="button" class="btn" id="tpModalStopBtn" style="display:none;background:#d64545;border-color:#d64545" onclick="PW.stopTopProbe()">■ 停止查价</button>
      </div>
      <div class="un-msg" id="tpModalMsg"></div>
    </div>
    <div class="un-pane" data-up="super">
      <div class="un-steps">
        <b>超补爆品抓取（京东联盟「超补爆品」标签）</b><br>
        用所选京东联盟账号打开联盟「全部商品」，按 SKU 批量查询（每批 50 个 SKU，126 个 SKU 约 3 次请求即可查完），
        读取返回的 <code>skuTagList</code> 是否包含「超补爆品 / 超补爆品|优选」与「超级补贴」标签。
        只扫描下方勾选商智账号近 30 天有成交的 SKU；结果展示在「SKU 前台价 → 超补爆品」页签。
      </div>
      <div class="un-fld" style="margin-top:10px">
        <label>抓取范围（商智账号，可多选）</label>
        <div id="superScopeBox" class="purp-row" style="margin-top:5px"></div>
      </div>
      <div class="un-grid" style="margin-top:8px">
        <div class="un-fld">
          <label>京东联盟账号（登录态）</label>
          <select id="superUnionAcc" style="width:100%;padding:8px 10px;border-radius:8px;border:1px solid var(--line);background:var(--canvas);font-family:inherit;font-size:12.5px"></select>
        </div>
        <div class="un-fld" style="display:flex;align-items:flex-end;padding-bottom:8px">
          <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;margin:0;color:var(--ink);font-size:13px">
            <input type="checkbox" id="superAuto" checked style="width:auto"> 每日 08:30 自动扫描超补爆品
          </label>
        </div>
      </div>
      <div class="hint" id="superCfgStatus" style="margin:8px 0 0">读取超补爆品扫描状态…</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
        <button type="button" class="btn" onclick="PW.saveSuperCfg()">保存超补设置</button>
        <button type="button" class="btn sec" id="superRunBtn" onclick="PW.runSuper()">立即扫描超补爆品</button>
        <button type="button" class="btn" id="superStopBtn" style="display:none;background:#d64545;border-color:#d64545" onclick="PW.stopSuper()">■ 停止</button>
      </div>
      <div class="un-msg" id="superMsg"></div>
    </div>
    <div class="un-pane" data-up="openapi">
      <div class="un-steps">
        <b>使用已开通 <code>jd.union.open.goods.query</code> 权限的企业京东联盟账号获取 AppKey：</b><br>
        1. 登录 <a href="https://union.jd.com/openplatform" target="_blank" rel="noopener">京东联盟开放平台 ↗</a>，完成协议签署与企业实名认证；<br>
        2. 填好 <code>AppKey</code> 与 <code>AppSecret</code> 后点击「保存并测试」；注：该接口为京东联盟【需申请权限】接口（见开放平台规范 <code>articleId=191969</code>）；<br>
        3. 若账号已开通该接口权限，点「立即全店同步」即可 3 秒同步全店含券到手价。
      </div>
      <div class="un-grid">
        <div class="un-fld"><label>AppKey</label><input id="unAppKey" placeholder="粘贴京东联盟开放平台 AppKey"></div>
        <div class="un-fld"><label>AppSecret</label><input id="unAppSecret" type="password" placeholder="粘贴 AppSecret"></div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">
        <button type="button" class="btn" onclick="PW.saveUnion(true)">保存并测试</button>
        <button type="button" class="btn sec" onclick="PW.testUnion()">仅测试连接</button>
        <button type="button" class="btn sec" onclick="PW.syncUnion()">立即全店同步</button>
      </div>
      <div class="un-msg" id="unMsg"></div>
    </div>
    <div class="un-pane" data-up="script">
      <div class="un-steps">
        <b>用日常 Chrome + Tampermonkey 油猴插件零风控被动回传真实到手价：</b><br>
        1. 浏览器安装 <b>Tampermonkey（篡改猴）</b> 扩展后，点下方按钮安装脚本；<br>
        2. <b>商品页模式</b>：以后你在 Chrome 点开任何京东商品页，脚本自动把真实 <code>到手价 + 满减券</code> 静默同步到本看板；<br>
        3. <b>购物车批量模式</b>：把核心 SKU 加进购物车（不下单），打开购物车页即可一次性同步全部真实含券到手价。
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
        <a class="btn" href="/api/price/userscript.user.js" target="_blank">安装油猴脚本 (.user.js)</a>
        <button type="button" class="btn sec" onclick="PW.copyUserscript(this)">复制脚本源码</button>
      </div>
    </div>
  </div>
</div>

<details class="pwfold" style="margin-top:16px">
  <summary><span class="chev">▶</span><b>口径说明与使用帮助</b><span class="hint" style="margin:0">前台件单价 / 秒杀预测算法 / 商智回补 / 降价探寻说明</span></summary>
  <div class="pwfold-body note" style="margin-top:8px">
    <p><b>秒杀周期预测</b>：分析近 60 天逐日前台价（最近 45 个有价日），以 75 分位作为常规价基准，识别相对常规价跌幅 ≥3% 且跌额 ≥¥0.5 的局部低谷，计算主周期（2~14 天）与命中率，并结合商品页探寻记录标注「商品页秒杀已验证」。图表上红点为历史低谷，橙色虚线与菱形为预测秒杀日。</p>
    <p><b>前台件单价</b> = 商智「商品明细」成交金额 ÷ 成交件数（消费者实付，已含优惠券/满减），与「月度利润」页同口径；某天 0 件则曲线断开、不做插值。</p>
    <p><b>今日实时 &amp; 销量变动榜</b>：同口径对比「今日 00:00 到此刻」与「昨天同一时刻」，白天每 30 分钟自动刷新（也可点「刷新今日实时」）；降价 SKU 自动打开商品页核验展示价与秒杀标识。</p>
    <p><b>商智回补</b>：T+1 大约只有一半、T+2~T+3 才定稿，每晚自动回刷最近 15 天；表里带橙色「实时」或曲线横轴带 * 的是今天未结算快照。</p>
    <p><b>超补爆品</b>：使用京东联盟账号在「商品推广 → 全部商品」里按 SKU 批量查询（每批 50 个 SKU，126 个 SKU 约 3 次请求），读取返回的 <code>skuTagList</code> 是否含「超补爆品 / 超补爆品|优选」与「超级补贴」标签。只扫描「查价设置 → ④ 超补爆品抓取」勾选的商智账号近 30 天有成交的 SKU，默认只扫梓云茶（京鲜生），每天 08:30 自动扫描一次（可关闭）。</p>
    <p><b>右侧「竞品与关键词」</b>：切换到「价格变化」页签后点任意 SKU 行按需抓取同款竞品、行业关键词与京东推词（缓存 12 小时），可点「AI 解读」生成投放建议。</p>
  </div>
</details>

</div>
{report2._echarts_src()}
<script>window.PW_INIT = {json.dumps(init, ensure_ascii=False)};</script>
<script>{PRICE_JS}</script>
<script>{COMPETE_JS}</script>
</body></html>""")


@app.get("/api/price/seckill")
def api_price_seckill(account: str | None = None, lookback: int = 60):
    """基于近 60 天逐日前台价识别周期秒杀/降价规律并预测未来 7 天。"""
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = account or "all"
    if acc != "all" and acc not in keys:
        acc = "all"
    lb = min(max(int(lookback or 60), 30), 120)
    data = pricewatch.seckill_forecast(acc, lookback=lb, horizon=7)
    try:
        unionprice.attach_history(data.get("rows") or [], data.get("days") or [])
    except Exception:  # noqa: BLE001
        pass
    try:
        days_list = data.get("days") or []
        if days_list:
            cost_skus = (settings.load_costs(days_list[0], days_list[-1]) or {}).get("skus") or {}
            for r in data.get("rows") or []:
                c = cost_skus.get(str(r.get("skuId") or "")) or {}
                sg = c.get("supplyGross")
                if sg is not None and sg != "":
                    v = float(sg)
                    if v > 0:
                        r["supplyGross"] = round(v, 2)
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.get("/api/price/watchlist")
def api_price_watchlist():
    """读取观察池 SKU 列表与今日已查结果。"""
    st = unionprice.watchlist_status()
    st["okCount"] = st.pop("ok", 0)
    st["failCount"] = st.pop("fail", 0)
    return JSONResponse({"ok": True, **st},
                        headers={"Cache-Control": "no-store"})


@app.get("/api/price/watchlist/status")
def api_price_watchlist_status():
    """轮询观察池查价任务进度与今日缓存结果。"""
    st = unionprice.watchlist_status()
    st["okCount"] = st.pop("ok", 0)
    st["failCount"] = st.pop("fail", 0)
    return JSONResponse({"ok": True, **st},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/price/watchlist/toggle")
async def api_price_watchlist_toggle(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    sid = str((body or {}).get("skuId") or "").strip()
    res = unionprice.toggle_watchlist(sid)
    if res.get("ok") and res.get("inPool"):
        # 加入观察池后立刻入队查价（同页面队列连续执行，不报冲突）
        res["sync"] = unionprice.start_watchlist_sync(skus=[sid], log=_log_progress)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


@app.post("/api/price/watchlist/add")
async def api_price_watchlist_add(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    skus = (body or {}).get("skus")
    if skus is None:
        skus = [(body or {}).get("skuId") or ""]
    clean = [str(s or "").strip() for s in (skus if isinstance(skus, list) else [skus])
             if str(s or "").strip().isdigit()]
    res = unionprice.add_watchlist(clean)
    if res.get("ok") and clean:
        # 加入观察池后立刻入队查价（同页面队列连续执行，不报冲突）
        res["sync"] = unionprice.start_watchlist_sync(skus=clean, log=_log_progress)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


@app.post("/api/price/watchlist/remove")
async def api_price_watchlist_remove(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    sid = str((body or {}).get("skuId") or "").strip()
    return JSONResponse(unionprice.remove_watchlist(sid),
                        headers={"Cache-Control": "no-store"})


@app.post("/api/price/watchlist/account")
async def api_price_watchlist_account(request: Request):
    """切换观察池查价使用的京东联盟账号（需该账号勾选了「京东联盟」用途）。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    acc = str((body or {}).get("account") or "").strip()
    if not acc:
        return JSONResponse({"ok": False, "error": "缺少账号 key"}, status_code=400)
    acc_obj = next((a for a in settings.ACCOUNTS if a["key"] == acc), None)
    if acc_obj is None or not settings.has_purpose(acc_obj, "union"):
        return JSONResponse({"ok": False, "error": "该账号没有京东联盟用途，请先在 /login 勾选"},
                            status_code=400)
    cur = unionprice.load_watchlist()
    res = unionprice.save_watchlist(cur.get("skus") or [], account=acc)
    return JSONResponse({"ok": True, **res}, headers={"Cache-Control": "no-store"})


@app.post("/api/price/watchlist/sync")
async def api_price_watchlist_sync(request: Request):
    """启动后台任务：逐个去京东联盟页面搜索观察池里的 SKU 获取真实含券到手价。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    skus = (body or {}).get("skus") if isinstance(body, dict) else None
    acc = str((body or {}).get("account") or "").strip() or None
    res = unionprice.start_watchlist_sync(skus=skus, account=acc, log=_log_progress)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- 超补爆品（京东联盟「超补爆品」标签）
def _super_price_payload() -> dict:
    """超补爆品扫描结果 + 商智价格/采购价 + 抓取配置/状态。"""
    data = unionprice.load_super_data()
    try:
        today = ds.today()
        start = (today - dt.timedelta(days=29)).isoformat()
        accs = data.get("accounts") or [settings.MAIN_ACCOUNT]
        pmap: dict = {}
        for key in accs:
            try:
                pw = pricewatch.build(key, start, today.isoformat())
            except Exception:  # noqa: BLE001
                continue
            for r in (pw.get("rows") or []):
                pmap[str(r.get("skuId") or "")] = r
        cost_skus = (settings.load_costs(start, today.isoformat()) or {}).get("skus") or {}
        for row in (data.get("rows") or []):
            sid = str(row.get("skuId") or "")
            r = pmap.get(sid) or {}
            if not row.get("name") and r.get("itemName"):
                row["name"] = r["itemName"]
            row["priceLatest"] = r.get("priceLatest")
            row["latestDay"] = r.get("latestDay")
            row["priceAvg"] = r.get("priceAvg")
            row["qty"] = r.get("qty")
            row["amt"] = r.get("amt")
            c = cost_skus.get(sid) or {}
            sg = c.get("supplyGross")
            try:
                row["supplyGross"] = round(float(sg), 2) if sg not in (None, "") else None
            except (TypeError, ValueError):
                row["supplyGross"] = None
    except Exception:  # noqa: BLE001
        pass
    st = unionprice.super_scan_status()
    return {"ok": True, "data": data, **st}


@app.get("/api/price/super-subsidy")
def api_price_super_subsidy():
    return JSONResponse(_super_price_payload(), headers={"Cache-Control": "no-store"})


@app.get("/api/price/super-subsidy/status")
def api_price_super_subsidy_status():
    return JSONResponse({"ok": True, **unionprice.super_scan_status()},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/price/super-subsidy/config")
async def api_price_super_subsidy_config(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    accounts = body.get("accounts") if "accounts" in body else None
    account = body.get("account") if "account" in body else None
    auto = body.get("auto") if "auto" in body else None
    try:
        unionprice.save_super_config(accounts=accounts, account=account, auto=auto)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400,
                            headers={"Cache-Control": "no-store"})
    return JSONResponse({"ok": True, **unionprice.super_scan_status()},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/price/super-subsidy/run")
async def api_price_super_subsidy_run(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    if any(k in body for k in ("accounts", "account", "auto")):
        try:
            unionprice.save_super_config(
                accounts=body.get("accounts") if "accounts" in body else None,
                account=body.get("account") if "account" in body else None,
                auto=body.get("auto") if "auto" in body else None,
            )
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400,
                                headers={"Cache-Control": "no-store"})
    res = unionprice.start_super_scan(log=_log_progress)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


@app.post("/api/price/super-subsidy/stop")
def api_price_super_subsidy_stop():
    return JSONResponse(unionprice.stop_super_scan(), headers={"Cache-Control": "no-store"})


@app.get("/api/price/union/config")
def api_price_union_config():
    """读取京东联盟 OpenAPI 配置（脱敏）与今日同步状态。"""
    cfg = unionprice.public_config()
    st = unionprice.sync_status()
    return JSONResponse({"ok": True, **cfg, **st}, headers={"Cache-Control": "no-store"})


@app.post("/api/price/union/config")
async def api_price_union_config_save(request: Request):
    """保存京东联盟 OpenAPI AppKey / AppSecret 到 config/union.json。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    ak = str((body or {}).get("appKey") or "").strip()
    sec = str((body or {}).get("appSecret") or "").strip()
    acc = str((body or {}).get("account") or "").strip()
    enabled = bool((body or {}).get("enabled", True))
    if not ak:
        return JSONResponse({"ok": False, "error": "AppKey 不能为空"}, status_code=400)
    saved = unionprice.save_config(ak, sec, account=acc, enabled=enabled)
    return JSONResponse({"ok": True, **saved}, headers={"Cache-Control": "no-store"})


@app.post("/api/price/union/test")
async def api_price_union_test(request: Request):
    """用样本 SKU 测试京东联盟 OpenAPI 连通性。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    ak = str((body or {}).get("appKey") or "").strip() or None
    sec = str((body or {}).get("appSecret") or "").strip() or None
    if sec and "****" in sec:
        sec = None
    sku = str((body or {}).get("skuId") or "100153951475").strip()
    res = unionprice.test_openapi(app_key=ak, app_secret=sec, sample_sku=sku)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


@app.post("/api/price/union/sync")
def api_price_union_sync(account: str | None = None):
    """通过京东联盟 OpenAPI 批量同步全店 SKU 含券到手价（~2秒完成）。"""
    res = unionprice.sync_all_skus(account=account or "all", log=_log_progress)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


@app.options("/api/price/ingest")
def api_price_ingest_opts():
    return Response(status_code=204, headers={
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    })


@app.post("/api/price/ingest")
async def api_price_ingest(request: Request):
    """接收油猴脚本（京东商品页 / 购物车页）回传的真实含券到手价。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400,
                            headers={"Access-Control-Allow-Origin": "*"})
    items = body.get("items") if isinstance(body, dict) else (body if isinstance(body, list) else [])
    res = unionprice.ingest_browser(items)
    return JSONResponse(res, headers={
        "Cache-Control": "no-store",
        "Access-Control-Allow-Origin": "*",
    })


@app.get("/api/price/userscript.user.js")
def api_price_userscript(request: Request):
    """输出 Tampermonkey 油猴脚本（支持一键安装）。"""
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    prefix = (request.headers.get("x-forwarded-prefix") or URL_PREFIX or "").rstrip("/")
    origin = f"{proto}://{host}{prefix}"
    code = unionprice.render_userscript(origin)
    return Response(code, media_type="application/javascript; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/price")
def api_price(account: str | None = None, start: str = "", end: str = ""):
    """某个账号某个区间内，每个 SKU 的逐日前台价与区间汇总（纯本地读）。"""
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = account or settings.MAIN_ACCOUNT
    if acc != "all" and acc not in keys:
        acc = settings.MAIN_ACCOUNT
    if not (start and end):
        e = _today()
        start, end = (e - dt.timedelta(days=29)).isoformat(), e.isoformat()
    try:
        span = ds.day_span(start, end)
    except ValueError:
        return {"ok": False, "error": "日期格式应为 YYYY-MM-DD"}
    if len(span) > 400:
        return {"ok": False, "error": "区间最长 400 天，请缩小范围"}
    # 价格会随着商智回补/补抓变化，别让浏览器缓存住上一次的结果
    data = pricewatch.build(acc, span[0], span[-1])
    # 计算商智最新有价日锚点：连续 2 天以上无商智数据的旧链接保留历史记录，但不贴今天的他店商品页价
    today_iso = ds.today().isoformat()
    rows_all = data.get("rows") or []
    anchor_day = max((str(r.get("latestDay") or "") for r in rows_all), default=today_iso)
    stale_cutoff = (dt.date.fromisoformat(anchor_day) - dt.timedelta(days=1)).isoformat() if anchor_day else ""
    data["staleCutoff"] = stale_cutoff
    try:
        wl_skus = unionprice.load_watchlist().get("skus") or []
    except Exception:  # noqa: BLE001
        wl_skus = []
    # 商品页探寻结果：查询区间包含今天时，给活跃 SKU（latestDay >= stale_cutoff 或观察池）挂上今日实测
    try:
        if span[-1] >= today_iso:
            data["probe"] = itemprobe.attach(
                rows_all, today_iso,
                active_cutoff=stale_cutoff, keep_skus=wl_skus,
            )
        else:
            data["probe"] = itemprobe.attach(
                rows_all, span[-1],
                only_day_field="latestDay",
            )
    except Exception as exc:  # noqa: BLE001
        data["probe"] = {"available": False,
                         "error": f"{type(exc).__name__}: {exc}"[:200]}
    try:
        if span[-1] >= today_iso:
            data["union"] = unionprice.attach(
                rows_all, today_iso,
                active_cutoff=stale_cutoff, keep_skus=wl_skus,
            )
        else:
            data["union"] = unionprice.attach(
                rows_all, span[-1],
                only_day_field="latestDay",
            )
        data["realHistory"] = unionprice.attach_history(rows_all, data.get("days") or [])
        data["watchlist"] = wl_skus
    except Exception as exc:  # noqa: BLE001
        data["union"] = {"available": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    # 补充 OpenAPI 采购价（supplyGross，扣点前供货价）
    try:
        cost_skus = (settings.load_costs(span[0], span[-1]) or {}).get("skus") or {}
        for r in data.get("rows") or []:
            c = cost_skus.get(str(r.get("skuId") or "")) or {}
            sg = c.get("supplyGross")
            if sg is not None and sg != "":
                try:
                    v = float(sg)
                    if v > 0:
                        r["supplyGross"] = round(v, 2)
                except (TypeError, ValueError):
                    pass
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


def _snapshot_attach_today(rows: list, acc: str, today: str) -> dict:
    """给夜间核算行补「今日前台价」：商品页价优先，商智实时价兜底。"""
    try:
        probe = itemprobe.attach(rows, today)
    except Exception as exc:  # noqa: BLE001
        probe = {"available": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    try:
        rt = pricewatch.realtime_snapshot(acc, today)
    except Exception:  # noqa: BLE001
        rt = None
    rtmap = {str(x.get("skuId") or ""): x for x in ((rt or {}).get("rows") or [])}
    for r in rows or []:
        t = rtmap.get(str(r.get("skuId") or ""))
        if t:
            r["todaySzPrice"] = t.get("price")
            r["todayQty"] = t.get("qty")
        price = r.get("probePrice")
        if price is None:
            price = r.get("todaySzPrice")
        r["todayPrice"] = price
        base = r.get("priceLatest")
        if price is not None and base:
            r["todayChange"] = round(price - base, 2)
            r["todayChangePct"] = round((price - base) / base * 100, 2)
    return probe


def _merged_snapshot() -> dict | None:
    """全部账号：把各账号最新核算按 SKU 合并（金额/件数相加，价格 Σ金额÷Σ件数）。"""
    snaps = []
    for a in settings.ad_accounts():
        s = pricewatch.latest_snapshot(a["key"])
        if s:
            snaps.append(s)
    if not snaps:
        return None
    day = max((s.get("day") or "") for s in snaps)
    merged: dict = {}
    for s in snaps:
        if (s.get("day") or "") != day:
            continue
        for r in s.get("rows") or []:
            sid = str(r.get("skuId") or "")
            if not sid:
                continue
            e = merged.setdefault(sid, {"skuId": sid, "itemName": "", "amt": 0.0,
                                        "qty": 0.0, "_wp": 0.0, "_wq": 0.0})
            if not e["itemName"] and r.get("itemName"):
                e["itemName"] = r["itemName"]
            q = float(r.get("qty") or 0)
            e["amt"] += float(r.get("amt") or 0)
            e["qty"] += q
            pct = r.get("changeDodPct")
            if pct is not None and q > 0:
                e["_wp"] += float(pct) * q
                e["_wq"] += q
    rows = []
    for e in merged.values():
        qty, amt, wp, wq = e["qty"], e["amt"], e["_wp"], e["_wq"]
        if qty <= 0 or amt <= 0:
            continue
        rows.append({
            "skuId": e["skuId"], "itemName": e["itemName"],
            "priceLatest": round(amt / qty, 2),
            "pricePrev": None, "changeDod": None,
            "changeDodPct": round(wp / wq, 2) if wq else None,
            "amt": round(amt, 2), "qty": int(qty),
        })
    rows.sort(key=lambda r: r["amt"], reverse=True)
    total_amt = sum(r["amt"] for r in rows)
    total_qty = sum(r["qty"] for r in rows)
    up = sum(1 for r in rows if (r["changeDodPct"] or 0) > 0.5)
    down = sum(1 for r in rows if (r["changeDodPct"] or 0) < -0.5)
    return {
        "account": "all", "label": "全部账号（总览）",
        "accounts": [s.get("account") for s in snaps],
        "day": day,
        "generatedAt": max((s.get("generatedAt") or "") for s in snaps),
        "skuCount": len(rows), "up": up, "down": down,
        "amt": round(total_amt, 2), "qty": int(total_qty),
        "avgPrice": round(total_amt / total_qty, 2) if total_qty else None,
        "rows": rows,
        "accountSummaries": [
            {k: s.get(k) for k in ("account", "label", "day", "skuCount", "up", "down",
                                   "avgPrice", "generatedAt")}
            for s in snaps
        ],
    }


@app.get("/api/price/snapshot")
def api_price_snapshot(account: str | None = None):
    """最近一次「夜间自动核算」结果（凌晨抓完数据后由 pricewatch.run_nightly 落盘）。

    account='all' 时按 SKU 合并各账号，卡片仍能看到逐商品明细。
    """
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = account or settings.MAIN_ACCOUNT
    if acc != "all" and acc not in keys:
        acc = settings.MAIN_ACCOUNT
    today = ds.today().isoformat()
    if str(acc).lower() == "all":
        snap = _merged_snapshot()
        if not snap:
            return JSONResponse({"ok": False, "empty": True,
                                 "error": "还没有夜间核算记录（每天凌晨抓完数据后自动生成）"},
                                headers={"Cache-Control": "no-store"})
        snap["probe"] = _snapshot_attach_today(snap["rows"], "all", today)
        snap["today"] = today
        summaries = snap.pop("accountSummaries", [])
        return JSONResponse({"ok": True, "all": summaries, **snap},
                            headers={"Cache-Control": "no-store"})
    snap = pricewatch.latest_snapshot(acc)
    if not snap:
        return JSONResponse({"ok": False, "empty": True,
                             "error": "还没有夜间核算记录（每天凌晨抓完数据后自动生成）；"
                                      "下面价格表本身是现算的，可以先直接看"},
                            headers={"Cache-Control": "no-store"})
    snap["probe"] = _snapshot_attach_today(snap.get("rows") or [], acc, today)
    snap["today"] = today
    return JSONResponse({"ok": True, **snap}, headers={"Cache-Control": "no-store"})


@app.post("/api/price/snapshot/run")
def api_price_snapshot_run(account: str | None = None):
    """立刻重算一次前台价核算（与夜间任务同一个函数），补完数据后不用等夜里。"""
    accounts = [settings.get_account(account)] if account else settings.ad_accounts()
    try:
        done = pricewatch.run_nightly(accounts, log=_log_progress)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, "done": done,
            "errors": [x for x in done if x.get("error")]}


@app.get("/api/price/realtime")
def api_price_realtime(account: str | None = None):
    """今日实时前台价（商智 realtime 口径，对比昨天同一时刻），读本地快照。"""
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = account or settings.MAIN_ACCOUNT
    if acc != "all" and acc not in keys:
        acc = settings.MAIN_ACCOUNT
    snap = pricewatch.realtime_snapshot(acc)
    if not snap:
        return JSONResponse(
            {"ok": False, "empty": True,
             "error": "今天还没有实时数据：白天每 "
                      f"{max(settings.SZ_RT_INTERVAL // 60, 1)} 分钟自动刷新一次，"
                      "也可点右上角「刷新今日实时」"},
            headers={"Cache-Control": "no-store"})
    # 商品页探寻 + 京东联盟/浏览器含券到手价
    try:
        snap["probe"] = itemprobe.attach(snap.get("rows") or [], snap.get("day"))
        snap["union"] = unionprice.attach(snap.get("rows") or [], snap.get("day"))
        for r in snap.get("rows") or []:
            r["priceFront"] = (r.get("unionPrice")
                               if r.get("unionPrice") is not None
                               else (r.get("probePrice")
                                     if r.get("probePrice") is not None else r.get("price")))
    except Exception as exc:  # noqa: BLE001
        snap["probe"] = {"available": False,
                         "error": f"{type(exc).__name__}: {exc}"[:200]}
    return JSONResponse({"ok": True, **snap}, headers={"Cache-Control": "no-store"})


@app.post("/api/price/probe")
def api_price_probe(skus: str = "", account: str = "", force: int = 0):
    """探寻降价商品的前台原因：逐个打开商品页取展示价 + 活动标识（后台线程）。"""
    keys = [a["key"] for a in settings.ad_accounts()]
    acc = account if account in keys else settings.MAIN_ACCOUNT
    ids = [s for s in re.split(r"[,\s]+", skus or "") if s.strip()]
    res = itemprobe.start(ids, day=ds.today().isoformat(), account=acc,
                          force=bool(force))
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


@app.get("/api/price/probe/status")
def api_price_probe_status():
    """商品页探寻进度（页面轮询用）。"""
    st = itemprobe.status()
    # 内部 _RUN 里的 ok / fail 是成功/失败计数，避免盖掉接口的 ok=true
    st["okCount"] = st.pop("ok", 0)
    st["failCount"] = st.pop("fail", 0)
    return JSONResponse({"ok": True, **st},
                        headers={"Cache-Control": "no-store"})


@app.get("/api/price/top-probe/status")
def api_price_top_probe_status():
    """读取商智 Top-N 多账号分片商品页查价进度与配置。"""
    st = itemprobe.shard_status()
    st["okCount"] = st.pop("ok", 0)
    st["failCount"] = st.pop("fail", 0)
    return JSONResponse({"ok": True, **st}, headers={"Cache-Control": "no-store"})


@app.post("/api/price/top-probe/run")
async def api_price_top_probe_run(request: Request):
    """立即触发下一批多账号分片查商品页真实到手价（线程池启动，绝不阻塞事件循环）。"""
    import asyncio
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    bs = (body or {}).get("batchSize") or (body or {}).get("topN")
    per_acc = (body or {}).get("perAccount")
    force_reset = bool((body or {}).get("forceReset", False))
    res = await asyncio.to_thread(
        itemprobe.start_top_sharded,
        batch_size=bs, per_account=per_acc, force_reset=force_reset, log=_log_progress,
    )
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


@app.post("/api/price/top-probe/stop")
def api_price_top_probe_stop():
    """立刻停止正在运行的按天分批查价任务。"""
    res = itemprobe.stop_top_sharded(log=_log_progress)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


@app.post("/api/price/top-probe/config")
async def api_price_top_probe_config(request: Request):
    """保存按天分批多账号自动查价配置，并重置下次抖动计划时间。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    b = body or {}
    cfg = itemprobe.save_top_config(
        enabled=b.get("enabled"),
        batch_size=b.get("batchSize") if b.get("batchSize") is not None else b.get("topN"),
        per_account=b.get("perAccount"),
        batch_interval_min=(b.get("batchIntervalMin")
                            if b.get("batchIntervalMin") is not None else b.get("intervalMin")),
        start_hour=b.get("startHour"),
        max_daily_skus=b.get("maxDailySkus"),
    )
    _daily_probe_state["next_at"] = 0.0
    return JSONResponse({"ok": True, "config": cfg}, headers={"Cache-Control": "no-store"})


@app.post("/api/price/realtime/fetch")
def api_price_realtime_fetch(account: str | None = None):
    """立刻抓一次今日实时商品明细（只抓 sz_product_rt，需要浏览器登录态）。"""
    accs = (settings.ad_accounts() if not account or str(account).lower() == "all"
            else [settings.get_account(account)])
    info = scrape_day.lock_info()
    if info.get("locked") and info.get("alive"):
        return {"ok": False, "error": "正在执行其它抓取任务，等它结束再刷新"}
    today = ds.today().isoformat()
    try:
        return scrape_day.run_background(accs, today, today, force=True,
                                         kinds=["sz_product_rt"],
                                         name="sz-realtime", trigger="manual")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


# ================================================================ POP 店订单
# 数据在 jd_roi/pop_orders.py：用已登录的商家后台页面按天缓存订单列表。
# 这里只做页面与接口：页面查询/筛选纯本地读缓存；「抓取」与「含明文导出」才开浏览器。
POP_CSS = """
.pop-head-row{display:flex;align-items:flex-end;justify-content:space-between;gap:14px;flex-wrap:wrap}
.pop-head-actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.pop-toolbar{position:sticky;top:0;z-index:20;background:var(--canvas);padding:14px 16px;
  border:1px solid var(--hair);border-radius:var(--r);margin-bottom:14px;
  box-shadow:0 4px 16px rgba(24,20,16,.04)}
.popbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.popbar input[type=date],.popbar input[type=time],.popbar input[type=text],.popbar select{
  padding:6px 10px;border-radius:8px;border:1px solid var(--hair);background:var(--surface-card);
  color:var(--ink);font-size:13px}
.popbar input[type=time]{width:124px}
.popbar input[type=text]{min-width:220px;flex:1 1 200px;max-width:300px}
.pop-prod-head input{min-width:220px;padding:6px 10px;border-radius:8px;border:1px solid var(--hair);
  background:var(--surface-card);color:var(--ink);font-size:12.5px}
.popprod tfoot td{font-weight:700;background:var(--soft);border-top:2px solid var(--hair)}
.popbar .fld{display:inline-flex;align-items:center;gap:5px;margin:0;font-size:12.5px;color:var(--muted)}
.pop-meta-strip{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
  margin-top:10px;padding-top:10px;border-top:1px dashed var(--hair);font-size:12.5px;color:var(--muted)}
.pop-kpi-inline{display:flex;gap:18px;flex-wrap:wrap;align-items:baseline}
.pop-kpi-inline .ki{display:inline-flex;align-items:baseline;gap:5px}
.pop-kpi-inline .ki b{font-size:16px;color:var(--ink);font-family:var(--mono);font-variant-numeric:tabular-nums}
.pop-kpi-inline .ki.accent b{color:var(--accent)}

/* 状态分布交互条 */
.pop-status-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-bottom:14px}
.st-card{display:flex;flex-direction:column;gap:3px;padding:11px 14px;border-radius:12px;
  border:1px solid var(--hair);background:var(--canvas);cursor:pointer;text-align:left;
  transition:border-color .15s,transform .12s,box-shadow .15s;position:relative;overflow:hidden}
.st-card:hover{border-color:var(--muted2);transform:translateY(-1px)}
.st-card.active{border-color:var(--accent);box-shadow:0 0 0 2px rgba(196,93,48,.16);background:var(--surface-card)}
.st-card .st-top{display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:12.5px;color:var(--muted)}
.st-card .st-cnt{font-size:24px;font-weight:700;line-height:1.15;color:var(--ink);
  font-family:var(--mono);font-variant-numeric:tabular-nums}
.st-card .st-sub{font-size:11.5px;color:var(--muted2);font-family:var(--mono)}
.st-card.tone-pending .st-cnt{color:var(--tealink)}
.st-card.tone-pending{border-left:3px solid var(--tealink)}
.st-card.tone-ok .st-cnt{color:var(--greenink)}
.st-card.tone-bad .st-cnt{color:var(--redink)}
.st-card.tone-warn .st-cnt{color:var(--amberink)}

/* 货物分布（每种货物多少单） */
.pop-prod-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.pop-prod-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(235px,1fr));gap:10px;
  max-height:320px;overflow:auto;padding:2px}
.prod-card{display:flex;flex-direction:column;gap:6px;padding:10px 12px;border-radius:11px;
  border:1px solid var(--hair);background:var(--surface-card);cursor:pointer;text-align:left;
  transition:border-color .15s,background .15s,box-shadow .15s}
.prod-card:hover{border-color:var(--muted2);background:var(--canvas)}
.prod-card.active{border-color:var(--accent);background:var(--canvas);box-shadow:0 0 0 2px rgba(196,93,48,.16)}
.prod-card .pc-top{display:flex;align-items:center;gap:9px}
.prod-card img{width:38px;height:38px;border-radius:7px;object-fit:cover;border:1px solid var(--hair);
  background:var(--soft);flex:none}
.prod-card .pc-title{flex:1;min-width:0}
.prod-card .pc-spec{font-size:13.5px;font-weight:600;color:var(--ink);white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.prod-card .pc-full{font-size:11px;color:var(--muted2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.prod-card .pc-num{text-align:right;flex:none}
.prod-card .pc-orders{font-size:19px;font-weight:700;color:var(--ink);font-family:var(--mono);line-height:1.1}
.prod-card .pc-orders small{font-size:11px;font-weight:500;color:var(--muted);margin-left:2px}
.prod-card .pc-items{font-size:11px;color:var(--muted2);font-family:var(--mono)}
.prod-card .pc-bar{height:4px;border-radius:99px;background:var(--soft);overflow:hidden}
.prod-card .pc-bar i{display:block;height:100%;border-radius:99px;background:var(--accent);opacity:.78}
.prod-card .pc-tags{display:flex;gap:5px;flex-wrap:wrap;align-items:center}
.prod-card .pc-pick{font-size:10.5px;font-weight:600;color:var(--accent);margin-left:auto;white-space:nowrap}
.pc-tag{font-size:10.5px;padding:1px 6px;border-radius:999px;background:var(--canvas);
  color:var(--muted);border:1px solid var(--hair);font-family:var(--mono)}
.pc-tag.t-pending{background:var(--tealbg);color:var(--tealink);border-color:transparent;font-weight:600}
.pc-tag.t-ok{background:var(--greenbg);color:var(--greenink);border-color:transparent}
.pc-tag.t-bad{background:var(--redbg);color:var(--redink);border-color:transparent}
.pc-tag.t-warn{background:var(--amberbg);color:var(--amberink);border-color:transparent}

/* 主体：订单明细 */
.pop-main-card{border-color:var(--hair)}
.pop-main-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.pop-active-filters{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.fchip{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:999px;
  font-size:12px;background:var(--amberbg);color:var(--amberink);font-weight:600;cursor:pointer;border:none}
.fchip:hover{opacity:.85}
.pop-export-group{display:flex;gap:7px;flex-wrap:wrap;align-items:center}
.poporder img,.popprod img{width:36px;height:36px;object-fit:cover;border-radius:6px;
  border:1px solid var(--hair);background:var(--soft);flex:none}
.poporder .pname,.popprod .pname{display:flex;align-items:flex-start;gap:9px;min-width:250px;text-align:left}
.poporder td{vertical-align:top}
.spec-badge{display:inline-block;padding:1px 7px;border-radius:6px;font-size:12px;font-weight:600;
  background:var(--soft);color:var(--ink);margin-right:4px}
.oid-copy{cursor:pointer;border-bottom:1px dashed transparent}
.oid-copy:hover{border-bottom-color:var(--accent);color:var(--accent)}
.cons-plain{color:var(--ink);font-weight:500}
.cons-addr{font-size:11.5px;color:var(--muted);max-width:260px;line-height:1.4;margin-top:2px;word-break:break-all}
.popday td,.popday th{white-space:nowrap}
.popday tr.off td{color:var(--muted2)}
.popday tr.today td{background:var(--amberbg)}
.popday tr.clickable{cursor:pointer}
.popday tr.clickable:hover td{background:var(--soft)}
.popday tfoot td{font-weight:600;background:var(--soft);border-top:1px solid var(--hair)}
.popprod{max-height:360px}
.pill{display:inline-block;padding:2px 9px;border-radius:9999px;font-size:11.5px;font-weight:600;
  white-space:nowrap;background:var(--surface-card);color:var(--muted)}
.pill.ok{background:var(--greenbg);color:var(--greenink)}
.pill.warn{background:var(--amberbg);color:var(--amberink)}
.pill.bad{background:var(--redbg);color:var(--redink)}
.pill.info{background:var(--tealbg);color:var(--tealink)}
.poplog{background:var(--dark);color:var(--on-dark);border-radius:var(--r-sm);padding:10px 12px;
  font-size:11.5px;line-height:1.7;max-height:160px;overflow:auto;white-space:pre-wrap;
  font-family:var(--mono);margin:0 0 12px;display:none}
.popwarn{color:var(--amberink);background:var(--amberbg);border-radius:8px;padding:8px 12px;
  font-size:12.5px;margin:0 0 12px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.pop-details summary{cursor:pointer;font-weight:600;font-size:15px;color:var(--ink);
  list-style:none;display:flex;align-items:center;justify-content:space-between}
.pop-details summary::-webkit-details-marker{display:none}
.pop-details[open] summary{margin-bottom:12px}
.st-card .st-hint{font-size:10.5px;color:var(--muted2);padding:1px 6px;border-radius:999px;background:var(--soft)}
.st-card.active .st-hint{background:var(--accent);color:#fff}
.pop-modal-mask{position:fixed;inset:0;background:rgba(24,20,16,.42);z-index:100;display:none;
  align-items:center;justify-content:center;padding:16px}
.pop-modal-mask.open{display:flex}
.pop-modal{background:var(--canvas);border:1px solid var(--hair);border-radius:16px;
  max-width:480px;width:100%;padding:20px 22px;box-shadow:0 20px 50px rgba(0,0,0,.22)}
.pop-modal h3{margin:0 0 8px;font-size:17px;color:var(--ink)}
.pop-modal p{margin:0 0 12px;font-size:13px;color:var(--muted);line-height:1.6}
.pop-modal .mrow{display:flex;gap:8px;align-items:center;margin:10px 0}
.pop-modal input[type=text]{flex:1;padding:8px 11px;border-radius:8px;border:1px solid var(--hair);
  background:var(--surface-card);color:var(--ink);font-size:14px;font-family:var(--mono)}
.pop-modal .mstat{font-size:12.5px;padding:8px 10px;border-radius:8px;background:var(--soft);
  color:var(--ink);margin:8px 0;display:none;line-height:1.5}
.pop-modal .mstat.err{background:var(--redbg);color:var(--redink)}
.pop-modal .mstat.ok{background:var(--greenbg);color:var(--greenink)}
.pop-modal .mfoot{display:flex;justify-content:flex-end;gap:8px;margin-top:14px}
"""

POP_JS = r"""
(function(){
var INIT = window.POP_INIT || {};
var STATE = {statuses: [], skus: [], skuLabels: {}, prodView: 'cards', lastData: null};
function $(id){ return document.getElementById(id); }
function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}
function qarg(s){ return esc(JSON.stringify(String(s == null ? '' : s))); }
/* SKU 编号 → 京东商品页；新标签打开（与「SKU 前台价」页一致） */
function skuLink(sid){
  var s = String(sid == null ? '' : sid);
  if(!s) return '';
  return '<a class="skulink" href="https://item.jd.com/' + esc(s) + '.html"'
    + ' target="_blank" rel="noopener noreferrer" title="在新标签打开京东商品页">'
    + esc(s) + '</a>';
}
function isPicked(sid){ return STATE.skus.indexOf(String(sid == null ? '' : sid)) >= 0; }
function num(n){ return (n == null || isNaN(n)) ? '—' : Number(n).toLocaleString('zh-CN'); }
/* 多词筛选：「；」任一命中（或），「：」同时命中（且），全角半角都认 */
function _matchQ(text, q){
  if(!q) return true;
  var t = String(text || '').toLowerCase();
  var groups = String(q).split(/[：:]/);
  for(var g = 0; g < groups.length; g++){
    var part = groups[g].trim();
    if(!part) continue;
    var words = part.split(/[；;]/).map(function(x){ return x.trim().toLowerCase(); })
                  .filter(function(x){ return x; });
    if(!words.length) continue;
    var hit = false;
    for(var w = 0; w < words.length; w++){ if(t.indexOf(words[w]) >= 0){ hit = true; break; } }
    if(!hit) return false;
  }
  return true;
}
function money(n){
  if(n == null || isNaN(n)) return '—';
  return '¥' + Number(n).toLocaleString('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
}
function pill(s){
  var cls = '';
  if(s === '已完成') cls = 'ok';
  else if(s === '已取消') cls = 'bad';
  else if(s === '未付款') cls = 'warn';
  else if(s === '待出库' || s === '已出库' || s === '锁定') cls = 'info';
  return '<span class="pill ' + cls + '">' + esc(s || '—') + '</span>';
}
function statusTone(s){
  if(s === '待出库') return 'tone-pending';
  if(s === '已完成') return 'tone-ok';
  if(s === '已取消') return 'tone-bad';
  if(s === '未付款' || s === '锁定') return 'tone-warn';
  return '';
}
function tagCls(s){
  if(s === '待出库') return 't-pending';
  if(s === '已完成') return 't-ok';
  if(s === '已取消') return 't-bad';
  if(s === '未付款' || s === '锁定') return 't-warn';
  return '';
}
function msg(s, bad){
  var el = $('popMsg'); if(!el) return;
  el.textContent = s || '';
  el.style.color = bad ? 'var(--redink)' : 'var(--muted)';
}
function showBanner(htmlText){
  var el = $('popBanner'); if(!el) return;
  if(!htmlText){ el.style.display = 'none'; el.innerHTML = ''; return; }
  el.style.display = 'flex';
  el.innerHTML = htmlText;
}
function params(extra){
  var p = new URLSearchParams();
  p.set('start', $('popStart').value || INIT.start || '');
  p.set('end', $('popEnd').value || INIT.end || '');
  p.set('start_time', $('popStartTime').value || '16:00:00');
  p.set('end_time', $('popEndTime').value || '16:00:00');
  p.set('keyword', ($('popKw').value || '').trim());
  p.set('status', STATE.statuses.join(','));
  p.set('sku', STATE.skus.join(','));
  if($('popAcc') && $('popAcc').value) p.set('account', $('popAcc').value);
  if(extra){
    Object.keys(extra).forEach(function(k){ p.set(k, extra[k]); });
  }
  return p.toString();
}

function renderInlineKpis(j){
  var t = j.totals || {};
  var html = ''
    + '<span class="ki accent">订单 <b>' + num(t.orders) + '</b> 单</span>'
    + '<span class="ki">件数 <b>' + num(t.items) + '</b> 件</span>'
    + '<span class="ki">实付 <b>' + money(t.amount) + '</b></span>'
    + '<span class="ki">客单价 <b>' + money(t.avg) + '</b></span>';
  if(t.plainCount > 0){
    html += '<span class="ki">已缓存明文 <b>' + num(t.plainCount) + '/' + num(t.orders) + '</b></span>';
  }
  $('popKpiInline').innerHTML = html;
}

function renderStatuses(j){
  var list = j.byStatus || [];
  var allOrders = 0, allItems = 0, allAmt = 0;
  list.forEach(function(s){ allOrders += s.orders || 0; allItems += s.items || 0; allAmt += s.amount || 0; });
  var noStatus = !STATE.statuses.length;
  var cards = [];
  cards.push(
    '<button type="button" class="st-card' + (noStatus ? ' active' : '') + '" onclick="POP.clearStatus()">'
    + '<div class="st-top"><span>全部订单</span><span class="st-hint">' + (noStatus ? '已选 ✓' : '点选') + '</span></div>'
    + '<div class="st-cnt">' + num(allOrders) + '<span style="font-size:12px;font-weight:500;color:var(--muted);margin-left:3px">单</span></div>'
    + '<div class="st-sub">' + num(allItems) + ' 件 · ' + money(allAmt) + '</div>'
    + '</button>'
  );
  list.forEach(function(s){
    var pct = allOrders > 0 ? Math.round((s.orders || 0) * 100 / allOrders) : 0;
    var active = STATE.statuses.indexOf(s.status) >= 0 ? ' active' : '';
    var tone = statusTone(s.status);
    cards.push(
      '<button type="button" class="st-card ' + tone + active + '" title="单击筛选，Ctrl/⌘ + 单击多选" '
      + 'onclick="POP.pickStatus(' + qarg(s.status) + ',event)">'
      + '<div class="st-top"><span>' + esc(s.status) + ' · ' + pct + '%</span><span class="st-hint">' + (active ? '已选 ✓' : '点选') + '</span></div>'
      + '<div class="st-cnt">' + num(s.orders) + '<span style="font-size:12px;font-weight:500;color:var(--muted);margin-left:3px">单</span></div>'
      + '<div class="st-sub">' + num(s.items) + ' 件 · ' + money(s.amount) + '</div>'
      + '</button>'
    );
  });
  $('popStatusStrip').innerHTML = cards.join('');
  var sel = $('popStatus');
  if(sel){
    var multi = STATE.statuses.length > 1;
    var opts = '<option value="">全部状态 (' + num(allOrders) + '单)</option>';
    if(multi){
      opts += '<option value="__multi__">已选 ' + STATE.statuses.length + ' 种状态（多选）</option>';
    }
    list.forEach(function(s){
      opts += '<option value="' + esc(s.status) + '">' + esc(s.status) + ' (' + num(s.orders) + '单)</option>';
    });
    sel.innerHTML = opts;
    sel.value = multi ? '__multi__' : (STATE.statuses[0] || '');
  }
}

function renderProducts(j){
  j = j || STATE.lastData || {};
  var all = j.byProduct || [];
  var kw = ($('prodSearch') ? $('prodSearch').value : '').trim();
  var list = kw ? all.filter(function(p){
    return _matchQ(String(p.skuId || '') + ' ' + String(p.name || '') + ' ' + String(p.shortSpec || ''), kw);
  }) : all;
  var sumOrd = 0, sumItems = 0, sumAmt = 0;
  list.forEach(function(p){ sumOrd += p.orders || 0; sumItems += p.items || 0; sumAmt += p.amount || 0; });
  $('popProdCount').textContent = (kw ? ('匹配 ' + list.length + ' / ' + all.length + ' 种货物') : ('共 ' + all.length + ' 种货物'))
    + ' · 合计 ' + num(sumOrd) + ' 单 · ' + num(sumItems) + ' 件 · ' + money(sumAmt)
    + (STATE.statuses.length ? '（' + STATE.statuses.join('+') + '）' : '')
    + (STATE.skus.length ? ' · 已选 ' + STATE.skus.length + ' 种' : '');
  var maxOrders = list.length ? Math.max.apply(null, list.map(function(x){ return x.orders || 0; })) : 1;

  if(STATE.prodView === 'table'){
    $('popProdGrid').style.display = 'none';
    $('popProdTblWrap').style.display = 'block';
    var rows = list.slice(0, 300).map(function(p, i){
      var sid = p.skuId || p.name || '';
      var active = isPicked(sid) ? ' style="background:var(--amberbg)"' : '';
      var sc = p.statusCounts || {};
      var tags = Object.keys(sc).map(function(st){
        return '<span class="pc-tag ' + tagCls(st) + '">' + esc(st) + ' ' + num(sc[st]) + '</span>';
      }).join(' ');
      return '<tr' + active + ' style="cursor:pointer" onclick="POP.pickSku(' + qarg(sid) + ',' + qarg(p.shortSpec || p.name) + ',event)">'
        + '<td class="n">' + (i + 1) + '</td>'
        + '<td class="l"><div class="pname">' + (p.img ? '<img loading="lazy" src="' + esc(p.img) + '">' : '')
        + '<div><div><b>' + esc(p.shortSpec || p.name) + '</b></div>'
        + '<div class="mini" style="color:var(--muted2)">' + esc(p.name) + '</div></div></div></td>'
        + '<td class="n"><b>' + num(p.orders) + '</b></td>'
        + '<td class="n">' + num(p.items) + '</td>'
        + '<td class="l"><div class="pc-tags">' + tags + '</div></td>'
        + '<td class="n mono">' + money(p.amount) + '</td></tr>';
    }).join('');
    $('popProdBody').innerHTML = rows || '<tr><td colspan="6" class="l">没有匹配的货物</td></tr>';
    if($('popProdFoot')) $('popProdFoot').innerHTML = list.length
      ? '<tr><td class="l" colspan="2"><b>' + (kw ? '筛选合计' : '合计') + '</b></td>'
        + '<td class="n"><b>' + num(sumOrd) + '</b></td>'
        + '<td class="n"><b>' + num(sumItems) + '</b></td>'
        + '<td class="l"></td>'
        + '<td class="n"><b>' + money(sumAmt) + '</b></td></tr>'
      : '';
    return;
  }

  $('popProdGrid').style.display = 'grid';
  $('popProdTblWrap').style.display = 'none';
  if(!list.length){
    $('popProdGrid').innerHTML = '<div class="hint" style="padding:12px 4px">当前筛选条件下没有货物</div>';
    return;
  }
  var html = list.slice(0, 60).map(function(p){
    var sid = p.skuId || p.name || '';
    var active = isPicked(sid) ? ' active' : '';
    var pct = Math.max(4, Math.round((p.orders || 0) * 100 / Math.max(maxOrders, 1)));
    var sc = p.statusCounts || {};
    var orderKeys = ['待出库', '锁定', '未付款', '已出库', '已完成', '已取消'];
    var keys = Object.keys(sc).sort(function(a, b){
      var ia = orderKeys.indexOf(a), ib = orderKeys.indexOf(b);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    var tags = keys.map(function(st){
      return '<span class="pc-tag ' + tagCls(st) + '">' + esc(st) + ' ' + num(sc[st]) + '</span>';
    }).join('');
    return '<button type="button" class="prod-card' + active + '" title="' + esc(p.name) + '（单击筛选，Ctrl/⌘ + 单击多选）" '
      + 'onclick="POP.pickSku(' + qarg(sid) + ',' + qarg(p.shortSpec || p.name) + ',event)">'
      + '<div class="pc-top">'
      + (p.img ? '<img loading="lazy" src="' + esc(p.img) + '">' : '')
      + '<div class="pc-title"><div class="pc-spec">' + esc(p.shortSpec || p.name) + '</div>'
      + '<div class="pc-full">' + esc(p.name) + '</div></div>'
      + '<div class="pc-num"><div class="pc-orders">' + num(p.orders) + '<small>单</small></div>'
      + '<div class="pc-items">' + num(p.items) + ' 件 · ' + money(p.amount) + '</div></div>'
      + '</div>'
      + '<div class="pc-bar"><i style="width:' + pct + '%"></i></div>'
      + '<div class="pc-tags">' + tags + (active ? '<span class="pc-pick">已选 ✓</span>' : '') + '</div>'
      + '</button>';
  }).join('');
  $('popProdGrid').innerHTML = html;
}

function renderActiveFilters(){
  var chips = [];
  STATE.statuses.forEach(function(st){
    chips.push('<button type="button" class="fchip" onclick="POP.removeStatus(' + qarg(st) + ')">状态：' + esc(st) + ' ×</button>');
  });
  if(STATE.statuses.length > 1){
    chips.push('<button type="button" class="fchip" onclick="POP.clearStatus()">清空状态筛选</button>');
  }
  if(STATE.skus.length && STATE.skus.length <= 6){
    STATE.skus.forEach(function(sid){
      chips.push('<button type="button" class="fchip" onclick="POP.removeSku(' + qarg(sid) + ')">货物：'
        + esc(STATE.skuLabels[sid] || sid) + ' ×</button>');
    });
  } else if(STATE.skus.length){
    chips.push('<button type="button" class="fchip" onclick="POP.clearSku()">货物：已选 '
      + STATE.skus.length + ' 种 ×</button>');
  }
  if(STATE.skus.length > 1){
    chips.push('<button type="button" class="fchip" onclick="POP.clearSku()">清空货物筛选</button>');
  }
  var kw = ($('popKw').value || '').trim();
  if(kw){
    chips.push('<button type="button" class="fchip" onclick="POP.clearKw()">关键词：' + esc(kw) + ' ×</button>');
  }
  $('popActiveFilters').innerHTML = chips.join('');
}

function renderOrders(j){
  var list = j.rows || [];
  var shown = list.slice(0, 600);
  var rows = shown.map(function(o){
    var items = (o.items || []).map(function(it){
      return '<div class="mini"><span class="spec-badge">' + esc(o.items.length === 1 && o.shortSpec ? o.shortSpec : (it.name || '').slice(0, 26)) + '</span>'
        + '<span style="color:var(--muted2)">×' + num(it.num) + '</span>'
        + '<div class="mini" style="color:var(--muted2);margin-top:2px">' + esc(it.name) + '</div>'
        + (it.skuId ? '<div class="mini" style="margin-top:1px">SKU ' + skuLink(it.skuId) + '</div>' : '')
        + '</div>';
    }).join('');
    var consHtml = '';
    if(o.consPlain){
      consHtml = '<div class="cons-plain">' + esc(o.consName || '') + (o.consPhone ? ' <span class="mono" style="color:var(--muted)">' + esc(o.consPhone) + '</span>' : '') + '</div>'
        + (o.consAddress ? '<div class="cons-addr">' + esc(o.consAddress) + '</div>' : '');
    } else {
      consHtml = '<div>' + esc(o.consName || '—') + (o.consPhone ? ' <span class="mini mono" style="color:var(--muted2)">' + esc(o.consPhone) + '</span>' : '') + '</div>'
        + '<div class="mini" style="color:var(--muted2)">' + esc(o.userPin || '') + '</div>';
    }
    return '<tr>'
      + '<td class="l mono" style="white-space:nowrap">' + esc(o.orderTime) + '</td>'
      + '<td class="l mono"><span class="oid-copy" title="点击复制订单号" onclick="POP.copyOid(' + qarg(o.orderId) + ')">' + esc(o.orderId) + '</span></td>'
      + '<td class="l"><div class="pname">' + (o.img ? '<img loading="lazy" src="' + esc(o.img) + '">' : '')
      + '<div>' + items + '</div></div></td>'
      + '<td class="n"><b>' + num(o.skuTotalNum) + '</b></td>'
      + '<td class="n mono">' + money(o.amount) + '</td>'
      + '<td class="l">' + pill(o.status) + '</td>'
      + '<td class="l">' + consHtml + '</td></tr>';
  }).join('');
  $('popOrderBody').innerHTML = rows || '<tr><td colspan="7" class="l">当前筛选条件下没有订单</td></tr>';
  var totItems = 0, totAmt = 0;
  list.forEach(function(o){ totItems += o.skuTotalNum || 0; totAmt += o.amount || 0; });
  $('popOrderCount').textContent = '共 ' + list.length + ' 单 · ' + num(totItems) + ' 件 · '
    + money(totAmt) + (list.length > shown.length ? '（显示前 ' + shown.length + ' 单，导出含全部）' : '');
}

function renderDays(j){
  var days = (j.byDay || []).slice().reverse();
  var today = INIT.today || '';
  var rows = days.map(function(d){
    var cls = (d.cached ? 'clickable' : 'off clickable');
    if(d.day === today) cls += ' today';
    return '<tr class="' + cls + '" title="点击查看这一天（00:00:00 ~ 23:59:59）" onclick="POP.pickDay(' + qarg(d.day) + ')">'
      + '<td class="l mono">' + esc(d.day) + (d.day === today ? ' <span class="pill warn">今天</span>' : '') + '</td>'
      + '<td class="n"><b>' + num(d.orders) + '</b></td>'
      + '<td class="n">' + num(d.valid) + '</td>'
      + '<td class="n">' + num(d.canceled) + '</td>'
      + '<td class="n">' + num(d.items) + '</td>'
      + '<td class="n mono">' + money(d.amount) + '</td>'
      + '<td class="n mono">' + money(d.avg) + '</td>'
      + '<td class="l">' + (d.cached ? '<span class="pill ok">已缓存</span>'
                                     : '<span class="pill">未抓取</span>') + '</td></tr>';
  }).join('');
  $('popDayBody').innerHTML = rows || '<tr><td colspan="8" class="l">区间内没有缓存，点「抓取 / 刷新」</td></tr>';
  var t = j.totals || {};
  var sumValid = 0, sumCanceled = 0;
  (j.byDay || []).forEach(function(d){ sumValid += d.valid || 0; sumCanceled += d.canceled || 0; });
  $('popDayFoot').innerHTML = '<tr><td class="l">合计（当前筛选）</td>'
    + '<td class="n">' + num(t.orders) + '</td>'
    + '<td class="n">' + num(sumValid) + '</td>'
    + '<td class="n">' + num(sumCanceled) + '</td>'
    + '<td class="n">' + num(t.items) + '</td>'
    + '<td class="n mono">' + money(t.amount) + '</td>'
    + '<td class="n mono">' + money(t.avg) + '</td>'
    + '<td class="l">已缓存 ' + num(t.cachedDays) + '/' + num(t.days) + ' 天</td></tr>';
}

function render(j){
  if(!j || !j.ok){ msg((j && j.error) || '查询失败', true); return; }
  STATE.lastData = j;
  var t = j.totals || {};
  var extra = '';
  if((j.missingDays || []).length){
    extra = ' · 未抓取 ' + j.missingDays.length + ' 天（'
      + j.missingDays.slice(0, 4).join('、') + (j.missingDays.length > 4 ? '…' : '') + '）';
  }
  msg((j.label || j.account || '') + ' · ' + j.start + ' ' + (j.startTime || '')
      + ' ~ ' + j.end + ' ' + (j.endTime || '')
      + ' · 已缓存 ' + num(t.cachedDays) + '/' + num(t.days) + ' 天' + extra);
  renderInlineKpis(j);
  renderStatuses(j);
  renderProducts(j);
  renderActiveFilters();
  renderOrders(j);
  renderDays(j);
}

var TIMER = null;
var SEQ = 0;
function run(){
  var my = ++SEQ;
  msg('读取本地订单缓存…');
  fetch('/api/pop/orders?' + params()).then(function(r){
    return r.json().catch(function(){
      return {ok: false, error: '服务返回异常（HTTP ' + r.status + '），请稍后重试'};
    });
  }).then(function(j){
    if(my !== SEQ) return;   // 连点多选时丢弃过期响应，避免旧结果覆盖新选择
    render(j);
  }).catch(function(e){ if(my === SEQ) msg('查询失败：' + e, true); });
}
function debounce(){
  clearTimeout(TIMER);
  TIMER = setTimeout(run, 300);
}
function pickStatus(st, ev){
  st = String(st == null ? '' : st);
  var multi = !!(ev && (ev.ctrlKey || ev.metaKey));
  var idx = STATE.statuses.indexOf(st);
  if(multi){
    if(idx >= 0) STATE.statuses.splice(idx, 1);
    else STATE.statuses.push(st);
  } else if(idx >= 0 && STATE.statuses.length === 1){
    STATE.statuses = [];
  } else {
    STATE.statuses = [st];
  }
  refreshPickUI();
  run();
}
function removeStatus(st){
  var idx = STATE.statuses.indexOf(String(st == null ? '' : st));
  if(idx >= 0) STATE.statuses.splice(idx, 1);
  refreshPickUI();
  run();
}
function clearStatus(){
  STATE.statuses = [];
  refreshPickUI();
  run();
}
function onStatusSelect(st){
  if(st === '__multi__') return;   // 下拉框里的「已选 N 种」占位项，不改选择
  STATE.statuses = st ? [st] : [];
  refreshPickUI();
  run();
}
function refreshPickUI(){
  if(STATE.lastData){ renderStatuses(STATE.lastData); renderProducts(STATE.lastData); renderActiveFilters(); }
}
function pickSku(sid, label, ev){
  sid = String(sid == null ? '' : sid);
  var multi = !!(ev && (ev.ctrlKey || ev.metaKey));
  var idx = STATE.skus.indexOf(sid);
  if(multi){
    if(idx >= 0){
      STATE.skus.splice(idx, 1);
      delete STATE.skuLabels[sid];
    } else {
      STATE.skus.push(sid);
      STATE.skuLabels[sid] = label || sid;
    }
  } else if(idx >= 0 && STATE.skus.length === 1){
    STATE.skus = [];
    STATE.skuLabels = {};
  } else {
    STATE.skus = [sid];
    STATE.skuLabels = {};
    STATE.skuLabels[sid] = label || sid;
  }
  refreshPickUI();
  run();
}
function removeSku(sid){
  sid = String(sid == null ? '' : sid);
  var idx = STATE.skus.indexOf(sid);
  if(idx >= 0){
    STATE.skus.splice(idx, 1);
    delete STATE.skuLabels[sid];
  }
  refreshPickUI();
  run();
}
function clearSku(){
  STATE.skus = [];
  STATE.skuLabels = {};
  refreshPickUI();
  run();
}
function clearKw(){
  $('popKw').value = '';
  run();
}
function toggleProdView(v){
  STATE.prodView = v;
  $('btnViewCards').classList.toggle('active', v === 'cards');
  $('btnViewTable').classList.toggle('active', v === 'table');
  if(STATE.lastData) renderProducts(STATE.lastData);
}
function iso(d){
  var m = d.getMonth() + 1, day = d.getDate();
  return d.getFullYear() + '-' + (m < 10 ? '0' : '') + m + '-' + (day < 10 ? '0' : '') + day;
}
function shiftDay(d, n){
  var x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  x.setDate(x.getDate() - n);
  return x;
}
function quick(k){
  var end = new Date(), start = new Date();
  var st = $('popStartTime').value || '16:00:00';
  var et = $('popEndTime').value || '16:00:00';
  // 起时刻 >= 止时刻（如 16:00:00 ~ 16:00:00）视为跨日截单窗口，切日期时不重置用户设定的截单时刻
  var crossDay = st >= et;
  if(k === 'win24'){
    start = shiftDay(end, 1);
    $('popStartTime').value = '16:00:00';
    $('popEndTime').value = '16:00:00';
  } else if(k === 'today'){
    if(crossDay) start = shiftDay(end, 1);
  } else if(k === 'yesterday'){
    end = shiftDay(end, 1);
    start = shiftDay(end, crossDay ? 1 : 0);
  } else if(k === 'd7'){
    start = shiftDay(end, crossDay ? 7 : 6);
  } else if(k === 'd30'){
    start = shiftDay(end, crossDay ? 30 : 29);
  } else if(k === 'month'){
    start = new Date(end.getFullYear(), end.getMonth(), 1);
    if(crossDay) start = shiftDay(start, 1);
  }
  $('popEnd').value = iso(end);
  $('popStart').value = iso(start);
  run();
}
function pickDay(day){
  var st = $('popStartTime').value || '16:00:00';
  var et = $('popEndTime').value || '16:00:00';
  if(st >= et){
    var d = new Date(day + 'T00:00:00');
    d.setDate(d.getDate() - 1);
    $('popStart').value = iso(d);
    $('popEnd').value = day;
  } else {
    $('popStart').value = day;
    $('popEnd').value = day;
  }
  run();
}
function copyOid(oid){
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(oid).then(function(){ msg('已复制订单号：' + oid); });
  }
}

function setExportBusy(busy, label){
  ['popExportPlain', 'popExportPlain2', 'popExportSms', 'popExportSms2', 'popExportFast', 'popExportFast2'].forEach(function(id){
    var b = $(id); if(!b) return;
    b.disabled = busy;
    if(id.indexOf('Plain') >= 0){
      b.textContent = busy ? (label || '绑定虚拟号并导出…') : '一键导出（虚拟号）';
    }
  });
}

function downloadBlobResp(resp, fallbackName){
  var cd = resp.headers.get('content-disposition') || '';
  var fname = fallbackName || 'POP订单导出.xlsx';
  var m = cd.match(/filename\*=UTF-8''([^;]+)/i);
  if(m && m[1]){
    try { fname = decodeURIComponent(m[1]); } catch(e){}
  }
  var warn = resp.headers.get('x-pop-export-warning') || '';
  return resp.blob().then(function(blob){
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = fname;
    document.body.appendChild(a);
    a.click();
    setTimeout(function(){ URL.revokeObjectURL(a.href); a.remove(); }, 1500);
    var warnText = warn ? decodeURIComponent(warn) : '';
    msg('已导出 Excel：' + fname + (warnText ? '（提示：' + warnText + '）' : ''));
    if(warnText){
      showBanner('<span><b>导出校验提醒：</b>' + esc(warnText) + '</span>');
    }
  });
}

function exportExcel(decrypt){
  showBanner('');
  var cnt = STATE.lastData && STATE.lastData.totals ? STATE.lastData.totals.orders : 0;
  if(!cnt){
    msg('当前筛选没有可导出的订单', true);
    return;
  }
  if(decrypt && cnt > 80){
    if(!confirm('当前筛选共有 ' + cnt + ' 单，自动绑定虚拟号约需 ' + Math.ceil(cnt * 0.4 + 6) + ' 秒。建议先筛选「待出库」再导出。确定继续吗？')){
      return;
    }
  }
  setExportBusy(true, decrypt ? '绑定虚拟号并导出…' : '生成 Excel…');
  var url = '/api/pop/orders/export?' + params({decrypt: decrypt ? '1' : '0', phone_mode: 'virtual'});
  fetch(url).then(function(resp){
    var ct = resp.headers.get('content-type') || '';
    if(ct.indexOf('application/json') >= 0){
      return resp.json().then(function(j){ throw j; });
    }
    if(!resp.ok){
      throw {error: '导出失败（HTTP ' + resp.status + '）'};
    }
    return downloadBlobResp(resp, 'POP订单导出.xlsx').then(function(){
      if(decrypt) setTimeout(run, 400);
    });
  }).catch(function(err){
    var emsg = (err && err.error) ? err.error : String(err);
    msg('导出失败：' + emsg, true);
    if(decrypt){
      showBanner(
        '<span>' + esc(emsg) + '</span>'
        + '<span style="display:flex;gap:8px;align-items:center">'
        + '<a class="btn ghost mini" href="/login">去扫码登录 →</a>'
        + '<button type="button" class="btn sec mini" onclick="POP.exportExcel(false)">改用本地缓存导出</button>'
        + '</span>'
      );
    }
  }).finally(function(){
    setExportBusy(false);
  });
}

var SMS_TASK_ID = '';
function setModalStat(text, cls){
  var el = $('smsModalStat'); if(!el) return;
  if(!text){ el.style.display = 'none'; el.textContent = ''; return; }
  el.style.display = 'block';
  el.className = 'mstat' + (cls ? ' ' + cls : '');
  el.textContent = text;
}
function openSmsModal(){
  var cnt = STATE.lastData && STATE.lastData.totals ? STATE.lastData.totals.orders : 0;
  if(!cnt){
    msg('当前筛选没有可导出的订单', true);
    return;
  }
  $('smsModalScope').textContent = '当前导出范围：'
    + ($('popStart').value || '') + ' ' + ($('popStartTime').value || '')
    + ' ~ ' + ($('popEnd').value || '') + ' ' + ($('popEndTime').value || '')
    + ' · 状态：' + (STATE.statuses.length ? STATE.statuses.join('+') : '全部') + '（共 ' + cnt + ' 单）';
  try {
    var savedPwd = localStorage.getItem('pop_jd_export_pwd') || '';
    if(savedPwd && !$('smsPwdInput').value) $('smsPwdInput').value = savedPwd;
  } catch(e){}
  setModalStat('');
  $('popSmsModal').classList.add('open');
}
function closeSmsModal(){
  $('popSmsModal').classList.remove('open');
}
function startSmsExport(){
  var btn = $('btnSmsStart');
  btn.disabled = true;
  btn.textContent = '正在创建任务并发送短信…';
  setModalStat('正在登录京东订单导出中心创建任务并等待生成（约 10~30 秒）…');
  var reuse = $('smsReuseLatest') && $('smsReuseLatest').checked ? '1' : '0';
  fetch('/api/pop/orders/jd-export/start?' + params({reuse_latest: reuse}), {method: 'POST'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j || !j.ok){
        setModalStat((j && j.error) || '创建导出任务失败', 'err');
        return;
      }
      SMS_TASK_ID = j.taskId || '';
      $('smsTaskId').value = SMS_TASK_ID;
      setModalStat('短信密码已发送！' + (j.smsSendTip ? '（' + j.smsSendTip + '）' : '') + ' 请查看手机短信，在下方输入密码后点击「解密并导出 Excel」。', 'ok');
      $('smsPwdInput').focus();
    })
    .catch(function(e){ setModalStat('请求失败：' + e, 'err'); })
    .finally(function(){
      btn.disabled = false;
      btn.textContent = '① 创建任务并发送短信密码';
    });
}
function finishSmsExport(){
  var tid = ($('smsTaskId').value || SMS_TASK_ID || '').trim();
  var pwd = ($('smsPwdInput').value || '').trim();
  if(!tid){ setModalStat('请先点击上方「① 创建任务并发送短信密码」获取任务号', 'err'); return; }
  if(!pwd){ setModalStat('请输入手机短信收到的解压密码', 'err'); $('smsPwdInput').focus(); return; }
  try { localStorage.setItem('pop_jd_export_pwd', pwd); } catch(e){}
  var btn = $('btnSmsFinish');
  btn.disabled = true;
  btn.textContent = '正在下载解密并生成 Excel…';
  setModalStat('正在下载京东加密包并用密码解压，请稍候…');
  fetch('/api/pop/orders/jd-export/finish?' + params({task_id: tid, password: pwd}), {method: 'POST'})
    .then(function(resp){
      var ct = resp.headers.get('content-type') || '';
      if(ct.indexOf('application/json') >= 0){
        return resp.json().then(function(j){ throw j; });
      }
      if(!resp.ok) throw {error: '解密导出失败（HTTP ' + resp.status + '）'};
      return downloadBlobResp(resp, 'POP订单官方导出.xlsx').then(function(){
        closeSmsModal();
        setTimeout(run, 400);
      });
    })
    .catch(function(err){
      setModalStat((err && err.error) || String(err), 'err');
    })
    .finally(function(){
      btn.disabled = false;
      btn.textContent = '② 输入密码并导出 Excel';
    });
}

function poll(){
  fetch('/api/pop/orders/status').then(function(r){ return r.json(); }).then(function(j){
    var box = $('popLog');
    if((j.log || []).length){
      box.style.display = 'block';
      box.textContent = j.log.join('\n');
      box.scrollTop = box.scrollHeight;
    }
    if(j.running){
      msg('正在抓取订单…' + (j.message || ''));
      setTimeout(poll, 2500);
    } else {
      $('popRun').disabled = false;
      if(j.error) msg('抓取失败：' + j.error, true);
      else if(j.finishedAt) msg((j.message || '完成') + '，正在刷新数据…');
      setTimeout(run, 600);
    }
  }).catch(function(){ setTimeout(poll, 4000); });
}
function fetchNow(){
  var btn = $('popRun');
  btn.disabled = true;
  var p = new URLSearchParams({start: $('popStart').value, end: $('popEnd').value});
  if($('popAcc') && $('popAcc').value) p.set('account', $('popAcc').value);
  fetch('/api/pop/orders/run?' + p.toString(), {method:'POST'})
    .then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok){ btn.disabled = false; msg(j.error || '启动失败', true); return; }
      msg('已开始抓取 ' + (j.days || []).length + ' 天订单…');
      poll();
    }).catch(function(e){ btn.disabled = false; msg('启动失败：' + e, true); });
}
window.POP = {
  run: run, fetchNow: fetchNow, quick: quick, debounce: debounce,
  pickStatus: pickStatus, onStatusSelect: onStatusSelect,
  removeStatus: removeStatus, clearStatus: clearStatus, pickSku: pickSku,
  removeSku: removeSku, clearSku: clearSku, clearKw: clearKw,
  renderProducts: renderProducts,
  toggleProdView: toggleProdView, pickDay: pickDay, copyOid: copyOid,
  exportExcel: exportExcel, openSmsModal: openSmsModal, closeSmsModal: closeSmsModal,
  startSmsExport: startSmsExport, finishSmsExport: finishSmsExport
};
document.addEventListener('keydown', function(ev){
  if(ev.key === 'Enter' && ev.target && ev.target.id === 'popKw') run();
});
run();
})();
"""


@app.get("/pop", response_class=HTMLResponse)
def pop_orders_page(request: Request):
    """POP 店订单：以订单明细为主体，直观按状态/货物统计单量，支持一键导出发货 Excel。"""
    q = request.query_params
    accs = settings.order_accounts()
    acc = q.get("account") or (accs[0]["key"] if accs else "")
    if accs and acc not in [a["key"] for a in accs]:
        acc = accs[0]["key"]
    end = _today()
    start = end - dt.timedelta(days=1)
    if q.get("start") and q.get("end"):
        try:
            s0 = dt.date.fromisoformat(ds.norm_day(q.get("start")))
            e0 = dt.date.fromisoformat(ds.norm_day(q.get("end")))
            if s0 <= e0:
                start, end = s0, e0
        except ValueError:
            pass
    opts = "".join(f'<option value="{_e(a["key"])}"{" selected" if a["key"] == acc else ""}>'
                   f'{_e(a.get("label"))}</option>' for a in accs)
    acc_sel = (f'<label class="fld">店铺 <select id="popAcc" onchange="POP.run()">{opts}</select></label>'
               if len(accs) > 1 else "")
    init = {"start": start.isoformat(), "end": end.isoformat(),
            "today": _today().isoformat(), "account": acc}
    notice = ""
    if not accs:
        notice = ('<div class="popwarn">还没有配置 POP 订单店账号：到 '
                  '<a href="/login">/login</a> 在账号的「用途」里勾选 <b>POP订单店</b>'
                  '（可同时勾选京东联盟），登录后即可抓取订单。</div>')
    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>POP 店订单 · 京东广告运营</title>
<style>{DASH_CSS}</style><style>{report2.UI_CSS}</style><style>{POP_CSS}</style>
</head><body>
{report2.navtop("/pop")}
<header class="top"><div class="wrap pagehead">
  <div class="pop-head-row">
    <div>
      <div class="eyebrow">{report2.SPIKE_SVG}订单工作台</div>
      <h1>POP 店订单</h1>
      <div class="metaline">
        <span>按状态 &amp; 货物直观盘点单量，点选即筛订单明细（Ctrl/⌘ 多选）</span><span class="dot"></span>
        <span>支持按「待出库」版式一键导出发货 Excel</span>
      </div>
    </div>
    <div class="pop-head-actions">
      <button class="btn ghost" id="popRun" onclick="POP.fetchNow()"
              title="按当前起止日期重新抓取并覆盖本地缓存">抓取 / 刷新</button>
    </div>
  </div>
</div></header>

<div class="wrap">
{notice}
<div class="popwarn" id="popBanner" style="display:none"></div>
<div class="poplog" id="popLog"></div>

<!-- 顶部筛选栏 + 核心汇总 -->
<div class="pop-toolbar">
  <div class="popbar">
    {acc_sel}
    <label class="fld">起 <input type="date" id="popStart" value="{_e(start.isoformat())}" onchange="POP.run()">
      <input type="time" id="popStartTime" step="1" value="16:00:00" onchange="POP.run()" title="起时刻（默认 16:00:00）"></label>
    <label class="fld">止 <input type="date" id="popEnd" value="{_e(end.isoformat())}" onchange="POP.run()">
      <input type="time" id="popEndTime" step="1" value="16:00:00" onchange="POP.run()" title="止时刻（默认 16:00:00）"></label>
    <input type="text" id="popKw" placeholder="搜索商品 / 规格 / 订单号 / 状态 / 收件人…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="POP.debounce()">
    <label class="fld">状态 <select id="popStatus" onchange="POP.onStatusSelect(this.value)"><option value="">全部状态</option></select></label>
    <button class="btn mini" onclick="POP.run()">查询</button>
    <span class="qrow" style="margin:0">
      <button type="button" class="chip" onclick="POP.quick('win24')" title="昨天 16:00 ~ 今天 16:00">24h 截单</button>
      <button type="button" class="chip" onclick="POP.quick('today')">今天</button>
      <button type="button" class="chip" onclick="POP.quick('yesterday')">昨天</button>
      <button type="button" class="chip" onclick="POP.quick('d7')">近 7 天</button>
      <button type="button" class="chip" onclick="POP.quick('d30')">近 30 天</button>
      <button type="button" class="chip" onclick="POP.quick('month')">本月</button>
    </span>
  </div>
  <div class="pop-meta-strip">
    <div class="pop-kpi-inline" id="popKpiInline"></div>
    <div class="hint" id="popMsg" style="margin:0">读取本地订单缓存…</div>
  </div>
</div>

<!-- ① 每种订单（状态）有多少单 -->
<div class="pop-status-strip" id="popStatusStrip"></div>

<!-- ② 每种货物有多少单（点选即筛明细） -->
<div class="card" style="margin-bottom:14px">
  <div class="pop-prod-head">
    <h2 style="margin:0">货物单量分布 <span class="tagline" id="popProdCount">—</span>
      <span class="tagline">点选卡片可筛选下方订单明细 · 按住 Ctrl/⌘ 多选</span></h2>
    <span class="qrow" style="margin:0">
      <input id="prodSearch" placeholder="搜索商品 / 规格 / SKU…" title="多词筛选：「；」任一命中，「：」同时命中" oninput="POP.renderProducts()" style="min-width:220px">
      <button type="button" class="chip active" id="btnViewCards" onclick="POP.toggleProdView('cards')">卡片视图</button>
      <button type="button" class="chip" id="btnViewTable" onclick="POP.toggleProdView('table')">表格视图</button>
    </span>
  </div>
  <div class="pop-prod-grid" id="popProdGrid"></div>
  <div class="tblwrap popprod" id="popProdTblWrap" style="display:none">
    <table><thead><tr>
      <th class="n noSort">#</th><th class="l noSort">货物 / 规格</th>
      <th class="n noSort">订单数</th><th class="n noSort">件数</th>
      <th class="l noSort">各状态单量</th><th class="n noSort">分摊实付</th>
    </tr></thead><tbody id="popProdBody"></tbody><tfoot id="popProdFoot"></tfoot></table>
  </div>
</div>

<!-- ③ 主体：订单明细 -->
<div class="card pop-main-card">
  <div class="pop-main-head">
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
      <h2 style="margin:0">订单明细 <span class="tagline" id="popOrderCount">—</span></h2>
      <div class="pop-active-filters" id="popActiveFilters"></div>
    </div>
    <div class="pop-export-group">
      <button class="btn" style="padding:6px 12px;font-size:12.5px" id="popExportPlain2" onclick="POP.exportExcel(true)">一键导出（虚拟号）</button>
      <button class="btn sec" style="padding:6px 12px;font-size:12.5px" id="popExportSms2" onclick="POP.openSmsModal()">官方导出（短信密码）</button>
      <button class="btn ghost" style="padding:6px 12px;font-size:12.5px" id="popExportFast2" onclick="POP.exportExcel(false)">本地缓存导出</button>
    </div>
  </div>
  <div class="tblwrap long">
    <table class="poporder"><thead><tr>
      <th class="l noSort">下单时间</th><th class="l noSort">订单号</th><th class="l noSort">商品 / 规格</th>
      <th class="n noSort">件数</th><th class="n noSort">实付</th><th class="l noSort">状态</th>
      <th class="l noSort">收件人</th>
    </tr></thead><tbody id="popOrderBody"></tbody></table>
  </div>
</div>

<!-- ④ 辅助：每日单量（折叠，按需展开） -->
<div class="card" style="margin-top:14px">
  <details class="pop-details">
    <summary>
      <span>每日单量趋势 <span class="tagline">按下单自然日归集 · 点击某日可快速切到当天</span></span>
      <span class="mini" style="color:var(--muted)">展开 / 收起 ▾</span>
    </summary>
    <div class="tblwrap short">
      <table class="popday"><thead><tr>
        <th class="l noSort">日期</th><th class="n noSort">订单数</th><th class="n noSort">有效</th>
        <th class="n noSort">已取消</th><th class="n noSort">商品件数</th>
        <th class="n noSort">下单金额</th><th class="n noSort">客单价</th><th class="l noSort">数据</th>
      </tr></thead><tbody id="popDayBody"></tbody><tfoot id="popDayFoot"></tfoot></table>
    </div>
  </details>
</div>

<div class="note" style="margin-top:14px">
  <p><b>导出方式说明</b>：均按 <code>待出库11.28.xlsx</code> 版式导出（列序：线上订单号、收件人姓名、收件人手机、收件人地址、规格；订单号与手机号强制文本格式）：
     ① <b>一键导出（虚拟号）</b>：自动调用商家后台 <code>bindVirtualNumber</code> 绑定并获取可用 11 位虚拟号（姓名/地址自动附带 4 位分机号 <code>[xxxx]</code>），免短信密码、已缓存直接复用；
     ② <b>官方导出（短信密码）</b>：走京东「订单导出」中心创建加密任务并发送短信密码，输入手机收到的密码后自动下载解压并转换为待出库版式 Excel；
     ③ <b>本地缓存导出</b>：不开浏览器，秒级导出当前本地缓存。</p>
  <p><b>口径</b>：下单时间筛选 = 起日期 + 起时刻 至 止日期 + 止时刻（默认昨天 16:00:00 ~ 今天 16:00:00）；单量按订单号计，件数按 <code>skuTotalNum</code> 累加，金额取实付 <code>shouldPay</code>。</p>
</div>

<!-- 官方导出（短信密码）弹窗 -->
<div class="pop-modal-mask" id="popSmsModal" onclick="if(event.target===this)POP.closeSmsModal()">
  <div class="pop-modal">
    <h3>官方导出（短信密码解密）</h3>
    <p id="smsModalScope">当前导出范围：—</p>
    <p style="font-size:12px;color:var(--muted2)">
      流程：先点 ① 创建京东官方导出任务并向商家手机发送解压密码，收到短信后在下方输入密码再点 ② 即可自动下载、解密并导出为「待出库」版式 Excel。
    </p>
    <label style="display:flex;align-items:center;gap:6px;font-size:12.5px;color:var(--muted);margin-bottom:10px;cursor:pointer">
      <input type="checkbox" id="smsReuseLatest"> 复用京东导出中心最近一次已完成任务（跳过冷却间隔）
    </label>
    <div class="mrow">
      <button type="button" class="btn" id="btnSmsStart" style="width:100%" onclick="POP.startSmsExport()">① 创建任务并发送短信密码</button>
    </div>
    <div class="mstat" id="smsModalStat"></div>
    <input type="hidden" id="smsTaskId">
    <div class="mrow">
      <input type="text" id="smsPwdInput" placeholder="输入手机短信收到的解压密码…" onkeydown="if(event.key==='Enter')POP.finishSmsExport()">
    </div>
    <div class="mfoot">
      <button type="button" class="btn ghost" onclick="POP.closeSmsModal()">取消</button>
      <button type="button" class="btn" id="btnSmsFinish" onclick="POP.finishSmsExport()">② 输入密码并导出 Excel</button>
    </div>
  </div>
</div>

</div>
<script>window.POP_INIT = {json.dumps(init, ensure_ascii=False)};</script>
<script>{POP_JS}</script>
</body></html>""")


@app.get("/api/pop/orders")
def api_pop_orders(start: str = "", end: str = "", keyword: str = "",
                   status: str = "", sku: str = "", account: str = "",
                   start_time: str = "", end_time: str = ""):
    """POP 订单汇总（纯本地读缓存）：状态分布、货物单量、订单明细、每日单量。"""
    accs = settings.order_accounts()
    if not accs:
        return JSONResponse({"ok": False, "error": "未配置 POP 订单账号"},
                            headers={"Cache-Control": "no-store"})
    if not (start and end):
        e = _today()
        start, end = (e - dt.timedelta(days=1)).isoformat(), e.isoformat()
    try:
        span = ds.day_span(start, end)
    except ValueError:
        return JSONResponse({"ok": False, "error": "日期格式应为 YYYY-MM-DD"},
                            headers={"Cache-Control": "no-store"})
    if not span:
        return JSONResponse({"ok": False, "error": "开始日期不能晚于结束日期"},
                            headers={"Cache-Control": "no-store"})
    if len(span) > 200:
        return JSONResponse({"ok": False, "error": "区间最长 200 天，请缩小范围"},
                            headers={"Cache-Control": "no-store"})
    key = account if account in [a["key"] for a in accs] else None
    data = pop_orders.summary(span[0], span[-1], keyword=keyword, status=status,
                              key=key, start_time=start_time, end_time=end_time, sku=sku)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.get("/api/pop/orders/export")
def api_pop_orders_export(start: str = "", end: str = "", keyword: str = "",
                          status: str = "", sku: str = "", account: str = "",
                          start_time: str = "", end_time: str = "",
                          decrypt: int = 1, phone_mode: str = "virtual"):
    """按待出库模板导出当前筛选的 POP 订单为 Excel（.xlsx）。
    decrypt=1 且 phone_mode=virtual 时自动绑定并获取可用 11 位虚拟号 + 4 位分机号。
    """
    from urllib.parse import quote

    accs = settings.order_accounts()
    if not accs:
        return JSONResponse({"ok": False, "error": "未配置 POP 订单账号"}, status_code=400)
    if not (start and end):
        e = _today()
        start, end = (e - dt.timedelta(days=1)).isoformat(), e.isoformat()
    try:
        span = ds.day_span(start, end)
    except ValueError:
        return JSONResponse({"ok": False, "error": "日期格式应为 YYYY-MM-DD"}, status_code=400)
    if not span:
        return JSONResponse({"ok": False, "error": "开始日期不能晚于结束日期"}, status_code=400)
    if len(span) > 200:
        return JSONResponse({"ok": False, "error": "区间最长 200 天，请缩小范围"}, status_code=400)

    key = account if account in [a["key"] for a in accs] else None
    data = pop_orders.summary(span[0], span[-1], keyword=keyword, status=status,
                              key=key, start_time=start_time, end_time=end_time, sku=sku)
    rows = data.get("rows") or []
    if not rows:
        return JSONResponse({"ok": False, "error": "当前筛选条件下没有可导出的订单"}, status_code=400)

    acc_obj = pop_orders.account(key)
    cons_map = pop_orders.load_consignees(acc_obj["key"]) if acc_obj else {}
    warning = ""
    if decrypt and acc_obj:
        order_ids = [str(o.get("orderId") or "") for o in rows if o.get("orderId")]
        try:
            res = pop_orders.fetch_consignees(
                acc_obj, order_ids,
                bind_virtual=(phone_mode != "masked"),
                log=_log_progress,
            )
            cons_map = res.get("consignees") or cons_map
            warning = res.get("warning") or ""
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    xlsx = pop_orders.build_export_xlsx(rows, consignee_map=cons_map)
    prefix = status.strip().replace(",", "+") if status.strip() else "POP订单"
    e_md = span[-1][5:].replace("-", ".")
    filename = f"{prefix}{e_md}.xlsx"
    headers = {
        "Content-Disposition": f"attachment; filename=\"pop_orders.xlsx\"; filename*=UTF-8''{quote(filename)}",
        "Cache-Control": "no-store",
    }
    if warning:
        headers["X-Pop-Export-Warning"] = quote(warning)
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


@app.post("/api/pop/orders/jd-export/start")
def api_pop_orders_jd_export_start(start: str = "", end: str = "",
                                   start_time: str = "16:00:00", end_time: str = "16:00:00",
                                   status: str = "", account: str = "",
                                   reuse_latest: int = 0):
    """官方导出第 1 步：在京东订单导出中心创建加密导出任务并触发发送短信密码。"""
    accs = settings.order_accounts()
    if not accs:
        return JSONResponse({"ok": False, "error": "未配置 POP 订单账号"}, status_code=400)
    if not (start and end):
        e = _today()
        start, end = (e - dt.timedelta(days=1)).isoformat(), e.isoformat()
    try:
        span = ds.day_span(start, end)
    except ValueError:
        return JSONResponse({"ok": False, "error": "日期格式应为 YYYY-MM-DD"}, status_code=400)
    key = account if account in [a["key"] for a in accs] else None
    acc_obj = pop_orders.account(key)
    if not acc_obj:
        return JSONResponse({"ok": False, "error": "未找到 POP 订单账号"}, status_code=400)
    st = pop_orders._norm_time(start_time, "00:00:00")
    et = pop_orders._norm_time(end_time, "23:59:59")
    try:
        res = pop_orders.create_jd_export_and_send_sms(
            acc_obj,
            start_dt=f"{span[0]} {st}",
            end_dt=f"{span[-1]} {et}",
            status_name=status if "," not in status else "",  # 多选状态时京东侧导出全部，下载后再按多选过滤
            reuse_latest=bool(reuse_latest),
            log=_log_progress,
        )
        return JSONResponse(res, headers={"Cache-Control": "no-store"})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/pop/orders/jd-export/finish")
def api_pop_orders_jd_export_finish(task_id: str = "", password: str = "",
                                    start: str = "", end: str = "",
                                    keyword: str = "", status: str = "",
                                    sku: str = "", account: str = "",
                                    start_time: str = "", end_time: str = ""):
    """官方导出第 2 步：用用户输入的短信密码下载解压京东加密包，并按待出库版式返回 Excel。"""
    from urllib.parse import quote

    accs = settings.order_accounts()
    if not accs:
        return JSONResponse({"ok": False, "error": "未配置 POP 订单账号"}, status_code=400)
    if not (start and end):
        e = _today()
        start, end = (e - dt.timedelta(days=1)).isoformat(), e.isoformat()
    try:
        span = ds.day_span(start, end)
    except ValueError:
        return JSONResponse({"ok": False, "error": "日期格式应为 YYYY-MM-DD"}, status_code=400)
    key = account if account in [a["key"] for a in accs] else None
    acc_obj = pop_orders.account(key)
    if not acc_obj:
        return JSONResponse({"ok": False, "error": "未找到 POP 订单账号"}, status_code=400)
    try:
        res = pop_orders.download_and_decrypt_jd_export(acc_obj, task_id, password, log=_log_progress)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    cons_map = res.get("consignees") or {}
    data = pop_orders.summary(span[0], span[-1], keyword=keyword, status=status,
                              key=key, start_time=start_time, end_time=end_time, sku=sku)
    rows = data.get("rows") or []
    if not rows:
        return JSONResponse({"ok": False, "error": "当前筛选条件下没有可导出的订单"}, status_code=400)

    xlsx = pop_orders.build_export_xlsx(rows, consignee_map=cons_map)
    prefix = status.strip().replace(",", "+") if status.strip() else "POP订单"
    e_md = span[-1][5:].replace("-", ".")
    filename = f"{prefix}{e_md}.xlsx"
    headers = {
        "Content-Disposition": f"attachment; filename=\"pop_orders.xlsx\"; filename*=UTF-8''{quote(filename)}",
        "Cache-Control": "no-store",
    }
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


@app.post("/api/pop/orders/run")
def api_pop_orders_run(start: str = "", end: str = "", account: str = ""):
    """后台抓取订单（会打开商家后台页面，h5st 签名由页面自己生成）。"""
    accs = settings.order_accounts()
    if not accs:
        return {"ok": False, "error": "未配置 POP 订单账号"}
    if not (start and end):
        e = _today()
        start, end = (e - dt.timedelta(days=1)).isoformat(), e.isoformat()
    try:
        span = ds.day_span(start, end)
    except ValueError:
        return {"ok": False, "error": "日期格式应为 YYYY-MM-DD"}
    if not span:
        return {"ok": False, "error": "开始日期不能晚于结束日期"}
    if len(span) > 92:
        return {"ok": False, "error": "一次最多抓 92 天，请缩小范围"}
    key = account if account in [a["key"] for a in accs] else None
    return pop_orders.start(span, key=key, log=_log_progress)


@app.get("/api/pop/orders/status")
def api_pop_orders_status():
    return JSONResponse({"ok": True, **pop_orders.status()},
                        headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- 竞品与关键词分析
_COMPETE_JOBS: dict[str, dict] = {}
_COMPETE_LOCK = threading.Lock()


def _compete_state(sku: str) -> dict:
    with _COMPETE_LOCK:
        return dict(_COMPETE_JOBS.get(str(sku)) or {})


def _sku_arg(sku: str) -> str:
    sku = str(sku or "").strip()
    return sku if re.fullmatch(r"\d{5,20}", sku) else ""


@app.get("/api/compete")
def api_compete(sku: str, account: str | None = None):
    """读某个 SKU 的竞品/关键词分析缓存（12 小时内返回 fresh=True）。"""
    sku = _sku_arg(sku)
    if not sku:
        return JSONResponse({"ok": False, "error": "SKU 不合法"},
                            headers={"Cache-Control": "no-store"})
    acc = compete._account_for(account) if account else None
    fresh = compete.load_cache(sku, acc)
    if fresh:
        return JSONResponse({"ok": True, "data": fresh, "fresh": True},
                            headers={"Cache-Control": "no-store"})
    old = compete.load_cache(sku, acc, max_age=None)
    if old:
        return JSONResponse({"ok": True, "data": old, "fresh": False},
                            headers={"Cache-Control": "no-store"})
    return JSONResponse({"ok": False, "empty": True},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/compete/run")
def api_compete_run(sku: str, account: str | None = None,
                    keyword: str | None = None, name: str | None = None,
                    price: float | None = None):
    """后台抓一次：前台同款 + 行业词 + 京东推词 + 本店搜索词。"""
    sku = str(sku or "").strip()
    if not re.fullmatch(r"\d{5,20}", sku):
        return {"ok": False, "error": "SKU 不合法"}
    key = f"{sku}:{compete._account_for(account)}"
    if _compete_state(key).get("running"):
        return {"ok": True, "running": True}
    with _COMPETE_LOCK:
        _COMPETE_JOBS[key] = {"running": True, "progress": "排队中…", "error": None,
                              "startedAt": settings.now_iso(), "finishedAt": None}

    def _log(text: str) -> None:
        with _COMPETE_LOCK:
            job = _COMPETE_JOBS.get(key)
            if job is not None:
                job["progress"] = str(text)[:140]

    def _work() -> None:
        try:
            compete.collect(sku, account=account, keyword=keyword,
                            name=name, price=price, log=_log)
            with _COMPETE_LOCK:
                job = _COMPETE_JOBS.get(key) or {}
                job.update({"running": False, "progress": "完成", "error": None,
                            "finishedAt": settings.now_iso()})
        except Exception as exc:  # noqa: BLE001
            with _COMPETE_LOCK:
                job = _COMPETE_JOBS.get(key) or {}
                job.update({"running": False, "error": f"{type(exc).__name__}: {exc}"[:300],
                            "finishedAt": settings.now_iso()})

    threading.Thread(target=_work, daemon=True, name=f"compete-{sku}").start()
    return {"ok": True, "running": True}


@app.get("/api/compete/status")
def api_compete_status(sku: str, account: str | None = None):
    sku = _sku_arg(sku)
    if not sku:
        return {"ok": False, "error": "SKU 不合法"}
    st = _compete_state(f"{sku}:{compete._account_for(account)}")
    if not st:
        return {"ok": True, "running": False}
    return {"ok": True, **{k: st.get(k) for k in
                           ("running", "progress", "error", "startedAt", "finishedAt")}}


@app.post("/api/compete/ai")
def api_compete_ai(sku: str, account: str | None = None):
    """用现有 LLM 配置对某个 SKU 的竞品/关键词数据做解读（SSE 走 /api/ai/stream）。"""
    if not settings.AI_ENABLED:
        return {"ok": False, "error": "AI 解读已禁用（JD_AI_ENABLED=0）"}
    sku = _sku_arg(sku)
    if not sku:
        return {"ok": False, "error": "SKU 不合法"}
    data = compete.load_cache(sku, compete._account_for(account), max_age=None)
    if not data:
        return {"ok": False, "error": "先抓取分析数据，再让 AI 解读"}
    job = aijobs.JOBS.new("compete", {"sku": str(sku)})

    def _work() -> None:
        try:
            job.emit("phase", "读取竞品与关键词数据…")
            compete.ai_run(data, on_event=lambda kind, text="": job.emit(kind, text))
            job.finish(result={"sku": str(sku)})
        except Exception as exc:  # noqa: BLE001
            job.finish(error=f"{type(exc).__name__}: {exc}")

    threading.Thread(target=_work, daemon=True, name=f"compete-ai-{sku}").start()
    return {"ok": True, "jobId": job.id}


# ================================================================ 竞品销量分析台（营销中心收品池）
@app.get("/compete-sales", response_class=HTMLResponse)
def compete_sales_page(request: Request):
    return HTMLResponse(
        mc_compete_ui.render_page(dict(request.query_params), DASH_CSS),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/mc-compete/overview")
def api_mc_compete_overview(account: str = "", day: str = "", area_id: int = 0):
    data = mc_compete.load_pool_view(
        account=account or None,
        day=day or None,
        area_id=area_id or None,
    )
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.get("/api/mc-compete/match")
def api_mc_compete_match(own_sku: str = "", account: str = "", day: str = "",
                         area_id: int = 0, keywords: str | None = None,
                         scope: str = "smart", include_own_other: int = 0,
                         same_spec: int = 0, only_sales: int = 0, only_opp: int = 0):
    if not own_sku.strip():
        return JSONResponse({"ok": False, "error": "缺少 own_sku"}, status_code=400)
    kw_list = None
    if keywords is not None:
        kw_list = [x.strip() for x in re.split(r"[,，；;]+", keywords) if x.strip()]
    data = mc_compete.match_competitors(
        own_sku.strip(),
        account=account or None,
        day=day or None,
        area_id=area_id or None,
        keywords=kw_list,
        scope=scope or "smart",
        include_own_other=bool(include_own_other),
        same_spec=bool(same_spec),
        only_sales=bool(only_sales),
        only_opp=bool(only_opp),
    )
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.post("/api/mc-compete/custom")
async def api_mc_compete_custom(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    try:
        res = mc_compete.update_custom_match(
            str(body.get("own_sku") or ""),
            action=str(body.get("action") or ""),
            comp_sku=str(body.get("comp_sku") or ""),
            keywords=body.get("keywords") if isinstance(body.get("keywords"), list) else None,
        )
        return JSONResponse({"ok": True, "custom": res})
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/mc-compete/run")
async def api_mc_compete_run(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    accs = body.get("accounts") if isinstance(body.get("accounts"), list) else None
    if not accs and body.get("account"):
        accs = [str(body["account"])]
    act_id = int(body["activityId"]) if str(body.get("activityId") or "").isdigit() else None
    area_id = int(body["areaId"]) if str(body.get("areaId") or "").isdigit() else None
    return mc_compete.run_background(
        accounts=accs,
        activity_id=act_id,
        area_id=area_id,
        start_time=body.get("startTime") or None,
        duration=body.get("duration") or None,
    )


@app.get("/api/mc-compete/status")
def api_mc_compete_status():
    return JSONResponse(mc_compete.runtime_status(), headers={"Cache-Control": "no-store"})


@app.post("/api/mc-compete/cancel")
def api_mc_compete_cancel():
    return mc_compete.cancel()


@app.get("/api/mc-compete/config")
def api_mc_compete_config_get():
    cfg = mc_compete.get_config()
    accs = [{"key": a["key"], "label": a.get("label") or a["key"]}
            for a in settings.ad_accounts() if a["key"] != "b"]
    return JSONResponse({"ok": True, "config": cfg, "accounts": accs},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/mc-compete/config")
async def api_mc_compete_config_set(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    try:
        saved = mc_compete.save_config(body if isinstance(body, dict) else {})
        return JSONResponse({"ok": True, "config": saved})
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.get("/api/mc-compete/export")
def api_mc_compete_export(mode: str = "pool", account: str = "", day: str = "",
                          area_id: int = 0, own_sku: str = "", keywords: str | None = None,
                          scope: str = "smart", include_own_other: int = 0,
                          same_spec: int = 0, only_sales: int = 0, only_opp: int = 0):
    from urllib.parse import quote as _quote
    if mode == "match" and own_sku.strip():
        kw_list = None
        if keywords is not None:
            kw_list = [x.strip() for x in re.split(r"[,，；;]+", keywords) if x.strip()]
        res = mc_compete.match_competitors(
            own_sku.strip(),
            account=account or None,
            day=day or None,
            area_id=area_id or None,
            keywords=kw_list,
            scope=scope or "smart",
            include_own_other=bool(include_own_other),
            same_spec=bool(same_spec),
            only_sales=bool(only_sales),
            only_opp=bool(only_opp),
        )
        if not res.get("ok"):
            return JSONResponse(res, status_code=400)
        rows = res.get("items") or []
        label = (res.get("own") or {}).get("shortName") or own_sku.strip()
        fn = f"竞品对标_{label}_{res['poolMeta'].get('day') or 'latest'}.xlsx"
        xlsx = mc_compete.export_xlsx(rows, title=f"竞品对标_{own_sku}", mode="match")
    else:
        view = mc_compete.load_pool_view(account=account or None, day=day or None, area_id=area_id or None)
        rows = view.get("items") or []
        fn = f"收品池全量销量_{view.get('accountLabel') or 'pool'}_{view.get('day') or 'latest'}.xlsx"
        xlsx = mc_compete.export_xlsx(rows, title="收品池全量销量", mode="pool")
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{_quote(fn)}"},
    )


@app.post("/api/price/backfill")
def api_price_backfill(account: str = "", start: str = "", end: str = ""):
    """只补抓商智商品明细（sz_product），给「补齐缺失天数」用。

    走与夜间抓取同一个后台任务 + 同一把浏览器锁；已经在抓时会直接返回占用提示。
    """
    if not (start and end):
        return {"ok": False, "error": "缺少 start / end"}
    try:
        ds.day_span(start, end)
    except ValueError:
        return {"ok": False, "error": "日期格式应为 YYYY-MM-DD"}
    acc = settings.get_account(account)
    try:
        return scrape_day.run_background([acc], start, end, kinds=["sz_product"],
                                         name="price-backfill")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


# ================================================================ API
@app.get("/api/status")
def api_status():
    cached = settings._costs_cache_read() or {}
    return {"ok": True,
            "server": settings.now_iso(),
            "tz": settings.TZ,
            "costs": {"apiConfigured": bool(settings.COSTS_URL),
                      "intendedSource": ("供货方接口" if settings.COSTS_URL else
                                         ("config/costs.json" if settings.COSTS_FILE.exists()
                                          else "全店 Excel 口径")),
                      "lastRunSource": (settings.COSTS_SOURCE or {}).get("kind") or "",
                      "skus": len(cached.get("skus") or {}),
                      "updatedAt": cached.get("updatedAt") or "",
                      "ageSec": (None if not cached.get("_fetched_at")
                                 else round(settings.time_ago(cached.get("_fetched_at"))))},
            "schedule": {"hour": settings.SCHEDULE_HOUR, "minute": settings.SCHEDULE_MINUTE,
                         "jitterMin": settings.SCHEDULE_JITTER_MIN,
                         "todayAt": _schedule_target()[0].strftime("%Y-%m-%d %H:%M"),
                         "todayOffset": _schedule_target()[1],
                         "refreshDays": settings.REFRESH_DAYS},
            "accounts": [{"key": a["key"], "label": a.get("label")} for a in settings.ad_accounts()],
            "scrape": scrape_day.runtime_status(),
            "login": _login.snapshot(),
            "state": ds.read_state()}


@app.get("/api/coverage")
def api_coverage(accounts: list[str] | None = Query(None)):
    return {"ok": True, "coverage": ds.coverage(account_list(accounts))}


@app.get("/api/analysis")
def api_analysis(start: str | None = None, end: str | None = None,
                 days: int | None = None, accounts: list[str] | None = Query(None),
                 save: int = 0):
    s, e = ui_range(start, end, days)
    try:
        data = analyze2.build(start=s, end=e, accounts=account_list(accounts))
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    if save:
        out = Path(settings.DATA_DIR) / "analysis" / f"{s}_{e}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return {"ok": True, "range": {"start": s, "end": e}, "data": data}


# ---------------------------------------------------------------- 行业大盘接口
@app.get("/api/industry/status")
def api_industry_status():
    """后台补齐进度（报表页据此自动刷新）。"""
    return {"ok": True, **industry.status()}


@app.post("/api/industry/run")
def api_industry_run(start: str | None = None, end: str | None = None,
                     days: int | None = None, accounts: list[str] | None = Query(None),
                     force: int = 0):
    """手动起一次补齐；force=1 才强制重抓（平时一律先命中本地缓存）。"""
    s, e = ui_range(start, end, days)
    keys = [a["key"] for a in account_list(accounts)]
    res = industry.ensure(keys, s, e, force=bool(force), auto=True)
    return {"ok": True, "range": {"start": s, "end": e}, "accounts": keys, **res}


@app.post("/api/industry/refresh")
def api_industry_refresh(start: str, end: str, accounts: str = ""):
    """报表页表单：显式重抓行业大盘后跳回报表（避免刷新页面时反复 force）。"""
    keys = [a["key"] for a in account_list(accounts)]
    industry.ensure(keys, start, end, force=True, auto=True)
    return RedirectResponse(
        f"/report?start={start}&end={end}&accounts={','.join(keys)}", status_code=303)


@app.get("/api/run/status")
def api_run_status():
    return scrape_day.runtime_status()


@app.post("/api/run")
def api_run(start: str | None = None, end: str | None = None,
            days: int | None = None, force: int = 0,
            accounts: list[str] | None = Query(None)):
    s, e = resolve_range(start, end, days)
    accs = account_list(accounts)
    res = scrape_day.run_background(accs, s, e, force=bool(force),
                                     log=_log_progress, name="scrape")
    if not res.get("ok"):
        return res
    return {"ok": True, "start": s, "end": e, "accounts": [a["key"] for a in accs],
            "force": bool(force)}


@app.post("/api/run/cancel")
def api_run_cancel(force: int = 0):
    """有任务 → 请求取消；锁被卡死（无存活持有者）→ 直接解锁。"""
    return {"ok": True, **scrape_day.cancel_running(force=bool(force))}


# ---------------------------------------------------------------- AI 解读
@app.get("/api/ai/status")
def api_ai_status():
    st = _ai.snapshot()
    cur = analyze_ai.load_latest()
    job = aijobs.JOBS.get(st.get("jobId")) if st.get("jobId") else None
    return {"ok": True, "enabled": settings.AI_ENABLED, **st,
            "job": job.to_dict() if job else None,
            "cached": (None if not cur else {
                "range": cur.get("range"), "accounts": cur.get("accounts"),
                "generatedAt": cur.get("generatedAt"), "model": cur.get("model")})}


@app.get("/api/daily-review")
def api_daily_review(start: str | None = None, end: str | None = None,
                     accounts: str | None = None):
    """每日调计划清单（规则层，纯本地）。不传区间则贴本地最近 AI_RANGE_DAYS 天。"""
    accs = account_list([accounts] if accounts else None)
    if not (start and end):
        rng = analyze_ai.local_range(accs)
        if not rng:
            return {"ok": False, "error": "本地还没有已抓取的数据"}
        start, end = rng
    data = analyze2.build(start=start, end=end, accounts=accs)
    review = plan_review.build(data)
    tips = analyze_ai.tips_for_range(analyze_ai.load_tips(), start, end)
    return {"ok": True, "review": review,
            "ai": {"running": _daily_ai_state.get("running"),
                   "error": _daily_ai_state.get("error"),
                   "advice": (tips or {}).get("advice"),
                   "validation": (tips or {}).get("validation"),
                   "generatedAt": (tips or {}).get("generatedAt")},
            "params": {"start": start, "end": end, "accounts": [a["key"] for a in accs]}}


_daily_ai_lock = threading.Lock()
_daily_ai_state = {"running": False, "startedAt": None, "finishedAt": None,
                   "error": None, "range": None}


def _daily_ai_worker(start: str, end: str, keys: list[str]) -> None:
    try:
        accs = [a for a in settings.ad_accounts() if a["key"] in keys]
        data = analyze2.build(start=start, end=end, accounts=accs)
        review = plan_review.build(data)
        plan_review.save(review)
        out = analyze_ai.run_daily(review, data)
        analyze_ai.save_tips(out)
        v = out.get("validation") or {}
        with _daily_ai_lock:
            _daily_ai_state.update({"running": False, "finishedAt": settings.now_iso(),
                                    "error": None})
        _log_progress(f"今日 AI 调计划完成：{v.get('n_plan_changes', 0)} 条动作，"
                      f"校验{'通过' if v.get('ok') else '有问题'}")
    except Exception as exc:  # noqa: BLE001
        with _daily_ai_lock:
            _daily_ai_state.update({"running": False, "finishedAt": settings.now_iso(),
                                    "error": f"{type(exc).__name__}: {exc}"})
        _log_progress(f"今日 AI 调计划失败：{type(exc).__name__}: {exc}")


@app.get("/api/daily-review/ai/status")
def api_daily_review_ai_status():
    with _daily_ai_lock:
        st = dict(_daily_ai_state)
    return {"ok": True, **st}


@app.post("/api/daily-review/ai")
def api_daily_review_ai(start: str | None = None, end: str | None = None,
                        accounts: str | None = None):
    """手动生成／更新「今日 AI 调计划」（后台线程，约 1~2 分钟）。"""
    if not settings.AI_ENABLED:
        return {"ok": False, "error": "AI 已禁用（JD_AI_ENABLED=0）"}
    accs = account_list([accounts] if accounts else None)
    if not (start and end):
        rng = analyze_ai.local_range(accs)
        if not rng:
            return {"ok": False, "error": "本地还没有已抓取的数据"}
        start, end = rng
    keys = [a["key"] for a in accs]
    with _daily_ai_lock:
        if _daily_ai_state.get("running"):
            return {"ok": False, "error": "已有 AI 调计划任务在运行"}
        _daily_ai_state.update({"running": True, "startedAt": settings.now_iso(),
                                "finishedAt": None, "error": None, "range": [start, end]})
    threading.Thread(target=_daily_ai_worker, args=(start, end, keys),
                     name="daily-review-ai", daemon=True).start()
    return {"ok": True, "range": [start, end]}


@app.post("/api/ai/run")
def api_ai_run(start: str | None = None, end: str | None = None,
               accounts: str | None = None):
    """生成 AI 解读（后台线程）。区间缺省时**贴着本地已抓取的数据**。"""
    if not settings.AI_ENABLED:
        return {"ok": False, "error": "AI 解读已禁用（JD_AI_ENABLED=0）"}
    accs = account_list([accounts] if accounts else None)
    if start and end:
        s, e = start, end
    else:
        rng = analyze_ai.local_range(accs)
        if not rng:
            return {"ok": False, "error": "本地还没有已抓取的数据，请先抓取"}
        s, e = rng
    return _ai.run_background(s, e, accs)


# ---------------------------------------------------------------- AI 对话（分析台）
# 会话缓存：把「本地已抓取数据摘要 + 方法论」按 (区间, 账号) 备好，同一区间内多次追问不再重算。
# 摘要构建纯本地、很快；这里缓存只是为了省掉重复读盘与 JSON 序列化，不是硬需求。
_CHAT_CACHE: dict = {}
_CHAT_LOCK = threading.Lock()


def _chat_context(start: str, end: str, accs):
    """准备（并缓存）一次对话所需的上下文：digest + methodology。"""
    ck = (start, end, ",".join(a["key"] for a in accs))
    with _CHAT_LOCK:
        hit = _CHAT_CACHE.get(ck)
    if hit:
        return hit
    data = analyze2.build(start=start, end=end, accounts=accs)
    digest, methodology = analyze_ai.prepare_chat_context(data, None)
    with _CHAT_LOCK:
        _CHAT_CACHE.clear()          # 只保留最近一次区间，避免无限增长
        _CHAT_CACHE[ck] = (digest, methodology)
    return digest, methodology


@app.post("/api/ai/chat")
async def api_ai_chat(request: Request):
    """对话框追问：**立即返回 jobId**，生成在后台线程里跑。

    这样用户切走页面/刷新/断网都不会中断生成；回来后用 jobId 挂
    `GET /api/ai/stream?job=...` 即可续看（含思考过程）。

    请求体 JSON：{start, end, accounts, question, history:[{role,content}]}
    """
    if not settings.AI_ENABLED:
        return JSONResponse({"ok": False, "error": "AI 解读已禁用（JD_AI_ENABLED=0）"},
                            status_code=400)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    question = (body.get("question") or "").strip()
    if not question:
        return JSONResponse({"ok": False, "error": "问题为空"}, status_code=400)
    accs = account_list([body.get("accounts")] if body.get("accounts") else None)
    start, end = body.get("start"), body.get("end")
    if not (start and end):
        rng = analyze_ai.local_range(accs)
        if not rng:
            return JSONResponse({"ok": False, "error": "本地还没有已抓取的数据，请先抓取"},
                                status_code=400)
        start, end = rng
    history = body.get("history") or []
    keys = [a["key"] for a in accs]

    job = aijobs.JOBS.new("chat", {"start": start, "end": end, "accounts": keys,
                                   "question": question[:120]})

    def _work():
        try:
            job.emit("phase", f"正在读取本地已抓取数据（{start} ~ {end}）…")
            digest, methodology = _chat_context(start, end, accs)
            job.emit("phase", "上下文就绪，正在思考…")
            last_exc = None
            for attempt in range(2):          # 中途断流重试一次；重试前发 reset，前端清空重画
                try:
                    if attempt:
                        job.emit("reset", "")
                        job.emit("phase", "重试中…")
                    for kind, text in analyze_ai.chat_stream_events_ctx(digest, methodology,
                                                                       history, question):
                        job.emit(kind, text)
                    last_exc = None
                    break
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
            if last_exc is not None:
                raise last_exc
            job.finish(result={"answer": job.content})
        except Exception as exc:  # noqa: BLE001
            job.finish(error=f"{type(exc).__name__}: {exc}")
            _log_progress(f"AI 对话失败：{type(exc).__name__}: {exc}")

    threading.Thread(target=_work, name=f"ai-chat-{job.id}", daemon=True).start()
    return {"ok": True, "jobId": job.id, "start": start, "end": end, "accounts": keys}


@app.post("/api/ai/agent")
async def api_ai_agent(request: Request):
    """**自主执行**：把任务交给内部 Agent（可调内部接口 / 抓数据 / 写并运行脚本）。

    与 /api/ai/chat 一样**立即返回 jobId**，事件走 `GET /api/ai/stream?job=`；
    新增事件类型：`plan`（本轮打算做什么）、`tool`（调用的工具）、`obs`（工具返回摘要）。
    请求体 JSON：{start, end, accounts, task}
    """
    if not settings.AI_ENABLED:
        return JSONResponse({"ok": False, "error": "AI 解读已禁用（JD_AI_ENABLED=0）"},
                            status_code=400)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    task = (body.get("task") or body.get("question") or "").strip()
    if not task:
        return JSONResponse({"ok": False, "error": "任务为空"}, status_code=400)
    accs = account_list([body.get("accounts")] if body.get("accounts") else None)
    start, end = body.get("start"), body.get("end")
    keys = [a["key"] for a in accs]
    job = aijobs.JOBS.new("agent", {"start": start, "end": end, "accounts": keys,
                                    "task": task[:160]})

    def _work():
        try:
            from . import agent as agent_mod
            agent_mod.run(job, task, accounts=accs, start=start, end=end)
            if job.status == "running":
                job.finish(result={"answer": job.content})
        except Exception as exc:  # noqa: BLE001
            job.finish(error=f"{type(exc).__name__}: {exc}")
            _log_progress(f"Agent 执行失败：{type(exc).__name__}: {exc}")

    threading.Thread(target=_work, name=f"ai-agent-{job.id}", daemon=True).start()
    return {"ok": True, "jobId": job.id, "start": start, "end": end, "accounts": keys}


@app.get("/api/ai/stream")
def api_ai_stream(request: Request, job: str, after: int = 0):
    """把某个 AI 任务的「思考过程 + 正式回答」以 SSE 推给浏览器。

    - 与生成解耦：只读 job，断开不影响生成；
    - 支持续传：`?after=<已收到的序号>`，或浏览器 SSE 自动带的 `Last-Event-ID`；
    - 事件类型：phase / plan / tool / obs / reasoning / content / reset / error / done / state。
    """
    j = aijobs.JOBS.get(job)
    if not j:
        return JSONResponse({"ok": False, "error": "任务不存在或已过期（服务可能重启过）"},
                            status_code=404)
    cursor = max(int(after or 0), 0)
    lei = request.headers.get("last-event-id")
    if lei:
        try:
            cursor = max(cursor, int(lei))
        except ValueError:
            pass

    def _gen():
        nonlocal cursor
        while True:
            evs = j.wait(cursor, timeout=15.0)
            if not evs:
                if j.status == "running":
                    yield ": ping\n\n"       # 心跳，防中间层掐连接
                    continue
                break
            for seq, kind, text in evs:
                cursor = seq
                data = json.dumps({"t": text, "seq": seq}, ensure_ascii=False)
                yield f"id: {seq}\nevent: {kind}\ndata: {data}\n\n"
        yield ("event: state\ndata: "
               + json.dumps(j.to_dict(), ensure_ascii=False) + "\n\n")

    return StreamingResponse(_gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "Connection": "keep-alive",
                                      "X-Accel-Buffering": "no"})


@app.get("/api/ai/jobs")
def api_ai_jobs():
    """最近 AI 任务快照（含运行中的），供页面在刷新后找回未完成的生成。"""
    return {"ok": True, "jobs": aijobs.JOBS.snapshot()}


# ---------------------------------------------------------------- 任务中心
@app.post("/api/tasks/clear")
def api_tasks_clear():
    return {"ok": True, "removed": scrape_day.clear_history()}


@app.get("/api/tasks")
def api_tasks(limit: int = 50):
    return {"ok": True, **scrape_day.task_list(limit)}


@app.get("/api/tasks/{task_id}")
def api_task_detail(task_id: str):
    rec = scrape_day.get_task(task_id)
    if rec is None:
        return JSONResponse({"ok": False, "error": "任务不存在"}, status_code=404)
    return {"ok": True, "task": rec}


@app.post("/api/tasks/{task_id}/cancel")
def api_task_cancel(task_id: str):
    return scrape_day.cancel_task(task_id)


@app.post("/api/tasks/{task_id}/rerun")
def api_task_rerun(task_id: str, force: int | None = None):
    return scrape_day.rerun_task(task_id, force=None if force is None else bool(force))


def _log_progress(msg: str) -> None:
    scrape_day.append_log(msg)


@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    return "ok"


@app.get("/api/locks")
def api_locks():
    """查看按账号 Profile 锁与全局浏览器并发槽位占用情况。"""
    return {
        "ok": True,
        "profile": profile_lock.lock_info(),
        "scrape": scrape_day.lock_info(),
    }


def _account_purpose_order(acc: dict) -> list[str]:
    """按「登录通道优先、其余用途随后」排好要检查/保活的页面用途。

    同一账号多用途时登录态在同一个 Profile 里共享，只需额外访问对应页面即可。
    """
    lt = settings.account_login_type(acc)
    order = [lt]
    for p in settings.account_purposes(acc):
        if p not in order:
            order.append(p)
    return order


# ================================================================ 扫码登录
class LoginSession:
    """Playwright 同步 API 必须在独立线程里跑，这里用一个后台线程 + 状态快照。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self.state = "idle"
        self.mode = ""                    # qr | password | ""
        self.account = None
        self.login_type = "jzt"
        self.error = None
        self.qr_png = None
        self.qr_at = 0.0
        self.message = ""
        self.updated_at = 0.0
        self._has_creds = False
        self._live = login_live.LiveBridge()
        # 登录态检查（落盘 Profile 的真实状态，与控制台展示 / 登录流程状态相互独立）
        self._check_thread = None
        self._check_stop = threading.Event()
        self.accounts_state = {}          # {accountKey: {state, message, at}}
        self.check_state = "idle"         # idle | checking | done | error
        self.check_message = ""
        self.check_updated_at = 0.0
        # 登录态保活（京准通的 sdtoken 只有 ~30 分钟，必须定时「用一下」才不被踢）
        self._keep_thread = None
        self._keep_stop = threading.Event()
        self.keep_state = "idle"          # idle | running | stopped | error
        self.keep_message = ""
        self.keep_last_at = 0.0           # 最近一次保活时间
        self.keep_last_at_by_account = {} # {accountKey: float} 按账号记录最近一次保活时间
        self.keep_last_ok = {}            # {accountKey: bool}
        self.keep_last_requests = {}      # {accountKey: [保活类请求 URL]} 用于确认模仿生效
        self.keep_count = 0               # 累计保活次数
        # 按账号 Profile 锁管理器：同一个 user_data_dir 严格串行，不同账号可并发
        # （登录/检查/保活/抓取/查价/团长/POP 全部共用这一个全局管理器）
        self._profile_lock = profile_lock.MANAGER
        # 启动时恢复上次持久化的账号在线状态（不存任何 Cookie/凭据），避免重启后满屏「未检查」
        self._load_status_cache()

    @staticmethod
    def _status_cache_path() -> Path:
        return Path(settings.DATA_DIR) / "login_status.json"

    def _load_status_cache(self) -> None:
        p = self._status_cache_path()
        try:
            if not p.exists():
                return
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        if not isinstance(data, dict):
            return
        raw_accs = data.get("accounts") or {}
        raw_at = data.get("keepLastAt") or {}
        raw_ok = data.get("keepLastOk") or {}
        with self._lock:
            if isinstance(raw_accs, dict):
                for k, v in raw_accs.items():
                    if not isinstance(v, dict):
                        continue
                    st = str(v.get("state") or "")
                    if st not in ("logged_in", "logged_out", "error"):
                        continue
                    self.accounts_state[str(k)] = {
                        "state": st,
                        "message": str(v.get("message") or ""),
                        "at": float(v.get("at") or 0.0),
                        "source": str(v.get("source") or "keepalive"),
                    }
            if isinstance(raw_at, dict):
                for k, ts in raw_at.items():
                    try:
                        val = float(ts or 0.0)
                        if val > 0:
                            self.keep_last_at_by_account[str(k)] = val
                    except (TypeError, ValueError):
                        pass
            if isinstance(raw_ok, dict):
                for k, ok in raw_ok.items():
                    self.keep_last_ok[str(k)] = bool(ok)
            try:
                last_at = float(data.get("keepLastAtGlobal") or 0.0)
                if last_at > 0:
                    self.keep_last_at = last_at
            except (TypeError, ValueError):
                pass

    def _save_status_cache(self) -> None:
        p = self._status_cache_path()
        with self._lock:
            accs = {}
            for k, v in self.accounts_state.items():
                st = str(v.get("state") or "")
                if st not in ("logged_in", "logged_out", "error"):
                    continue
                accs[k] = {
                    "state": st,
                    "message": str(v.get("message") or ""),
                    "at": float(v.get("at") or 0.0),
                    "source": str(v.get("source") or "check"),
                }
            payload = {
                "version": 1,
                "updatedAt": time.time(),
                "keepLastAtGlobal": float(self.keep_last_at or 0.0),
                "accounts": accs,
                "keepLastAt": {k: float(v) for k, v in self.keep_last_at_by_account.items() if v},
                "keepLastOk": {k: bool(v) for k, v in self.keep_last_ok.items()},
            }
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, p)
        except Exception:  # noqa: BLE001
            pass

    def forget_account(self, key: str) -> None:
        """账号删除后同步清理内存与落盘的在线状态记录。"""
        with self._lock:
            self.accounts_state.pop(key, None)
            self.keep_last_at_by_account.pop(key, None)
            self.keep_last_ok.pop(key, None)
            self.keep_last_requests.pop(key, None)
        self._save_status_cache()

    def snapshot(self) -> dict:
        live = self._live.snapshot()
        with self._lock:
            return {"state": self.state, "mode": self.mode, "account": self.account,
                    "loginType": self.login_type, "error": self.error,
                    "hasQr": self.qr_png is not None, "qrAt": self.qr_at,
                    "hasCreds": bool(self._has_creds and live.get("liveActive")),
                    "message": self.message, "updatedAt": self.updated_at,
                    "qrUrl": "/api/login/qr", **live}

    def wait_live_frame(self, since_seq: int = 0, timeout: float = 1.2):
        return self._live.wait_frame(since_seq=since_seq, timeout=timeout)

    def enqueue_live_input(self, events) -> int:
        return self._live.enqueue(events)

    def trigger_live_action(self, action: str) -> bool:
        act = str(action or "").strip().lower()
        if act not in ("reload", "refill", "switch_pwd"):
            return False
        return self._live.enqueue({"type": act}) > 0

    def accounts_snapshot(self) -> dict:
        """落盘登录态的真实快照（按账号），供控制台展示。"""
        with self._lock:
            return {"checkState": self.check_state, "message": self.check_message,
                    "updatedAt": self.check_updated_at,
                    "accounts": {k: dict(v) for k, v in self.accounts_state.items()}}

    def _set_check(self, **kv):
        with self._lock:
            self.__dict__.update(kv)
            self.check_updated_at = time.time()

    def _set_account_state(self, key: str, state: str, message: str,
                           source: str = "check", *, persist: bool = True) -> None:
        with self._lock:
            self.accounts_state[key] = {
                "state": state,
                "message": message,
                "at": time.time(),
                "source": source,
            }
        if persist and state != "checking":
            self._save_status_cache()

    def start_check(self, account: str | None = None, force: bool = False) -> bool:
        """检查落盘登录态是否仍然有效（真实请求京准通接口，不是只看内存状态）。"""
        with self._lock:
            if self.check_state == "checking" and not force:
                return False
        self._check_stop.clear()
        self._set_check(check_state="checking", check_message="正在检查登录态…")
        keys = [account] if account else [a["key"] for a in settings.ACCOUNTS]
        self._check_thread = threading.Thread(target=self._loop_check, args=(keys,),
                                              name="login-check", daemon=True)
        self._check_thread.start()
        return True

    def stop_check(self) -> None:
        self._check_stop.set()

    def _loop_check(self, keys: list) -> None:
        from . import config
        from .browser import (has_login, jd_cookie_pin, launch_persistent,
                              pop_session_ok, session_ok, union_session_ok)
        n_ok = 0
        try:
            for key in keys:
                if self._check_stop.is_set():
                    break
                self._set_account_state(key, "checking", "检查中…", source="check", persist=False)
                # 按账号加锁，避免与保活/登录/抓取抢同一个 Profile（不同账号互不阻塞）
                if not self._profile_lock.acquire(account=key, timeout=180, name="login-check"):
                    self._set_account_state(key, "error", self._profile_lock.busy_reason(key))
                    continue
                pw = ctx = None
                try:
                    pw, ctx = launch_persistent(headless=True, account=key)
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    try:
                        page.set_viewport_size({"width": 1440, "height": 900})
                    except Exception:  # noqa: BLE001
                        pass
                    # 先看有没有登录凭证，再让服务端确认是否真的没过期
                    if not has_login(ctx):
                        self._set_account_state(key, "logged_out", "未登录：Profile 里没有登录票据")
                        continue
                    acc = settings.get_account(key)
                    # 多用途账号（如 POP订单店 + 京东联盟）登录态共用同一个 Profile：
                    # 按用途逐个打开对应页面确认会话，不需要重新登录。
                    notes: list[str] = []
                    bad: list[str] = []
                    for p in _account_purpose_order(acc):
                        if p == "union":
                            page.goto(config.UNION_HOME, wait_until="domcontentloaded", timeout=60000)
                            page.wait_for_timeout(3500)
                            if union_session_ok(ctx, page):
                                who = jd_cookie_pin(ctx)
                                notes.append(f"京东联盟{(' · ' + who) if who else ''}")
                            else:
                                bad.append("京东联盟")
                        elif p == "pop":
                            page.goto(pop_orders.ORDER_PAGE_URL, wait_until="domcontentloaded",
                                      timeout=60000)
                            page.wait_for_timeout(3000)
                            if pop_session_ok(ctx, page):
                                notes.append("商家后台订单")
                            else:
                                bad.append("POP订单店")
                        else:
                            page.goto(config.JZT_HOME, wait_until="domcontentloaded", timeout=60000)
                            page.wait_for_timeout(3000)
                            if session_ok(page):
                                notes.append("京准通")
                                _autofill_account_id(page, key)
                            else:
                                bad.append("京准通")
                    if bad:
                        self._set_account_state(
                            key, "logged_out",
                            "登录态已失效：" + "、".join(bad) + " 未登录，需要重新登录")
                    else:
                        self._set_account_state(
                            key, "logged_in", "已登录（" + " / ".join(notes) + "）")
                        n_ok += 1
                except Exception as exc:  # noqa: BLE001
                    self._set_account_state(key, "error", f"检查失败：{type(exc).__name__}")
                finally:
                    try:
                        ctx and ctx.close()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        pw and pw.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        self._profile_lock.release(key)
                    except Exception:  # noqa: BLE001
                        pass
            if self._check_stop.is_set():
                self._set_check(check_state="done", check_message="检查已取消")
            else:
                self._set_check(check_state="done",
                                check_message=f"检查完成：{n_ok}/{len(keys)} 个账号登录有效")
        except Exception as exc:  # noqa: BLE001
            self._set_check(check_state="error", check_message=f"检查出错：{type(exc).__name__}")

    # ---------------- 登录态保活（方案 A） ----------------
    # 京准通会话凭据 sdtoken 约 30 分钟失效。京麦客户端不掉线的做法就是「后台定时轮询」，
    # 不断向服务端发请求把会话续上；无人值守的后台进程同理，必须主动「用一下」。
    # 这里每 KEEPALIVE_INTERVAL 秒（默认 20 分钟，< 30 分钟账期）逐个账号访问一次京准通，
    # 触发服务端下发新的 sdtoken，从而把登录态一直保持住。
    def keepalive_snapshot(self) -> dict:
        with self._lock:
            return {"enabled": settings.KEEPALIVE_ENABLED,
                    "state": self.keep_state, "message": self.keep_message,
                    "intervalSec": settings.KEEPALIVE_INTERVAL,
                    "popIntervalSec": settings.KEEPALIVE_POP_INTERVAL,
                    "lastAt": self.keep_last_at, "count": self.keep_count,
                    "accountLastAt": {k: float(v) for k, v in self.keep_last_at_by_account.items()},
                    "pages": list(settings.KEEPALIVE_PAGES) or ["（默认：京准通首页）"],
                    "accounts": {k: bool(v) for k, v in self.keep_last_ok.items()},
                    "requests": {k: list(v) for k, v in self.keep_last_requests.items()}}

    @staticmethod
    def _account_keepalive_interval(acc: dict) -> int:
        """按账号类型返回保活间隔（秒）：POP 订单账号不依赖京准通 30 分钟 sdtoken，放宽保活频率。"""
        base = max(settings.KEEPALIVE_INTERVAL, 60)
        if settings.is_order_account(acc) and not settings.has_purpose(acc, "jzt"):
            return max(settings.KEEPALIVE_POP_INTERVAL, base)
        return base

    def start_keepalive(self) -> bool:
        """启动保活线程（幂等：已在跑则不重复启动）。"""
        if not settings.KEEPALIVE_ENABLED:
            self._set_keep(state="stopped", message="保活已关闭（JD_KEEPALIVE=0）")
            return False
        with self._lock:
            if self._keep_thread is not None and self._keep_thread.is_alive():
                return False
            self.keep_state = "running"
            self.keep_message = "保活已启动"
            self.keep_last_at = time.time()
        self._keep_stop.clear()
        self._keep_thread = threading.Thread(target=self._loop_keepalive,
                                             name="login-keepalive", daemon=True)
        self._keep_thread.start()
        return True

    def stop_keepalive(self) -> None:
        self._keep_stop.set()
        self._set_keep(state="stopped", message="保活已停止")

    def _set_keep(self, **kv):
        with self._lock:
            self.__dict__.update(kv)

    def _loop_keepalive(self) -> None:
        import random
        interval = max(settings.KEEPALIVE_INTERVAL, 60)
        jitter = max(settings.KEEPALIVE_JITTER, 0)
        # 启动时先等一小会儿，避免和启动补跑/调度抢资源
        if self._keep_stop.wait(30):
            return
        while not self._keep_stop.is_set():
            n_ok = self._keepalive_once()
            with self._lock:
                self.keep_count += 1
                self.keep_last_at = time.time()
                self.keep_message = f"最近一次保活：{n_ok} 个账号会话有效"
                if self.check_state != "checking":
                    self.check_message = f"自动保活已确认：{n_ok}/{len(settings.ACCOUNTS)} 个账号在线"
                    self.check_updated_at = self.keep_last_at
            self._save_status_cache()
            wait = interval + random.randint(0, jitter) if jitter else interval
            if self._keep_stop.wait(wait):
                break

    def _keepalive_pages(self) -> list:
        """保活时依次访问的页面。默认用京准通首页；可用 JD_KEEPALIVE_PAGES 覆盖。

        模仿京麦的关键：打开**真实业务页**后停留几秒，页面前端脚本会自动发出
        三层心跳 —— sso.jd.com/sso/rac（续期，带 SET-COOKIE flash）、
        blackhole bypass（风控）、sgm-w/h5（埋点）。我们只需"真的打开页面"，
        续期签名由页面 JS 自己生成，无需手搓。
        """
        from . import config
        pages = list(settings.KEEPALIVE_PAGES) or [config.JZT_HOME]
        return pages

    def _keepalive_once(self, force: bool = False) -> int:
        """逐个账号「像真人一样」打开业务页并停留，让页面自发心跳续期会话。

        POP 订单账号在非手动触发（force=False）时遵循更宽松的 KEEPALIVE_POP_INTERVAL，
        未到周期自动跳过并保留上次有效状态，避免每 20 分钟启动无头浏览器触发风控。

        返回仍有效的账号数。同时把本次实际发出的保活类请求记进 last_requests，
        便于在控制台确认模仿是否生效。
        """
        from . import config
        from .browser import (has_login, jd_cookie_pin, launch_persistent,
                              pop_session_ok, session_ok, union_session_ok)
        pages = self._keepalive_pages()
        dwell = max(int(settings.KEEPALIVE_DWELL_MS), 1500)
        base_interval = max(settings.KEEPALIVE_INTERVAL, 60)
        n_ok = 0
        keys = [a["key"] for a in settings.ACCOUNTS]
        for key in keys:
            if self._keep_stop.is_set():
                break
            acc = settings.get_account(key)
            if not force:
                acc_interval = self._account_keepalive_interval(acc)
                if acc_interval > base_interval:
                    with self._lock:
                        prev_at = float(self.keep_last_at_by_account.get(key) or 0.0)
                        prev_ok = bool(self.keep_last_ok.get(key))
                    if prev_at > 0 and (time.time() - prev_at) < acc_interval:
                        if prev_ok:
                            n_ok += 1
                        continue
            # 多用途账号按用途打开各自业务页续期（如 POP订单店 + 京东联盟：两个页面都访问）
            groups: list[tuple[str, list[str]]] = []
            for p in _account_purpose_order(acc):
                if p == "union":
                    groups.append(("union", [config.UNION_HOME]))
                elif p == "pop":
                    groups.append(("pop", [pop_orders.ORDER_PAGE_URL]))
                else:
                    groups.append(("jzt", list(pages)))
            # 如果正在给同一个账号跑登录流程（扫码/密码/人工验证），跳过这个账号，其它账号照常保活
            with self._lock:
                busy = self.state in ("starting", "waiting", "need_verify") and self.account == key
            if busy:
                time.sleep(2)
                continue
            # 按账号加锁，避免与「检查登录 / 导出 / 抓取」抢同一个 user_data_dir；
            # 若正被抓取任务占用，保留上一次已知状态，不误判为掉线。
            if not self._profile_lock.acquire(account=key, timeout=120, name="keepalive"):
                with self._lock:
                    if self.keep_last_ok.get(key):
                        n_ok += 1
                continue
            pw = ctx = None
            seen = []          # 本次观察到的保活类请求
            try:
                pw, ctx = launch_persistent(headless=True, account=key)
                page = ctx.pages[0] if ctx.pages else ctx.new_page()

                def _on_req(req, seen=seen):
                    u = req.url
                    if any(k in u for k in ("sso.jd.com/sso/rac", "blackhole.m.jd.com/bypass",
                                             "sgm-w.jd.com/h5", "sgm-m.jd.com/h5/init")):
                        seen.append(u.split("?")[0])
                try:
                    page.on("request", _on_req)
                except Exception:  # noqa: BLE001
                    pass

                if not has_login(ctx):
                    with self._lock:
                        self.keep_last_ok[key] = False
                        self.keep_last_at_by_account[key] = time.time()
                    self._set_account_state(
                        key, "logged_out", "未登录：Profile 里没有登录票据", source="keepalive")
                    continue
                # 按用途依次打开业务页并停留，让页面 JS 把三层心跳都发完（模仿京麦），
                # 同时顺带把各用途的真实在线情况同步回 accounts_state，免去人工重复点「检查」。
                ok_by: dict[str, bool] = {}
                notes: list[str] = []
                bad: list[str] = []
                for p, urls in groups:
                    if self._keep_stop.is_set():
                        break
                    for purl in urls:
                        if self._keep_stop.is_set():
                            break
                        try:
                            page.goto(purl, wait_until="domcontentloaded", timeout=60000)
                            page.wait_for_timeout(dwell)
                        except Exception:  # noqa: BLE001  单页失败不影响整体
                            pass
                    if p == "union":
                        u_ok = union_session_ok(ctx, page)
                        ok_by[p] = u_ok
                        if u_ok:
                            who = jd_cookie_pin(ctx)
                            notes.append(f"京东联盟{(' · ' + who) if who else ''}")
                        else:
                            bad.append("京东联盟")
                    elif p == "pop":
                        p_ok = pop_session_ok(ctx, page)
                        ok_by[p] = p_ok
                        if p_ok:
                            notes.append("商家后台订单")
                        else:
                            bad.append("POP订单店")
                    else:
                        j_ok = session_ok(page)
                        ok_by[p] = j_ok
                        if j_ok:
                            notes.append("京准通")
                            _autofill_account_id(page, key)
                        else:
                            bad.append("京准通")
                ok = bool(ok_by) and all(ok_by.values())
                now_ts = time.time()
                with self._lock:
                    self.keep_last_ok[key] = bool(ok)
                    self.keep_last_at_by_account[key] = now_ts
                    self.keep_last_requests[key] = seen[:20]
                if ok:
                    n_ok += 1
                    self._set_account_state(
                        key, "logged_in", "已登录（" + " / ".join(notes) + "）", source="keepalive")
                    if settings.KEEPALIVE_EXPORT_STATE:
                        self._save_state_snapshot(ctx, key)
                elif not self._keep_stop.is_set():
                    self._set_account_state(
                        key, "logged_out",
                        "登录态已失效：" + "、".join(bad or ["会话"]) + " 未登录，需要重新登录",
                        source="keepalive",
                    )
            except Exception as exc:  # noqa: BLE001  单账号失败不影响其他账号与后续循环
                with self._lock:
                    self.keep_last_ok[key] = False
                    self.keep_last_at_by_account[key] = time.time()
                    self.keep_last_requests[key] = seen[:20]
                self._set_account_state(
                    key, "error", f"保活检查异常：{type(exc).__name__}", source="keepalive")
            finally:
                try:
                    ctx and ctx.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    pw and pw.stop()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self._profile_lock.release(key)
                except Exception:  # noqa: BLE001
                    pass
        return n_ok

    # ---------------- 统一凭据源（方案 B） ----------------
    # 以前登录成功时同时写 Profile（cookies）和 auth/jd_state.json（storage_state），
    # 两份各自过期、互不同步，是「状态误判」的来源之一。
    # 现在 Profile 作为唯一权威来源；jd_state.json 只在需要时从 Profile 导出快照，
    # 保证它永远和 Profile 一致（不再是独立的一份登录态）。
    @staticmethod
    def _state_target(account: str):
        """主账号沿用 jd_state.json；其他账号用 jd_state_<key>.json。"""
        from . import config
        return (config.STORAGE_STATE if account == settings.MAIN_ACCOUNT
                else config.AUTH_DIR / f"jd_state_{account}.json")

    def _save_state_snapshot(self, ctx, account: str) -> None:
        """把当前持久化上下文导出为 storage_state 快照（备份用，Profile 仍是权威源）。

        仅作离线备份/迁移用途；抓取一律直接读 Profile，不再依赖这份 json。
        导出失败不影响登录成功判定。
        """
        try:
            target = self._state_target(account)
            target.parent.mkdir(parents=True, exist_ok=True)
            ctx.storage_state(path=str(target))
        except Exception:  # noqa: BLE001
            pass

    def export_state_from_profiles(self) -> dict:
        """把每个账号落盘 Profile 的当前 storage_state 导出到 jd_state.json（供迁移/备份）。"""
        from .browser import has_login, launch_persistent
        result = {}
        for a in settings.ACCOUNTS:
            key = a["key"]
            if not self._profile_lock.acquire(account=key, timeout=180, name="export-state"):
                result[key] = "busy"
                continue
            pw = ctx = None
            try:
                pw, ctx = launch_persistent(headless=True, account=key)
                if not has_login(ctx):
                    result[key] = "no-login"
                    continue
                target = self._state_target(key)
                ctx.storage_state(path=str(target))
                result[key] = str(target)
            except Exception as exc:  # noqa: BLE001
                result[key] = f"error:{type(exc).__name__}"
            finally:
                try:
                    ctx and ctx.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    pw and pw.stop()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self._profile_lock.release(key)
                except Exception:  # noqa: BLE001
                    pass
        return result

    def _set(self, **kv):
        with self._lock:
            self.__dict__.update(kv)
            self.updated_at = time.time()

    def _join_previous(self, timeout: float = 10.0) -> None:
        """停掉上一个登录线程，并等它释放浏览器 Profile。

        同一个 user_data_dir 不能被两个持久化上下文同时打开，所以「换一种方式重新登录」
        必须先等旧线程退出、把旧浏览器关掉，否则新上下文会因 Profile 被占用而启动失败。
        另外，保活线程也会周期性地打开 Profile，登录前必须先把它停掉并拿住占用锁。
        """
        t = self._thread
        with self._lock:
            prev_acc = self.account
        if t is not None and t.is_alive():
            self._stop.set()
            t.join(timeout)
        self._stop.clear()
        # 只等上一个登录账号的 Profile 锁释放，不阻塞其他账号
        if prev_acc:
            self._profile_lock.wait_idle(prev_acc, timeout=180)

    @staticmethod
    def _resolve_login_type(account: str, login_type: str | None = None) -> str:
        raw = str(login_type or "").strip().lower()
        if raw in settings.LOGIN_TYPES:
            return raw
        return settings.account_login_type(settings.get_account(account))

    def start(self, account: str | None = None, replace: bool = False,
              login_type: str | None = None) -> bool:
        with self._lock:
            if self.state in ("starting", "waiting", "need_verify") and not replace:
                return False
        if replace:
            self._join_previous()
        acc_key = account or settings.MAIN_ACCOUNT
        mode = self._resolve_login_type(acc_key, login_type)
        with self._lock:
            self.state = "starting"
            self.mode = "qr"
            self._has_creds = False
            self.error = None
            self.qr_png = None
            self.login_type = mode
            self.message = (f"正在打开{settings.LOGIN_TYPE_LABELS.get(mode, '京东')}登录页…")
            self.account = acc_key
            self.updated_at = time.time()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(self.account, mode),
                                        name="login", daemon=True)
        self._thread.start()
        return True

    def start_password(self, account: str | None, username: str = "", password: str = "",
                       show_window: bool = True, replace: bool = False,
                       login_type: str | None = None) -> bool:
        """账号密码 / 交互式浏览器登录：凭据只在内存里传给后台线程，不落盘、不写日志。"""
        with self._lock:
            if self.state in ("starting", "waiting", "need_verify") and not replace:
                return False
        if replace:
            self._join_previous()
        acc_key = account or settings.MAIN_ACCOUNT
        mode = self._resolve_login_type(acc_key, login_type)
        has_creds = bool(username and password)
        with self._lock:
            self.state = "starting"
            self.mode = "password"
            self._has_creds = has_creds
            self.error = None
            self.qr_png = None
            self.login_type = mode
            label = settings.LOGIN_TYPE_LABELS.get(mode, "京东")
            self.message = (f"正在启动实时浏览器并准备账号密码登录（{label}）…" if has_creds
                            else f"正在启动实时浏览器（{label}）…")
            self.account = acc_key
            self.updated_at = time.time()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop_password,
            args=(self.account, username, password, bool(show_window), mode),
            name="login-pwd", daemon=True)
        self._thread.start()
        return True

    def cancel(self) -> None:
        self._stop.set()
        self._live.deactivate()
        self._set(state="idle", mode="", _has_creds=False, message="已取消", qr_png=None)

    # 京麦/京东商家登录页：右上角 .scan-login 图标切到扫码模式，二维码多在 .qrcode 里；
    # 京东个人通用登录页（passport.jd.com/new/login.aspx）：首屏直接展示 #passport-main-qrcode-img
    _QR_TOGGLES = (".scan-login", ".login-tab-qrcode", "[class*='scan-login']",
                   "[class*='qrcode-login']", "img[src*='qrcode']")
    _QR_SELECTORS = ("#passport-main-qrcode-img", ".qrcode-img img",
                     ".qrcode img", "#qrcode img", "img[src*='qr.m.jd.com']", "img[src*='qr']",
                     ".qrcode-img", ".qrcode", "#qrcode", ".login-qrcode", "[class*='qrcode']",
                     "[class*='qr-code']", "canvas")
    _QR_REFRESH_SELECTORS = (".refresh-btn", "#J-qrcoderror a", ".qrcode-error02 a",
                             ".qrcode-error a", "[class*='refresh']")

    def _has_visible_qr(self, page) -> bool:
        """检查页面上是否已经直接展示二维码图片（避免对默认扫码页误点击切换）。"""
        for sel in self._QR_SELECTORS[:6]:
            try:
                el = page.query_selector(sel)
                if not el or not el.is_visible():
                    continue
                box = el.bounding_box()
                if box and 80 <= box["width"] <= 500 and 80 <= box["height"] <= 500:
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _enter_qr_mode(self, page) -> bool:
        """点击「扫码登录」图标切到二维码模式。"""
        if self._has_visible_qr(page):
            self._set(message="二维码已就绪，请用手机京东 App 扫描")
            return True
        for sel in self._QR_TOGGLES:
            try:
                el = page.query_selector(sel)
                if el is None or not el.is_visible():
                    continue
                box = el.bounding_box()
                if not box or box["width"] < 8:
                    continue
                el.click(timeout=3000)
                page.wait_for_timeout(3000)
                self._set(message="已切换到扫码登录，请用京东 App 扫描")
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _shot(self, page):
        """优先裁二维码元素；识别不到就整屏截图（保证用户一定能扫到）。"""
        png = None
        for sel in self._QR_SELECTORS:
            try:
                el = page.query_selector(sel)
                if not el or not el.is_visible():
                    continue
                box = el.bounding_box()
                if not box or box["width"] < 60 or box["height"] < 60:
                    continue
                if box["width"] > 700 or box["height"] > 700:
                    continue
                png = el.screenshot()
                break
            except Exception:  # noqa: BLE001
                continue
        if png is None:
            try:
                # 整页截图：京东/京麦登录页的二维码常被放在右侧面板，视口截图会截掉
                png = page.screenshot(full_page=True)
            except Exception:  # noqa: BLE001
                return
        self._set(qr_png=png, qr_at=time.time())

    def _refresh_qr(self, page):
        """二维码失效时点一下让它刷新，再重新截图。"""
        clicked = False
        for sel in self._QR_REFRESH_SELECTORS:
            try:
                el = page.query_selector(sel)
                if el and el.is_visible():
                    el.click(timeout=2000)
                    page.wait_for_timeout(2000)
                    clicked = True
                    break
            except Exception:  # noqa: BLE001
                continue
        if not clicked:
            try:
                body = page.inner_text("body")
            except Exception:  # noqa: BLE001
                body = ""
            if "失效" in body or "已过期" in body or "刷新二维码" in body:
                for sel in self._QR_SELECTORS[:6] + self._QR_TOGGLES:
                    try:
                        el = page.query_selector(sel)
                        if el and el.is_visible():
                            el.click(timeout=2000)
                            page.wait_for_timeout(2000)
                            break
                    except Exception:  # noqa: BLE001
                        continue
        self._shot(page)

    def _open_login_portal(self, ctx, page, mode: str) -> bool:
        """按登录通道打开入口页；若当前登录态已有效直接返回 True。"""
        from . import config
        from .browser import has_login, pop_session_ok, session_ok, union_session_ok
        if mode == "union":
            if has_login(ctx):
                page.goto(config.UNION_HOME, wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(3500)
                if union_session_ok(ctx, page):
                    return True
            page.goto(config.UNION_LOGIN_URL, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(3500)
            return union_session_ok(ctx, page)
        if mode == "pop":
            page.goto(pop_orders.ORDER_PAGE_URL, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(4500)
            if pop_session_ok(ctx, page):
                return True
            return False
        # 默认 jzt（京准通商家）
        page.goto(config.LOGIN_URL, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(6000)
        return bool(session_ok(page))

    def _check_login_done(self, ctx, page, mode: str) -> bool:
        """按登录通道检查是否已完成登录。"""
        from .browser import has_login, pop_session_ok, session_ok, union_session_ok
        if mode == "union":
            return union_session_ok(ctx, page)
        if mode == "pop":
            return pop_session_ok(ctx, page)
        return bool(has_login(ctx) and session_ok(page))

    def _warm_extra_purposes(self, ctx, page, account: str, mode: str) -> None:
        """多用途账号：登录通道成功后顺带打开其余用途页面（登录态共享，只需多请求页面）。"""
        from . import config
        acc = settings.get_account(account)
        for p in _account_purpose_order(acc):
            if p == mode:
                continue
            if p == "union":
                url, wait = config.UNION_HOME, 3500
            elif p == "pop":
                url, wait = pop_orders.ORDER_PAGE_URL, 3000
            else:
                url, wait = config.JZT_HOME, 3000
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(wait)
            except Exception:  # noqa: BLE001  额外页面失败不影响已成功的登录
                pass

    def _finish_login(self, ctx, page, account: str, mode: str, already: bool = False) -> None:
        from .browser import jd_cookie_pin
        if mode == "jzt":
            _autofill_account_id(page, account)
        try:
            self._warm_extra_purposes(ctx, page, account, mode)
        except Exception:  # noqa: BLE001
            pass
        if not already:
            page.wait_for_timeout(1200)
            self._save_state_snapshot(ctx, account)
        who = jd_cookie_pin(ctx) if mode == "union" else ""
        acc = settings.get_account(account)
        plabel = settings.account_purposes_label(acc)
        multi = len(settings.account_purposes(acc)) > 1
        if mode == "union":
            state_msg = f"已登录（京东联盟{(' · ' + who) if who else ''}）"
            done_msg = ("当前京东联盟登录态有效，无需重新登录" if already
                        else f"京东联盟登录成功{('（' + who + '）') if who else ''}，登录态已保存")
        elif mode == "pop":
            state_msg = "已登录（商家后台订单）"
            done_msg = ("当前 POP 商家登录态有效，无需重新登录" if already
                        else "POP 商家登录成功，登录态已保存")
        else:
            state_msg = "已登录，登录态有效"
            done_msg = ("当前登录态仍然有效，无需重新登录" if already
                        else "登录成功，登录态已保存")
        if multi:
            state_msg = f"已登录（{plabel}{(' · ' + who) if who else ''}）"
            done_msg += f"（账号用途：{plabel}，已同步访问各用途页面）"
        with self._lock:
            self.keep_last_at_by_account[account] = time.time()
            self.keep_last_ok[account] = True
        self._set_account_state(account, "logged_in", state_msg, source="login")
        self._live.deactivate()
        self._set(state="logged_in", _has_creds=False, message=done_msg, qr_png=None)

    def _loop_password(self, account: str, username: str, password: str,
                       show_window: bool, mode: str = "jzt") -> None:
        """容器内交互式账号密码登录：Xvfb 真有头 Chromium + CDP 画面/鼠标键盘中继。"""
        from .browser import launch_persistent
        if not self._profile_lock.acquire(account=account, timeout=60, name="login-pwd"):
            self._set(state="error",
                      message=self._profile_lock.busy_reason(account))
            return
        try:
            # 重要：VirtualDisplay 必须包在最外层，保证先关闭 Chromium/CDP 再退出 Xvfb
            with login_live.VirtualDisplay() as vdisp:
                pw = ctx = None
                try:
                    use_headless = not vdisp.headed
                    pw, ctx = launch_persistent(headless=use_headless, account=account)
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    self._live.start_session(mode=vdisp.mode)
                    self._live.attach(ctx, page)

                    if self._open_login_portal(ctx, page, mode):
                        self._finish_login(ctx, page, account, mode, already=True)
                        return

                    self._live.capture_once()
                    has_creds = bool(username and password)

                    def _do_switch_pwd():
                        login_live.enter_password_mode(page)
                        try:
                            page.wait_for_timeout(1000)
                        except Exception:  # noqa: BLE001
                            pass
                        login_live.agree_checkboxes(page)

                    def _do_refill():
                        if not has_creds:
                            return
                        _do_switch_pwd()
                        if login_live.fill_credentials(page, username, password):
                            login_live.agree_checkboxes(page)
                            login_live.submit_password_form(page)

                    if has_creds:
                        self._set(state="waiting", message="正在切换到账号密码登录并填入凭据…")
                        _do_switch_pwd()
                        filled = login_live.fill_credentials(page, username, password)
                        self._live.capture_once()
                        if filled:
                            login_live.agree_checkboxes(page)
                            self._set(state="waiting", message="已填入账号密码并点击登录，等待页面响应…")
                            login_live.submit_password_form(page)
                            try:
                                page.wait_for_timeout(1200)
                            except Exception:  # noqa: BLE001
                                pass
                            self._live.capture_once()
                            self._set(
                                state="need_verify",
                                message="请在右侧实时画面中拖动滑块或完成短信验证，通过后自动保存登录态",
                            )
                        else:
                            self._set(
                                state="need_verify",
                                message="未自动定位到表单输入框，请直接在右侧实时画面中点击并输入账号密码登录",
                            )
                    else:
                        _do_switch_pwd()
                        self._live.capture_once()
                        self._set(
                            state="need_verify",
                            message="实时浏览器已就绪，请直接在右侧画面中输入账号密码并完成滑块/短信验证",
                        )

                    deadline = time.time() + int(os.getenv("JD_LOGIN_TIMEOUT", "600"))
                    last_check = 0.0
                    last_keep_frame = time.time()
                    while time.time() < deadline and not self._stop.is_set():
                        page = self._live.ensure_active_page(ctx, page)
                        self._live.drain_inputs(
                            page,
                            on_refill=_do_refill if has_creds else None,
                            on_switch_pwd=_do_switch_pwd,
                        )
                        now = time.time()
                        if now - last_check >= 2.0:
                            last_check = now
                            if self._check_login_done(ctx, page, mode):
                                self._finish_login(ctx, page, account, mode, already=False)
                                return
                            if self.state == "waiting" and login_live.needs_verify(page):
                                self._set(
                                    state="need_verify",
                                    message="检测到人工验证（滑块/短信验证码）：请直接在右侧画面中拖动或输入",
                                )
                        if now - last_keep_frame >= 4.0 and (now - self._live._frame_at) >= 3.5:
                            last_keep_frame = now
                            self._live.capture_once()
                        try:
                            page.wait_for_timeout(25)
                        except Exception:  # noqa: BLE001
                            time.sleep(0.025)

                    self._set(state="idle" if self._stop.is_set() else "timeout",
                              message="已取消" if self._stop.is_set() else "等待超时，请重试")
                except Exception as exc:  # noqa: BLE001
                    self._set(state="error", error=str(exc)[:400], message="账号密码登录失败")
                finally:
                    self._live.close()
                    with self._lock:
                        self._has_creds = False
                    try:
                        ctx and ctx.close()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        pw and pw.stop()
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            try:
                self._profile_lock.release(account)
            except Exception:  # noqa: BLE001
                pass

    def _loop(self, account: str, mode: str = "jzt") -> None:
        from .browser import launch_persistent
        pw = ctx = None
        if not self._profile_lock.acquire(account=account, timeout=60, name="login"):
            self._set(state="error",
                      message=self._profile_lock.busy_reason(account))
            return
        try:
            pw, ctx = launch_persistent(headless=True, account=account)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.set_viewport_size({"width": 1440, "height": 900})
            except Exception:  # noqa: BLE001
                pass
            if self._open_login_portal(ctx, page, mode):
                self._finish_login(ctx, page, account, mode, already=True)
                return
            self._set(state="waiting", message="正在准备扫码二维码…")
            self._enter_qr_mode(page)
            if mode == "union":
                # 确保 passport.jd.com 的二维码图片加载完毕再截图
                try:
                    page.wait_for_function(
                        "() => { const i = document.querySelector('#passport-main-qrcode-img'); "
                        "return !i || (i.complete && i.naturalWidth > 0); }",
                        timeout=5000,
                    )
                except Exception:  # noqa: BLE001
                    pass
                prompt_msg = "请用手机京东 App 扫描二维码（普通京东 / 京东联盟）"
            elif mode == "pop":
                prompt_msg = "请用手机京东 / 京麦 App 扫描二维码（POP 商家后台）"
            else:
                prompt_msg = "请用手机京东 / 京麦 App 扫描二维码（京准通商家）"
            self._set(state="waiting", message=prompt_msg)
            self._shot(page)
            deadline = time.time() + int(os.getenv("JD_LOGIN_TIMEOUT", "600"))
            last_shot = time.time()
            while time.time() < deadline and not self._stop.is_set():
                if self._check_login_done(ctx, page, mode):
                    self._finish_login(ctx, page, account, mode, already=False)
                    return
                if time.time() - last_shot > 20:
                    self._refresh_qr(page)
                    last_shot = time.time()
                time.sleep(2)
            self._set(state="idle" if self._stop.is_set() else "timeout",
                      message="已取消" if self._stop.is_set() else "等待超时，请重试")
        except Exception as exc:  # noqa: BLE001
            self._set(state="error", error=str(exc)[:400], message="启动浏览器失败")
        finally:
            try:
                ctx and ctx.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                pw and pw.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._profile_lock.release(account)
            except Exception:  # noqa: BLE001
                pass


def _autofill_account_id(page, key: str) -> None:
    """新加的账号没填「京准通账户ID」时，登录成功后就地识别并回填（花费/关键词接口要用它）。"""
    try:
        acc = settings.get_account(key)
        if (not settings.has_purpose(acc, "jzt")) or int(acc.get("account_id") or 0) > 0:
            return
        from .browser import login_info
        info = login_info(page) or {}
        aid = int(info.get("userId") or 0)
        if aid > 0:
            settings.set_account_id(key, aid)
            _log_progress(f"账号 {key} 自动识别账户ID：{aid}")
    except Exception:  # noqa: BLE001
        pass


_login = LoginSession()
# 行业大盘补齐与扫码登录 / 保活 / 花费抓取共用同一把 Profile 锁，
# 避免两个 Chromium 同时打开同一个 user_data_dir 把登录态顶掉。
industry.set_profile_lock(_login._profile_lock)
# 花费一览两个独立任务（CPS 付款佣金 / 京准通广告花费）：与登录 / 保活共用同一把 Profile 锁
_paycomm = paycomm.PayCommRunner("cps", profile_lock=_login._profile_lock)
_paycomm_spend = paycomm.PayCommRunner("spend", profile_lock=_login._profile_lock)
# 月度利润分析：商智销量 + ERP 成本 + 上面两套花费缓存
_profit = profit.ProfitRunner(profile_lock=_login._profile_lock)
# 广告费流水（账户中心-财务记录）：与登录 / 保活 / 其它抓取共用同一把 Profile 锁
_cashflow = cashflow.runner(_login._profile_lock)


class AiRunner:
    """后台生成 AI 运营解读（单线程串行，防重复触发）。

    生成过程通过内存 job 暴露「思考过程」事件流（`GET /api/ai/stream?job=`），
    页面可以随时挂上/离开/回来续看，**离开页面不会中断生成**。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._state = {"running": False, "startedAt": None, "finishedAt": None,
                       "error": None, "range": None, "accounts": None, "ok": True,
                       "jobId": None}

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def run_background(self, start: str, end: str, accounts) -> dict:
        with self._lock:
            if self._state.get("running"):
                return {"ok": False, "error": "已有 AI 生成任务在运行"}
            keys = [a.get("key") for a in (accounts or settings.ad_accounts())]
            job = aijobs.JOBS.new("report", {"start": start, "end": end, "accounts": keys})
            self._state.update({"running": True, "startedAt": settings.now_iso(),
                                "finishedAt": None, "error": None, "ok": True,
                                "range": [start, end], "accounts": keys,
                                "jobId": job.id})

        def _work():
            try:
                job.emit("phase", f"正在读取本地按天库（{start} ~ {end}）…")
                # 行业大盘缺缓存就地自动补齐；等落盘后再生成解读，AI 才拿得到行业基准
                ind_res = industry.ensure(keys, start, end)
                if ind_res.get("missing"):
                    job.emit("phase", "行业大盘缓存补齐中（地域/关键词/客户/趋势）…")
                    industry.wait_for(ind_res["missing"], start, end, timeout=300)
                data = analyze2.build(start=start, end=end,
                                      accounts=[a for a in settings.ad_accounts() if a["key"] in keys])
                job.emit("phase", "先按保本 ROI / 预算利用率 / SKU 结构算出今日调计划清单…")
                review = plan_review.build(data)
                review_path, review_md = plan_review.save(review)
                _log_progress(f"每日调计划已生成：P0 {review['kpis']['p0']} / "
                              f"P1 {review['kpis']['p1']} 条 -> {review_path.name}")
                job.emit("phase", "数据就绪（保本线 / 调计划清单已算好），交给模型套方法论判断…")
                out = analyze_ai.analyze_data(data, None, on_event=job.emit, review=review)
                job.emit("phase", "生成完成，正在落盘…")
                path, md = analyze_ai.save(out)
                ok = not (out.get("validation") or {}).get("issues")
                with self._lock:
                    self._state.update({"running": False, "ok": ok,
                                        "finishedAt": settings.now_iso()})
                job.finish(result={"range": out.get("range"),
                                   "generatedAt": out.get("generatedAt"), "ok": ok,
                                   "validation": out.get("validation"),
                                   "accounts": out.get("accounts")})
                _log_progress(f"AI 解读已生成：{start} ~ {end} -> {path.name}")
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._state.update({"running": False,
                                        "error": f"{type(exc).__name__}: {exc}",
                                        "finishedAt": settings.now_iso()})
                job.finish(error=f"{type(exc).__name__}: {exc}")
                _log_progress(f"AI 解读生成失败：{type(exc).__name__}: {exc}")

        threading.Thread(target=_work, name="ai-advice", daemon=True).start()
        return {"ok": True, "range": [start, end], "jobId": job.id}


_ai = AiRunner()


def _ai_after_scrape(summary: dict) -> None:
    """夜间抓取完成后的后置任务：对「本地刚抓到的数据」生成 AI 解读。

    区间取自 analyze_ai.local_range()（贴着本地实际已抓到的天），
    而不是自己按天数拍一个区间 —— 避免分析到没抓过的日期。
    """
    if not settings.AI_ENABLED:
        return
    if summary.get("cancelled"):
        return
    rng = analyze_ai.local_range(settings.ad_accounts())
    if rng:
        start, end = rng
    else:
        start, end = summary.get("start"), summary.get("end")
    if not (start and end):
        _log_progress("AI 解读：本地没有可用数据，跳过")
        return
    _log_progress(f"开始生成 AI 解读（贴本地数据 {start} ~ {end}）")
    _ai.run_background(start, end, settings.ad_accounts())


def _price_snapshot() -> None:
    """核算前台价并落盘。单独 try 住：算价格失败不能连累 AI 解读 / 抓取结果。

    注意：这个回调跑在 `finish_task` 之后，任务日志（append_log）已经写不进去了，
    所以同时 print 到容器日志 —— 否则夜里核算失败会完全看不到原因。
    """
    try:
        done = pricewatch.run_nightly(settings.ad_accounts(), log=_log_progress)
    except Exception as exc:  # noqa: BLE001
        text = f"前台价核算失败：{type(exc).__name__}: {exc}"
        _log_progress(text)
        print(f"[price] {text}", flush=True)
        return
    errs = [x for x in done if x.get("error")]
    if done:
        text = "前台价核算完成：" + "；".join(
            f"{x.get('label') or x.get('account')} {x.get('day')} "
            f"{x.get('skuCount', '—')} 个 SKU" for x in done if not x.get("error"))
    else:
        text = "前台价核算：没有可用的商智商品明细，跳过"
    _log_progress(text)
    print(f"[price] {text}", flush=True)
    for x in errs:
        print(f"[price] 失败 {x.get('account')} {x.get('day')}：{x.get('error')}", flush=True)


def _after_scrape(summary: dict) -> None:
    """夜间抓取成功后的后置任务：先核算前台价，再生成 AI 解读。

    前台价核算放在这里而不是页面里现算：抓完就有、第二天打开就能看到，
    而且「算过哪一天」会作为文件留下来（页面顶部的「夜间自动核算」卡片读它）。
    """
    if summary.get("cancelled"):
        return
    _price_snapshot()
    _ai_after_scrape(summary)


LOGIN_CSS = DASH_CSS + """
/* 登录与账号管理中心 */
.loginwrap{max-width:1280px;padding-top:20px}
.loginwrap .card{padding:24px 28px}
.pagehead-row{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap}
.pagehead-acts{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.stat-pills{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.stat-pill{display:inline-flex;align-items:center;gap:6px;padding:4px 11px;border-radius:9999px;
  font-size:12px;font-weight:500;background:var(--canvas);border:1px solid var(--hair);color:var(--body)}
.stat-pill b{font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums}
.stat-pill i{width:7px;height:7px;border-radius:50%;display:inline-block}

/* 登录工作台：左右双栏；打开交互式浏览器画面时自动展开为通栏便于拖拽滑块 */
.login-grid{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(300px,0.85fr);gap:24px;align-items:stretch}
.login-grid.live-open{grid-template-columns:1fr}
@media(max-width:900px){.login-grid{grid-template-columns:1fr}}

/* 实时交互浏览器画布 */
.live-stage{display:none;width:100%;max-width:1120px;margin:0 auto;text-align:left}
.live-stage.on{display:block}
.live-stage.live-zoom{position:fixed;inset:16px;z-index:999;max-width:none;background:var(--canvas);
  border:1px solid var(--hair);border-radius:var(--r-md);box-shadow:0 24px 64px rgba(0,0,0,.35);
  padding:14px;display:flex;flex-direction:column;justify-content:center}
.live-backdrop{display:none;position:fixed;inset:0;z-index:998;background:rgba(20,20,19,.58);backdrop-filter:blur(2px)}
.live-backdrop.on{display:block}
.live-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;
  padding:8px 12px;background:var(--canvas);border:1px solid var(--hair);border-bottom:none;
  border-radius:var(--r-md) var(--r-md) 0 0}
.live-bar-l,.live-bar-r{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.live-viewport{position:relative;width:100%;aspect-ratio:1280/800;background:#181817;
  border:1px solid var(--hair);overflow:hidden;cursor:pointer;touch-action:none;user-select:none;outline:none}
.live-stage.live-zoom .live-viewport{flex:1;min-height:0;aspect-ratio:auto;display:flex;
  align-items:center;justify-content:center}
.live-viewport:focus{border-color:var(--primary);box-shadow:0 0 0 2px rgba(204,120,92,.25)}
.live-viewport.dragging{cursor:grabbing}
.live-viewport canvas{display:block;width:100%;height:100%;touch-action:none}
.live-stage.live-zoom .live-viewport canvas{width:auto;height:auto;max-width:100%;max-height:100%}
.live-overlay{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;
  justify-content:center;background:rgba(24,24,23,.78);color:#f3f1ed;font-size:13px;gap:8px;
  pointer-events:none;transition:opacity .2s}
.live-overlay.hide{opacity:0}
.live-keybar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;
  padding:8px 12px;background:var(--canvas);border:1px solid var(--hair);border-top:none;
  border-radius:0 0 var(--r-md) var(--r-md)}
.live-keybar-tip{font-size:11.5px;color:var(--muted)}
.live-keybar-in{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.live-keybar-in input{padding:5px 9px;border-radius:var(--r-sm);border:1px solid var(--hair);
  background:var(--soft);color:var(--ink);font-size:12.5px;width:210px;max-width:56vw;font-family:inherit}
.live-keybar-in input:focus{outline:none;border-color:var(--primary);background:var(--canvas)}
.pwd-row{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;max-width:560px;margin-bottom:12px}
@media(max-width:600px){.pwd-row{grid-template-columns:1fr}}
.pwd-row input{width:100%;padding:9px 12px;border-radius:var(--r-sm);border:1px solid var(--hair);
  background:var(--canvas);color:var(--ink);font-size:13.5px;font-family:inherit;box-sizing:border-box}
.pwd-row input:focus{outline:none;border-color:var(--primary);box-shadow:0 0 0 3px rgba(204,120,92,.14)}
.tabs{display:inline-flex;gap:4px;padding:4px;background:var(--soft);border:1px solid var(--hair);
  border-radius:var(--r-md);margin:0 0 18px}
.tabs button{background:none;border:1px solid transparent;padding:7px 16px;cursor:pointer;font-size:13px;
  font-family:inherit;color:var(--muted);border-radius:var(--r-sm);font-weight:500;
  transition:all .15s}
.tabs button:hover{color:var(--ink)}
.tabs button.active{background:var(--canvas);color:var(--ink);font-weight:600;
  border-color:var(--hair);box-shadow:0 1px 2px rgba(20,20,19,.06)}

.field-lbl{display:block;font-size:12px;font-weight:600;color:var(--strong);margin:0 0 6px}
.sel-lg{width:100%;max-width:440px;padding:9px 12px;border-radius:var(--r-sm);border:1px solid var(--hair);
  background:var(--canvas);color:var(--ink);font-size:14px;font-family:inherit}
.sel-lg:focus{outline:none;border-color:var(--primary);box-shadow:0 0 0 3px rgba(204,120,92,.14)}

/* 登录通道卡片式单选 */
.portal-row{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:0 0 16px;max-width:560px}
@media(max-width:600px){.portal-row{grid-template-columns:1fr}}
.portal-opt{border:1px solid var(--hair);border-radius:var(--r-sm);padding:9px 11px;cursor:pointer;
  background:var(--canvas);text-align:left;transition:all .15s;font-family:inherit}
.portal-opt:hover{border-color:var(--primary);background:var(--soft)}
.portal-opt.on{border-color:var(--primary);background:var(--bluebg);
  box-shadow:0 0 0 2px rgba(204,120,92,.16)}
.portal-opt .pt-title{display:block;font-size:13px;font-weight:600;color:var(--ink);line-height:1.35}
.portal-opt .pt-sub{display:block;font-size:11px;color:var(--muted);margin-top:2px;line-height:1.4}

/* 右侧二维码舞台 */
.qr-stage{background:var(--soft);border:1px solid var(--hair);border-radius:var(--r-md);
  padding:20px;display:flex;flex-direction:column;align-items:center;justify-content:center;
  min-height:310px;text-align:center;position:relative}
.qr-stage-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;justify-content:center;
  margin-bottom:14px;font-size:12.5px;color:var(--strong);font-weight:600}
.qr-frame{width:220px;height:220px;background:#ffffff;border:1px solid var(--hair);
  border-radius:var(--r-md);display:flex;align-items:center;justify-content:center;
  padding:12px;box-shadow:0 2px 10px rgba(20,20,19,.05);overflow:hidden}
.qr-frame img{display:block;max-width:100%;max-height:100%;width:auto;height:auto;object-fit:contain}
.qr-empty{color:var(--muted);font-size:12.5px;line-height:1.65;padding:10px}
.qr-empty svg{width:38px;height:38px;color:var(--muted2);margin-bottom:8px;display:block;margin-inline:auto}
.qr-spin{width:30px;height:30px;border:3px solid var(--hair);border-top-color:var(--primary);
  border-radius:50%;animation:lspin .8s linear infinite;margin:0 auto 10px}
@keyframes lspin{to{transform:rotate(360deg)}}
.qr-status{margin-top:14px;font-size:12.5px;color:var(--body);line-height:1.6;max-width:340px;
  display:flex;align-items:center;gap:8px;justify-content:center;flex-wrap:wrap}

/* 账号管理区域 */
.sec-head{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:12px}
.sec-head h2{margin:0}
.filter-chips{display:inline-flex;gap:4px;background:var(--soft);padding:3px;border-radius:var(--r-sm);
  border:1px solid var(--hair)}
.fchip{border:none;background:transparent;padding:4px 10px;border-radius:6px;font-size:12px;
  font-family:inherit;color:var(--muted);cursor:pointer;font-weight:500}
.fchip.on{background:var(--canvas);color:var(--ink);font-weight:600;box-shadow:0 1px 2px rgba(20,20,19,.06)}

.add-bar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;padding:14px 16px;
  background:var(--soft);border:1px solid var(--hair);border-radius:var(--r-md);margin-bottom:16px}
.add-bar input,.add-bar select{padding:8px 11px;border-radius:var(--r-sm);border:1px solid var(--hair);
  background:var(--canvas);color:var(--ink);font-size:13px;font-family:inherit}
.add-bar input:focus,.add-bar select:focus{outline:none;border-color:var(--primary)}
.add-chk{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--body);
  cursor:pointer;user-select:none;padding:4px 6px}

/* 表格行内控件 */
.acc-name{font-weight:600;color:var(--ink);font-size:14px}
.acc-key{font-size:11.5px;color:var(--muted2);font-family:var(--mono);margin-top:2px}
.st-meta{font-size:11.5px;color:var(--muted);margin-top:3px;line-height:1.45}
.st-meta.bad{color:var(--red)}
.st-meta.stale{color:var(--amberink)}
.keep-pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;
  font-size:12px;color:var(--body);background:var(--soft);border:1px solid var(--hair);white-space:nowrap}
.keep-pill i{width:7px;height:7px;border-radius:50%;background:var(--green);flex:none}
.keep-pill.off i{background:#c2bbb0}
.acc-row-hidden td{opacity:.78}
.acc-row-hidden:hover td{opacity:1}
.type-sel{padding:5px 8px;border-radius:var(--r-sm);border:1px solid var(--hair);font-size:12px;
  font-weight:600;font-family:inherit;cursor:pointer;background:var(--canvas);color:var(--ink)}
.type-sel.t-jzt{border-color:#d9c4b8;background:var(--bluebg);color:var(--primary-a)}
.type-sel.t-pop{border-color:#dfd1a8;background:var(--amberbg);color:var(--amberink)}
.type-sel.t-union{border-color:#b8dad3;background:var(--tealbg);color:var(--tealink)}
.purp-row{display:inline-flex;gap:5px;flex-wrap:wrap;align-items:center}
.purp-chk{display:inline-flex;align-items:center;gap:4px;padding:3px 8px;border-radius:6px;
  border:1px solid var(--hair);background:var(--canvas);color:var(--muted);font-size:12px;
  font-weight:500;cursor:pointer;user-select:none;white-space:nowrap}
.purp-chk input{display:none}
.purp-chk:before{content:"";width:8px;height:8px;border-radius:50%;background:#d6cfc7;flex:none}
.purp-chk.on{border-color:#a8c7fa;background:#eef5ff;color:#1a56b0;font-weight:600}
.purp-chk.on:before{background:#2f6fed}
.purp-chk.p-jzt.on{border-color:#d9c4b8;background:var(--bluebg);color:var(--primary-a)}
.purp-chk.p-jzt.on:before{background:var(--primary)}
.purp-chk.p-pop.on{border-color:#dfd1a8;background:var(--amberbg);color:var(--amberink)}
.purp-chk.p-pop.on:before{background:var(--amberink)}
.purp-chk.p-union.on{border-color:#b8dad3;background:var(--tealbg);color:var(--tealink)}
.purp-chk.p-union.on:before{background:var(--tealink)}
.purp-ch{color:var(--muted2);font-size:11px;margin-top:3px}

/* 报表展示切换开关 */
.sw-wrap{display:inline-flex;align-items:center;gap:8px;cursor:pointer;user-select:none}
.sw{position:relative;display:inline-block;width:38px;height:21px;flex:none}
.sw input{opacity:0;width:0;height:0}
.sw-slider{position:absolute;inset:0;background:#d6cfc7;border-radius:9999px;transition:.18s}
.sw-slider:before{content:"";position:absolute;height:15px;width:15px;left:3px;bottom:3px;
  background:#fff;border-radius:50%;transition:.18s;box-shadow:0 1px 3px rgba(0,0,0,.18)}
.sw input:checked + .sw-slider{background:var(--green)}
.sw input:checked + .sw-slider:before{transform:translateX(17px)}
.sw-txt{font-size:12px;font-weight:600;min-width:34px;text-align:left}
.sw-txt.on{color:var(--greenink)}
.sw-txt.off{color:var(--muted2)}

.row-acts{display:inline-flex;gap:5px;align-items:center;justify-content:flex-end;flex-wrap:wrap}
.legend-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-top:16px}
@media(max-width:820px){.legend-grid{grid-template-columns:1fr}}
.legend-item{background:var(--soft);border:1px solid var(--hair);border-radius:var(--r-sm);
  padding:11px 14px;font-size:12px;color:var(--body);line-height:1.65}
.legend-item b{color:var(--ink);display:block;margin-bottom:3px;font-size:12.5px}
.toast-line{min-height:20px;margin-top:10px;font-size:12.5px;font-weight:500}
"""


LOGIN_ACC_JS = r"""
(function(){
  var ST_LBL = {logged_in:'已登录', logged_out:'已掉线', checking:'检查中…', error:'异常', unknown:'未检查'};
  var ST_CLS = {logged_in:'b-ok', logged_out:'b-bad', checking:'b-warn', error:'b-bad', unknown:'b-idle'};
  var SRC_LBL = {keepalive:'自动保活', check:'手动检查', login:'刚登录'};
  var TYPE_LBL = {jzt:'京准通商家', pop:'POP订单店', union:'普通京东/联盟'};
  var TYPE_CLS = {jzt:'b-info', pop:'b-warn', union:'b-vio'};
  var PURP_LBL = {jzt:'京准通', pop:'POP订单店', union:'京东联盟'};
  var PURP_ORDER = ['jzt', 'pop', 'union'];
  var PORTAL_HINT = {
    jzt: '走京麦商家登录（passport.shop.jd.com），登录成功后自动校验京准通并识别账户ID。',
    pop: '走商家后台订单页登录（shop.jd.com），适用于只看 POP 订单的店铺。',
    union: '走京东个人通用登录（passport.jd.com → union.jd.com），普通京东账号直接手机扫码即可。'
  };

  var ACCOUNTS = [];
  var FILTER = 'all';
  var CUR_PORTAL = 'jzt';
  var POLL_TIMER = null;
  var CHECK_TIMER = null;
  var INIT_ACC = (window.LOGIN_INIT_ACC || '');

  function $(id){ return document.getElementById(id); }
  function esc(s){ return String(s==null?'':s).replace(/[&<>"']/g, function(c){
    return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]; }); }
  function postJson(url, body){
    return fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(body || {})}).then(function(r){ return r.json(); });
  }
  function post(url){ return fetch(url, {method:'POST'}).then(function(r){ return r.json(); }); }
  function tip(s, kind){
    var el = $('accMsg'); if(!el) return;
    el.textContent = s || '';
    el.style.color = (kind === 'bad') ? 'var(--red)' : (kind === 'ok' ? 'var(--greenink)' : 'var(--muted)');
  }
  function findAcc(key){
    for(var i=0;i<ACCOUNTS.length;i++){ if(ACCOUNTS[i].key === key) return ACCOUNTS[i]; }
    return null;
  }
  function accPurposes(a){
    if(a && Array.isArray(a.purposes) && a.purposes.length) return a.purposes.slice();
    return [(a && a.login_type) || 'jzt'];
  }
  function accPurpLabel(a){
    return accPurposes(a).map(function(p){ return PURP_LBL[p] || TYPE_LBL[p] || p; }).join('+');
  }

  function setPortal(mode, fromUser){
    CUR_PORTAL = (mode === 'pop' || mode === 'union') ? mode : 'jzt';
    var btns = document.querySelectorAll('.portal-opt');
    for(var i=0;i<btns.length;i++){
      btns[i].classList.toggle('on', btns[i].getAttribute('data-portal') === CUR_PORTAL);
    }
    var h = $('portalHint');
    if(h) h.textContent = PORTAL_HINT[CUR_PORTAL] || '';
    updateStageHead();
    if(fromUser){
      var a = findAcc($('acc').value);
      if(a && a.login_type !== CUR_PORTAL){
        var h2 = $('portalHint');
        if(h2) h2.textContent = (PORTAL_HINT[CUR_PORTAL] || '') + '（当前仅本次登录临时使用该通道；如需长期生效，请在下方表格修改账号用途）';
      }
    }
  }

  function updateStageHead(activeKey, activeMode){
    var key = activeKey || ($('acc') && $('acc').value) || '';
    var a = findAcc(key);
    var mode = activeMode || CUR_PORTAL || (a && a.login_type) || 'jzt';
    var el = $('qrStageHead');
    if(!el) return;
    var name = a ? a.label : (key || '未选择账号');
    el.innerHTML = '<span>' + esc(name) + '</span>'
      + '<span class="badge ' + (TYPE_CLS[mode] || 'b-idle') + '">'
      + esc(TYPE_LBL[mode] || mode) + '</span>';
  }

  function syncSelects(preferKey){
    var selQr = $('acc');
    var keep = preferKey || (selQr && selQr.value) || INIT_ACC;
    var opts = ACCOUNTS.map(function(a){
      return '<option value="' + esc(a.key) + '">' + esc(a.label) + ' · ' + esc(accPurpLabel(a)) + '</option>';
    }).join('');
    if(selQr){
      selQr.innerHTML = opts;
      if(keep && findAcc(keep)) selQr.value = keep;
    }
    var cur = findAcc(selQr ? selQr.value : '');
    if(cur) setPortal(cur.login_type, false);
  }

  function updateSummary(){
    var total = ACCOUNTS.length;
    var shown = ACCOUNTS.filter(function(a){ return !!a.show_in_reports; }).length;
    var okCnt = ACCOUNTS.filter(function(a){ return a.state === 'logged_in'; }).length;
    if($('statTotal')) $('statTotal').textContent = total;
    if($('statShown')) $('statShown').textContent = shown;
    if($('statLogged')) $('statLogged').textContent = okCnt;
    if($('tblCounter')) $('tblCounter').textContent = '控制台/报表展示 ' + shown + ' / ' + total;
  }

  function fmtAgo(ts){
    if(!ts) return '';
    var s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if(s < 60) return s + ' 秒前';
    if(s < 3600) return Math.floor(s / 60) + ' 分钟前';
    if(s < 86400) return Math.floor(s / 3600) + ' 小时前';
    return Math.floor(s / 86400) + ' 天前';
  }
  function renderKeepPill(k){
    var el = $('loginKeepPill');
    if(!el || !k) return;
    if(!k.enabled){
      el.className = 'keep-pill off';
      el.innerHTML = '<i></i>保活已关闭';
      return;
    }
    var running = (k.state === 'running');
    el.className = 'keep-pill' + (running ? '' : ' off');
    var mins = Math.round((k.intervalSec || 0) / 60);
    var ago = k.lastAt ? fmtAgo(k.lastAt) : '等待首次';
    el.innerHTML = '<i></i>' + (running ? '自动保活' : '保活未跑') + ' · ' + esc(ago);
    var popMins = Math.round((k.popIntervalSec || 0) / 60);
    el.title = '每 ' + mins + ' 分钟自动发包续期并更新在线状态'
      + (popMins > mins ? ('（POP 账号每 ' + Math.round(popMins / 60) + ' 小时）') : '');
  }
  function renderTable(){
    var list = ACCOUNTS.filter(function(a){
      if(FILTER === 'shown') return !!a.show_in_reports;
      if(FILTER === 'hidden') return !a.show_in_reports;
      return true;
    });
    var rows = list.map(function(a){
      var idx = ACCOUNTS.indexOf(a);
      var stBadge = '<span class="badge ' + (ST_CLS[a.state] || 'b-idle') + '">'
                  + (ST_LBL[a.state] || a.state) + '</span>';
      var mainBadge = a.isMain ? ' <span class="badge b-warn">主账号</span>' : '';
      var metaText = '', metaCls = 'st-meta', metaTip = a.message || '';
      var srcTxt = SRC_LBL[a.source] || '';
      var agoTxt = fmtAgo(a.at);
      if(a.state === 'logged_in'){
        var psParts = [];
        if(srcTxt) psParts.push(srcTxt);
        if(agoTxt) psParts.push(agoTxt);
        if(a.stale){ psParts.push('较久未确认'); metaCls = 'st-meta stale'; }
        metaText = psParts.join(' · ') || a.message || '';
      } else if(a.state === 'logged_out' || a.state === 'error'){
        metaCls = 'st-meta bad';
        var shortMsg = (a.message || '')
          .replace(/^登录态已失效：/, '')
          .replace(/，需要重新登录$/, '')
          .replace(/^未登录：Profile 里没有登录票据$/, '无登录票据');
        metaText = [shortMsg, srcTxt, agoTxt].filter(Boolean).join(' · ');
      } else if(a.state === 'checking'){
        metaText = '正在请求服务端校验…';
      } else if(!a.profileExists){
        metaText = '还没登录过';
      } else {
        var mins = Math.round((a.keepaliveIntervalSec || 1200) / 60);
        metaText = '等待自动保活（每 ' + (mins >= 60 ? (Math.round(mins / 60) + ' 小时') : (mins + ' 分钟')) + '）';
      }
      var msg = metaText ? '<div class="' + metaCls + '" title="' + esc(metaTip || metaText) + '">' + esc(metaText) + '</div>' : '';

      var ps = accPurposes(a);
      var hasJzt = ps.indexOf('jzt') >= 0;
      var purpHtml = '<div class="purp-row">' + PURP_ORDER.map(function(p){
        var on = ps.indexOf(p) >= 0;
        var ptip = p === 'jzt' ? '京准通商家：参与广告/经营报表与夜间抓取'
          : (p === 'pop' ? 'POP 订单店：在 pop店订单 页拉取订单' : '京东联盟：使用该账号登录态访问联盟页查价');
        return '<label class="purp-chk p-' + p + (on ? ' on' : '') + '" title="' + ptip + '">'
          + '<input type="checkbox" data-act="purpose" data-key="' + esc(a.key) + '" data-purpose="' + p + '"'
          + (on ? ' checked' : '') + '>' + esc(PURP_LBL[p]) + '</label>';
      }).join('') + '</div>'
        + '<div class="purp-ch">登录通道：' + esc(TYPE_LBL[a.login_type] || '京准通商家') + '</div>';

      var showCell = '';
      if(!hasJzt){
        showCell = '<span class="badge b-idle" title="没有京准通用途的账号不参与京准通广告报表与夜间抓取">不进报表</span>';
      } else {
        var on = !!a.show_in_reports;
        showCell = '<label class="sw-wrap" title="控制该账号是否显示在控制台与广告/利润/前台价等报表中">'
          + '<span class="sw"><input type="checkbox" data-act="toggle-show" data-key="' + esc(a.key) + '"'
          + (on ? ' checked' : '') + '><span class="sw-slider"></span></span>'
          + '<span class="sw-txt ' + (on ? 'on' : 'off') + '">' + (on ? '展示中' : '已隐藏') + '</span></label>';
      }

      var idCell = '';
      if(!hasJzt){
        idCell = '<span class="hint" style="margin:0">—</span>';
      } else {
        idCell = '<span class="mono">' + (a.account_id || '—') + '</span>'
          + ' <button class="btn ghost mini" style="padding:2px 6px;font-size:11px" data-act="detect" data-key="' + esc(a.key) + '" title="从京准通登录态自动识别账户ID">识别</button>';
      }

      var setMainBtn = (!a.isMain && hasJzt)
        ? '<button class="btn ghost mini" data-act="setmain" data-key="' + esc(a.key) + '" title="设为默认主账号">设主</button>'
        : '';

      return '<tr class="' + (a.show_in_reports ? '' : 'acc-row-hidden') + '">'
        + '<td class="l"><div class="acc-name">' + esc(a.label) + mainBadge + '</div>'
        + '<div class="acc-key">' + esc(a.key) + '</div></td>'
        + '<td class="l">' + purpHtml + '</td>'
        + '<td class="l">' + showCell + '</td>'
        + '<td class="n">' + idCell + '</td>'
        + '<td class="l"><div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">'
        + stBadge
        + '<button class="btn ghost mini" style="padding:2px 7px;font-size:11px" data-act="check" data-key="' + esc(a.key) + '">检查</button>'
        + '</div>' + msg + '</td>'
        + '<td class="n"><div class="row-acts">'
        + '<button class="btn mini" data-act="login" data-key="' + esc(a.key) + '">去登录</button>'
        + '<button class="btn ghost mini" data-act="up" data-key="' + esc(a.key) + '" ' + (idx === 0 ? 'disabled ' : '') + 'title="上移">↑</button>'
        + '<button class="btn ghost mini" data-act="down" data-key="' + esc(a.key) + '" ' + (idx === ACCOUNTS.length - 1 ? 'disabled ' : '') + 'title="下移">↓</button>'
        + '<button class="btn sec mini" data-act="rename" data-key="' + esc(a.key) + '">改名</button>'
        + setMainBtn
        + '<button class="btn danger mini" data-act="delete" data-key="' + esc(a.key) + '">删除</button>'
        + '</div></td></tr>';
    }).join('');
    $('accBody').innerHTML = rows || '<tr><td colspan="6" class="l hint">当前筛选下没有账号</td></tr>';
  }

  function loadAccounts(preferKey){
    fetch('/api/accounts').then(function(r){ return r.json(); }).then(function(j){
      if(!j.ok) return;
      ACCOUNTS = j.accounts || [];
      syncSelects(preferKey);
      updateSummary();
      renderTable();
      if(j.keepalive) renderKeepPill(j.keepalive);
      if(j.checkState === 'checking'){
        clearTimeout(CHECK_TIMER);
        CHECK_TIMER = setTimeout(function(){ loadAccounts(); }, 2500);
      }
    }).catch(function(){});
  }
  function keepNowLogin(){
    var btn = $('loginKeepBtn');
    if(btn) btn.disabled = true;
    tip('正在执行一次全量保活并更新各账号在线状态（约 15~45 秒）…');
    post('/api/login/keepalive/now').then(function(j){
      if(btn) btn.disabled = false;
      if(!j.ok){ tip('保活失败：' + (j.error || ''), 'bad'); return; }
      tip('保活完成：' + (j.alive || 0) + ' 个账号在线', 'ok');
      renderKeepPill(j);
      loadAccounts();
    }).catch(function(e){
      if(btn) btn.disabled = false;
      tip('保活请求失败：' + e, 'bad');
    });
  }

  function updateAccount(key, patch, okText){
    postJson('/api/accounts/update', Object.assign({key: key}, patch)).then(function(j){
      if(!j.ok){ tip('保存失败：' + (j.error || ''), 'bad'); loadAccounts(); return; }
      tip(okText || '配置已保存并写回 config/accounts.json', 'ok');
      loadAccounts();
    }).catch(function(e){ tip('请求失败：' + e, 'bad'); });
  }

  function addAccount(){
    var name = ($('newAccName').value || '').trim();
    var ps = newAccPurposes();
    if(!ps.length){ tip('账号用途至少选择一个', 'bad'); return; }
    if(!name){ tip('请先填写账号名称', 'bad'); $('newAccName').focus(); return; }
    var hasJzt = ps.indexOf('jzt') >= 0;
    var lt = hasJzt ? 'jzt' : (ps.indexOf('union') >= 0 ? 'union' : 'pop');
    var aid = hasJzt ? (($('newAccId').value || '').trim() || '0') : '0';
    var show = hasJzt ? !!(ps.indexOf('pop') < 0 && $('newAccShow') && $('newAccShow').checked) : false;
    postJson('/api/accounts/add', {name: name, account_id: aid, login_type: lt, purposes: ps, show_in_reports: show})
      .then(function(j){
        if(!j.ok){ tip('添加失败：' + (j.error || ''), 'bad'); return; }
        $('newAccName').value = '';
        $('newAccId').value = '';
        tip('已添加「' + j.account.label + '」（' + (j.account.purposesLabel || accPurpLabel(j.account)) + '），现在可以直接在上方点击登录', 'ok');
        loadAccounts(j.account.key);
      });
  }

  function moveAccount(key, dir){
    post('/api/accounts/move?key=' + encodeURIComponent(key) + '&dir=' + encodeURIComponent(dir))
      .then(function(j){
        if(!j.ok){ tip('调整顺序失败：' + (j.error || ''), 'bad'); return; }
        tip('已调整顺序，控制台与各报表页面会同步生效', 'ok');
        loadAccounts();
      });
  }

  function renameAccount(key){
    var a = findAcc(key);
    var name = prompt('给 ' + key + ' 起个新名称：', a ? a.label : '');
    if(name === null) return;
    name = name.trim();
    if(!name){ tip('名称不能为空', 'bad'); return; }
    updateAccount(key, {label: name}, '已改名为「' + name + '」');
  }

  function setMainAccount(key){
    post('/api/accounts/setmain?key=' + encodeURIComponent(key)).then(function(j){
      if(!j.ok){ tip('设置主账号失败：' + (j.error || ''), 'bad'); return; }
      tip('已将「' + j.account.label + '」设为主账号', 'ok');
      loadAccounts();
    });
  }

  function delAccount(key){
    var a = findAcc(key);
    if(!confirm('从账号列表删除「' + (a ? a.label : key) + '」(' + key + ')？')) return;
    var rm = confirm('是否同时删除它的浏览器 Profile（登录态文件）？\n\n确定 = 连 Profile 一起删；取消 = 只从列表移除，Profile 保留。');
    post('/api/accounts/delete?key=' + encodeURIComponent(key) + '&remove_profile=' + (rm ? 1 : 0))
      .then(function(j){
        if(!j.ok){ tip('删除失败：' + (j.error || ''), 'bad'); return; }
        tip('已删除 ' + key + (rm && j.profileRemoved ? '（含 Profile）' : '（Profile 保留）'), 'ok');
        loadAccounts();
      });
  }

  function detectId(key){
    tip('正在通过 ' + key + ' 的京准通登录态识别账户ID…');
    post('/api/accounts/detect?account=' + encodeURIComponent(key)).then(function(j){
      if(!j.ok){ tip('识别失败：' + (j.error || ''), 'bad'); return; }
      tip('已识别账户ID：' + j.accountId + (j.pin ? ('（' + j.pin + '）') : ''), 'ok');
      loadAccounts();
    });
  }

  function checkAccounts(key){
    var url = '/api/login/check' + (key ? ('?account=' + encodeURIComponent(key) + '&force=1') : '?force=1');
    tip(key ? ('正在检查 ' + key + ' 的登录态…') : '正在依次检查全部账号登录态（约 15~45 秒）…');
    post(url).then(function(j){
      if(!j.ok){ tip('未能开始检查：' + (j.error || ''), 'bad'); return; }
      setTimeout(function(){ loadAccounts(); }, 1000);
    });
  }

  // ---- 交互式远程浏览器视图（WebSocket 优先，nginx 未配 WS 时自动无缝切换 HTTP 长轮询）----
  var LIVE = {
    active: false,
    sessionId: '',
    transport: '',     // 'ws' | 'http'
    width: 1280,
    height: 800,
    seq: 0,
    ws: null,
    wsTimer: null,
    httpAbort: null,
    httpLoopRunning: false,
    pending: [],
    flushTimer: null,
    sendingHttp: false,
    dragging: false,
    lastMoveAt: 0,
    lastHoverAt: 0,
    hasFrame: false,
    zoomed: false,
    bound: false
  };
  var LIVE_WS_PATH = '/api/login/live';
  var LIVE_SCREEN_PATH = '/api/login/screen';
  var LIVE_INPUT_PATH = '/api/login/input';
  var LIVE_ACTION_PATH = '/api/login/action';

  function updateTransportBadge(){
    var el = $('liveNetBadge');
    if(!el) return;
    if(!LIVE.active){ el.textContent = ''; return; }
    if(LIVE.transport === 'ws'){
      el.className = 'badge b-ok';
      el.textContent = '实时画面 · WS';
    } else if(LIVE.transport === 'http'){
      el.className = 'badge b-info';
      el.textContent = '实时画面 · HTTP';
    } else {
      el.className = 'badge b-warn';
      el.textContent = '连接画面中…';
    }
  }

  function drawFrameBlob(blob){
    var canvas = $('liveCanvas');
    if(!canvas || !blob) return;
    var ctx = canvas.getContext('2d');
    if(!ctx) return;
    function afterDraw(w, h){
      if(w && h && (canvas.width !== w || canvas.height !== h)){
        canvas.width = w;
        canvas.height = h;
      }
      LIVE.hasFrame = true;
      var ov = $('liveOverlay');
      if(ov) ov.classList.add('hide');
    }
    if(window.createImageBitmap){
      createImageBitmap(blob).then(function(bmp){
        afterDraw(LIVE.width, LIVE.height);
        ctx.drawImage(bmp, 0, 0, canvas.width, canvas.height);
        if(bmp.close) bmp.close();
      }).catch(function(){});
      return;
    }
    var url = URL.createObjectURL(blob);
    var img = new Image();
    img.onload = function(){
      afterDraw(LIVE.width, LIVE.height);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      URL.revokeObjectURL(url);
    };
    img.onerror = function(){ URL.revokeObjectURL(url); };
    img.src = url;
  }

  function flushHttpInputs(){
    if(LIVE.flushTimer){ clearTimeout(LIVE.flushTimer); LIVE.flushTimer = null; }
    if(LIVE.sendingHttp || !LIVE.pending.length || !LIVE.active) return;
    var batch = LIVE.pending.splice(0, 64);
    LIVE.sendingHttp = true;
    fetch(LIVE_INPUT_PATH, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({events: batch})
    }).then(function(){
      LIVE.sendingHttp = false;
      if(LIVE.pending.length && LIVE.active) flushHttpInputs();
    }).catch(function(){
      LIVE.sendingHttp = false;
      if(LIVE.pending.length && LIVE.active){
        LIVE.flushTimer = setTimeout(flushHttpInputs, 120);
      }
    });
  }

  function sendLiveEvent(ev, urgent){
    if(!LIVE.active) return;
    if(LIVE.transport === 'ws' && LIVE.ws && LIVE.ws.readyState === 1){
      try {
        LIVE.ws.send(JSON.stringify(ev));
        return;
      } catch(e){}
    }
    LIVE.pending.push(ev);
    if(urgent || LIVE.pending.length >= 24){
      flushHttpInputs();
    } else if(!LIVE.flushTimer){
      LIVE.flushTimer = setTimeout(flushHttpInputs, 35);
    }
  }

  function startHttpScreenLoop(sid){
    if(LIVE.httpLoopRunning) return;
    LIVE.transport = 'http';
    LIVE.httpLoopRunning = true;
    updateTransportBadge();
    function step(){
      if(!LIVE.active || LIVE.sessionId !== sid || LIVE.transport !== 'http'){
        LIVE.httpLoopRunning = false;
        return;
      }
      var ac = window.AbortController ? new AbortController() : null;
      LIVE.httpAbort = ac;
      var url = LIVE_SCREEN_PATH + '?since=' + encodeURIComponent(LIVE.seq) + '&wait=1.2';
      fetch(url, {cache: 'no-store', signal: ac ? ac.signal : undefined}).then(function(r){
        if(!LIVE.active || LIVE.sessionId !== sid) { LIVE.httpLoopRunning = false; return; }
        if(r.status === 404){ LIVE.httpLoopRunning = false; return; }
        if(r.status === 204){
          setTimeout(step, 15);
          return;
        }
        if(!r.ok){
          setTimeout(step, 400);
          return;
        }
        var seq = parseInt(r.headers.get('X-Frame-Seq') || '0', 10);
        var fw = parseInt(r.headers.get('X-Frame-W') || '0', 10);
        var fh = parseInt(r.headers.get('X-Frame-H') || '0', 10);
        if(fw > 0 && fh > 0){ LIVE.width = fw; LIVE.height = fh; }
        if(seq > LIVE.seq) LIVE.seq = seq;
        return r.blob().then(function(blob){
          drawFrameBlob(blob);
          setTimeout(step, 15);
        });
      }).catch(function(err){
        if(err && err.name === 'AbortError'){ LIVE.httpLoopRunning = false; return; }
        if(LIVE.active && LIVE.sessionId === sid && LIVE.transport === 'http'){
          setTimeout(step, 450);
        } else {
          LIVE.httpLoopRunning = false;
        }
      });
    }
    step();
  }

  function connectLive(sid, w, h){
    if(LIVE.active && LIVE.sessionId === sid) return;
    disconnectLive();
    LIVE.active = true;
    LIVE.sessionId = sid;
    LIVE.width = w || 1280;
    LIVE.height = h || 800;
    LIVE.seq = 0;
    LIVE.hasFrame = false;
    LIVE.transport = '';
    var canvas = $('liveCanvas');
    if(canvas){ canvas.width = LIVE.width; canvas.height = LIVE.height; }
    var ov = $('liveOverlay');
    if(ov) ov.classList.remove('hide');
    updateTransportBadge();
    bindLiveCanvas();
    var st = $('liveStage');
    if(st && st.scrollIntoView){
      setTimeout(function(){ try { st.scrollIntoView({behavior: 'smooth', block: 'nearest'}); } catch(e){} }, 80);
    }

    if(!window.WebSocket){
      startHttpScreenLoop(sid);
      return;
    }
    var proto = (location.protocol === 'https:') ? 'wss://' : 'ws://';
    var wsUrl = proto + location.host + LIVE_WS_PATH;
    var opened = false;
    var ws = null;
    try {
      ws = new WebSocket(wsUrl);
      ws.binaryType = 'blob';
    } catch(e){
      startHttpScreenLoop(sid);
      return;
    }
    LIVE.ws = ws;
    LIVE.wsTimer = setTimeout(function(){
      if(!opened && LIVE.active && LIVE.sessionId === sid){
        try { ws.close(); } catch(e){}
        LIVE.ws = null;
        startHttpScreenLoop(sid);
      }
    }, 1800);

    ws.onmessage = function(evt){
      if(!LIVE.active || LIVE.sessionId !== sid) return;
      if(typeof evt.data === 'string'){
        try {
          var msg = JSON.parse(evt.data);
          if(msg.type === 'hello'){
            opened = true;
            if(LIVE.wsTimer){ clearTimeout(LIVE.wsTimer); LIVE.wsTimer = null; }
            LIVE.transport = 'ws';
            if(msg.width && msg.height){ LIVE.width = msg.width; LIVE.height = msg.height; }
            updateTransportBadge();
          } else if(msg.type === 'closed'){
            disconnectLive();
          }
        } catch(e){}
        return;
      }
      opened = true;
      if(LIVE.wsTimer){ clearTimeout(LIVE.wsTimer); LIVE.wsTimer = null; }
      if(LIVE.transport !== 'ws'){ LIVE.transport = 'ws'; updateTransportBadge(); }
      drawFrameBlob(evt.data);
    };
    ws.onerror = function(){
      if(LIVE.wsTimer){ clearTimeout(LIVE.wsTimer); LIVE.wsTimer = null; }
      if(LIVE.active && LIVE.sessionId === sid && LIVE.transport !== 'http'){
        try { ws.close(); } catch(e){}
        LIVE.ws = null;
        startHttpScreenLoop(sid);
      }
    };
    ws.onclose = function(){
      if(LIVE.wsTimer){ clearTimeout(LIVE.wsTimer); LIVE.wsTimer = null; }
      if(LIVE.ws === ws) LIVE.ws = null;
      if(LIVE.active && LIVE.sessionId === sid && LIVE.transport !== 'http'){
        startHttpScreenLoop(sid);
      }
    };
  }

  function disconnectLive(){
    LIVE.active = false;
    LIVE.sessionId = '';
    LIVE.transport = '';
    LIVE.dragging = false;
    LIVE.pending = [];
    LIVE.sendingHttp = false;
    if(LIVE.wsTimer){ clearTimeout(LIVE.wsTimer); LIVE.wsTimer = null; }
    if(LIVE.flushTimer){ clearTimeout(LIVE.flushTimer); LIVE.flushTimer = null; }
    if(LIVE.ws){
      try { LIVE.ws.onclose = null; LIVE.ws.onerror = null; LIVE.ws.close(); } catch(e){}
      LIVE.ws = null;
    }
    if(LIVE.httpAbort){
      try { LIVE.httpAbort.abort(); } catch(e){}
      LIVE.httpAbort = null;
    }
    LIVE.httpLoopRunning = false;
    setLiveZoom(false);
    updateTransportBadge();
  }

  function fitZoomCanvas(){
    var canvas = $('liveCanvas'), vp = $('liveViewport');
    if(!canvas || !vp) return;
    if(!LIVE.zoomed){
      canvas.style.width = '';
      canvas.style.height = '';
      return;
    }
    var vw = vp.clientWidth || 1, vh = vp.clientHeight || 1;
    var ratio = (LIVE.width || 1280) / (LIVE.height || 800);
    var w = vw, h = vw / ratio;
    if(h > vh){ h = vh; w = vh * ratio; }
    canvas.style.width = Math.max(1, Math.floor(w)) + 'px';
    canvas.style.height = Math.max(1, Math.floor(h)) + 'px';
  }

  function setLiveZoom(on){
    LIVE.zoomed = !!on;
    var st = $('liveStage'), bd = $('liveBackdrop'), btn = $('liveZoomBtn');
    if(st) st.classList.toggle('live-zoom', LIVE.zoomed);
    if(bd) bd.classList.toggle('on', LIVE.zoomed);
    if(btn) btn.textContent = LIVE.zoomed ? '还原大小' : '放大操作';
    setTimeout(fitZoomCanvas, 0);
  }
  window.addEventListener('resize', fitZoomCanvas);

  function liveCoords(e){
    var canvas = $('liveCanvas');
    var rect = canvas.getBoundingClientRect();
    if(!rect.width || !rect.height) return {x: 0, y: 0};
    var x = Math.round((e.clientX - rect.left) * LIVE.width / rect.width);
    var y = Math.round((e.clientY - rect.top) * LIVE.height / rect.height);
    x = Math.max(0, Math.min(LIVE.width - 1, x));
    y = Math.max(0, Math.min(LIVE.height - 1, y));
    return {x: x, y: y};
  }

  function bindLiveCanvas(){
    if(LIVE.bound) return;
    var vp = $('liveViewport'), canvas = $('liveCanvas');
    if(!vp || !canvas) return;
    LIVE.bound = true;

    vp.addEventListener('contextmenu', function(e){ e.preventDefault(); });
    vp.addEventListener('pointerdown', function(e){
      if(!LIVE.active) return;
      e.preventDefault();
      vp.focus();
      try { vp.setPointerCapture(e.pointerId); } catch(err){}
      var pt = liveCoords(e);
      LIVE.dragging = true;
      LIVE.lastMoveAt = performance.now();
      LIVE.lastDragPt = pt;
      vp.classList.add('dragging');
      sendLiveEvent({
        type: 'mousedown', x: pt.x, y: pt.y,
        button: e.button, buttons: e.buttons || 1,
        clickCount: e.detail || 1,
        ctrlKey: e.ctrlKey, shiftKey: e.shiftKey, altKey: e.altKey, metaKey: e.metaKey
      }, true);
    });
    vp.addEventListener('pointermove', function(e){
      if(!LIVE.active) return;
      var now = performance.now();
      if(LIVE.dragging){
        e.preventDefault();
        var pt = liveCoords(e);
        var elapsed = now - LIVE.lastMoveAt;
        var prev = LIVE.lastDragPt || pt;
        var dist = Math.abs(pt.x - prev.x) + Math.abs(pt.y - prev.y);
        if(elapsed < 8 && dist < 12) return;
        var dt = Math.max(0, Math.min(25, Math.round(elapsed)));
        LIVE.lastMoveAt = now;
        LIVE.lastDragPt = pt;
        sendLiveEvent({
          type: 'mousemove', x: pt.x, y: pt.y,
          buttons: e.buttons || 1, dt: dt
        }, false);
      } else if(now - LIVE.lastHoverAt >= 90){
        LIVE.lastHoverAt = now;
        var pt2 = liveCoords(e);
        sendLiveEvent({type: 'mousemove', x: pt2.x, y: pt2.y, buttons: 0}, false);
      }
    });
    function endDrag(e){
      if(!LIVE.dragging) return;
      e.preventDefault();
      LIVE.dragging = false;
      vp.classList.remove('dragging');
      try { vp.releasePointerCapture(e.pointerId); } catch(err){}
      var pt = liveCoords(e);
      var prev = LIVE.lastDragPt;
      if(!prev || prev.x !== pt.x || prev.y !== pt.y){
        sendLiveEvent({type: 'mousemove', x: pt.x, y: pt.y, buttons: 1, dt: 4}, false);
      }
      LIVE.lastDragPt = null;
      sendLiveEvent({
        type: 'mouseup', x: pt.x, y: pt.y,
        button: e.button, buttons: 0, clickCount: 1
      }, true);
    }
    vp.addEventListener('pointerup', endDrag);
    vp.addEventListener('pointercancel', endDrag);
    vp.addEventListener('wheel', function(e){
      if(!LIVE.active) return;
      e.preventDefault();
      var pt = liveCoords(e);
      sendLiveEvent({type: 'wheel', x: pt.x, y: pt.y, deltaX: e.deltaX, deltaY: e.deltaY}, true);
    }, {passive: false});
    vp.addEventListener('keydown', function(e){
      if(!LIVE.active) return;
      if(e.key === 'Escape' && LIVE.zoomed){ setLiveZoom(false); return; }
      if((e.ctrlKey || e.metaKey) && (e.key === 'v' || e.key === 'V')) return; // 交给 paste 事件
      e.preventDefault();
      if(e.key && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey){
        sendLiveEvent({type: 'text', text: e.key}, true);
      } else if(e.key){
        sendLiveEvent({
          type: 'keydown', key: e.key, code: e.code || '',
          ctrlKey: e.ctrlKey, shiftKey: e.shiftKey, altKey: e.altKey, metaKey: e.metaKey
        }, true);
      }
    });
    vp.addEventListener('keyup', function(e){
      if(!LIVE.active) return;
      if(e.key && (e.key.length > 1 || e.ctrlKey || e.metaKey)){
        sendLiveEvent({
          type: 'keyup', key: e.key, code: e.code || '',
          ctrlKey: e.ctrlKey, shiftKey: e.shiftKey, altKey: e.altKey, metaKey: e.metaKey
        }, true);
      }
    });
    vp.addEventListener('paste', function(e){
      if(!LIVE.active) return;
      var txt = (e.clipboardData && e.clipboardData.getData('text')) || '';
      if(!txt) return;
      e.preventDefault();
      sendLiveEvent({type: 'text', text: txt}, true);
    });
  }

  function liveAction(act){
    if(!LIVE.active) return;
    postJson(LIVE_ACTION_PATH, {action: act}).catch(function(){});
  }

  function sendQuickText(){
    var inp = $('liveQuickText');
    if(!inp || !LIVE.active) return;
    var txt = inp.value || '';
    if(!txt) return;
    sendLiveEvent({type: 'text', text: txt}, true);
    inp.value = '';
  }

  function sendSpecialKey(key){
    if(!LIVE.active) return;
    sendLiveEvent({type: 'keydown', key: key, code: key}, true);
    sendLiveEvent({type: 'keyup', key: key, code: key}, true);
  }

  // ---- 登录流程控制 ----
  function switchTab(t){
    var qr = (t === 'qr');
    $('paneQr').style.display = qr ? '' : 'none';
    $('panePwd').style.display = qr ? 'none' : '';
    $('tabQr').className = qr ? 'active' : '';
    $('tabPwd').className = qr ? '' : 'active';
  }

  function startLogin(overrideKey, overridePortal){
    var key = overrideKey || ($('acc') && $('acc').value) || '';
    var mode = overridePortal || CUR_PORTAL || 'jzt';
    if(!key){ tip('请先选择要登录的账号', 'bad'); return; }
    if($('acc')) $('acc').value = key;
    setPortal(mode, false);
    switchTab('qr');
    disconnectLive();
    renderStage({state:'starting', mode:'qr', account:key, loginType:mode, message:'正在启动浏览器并打开登录页…'});
    post('/api/login/start?account=' + encodeURIComponent(key) + '&login_type=' + encodeURIComponent(mode))
      .then(function(j){
        if(!j.ok){
          renderStage({state:'error', mode:'qr', account:key, loginType:mode, message:'启动失败', error:j.error||''});
          return;
        }
        poll();
      });
  }

  function startPwdLogin(manualOnly){
    var key = ($('acc') && $('acc').value) || '';
    if(!key){ tip('请先选择要登录的账号', 'bad'); return; }
    var u = manualOnly ? '' : (($('pwdUser').value || '').trim());
    var p = manualOnly ? '' : ($('pwdPass').value || '');
    if(!manualOnly && (!u || !p)){
      renderStage({state:'error', mode:'password', account:key, loginType:CUR_PORTAL,
        message:'请填写账号和密码（或点击「直接打开交互浏览器」手动登录）'});
      return;
    }
    $('pwdPass').value = '';
    switchTab('pwd');
    renderStage({state:'starting', mode:'password', account:key, loginType:CUR_PORTAL,
      message: manualOnly ? '正在打开实时交互浏览器…' : '正在启动实时浏览器并填入账号密码…'});
    postJson('/api/login/password', {
      account: key, username: u, password: p,
      interactive: !!manualOnly,
      loginType: CUR_PORTAL
    }).then(function(j){
      if(!j.ok){
        renderStage({state:'error', mode:'password', account:key, loginType:CUR_PORTAL, message:'启动失败', error:j.error||''});
        return;
      }
      poll();
    });
  }

  function cancelLogin(){
    clearTimeout(POLL_TIMER);
    disconnectLive();
    post('/api/login/cancel').then(function(){ poll(); });
  }

  function renderStage(j){
    var st = j.state || 'idle';
    var grid = $('loginGrid');
    var frame = $('qrFrame'), stEl = $('status'), liveStage = $('liveStage'), qrHint = $('qrStageHint');
    var liveOn = !!(j.liveActive && j.liveSessionId);
    updateStageHead(j.account || ($('acc') && $('acc').value), j.loginType || CUR_PORTAL);
    var badge = {
      idle: '<span class="badge b-idle">未开始</span>',
      starting: '<span class="badge b-warn">启动中</span>',
      waiting: '<span class="badge b-warn">' + (j.mode === 'password' ? '登录中' : '等待扫码') + '</span>',
      need_verify: '<span class="badge b-warn">请拖滑块 / 验证</span>',
      logged_in: '<span class="badge b-ok">登录成功</span>',
      timeout: '<span class="badge b-bad">已超时</span>',
      error: '<span class="badge b-bad">出错</span>'
    }[st] || '<span class="badge b-idle">' + esc(st) + '</span>';

    if(stEl){
      stEl.innerHTML = badge + '<span>' + esc(j.message || (st==='idle' ? '请选择账号并开始登录' : ''))
        + (j.error ? (' —— ' + esc(j.error)) : '') + '</span>';
    }
    if(grid) grid.classList.toggle('live-open', liveOn);
    if(liveStage) liveStage.classList.toggle('on', liveOn);
    if(frame) frame.style.display = liveOn ? 'none' : '';
    if(qrHint) qrHint.style.display = liveOn ? 'none' : '';

    if(liveOn){
      var eng = $('liveEngBadge');
      if(eng){
        eng.textContent = j.liveMode === 'xvfb' ? '真Chrome · 虚拟屏'
          : (j.liveMode === 'headed' ? '真Chrome' : '无头Chrome');
      }
      var refillBtn = $('liveRefillBtn');
      if(refillBtn) refillBtn.style.display = j.hasCreds ? '' : 'none';
      connectLive(j.liveSessionId, j.liveWidth || 1280, j.liveHeight || 800);
      return;
    }

    if(LIVE.active) disconnectLive();
    if(!frame) return;
    if(j.hasQr){
      frame.innerHTML = '<img src="/api/login/qr?t=' + Date.now() + '" alt="登录二维码">';
    } else if(st === 'starting' || st === 'waiting' || st === 'need_verify'){
      frame.innerHTML = '<div class="qr-empty"><div class="qr-spin"></div>'
        + esc(j.message || '正在加载…') + '</div>';
    } else if(st === 'logged_in'){
      frame.innerHTML = '<div class="qr-empty" style="color:var(--greenink)">'
        + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" style="color:var(--green)">'
        + '<circle cx="12" cy="12" r="9"/><path d="M8.5 12.5l2.3 2.3 4.8-5.2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
        + '<b>登录成功</b><br>登录态已保存到本地 Profile</div>';
    } else {
      frame.innerHTML = '<div class="qr-empty">'
        + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">'
        + '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/>'
        + '<rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zM19 14h2v2M14 19h2v2M19 19h2v2"/></svg>'
        + '选择账号与通道后，可扫码登录<br>或切到「账号密码登录」直接网页内过滑块</div>';
    }
  }

  var _lastState = '';
  function poll(){
    clearTimeout(POLL_TIMER);
    fetch('/api/login/status').then(function(r){ return r.json(); }).then(function(j){
      renderStage(j);
      if(j.state === 'logged_in' && _lastState !== 'logged_in'){
        loadAccounts();
      }
      _lastState = j.state || '';
      if(j.state === 'waiting' || j.state === 'starting' || j.state === 'need_verify'){
        POLL_TIMER = setTimeout(poll, 2000);
      }
    }).catch(function(){});
  }

  // ---- 事件绑定 ----
  window.switchTab = switchTab;
  window.startLogin = startLogin;
  window.startPwdLogin = startPwdLogin;
  window.cancelLogin = cancelLogin;
  window.liveAction = liveAction;
  window.toggleLiveZoom = function(){ setLiveZoom(!LIVE.zoomed); };
  window.sendQuickText = sendQuickText;
  window.sendSpecialKey = sendSpecialKey;
  window.checkAllLogin = function(){ checkAccounts(''); };
  window.keepNowLogin = keepNowLogin;
  window.LOGIN_UI = {LIVE: LIVE, switchTab: switchTab, startLogin: startLogin, startPwdLogin: startPwdLogin};

  $('acc').addEventListener('change', function(){
    var a = findAcc(this.value);
    if(a) setPortal(a.login_type, false);
  });
  var qt = $('liveQuickText');
  if(qt){
    qt.addEventListener('keydown', function(e){
      if(e.key === 'Enter'){ e.preventDefault(); sendQuickText(); }
    });
  }
  var pwdPassEl = $('pwdPass');
  if(pwdPassEl){
    pwdPassEl.addEventListener('keydown', function(e){
      if(e.key === 'Enter'){ e.preventDefault(); startPwdLogin(false); }
    });
  }
  var pBtns = document.querySelectorAll('.portal-opt');
  for(var i=0;i<pBtns.length;i++){
    pBtns[i].addEventListener('click', function(){
      setPortal(this.getAttribute('data-portal'), true);
    });
  }

  function newAccPurposes(){
    var box = $('newAccPurp');
    if(!box) return ['jzt'];
    var out = [];
    var cbs = box.querySelectorAll('input[type=checkbox]');
    for(var i=0;i<cbs.length;i++){ if(cbs[i].checked) out.push(cbs[i].value); }
    return out;
  }
  function syncNewAccFields(){
    var box = $('newAccPurp');
    if(box){
      var cbs = box.querySelectorAll('input[type=checkbox]');
      for(var i=0;i<cbs.length;i++){
        cbs[i].parentNode.classList.toggle('on', cbs[i].checked);
      }
    }
    var ps = newAccPurposes();
    var hasJzt = ps.indexOf('jzt') >= 0;
    var idEl = $('newAccId'), showWrap = $('newAccShowWrap'), showEl = $('newAccShow');
    if(!hasJzt){
      idEl.style.display = 'none';
      showEl.checked = false;
      showEl.disabled = true;
      showWrap.style.opacity = '.55';
    } else {
      idEl.style.display = '';
      showEl.disabled = false;
      showWrap.style.opacity = '1';
      showEl.checked = ps.indexOf('pop') < 0;
    }
  }
  if($('newAccPurp')) $('newAccPurp').addEventListener('change', syncNewAccFields);
  $('addAccBtn').addEventListener('click', addAccount);
  $('newAccName').addEventListener('keydown', function(e){ if(e.key === 'Enter') addAccount(); });

  var fChips = document.querySelectorAll('.fchip');
  for(var k=0;k<fChips.length;k++){
    fChips[k].addEventListener('click', function(){
      FILTER = this.getAttribute('data-filter') || 'all';
      for(var m=0;m<fChips.length;m++) fChips[m].classList.toggle('on', fChips[m] === this);
      renderTable();
    });
  }

  $('accBody').addEventListener('click', function(e){
    var b = e.target.closest('button[data-act]');
    if(!b) return;
    var key = b.getAttribute('data-key');
    var act = b.getAttribute('data-act');
    if(act === 'login'){
      var a = findAcc(key);
      window.scrollTo({top: 0, behavior: 'smooth'});
      startLogin(key, a ? a.login_type : 'jzt');
    } else if(act === 'rename') renameAccount(key);
    else if(act === 'delete') delAccount(key);
    else if(act === 'detect') detectId(key);
    else if(act === 'check') checkAccounts(key);
    else if(act === 'setmain') setMainAccount(key);
    else if(act === 'up' || act === 'down') moveAccount(key, act);
  });

  $('accBody').addEventListener('change', function(e){
    var el = e.target;
    var act = el.getAttribute('data-act');
    var key = el.getAttribute('data-key');
    if(!act || !key) return;
    if(act === 'toggle-show'){
      var on = !!el.checked;
      var a = findAcc(key);
      updateAccount(key, {show_in_reports: on},
        '「' + (a ? a.label : key) + '」已设为' + (on ? '在控制台与报表中展示' : '不在控制台与报表中展示'));
    } else if(act === 'purpose'){
      var box = el.closest('.purp-row');
      var ps = [];
      if(box){
        var cbs = box.querySelectorAll('input[data-act="purpose"]');
        for(var i=0;i<cbs.length;i++){
          if(cbs[i].checked) ps.push(cbs[i].getAttribute('data-purpose'));
        }
      }
      if(!ps.length){
        tip('账号用途至少保留一个', 'bad');
        el.checked = true;
        return;
      }
      var a3 = findAcc(key);
      var plbl = ps.map(function(p){ return PURP_LBL[p] || p; }).join('+');
      updateAccount(key, {purposes: ps},
        '「' + (a3 ? a3.label : key) + '」用途已更新为「' + plbl + '」');
    }
  });

  syncNewAccFields();
  loadAccounts(INIT_ACC);
  poll();
  setInterval(function(){ if(!document.hidden) loadAccounts(); }, 30000);
})();
"""


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    acc = request.query_params.get("account") or settings.MAIN_ACCOUNT
    opts = "".join(
        f'<option value="{_e(a["key"])}"{" selected" if a["key"] == acc else ""}>'
        f'{_e(a.get("label"))} · {_e(settings.account_purposes_label(a))}'
        f'</option>'
        for a in settings.ACCOUNTS
    )
    total_cnt = len(settings.ACCOUNTS)
    shown_cnt = len(settings.ad_accounts())
    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>账号登录与管理</title><style>{LOGIN_CSS}</style></head><body>
{report2.navtop("/login")}
<header class="top"><div class="wrap pagehead">
  <div class="pagehead-row">
    <div>
      <div class="eyebrow">{report2.SPIKE_SVG}账号与登录中心</div>
      <h1>账号登录与报表展示配置</h1>
      <div class="metaline">
        <span>登录态写入 <code>{_e(settings.AUTH_DIR)}</code></span><span class="dot"></span>
        <span>容器重启后依然有效</span><span class="dot"></span>
        <span>支持京准通商家 / POP 订单店 / 普通京东（京东联盟）分别登录，同一账号可同时选多个用途</span>
      </div>
      <div class="stat-pills">
        <span class="stat-pill"><i style="background:var(--primary)"></i>全部账号 <b id="statTotal">{total_cnt}</b></span>
        <span class="stat-pill"><i style="background:var(--green)"></i>控制台/报表展示 <b id="statShown">{shown_cnt}</b></span>
        <span class="stat-pill"><i style="background:var(--teal)"></i>已确认登录 <b id="statLogged">0</b></span>
      </div>
    </div>
    <div class="pagehead-acts">
      <button class="btn sec" onclick="checkAllLogin()">检查全部登录态</button>
      <a class="btn ghost" href="/">← 返回控制台</a>
    </div>
  </div>
</div></header>

<div class="wrap loginwrap">
<div class="card">
  <div class="login-grid" id="loginGrid">
    <div>
      <label class="field-lbl" for="acc">1. 选择要登录的账号</label>
      <div style="margin-bottom:14px">
        <select id="acc" class="sel-lg">{opts}</select>
      </div>

      <span class="field-lbl">2. 登录通道（自动跟随账号类型，也可手动切换）</span>
      <div class="portal-row">
        <button type="button" class="portal-opt on" data-portal="jzt">
          <span class="pt-title">京准通 / 商家</span>
          <span class="pt-sub">京麦商家登录 · 广告与商智</span>
        </button>
        <button type="button" class="portal-opt" data-portal="pop">
          <span class="pt-title">POP 商家后台</span>
          <span class="pt-sub">商家订单页 · 不要求京准通</span>
        </button>
        <button type="button" class="portal-opt" data-portal="union">
          <span class="pt-title">普通京东 / 联盟</span>
          <span class="pt-sub">passport.jd.com · 京东联盟</span>
        </button>
      </div>
      <div id="portalHint" class="hint" style="margin:-6px 0 14px"></div>

      <div class="tabs">
        <button id="tabQr" class="active" onclick="switchTab('qr')">手机扫码登录</button>
        <button id="tabPwd" onclick="switchTab('pwd')">账号密码登录（网页内过滑块）</button>
      </div>

      <div id="paneQr">
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
          <button class="btn" onclick="startLogin()">生成登录二维码</button>
          <button class="btn sec" onclick="cancelLogin()">取消</button>
        </div>
      </div>

      <div id="panePwd" style="display:none">
        <p class="hint" style="margin-top:0">账号密码仅在内存中用于自动填表，<b>不落盘、不写日志</b>。容器内会拉起真实 Chrome 并将画面实时投到网页中，遇到滑块或短信验证时直接用鼠标拖拽或键盘输入即可（兼容 nginx HTTP 反代）。</p>
        <div class="pwd-row">
          <input id="pwdUser" autocomplete="off" placeholder="京东 / 京麦账号、手机号或邮箱">
          <input id="pwdPass" type="password" autocomplete="off" placeholder="密码">
        </div>
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
          <button class="btn" onclick="startPwdLogin(false)">账号密码登录</button>
          <button class="btn sec" onclick="startPwdLogin(true)" title="不自动填表，直接把浏览器画面投到网页里手动输入登录">直接打开交互浏览器</button>
          <button class="btn ghost" onclick="cancelLogin()">取消</button>
        </div>
      </div>
    </div>

    <div class="qr-stage">
      <div class="qr-stage-head" id="qrStageHead"></div>
      <div class="qr-frame" id="qrFrame"></div>
      <div class="live-backdrop" id="liveBackdrop" onclick="toggleLiveZoom()"></div>
      <div class="live-stage" id="liveStage">
        <div class="live-bar">
          <div class="live-bar-l">
            <span class="badge b-warn" id="liveNetBadge">连接画面中…</span>
            <span class="badge b-idle" id="liveEngBadge">真Chrome · 虚拟屏</span>
          </div>
          <div class="live-bar-r">
            <button type="button" class="btn ghost mini" id="liveRefillBtn" onclick="liveAction('refill')">重新填表</button>
            <button type="button" class="btn ghost mini" onclick="liveAction('switch_pwd')">切密码框</button>
            <button type="button" class="btn ghost mini" onclick="liveAction('reload')">刷新页面</button>
            <button type="button" class="btn sec mini" id="liveZoomBtn" onclick="toggleLiveZoom()">放大操作</button>
            <button type="button" class="btn danger mini" onclick="cancelLogin()">结束</button>
          </div>
        </div>
        <div class="live-viewport" id="liveViewport" tabindex="0" title="点击聚焦输入，按住鼠标拖动滑块">
          <canvas id="liveCanvas" width="1280" height="800"></canvas>
          <div class="live-overlay" id="liveOverlay">
            <div class="qr-spin"></div>
            <span>正在加载远程浏览器实时画面…</span>
          </div>
        </div>
        <div class="live-keybar">
          <span class="live-keybar-tip">直接点击画面输入、按住鼠标拖滑块；粘贴短信码可用右侧发送框</span>
          <div class="live-keybar-in">
            <input id="liveQuickText" autocomplete="off" placeholder="输入或粘贴短信验证码后回车发送">
            <button type="button" class="btn sec mini" onclick="sendQuickText()">发送</button>
            <button type="button" class="btn ghost mini" onclick="sendSpecialKey('Enter')">回车</button>
            <button type="button" class="btn ghost mini" onclick="sendSpecialKey('Backspace')">退格</button>
          </div>
        </div>
      </div>
      <div class="qr-status" id="status"><span class="badge b-idle">未开始</span><span>请选择账号并开始登录</span></div>
      <div class="hint" id="qrStageHint" style="margin:8px 0 0;font-size:11.5px">每个账号独立浏览器 Profile · 二维码每 20 秒自动刷新</div>
    </div>
  </div>
</div>

<div class="card">
  <div class="sec-head">
    <h2>账号管理与报表展示 <span class="tagline" id="tblCounter">控制台/报表展示 {shown_cnt} / {total_cnt}</span></h2>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span class="keep-pill off" id="loginKeepPill"><i></i>保活：—</span>
      <button type="button" class="btn ghost mini" id="loginKeepBtn" onclick="keepNowLogin()">立即保活</button>
      <div class="filter-chips">
        <button type="button" class="fchip on" data-filter="all">全部</button>
        <button type="button" class="fchip" data-filter="shown">控制台展示中</button>
        <button type="button" class="fchip" data-filter="hidden">已隐藏</button>
      </div>
      <button type="button" class="btn sec mini" onclick="checkAllLogin()">检查全部登录态</button>
    </div>
  </div>
  <p class="hint" style="margin-top:0">
    在这里可以自定义每个账号的<b>用途（可多选）</b>与<b>控制台/报表展示开关</b>（实时写回 <code>config/accounts.json</code>）。
    同一账号可同时勾选多个用途（例如「沛沛佳pop」同时用作 <b>POP 订单店 + 京东联盟</b>）：登录态共用同一个浏览器 Profile，
    检查登录态/保活时只需额外访问各用途对应页面即可。
    暂未开广告的店铺（如蛇吞象蔬菜、沛沛佳pop）关闭「控制台/报表展示」后，将不会出现在控制台和各广告报表中，也不参与夜间广告抓取；以后开广告时随时再打开即可。
  </p>

  <div class="add-bar">
    <input id="newAccName" placeholder="账号名称，例如「ZJD京东联盟」或「梓云茶2店」" style="width:250px;max-width:100%">
    <span class="purp-row" id="newAccPurp" title="账号用途（可多选，至少选一个）">
      <label class="purp-chk on"><input type="checkbox" value="jzt" checked>京准通</label>
      <label class="purp-chk"><input type="checkbox" value="pop">POP订单店</label>
      <label class="purp-chk"><input type="checkbox" value="union">京东联盟</label>
    </span>
    <input id="newAccId" placeholder="京准通账户ID（可留空）" inputmode="numeric" style="width:175px">
    <label class="add-chk" id="newAccShowWrap">
      <input type="checkbox" id="newAccShow" checked> 在控制台与报表展示
    </label>
    <button class="btn" id="addAccBtn">添加账号</button>
  </div>

  <div class="tblwrap" style="max-height:none">
    <table><thead><tr>
      <th class="l noSort">账号</th>
      <th class="l noSort">用途（可多选） / 登录通道</th>
      <th class="l noSort">控制台 / 报表展示</th>
      <th class="n noSort">账户ID</th>
      <th class="l noSort">登录态</th>
      <th class="n noSort">操作</th>
    </tr></thead><tbody id="accBody">
      <tr><td colspan="6" class="l">加载中…</td></tr>
    </tbody></table>
  </div>
  <div class="toast-line" id="accMsg"></div>

  <div class="legend-grid">
    <div class="legend-item">
      <b>京准通商家（广告 + 商智）</b>
      走京麦商家通道登录；打开「控制台/报表展示」后会出现在控制台、区间报表、月度利润、SKU 前台价、团长活动与夜间自动抓取中；暂未投广告的店直接关闭开关即可隐藏。
    </div>
    <div class="legend-item">
      <b>POP 订单店</b>
      走商家后台订单页登录，供「pop店订单」页拉取订单；默认不在广告控制台和报表中展示，若后续投放广告可随时打开展示开关。
    </div>
    <div class="legend-item">
      <b>普通京东 / 京东联盟</b>
      走京东个人通用登录页（<code>passport.jd.com</code> → <code>union.jd.com</code>），无需商家或京准通权限，手机京东 App 直接扫码即可，不混入广告报表。
      <br>多个用途可同时勾选：登录态在同一个 Profile 共享，检查/保活会自动访问各用途页面（如 POP 订单页 + 联盟总览页）。
    </div>
  </div>
</div>
</div>
<script>window.LOGIN_INIT_ACC = {json.dumps(acc, ensure_ascii=False)};</script>
<script>{LOGIN_ACC_JS}</script>
</body></html>""")


@app.post("/api/login/start")
def api_login_start(account: str | None = None, login_type: str | None = None):
    ok = _login.start(account, replace=True, login_type=login_type)
    return {"ok": ok, "error": None if ok else "已有登录流程在进行"}


@app.post("/api/login/password")
async def api_login_password(request: Request):
    """账号密码 / 交互式浏览器登录。凭据仅在内存中传递，不落盘、不写日志。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "请求格式错误"}
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    interactive = bool(body.get("interactive", False))
    if not interactive and (not username or not password):
        return {"ok": False, "error": "账号和密码不能为空（或点击「直接打开交互浏览器」手动登录）"}
    ok = _login.start_password(
        (body.get("account") or "").strip() or None,
        username, password,
        show_window=True,
        replace=True,
        login_type=(body.get("loginType") or body.get("login_type") or "").strip() or None,
    )
    return {"ok": ok, "error": None if ok else "已有登录流程在进行"}


@app.post("/api/login/check")
def api_login_check(account: str | None = None, force: int = 0):
    """检查落盘登录态是否仍然有效（按账号类型分别校验京准通 / POP / 京东联盟）。"""
    ok = _login.start_check(account, force=bool(force))
    return {"ok": ok, "error": None if ok else "检查正在进行中"}


@app.get("/api/login/accounts")
def api_login_accounts():
    """各账号的落盘登录态快照（整合自动保活 / 手动检查 / 刚登录结果）。"""
    snap = _login.accounts_snapshot()
    states = snap.get("accounts") or {}
    now = time.time()
    ordered = []
    seen = set()
    for a in settings.ACCOUNTS:
        k = a["key"]
        v = states.get(k) or {}
        at = float(v.get("at") or 0.0)
        interval = _login._account_keepalive_interval(a)
        stale = bool(at > 0 and (now - at) > max(interval * 2.5, 3600))
        prof = Path(a.get("user_data_dir") or "")
        ordered.append({
            "key": k,
            "label": a.get("label") or k,
            "state": v.get("state") or "unknown",
            "message": v.get("message") or "",
            "at": at,
            "source": v.get("source") or "",
            "stale": stale,
            "keepaliveIntervalSec": interval,
            "profileExists": bool(prof and prof.exists()),
            "loginType": settings.account_login_type(a),
            "purposes": settings.account_purposes(a),
            "showInReports": settings.is_report_account(a),
        })
        seen.add(k)
    snap["accounts"] = ordered
    snap["keepalive"] = _login.keepalive_snapshot()
    return {"ok": True, **snap}


# ---------------------------------------------------------------- 账号管理
def _account_state_map() -> dict:
    try:
        snap = _login.accounts_snapshot()
    except Exception:  # noqa: BLE001
        return {}
    raw = snap.get("accounts") or {}
    if isinstance(raw, list):
        raw = {x.get("key"): x for x in raw}
    return raw


def _serialize_account(a: dict, states: dict | None = None) -> dict:
    st = (states or {}).get(a["key"]) or {}
    prof = Path(a.get("user_data_dir") or "")
    lt = settings.account_login_type(a)
    ps = settings.account_purposes(a)
    at = float(st.get("at") or 0.0)
    interval = _login._account_keepalive_interval(a)
    stale = bool(at > 0 and (time.time() - at) > max(interval * 2.5, 3600))
    return {
        "key": a["key"],
        "label": a.get("label") or a["key"],
        "account_id": int(a.get("account_id") or 0) if "jzt" in ps else 0,
        "login_type": lt,
        "loginTypeLabel": settings.LOGIN_TYPE_LABELS.get(lt, lt),
        "purposes": ps,
        "purposesLabel": settings.account_purposes_label(a),
        "orders_only": settings.is_order_account(a),
        "show_in_reports": settings.is_report_account(a),
        "isMain": a["key"] == settings.MAIN_ACCOUNT,
        "profileExists": bool(prof and prof.exists()),
        "state": st.get("state") or "unknown",
        "message": st.get("message") or "",
        "at": at,
        "source": st.get("source") or "",
        "stale": stale,
        "keepaliveIntervalSec": interval,
    }


@app.get("/api/accounts")
def api_accounts():
    """账号列表（含登录态快照、保活状态、账号类型、控制台报表展示开关），供登录页表格使用。"""
    snap = _login.accounts_snapshot()
    states = _account_state_map()
    out = [_serialize_account(a, states) for a in settings.ACCOUNTS]
    return {"ok": True, "accounts": out, "main": settings.MAIN_ACCOUNT,
            "checkState": snap.get("checkState") or "idle",
            "checkMessage": snap.get("message") or "",
            "keepalive": _login.keepalive_snapshot(),
            "file": str(settings.ACCOUNTS_FILE)}


@app.post("/api/accounts/add")
async def api_accounts_add(request: Request, name: str = "", account_id: str = "",
                           key: str = "", login_type: str = "", show_in_reports: str = "",
                           purposes: str = ""):
    """新增账号（同时支持 query 参数和 JSON body；只写配置，profile 在登录后生成）。"""
    body = {}
    if "application/json" in (request.headers.get("content-type") or "").lower():
        try:
            raw = await request.json()
            if isinstance(raw, dict):
                body = raw
        except Exception:  # noqa: BLE001
            body = {}
    nm = str(body.get("name") or body.get("label") or name or "").strip()
    ky = str(body.get("key") or key or "").strip()
    lt = str(body.get("login_type") or body.get("loginType") or login_type or "jzt").strip().lower()
    raw_ps = body.get("purposes", body.get("purposesList", purposes))
    ps_arg: list[str] | None = None
    if raw_ps is not None and raw_ps != "":
        ps_arg = list(raw_ps) if isinstance(raw_ps, (list, tuple)) else [raw_ps]
    raw_aid = body.get("account_id", body.get("accountId", account_id))
    try:
        aid = int(str(raw_aid if raw_aid is not None else "").strip() or 0)
    except ValueError:
        return {"ok": False, "error": "账户ID 只能是数字"}
    raw_show = body.get("show_in_reports", body.get("showInReports", show_in_reports))
    show: bool | None = None
    if isinstance(raw_show, bool):
        show = raw_show
    elif str(raw_show or "").strip() != "":
        show = str(raw_show).strip().lower() in ("1", "true", "yes", "on")
    try:
        acc = settings.add_account(nm, aid, ky or None, login_type=lt,
                                   show_in_reports=show, purposes=ps_arg)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "account": _serialize_account(acc)}


@app.post("/api/accounts/update")
async def api_accounts_update(request: Request, key: str = ""):
    """更新账号配置（名称 / 账号类型 / 控制台报表展示开关 / 账户ID），立即写回 config/accounts.json。"""
    body = {}
    if "application/json" in (request.headers.get("content-type") or "").lower():
        try:
            raw = await request.json()
            if isinstance(raw, dict):
                body = raw
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "请求格式错误"}
    q = request.query_params
    acc_key = str(body.get("key") or key or q.get("key") or "").strip()
    if not acc_key:
        return {"ok": False, "error": "缺少账号 key"}
    label = body.get("label", body.get("name", q.get("label", q.get("name"))))
    lt = body.get("login_type", body.get("loginType", q.get("login_type")))
    raw_ps = body.get("purposes", body.get("purposesList", q.get("purposes")))
    ps_arg: list[str] | None = None
    if raw_ps is not None and raw_ps != "":
        ps_arg = list(raw_ps) if isinstance(raw_ps, (list, tuple)) else [raw_ps]
    raw_show = body.get("show_in_reports", body.get("showInReports", q.get("show_in_reports")))
    show: bool | None = None
    if raw_show is not None and raw_show != "":
        show = raw_show if isinstance(raw_show, bool) else (
            str(raw_show).strip().lower() in ("1", "true", "yes", "on")
        )
    raw_aid = body.get("account_id", body.get("accountId", q.get("account_id")))
    aid: int | None = None
    if raw_aid is not None and str(raw_aid).strip() != "":
        try:
            aid = int(str(raw_aid).strip())
        except ValueError:
            return {"ok": False, "error": "账户ID 只能是数字"}
    try:
        acc = settings.update_account(
            acc_key,
            label=(str(label) if label is not None else None),
            login_type=(str(lt) if lt is not None else None),
            show_in_reports=show,
            account_id=aid,
            purposes=ps_arg,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "account": _serialize_account(acc, _account_state_map())}


@app.post("/api/accounts/rename")
def api_accounts_rename(key: str = "", name: str = ""):
    try:
        acc = settings.rename_account(key, name)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "account": _serialize_account(acc)}


@app.post("/api/accounts/move")
def api_accounts_move(key: str = "", dir: str = "up"):
    """调整账号显示顺序（up/down）：写回 accounts.json，控制台与各页下拉框同步。

    只改顺序，不改主账号：主账号由 accounts.json 的 `main: true` 显式记录。
    """
    if dir not in ("up", "down"):
        return {"ok": False, "error": "dir 只能是 up 或 down"}
    try:
        accs = settings.move_account(key, dir)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "main": settings.MAIN_ACCOUNT,
            "accounts": [{"key": a["key"], "label": a.get("label") or a["key"]} for a in accs]}


@app.post("/api/accounts/setmain")
def api_accounts_setmain(key: str = ""):
    """把某个账号设为「主账号」（之后调整顺序不会改变它）。"""
    try:
        acc = settings.set_main_account(key)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "account": {"key": acc["key"], "label": acc.get("label") or acc["key"]},
            "main": settings.MAIN_ACCOUNT}


@app.post("/api/accounts/delete")
def api_accounts_delete(key: str = "", remove_profile: int = 0):
    """删除账号；remove_profile=1 时连浏览器 Profile 一起删。"""
    snap = _login.snapshot()
    if snap.get("account") == key and snap.get("state") in ("starting", "waiting", "need_verify"):
        return {"ok": False, "error": "该账号正在登录中，先取消登录再删除"}
    try:
        settings.delete_account(key)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    _login.forget_account(key)

    removed = False
    if remove_profile:
        # 账号已从列表移除，按默认规则推算 profile 目录
        prof = Path(settings.default_profile_dir(key))
        auth = Path(settings.AUTH_DIR).resolve()
        try:
            target = prof.resolve()
            if target != auth and str(target).startswith(str(auth) + os.sep) and target.exists():
                import shutil
                shutil.rmtree(target, ignore_errors=True)
                removed = True
        except Exception:  # noqa: BLE001
            removed = False
    return {"ok": True, "key": key, "profileRemoved": removed}


@app.post("/api/accounts/detect")
def api_accounts_detect(account: str = ""):
    """用该账号已登录的 Profile 查一次 logininfo，回填京准通账户ID。"""
    key = account or settings.MAIN_ACCOUNT
    acc = next((a for a in settings.ACCOUNTS if a["key"] == key), None)
    if acc is None:
        return {"ok": False, "error": "账号不存在"}
    if not settings.has_purpose(acc, "jzt"):
        return {"ok": False, "error": "该账号没有京准通商家用途，无法识别京准通账户ID"}
    lock = _login._profile_lock
    if not lock.acquire(account=key, timeout=90, name="detect-id"):
        return {"ok": False, "error": lock.busy_reason(key)}
    pw = ctx = None
    try:
        from .browser import launch_persistent as _launch, login_info, session_ok as _ok
        pw, ctx = _launch(headless=True, account=key)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(config.JZT_HOME, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        if not _ok(page):
            return {"ok": False, "error": "该账号登录态已失效，请重新扫码登录"}
        info = login_info(page) or {}
        aid = int(info.get("userId") or 0)
        if aid <= 0:
            return {"ok": False, "error": "接口没返回账户ID（可能是子账号）"}
        settings.set_account_id(key, aid)
        return {"ok": True, "accountId": aid, "pin": info.get("pin") or ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        try:
            ctx and ctx.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            pw and pw.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            lock.release(key)
        except Exception:  # noqa: BLE001
            pass


@app.get("/api/login/keepalive")
def api_login_keepalive():
    """登录态保活状态（每 N 分钟自动续一次会话）。"""
    return {"ok": True, **_login.keepalive_snapshot()}


@app.post("/api/login/keepalive/start")
def api_login_keepalive_start():
    ok = _login.start_keepalive()
    return {"ok": ok, "error": None if ok else "保活已在运行或已关闭"}


@app.post("/api/login/keepalive/stop")
def api_login_keepalive_stop():
    _login.stop_keepalive()
    return {"ok": True}


@app.post("/api/login/keepalive/now")
def api_login_keepalive_now():
    """立刻续一次（不想等下一个周期时用），同步执行、可能耗时数十秒。"""
    n = _login._keepalive_once(force=True)
    with _login._lock:
        _login.keep_last_at = time.time()
        _login.keep_message = f"手动续期：{n} 个账号会话有效"
        if _login.check_state != "checking":
            _login.check_message = f"手动续期已确认：{n}/{len(settings.ACCOUNTS)} 个账号在线"
            _login.check_updated_at = _login.keep_last_at
    _login._save_status_cache()
    return {"ok": True, "alive": n, **_login.keepalive_snapshot()}


@app.post("/api/login/export-state")
def api_login_export_state():
    """把 Profile 的登录态导出成 storage_state（统一凭据源，方案 B）。"""
    return {"ok": True, "result": _login.export_state_from_profiles()}


@app.post("/api/login/cancel")
def api_login_cancel():
    _login.cancel()
    return {"ok": True}


@app.get("/api/login/status")
def api_login_status():
    return _login.snapshot()


@app.get("/api/login/qr")
def api_login_qr():
    png = _login.qr_png
    if not png:
        return Response(status_code=404)
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/login/screen")
async def api_login_screen(since: int = 0, wait: float = 1.2):
    """交互式登录实时画面（HTTP 长轮询 JPEG，专为 nginx HTTP 反代零配置兜底）。"""
    frame, seq, w, h, active = await asyncio.to_thread(_login.wait_live_frame, since, wait)
    hdrs = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    if not active:
        return Response(status_code=404, headers=hdrs)
    if frame is None or seq <= since:
        return Response(status_code=204, headers=hdrs)
    hdrs.update({"X-Frame-Seq": str(seq), "X-Frame-W": str(w), "X-Frame-H": str(h)})
    return Response(content=frame, media_type="image/jpeg", headers=hdrs)


@app.post("/api/login/input")
async def api_login_input(request: Request):
    """接收前端鼠标拖拽/点击/滚轮/键盘事件并转发给容器内 Chromium。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "请求格式错误"}, status_code=400)
    events = body.get("events") if isinstance(body, dict) and "events" in body else body
    if not isinstance(events, (list, dict)):
        return JSONResponse({"ok": False, "error": "无效的事件数据"}, status_code=400)
    snap = _login.snapshot()
    if not snap.get("liveActive"):
        return JSONResponse({"ok": False, "error": "当前没有活跃的交互登录会话"}, status_code=409)
    n = _login.enqueue_live_input(events)
    return {"ok": True, "queued": n}


@app.post("/api/login/action")
async def api_login_action(request: Request):
    """交互式登录快捷指令：reload（刷新）/ refill（重填账号密码）/ switch_pwd（切到密码登录）。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    act = str((body or {}).get("action") or "").strip().lower()
    if not _login.snapshot().get("liveActive"):
        return JSONResponse({"ok": False, "error": "当前没有活跃的交互登录会话"}, status_code=409)
    ok = _login.trigger_live_action(act)
    return {"ok": ok, "error": None if ok else "不支持的操作"}


@app.websocket("/api/login/live")
async def ws_login_live(websocket: WebSocket):
    """交互式登录 WebSocket 实时通道（nginx 未配 WS 转发时前端自动切回 HTTP 长轮询）。"""
    await websocket.accept()
    snap = _login.snapshot()
    if not snap.get("liveActive"):
        try:
            await websocket.send_json({"type": "closed", "reason": "inactive"})
            await websocket.close(code=1000)
        except Exception:  # noqa: BLE001
            pass
        return

    await websocket.send_json({
        "type": "hello",
        "width": snap.get("liveWidth") or login_live.LIVE_WIDTH,
        "height": snap.get("liveHeight") or login_live.LIVE_HEIGHT,
        "sessionId": snap.get("liveSessionId") or "",
        "mode": snap.get("liveMode") or "",
    })
    stop_ev = asyncio.Event()

    async def _sender():
        last_seq = 0
        try:
            while not stop_ev.is_set():
                frame, seq, _w, _h, active = await asyncio.to_thread(
                    _login.wait_live_frame, last_seq, 1.0)
                if not active:
                    try:
                        await websocket.send_json({"type": "closed", "reason": "done"})
                    except Exception:  # noqa: BLE001
                        pass
                    stop_ev.set()
                    return
                if frame is not None and seq > last_seq:
                    last_seq = seq
                    await websocket.send_bytes(frame)
        except Exception:  # noqa: BLE001
            stop_ev.set()

    async def _receiver():
        try:
            while not stop_ev.is_set():
                msg = await websocket.receive_json()
                if not isinstance(msg, dict):
                    continue
                if msg.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
                    continue
                events = msg.get("events") if "events" in msg else msg
                _login.enqueue_live_input(events)
        except WebSocketDisconnect:
            stop_ev.set()
        except Exception:  # noqa: BLE001
            stop_ev.set()

    send_task = asyncio.create_task(_sender())
    recv_task = asyncio.create_task(_receiver())
    try:
        done, pending = await asyncio.wait(
            {send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED)
        stop_ev.set()
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.gather(*done, return_exceptions=True)
    finally:
        try:
            await websocket.close()
        except Exception:  # noqa: BLE001
            pass


# ================================================================ 调度
def _activity_nightly():
    """凌晨团长活动增量抓取：仅拉取新增报名日志 + 未冻结/未缓存的效果与订单明细。

    与按天抓取共用同一把抓取锁 / 同一个浏览器 Profile，所以必须在主抓取
    释放之后再跑（activity.run 会阻塞等锁，最长 1 小时）。
    """
    try:
        today = _today()
        _log_progress("团长活动：开始增量同步报名日志与效果数据")
        res = activity.run(accounts=activity.configured_accounts(), start=None,
                           end=today.isoformat(), perf_days=settings.REFRESH_DAYS,
                           log=_log_progress, force=False)
        total = sum(v.get("signups", 0) for v in (res.get("accounts") or {}).values())
        skipped = sum(v.get("orderSkipped", 0) for v in (res.get("accounts") or {}).values())
        _log_progress(f"团长活动：完成，解析报名 {total} 条（订单缓存跳过 {skipped} 天）")
    except Exception as exc:  # noqa: BLE001
        _log_progress(f"团长活动抓取失败：{type(exc).__name__}: {exc}")


def _activity_perf_morning():
    """白天补抓最近 2 天的团长诊断：凌晨 01:00 抓 D-1 仍是空包，早上才有数。"""
    try:
        _log_progress("团长诊断：补抓最近 2 天（出单团长 / 商品效果）")
        res = activity.refresh_recent_perf(days=2, log=_log_progress)
        filled = sum(v.get("filled", 0) for v in (res.get("accounts") or {}).values())
        _log_progress(f"团长诊断补抓完成：写入 {filled} 天")
    except Exception as exc:  # noqa: BLE001
        _log_progress(f"团长诊断补抓失败：{type(exc).__name__}: {exc}")


def _activity_fresh(hours: int = 6) -> bool:
    """全部已配置抓取的账号都在最近 N 小时内抓过，就不再重复跑（容器频繁重启时省时间）。"""
    now = settings.now().replace(tzinfo=None)
    accs = activity.configured_accounts()
    for a in accs:
        st = activity._read(activity.acct_dir(a["key"]) / "state.json", {})
        last = st.get("lastRun")
        if not last:
            return False
        try:
            if (now - dt.datetime.fromisoformat(last)).total_seconds() > hours * 3600:
                return False
        except ValueError:
            return False
    # 还要确认「昨天」的订单明细在：夜间任务偶尔会被抓取锁/重启打断，
    # 只按 lastRun 判断会漏掉整天的数据。
    yday = (settings.today() - dt.timedelta(days=1)).isoformat()
    for a in accs:
        od = activity.acct_dir(a["key"]) / "orders"
        if od.is_dir() and not (od / f"{yday}.json").exists():
            return False
        if settings.CPS_DAYS_ENABLED and not activity.cps_day_good(a["key"], yday):
            return False
    return True


_ACT_SPAWN_AT = {"t": 0.0}


def _spawn_activity_nightly() -> None:
    if activity.runtime_status().get("active"):
        return
    if _activity_fresh():
        # 不用 _log_progress：它会覆盖「当前抓取进度」，主抓取还在跑时容易误导
        print("[activity] 最近已抓过，跳过", flush=True)
        return
    # 启动补跑与定时调度可能在同一分钟内各调一次，只允许安排一个线程去等锁
    if time.time() - _ACT_SPAWN_AT["t"] < 7200:
        return
    _ACT_SPAWN_AT["t"] = time.time()
    threading.Thread(target=_activity_nightly, name="activity-nightly", daemon=True).start()


_POP_SPAWN_AT = {"t": 0.0}


def _pop_orders_nightly() -> None:
    """POP 店订单：夜间回刷最近 N 天（首次自动补更早的历史）。"""
    try:
        days = pop_orders.recent_days()
        res = pop_orders.start(days, log=_log_progress)
        _log_progress(f"POP 店订单：{'开始抓取 ' + str(len(days)) + ' 天' if res.get('ok') else res.get('error')}")
    except Exception as exc:  # noqa: BLE001
        _log_progress(f"POP 店订单抓取失败：{type(exc).__name__}: {exc}")


def _pop_orders_scheduled(label: str) -> None:
    """POP 店订单：按定时任务拉取昨天与今天（最近 2 天），不受 10 小时防重限制。"""
    if not settings.POP_ORDER_ENABLED or not settings.order_accounts():
        return
    if pop_orders.status().get("running"):
        _log_progress(f"POP 店订单 {label} 定时拉取：已有抓取在运行，本次跳过")
        return
    try:
        end = ds.today()
        start = end - dt.timedelta(days=1)
        days = ds.day_span(start.isoformat(), end.isoformat())
        res = pop_orders.start(days, log=_log_progress)
        _log_progress(
            f"POP 店订单定时拉取（{label}）："
            f"{'开始抓取 ' + ' / '.join(days) if res.get('ok') else res.get('error')}"
        )
    except Exception as exc:  # noqa: BLE001
        _log_progress(f"POP 店订单定时拉取（{label}）失败：{type(exc).__name__}: {exc}")


def _pop_orders_morning() -> None:
    """POP 店订单：每天早上自动拉取昨天与今天，方便核对库存。"""
    _pop_orders_scheduled(f"{settings.POP_ORDER_MORNING_HOUR:02d}:{settings.POP_ORDER_MORNING_MINUTE:02d}")


def _pop_orders_cutoff() -> None:
    """POP 店订单：每天 15:59 截单前自动拉取昨天与今天（最近 2 天），不受 10 小时防重限制。"""
    _pop_orders_scheduled(f"{settings.POP_ORDER_CUTOFF_HOUR:02d}:{settings.POP_ORDER_CUTOFF_MINUTE:02d}")


def _spawn_pop_orders(delay: int = 0) -> None:
    """起一个后台线程抓 POP 订单；10 小时内只安排一次，避免调度/重启重复触发。"""
    if not settings.POP_ORDER_ENABLED or not settings.order_accounts():
        return
    if pop_orders.status().get("running"):
        return
    if time.time() - _POP_SPAWN_AT["t"] < 36000:
        return
    _POP_SPAWN_AT["t"] = time.time()

    def _work():
        if delay:
            time.sleep(delay)
        _pop_orders_nightly()

    threading.Thread(target=_work, name="pop-orders", daemon=True).start()


def _super_subsidy_job():
    """每天 08:30：用京东联盟账号批量扫描所选商智账号的超补爆品标签。"""
    try:
        cfg = unionprice.load_super_config()
        if not cfg.get("auto"):
            _log_progress("超补爆品扫描：已关闭每日自动扫描，本次跳过")
            return
        if unionprice.super_scan_status().get("active"):
            _log_progress("超补爆品扫描：已有任务在运行，本次跳过")
            return
        res = unionprice.start_super_scan(log=_log_progress)
        _log_progress("超补爆品扫描：" + ("已开始" if res.get("ok") else str(res.get("error") or "启动失败")))
    except Exception as exc:  # noqa: BLE001
        _log_progress(f"超补爆品扫描异常：{type(exc).__name__}: {exc}")


def _daily_review_job():
    """每天 16:00：对「本地已抓到的数据」出调计划清单 + 轻量 AI 复盘。

    与凌晨夜间任务的区别：夜间任务是**抓数**，这里是**看计划、给建议**。
    顺序：规则层先落盘（data/daily_review.json/.md），再让 AI 按清单写成可执行动作
    （data/daily_tips.json/.md）；模型失败也不影响规则清单可用。
    """
    if not settings.DAILY_REVIEW_ENABLED:
        return
    if scrape_day.is_running():
        _log_progress("每日调计划：抓取任务进行中，本次跳过（避免用半截数据下结论）")
        return
    rng = analyze_ai.local_range(settings.ad_accounts())
    if not rng:
        _log_progress("每日调计划：本地没有已抓取的数据，跳过")
        return
    start, end = rng
    try:
        data = analyze2.build(start=start, end=end, accounts=settings.ad_accounts())
        review = plan_review.build(data)
        p, md = plan_review.save(review)
        k = review.get("kpis") or {}
        _log_progress(f"每日调计划已生成（{start} ~ {end}）：P0 {k.get('p0', 0)} / "
                      f"P1 {k.get('p1', 0)} 条 -> {p.name}")
    except Exception as exc:  # noqa: BLE001
        _log_progress(f"每日调计划生成失败：{type(exc).__name__}: {exc}")
        return
    if not (settings.AI_ENABLED and settings.DAILY_REVIEW_AI):
        return
    try:
        _log_progress("每日调计划：AI 正在按清单写可执行动作…")
        out = analyze_ai.run_daily(review, data)
        tp, tmd = analyze_ai.save_tips(out)
        v = out.get("validation") or {}
        _log_progress(f"每日调计划 AI 复盘完成：{v.get('n_plan_changes', 0)} 条动作，"
                      f"校验{'通过' if v.get('ok') else '有问题'}，告警 {len(v.get('warnings', []))} 条 "
                      f"-> {tp.name}")
    except Exception as exc:  # noqa: BLE001
        _log_progress(f"每日调计划 AI 复盘失败（规则清单仍可用）：{type(exc).__name__}: {exc}")


def _nightly_job():
    """回刷最近 REFRESH_DAYS 天，并补齐停机期间的空洞。"""
    # POP 店订单是独立口径，和广告抓取互不影响，先起线程再跑广告回刷
    _spawn_pop_orders()
    # 行业大盘按「本地实际有数据的区间」单独补一份缓存：
    # 即使按天数据已经最新，也要让明天的报表 / AI 解读能直接命中行业基准。
    try:
        lr = analyze_ai.local_range(settings.ad_accounts())
        if lr:
            industry.ensure([a["key"] for a in settings.ad_accounts()], lr[0], lr[1])
    except Exception as exc:  # noqa: BLE001
        _log_progress(f"行业大盘补齐未启动：{type(exc).__name__}: {exc}")
    rng = scrape_day.catchup_range()
    if rng is None:
        _log_progress("数据已是最新，无需抓取")
        # 没有抓取也要核算：可能是白天手动补过数，页面摘要不该停在更早的一天
        _price_snapshot()
        _spawn_activity_nightly()
        return
    start, end = rng
    newest = scrape_day.newest_day()
    _log_progress(f"定时任务 {start} ~ {end}（库内最新 {newest or '无'}）")
    res = scrape_day.run_background(settings.ad_accounts(), start, end, force=False,
                                     log=_log_progress, name="nightly",
                                     trigger="schedule",
                                     after=_after_scrape)
    if not res.get("ok"):
        _log_progress(f"定时任务未启动：{res.get('error')}")
    # 主抓取已占锁，团长活动线程会等它结束后再跑（同一个 Profile 不能并发）
    _spawn_activity_nightly()


def _schedule_target(dt=None):
    """算出「今天的抓取时刻」= 基准时间 ± SCHEDULE_JITTER_MIN 分钟（每天一个固定随机值）。

    同一天内多次调用返回同一时刻（用日期做随机种子），保证「检查型调度」不会
    重复触发或错过；跨天重新抽一次随机偏移。
    """
    from datetime import timedelta
    import random
    dt = dt or dt_now()
    rnd = random.Random(f"jdsched-{dt.date().isoformat()}")
    jit = max(settings.SCHEDULE_JITTER_MIN, 0)
    offset = rnd.randint(-jit, jit)
    base = dt.replace(hour=settings.SCHEDULE_HOUR,
                      minute=settings.SCHEDULE_MINUTE,
                      second=0, microsecond=0)
    return base + timedelta(minutes=offset), offset


def dt_now():
    """带时区的当前时间。统一走 settings.now()（显式 ZoneInfo(TZ)）。"""
    return settings.now()


def _scheduler_tick():
    """每分钟检查：是否已到今天的抓取时刻（含随机浮动），到了就触发一次。"""
    now = dt_now()
    target, offset = _schedule_target(now)
    today = now.date().isoformat()
    with _sched_lock:
        if _sched_state.get("ran_date") == today:
            return                      # 今天已跑过
        if now < target:
            return                      # 还没到点
        _sched_state["ran_date"] = today
    _log_progress(f"定时调度触发（基准 {settings.SCHEDULE_HOUR:02d}:"
                  f"{settings.SCHEDULE_MINUTE:02d}，本次浮动 {offset:+d} 分钟，"
                  f"实际 {target.strftime('%H:%M')}）")
    try:
        _nightly_job()
    except Exception as exc:  # noqa: BLE001
        _log_progress(f"定时任务异常：{type(exc).__name__}: {exc}")


_sched_lock = threading.Lock()
_sched_state = {}

# 商智「昨天」的商品明细在凌晨 1 点还没出数（接口成功但 0 行），
# 而夜间任务只跑一次 → 前台价会一直停在两天前。这里白天定时只补商智。
_sz_retry_state = {"last": 0.0}


def _sz_retry_days() -> list:
    """最近几天里「商智商品明细还没文件 / 0 行」的天（不算今天）。"""
    today = _today()
    out = set()
    for a in settings.ad_accounts():
        for i in range(1, max(settings.SZ_RETRY_LOOKBACK, 1) + 1):
            day = (today - dt.timedelta(days=i)).isoformat()
            if ds.payload_rows(ds.load_day(a["key"], day, "sz_product")) == 0:
                out.add(day)
    return sorted(out)


def _after_sz_retry(summary: dict) -> None:
    """补到商智数据后重算一次前台价（页面「夜间自动核算」卡片跟着更新）。"""
    if summary.get("cancelled"):
        return
    _price_snapshot()


def _sz_retry_loop() -> None:
    """白天维护商智数据（只在 08:00~23:00，且没有别的任务在跑时）：

    ① 今日实时：按 SZ_RT_INTERVAL 刷新 sz_product_rt，前台价页「今日实时」卡片用；
    ② 0 行天补抓：凌晨抓「昨天」时商智常还没出数，补上后重算前台价。
    """
    while True:
        time.sleep(300)
        try:
            if not (settings.SZ_RETRY_ENABLED or settings.SZ_RT_ENABLED or activity.get_auto_realtime()):
                continue
            now = dt_now()
            if not (settings.SZ_RETRY_START_HOUR <= now.hour <= settings.SZ_RETRY_END_HOUR):
                continue
            # ①.5 观察池低频自动查价（走独立联盟账号，不与 scrape_day 互斥；每 2 小时一次）
            wl_now = unionprice.load_watchlist()
            if (1 <= len(wl_now.get("skus") or []) <= 25
                    and time.time() - _sz_retry_state.get("watch_at", 0.0) >= 7200):
                _sz_retry_state["watch_at"] = time.time()
                wres = unionprice.start_watchlist_sync(log=_log_progress)
                if not wres.get("ok"):
                    _log_progress(f"观察池自动查价未启动：{wres.get('error')}")
            # ①.8 团长诊断今日实时自动刷新（默认关闭、推荐手动按需刷新；若用户开启则白天按间隔执行）
            if (activity.get_auto_realtime()
                    and not activity.runtime_status().get("active")
                    and time.time() - _sz_retry_state.get("act_rt_at", 0.0)
                    >= settings.ACTIVITY_RT_INTERVAL):
                _sz_retry_state["act_rt_at"] = time.time()
                ares = activity.run_background(
                    accounts=activity.configured_accounts(), mode="realtime", log=_log_progress)
                if not ares.get("ok"):
                    _log_progress(f"团长诊断实时刷新未启动：{ares.get('error')}")
            # 以下两个任务复用 scrape_day 后台任务队列，仅在 scrape_day 空闲时触发
            if scrape_day.is_running():
                continue
            # ① 今日实时（每账号 1 个请求）
            if (settings.SZ_RT_ENABLED
                    and time.time() - _sz_retry_state.get("rt_at", 0.0)
                    >= settings.SZ_RT_INTERVAL):
                _sz_retry_state["rt_at"] = time.time()
                today = ds.today().isoformat()
                res = scrape_day.run_background(
                    settings.ad_accounts(), today, today, force=True, kinds=["sz_product_rt"],
                    log=_log_progress, name="sz-realtime", trigger="schedule")
                if not res.get("ok"):
                    _log_progress(f"今日实时刷新未启动：{res.get('error')}")
                continue          # 与下面的补抓分开跑
            # ② 0 行天补抓
            if not settings.SZ_RETRY_ENABLED:
                continue
            if time.time() - _sz_retry_state["last"] < settings.SZ_RETRY_INTERVAL:
                continue
            days = _sz_retry_days()
            if not days:
                continue
            _sz_retry_state["last"] = time.time()
            _log_progress(f"商智补抓：{days[0]} ~ {days[-1]} 仍是 0 行，只补商智商品/流量")
            res = scrape_day.run_background(
                settings.ad_accounts(), days[0], days[-1], kinds=["sz_product", "sz_flow"],
                log=_log_progress, name="sz-retry", trigger="schedule",
                after=_after_sz_retry)
            if not res.get("ok"):
                _log_progress(f"商智补抓未启动：{res.get('error')}")
        except Exception as exc:  # noqa: BLE001
            _log_progress(f"商智补抓异常：{type(exc).__name__}: {exc}")


_daily_probe_state: dict = {"day": "", "next_at": 0.0}


def _daily_probe_loop():
    """按天分批查全店独立调度线程（24 小时在线，默认凌晨 2 点后随机抖动起步，
    每批间隔 ±25% 随机抖动顺延查后 30 位，全店查完即自动停到明天）。
    """
    import random as _rnd
    while True:
        time.sleep(60)
        try:
            cfg = itemprobe.load_top_config()
            if not cfg.get("enabled"):
                _daily_probe_state["next_at"] = 0.0
                itemprobe.set_next_run_at("")
                continue
            now = dt_now()
            today = now.date().isoformat()
            start_h = int(cfg.get("startHour", 2))
            base_sec = max(30, int(cfg.get("batchIntervalMin") or 60)) * 60

            # 还没到今天的起步小时：预约今天 startHour + 5~25 分钟随机抖动
            if now.hour < start_h:
                if _daily_probe_state.get("day") != today or not _daily_probe_state.get("next_at"):
                    jitter_m = _rnd.randint(5, 25)
                    tgt = now.replace(hour=start_h, minute=jitter_m, second=_rnd.randint(0, 59), microsecond=0)
                    _daily_probe_state["day"] = today
                    _daily_probe_state["next_at"] = tgt.timestamp()
                    itemprobe.set_next_run_at(tgt.isoformat(timespec="seconds"))
                continue

            # 检查今日全店是否已全部查完
            cov = itemprobe.daily_coverage(cfg.get("maxDailySkus"))
            if cov.get("allDone"):
                # 今天全部查完：预约明天 startHour + 5~25 分钟随机抖动，今天不再重复查
                tomorrow = (now.date() + dt.timedelta(days=1)).isoformat()
                if _daily_probe_state.get("day") != tomorrow:
                    jitter_m = _rnd.randint(5, 25)
                    tgt = (now + dt.timedelta(days=1)).replace(
                        hour=start_h, minute=jitter_m, second=_rnd.randint(0, 59), microsecond=0)
                    _daily_probe_state["day"] = tomorrow
                    _daily_probe_state["next_at"] = tgt.timestamp()
                    itemprobe.set_next_run_at(tgt.isoformat(timespec="seconds"))
                continue

            # 跨天或首次启动：安排随机抖动起步时间（避免整点或重启瞬间立刻打请求）
            if _daily_probe_state.get("day") != today or not _daily_probe_state.get("next_at"):
                init_delay = _rnd.uniform(5 * 60, 20 * 60) if now.hour == start_h else _rnd.uniform(3 * 60, 12 * 60)
                nxt = time.time() + init_delay
                _daily_probe_state["day"] = today
                _daily_probe_state["next_at"] = nxt
                nxt_dt = dt.datetime.fromtimestamp(nxt, tz=now.tzinfo)
                itemprobe.set_next_run_at(nxt_dt.isoformat(timespec="seconds"))
                continue

            if time.time() < float(_daily_probe_state["next_at"]):
                continue
            if itemprobe.shard_status().get("active") or scrape_day.is_running():
                continue

            # 触发下一批（顺延查今日未查的 30 个 SKU）
            tpres = itemprobe.start_top_sharded(force_reset=False, log=_log_progress)
            if not tpres.get("ok"):
                _log_progress(f"按天分批查价未启动：{tpres.get('error')}")
            # 计算下一次顺延批次时间：基准间隔 ± 25% 随机抖动（如 60 分钟 → 45~75 分钟随机）
            delay = _rnd.uniform(base_sec * 0.75, base_sec * 1.25)
            nxt = time.time() + delay
            _daily_probe_state["next_at"] = nxt
            nxt_dt = dt.datetime.fromtimestamp(nxt, tz=now.tzinfo)
            itemprobe.set_next_run_at(nxt_dt.isoformat(timespec="seconds"))
        except Exception as exc:  # noqa: BLE001
            _log_progress(f"按天分批查价调度异常：{type(exc).__name__}: {exc}")


@app.on_event("startup")
def _startup():
    settings.ensure_dirs()
    if settings.KEEPALIVE_ENABLED:
        _login.start_keepalive()
        print(f"[webapp] 登录态保活已启动：每 {settings.KEEPALIVE_INTERVAL // 60} 分钟续一次会话"
              f"（POP 账号每 {settings.KEEPALIVE_POP_INTERVAL // 60} 分钟）",
              flush=True)
    if settings.POP_ORDER_ENABLED and settings.order_accounts():
        # 首次部署/缓存为空时，启动后自动补一段历史订单；有缓存时也只回刷最近几天
        _spawn_pop_orders(delay=45)
        print("[webapp] POP 店订单：已安排启动后抓取", flush=True)
    if settings.ENABLE_SCHEDULER:
        try:
            from apscheduler.schedulers.background import BackgroundScheduler
            from apscheduler.triggers.interval import IntervalTrigger
            sch = BackgroundScheduler(timezone=settings.TZ)
            # 每分钟检查一次：是否已到「今天的基准时间 ± 随机浮动」那一刻。
            # 用检查型而非固定 cron，才能实现每天不同的浮动时刻。
            sch.add_job(_scheduler_tick, IntervalTrigger(minutes=1, timezone=settings.TZ),
                        id="nightly", replace_existing=True,
                        max_instances=1, coalesce=True, misfire_grace_time=120)
            if settings.ACTIVITY_PERF_ENABLED:
                # 团长诊断 D-1 早上才更新，固定白天的时刻补一次最近 2 天
                from apscheduler.triggers.cron import CronTrigger
                sch.add_job(_activity_perf_morning,
                            CronTrigger(hour=settings.ACTIVITY_PERF_HOUR,
                                        minute=settings.ACTIVITY_PERF_MINUTE,
                                        timezone=settings.TZ),
                            id="activity-perf", replace_existing=True,
                            max_instances=1, coalesce=True, misfire_grace_time=3600)
            if settings.POP_ORDER_ENABLED and settings.order_accounts():
                from apscheduler.triggers.cron import CronTrigger
                sch.add_job(_pop_orders_morning,
                            CronTrigger(hour=settings.POP_ORDER_MORNING_HOUR,
                                        minute=settings.POP_ORDER_MORNING_MINUTE,
                                        timezone=settings.TZ),
                            id="pop-orders-morning", replace_existing=True,
                            max_instances=1, coalesce=True, misfire_grace_time=600)
                sch.add_job(_pop_orders_cutoff,
                            CronTrigger(hour=settings.POP_ORDER_CUTOFF_HOUR,
                                        minute=settings.POP_ORDER_CUTOFF_MINUTE,
                                        timezone=settings.TZ),
                            id="pop-orders-cutoff", replace_existing=True,
                            max_instances=1, coalesce=True, misfire_grace_time=600)
            if settings.MIDMONTH_ENABLED:
                # 月中复盘：每月 N 号统计本月 1 号 ~ 昨天，给下半月的调整留时间
                from apscheduler.triggers.cron import CronTrigger
                sch.add_job(_midmonth_job,
                            CronTrigger(day=settings.MIDMONTH_DAY,
                                        hour=settings.MIDMONTH_HOUR,
                                        minute=settings.MIDMONTH_MINUTE,
                                        timezone=settings.TZ),
                            id="midmonth", replace_existing=True,
                            max_instances=1, coalesce=True, misfire_grace_time=21600)
            if settings.DAILY_REVIEW_ENABLED:
                # 每天 16:00 看计划：规则层清单 + AI 复盘（与凌晨抓数解耦）
                from apscheduler.triggers.cron import CronTrigger
                sch.add_job(_daily_review_job,
                            CronTrigger(hour=settings.DAILY_REVIEW_HOUR,
                                        minute=settings.DAILY_REVIEW_MINUTE,
                                        timezone=settings.TZ),
                            id="daily-review", replace_existing=True,
                            max_instances=1, coalesce=True, misfire_grace_time=7200)
            # 每天 08:30 超补爆品扫描（用京东联盟账号批量按 SKU 查标签；可在查价设置里关闭）
            from apscheduler.triggers.cron import CronTrigger
            sch.add_job(_super_subsidy_job,
                        CronTrigger(hour=8, minute=30, timezone=settings.TZ),
                        id="super-subsidy", replace_existing=True,
                        max_instances=1, coalesce=True, misfire_grace_time=3600)
            sch.start()
            app.state.scheduler = sch
            _t, _off = _schedule_target()
            print(f"[webapp] 调度已启动：基准 {settings.SCHEDULE_HOUR:02d}:"
                  f"{settings.SCHEDULE_MINUTE:02d} ± {settings.SCHEDULE_JITTER_MIN} 分钟"
                  f"（{settings.TZ}）｜今天实际 { _t.strftime('%H:%M') }", flush=True)
            if settings.ACTIVITY_PERF_ENABLED:
                print(f"[webapp] 团长诊断补抓已启动：每天 "
                      f"{settings.ACTIVITY_PERF_HOUR:02d}:{settings.ACTIVITY_PERF_MINUTE:02d} "
                      f"补最近 2 天", flush=True)
            if settings.POP_ORDER_ENABLED and settings.order_accounts():
                print(f"[webapp] POP 店订单定时拉取已启动：每天 "
                      f"{settings.POP_ORDER_MORNING_HOUR:02d}:{settings.POP_ORDER_MORNING_MINUTE:02d}、"
                      f"{settings.POP_ORDER_CUTOFF_HOUR:02d}:{settings.POP_ORDER_CUTOFF_MINUTE:02d} "
                      f"自动拉取昨天与今天（{settings.TZ}）", flush=True)
            if settings.MIDMONTH_ENABLED:
                print(f"[webapp] 月中复盘已启动：每月 {settings.MIDMONTH_DAY} 号 "
                      f"{settings.MIDMONTH_HOUR:02d}:{settings.MIDMONTH_MINUTE:02d} "
                      f"统计本月 1 号 ~ 昨天（{settings.TZ}）", flush=True)
            if settings.DAILY_REVIEW_ENABLED:
                print(f"[webapp] 每日调计划已启动：每天 "
                      f"{settings.DAILY_REVIEW_HOUR:02d}:{settings.DAILY_REVIEW_MINUTE:02d} "
                      f"看计划给建议（AI 复盘{'开' if settings.DAILY_REVIEW_AI else '关'}，{settings.TZ}）",
                      flush=True)
            print("[webapp] 超补爆品扫描已启动：每天 08:30 用京东联盟批量查询（可在查价设置里关闭/改范围）",
                  flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[webapp] 调度启动失败：{exc}", flush=True)
        if settings.SZ_RETRY_ENABLED:
            threading.Thread(target=_sz_retry_loop, name="sz-retry", daemon=True).start()
            print("[webapp] 商智补抓已启动：白天每 "
                  f"{max(settings.SZ_RETRY_INTERVAL // 60, 1)} 分钟检查一次「0 行天」",
                  flush=True)
        threading.Thread(target=_daily_probe_loop, name="daily-probe", daemon=True).start()
        _dcfg = itemprobe.load_top_config()
        print(f"[webapp] 按天分批查全店已启动：每日 {_dcfg['startHour']:02d}:00 后随机抖动起步，"
              f"每 ~{_dcfg['batchIntervalMin']} 分钟(±25%抖动)顺延查 {_dcfg['batchSize']} 个",
              flush=True)
    if settings.RUN_ON_START:
        rng = scrape_day.catchup_range()
        if rng is not None:
            def _catchup():
                time.sleep(20)
                _nightly_job()
            threading.Thread(target=_catchup, name="catchup", daemon=True).start()
            print(f"[webapp] 启动补跑：{rng[0]} ~ {rng[1]}"
                  f"（库内最新 {scrape_day.newest_day() or '无'}）", flush=True)
        else:
            print("[webapp] 数据已是最新，无需补跑", flush=True)
    if settings.MIDMONTH_ENABLED:
        _midmonth_catchup()


@app.on_event("shutdown")
def _shutdown():
    try:
        _login.stop_keepalive()
    except Exception:  # noqa: BLE001
        pass
    sch = getattr(app.state, "scheduler", None)
    if sch:
        try:
            sch.shutdown(wait=False)
        except Exception:  # noqa: BLE001
            pass
