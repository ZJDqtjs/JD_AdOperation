# -*- coding: utf-8 -*-
"""集中式配置（环境变量驱动，容器友好）。

所有路径都可用环境变量覆盖，默认相对应用根目录：
    JD_APP_DIR      应用根目录（默认仓库根）
    JD_DATA_DIR     数据目录（按天入库的 json.gz + 状态文件）
    JD_AUTH_DIR     浏览器持久化 Profile / 登录态
    JD_CONFIG_DIR   账号配置与成本表
    JD_EXCEL_PATH   成本表 xlsx（Excel「计算公式」sheet）
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path


def _env(name: str, default: str | None = None) -> str | None:
    v = os.getenv(name)
    return default if v is None or v == "" else v


def _env_bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "y", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)) or default)
    except (TypeError, ValueError):
        return default


def _load_dotenv() -> None:
    """本地直接跑脚本（不经 docker-compose）时也认仓库根的 .env。

    只填「进程环境里还没有」的键，已 export 的优先；解析失败就整体忽略。

    例外：TZ / JD_TZ 例外处理——业务时区必须由项目 .env 说了算。宿主机（尤其是
    Windows 上用 bash 启动的进程）常带 TZ=UTC，一旦它盖过 .env，整个应用会按 UTC
    算「今天/昨天」，导致每晚抓错日期（少一天）。因此这两个键总是用 .env 覆盖。
    """
    root = Path(_env("JD_APP_DIR", str(Path(__file__).resolve().parent.parent)) or ".")
    f = root / ".env"
    if not f.exists():
        return
    force = {"TZ", "JD_TZ"}          # 这两个键以 .env 为准，不被进程环境污染
    try:
        for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, _, v = s.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if not k or not v:
                continue
            if k in force or k not in os.environ:
                os.environ[k] = v
    except OSError:
        return


_load_dotenv()

BASE_DIR = Path(_env("JD_APP_DIR", str(Path(__file__).resolve().parent.parent)) or ".")
DATA_DIR = Path(_env("JD_DATA_DIR", str(BASE_DIR / "data")) or ".")
AUTH_DIR = Path(_env("JD_AUTH_DIR", str(BASE_DIR / "auth")) or ".")
CONFIG_DIR = Path(_env("JD_CONFIG_DIR", str(BASE_DIR / "config")) or ".")
EXCEL_PATH = Path(_env("JD_EXCEL_PATH", str(CONFIG_DIR / "计算roi公式.xlsx")) or ".")
ACCOUNTS_FILE = Path(_env("JD_ACCOUNTS_FILE", str(CONFIG_DIR / "accounts.json")) or ".")
COSTS_FILE = Path(_env("JD_COSTS_FILE", str(CONFIG_DIR / "costs.json")) or ".")
# 供货方 ERP 的「每个 SKU 真实成本」接口；留空 = 不启用，退回本地 costs.json / Excel 全店口径
COSTS_URL = (_env("JD_COSTS_URL", "") or "").strip()
COSTS_TOKEN = (_env("JD_COSTS_TOKEN", "") or "").strip()
COSTS_TIMEOUT = _env_int("JD_COSTS_TIMEOUT", 20)
COSTS_TTL = _env_int("JD_COSTS_TTL", 6 * 3600)          # 旧配置，保留兼容；区间/全量另见下两条
# 上游 2026-12 上线快照缓存：按日期区间 10 分钟、全量历史 1 小时，快照命中 <1s（refresh=1 才重算）。
COSTS_TTL_RANGE = _env_int("JD_COSTS_TTL_RANGE", 600)   # 区间成本表本地缓存 10 分钟（与上游快照对齐）
COSTS_TTL_FULL = _env_int("JD_COSTS_TTL_FULL", 3600)    # 全量历史表本地缓存 1 小时
COSTS_REFRESH_TIMEOUT = _env_int("JD_COSTS_REFRESH_TIMEOUT", 90)  # refresh=1 上游全量重算约 30s
COSTS_CACHE_FILE = Path(_env("JD_COSTS_CACHE", str(DATA_DIR / "costs_cache.json")) or ".")
# 成本表**按区间**各存一份（data/costs/costs_<from>__<to>.json）。
# 供货方接口给的是「该区间的均价」，10/1~10/27 与 10/1~10/29 是两张不同的表：
# 以前只有一份全局 costs_cache.json，后查的区间会把先查的覆盖掉，同一 SKU 的
# 货款成本随区间漂移，拼接/断点续抓就会把两种口径混在一张表里（实测月毛利差十几万）。
COSTS_CACHE_DIR = Path(_env("JD_COSTS_CACHE_DIR", str(DATA_DIR / "costs")) or ".")
# ---- 登录态保活 ----
# 京准通的会话凭据 sdtoken 只有约 30 分钟有效期，无人操作的后台进程必须定时「用一下」
# 才能续期（京麦客户端就是这么做的）。这里让 Web 服务常驻时按固定间隔访问京准通首页，
# 由服务端下发新的 sdtoken，从而避免「过一天就要重新登录」。
KEEPALIVE_ENABLED = _env_bool("JD_KEEPALIVE", True)
KEEPALIVE_INTERVAL = _env_int("JD_KEEPALIVE_INTERVAL", 20 * 60)   # 秒；默认 20 分钟（< 30 分钟账期）
KEEPALIVE_JITTER = _env_int("JD_KEEPALIVE_JITTER", 120)           # 每次随机抖动，避免固定节奏被风控
# POP 订单账号不依赖京准通 30 分钟 sdtoken，过频打开无头浏览器反而增加风控暴露面，放宽到独立保活周期
KEEPALIVE_POP_INTERVAL = _env_int("JD_KEEPALIVE_POP_INTERVAL", 120 * 60)  # 秒；默认 120 分钟（2 小时）

# AI 解读层：夜间抓取完成后自动生成「最近 N 天」的 AI 运营解读，报表页展示。
AI_ENABLED = _env_bool("JD_AI_ENABLED", True)
AI_RANGE_DAYS = _env_int("JD_AI_RANGE_DAYS", 7)                   # 自动生成的区间天数

# 每日调计划：白天固定时刻先跑规则层（保本 ROI / 预算利用率 / 0 单 / SKU 结构），
# 再让 AI 按这份清单写复盘。规则层不依赖模型，模型挂了也有一份可执行清单。
DAILY_REVIEW_ENABLED = _env_bool("JD_DAILY_REVIEW", True)
DAILY_REVIEW_HOUR = _env_int("JD_DAILY_REVIEW_HOUR", 16)
DAILY_REVIEW_MINUTE = _env_int("JD_DAILY_REVIEW_MINUTE", 0)
DAILY_REVIEW_AI = _env_bool("JD_DAILY_REVIEW_AI", True)

# ---------------- 京准通「行业大盘」 ----------------
# 1=启用报表里的行业大盘页签；缺缓存时自动起后台任务补齐（与登录/保活共用 Profile 锁）。
# dev 里把 JD_INDUSTRY_AUTO_FETCH=0，避免冷冻的登录态副本打出真实请求。
INDUSTRY_ENABLED = _env_bool("JD_INDUSTRY", True)
INDUSTRY_AUTO_FETCH = _env_bool("JD_INDUSTRY_AUTO_FETCH", True)
# 指定类目：可写单个 cid3，或 "main:13575,b:13576" 按账号指定；留空=取京准通返回的首个三级类目。
INDUSTRY_CID3_RAW = (_env("JD_INDUSTRY_CID3", "") or "").strip()
INDUSTRY_CID3: dict[str, int] = {}
for _part in INDUSTRY_CID3_RAW.split(","):
    _part = _part.strip()
    if not _part:
        continue
    if ":" in _part:
        _k, _v = _part.split(":", 1)
        try:
            INDUSTRY_CID3[_k.strip()] = int(_v.strip())
        except ValueError:
            pass
    else:
        try:
            INDUSTRY_CID3["*"] = int(_part)
        except ValueError:
            pass
# 保活时依次访问的页面（逗号分隔）。模仿京麦：打开真实业务页 → 页面 JS 会自发
# 三层心跳（sso/rac 续期、bypass 风控、sgm 埋点），比只访问首页更接近真人使用。
# 顺序访问 + 每页停留数秒，让前端脚本有时间把心跳发出去。
KEEPALIVE_PAGES = [
    p.strip() for p in (_env("JD_KEEPALIVE_PAGES", "") or "").split(",") if p.strip()
]
KEEPALIVE_DWELL_MS = _env_int("JD_KEEPALIVE_DWELL", 8000)         # 每个页停留毫秒（等 JS 发心跳）
# 是否在保活时顺带把 Profile 导出成 storage_state 快照（备份；默认不写，省 IO）
KEEPALIVE_EXPORT_STATE = _env_bool("JD_KEEPALIVE_EXPORT_STATE", False)

# 1 = 按所选区间向接口要均值（会带 date_from/date_to）；0 = 用供货方默认（近 30 天）
COSTS_FOLLOW_WINDOW = _env_bool("JD_COSTS_FOLLOW_WINDOW", True)
# 本次报表实际用的成本口径来源，供报表展示（不入库）
COSTS_SOURCE: dict = {"kind": "全店口径", "detail": "未配置成本来源"}
# 进程临时目录（Playwright 的 artifacts 也落这里）
TMP_DIR = Path(_env("JD_TMP_DIR", str(DATA_DIR / "tmp")) or ".")
# 「已入库日期」缓存的存活秒数（Web 与抓取是两个进程，靠 TTL 感知对方写入）
DAYS_CACHE_TTL = float(_env("JD_DAYS_CACHE_TTL", "30") or 30)

# 历史 Profile 目录名（老版本用的是 auth/browser_profile、auth/browser_profile_b）
_LEGACY_PROFILE = {"main": "browser_profile", "b": "browser_profile_b"}


def default_profile_dir(key: str) -> str:
    """容器里用 <AUTH_DIR>/<key>；本地若已存在老 Profile 则复用，免去重新扫码。"""
    new = AUTH_DIR / key
    legacy = AUTH_DIR / _LEGACY_PROFILE.get(key, "__none__")
    if not new.exists() and legacy.exists():
        return str(legacy)
    return str(new)


def excel_path() -> Path:
    """成本表：优先 JD_EXCEL_PATH / config/，回退到仓库根目录的同名文件。"""
    p = Path(_env("JD_EXCEL_PATH", str(CONFIG_DIR / "计算roi公式.xlsx")) or ".")
    if p.exists():
        return p
    for cand in (BASE_DIR / "计算roi公式.xlsx", BASE_DIR / "cr.xlsx",
                 CONFIG_DIR / "costs.xlsx", CONFIG_DIR / "计算roi公式.xlsx"):
        if cand.exists():
            return cand
    return p

DAILY_DIR = DATA_DIR / "daily"
REPORT_DIR = DATA_DIR / "reports"
STATE_FILE = DATA_DIR / "state.json"

# ---------------- 调度 ----------------
TZ = _env("JD_TZ", _env("TZ", "Asia/Shanghai")) or "Asia/Shanghai"
# 抓取的「基准时间」（本地时区）。默认凌晨 1:00 开始（等商智前一日数据结算完）。
SCHEDULE_HOUR = _env_int("JD_SCHEDULE_HOUR", 1)
SCHEDULE_MINUTE = _env_int("JD_SCHEDULE_MINUTE", 0)
# 在基准时间上随机浮动 ±N 分钟（默认 30）。避免每天精确同一秒抓取被风控识别为机器行为。
SCHEDULE_JITTER_MIN = _env_int("JD_SCHEDULE_JITTER", 30)
# 每晚回刷最近 N 天：京准通是「点击后15天归因」，昨天的数据后面还会长，必须反复刷新
REFRESH_DAYS = _env_int("JD_REFRESH_DAYS", 15)
RUN_ON_START = _env_bool("JD_RUN_ON_START", True)
# 停机后补数据的上限天数（防止一次补一年）
MAX_BACKFILL_DAYS = _env_int("JD_MAX_BACKFILL_DAYS", 120)
# 商智「昨天」的商品明细凌晨 1 点还没出，接口会「成功但 0 行」。白天定时只补商智：
# 只在 08:00~23:00 之间、最近 3 天仍有 0 行天时尝试，两次尝试至少间隔 1 小时。
SZ_RETRY_ENABLED = _env_bool("JD_SZ_RETRY", True)
# 月中利润复盘：每月 N 号统计「本月 1 号 ~ 昨天」的全部账号利润 + 毛保诊断，
# 落 data/reports/midmonth_<end>.json/.html，页面 /midmonth。
MIDMONTH_ENABLED = _env_bool("JD_MIDMONTH", True)
MIDMONTH_DAY = _env_int("JD_MIDMONTH_DAY", 15)
MIDMONTH_HOUR = _env_int("JD_MIDMONTH_HOUR", 9)
MIDMONTH_MINUTE = _env_int("JD_MIDMONTH_MINUTE", 10)
# 团长诊断（出单团长）D-1 数据要次日早上才更新，凌晨抓只能拿到空包。
# 默认早上 09:40 补抓最近 2 天，保证页面「出单团长」表不缺最新一天。
ACTIVITY_PERF_ENABLED = _env_bool("JD_ACTIVITY_PERF_REFRESH", True)
ACTIVITY_PERF_HOUR = _env_int("JD_ACTIVITY_PERF_HOUR", 9)
ACTIVITY_PERF_MINUTE = _env_int("JD_ACTIVITY_PERF_MINUTE", 40)
# 团长诊断今日实时自动轮询：默认关闭（改为手动点击「刷新今日实时」，2 账号仅 ~3 秒），
# 也可在页面「抓取账号」弹窗或环境变量 JD_ACTIVITY_RT=1 中开启。
ACTIVITY_RT_ENABLED = _env_bool("JD_ACTIVITY_RT", False)
ACTIVITY_RT_INTERVAL = _env_int("JD_ACTIVITY_RT_INTERVAL", 3600)  # 秒（开启后默认 60 分钟）
SZ_RETRY_START_HOUR = _env_int("JD_SZ_RETRY_START_HOUR", 8)
SZ_RETRY_END_HOUR = _env_int("JD_SZ_RETRY_END_HOUR", 23)
SZ_RETRY_INTERVAL = _env_int("JD_SZ_RETRY_INTERVAL", 3600)      # 秒
SZ_RETRY_LOOKBACK = _env_int("JD_SZ_RETRY_LOOKBACK", 3)         # 只看最近几天
# 今日实时：商智「商品明细 → 实时」能拿到当天 00:00 到此刻（按 SKU），
# 白天按这个间隔刷新一次，前台价页「今日实时」卡片用它（每账号 1 个请求）。
SZ_RT_ENABLED = _env_bool("JD_SZ_RT", True)
SZ_RT_INTERVAL = _env_int("JD_SZ_RT_INTERVAL", 1800)            # 秒（默认 30 分钟）

# ---------------- POP 店订单 ----------------
# 「只看订单」的店铺（accounts.json 里 orders_only=true，或账号名带 pop）不抓广告，
# 改为每天缓存商家后台订单列表（jd_roi/pop_orders.py），供 /pop 页面筛选统计。
POP_ORDER_ENABLED = _env_bool("JD_POP_ORDER", True)
POP_ORDER_REFRESH_DAYS = _env_int("JD_POP_ORDER_REFRESH_DAYS", 7)     # 每晚回刷最近 N 天
POP_ORDER_BACKFILL_DAYS = _env_int("JD_POP_ORDER_BACKFILL_DAYS", 30)  # 首次补多少天
POP_ORDER_MORNING_HOUR = _env_int("JD_POP_ORDER_MORNING_HOUR", 9)     # 每天早上自动拉取看库存（小时）
POP_ORDER_MORNING_MINUTE = _env_int("JD_POP_ORDER_MORNING_MINUTE", 0) # 每天早上自动拉取看库存（分钟）
POP_ORDER_CUTOFF_HOUR = _env_int("JD_POP_ORDER_CUTOFF_HOUR", 15)      # 每天截单前自动拉取（小时）
POP_ORDER_CUTOFF_MINUTE = _env_int("JD_POP_ORDER_CUTOFF_MINUTE", 59)  # 每天截单前自动拉取（分钟）

# ---------------- CPS 按天缓存 ----------------
# 京准通「订单明细」按**完成日**查询，逐单 totalCosFee（佣金+团长服务费+平台服务费）
# 与「数据看板 → 商品数据」的付款佣金 payCommAmount 完全同口径（已逐日核对）。
# 抓一次按天落盘后，CPS 花费/月度利润在任意子区间都能本地拼出来，不必再逐个 SKU 抓。
CPS_DAYS_ENABLED = _env_bool("JD_CPS_DAYS", True)

# ---------------- 抓取 ----------------
HEADLESS = _env_bool("JD_HEADLESS", True)
# 同时存活的无头 Chromium 进程上限（多账号并发时的内存/风控护栏，8G 内存建议 3）
MAX_BROWSERS = max(_env_int("JD_MAX_BROWSERS", 3), 1)
SW_MAX_ROWS = _env_int("JD_SW_MAX_ROWS", 2000)
# 商智页面要等它自己发请求才能捕获动态签名头，等多久
SZ_CAPTURE_WAIT = _env_int("JD_SZ_CAPTURE_WAIT", 13000)
PAGE_SLEEP = float(_env("JD_PAGE_SLEEP", "0.35") or 0.35)
RETRY_SLEEP = float(_env("JD_RETRY_SLEEP", "22") or 22)

# ---------------- 分时（趋势）数据 ----------------
# 京准通「推广计划」列表里的「趋势」= 分时曲线（granularity=4，only 单日有效）。
# 只在**夜间抓取时**跑一次、**只抓昨天那一天**，避免频繁调用被风控。
HOURLY_ENABLED = _env_bool("JD_HOURLY", True)
# 计划级只取当天花费前 N 个计划（账号级永远是 1 次请求）。N=0 表示只抓账号级。
HOURLY_PLANS = _env_int("JD_HOURLY_PLANS", 20)
# 每晚抓取「最近几天」的分时（默认 1 = 只抓昨天）。调大可以覆盖更早的天，
# 但请求数会按天数翻倍（每天 1 + HOURLY_PLANS 次）。
HOURLY_DAYS = _env_int("JD_HOURLY_DAYS", 1)
# 每个分时请求之间的间隔，别打太密
HOURLY_SLEEP = float(_env("JD_HOURLY_SLEEP", "0.4") or 0.4)

# ---------------- Web ----------------
WEB_HOST = _env("JD_WEB_HOST", "0.0.0.0") or "0.0.0.0"
WEB_PORT = _env_int("JD_WEB_PORT", 8000)
ENABLE_SCHEDULER = _env_bool("JD_ENABLE_SCHEDULER", True)

SYNC_ENABLED = _env_bool("JD_SYNC_ENABLED", False)
SYNC_BASE_URL = _env("JD_SYNC_BASE_URL", "") or ""

# ---------------- 账号 ----------------
# 默认账号一律用占位符：真实账户 ID 属私有信息，不入库。
# 覆盖方式（优先级从高到低）：
#   1) JD_ACCOUNTS 环境变量（JSON 数组）
#   2) config/accounts.json（本地私有文件，已列入 .gitignore / .dockerignore）
DEFAULT_ACCOUNTS = [
    {"key": "main", "label": "主账号", "account_id": 10000000001},
    {"key": "b", "label": "账号B", "account_id": 10000000002},
]


LOGIN_TYPES = ("jzt", "pop", "union")
LOGIN_TYPE_LABELS = {
    "jzt": "京准通商家",
    "pop": "POP订单店",
    "union": "普通京东/联盟",
}
# 账号「用途」可多选（例如同一店铺同时用作 POP 订单店 + 京东联盟）：
# 登录态都在同一个浏览器 Profile 里，检查/保活时按用途多访问对应页面即可。
PURPOSE_LABELS = {
    "jzt": "京准通",
    "pop": "POP订单店",
    "union": "京东联盟",
}


def _clean_purposes(raw) -> list[str]:
    """把 purposes 参数整理成去重后的合法用途列表（支持数组 / 逗号分隔字符串）。"""
    if isinstance(raw, str):
        raw = [x for x in re.split(r"[,，+/\s]+", raw) if x]
    if not isinstance(raw, (list, tuple, set)):
        return []
    out: list[str] = []
    for x in raw:
        p = str(x or "").strip().lower()
        if p in LOGIN_TYPES and p not in out:
            out.append(p)
    return out


def _pick_login_type(purposes: list[str]) -> str:
    """多用途账号未显式指定登录通道时的默认值：京准通 > 联盟 > POP。"""
    for p in ("jzt", "union", "pop"):
        if p in purposes:
            return p
    return purposes[0] if purposes else "jzt"


def _infer_login_type(a: dict) -> str:
    raw = str(a.get("login_type") or "").strip().lower()
    if raw in LOGIN_TYPES:
        return raw
    ps = _clean_purposes(a.get("purposes"))
    if ps:
        return _pick_login_type(ps)
    if bool(a.get("orders_only")) or "pop" in str(a.get("label") or "").lower():
        return "pop"
    return "jzt"


def _infer_purposes(a: dict) -> list[str]:
    """账号用途列表（可多选）：jzt=京准通商家 / pop=POP订单店 / union=京东联盟。

    没写 purposes 时按老字段推断：
      · login_type=pop → [pop]
      · login_type=union → [union]
      · login_type=jzt → [jzt]（orders_only=true 再加 pop，兼容老配置）
    """
    ps = _clean_purposes(a.get("purposes"))
    if ps:
        # 兼容老字段：jzt + orders_only=true 等价于同时有 POP 订单店用途
        if "jzt" in ps and bool(a.get("orders_only")) and "pop" not in ps:
            ps.append("pop")
        return ps
    lt = _infer_login_type(a)
    out = [lt]
    if lt == "jzt" and bool(a.get("orders_only")):
        out.append("pop")
    return out


def account_purposes(acc) -> list[str]:
    """账号用途列表（多选，顺序稳定）。"""
    if not isinstance(acc, dict):
        acc = get_account(str(acc)) if acc else get_account()
    return _infer_purposes(acc)


def has_purpose(acc, purpose: str) -> bool:
    """账号是否有某个用途（jzt / pop / union）。"""
    return str(purpose or "").strip().lower() in account_purposes(acc)


def account_purposes_label(acc) -> str:
    """用途的中文展示，例如「POP订单店+京东联盟」。"""
    return "+".join(PURPOSE_LABELS.get(p, LOGIN_TYPE_LABELS.get(p, p))
                    for p in account_purposes(acc))


def _normalize(accs: list) -> list:
    out = []
    for a in accs:
        key = str(a.get("key") or "").strip()
        if not key:
            continue
        acc = dict(a)
        acc["key"] = key
        acc["label"] = a.get("label") or key
        purposes = _infer_purposes(acc)
        login_type = _infer_login_type(acc)
        if login_type not in purposes:
            login_type = _pick_login_type(purposes)
        acc["login_type"] = login_type
        acc["purposes"] = purposes
        acc["account_id"] = (int(a.get("account_id") or 0)
                             if "jzt" in purposes else 0)
        acc["user_data_dir"] = a.get("user_data_dir") or default_profile_dir(key)
        # 「主账号」用显式标记，不再依赖列表第一位：调整显示顺序时主账号不会跟着漂
        acc["main"] = bool(a.get("main"))
        # 可选父账号 key（商家资金户主子关系：用于 /cashflow 等资金口径去重）
        acc["parent"] = str(a.get("parent") or "").strip()
        # 兼容字段：是否 POP 订单店铺（关联 /pop 订单页）
        acc["orders_only"] = ("pop" in purposes)
        # 是否在控制台与广告/经营报表中展示（没有京准通用途的账号不参与广告报表）
        if "jzt" not in purposes:
            acc["show_in_reports"] = False
        elif "show_in_reports" in a and a["show_in_reports"] is not None:
            acc["show_in_reports"] = bool(a["show_in_reports"])
        else:
            acc["show_in_reports"] = not acc["orders_only"]
        out.append(acc)
    return out


def _ensure_main(accs: list) -> str:
    """保证有且只有一个 main 标记，返回主账号 key。

    老配置文件没有 main 字段：默认把第一位的账号当主账号（与历史行为一致）。
    """
    if not accs:
        return "main"
    for a in accs:
        if a.get("main"):
            for b in accs:
                if b is not a:
                    b["main"] = False
            return a["key"]
    accs[0]["main"] = True
    for b in accs[1:]:
        b["main"] = False
    return accs[0]["key"]


def load_accounts() -> list:
    """账号来源优先级：JD_ACCOUNTS 环境变量 > accounts.json > 内置默认。"""
    raw = os.getenv("JD_ACCOUNTS")
    if raw:
        try:
            return _normalize(json.loads(raw))
        except Exception:  # noqa: BLE001
            pass
    if ACCOUNTS_FILE.exists():
        try:
            data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data = data.get("accounts") or []
            if data:
                return _normalize(data)
        except Exception:  # noqa: BLE001
            pass
    return _normalize(DEFAULT_ACCOUNTS)


ACCOUNTS = load_accounts()

# JD_SCOPE：只处理其中几个账号（其余账号既不抓取也不出现在报表里）
_scope = [s.strip() for s in (_env("JD_SCOPE", "") or "").split(",") if s.strip()]
if _scope:
    _kept = [a for a in ACCOUNTS if a["key"] in _scope]
    if _kept:
        ACCOUNTS = _kept
    else:
        print(f"[settings][warn] JD_SCOPE={_scope} 未匹配到任何账号，已忽略", flush=True)

MAIN_ACCOUNT = _ensure_main(ACCOUNTS) if ACCOUNTS else "main"


def get_account(key: str | None = None) -> dict:
    for a in ACCOUNTS:
        if a["key"] == (key or MAIN_ACCOUNT):
            return a
    return ACCOUNTS[0] if ACCOUNTS else {"key": "main", "label": "主账号", "account_id": 0,
                                         "user_data_dir": str(AUTH_DIR / "main")}


def account_login_type(acc) -> str:
    """账号登录通道：jzt（京准通商家）/ pop（POP订单店）/ union（普通京东/联盟）。"""
    if not isinstance(acc, dict):
        acc = get_account(str(acc)) if acc else get_account()
    lt = _infer_login_type(acc)
    ps = _infer_purposes(acc)
    return lt if lt in ps else _pick_login_type(ps)


def is_union_account(acc) -> bool:
    """是否有京东联盟用途（走个人 passport.jd.com 登录，不参与广告报表）。"""
    return has_purpose(acc, "union")


def is_order_account(acc) -> bool:
    """这个账号是否有 POP 订单店用途（在 /pop 订单页使用）。"""
    return has_purpose(acc, "pop")


def is_report_account(acc) -> bool:
    """是否在控制台与广告/经营报表中展示（并参与夜间广告/商智抓取）。"""
    if not isinstance(acc, dict):
        acc = get_account(str(acc)) if acc else get_account()
    if "jzt" not in account_purposes(acc):
        return False
    if "show_in_reports" in acc and acc["show_in_reports"] is not None:
        return bool(acc["show_in_reports"])
    return not is_order_account(acc)


def order_accounts(accs: list | None = None) -> list:
    return [a for a in (ACCOUNTS if accs is None else accs) if is_order_account(a)]


def union_accounts(accs: list | None = None) -> list:
    return [a for a in (ACCOUNTS if accs is None else accs) if is_union_account(a)]


def ad_accounts(accs: list | None = None) -> list:
    return [a for a in (ACCOUNTS if accs is None else accs) if is_report_account(a)]


# ---------------- 账号管理（网页「登录」页可以增删改名/配置类型与报表展示） ----------------
# 只把必要配置字段写回 accounts.json；user_data_dir 用默认值时省略。
def _accounts_payload(accs: list) -> list:
    out = []
    for a in accs:
        key = str(a.get("key") or "").strip()
        if not key:
            continue
        ps = _infer_purposes(a)
        lt = _infer_login_type(a)
        if lt not in ps:
            lt = _pick_login_type(ps)
        orders_only = ("pop" in ps)
        if "jzt" not in ps:
            show = False
        elif "show_in_reports" in a and a["show_in_reports"] is not None:
            show = bool(a["show_in_reports"])
        else:
            show = not orders_only
        item = {"key": key,
                "label": (a.get("label") or key),
                "account_id": int(a.get("account_id") or 0) if "jzt" in ps else 0}
        custom_dir = a.get("user_data_dir")
        if custom_dir and str(custom_dir) != default_profile_dir(key):
            item["user_data_dir"] = str(custom_dir)
        if a.get("main"):
            item["main"] = True
        if a.get("parent"):
            item["parent"] = str(a["parent"]).strip()
        if lt != "jzt":
            item["login_type"] = lt
        # 单用途沿用老格式（orders_only）；多用途把 purposes 原样落盘，刷新后不丢
        default_ps = [lt] + (["pop"] if lt == "jzt" and orders_only else [])
        if ps != default_ps:
            item["purposes"] = ps
        if orders_only:
            item["orders_only"] = True
        # 显式保存与默认不一致的展示设置
        default_show = ("jzt" in ps) and (not orders_only)
        if show != default_show:
            item["show_in_reports"] = show
        out.append(item)
    return out


def save_accounts(accs: list | None = None) -> None:
    """写回 accounts.json（先写临时文件再替换，避免半个 JSON）。"""
    payload = _accounts_payload(list(ACCOUNTS if accs is None else accs))
    ACCOUNTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ACCOUNTS_FILE.with_name(ACCOUNTS_FILE.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ACCOUNTS_FILE)


def apply_accounts(accs: list) -> list:
    """把账号列表应用到全局。

    必须**原地**改 ACCOUNTS（config.ACCOUNTS 等模块持有的是同一个 list 引用），
    否则新增/删除账号后其他模块看到的还是旧列表。
    """
    global MAIN_ACCOUNT
    norm = _normalize(list(accs))
    ACCOUNTS.clear()
    ACCOUNTS.extend(norm)
    MAIN_ACCOUNT = _ensure_main(ACCOUNTS) if ACCOUNTS else "main"
    # config.py 里有一份 import 时拷贝的值，CLI 脚本会用到，这里同步一下
    try:
        from . import config as _config
        _config.MAIN_ACCOUNT = MAIN_ACCOUNT
        _config.ACCOUNT_ID = (ACCOUNTS[0].get("account_id") if ACCOUNTS else 0) or 0
    except Exception:  # noqa: BLE001
        pass
    return ACCOUNTS


def _next_key() -> str:
    used = {a["key"] for a in ACCOUNTS}
    i = 1
    while f"acct{i}" in used:
        i += 1
    return f"acct{i}"


def add_account(label: str, account_id: int = 0, key: str | None = None,
                login_type: str = "jzt", show_in_reports: bool | None = None,
                purposes: list[str] | None = None) -> dict:
    """新增账号（还没登录，登录后 profile 落到 AUTH_DIR/<key>）。

    purposes 可传多个用途（如 ["pop", "union"]）；不传则按 login_type 单用途。
    """
    key = (key or "").strip() or _next_key()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", key):
        raise ValueError("账号 key 只能用字母/数字/下划线/短横线")
    if any(a["key"] == key for a in ACCOUNTS):
        raise ValueError(f"账号 key 已存在：{key}")
    if purposes is not None:
        ps = _clean_purposes(purposes)
        if not ps:
            raise ValueError("账号用途至少保留一个")
    else:
        ps = []
    lt = str(login_type or "jzt").strip().lower()
    if not ps:
        if lt not in LOGIN_TYPES:
            raise ValueError(f"不支持的账号类型：{login_type}")
        ps = [lt]
    if lt not in LOGIN_TYPES or lt not in ps:
        lt = _pick_login_type(ps)
    label = (label or "").strip() or key
    if show_in_reports is None:
        show = ("jzt" in ps) and ("pop" not in ps)
    else:
        show = ("jzt" in ps) and bool(show_in_reports)
    item = {
        "key": key,
        "label": label,
        "account_id": int(account_id or 0) if "jzt" in ps else 0,
        "login_type": lt,
        "orders_only": ("pop" in ps),
        "show_in_reports": show,
    }
    if ps != [lt]:
        item["purposes"] = ps
    accs = _accounts_payload(ACCOUNTS) + [item]
    save_accounts(accs)
    apply_accounts(accs)
    return get_account(key)


def update_account(key: str, *, label: str | None = None,
                   login_type: str | None = None,
                   show_in_reports: bool | None = None,
                   account_id: int | None = None,
                   purposes: list[str] | None = None) -> dict:
    """更新账号配置（名称 / 用途 / 登录通道 / 控制台报表展示开关 / 账户ID），立即写回 accounts.json。

    purposes 传多选用途（如 ["pop", "union"]）；只传 login_type 时沿用单用途切换的老行为。
    """
    key = str(key or "").strip()
    accs = _accounts_payload(ACCOUNTS)
    hit = next((a for a in accs if a["key"] == key), None)
    if hit is None:
        raise ValueError("账号不存在")
    if label is not None:
        lb = str(label).strip()
        if not lb:
            raise ValueError("名称不能为空")
        hit["label"] = lb
    prev_lt = _infer_login_type(hit)
    prev_ps = _infer_purposes(hit)
    prev_has_jzt = "jzt" in prev_ps
    new_ps: list[str] | None = None
    if purposes is not None:
        new_ps = _clean_purposes(purposes)
        if not new_ps:
            raise ValueError("账号用途至少保留一个")
    if new_ps is not None:
        hit["purposes"] = new_ps
        hit["orders_only"] = ("pop" in new_ps)
        cur_lt = str(hit.get("login_type") or "").strip().lower()
        if login_type is not None:
            lt = str(login_type).strip().lower()
            if lt not in LOGIN_TYPES:
                raise ValueError(f"不支持的账号类型：{login_type}")
            hit["login_type"] = lt if lt in new_ps else _pick_login_type(new_ps)
        elif cur_lt not in LOGIN_TYPES or cur_lt not in new_ps:
            hit["login_type"] = _pick_login_type(new_ps)
        if "jzt" not in new_ps:
            hit["show_in_reports"] = False
            hit["account_id"] = 0
        elif not prev_has_jzt and show_in_reports is None:
            # 新增京准通用途：默认进报表（除非同时还是 POP 订单店）
            hit["show_in_reports"] = ("pop" not in new_ps)
    elif login_type is not None:
        lt = str(login_type).strip().lower()
        if lt not in LOGIN_TYPES:
            raise ValueError(f"不支持的账号类型：{login_type}")
        hit["login_type"] = lt
        hit["purposes"] = [lt]
        if lt == "pop":
            hit["orders_only"] = True
            if show_in_reports is None and prev_lt != "pop":
                hit["show_in_reports"] = False
        elif lt == "union":
            hit["orders_only"] = False
            hit["show_in_reports"] = False
            hit["account_id"] = 0
        else:  # jzt
            hit["orders_only"] = False
            if show_in_reports is None and prev_lt == "union":
                hit["show_in_reports"] = True
    cur_ps = _infer_purposes(hit)
    cur_lt = _infer_login_type(hit)
    if cur_lt not in cur_ps:
        hit["login_type"] = _pick_login_type(cur_ps)
    if "jzt" not in cur_ps:
        hit["show_in_reports"] = False
        hit["account_id"] = 0
    if show_in_reports is not None:
        hit["show_in_reports"] = bool(show_in_reports) if "jzt" in cur_ps else False
    if account_id is not None and "jzt" in cur_ps:
        hit["account_id"] = max(int(account_id or 0), 0)
    save_accounts(accs)
    apply_accounts(accs)
    return get_account(key)


def rename_account(key: str, label: str) -> dict:
    label = (label or "").strip()
    if not label:
        raise ValueError("名称不能为空")
    accs = _accounts_payload(ACCOUNTS)
    hit = next((a for a in accs if a["key"] == key), None)
    if hit is None:
        raise ValueError("账号不存在")
    hit["label"] = label
    save_accounts(accs)
    apply_accounts(accs)
    return get_account(key)


def delete_account(key: str) -> dict:
    if len(ACCOUNTS) <= 1:
        raise ValueError("至少要保留一个账号")
    key = str(key or "")
    accs = [a for a in _accounts_payload(ACCOUNTS) if a["key"] != key]
    if len(accs) == len(ACCOUNTS):
        raise ValueError("账号不存在")
    save_accounts(accs)
    apply_accounts(accs)
    return {"ok": True, "key": key}


def move_account(key: str, direction: str = "up") -> list:
    """调整账号显示顺序（up/down），写回 accounts.json。

    只改顺序，不动「主账号」标记：主账号用 `main: true` 显式记录，顺序变了它也不会跟着变。
    顺序会影响：登录页账号表、控制台数据覆盖表/日历、各页面账号下拉框的排列。
    """
    key = str(key or "")
    keys = [a["key"] for a in ACCOUNTS]
    if key not in keys:
        raise ValueError("账号不存在")
    i = keys.index(key)
    j = i - 1 if str(direction).lower() == "up" else i + 1
    if j < 0 or j >= len(keys):
        return ACCOUNTS                     # 已经在最上/最下，不动
    accs = _accounts_payload(ACCOUNTS)
    accs[i], accs[j] = accs[j], accs[i]
    save_accounts(accs)
    apply_accounts(accs)
    return ACCOUNTS


def set_main_account(key: str) -> dict:
    """把某个账号设为「主账号」（新装/CLI 默认账号、控制台主账号标记）。"""
    key = str(key or "")
    accs = _accounts_payload(ACCOUNTS)
    if not any(a["key"] == key for a in accs):
        raise ValueError("账号不存在")
    for a in accs:
        a["main"] = (a["key"] == key)
    save_accounts(accs)
    apply_accounts(accs)
    return get_account(key)


def set_account_id(key: str, account_id: int) -> bool:
    """登录成功后回填「京准通账户ID」（花费/关键词等接口要用它做 pinIds）。"""
    account_id = int(account_id or 0)
    if account_id <= 0:
        return False
    acc = next((a for a in ACCOUNTS if a["key"] == key), None)
    if acc is None or int(acc.get("account_id") or 0) == account_id:
        return False
    accs = _accounts_payload(ACCOUNTS)
    for a in accs:
        if a["key"] == key:
            a["account_id"] = account_id
    save_accounts(accs)
    apply_accounts(accs)
    return True


EXCEL_PATH = excel_path()


def ensure_dirs() -> None:
    for d in (DATA_DIR, AUTH_DIR, CONFIG_DIR, DAILY_DIR, REPORT_DIR, TMP_DIR):
        Path(d).mkdir(parents=True, exist_ok=True)
    use_tmp_dir()


def use_tmp_dir() -> str:
    """把进程的临时目录钉到工作区内。

    Playwright 启动浏览器时会用 tempfile 建 playwright-artifacts-XXXX 目录；
    如果系统的 TEMP 不可写（受限沙箱、只读根文件系统等），登录/抓取会直接 EPERM 失败。
    这里统一改到 <DATA_DIR>/tmp，容器内外都稳。
    """
    p = str(TMP_DIR)
    try:
        Path(p).mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001
        return p
    os.environ["TMPDIR"] = p
    os.environ["TEMP"] = p
    os.environ["TMP"] = p
    try:
        import tempfile
        tempfile.tempdir = p
    except Exception:  # noqa: BLE001
        pass
    return p


def _costs_key(date_from: str, date_to: str) -> str:
    """区间 → 缓存文件名主体。没给区间就是接口默认窗口（近 30 天），单独一份。"""
    if not date_from and not date_to:
        return "default"
    return f"{date_from or 'any'}__{date_to or 'any'}"


def _costs_range_file(date_from: str, date_to: str) -> Path:
    return COSTS_CACHE_DIR / f"costs_{_costs_key(date_from, date_to)}.json"


def _costs_cache_read(date_from: str = "", date_to: str = "") -> dict:
    """读成本缓存：给了区间就读**该区间**那份，不给就读「最近一次拉到的」。

    区间文件还没有、而老的全局文件正好是同一区间（升级到按区间存放之前的缓存）时，
    把它搬过去，免得升级后白跑一次接口。
    """
    if not date_from and not date_to:
        try:
            return json.loads(COSTS_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
    try:
        return json.loads(_costs_range_file(date_from, date_to).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    legacy = _costs_cache_read()
    q = (legacy or {}).get("_query") or {}
    if (legacy or {}).get("skus") and q.get("date_from", "") == date_from \
            and q.get("date_to", "") == date_to:
        _costs_cache_write(legacy, date_from, date_to)
        return legacy
    return {}


def costs_cached(date_from: str = "", date_to: str = "") -> dict | None:
    """本区间的成本表在不在本地。**只读文件**：不发请求、不起线程，给 HTTP 请求线程用。"""
    data = _costs_cache_read(date_from, date_to)
    return data if data.get("skus") else None


def _costs_find_overlap(date_from: str, date_to: str) -> dict:
    """找一份「日期区间有重叠、且按区间拉过」的成本表，避免借用 default/无关区间。

    优先级：完全覆盖 > 重叠天数最多 > 结束日最接近。只收 _unranged != True 的表
    （默认窗口那份是全量历史均价，拿它算某天的到手结算价会虚高）。
    """
    if not (date_from and date_to):
        return {}
    import datetime as dt
    try:
        q0 = dt.date.fromisoformat(date_from)
        q1 = dt.date.fromisoformat(date_to)
    except ValueError:
        return {}
    if q1 < q0:
        q0, q1 = q1, q0
    best, best_score = {}, None
    for p in COSTS_CACHE_DIR.glob("costs_*.json"):
        if p.name == "costs_default.json":
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(d, dict) or not d.get("skus") or d.get("_unranged"):
            continue
        q = d.get("_query") or {}
        try:
            r0 = dt.date.fromisoformat(q.get("date_from") or "")
            r1 = dt.date.fromisoformat(q.get("date_to") or "")
        except ValueError:
            continue
        lo, hi = max(q0, r0), min(q1, r1)
        if hi < lo:
            continue
        overlap = (hi - lo).days + 1
        covers = 1 if (r0 <= q0 and r1 >= q1) else 0
        score = (covers, overlap, -abs((r1 - q1).days))
        if best_score is None or score > best_score:
            best, best_score = d, score
    return best


_COSTS_REF_CACHE: dict = {"at": 0.0, "data": {}}


def _costs_ref_rows() -> dict:
    """每个 SKU 的「最近一版正常成本行」：取按区间拉过的快照里，总成本不低于中位数一半的最新一条。

    不能拿 costs_cache.json 当参照：它可能就是刚拉坏的那份（12-10 的葫芦货款只有 2.6）。
    """
    now = time.time()
    if _COSTS_REF_CACHE["data"] and now - _COSTS_REF_CACHE["at"] < 3600:
        return _COSTS_REF_CACHE["data"]
    keys = ("_goodsCost", "shipping", "package", "labor", "fixed")
    samples: dict = {}
    for p in COSTS_CACHE_DIR.glob("costs_*.json"):
        if p.name == "costs_default.json":
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(d, dict) or not d.get("skus") or d.get("_unranged"):
            continue
        q = d.get("_query") or {}
        for sid, rec in d["skus"].items():
            try:
                total = sum(float(rec.get(k) or 0) for k in keys)
            except (TypeError, ValueError):
                continue
            if total <= 0:
                continue
            stamp = str(rec.get("_lastDate") or q.get("date_to")
                        or rec.get("_fetched_at") or "")
            samples.setdefault(sid, []).append((stamp, total, rec))
    out: dict = {}
    for sid, rows in samples.items():
        totals = sorted(t for _s, t, _r in rows)
        med = totals[len(totals) // 2]
        good = [(s, r) for s, t, r in rows if t >= med * 0.5]
        if not good:
            continue
        _s, r = max(good, key=lambda x: x[0])
        out[sid] = {k: r.get(k) for k in keys + ("supply", "supplyGross", "platformRate")
                    if isinstance(r.get(k), (int, float))}
    _COSTS_REF_CACHE.update({"at": now, "data": out})
    return out


def _guard_costs_drop(data: dict, ref: dict) -> dict:
    """拦掉「单件成本骤降」的成本行：用该 SKU 最近一版正常成本兜底。

    只防骤降（新总成本 < 参照的 50%）：供货方某几天的脏记录会把区间均价拉低，
    例如葫芦 11-05~11-11 货款从 6.5 掉到 0.3~2.6，月毛利因此虚高。
    """
    skus = data.get("skus") or {}
    ref_skus = _costs_ref_rows() or ((ref or {}).get("skus") or {})
    if not skus or not ref_skus:
        return data
    keys = ("_goodsCost", "shipping", "package", "labor", "fixed")
    warn: list = []
    for sid, rec in list(skus.items()):
        r = ref_skus.get(sid) or {}
        try:
            new_total = sum(float(rec.get(k) or 0) for k in keys)
            ref_total = sum(float(r.get(k) or 0) for k in keys)
        except (TypeError, ValueError):
            continue
        if new_total <= 0 or ref_total <= 0 or new_total >= ref_total * 0.5:
            continue
        for k in keys:
            v = r.get(k)
            if isinstance(v, (int, float)) and v >= 0:
                rec[k] = round(float(v), 4)
        # 成本行不可信时，同一行的 supply 也可能是跨期均价：只降不升，避免把收入换高
        cur_sup = rec.get("supply")
        ref_sup = r.get("supply")
        if (isinstance(cur_sup, (int, float)) and isinstance(ref_sup, (int, float))
                and cur_sup > 0 and ref_sup > 0):
            rec["supply"] = min(float(cur_sup), float(ref_sup))
        warn.append({"skuId": sid, "name": rec.get("_name") or "",
                     "used": round(ref_total, 2), "rejected": round(new_total, 2),
                     "kind": "drop"})
    if warn:
        data.setdefault("_guard", []).extend(warn)
    return data


def _costs_cache_write(data: dict, date_from: str = "", date_to: str = "") -> None:
    """区间文件 + 「最近一次」两份都写（后者给状态页和成本护栏对比用）。

    ⚠️ `_unranged` 的表（带区间请求失败、退化成整表历史均价）**不写区间文件**：
    否则下一次 load_costs 会把它当作「本区间表」直接使用，保本线按历史均价算偏
    （实测黑紫土豆5斤保本 6.09 vs 真实 4.04；整表 61/272 个 SKU 偏差 >5%）。
    """
    targets = [COSTS_CACHE_FILE]
    if (date_from or date_to) and not data.get("_unranged"):
        targets.insert(0, _costs_range_file(date_from, date_to))
    for p in targets:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
        except Exception:  # noqa: BLE001
            pass


def _guard_costs(data: dict, prev: dict) -> dict:
    """拦掉「单件货款成本突然暴涨」的 SKU：沿用上一版，避免上游一天脏数据毁掉整月利润。

    判据（三条同时满足才拦）：新值 > 旧值 × 3、新值 > 到手结算价 × 1.5、旧值本身有效。
    实测 2026-10-26 供货方接口把两个西兰苔 SKU 的 _goodsCost 从 ~16 元改成 829 元
    （整月均值被拉到 116.8），利润表因此算出 -101 元/件的假亏损。
    命中的 SKU 会留在 data["_guard"] 里，报表备注会列出来。
    """
    new_skus = data.get("skus") or {}
    prev_skus = (prev or {}).get("skus") or {}
    if not new_skus or not prev_skus:
        return data
    warn: list = []
    for sid, rec in list(new_skus.items()):
        old = prev_skus.get(sid) or {}
        try:
            n = float(rec.get("_goodsCost") or 0)
            o = float(old.get("_goodsCost") or 0)
            sup = float(rec.get("supply") or 0)
        except (TypeError, ValueError):
            continue
        if n <= 0 or o <= 0 or sup <= 0:
            continue
        if n > o * 3 and n > sup * 1.5:
            new_skus[sid] = dict(rec, _goodsCost=o, _guardedGoodsCost=n)
            warn.append({"skuId": sid, "name": rec.get("_name") or "",
                         "used": round(o, 2), "rejected": round(n, 2)})
    if warn:
        data["_guard"] = warn
    return data


def _norm_cost_skus(skus) -> list[str]:
    """规范化 SKU 列表：接受 list/tuple 或「逗号/空格/中文逗号」分隔的字符串。"""
    if not skus:
        return []
    if isinstance(skus, str):
        parts = re.split(r"[,，\s]+", skus)
    else:
        parts = list(skus)
    out, seen = [], set()
    for x in parts:
        s = str(x or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _costs_fetch(date_from: str = "", date_to: str = "", skus=None, refresh: bool = False) -> dict:
    """拉供货方 ERP 的 SKU 成本接口；任何异常都抛给调用方处理。

    新接口（2026-12 起）：
      - `sku=` 可只取指定 SKU（逗号/空格分隔），未命中的进 `meta.sku_missing`；
      - 返回 `unitProfit`（单件毛利）、`periodProfit`（区间毛利合计）、`_period`
        （range=区间有成交 / all=区间无成交用全量兜底 / spec=入仓品仅资料价）；
      - 上游有快照缓存（区间 10 分钟、全量 1 小时）；改完商品编码要立即生效时传 `refresh=True`。
    """
    import time
    import urllib.parse
    import urllib.request

    headers = {"Accept": "application/json", "User-Agent": "jd-roi/1.0"}
    if COSTS_TOKEN:
        headers["X-Api-Token"] = COSTS_TOKEN
    sku_list = _norm_cost_skus(skus)
    timeout = max(COSTS_TIMEOUT, COSTS_REFRESH_TIMEOUT) if refresh else COSTS_TIMEOUT

    def _get(query: dict) -> dict:
        url = COSTS_URL
        if query:
            url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(query)}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    qs = {}
    if date_from:
        qs["date_from"] = date_from
    if date_to:
        qs["date_to"] = date_to
    if sku_list:
        qs["sku"] = ",".join(sku_list)
    if refresh:
        qs["refresh"] = 1
    unranged = False
    try:
        data = _get(qs)
    except Exception:  # noqa: BLE001
        # 兜底：区间请求失败就退成「不带区间」再取一次（该接口本来也返回整张成本表）
        if not qs or set(qs) <= {"refresh"}:
            raise
        fallback = {k: v for k, v in qs.items() if k in ("sku",)}
        data = _get(fallback)
        unranged = True
    if not isinstance(data, dict) or not isinstance(data.get("skus"), dict):
        raise ValueError(f"成本接口返回结构异常：{str(data)[:160]}")
    # 护栏要和「同一区间的上一版」比：不同区间的均价本来就不同，跨区间比会误报
    data = _guard_costs(data, _costs_cache_read(date_from, date_to) or _costs_cache_read())
    data["_fetched_at"] = time.time()
    # _query 必须如实记录「这份表到底是按什么区间算的」：退步取整表时区间没生效，
    # 就不能冒充是本区间的表 —— 报表要靠它判断成本口径是否对得上。
    data["_query"] = ({"date_from": "", "date_to": ""} if unranged
                      else {"date_from": date_from, "date_to": date_to})
    if sku_list:
        data["_query"]["sku"] = sku_list
    if unranged:
        data["_unranged"] = True
    return data


def costs_missing_skus(costs: dict) -> list[str]:
    """请求了但上游没找到的 skuId（`meta.sku_missing`），供下游提示补建商品编码。"""
    meta = (costs or {}).get("meta") or (costs or {}).get("_meta") or {}
    return [str(x) for x in (meta.get("sku_missing") or [])]


def _costs_sku_cache_file(skus: list[str], date_from: str, date_to: str) -> Path:
    import hashlib
    key = hashlib.md5(",".join(sorted(skus)).encode("utf-8")).hexdigest()[:10]
    return COSTS_CACHE_DIR / f"costs_sku_{_costs_key(date_from, date_to)}_{key}.json"


def load_costs_skus(skus, date_from: str = "", date_to: str = "", force: bool = False,
                    refresh: bool = False) -> dict:
    """只拉指定 SKU 的成本（`sku=` 过滤）：快照命中时 <1s，供按需查成本/补成本用。

    返回结构与 load_costs 一致（skus 里只含命中的 SKU），`meta.sku_missing` 列出未命中的。
    带独立的小缓存文件，TTL 与区间表一致（10 分钟）。
    """
    global COSTS_SOURCE
    sku_list = _norm_cost_skus(skus)
    if not sku_list or not COSTS_URL:
        return {}
    rng = f"{date_from or '—'} ~ {date_to or '—'}"
    fp = _costs_sku_cache_file(sku_list, date_from, date_to)
    cached: dict = {}
    if not force:
        try:
            cached = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cached = {}
    if cached.get("skus") and not refresh:
        age = time_ago(cached.get("_fetched_at"))
        if age < COSTS_TTL_RANGE:
            COSTS_SOURCE = {"kind": "本地缓存（SKU）",
                            "detail": f"{len(sku_list)} 个 SKU｜{rng}｜{int(age / 60)} 分钟前拉取"}
            return cached
    try:
        t0 = time.time()
        data = (_costs_fetch(date_from, date_to, skus=sku_list, refresh=refresh) if refresh
                else _costs_fetch(date_from, date_to, skus=sku_list))
        try:
            fp.parent.mkdir(parents=True, exist_ok=True)
            tmp = fp.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(fp)
        except Exception:  # noqa: BLE001
            pass
        COSTS_SOURCE = {"kind": "供货方接口（SKU）",
                        "detail": f"{len(sku_list)} 个 SKU｜{rng}｜命中 "
                                  f"{len(data.get('skus') or {})} 个"
                                  f"｜耗时 {time.time() - t0:.1f}s"}
        return data
    except Exception as e:  # noqa: BLE001
        if cached.get("skus"):
            COSTS_SOURCE = {"kind": "本地缓存（SKU）",
                            "detail": f"接口失败（{type(e).__name__}），沿用 {rng} 的 SKU 表"}
            return cached
        print(f"[成本表] 按 SKU 拉取失败 {sku_list[:5]}：{type(e).__name__}: {e}")
        return {}


def costs_unit_map() -> dict:
    """手工换算表 config/costs_units.json：{"<skuId>": 每 1 个京东售卖件 = 几个 ERP 计量单位}。

    默认全部按 1:1，因为实测只有 1:1 成立：按 ERP出库件数÷商智京东件数（1.5~4.2 倍）换算后，
    到手结算价会**高于**消费者实付价，显然不对 —— 那个比值差的是 ERP 里混入了其他渠道销量。
    供货方若确认某个 SKU 真是「1 件 = N 袋」，在这里（或接口的 unitsPerSale）填 N 即可。
    """
    p = CONFIG_DIR / "costs_units.json"
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for k, v in (raw or {}).items():
        try:
            out[str(k)] = float(v)
        except (TypeError, ValueError):
            pass
    return out


_costs_lock = threading.Lock()
_costs_pending: set = set()


def _costs_refresh_async(date_from: str, date_to: str) -> None:
    """后台按新区间重拉成本表，不阻塞当前这一次请求。同一个区间只排一次。"""
    key = (date_from, date_to)
    with _costs_lock:
        if key in _costs_pending:
            return
        _costs_pending.add(key)

    def run() -> None:
        t0 = time.time()
        try:
            data = _costs_fetch(date_from, date_to)
            _costs_cache_write(data, date_from, date_to)
            print(f"[成本表] 后台刷新完成 {date_from} ~ {date_to}："
                  f"{len(data.get('skus') or {})} 个 SKU，耗时 {time.time() - t0:.1f}s", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[成本表] 后台刷新失败 {date_from} ~ {date_to}（保留旧表）："
                  f"{type(e).__name__}: {e}", flush=True)
        finally:
            with _costs_lock:
                _costs_pending.discard(key)

    threading.Thread(target=run, daemon=True, name="costs-refresh").start()


def load_costs(date_from: str = "", date_to: str = "", force: bool = False,
               skus=None, refresh: bool = False) -> dict:
    """每个 SKU 的真实成本：远端接口优先 → 本地缓存 → config/costs.json → 空（全店口径）。

    返回结构：{"default": {...}, "skus": {"<skuId>": {"supply":…, "_goodsCost":…}},
    外加 "_source"/"updatedAt" 等说明字段，供报表标注成本口径来源。
    接口口径：**到手结算价 supply = 京东结算给我们的每件金额（收入，已扣点）**，
    _goodsCost 才是我方货款成本 —— 见《SKU成本接口对接说明.md》第 2 节。
    新接口另外返回 `unitProfit`（单件毛利）、`periodProfit`（区间毛利合计）、`_period`
    （range/all/spec），分析层优先用 `unitProfit` 算保本线（运费/包材的历史均值波动大，
    直接加减会算出像 90 元运费这种脏值）。

    `skus`：只查指定 SKU（走 `load_costs_skus`，快照命中 <1s）；
    `refresh=True`：让上游重算（refresh=1，约 30s，仅改完商品编码需立即生效时用）。

    性能约定：上游有快照缓存（区间 10 分钟、全量 1 小时，命中 ~0.16s），
    本地 TTL 与之对齐（COSTS_TTL_RANGE / COSTS_TTL_FULL）。除了「本地无表」和
    force/refresh 之外，一律**先用本地已有的表秒出**，过期丢给后台线程刷新。

    区间隔离：每个区间一份缓存（见 COSTS_CACHE_DIR），本区间没拉过时宁可明说
    「借用了另一个区间的均价」，也不再悄悄覆盖别人的表 —— 否则拼接/断点续抓出来的
    毛利会是两种区间均价的混合值，看着像数据，其实对不上任何一天。
    """
    global COSTS_SOURCE
    if skus:
        return load_costs_skus(skus, date_from, date_to, force=force, refresh=refresh)
    if COSTS_URL:
        rng = f"{date_from or '—'} ~ {date_to or '—'}"
        ttl = COSTS_TTL_RANGE if (date_from and date_to) else COSTS_TTL_FULL
        own = _costs_cache_read(date_from, date_to)      # 本区间的表
        # _unranged 的表是整表历史均价（未按区间），不能当作本区间表直接用；
        # 之前只判 skus 非空 → 退化的历史均价被当成本区间成本，保本线整体失真
        own_has = bool(own.get("skus")) and not own.get("_unranged")
        own_age = time_ago(own.get("_fetched_at"))
        latest = _costs_cache_read()                     # 最近一次拉到的（可能是别的区间）
        latest_has = bool(latest.get("skus"))
        # 本区间没拉过时，优先借「日期有重叠、且按区间拉过」的表，
        # 不能直接借 default 全量历史均价：那会把到手结算价算高（12-07 实测 21.6 vs 19.0）。
        overlap = _costs_find_overlap(date_from, date_to)
        overlap_has = bool(overlap.get("skus"))
        failed = None
        if force or not (own_has or overlap_has or latest_has):
            # 用户显式要求刷新，或本地一份都没有：只能同步等接口
            try:
                t0 = time.time()
                fresh = (_costs_fetch(date_from, date_to, refresh=refresh) if refresh
                         else _costs_fetch(date_from, date_to))
                _costs_cache_write(fresh, date_from, date_to)
                fq = (fresh.get("_query") or {})
                COSTS_SOURCE = {"kind": "供货方接口",
                                "detail": f"{COSTS_URL}｜请求 {rng}｜实取 "
                                          f"{fq.get('date_from') or '默认窗口'} ~ "
                                          f"{fq.get('date_to') or '默认窗口'}｜"
                                          f"updatedAt {fresh.get('updatedAt', '—')}"
                                          f"｜耗时 {time.time() - t0:.1f}s"
                                          + ("｜⚠ 未按区间（整表历史均价），保本线可能有偏差"
                                             if fresh.get("_unranged") else "")}
                return _guard_costs_drop(fresh, latest)
            except Exception as e:  # noqa: BLE001  断网/Token 失效/5xx 都走缓存，不阻断报表
                print(f"[成本表] 接口拉取失败，改用本地缓存/costs.json：{type(e).__name__}: {e}")
                failed = e
        if own_has:
            if failed:
                COSTS_SOURCE = {"kind": "本地缓存",
                                "detail": f"接口失败（{type(failed).__name__}: {failed}），"
                                          f"沿用 {rng} 的成本表（{int(own_age / 60)} 分钟前）"}
            elif own_age < ttl:
                COSTS_SOURCE = {"kind": "本地缓存",
                                "detail": f"{rng} 的成本表，{int(own_age / 60)} 分钟前拉取"}
            else:
                age_txt = (f"{int(own_age / 3600)} 小时" if own_age >= 3600
                           else f"{int(own_age / 60)} 分钟")
                COSTS_SOURCE = {"kind": "本地缓存",
                                "detail": f"{rng} 的成本表已 {age_txt}，"
                                          f"先用旧值出报表，已在后台按本区间刷新"}
                _costs_refresh_async(date_from, date_to)
            return _guard_costs_drop(own, latest)
        if overlap_has:
            oq = overlap.get("_query") or {}
            o_age = time_ago(overlap.get("_fetched_at"))
            COSTS_SOURCE = {"kind": "本地缓存（借用区间）",
                            "detail": f"{rng} 的成本表本地还没拉过，先用 "
                                      f"{oq.get('date_from')} ~ {oq.get('date_to')} "
                                      f"的区间均价（{int(o_age / 60)} 分钟前）立即出报表，"
                                      f"已在后台按 {rng} 拉取，拉完再查即以本区间为准"}
            _costs_refresh_async(date_from, date_to)
            return _guard_costs_drop(overlap, latest)
        if latest_has:
            # 本区间还没拉过：先借最近一版立即出报表（不白屏），并在后台补本区间的表。
            # 「借」必须写在明面上，报表与成本面板都能看到这个口径差。
            lq = latest.get("_query") or {}
            l_age = time_ago(latest.get("_fetched_at"))
            if failed:
                COSTS_SOURCE = {"kind": "本地缓存",
                                "detail": f"接口失败（{type(failed).__name__}: {failed}），"
                                          f"借用 {lq.get('date_from') or '—'} ~ "
                                          f"{lq.get('date_to') or '—'} 的成本表"
                                          f"（{int(l_age / 60)} 分钟前）"}
            else:
                COSTS_SOURCE = {"kind": "本地缓存（借用区间）",
                                "detail": f"{rng} 的成本表本地还没拉过，先用 "
                                          f"{lq.get('date_from') or '—'} ~ "
                                          f"{lq.get('date_to') or '—'} 的均价"
                                          f"（{int(l_age / 60)} 分钟前）立即出报表，"
                                          f"已在后台按 {rng} 拉取，拉完再查即以本区间为准"
                                          + ("｜⚠ 该表未按区间（整表历史均价），保本线可能有偏差"
                                             if latest.get("_unranged") else "")}
                _costs_refresh_async(date_from, date_to)
            return latest
    if COSTS_FILE.exists():
        try:
            data = json.loads(COSTS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("skus"):
                COSTS_SOURCE = {"kind": "config/costs.json", "detail": str(COSTS_FILE)}
                return data
        except Exception as e:  # noqa: BLE001
            COSTS_SOURCE = {"kind": "全店口径", "detail": f"costs.json 解析失败：{e}"}
    return {}


def time_ago(ts) -> float:
    """时间戳距今秒数；无效值返回无穷大（视为过期）。"""
    import time
    try:
        return max(0.0, time.time() - float(ts))
    except (TypeError, ValueError):
        return float("inf")


# ---------------- 统一时间源（必须走 TZ，绝不能用裸 datetime.now()） ----------------
# 血泪教训：Windows 上 Python 的 datetime.now() 由「进程本地时区」决定，而进程时区
# 可能被环境变量 TZ（如 UTC）污染；Windows CRT 又未必认 TZ=Asia/Shanghai 这种 IANA 名。
# 结果：容器/后台进程跑到 UTC 时区 → today() 比真实日期少一天 → 每晚抓的是「前天」。
# 因此所有「业务日期」计算一律走本模块的 now()/today()，显式用 ZoneInfo(TZ)。
def _tzinfo():
    """解析 settings.TZ 得到 tzinfo；失败退回固定 +08:00。"""
    from datetime import timezone, timedelta
    name = TZ or "Asia/Shanghai"
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001
        # 常见别名兜底，最后退回北京时间
        if name in ("Asia/Shanghai", "PRC", "CTT", "Asia/Chongqing", "Asia/Chungking"):
            return timezone(timedelta(hours=8))
        return timezone(timedelta(hours=8))


_TZINFO = None


def now():
    """带目标时区的当前时间（aware）。业务上一切「现在」都用它。"""
    global _TZINFO
    from datetime import datetime
    if _TZINFO is None:
        _TZINFO = _tzinfo()
    return datetime.now(_TZINFO)


def today():
    """目标时区下的当前日期（date）。"""
    return now().date()


def now_iso(timespec: str = "seconds") -> str:
    """目标时区当前时间 ISO 字符串（不带 offset，保持与既有落盘格式兼容）。"""
    return now().replace(tzinfo=None).isoformat(timespec=timespec)


def now_str(fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    return now().strftime(fmt)
