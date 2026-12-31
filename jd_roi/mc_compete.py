# -*- coding: utf-8 -*-
"""营销中心收品池 · 竞品销量采集、本地快照缓存与智能对标模块。

数据源：
  京东营销中心活动报名页（默认「便宜包邮-长期资源位」activityId=101682440, areaId=357902）
  https://mc.jd.com/shopAdmin/industry/detail/{activityId}?areaId={areaId}&activityId={activityId}&tabType=2

抓取机制：
  * 通过 Playwright 打开真实页面，安全关闭协议弹窗（只点「取消」或关闭按钮，绝不点「确认授权并报名」）。
  * 在「添加商品」抽屉中选定场次（今天）+ 促销开始时间 + 促销时长后点击「确定设置」，
    拦截一次 `oac-shop.jd.com/openness/selection/pagingQuerySkuList4Http` 请求体
    （自动带齐最新 batchId / successRuleIds / venderId / 采销白名单）。
  * 复用浏览器登录态 `fetch()` 顺序翻页（pageSize=200 → 回退 100 → 50），
    页间 0.8~1.5s 随机抖动，支持随时取消；取消或失败绝不落盘。

缓存路径：
  data/mc_compete/<account>_<areaId>/<YYYY-MM-DD>.json.gz   按天快照（永不自动删除）
  data/mc_compete/config.json                               抓取配置
  data/mc_compete/custom_matches.json                       用户锁定/排除/自定义关键词
"""
from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import random
import re
import threading
import time
import urllib.parse
from functools import lru_cache
from pathlib import Path

from . import pricewatch, report2, settings

POOL_API = "https://oac-shop.jd.com/openness/selection/pagingQuerySkuList4Http"
VENDER_API = "https://ma.shop.jd.com/v1/common/getVenderInfo"
SCHEMA = 1
SLEEP_MIN, SLEEP_MAX = 0.8, 1.5
MAX_PAGES = 60

DEFAULT_CONFIG = {
    "activityId": 101682440,
    "areaId": 357902,
    "startTime": "00:00:00",
    "duration": "7天",
    "defaultAccount": "main",
    "accounts": ["main"],
    "sourceUrl": (
        "https://mc.jd.com/shopAdmin/industry/detail/101682440"
        "?areaId=357902&activityId=101682440&tabType=2&venderId=1000475162"
    ),
}

_SUPPLIER_RE = re.compile(r"报名人[:：]\s*\d+[:：]\s*(.+?)(?=进行|报名|[\s（(，,。;；]|$)")

_JS_FETCH_POOL = """
async ({url, body}) => {
  const r = await fetch(url, {
    method: 'POST',
    credentials: 'include',
    headers: {'Content-Type': 'application/json', 'accept': 'application/json, text/plain, */*'},
    body: JSON.stringify(body)
  });
  return {status: r.status, text: await r.text()};
}
"""

_JS_GET_VENDER = """
async (url) => {
  const r = await fetch(url, {credentials: 'include', headers: {'accept': 'application/json'}});
  return {status: r.status, text: await r.text()};
}
"""

# ---------------------------------------------------------------- 后台任务状态
_WRITE_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
_CANCEL = threading.Event()
_JOB: dict = {
    "running": False,
    "startedAt": None,
    "finishedAt": None,
    "progress": "",
    "done": 0,
    "total": 0,
    "currentAccount": "",
    "error": None,
    "cancelled": False,
    "result": None,
    "log": [],
}


class Cancelled(Exception):
    """用户取消：禁止写入快照。"""


# ---------------------------------------------------------------- 基础工具
def _f(v, d: float = 0.0) -> float:
    try:
        if v is None or v == "":
            return d
        return float(v)
    except (TypeError, ValueError):
        return d


def _i(v, d: int = 0) -> int:
    try:
        if v is None or v == "":
            return d
        return int(round(float(v)))
    except (TypeError, ValueError):
        return d


def _opt_f(v) -> float | None:
    if v is None or v == "" or v == "-":
        return None
    try:
        n = float(v)
        return round(n, 2)
    except (TypeError, ValueError):
        return None


def _opt_price(v) -> float | None:
    """价格字段清洗：京东常用 9999999999 / -1 / 0 表示「无30天最低价」。"""
    n = _opt_f(v)
    if n is None or n <= 0 or n >= 999999:
        return None
    return n


def _norm_day(s: str | None) -> str:
    txt = str(s or "").strip()[:10]
    if re.match(r"^\d{4}-\d{2}-\d{2}$", txt):
        return txt
    return settings.today().isoformat()


def _data_root() -> Path:
    d = Path(settings.DATA_DIR) / "mc_compete"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _config_path() -> Path:
    return _data_root() / "config.json"


def _custom_path() -> Path:
    return _data_root() / "custom_matches.json"


def _pool_dir(account: str, area_id: int | str) -> Path:
    safe_acc = re.sub(r"[^a-zA-Z0-9_-]", "", str(account or "main")) or "main"
    safe_area = re.sub(r"[^0-9]", "", str(area_id or DEFAULT_CONFIG["areaId"])) or str(DEFAULT_CONFIG["areaId"])
    return _data_root() / f"{safe_acc}_{safe_area}"


def _snapshot_path(account: str, area_id: int | str, day: str) -> Path:
    return _pool_dir(account, area_id) / f"{_norm_day(day)}.json.gz"


def _acct_label(key: str) -> str:
    try:
        for a in settings.ACCOUNTS:
            if a.get("key") == key:
                return str(a.get("label") or key)
    except Exception:  # noqa: BLE001
        pass
    return key


def _img_url(raw: str | None) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith("//"):
        return "https:" + s
    if s.startswith("http://") or s.startswith("https://"):
        return s.replace("http://", "https://", 1)
    if s.startswith("/"):
        return "https://img10.360buyimg.com/n7" + s
    if s.startswith("jfs/"):
        return "https://img10.360buyimg.com/n7/" + s
    return "https://img10.360buyimg.com/n7/" + s


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _atomic_write_gz(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(tmp, "wb", compresslevel=6) as f:
        f.write(raw)
    tmp.replace(path)


def _read_json(path: Path, default):
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _read_gz(path: Path) -> dict | None:
    try:
        if not path.exists():
            return None
        with gzip.open(path, "rt", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- URL 解析与配置
def parse_mc_url(url: str) -> dict:
    """从营销中心活动详情 URL 解析 activityId / areaId / venderId。"""
    raw = str(url or "").strip()
    out: dict = {}
    if not raw:
        return out
    try:
        parsed = urllib.parse.urlparse(raw)
        qs = urllib.parse.parse_qs(parsed.query)
        m = re.search(r"/detail/(\d+)", parsed.path or "")
        if m:
            out["activityId"] = int(m.group(1))
        if qs.get("activityId") and str(qs["activityId"][0]).isdigit():
            out["activityId"] = int(qs["activityId"][0])
        if qs.get("areaId") and str(qs["areaId"][0]).isdigit():
            out["areaId"] = int(qs["areaId"][0])
        if qs.get("venderId") and str(qs["venderId"][0]).isdigit():
            out["venderId"] = str(qs["venderId"][0])
    except Exception:  # noqa: BLE001
        pass
    if "activityId" not in out:
        m = re.search(r"activityId=(\d+)", raw)
        if m:
            out["activityId"] = int(m.group(1))
    if "areaId" not in out:
        m = re.search(r"areaId=(\d+)", raw)
        if m:
            out["areaId"] = int(m.group(1))
    return out


def get_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    saved = _read_json(_config_path(), {})
    if isinstance(saved, dict):
        for k in ("activityId", "areaId"):
            if saved.get(k) not in (None, "") and str(saved.get(k)).isdigit():
                cfg[k] = int(saved[k])
        for k in ("startTime", "duration", "defaultAccount", "sourceUrl"):
            if saved.get(k):
                cfg[k] = str(saved[k]).strip()
        if isinstance(saved.get("accounts"), list):
            valid_keys = {a["key"] for a in settings.ad_accounts()}
            accs = [str(x) for x in saved["accounts"] if str(x) in valid_keys]
            if accs:
                cfg["accounts"] = list(dict.fromkeys(accs))
    valid_keys = [a["key"] for a in settings.ad_accounts()]
    if cfg["defaultAccount"] not in valid_keys and valid_keys:
        cfg["defaultAccount"] = valid_keys[0]
    if not cfg["accounts"] and valid_keys:
        cfg["accounts"] = [cfg["defaultAccount"]]
    return cfg


def save_config(patch: dict) -> dict:
    if not isinstance(patch, dict):
        patch = {}
    cur = get_config()
    url = str(patch.get("sourceUrl") or patch.get("url") or "").strip()
    if url:
        parsed = parse_mc_url(url)
        if parsed.get("activityId"):
            cur["activityId"] = int(parsed["activityId"])
        if parsed.get("areaId"):
            cur["areaId"] = int(parsed["areaId"])
        cur["sourceUrl"] = url
    if patch.get("activityId") not in (None, "") and str(patch.get("activityId")).isdigit():
        cur["activityId"] = int(patch["activityId"])
    if patch.get("areaId") not in (None, "") and str(patch.get("areaId")).isdigit():
        cur["areaId"] = int(patch["areaId"])
    if patch.get("startTime"):
        st = str(patch["startTime"]).strip()
        if re.match(r"^\d{2}:\d{2}:\d{2}$", st):
            cur["startTime"] = st
    if patch.get("duration"):
        dur = str(patch["duration"]).strip()
        if dur in ("1天", "7天", "15天", "30天", "60天"):
            cur["duration"] = dur
    valid_keys = {a["key"] for a in settings.ad_accounts()}
    if isinstance(patch.get("accounts"), list):
        accs = [str(x) for x in patch["accounts"] if str(x) in valid_keys]
        if not accs:
            raise ValueError("至少需要选择 1 个有效账号")
        cur["accounts"] = list(dict.fromkeys(accs))
        if cur["defaultAccount"] not in cur["accounts"]:
            cur["defaultAccount"] = cur["accounts"][0]
    if patch.get("defaultAccount") and str(patch["defaultAccount"]) in valid_keys:
        cur["defaultAccount"] = str(patch["defaultAccount"])
        if cur["defaultAccount"] not in cur["accounts"]:
            cur["accounts"].insert(0, cur["defaultAccount"])
    cur["updatedAt"] = settings.now_iso()
    with _WRITE_LOCK:
        _atomic_write_json(_config_path(), cur)
    return cur


# ---------------------------------------------------------------- 自定义竞品配置
def load_custom_matches() -> dict:
    raw = _read_json(_custom_path(), {})
    return raw if isinstance(raw, dict) else {}


def get_custom_match(own_sku: str) -> dict:
    sku = str(own_sku or "").strip()
    raw = load_custom_matches().get(sku) or {}
    if not isinstance(raw, dict):
        raw = {}
    return {
        "pinned": [str(x) for x in (raw.get("pinned") or []) if str(x).strip()],
        "excluded": [str(x) for x in (raw.get("excluded") or []) if str(x).strip()],
        "keywords": [str(x).strip() for x in (raw.get("keywords") or []) if str(x).strip()],
    }


def update_custom_match(own_sku: str, *, action: str, comp_sku: str = "",
                        keywords: list[str] | None = None) -> dict:
    """更新某个自有 SKU 的锁定/排除竞品或自定义匹配词。

    action: pin | unpin | exclude | unexclude | set_keywords | clear_keywords | reset
    """
    sku = str(own_sku or "").strip()
    comp = str(comp_sku or "").strip()
    if not sku:
        raise ValueError("缺少 own_sku")
    with _WRITE_LOCK:
        all_data = load_custom_matches()
        entry = {
            "pinned": list(dict.fromkeys(str(x) for x in ((all_data.get(sku) or {}).get("pinned") or []) if x)),
            "excluded": list(dict.fromkeys(str(x) for x in ((all_data.get(sku) or {}).get("excluded") or []) if x)),
            "keywords": [str(x).strip() for x in ((all_data.get(sku) or {}).get("keywords") or []) if str(x).strip()],
        }
        if action == "pin" and comp:
            if comp not in entry["pinned"]:
                entry["pinned"].append(comp)
            entry["excluded"] = [x for x in entry["excluded"] if x != comp]
        elif action == "unpin" and comp:
            entry["pinned"] = [x for x in entry["pinned"] if x != comp]
        elif action == "exclude" and comp:
            if comp not in entry["excluded"]:
                entry["excluded"].append(comp)
            entry["pinned"] = [x for x in entry["pinned"] if x != comp]
        elif action == "unexclude" and comp:
            entry["excluded"] = [x for x in entry["excluded"] if x != comp]
        elif action == "set_keywords":
            entry["keywords"] = list(dict.fromkeys(
                str(x).strip() for x in (keywords or []) if str(x).strip()
            ))[:10]
        elif action == "clear_keywords":
            entry["keywords"] = []
        elif action == "reset":
            entry = {"pinned": [], "excluded": [], "keywords": []}
        else:
            raise ValueError(f"不支持的操作：{action}")
        if entry["pinned"] or entry["excluded"] or entry["keywords"]:
            entry["updatedAt"] = settings.now_iso()
            all_data[sku] = entry
        else:
            all_data.pop(sku, None)
        _atomic_write_json(_custom_path(), all_data)
    return {"pinned": entry["pinned"], "excluded": entry["excluded"], "keywords": entry["keywords"]}


# ---------------------------------------------------------------- 规格解析与字段标准化
_SINGLE_FRUIT_RE = re.compile(
    r"(?:单果径?|果径|果重|特大果|超大果|大果|中果|小果|果)\s*"
    r"\d+(?:\.\d+)?(?:\s*[-~～]\s*\d+(?:\.\d+)?)?\s*(?:kg|千克|g|克|cm|mm)?\+?",
    re.I,
)
_TOTAL_WEIGHT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(kg|千克|斤|g|克)"
    r"(?:\s*[*×xX]\s*(\d+))?",
    re.I,
)
_MULT_PREFIX_RE = re.compile(
    r"(\d+)\s*(?:袋|盒|包|罐|瓶|箱|份)\s*[*×xX]\s*(\d+(?:\.\d+)?)\s*(kg|千克|斤|g|克)",
    re.I,
)


def parse_spec_grams(title: str) -> int | None:
    """从商品标题提取总净重（克），排除「单果100g+」等单果规格干扰。"""
    s = str(title or "").strip()
    if not s:
        return None
    # 剥离单果/果径描述
    cleaned = _SINGLE_FRUIT_RE.sub(" ", s)
    # 排除类似 100g+ 紧跟的规格（通常是单果）
    cleaned = re.sub(r"\d+(?:\.\d+)?\s*(?:g|克)\s*[+起]", " ", cleaned, flags=re.I)

    # 先匹配「2袋*500g」
    m_pre = _MULT_PREFIX_RE.search(cleaned)
    if m_pre:
        cnt = float(m_pre.group(1))
        val = float(m_pre.group(2))
        unit = m_pre.group(3).lower()
        mult = 1000.0 if unit in ("kg", "千克") else (500.0 if unit == "斤" else 1.0)
        g = int(round(cnt * val * mult))
        if 20 <= g <= 50000:
            return g

    # 优先匹配「净重」紧邻的重量
    m_net = re.search(
        r"净重\s*(?:约\s*)?(\d+(?:\.\d+)?)\s*(kg|千克|斤|g|克)(?:\s*[*×xX]\s*(\d+))?",
        cleaned, re.I,
    )
    m = m_net or _TOTAL_WEIGHT_RE.search(cleaned)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    cnt = float(m.group(3)) if m.group(3) else 1.0
    mult = 1000.0 if unit in ("kg", "千克") else (500.0 if unit == "斤" else 1.0)
    # 过滤掉极小的数字（如 1/4 中的无单位或错误碎片），允许合理生鲜规格 20g ~ 50kg
    g = int(round(val * mult * cnt))
    if 20 <= g <= 50000:
        return g
    return None


def parse_applied_supplier(reason: str | None) -> str:
    """从 appliedReason 提取已报名的供应商名称。"""
    txt = str(reason or "").strip()
    if not txt:
        return ""
    m = _SUPPLIER_RE.search(txt)
    return m.group(1).strip() if m else ""


def normalize_item(raw: dict) -> dict | None:
    """把 pagingQuerySkuList4Http 单行标准化为紧凑稳定的本地结构。"""
    if not isinstance(raw, dict):
        return None
    sku_id = str(raw.get("itemSkuId") or raw.get("skuId") or "").strip()
    if not sku_id:
        return None
    name = str(raw.get("skuName") or "").strip()
    p_price = _opt_price(raw.get("pPrice"))
    min_price = _opt_price(raw.get("opennessMinPrice"))
    low_30d = _opt_price(raw.get("lowPrice30d"))
    spu_low_30d = _opt_price(raw.get("spuLowestPriceD30"))
    table_low_30d = _opt_price(raw.get("table_l02MinPrice3031430"))
    sales_7d = max(0, _i(raw.get("skuD7DealSaleQtty")))
    stock = max(0, _i(raw.get("stockQtty")))
    spec_g = parse_spec_grams(name)
    unit_500g = round(p_price / (spec_g / 500.0), 2) if (p_price and spec_g and spec_g > 0) else None
    est_gmv = round((p_price or 0.0) * sales_7d, 2) if (p_price and sales_7d > 0) else 0.0
    stock_days = round(stock / (sales_7d / 7.0), 1) if sales_7d > 0 else None
    applied_status = _i(raw.get("appliedStatus"))
    applied_reason = str(raw.get("appliedReason") or "").strip()
    supplier = parse_applied_supplier(applied_reason)
    short_nm = ""
    try:
        short_nm = report2._short_name(name) or name[:28]
    except Exception:  # noqa: BLE001
        short_nm = name[:28]
    pic = _img_url(raw.get("skuMainPic") or raw.get("pictureUrl"))
    return {
        "skuId": sku_id,
        "spuId": str(raw.get("spuId") or sku_id).strip(),
        "skuName": name,
        "shortName": short_nm,
        "img": pic,
        "brand": str(raw.get("mainBarndnameFull") or "").strip(),
        "brandCode": str(raw.get("mainBrandCode") or raw.get("l2BrandCode31895") or "").strip(),
        "cate1": str(raw.get("itemFirstCateName") or "").strip(),
        "cate2": str(raw.get("itemSecondCateName") or "").strip(),
        "cate3": str(raw.get("itemThirdCateName") or "").strip(),
        "pPrice": p_price,
        "minPrice": min_price,
        "lowPrice30d": low_30d if low_30d is not None else table_low_30d,
        "spuLowPrice30d": spu_low_30d,
        "sales7d": sales_7d,
        "stock": stock,
        "erp": str(raw.get("erp") or "").strip(),
        "opportunity": bool(str(raw.get("l2Invite35271") or "").strip()),
        "selectStatus": _i(raw.get("selectStatus")),
        "appliedStatus": applied_status,
        "appliedReason": applied_reason,
        "appliedSupplier": supplier,
        "specG": spec_g,
        "unitPrice500g": unit_500g,
        "estGmv7d": est_gmv,
        "stockDays": stock_days,
    }


# ---------------------------------------------------------------- 赠品剥离与二级主体品类识别
# 1) 剥离「随单送花生米(共10小包)」「送进口白拇指黄瓜」等赠品子句，
#    同时用负向前瞻保留「送礼 / 送长辈 / 送父母 / 送亲友 / 送人 / 送达」等正常词汇。
_GIFT_CLAUSE_RE = re.compile(
    r"(?:随单|下单|买就|免费|额外|再)?(?:附赠|赠送|送|赠)"
    r"(?!礼|长辈|父母|亲友|领导|朋友|老师|家人|女友|男友|客户|老人|小孩|娃|人|达|货|到|给)"
    r"[^\s,，。；;|、]*",
)
# 主体品名切分点：首个规格/重量/包装/单果/加冰标记处切出 HEAD，
# 避免把尾部的用途/搭配/卖点（如「炸薯条薯片」「银耳莲子桂圆百合羹」「羊肚菌牛肝菌」）混入主体品名。
_HEAD_CUT_RE = re.compile(
    r"(?:净重|净含量|净\s*\d|单果径?|果径|单根|果重|加冰|约重|毛重|礼盒装|"
    r"特大果|超大果|大果|中果|小果|"
    r"(?<!\d)\d+(?:\.\d+)?\s*(?:斤|kg|千克|g|克|cm|mm|个|颗|粒|袋|盒|包|根|棒|瓶|罐|朵|条|棵|份))",
    re.I,
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")

# 二级标准化生鲜品名分类表：(标准名, 别名元组, 同品系姐妹组或 None)
# parent=None 表示严格独立品类，绝不与近似词串品；
# 有 parent 时：精确同款为 Tier 2 置顶，同品系姐妹款为 Tier 1 排后并标注「同品类」。
_CANONICAL_PRODUCTS: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    # ---- 花生（生/湿/晒干带壳 vs 咸干/炒干/陈皮/冻干）----
    ("熟花生", (
        "咸干七彩花生", "七彩咸干花生", "咸干黑花生", "黑花生咸干", "咸干花生",
        "炒干七彩花生", "炒干黑花生", "炒干花生", "陈皮花生", "五香花生",
        "蒜香花生", "多味花生", "冻干黑花生", "七彩冻干花生", "冻干花生",
        "烤花生", "炸花生", "酒鬼花生", "熟花生", "咸花生",
    ), "花生"),
    ("生花生", (
        "带泥湿花生", "七彩干花生", "干七彩花生", "七彩花生粒", "七彩花生",
        "晒干黑花生", "黑花生粒", "黑花生", "生花生米", "生食花生仁", "花生仁",
        "湿花生", "生花生", "红皮花生", "花皮花生", "花生米", "花生",
    ), "花生"),

    # ---- 玉米（拇指玉米、玉米粒严格独立；整棒水果玉米/糯玉米互为姐妹品系）----
    ("拇指玉米", ("紫拇指小玉米", "拇指小玉米", "拇指玉米", "手指玉米", "迷你小玉米", "迷你玉米"), None),
    ("玉米粒", ("脱皮甜糯玉米粒", "水果玉米粒", "甜玉米粒", "玉米粒", "水果玉米杯", "玉米杯"), None),
    ("水果玉米", ("金银鲜水果玉米", "水果甜玉米段", "水果甜玉米", "水果玉米段", "水果玉米", "甜玉米段", "甜玉米棒", "甜玉米", "嫩苞谷"), "玉米"),
    ("糯玉米", ("花糯小玉米", "花糯玉米", "黄糯玉米", "白糯玉米", "黑糯玉米", "甜糯玉米", "糯玉米", "黏玉米", "粘玉米", "玉米棒"), "玉米"),
    ("玉米", ("鲜玉米", "玉米"), "玉米"),

    # ---- 番茄（树番茄、圣女果/千禧严格独立；大番茄系互为姐妹品系）----
    ("树番茄", ("树番茄", "木番茄", "酸茄"), None),
    ("圣女果", ("千禧小番茄", "千禧果", "串收小番茄", "串收番茄", "樱桃番茄", "圣女果", "小番茄"), None),
    ("普罗旺斯番茄", ("普罗旺斯西红柿", "普罗旺斯番茄"), "番茄"),
    ("草莓番茄", ("绿肩草莓番茄", "草莓西红柿", "草莓番茄", "铁皮柿子", "铁皮番茄"), "番茄"),
    ("大番茄", ("紫罗兰车厘番茄", "车厘番茄", "红宝石沙瓤番茄", "沙瓤番茄", "沙瓤西红柿", "大红番茄", "粉番茄", "大番茄", "西红柿", "番茄"), "番茄"),

    # ---- 南瓜（文玩观赏严格独立；食用贝贝/普通南瓜互为姐妹品系）----
    ("文玩南瓜", ("文玩小南瓜", "文玩南瓜", "观赏南瓜", "彩葫芦"), None),
    ("贝贝南瓜", ("沙地贝贝南瓜", "贝贝小南瓜", "贝贝南瓜", "板栗南瓜"), "南瓜"),
    ("南瓜", ("老南瓜", "蜜本南瓜", "贵妃南瓜", "栗子南瓜", "小南瓜", "南瓜"), "南瓜"),

    # ---- 薯条（严格独立，绝不混生土豆）----
    ("薯条", ("冷冻细薯条", "细薯条", "粗薯条", "脆薯条", "冷冻薯条", "薯条"), None),

    # ---- 芋头（小奶芋 / 荔浦大芋头 / 普通芋头）----
    ("小奶芋", ("牛奶小芋头", "奶油芋头", "牛奶芋头", "小奶芋", "小芋艿", "小芋头", "宝宝果奶芋"), "芋头"),
    ("荔浦芋头", ("荔浦芋头", "大香芋头", "槟榔芋", "大芋头"), "芋头"),
    ("芋头", ("毛芋头", "毛芋", "香芋", "芋头"), "芋头"),

    # ---- 大蒜（蒜米严格独立；独头蒜/普通大蒜互为姐妹品系）----
    ("蒜米", ("即食蒜米", "去皮蒜米", "蒜米", "去皮蒜瓣", "蒜瓣", "蒜仁"), None),
    ("独头蒜", ("紫皮独头蒜", "大理独头蒜", "独头蒜", "独蒜"), "大蒜"),
    ("大蒜", ("金乡大蒜", "紫白皮大蒜", "紫皮大蒜", "白皮大蒜", "干蒜", "鲜蒜", "大蒜", "蒜头"), "大蒜"),

    # ---- 辣椒 / 彩椒 ----
    ("红彩椒", ("红彩椒", "红圆椒"), "彩椒"),
    ("黄彩椒", ("黄彩椒", "黄圆椒"), "彩椒"),
    ("彩椒", ("双色水果五彩椒", "双色五彩椒", "水果五彩椒", "五彩椒", "三色彩椒", "双色彩椒", "水果彩椒", "彩椒", "甜椒", "柿子椒", "水果椒", "圆椒"), "彩椒"),
    ("辣椒", ("螺丝椒", "小米辣", "小米椒", "线椒", "泡椒", "美人椒", "薄皮椒", "青椒", "尖椒", "杭椒", "二荆条", "辣椒"), None),

    # ---- 菌菇 / 汤料（全部严格独立，杜绝菌汤包/金耳/姬松茸/银耳/木耳串品）----
    ("菌汤包", ("山珍菌菇九拼", "山珍菌菇五拼", "珍鲜菌菇组合", "鲜菌菇组合", "菌菇组合", "菌菇干货礼盒", "菌菇礼盒", "七彩菌汤包", "菌汤包", "鲜菌汤包", "菌汤", "五拼礼盒", "九拼礼盒", "山珍礼盒"), None),
    ("四神汤", ("四神汤",), None),
    ("鸡煲汤料", ("网红鸡煲同款汤料", "鸡煲汤料", "煲汤料", "汤料包", "五指毛桃汤料"), None),
    ("金耳菌", ("新鲜金耳菌", "金耳菌", "金耳"), None),
    ("银耳", ("椴木小银耳", "椴木银耳", "大花银耳", "小银耳", "鲜银耳", "白木耳", "银耳"), None),
    ("木耳", ("白背毛木耳丝", "白背毛木耳", "黑木耳", "毛木耳", "木耳丝", "木耳"), None),
    ("姬松茸", ("姬松茸", "巴西菇"), None),
    ("松茸", ("松茸干片", "松茸王", "雪山松茸", "松茸"), None),
    ("黑牛肝菌", ("冻干黑牛肝菌片", "黑牛肝菌片", "黑牛肝菌", "黑牛肝", "牛肝菌"), None),
    ("羊肚菌", ("干羊肚菌", "羊肚菌"), None),
    ("鹿茸菇", ("鹿茸菇干货", "鹿茸菇", "鹿茸菌"), None),
    ("鸡油菌", ("鸡油菌", "黄丝菌", "榆黄菇"), None),
    ("红菇", ("野生红菇", "正红菇", "红菇"), None),
    ("灰树花", ("灰树花", "舞茸"), None),
    ("黑松露", ("黑松露块", "黑松露"), None),
    ("香菇", ("干香菇", "鲜香菇", "香菇", "花菇", "冬菇"), None),
    ("虫草花", ("虫草花", "蛹虫草"), None),
    ("茶树菇", ("茶树菇",), None),
    ("竹荪", ("竹荪",), None),
    ("杏鲍菇", ("杏鲍菇",), None),
    ("金针菇", ("金针菇",), None),
    ("平菇", ("平菇",), None),
    ("口蘑", ("口蘑",), None),
    ("白玉菇", ("白玉菇",), None),
    ("蟹味菇", ("蟹味菇",), None),
    ("鸡枞菌", ("黑皮鸡枞", "露水鸡枞", "鸡枞菌", "鸡枞"), None),
    ("绣球菌", ("绣球菌",), None),
    ("猴头菇", ("猴头菇",), None),
    ("秀珍菇", ("秀珍菇",), None),
    ("滑子菇", ("滑子菇",), None),
    ("榛蘑", ("榛蘑",), None),

    # ---- 滋补 / 药食同源 ----
    ("天麻", ("小草坝天麻", "新鲜天麻", "天麻"), None),
    ("五指毛桃", ("五指毛桃",), None),
    ("茯苓", ("白茯苓", "茯苓块", "茯苓"), None),
    ("党参", ("鲜党参", "党参"), None),
    ("黄精", ("黄精",), None),
    ("黄芪", ("黄芪",), None),
    ("鸡骨草", ("鸡骨草",), None),
    ("桃胶雪燕", ("桃胶皂角米雪燕组合", "桃胶皂角米", "桃胶雪燕"), None),
    ("雪燕", ("雪燕",), None),
    ("莲子", ("磨皮去芯莲子", "去芯莲子", "白莲子", "莲子"), None),
    ("芡实", ("新鲜芡实", "鸡头米", "芡实"), None),
    ("百合", ("卷丹百合", "兰州鲜百合", "兰州百合", "鲜百合", "甜百合", "食用百合", "百合"), None),

    # ---- 根茎类 ----
    ("马蹄", ("荔浦马蹄", "马蹄", "荸荠"), None),
    ("茨菇", ("茨菇", "慈菇"), None),
    ("红薯", ("板栗薯", "天目山小香薯", "天目小香薯", "临安小香薯", "小香薯", "哈密冰糖薯", "冰糖薯", "烟薯25号", "烟薯25", "榴莲蜜薯", "沙地蜜薯", "烟薯", "蜜薯", "红薯", "地瓜", "番薯", "白薯"), "薯类"),
    ("紫薯", ("紫薯",), "薯类"),
    ("木薯", ("黄心木薯", "木薯"), None),
    ("芋泥", ("荔浦芋泥", "芋泥"), None),
    ("甜菜根", ("甜菜根", "红菜头"), None),
    ("莴笋", ("紫叶莴笋", "青皮莴笋", "莴笋", "莴苣"), None),
    ("花椒", ("大红袍花椒粒", "花椒粒", "青花椒", "花椒"), None),
    ("土豆", ("黑紫土豆", "七彩土豆", "黄金土豆", "黄心土豆", "小土豆", "红皮土豆", "土豆", "马铃薯", "洋芋"), None),
    ("山药", ("垆土铁棍山药", "铁棍山药片", "铁棍山药", "怀山药", "淮山药", "淮山", "山药"), None),
    ("生姜", ("小黄姜", "黄姜", "老姜", "嫩姜", "子姜", "仔姜", "新姜", "生姜"), None),
    ("黄萝卜", ("黄萝卜",), "萝卜"),
    ("胡萝卜", ("水果胡萝卜", "胡萝卜", "红萝卜"), "萝卜"),
    ("白萝卜", ("白萝卜", "青萝卜", "水果萝卜", "沙窝萝卜", "心里美萝卜", "萝卜"), "萝卜"),
    ("莲藕", ("脆藕", "粉藕", "莲藕", "洪湖莲藕", "藕带"), None),
    ("洋葱", ("红皮洋葱", "紫皮洋葱", "紫洋葱", "白洋葱", "黄洋葱", "洋葱", "圆葱"), None),
    ("大葱", ("铁杆大葱", "章丘大葱", "大葱"), None),
    ("小葱", ("香葱", "小葱", "火葱", "蒜苗", "蒜苔", "蒜黄"), None),
    ("板栗", ("板栗", "迁西板栗"), None),

    # ---- 叶菜 / 花菜 / 茎菜 ----
    ("西兰苔", ("长杆西兰苔", "西兰苔", "甜杆西兰花", "甜秆西兰花"), None),
    ("西兰花", ("有机西兰花", "西兰花"), None),
    ("菜花", ("松花菜", "有机花菜", "花椰菜", "花菜", "菜花"), None),
    ("红菜苔", ("红菜苔", "紫菜苔"), None),
    ("菜心", ("迟菜心", "菜心", "菜苔"), None),
    ("娃娃菜", ("高山娃娃菜", "大娃娃菜", "小娃娃菜", "娃娃菜"), None),
    ("大白菜", ("龙芽白菜", "胶州大白菜", "大白菜", "黄心菜", "白菜"), None),
    ("甘蓝", ("紫甘蓝", "绿甘蓝", "牛心菜", "卷心菜", "包菜", "甘蓝"), None),
    ("芦笋", ("芦笋",), None),
    ("西芹", ("水果西芹", "西芹", "芹菜"), None),
    ("小白菜", ("上海青", "油菜", "小白菜", "鸡毛菜"), None),
    ("生菜", ("罗马生菜", "油麦菜", "生菜"), None),
    ("菠菜", ("菠菜",), None),
    ("韭菜", ("韭菜", "韭黄"), None),
    ("香菜", ("香菜", "芫荽"), None),
    ("芥蓝", ("芥蓝", "芥兰"), None),
    ("贡菜", ("贡菜干", "贡菜", "苔干"), None),
    ("黄花菜", ("黄花菜", "金针菜"), None),
    ("酸菜", ("酸菜丝", "东北酸菜", "酸菜"), None),
    ("蒜黄", ("蒜黄",), None),

    # ---- 豆类 / 豆制品 / 半加工 ----
    ("什锦蔬菜", ("欧式杂菜", "什锦蔬菜", "什锦杂菜", "混合蔬菜", "蔬菜什锦"), None),
    ("青豆粒", ("甜青豆粒", "青豆粒", "青豆仁"), None),
    ("毛豆", ("毛豆粒", "毛豆仁", "毛豆"), None),
    ("纳豆", ("日式纳豆", "纳豆"), None),
    ("包浆豆腐", ("石屏包浆豆腐", "包浆豆腐", "爆浆臭豆腐", "臭豆腐"), None),
    ("豆腐", ("豆腐皮", "千张豆皮", "千张", "干豆腐", "老豆腐", "绢豆腐", "嫩豆腐", "内酯豆腐", "素鸡", "腐竹", "豆腐"), None),
    ("甜豆", ("甜豌豆", "甜豆", "豌豆"), None),
    ("荷兰豆", ("荷兰豆",), None),
    ("四季豆", ("无筋豆王", "四季豆", "白芸豆", "白不老", "豆角", "长豆角", "扁豆", "豇豆"), None),

    # ---- 瓜茄 / 水果 / 摆件 / 其他 ----
    ("黄瓜", ("白拇指黄瓜", "拇指黄瓜", "水果黄瓜", "旱黄瓜", "青瓜", "黄瓜"), None),
    ("茄子", ("紫茄", "线茄", "圆茄", "茄子"), None),
    ("丝瓜", ("丝瓜",), None),
    ("苦瓜", ("苦瓜",), None),
    ("冬瓜", ("冬瓜",), None),
    ("西葫芦", ("西葫芦",), None),
    ("秋葵", ("秋葵",), None),
    ("佛手柑", ("佛手柑",), None),
    ("佛手瓜", ("佛手瓜",), None),
    ("葫芦", ("观赏葫芦", "小葫芦", "葫芦"), None),
    ("竹笋", ("春笋", "冬笋", "雷笋", "竹笋", "笋尖", "茭白"), None),
    ("雪莲果", ("天山雪莲果", "雪莲果"), None),
    ("牛油果", ("哈斯牛油果", "牛油果"), None),
    ("沃柑", ("武鸣沃柑", "沃柑"), None),
    ("青枣", ("牛奶枣", "苹果枣", "青枣"), None),
    ("冬枣", ("冬枣",), None),
    ("红枣", ("灰枣", "骏枣", "虎皮枣", "红枣"), None),
    ("瓜子", ("生瓜子", "葵花籽", "瓜子"), None),
    ("蔬菜礼包", ("蔬菜组合", "蔬菜礼包", "生态蔬菜套菜", "套菜"), None),
    ("红薯干", ("红薯干", "地瓜干"), None),
    ("芋圆", ("芋圆",), None),
    ("空心菜", ("空心菜",), None),
)

# 预编译别名检索表（按别名长度降序，同长保持定义顺序）
_ALIAS_INDEX: list[tuple[str, str, str | None]] = sorted(
    [(al, canon, parent) for canon, aliases, parent in _CANONICAL_PRODUCTS for al in aliases],
    key=lambda x: (-len(x[0]), x[1]),
)

# 兼容手动搜词与外部单测的同义词组
_SYNONYM_GROUPS = [
    ("番茄", "西红柿"),
    ("红薯", "地瓜", "蜜薯", "番薯"),
    ("土豆", "马铃薯", "洋芋"),
    ("生姜", "小黄姜", "黄姜", "老姜", "嫩姜", "子姜", "仔姜"),
    ("彩椒", "甜椒", "柿子椒"),
    ("青枣", "苹果枣", "牛奶枣"),
    ("西兰苔", "甜杆西兰花", "甜秆西兰花"),
    ("拇指玉米", "拇指小玉米", "手指玉米", "迷你玉米"),
    ("圣女果", "小番茄", "千禧果", "千禧"),
    ("西兰花", "花椰菜", "菜花"),
    ("南瓜", "贝贝南瓜", "板栗南瓜"),
    ("山药", "铁棍山药", "淮山"),
    ("洋葱", "圆葱", "紫洋葱"),
    ("大蒜", "独头蒜", "蒜头"),
    ("芋头", "荔浦芋头", "毛芋", "槟榔芋"),
    ("黄瓜", "旱黄瓜", "水果黄瓜"),
    ("娃娃菜", "高山娃娃菜"),
    ("胡萝卜", "红萝卜"),
    ("莲藕", "脆藕", "粉藕"),
    ("沃柑", "武鸣沃柑"),
    ("牛肝菌", "黑牛肝菌"),
    ("薯条", "细薯条", "冷冻薯条"),
    ("玉米粒", "甜玉米粒", "水果玉米粒"),
]

_STOP_PREFIX_RE = re.compile(
    r"^(?:京鲜生|京觅|京地达|沛沛佳|京选|京东自营|京东生鲜|自营|精选|甄选|惠选|源头直发|产地直发|"
    r"云南|山东|广西|广东|湖南|湖北|河南|河北|安徽|四川|福建|贵州|甘肃|陕西|辽宁|吉林|黑龙江|"
    r"新疆|内蒙|内蒙古|海南|浙江|江苏|江西|山西|宁夏|青海|西双版纳|版纳|昭通|小草坝|普罗旺斯|"
    r"石屏|焦作|武鸣|烟台|寿光|章丘|莱阳|临沂|潍坊|高原|高山|生态|有机|农家|现挖|现采|应季|"
    r"当季|新鲜|鲜嫩|清甜|脆嫩|沙瓤|软糯|甜糯|老味|原味|非转基因|冰鲜|加冰|正宗|头茬|优质|"
    r"精品|特级|一级|无硫|带皮|去皮|带壳|晒干|冷冻|速冻|即食|冻干|干货)+",
)
_NOISE_WORDS = (
    "源头直发", "产地直发", "包邮", "全国包邮", "生鲜蔬菜", "新鲜蔬菜", "生鲜水果", "新鲜水果",
    "生鲜", "蔬菜", "水果", "净重", "净含量", "约重", "毛重", "单果", "果径", "单根", "中大果",
    "特大果", "超大果", "大果", "中果", "小果", "精选", "甄选", "惠选", "新鲜", "当季", "应季",
    "顺丰", "冷链", "加冰", "泡沫箱", "礼盒", "礼盒装", "家庭装", "实惠装", "宝宝", "辅食",
    "辅料", "早餐", "代餐", "轻食", "健康", "预制", "空气炸锅", "食材", "零食", "速食", "沙拉",
    "烧烤", "火锅", "凉拌", "清炒", "炖汤", "煲汤", "炒菜", "手抓饭", "净菜", "好果", "坏果包赔",
    "坏单包赔", "冷冻", "速冻", "半成品", "油炸", "非转基因", "农家", "自种", "现摘", "现挖",
    "现采", "京鲜生", "京觅", "京地达", "沛沛佳", "京东自营", "旗舰店", "自营", "专区",
    "一级", "特级", "干货", "鲜菌菇", "菌菇", "山珍", "滋补", "食补", "甜品", "年货", "过年",
    "送礼", "观赏", "泡水", "泡酒", "中药材", "特产", "单人", "老品种", "新货", "头茬", "无硫",
    "精品", "优质", "正宗", "生态", "有机", "清新淡香", "拉丝明显", "粉糯清香", "肉质柔韧",
    "鲜果观赏", "软糯", "脆嫩", "清甜", "香糯", "沙瓤", "低脂", "杂粮", "多味", "咸香", "炒货",
    "休闲", "下酒菜", "原生", "直发", "发货", "约", "克", "斤", "起", "包装", "多种", "随机",
)
_FALLBACK_BAD_TOKENS = {
    "一级", "特级", "干货", "菌菇", "鲜菌菇", "山珍", "滋补", "食补", "甜品", "年货", "送礼",
    "观赏", "泡水", "泡酒", "煲汤", "炖汤", "单人", "精品", "优质", "正宗", "新鲜", "新货",
    "特产", "礼盒", "组合", "原生", "即食", "冻干", "晒干", "水果", "蔬菜", "生鲜", "零食",
}


def _strip_gift_clauses(title: str) -> str:
    """剥离标题中的赠品子句（如「随单送花生米(共10小包)」），保留「送礼/送长辈」等。"""
    s = str(title or "").strip()
    if not s:
        return ""
    s = _GIFT_CLAUSE_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def _extract_title_head(title: str) -> str:
    """切出标题前半段「主体品名区」，隔离尾部用途/卖点/搭配词。"""
    clean = _strip_gift_clauses(title)
    if not clean:
        return ""
    m = _HEAD_CUT_RE.search(clean)
    if m:
        prefix = clean[:m.start()].strip()
        # 兼容「500g黄花菜」这种重量前置的标题：主体中文不足 2 字时放宽取剥离赠品后的全文
        cjk_len = sum(len(x) for x in _CJK_RE.findall(prefix))
        if cjk_len >= 2:
            return prefix
    return clean[:32].strip()


def _match_alias_in_text(text: str, *, mode: str = "longest") -> tuple[str, str | None, str] | None:
    """在文本中匹配标准化品名。

    mode='longest': 优先最长别名（同长取最前）—— 用于主体品名区 HEAD；
    mode='earliest': 优先最早出现位置（同位取最长）—— 用于全文兜底。
    """
    if not text:
        return None
    best: tuple | None = None
    for alias, canon, parent in _ALIAS_INDEX:
        pos = text.find(alias)
        if pos < 0:
            continue
        if mode == "longest":
            key = (-len(alias), pos)
        else:
            key = (pos, -len(alias))
        if best is None or key < best[0]:
            best = (key, (canon, parent, alias))
    return best[1] if best else None


def _fallback_head_term(head: str) -> str:
    """未命中标准分类表时的兜底：仅从主体区 HEAD 提取 1 个去噪核心名词。"""
    s = re.sub(r"[【】()（）\[\]/／,，、|!！?？·•+&]", " ", head)
    s = re.sub(r"\d+(?:\.\d+)?\s*(?:kg|千克|斤|g|克|cm|mm|粒|个|袋|盒|包|箱|瓶|罐|份|号)?[+起]?", " ", s, flags=re.I)
    for nw in _NOISE_WORDS:
        s = s.replace(nw, " ")
    for seg in s.split():
        seg = _STOP_PREFIX_RE.sub("", seg).strip()
        seg = re.sub(r"[-—–_]+", "", seg).strip()
        if not seg or seg in _FALLBACK_BAD_TOKENS:
            continue
        cjk = "".join(_CJK_RE.findall(seg))
        if len(cjk) < 2:
            continue
        cand = seg[:6] if len(seg) > 6 else seg
        if cand not in _FALLBACK_BAD_TOKENS:
            return cand
    return ""


@lru_cache(maxsize=4096)
def classify_product(title: str) -> dict:
    """识别商品主体品类：返回 {canonical, parent, alias, head, clean, isFallback}。"""
    clean = _strip_gift_clauses(title)
    head = _extract_title_head(title)
    hit = _match_alias_in_text(head, mode="longest")
    if hit:
        canon, parent, alias = hit
        return {"canonical": canon, "parent": parent, "alias": alias,
                "head": head, "clean": clean, "isFallback": False}
    # 主体区未命中时，在剥离赠品后的全文按「最早出现位置优先」兜底一次
    hit2 = _match_alias_in_text(clean, mode="earliest")
    if hit2:
        canon, parent, alias = hit2
        return {"canonical": canon, "parent": parent, "alias": alias,
                "head": head, "clean": clean, "isFallback": False}
    fb = _fallback_head_term(head)
    return {"canonical": fb, "parent": None, "alias": fb,
            "head": head, "clean": clean, "isFallback": True}


def expand_synonyms(term: str) -> set[str]:
    """返回包含词本身及其同义词组的集合（供手动关键词搜索使用）。"""
    t = str(term or "").strip()
    if not t:
        return set()
    res = {t}
    for grp in _SYNONYM_GROUPS:
        if t in grp:
            res.update(grp)
    # 若本身是某个标准品类或别名，补充同标准名下的短别名
    for canon, aliases, _parent in _CANONICAL_PRODUCTS:
        if t == canon or t in aliases:
            res.add(canon)
            res.update(a for a in aliases if len(a) <= 6)
    return res


def extract_product_terms(title: str) -> list[str]:
    """从商品标题提取 1 个标准化主体品名词（隔离赠品/卖点/用途后缀）。"""
    info = classify_product(str(title or "").strip())
    return [info["canonical"]] if info.get("canonical") else []


# ---------------------------------------------------------------- 快照读写与历史对比
def list_snapshot_days(account: str, area_id: int | str) -> list[str]:
    d = _pool_dir(account, area_id)
    if not d.exists():
        return []
    days = []
    for fp in d.glob("*.json.gz"):
        m = re.match(r"^(\d{4}-\d{2}-\d{2})\.json\.gz$", fp.name)
        if m:
            days.append(m.group(1))
    return sorted(days, reverse=True)


def list_available_pools(area_id: int | str | None = None) -> list[dict]:
    """扫描本地已抓取的所有收品池目录（账号 × areaId）。"""
    root = _data_root()
    out = []
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        m = re.match(r"^([a-zA-Z0-9_-]+)_(\d+)$", d.name)
        if not m:
            continue
        acc, aid = m.group(1), int(m.group(2))
        if area_id is not None and aid != int(area_id):
            continue
        days = list_snapshot_days(acc, aid)
        if not days:
            continue
        out.append({
            "account": acc,
            "accountLabel": _acct_label(acc),
            "areaId": aid,
            "days": days,
            "latestDay": days[0],
        })
    return out


def load_snapshot(account: str, area_id: int | str, day: str | None = None) -> dict | None:
    days = list_snapshot_days(account, area_id)
    if not days:
        return None
    target = _norm_day(day) if day else days[0]
    if target not in days:
        if day:
            return None
        target = days[0]
    data = _read_gz(_snapshot_path(account, area_id, target))
    if not data or data.get("schema") != SCHEMA:
        return None
    return data


def _prev_snapshot_map(account: str, area_id: int | str, current_day: str) -> tuple[str, dict[str, dict]]:
    """找 current_day 之前最近的一次历史快照，返回 (prevDay, {skuId: item})。"""
    days = list_snapshot_days(account, area_id)
    older = [d for d in days if d < current_day]
    if not older:
        return "", {}
    prev_day = older[0]
    snap = load_snapshot(account, area_id, prev_day)
    if not snap:
        return "", {}
    return prev_day, {str(it.get("skuId")): it for it in (snap.get("items") or []) if it.get("skuId")}


def _history_by_sku(account: str, area_id: int | str, sku_ids: set[str], max_days: int = 14) -> dict[str, list[dict]]:
    """批量收集指定 SKU 在最近 N 个历史快照中的销量/价格曲线。"""
    out: dict[str, list[dict]] = {}
    if not sku_ids:
        return out
    days = sorted(list_snapshot_days(account, area_id))[-max_days:]
    for d in days:
        snap = _read_gz(_snapshot_path(account, area_id, d))
        if not snap:
            continue
        for it in snap.get("items") or []:
            sid = str(it.get("skuId") or "")
            if sid in sku_ids:
                out.setdefault(sid, []).append({
                    "day": d,
                    "sales7d": _i(it.get("sales7d")),
                    "pPrice": it.get("pPrice"),
                    "stock": _i(it.get("stock")),
                })
    return out


# ---------------------------------------------------------------- 抓取（Playwright + 拦截 + 分页 fetch）
def _close_protocol_modals(page) -> None:
    """安全关闭营销中心弹窗：只点取消或关闭 X，绝不点「确认授权并报名」。"""
    for _ in range(3):
        wraps = page.locator(".newEnroll-protocol-modal:visible, .drip-modal-wrap:visible")
        if wraps.count() == 0:
            break
        first = wraps.first
        # 只允许点击取消 / 关闭按钮，严格规避授权确认按钮
        cancel_btn = first.locator("button:has-text('取'), button:has-text('取消'), .drip-modal-close, [aria-label='Close']").first
        if cancel_btn.count() and cancel_btn.is_visible():
            try:
                cancel_btn.click(timeout=5000)
                page.wait_for_timeout(800)
            except Exception:  # noqa: BLE001
                break
        else:
            break


def _dismiss_guide_tips(page) -> None:
    try:
        tip = page.locator("button:has-text('知道了'), span:has-text('知道了')").first
        if tip.count() and tip.is_visible():
            tip.click(timeout=2500)
            page.wait_for_timeout(400)
    except Exception:  # noqa: BLE001
        pass


def fetch_pool(account: str, *, activity_id: int | None = None, area_id: int | None = None,
               start_time: str | None = None, duration: str | None = None,
               cancel: threading.Event | None = None, progress=None) -> dict:
    """执行一次真实抓取并原子写入当日快照。失败或取消绝不落盘。"""
    from . import profile_lock as plock
    from .browser import launch_persistent

    cfg = get_config()
    act_id = int(activity_id or cfg["activityId"])
    a_id = int(area_id or cfg["areaId"])
    s_time = str(start_time or cfg["startTime"] or "00:00:00")
    dur = str(duration or cfg["duration"] or "7天")
    url = (
        f"https://mc.jd.com/shopAdmin/industry/detail/{act_id}"
        f"?areaId={a_id}&activityId={act_id}&tabType=2"
    )
    say = progress or (lambda _m: None)
    say(f"等待 {_acct_label(account)} 浏览器空闲…")

    captured: dict = {"req": None, "resp": None, "vender": None}

    with plock.hold(account=account, timeout=120, name="mc_compete"):
        pw = ctx = None
        try:
            if cancel and cancel.is_set():
                raise Cancelled()
            say(f"启动浏览器，访问营销中心活动 {act_id}…")
            pw, ctx = launch_persistent(headless=True, account=account)
            page = ctx.pages[0] if getattr(ctx, "pages", None) else ctx.new_page()
            page.set_viewport_size({"width": 1600, "height": 960})

            def _on_resp(resp):
                u = resp.url or ""
                if "pagingQuerySkuList4Http" in u and captured["req"] is None:
                    try:
                        raw_req = resp.request.post_data
                        if raw_req:
                            captured["req"] = json.loads(raw_req)
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        captured["resp"] = json.loads(resp.text())
                    except Exception:  # noqa: BLE001
                        pass
                elif "getVenderInfo" in u and captured["vender"] is None:
                    try:
                        j = json.loads(resp.text())
                        if isinstance(j, dict) and j.get("data"):
                            captured["vender"] = j["data"]
                    except Exception:  # noqa: BLE001
                        pass

            page.on("response", _on_resp)
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4500)

            if cancel and cancel.is_set():
                raise Cancelled()

            cur_url = page.url or ""
            if "passport." in cur_url.lower() or "/login" in cur_url.lower():
                raise RuntimeError("登录态已失效，请到「登录与账号」页重新扫码")
            if "/limited/" in cur_url.lower():
                raise RuntimeError("该账号无营销中心此活动报名权限")

            # 尝试主动补充 vender 信息
            if not captured["vender"]:
                try:
                    vres = page.evaluate(_JS_GET_VENDER, VENDER_API)
                    vj = json.loads(vres.get("text") or "{}")
                    if isinstance(vj, dict) and vj.get("data"):
                        captured["vender"] = vj["data"]
                except Exception:  # noqa: BLE001
                    pass

            _close_protocol_modals(page)
            page.wait_for_timeout(800)
            _close_protocol_modals(page)

            # 读取活动标题（可选）
            act_title = ""
            try:
                body_head = (page.inner_text("body") or "")[:400]
                m = re.search(r"您当前所在位置[:：][^\n]+\n([^\n]+)", body_head)
                if m:
                    act_title = m.group(1).strip()
            except Exception:  # noqa: BLE001
                pass

            say("打开「添加商品」抽屉…")
            add_btn = page.locator("text=添加商品").first
            if add_btn.count() == 0:
                raise RuntimeError("页面未找到「添加商品」按钮，可能是登录态异常或无活动权限")
            add_btn.click(timeout=12000)
            page.wait_for_timeout(2500)

            drawer = page.locator(".drip-drawer:visible").last
            if drawer.count() == 0:
                raise RuntimeError("未能打开「添加商品」抽屉")

            use_btn = drawer.locator("button:has-text('确定设置'), button:has-text('使用设置')").first
            if use_btn.count() and "已使用" not in (use_btn.inner_text() or ""):
                say(f"配置活动时间（今天 / {s_time} / {dur}）…")
                dt_inp = drawer.locator("#timeForm_beginTime, .drip-picker input").first
                if dt_inp.count():
                    dt_inp.click(timeout=6000)
                    page.wait_for_timeout(500)
                    today_cell = page.locator(".drip-picker-cell-today").first
                    if today_cell.count():
                        today_cell.click(timeout=5000)
                        page.wait_for_timeout(500)

                sels = drawer.locator(".drip-select-selector").all()
                if len(sels) >= 1:
                    sels[0].click(timeout=5000)
                    page.wait_for_timeout(400)
                    o0 = page.locator(f".drip-select-item-option:visible:has-text('{s_time}')").first
                    if o0.count():
                        o0.click(timeout=5000)
                    else:
                        page.locator(".drip-select-item-option:visible").first.click(timeout=5000)
                    page.wait_for_timeout(400)
                if len(sels) >= 2:
                    sels[1].click(timeout=5000)
                    page.wait_for_timeout(400)
                    o1 = page.locator(f".drip-select-item-option:visible:has-text('{dur}')").first
                    if o1.count():
                        o1.click(timeout=5000)
                    else:
                        page.locator(".drip-select-item-option:visible").first.click(timeout=5000)
                    page.wait_for_timeout(400)

                say("点击「确定设置」，捕获商品池接口参数…")
                use_btn.click(timeout=8000)

            # 等待拦截 pagingQuerySkuList4Http（最多 15 秒）
            deadline = time.monotonic() + 15.0
            while captured["req"] is None and time.monotonic() < deadline:
                if cancel and cancel.is_set():
                    raise Cancelled()
                page.wait_for_timeout(500)

            # 若已经是「已使用设置」且未自动触发查询，点击「可报名商品」页签或搜索按钮触发一次
            if captured["req"] is None:
                _dismiss_guide_tips(page)
                try:
                    search_btn = drawer.locator(".drip-input-search-button, button:has-text('查询')").first
                    if search_btn.count():
                        search_btn.click(timeout=5000)
                    else:
                        drawer.locator("text=可报名商品").first.click(timeout=5000)
                except Exception:  # noqa: BLE001
                    pass
                deadline2 = time.monotonic() + 12.0
                while captured["req"] is None and time.monotonic() < deadline2:
                    if cancel and cancel.is_set():
                        raise Cancelled()
                    page.wait_for_timeout(500)

            if not captured["req"]:
                raise RuntimeError("未能捕获 pagingQuerySkuList4Http 接口请求体（可能页面结构变动或无权限）")

            base_req = dict(captured["req"])
            chosen_ps = 200
            items_by_sku: dict[str, dict] = {}
            real_total = 0

            # 第 1 页探测可用 pageSize: 200 -> 100 -> 50
            first_data = None
            for ps in (200, 100, 50):
                if cancel and cancel.is_set():
                    raise Cancelled()
                body = dict(base_req)
                body["currentPage"] = 1
                body["pageSize"] = ps
                say(f"拉取第 1 页（每页 {ps} 条）…")
                res = page.evaluate(_JS_FETCH_POOL, {"url": POOL_API, "body": body})
                if isinstance(res, dict) and res.get("status") == 200:
                    try:
                        j = json.loads(res.get("text") or "{}")
                    except Exception:  # noqa: BLE001
                        j = {}
                    if j.get("code") == "00000" and isinstance(j.get("data"), dict):
                        d = j["data"]
                        lst = d.get("list") or []
                        total_cnt = _i(d.get("realTotalCnt"))
                        if lst or total_cnt == 0:
                            chosen_ps = ps
                            first_data = d
                            real_total = total_cnt
                            break
                time.sleep(random.uniform(SLEEP_MIN, SLEEP_MAX))

            if first_data is None:
                raise RuntimeError("分页拉取第 1 页失败（pageSize=200/100/50 均未返回有效数据）")

            def _absorb(lst: list) -> int:
                added = 0
                for raw in lst:
                    it = normalize_item(raw)
                    if it and it["skuId"] not in items_by_sku:
                        items_by_sku[it["skuId"]] = it
                        added += 1
                return added

            _absorb(first_data.get("list") or [])
            total_pages = max(1, (real_total + chosen_ps - 1) // chosen_ps) if real_total else 1
            total_pages = min(total_pages, MAX_PAGES)
            say(f"第 1/{total_pages} 页已拉取 {len(items_by_sku)}/{real_total or len(items_by_sku)} 条")

            for cur_p in range(2, total_pages + 1):
                if cancel and cancel.is_set():
                    raise Cancelled()
                time.sleep(random.uniform(SLEEP_MIN, SLEEP_MAX))
                body = dict(base_req)
                body["currentPage"] = cur_p
                body["pageSize"] = chosen_ps
                res = page.evaluate(_JS_FETCH_POOL, {"url": POOL_API, "body": body})
                if not isinstance(res, dict) or res.get("status") != 200:
                    raise RuntimeError(f"第 {cur_p} 页请求失败 HTTP {res.get('status') if isinstance(res, dict) else '?'}")
                j = json.loads(res.get("text") or "{}")
                if j.get("code") != "00000":
                    raise RuntimeError(f"第 {cur_p} 页接口异常 code={j.get('code')} msg={j.get('message') or ''}")
                lst = (j.get("data") or {}).get("list") or []
                if not lst:
                    break
                _absorb(lst)
                say(f"第 {cur_p}/{total_pages} 页：已采集 {len(items_by_sku)}/{real_total or len(items_by_sku)} 条")
                if real_total and len(items_by_sku) >= real_total:
                    break
        finally:
            try:
                if ctx is not None:
                    ctx.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                if pw is not None:
                    pw.stop()
            except Exception:  # noqa: BLE001
                pass

    if cancel and cancel.is_set():
        raise Cancelled()

    items = sorted(items_by_sku.values(), key=lambda x: (-x["sales7d"], -(x["estGmv7d"] or 0), x["skuId"]))
    vinfo = captured.get("vender") or {}
    today_iso = settings.today().isoformat()
    payload = {
        "schema": SCHEMA,
        "account": account,
        "accountLabel": _acct_label(account),
        "venderId": str(vinfo.get("venderId") or ""),
        "shopName": str(vinfo.get("shopName") or ""),
        "activityId": act_id,
        "activityTitle": act_title or "便宜包邮-长期资源位",
        "areaId": a_id,
        "batchId": base_req.get("batchId"),
        "startTime": s_time,
        "duration": dur,
        "day": today_iso,
        "fetchedAt": settings.now_iso(),
        "realTotalCnt": real_total or len(items),
        "fetchedCount": len(items),
        "pageSize": chosen_ps,
        "items": items,
    }
    fp = _snapshot_path(account, a_id, today_iso)
    _atomic_write_gz(fp, payload)
    say(f"完成：{_acct_label(account)} 共采集 {len(items)} 条 SKU，已写入 {fp.name}")
    return payload


def _append_log(msg: str) -> None:
    with _JOB_LOCK:
        _JOB["progress"] = msg
        logs = _JOB.setdefault("log", [])
        ts = settings.now().strftime("%H:%M:%S")
        logs.append(f"[{ts}] {msg}")
        if len(logs) > 80:
            del logs[:-80]


def runtime_status() -> dict:
    with _JOB_LOCK:
        return {
            **{k: v for k, v in _JOB.items() if k != "log"},
            "log": list(_JOB.get("log") or []),
        }


def cancel() -> dict:
    _CANCEL.set()
    _append_log("已发送取消信号（未完成的抓取不会写入快照）…")
    return {"ok": True, "message": "已请求取消"}


def run_background(accounts: list[str] | None = None, *, activity_id: int | None = None,
                   area_id: int | None = None, start_time: str | None = None,
                   duration: str | None = None) -> dict:
    cfg = get_config()
    valid_keys = {a["key"] for a in settings.ad_accounts()}
    keys = [str(k) for k in (accounts or cfg["accounts"] or [cfg["defaultAccount"]]) if str(k) in valid_keys]
    if not keys:
        return {"ok": False, "error": "没有可抓取的有效账号"}
    keys = list(dict.fromkeys(keys))

    with _JOB_LOCK:
        if _JOB.get("running"):
            return {"ok": False, "error": "当前已有收品池抓取任务正在运行", "status": dict(_JOB)}
        _CANCEL.clear()
        _JOB.update({
            "running": True,
            "startedAt": settings.now_iso(),
            "finishedAt": None,
            "progress": f"准备抓取 {len(keys)} 个账号的收品池…",
            "done": 0,
            "total": len(keys),
            "currentAccount": keys[0],
            "error": None,
            "cancelled": False,
            "result": None,
            "log": [],
        })

    def _work() -> None:
        ok_map: dict[str, dict] = {}
        errors: list[str] = []
        try:
            for idx, key in enumerate(keys, 1):
                if _CANCEL.is_set():
                    break
                with _JOB_LOCK:
                    _JOB["currentAccount"] = key
                    _JOB["done"] = idx - 1
                try:
                    snap = fetch_pool(
                        key,
                        activity_id=activity_id,
                        area_id=area_id,
                        start_time=start_time,
                        duration=duration,
                        cancel=_CANCEL,
                        progress=lambda m, _i=idx, _n=len(keys): _append_log(f"[{_i}/{_n}] {m}"),
                    )
                    ok_map[key] = {
                        "accountLabel": snap.get("accountLabel"),
                        "shopName": snap.get("shopName"),
                        "count": snap.get("fetchedCount"),
                        "realTotalCnt": snap.get("realTotalCnt"),
                        "day": snap.get("day"),
                        "fetchedAt": snap.get("fetchedAt"),
                    }
                except Cancelled:
                    break
                except Exception as exc:  # noqa: BLE001
                    msg = f"{_acct_label(key)}：{type(exc).__name__}: {exc}"
                    errors.append(msg)
                    _append_log(f"失败 - {msg}")
                with _JOB_LOCK:
                    _JOB["done"] = idx
        finally:
            cancelled = _CANCEL.is_set()
            with _JOB_LOCK:
                _JOB["running"] = False
                _JOB["finishedAt"] = settings.now_iso()
                _JOB["cancelled"] = cancelled
                _JOB["result"] = {"accounts": ok_map, "errors": errors, "cancelled": cancelled}
                _JOB["error"] = "；".join(errors) if errors else None
                if cancelled:
                    _JOB["progress"] = "已取消（未完成的账号未写入快照）"
                elif errors and not ok_map:
                    _JOB["progress"] = f"抓取失败：{errors[0]}"
                elif errors:
                    _JOB["progress"] = f"部分完成：{len(ok_map)} 成功，{len(errors)} 失败"
                else:
                    tot = sum(v.get("count") or 0 for v in ok_map.values())
                    _JOB["progress"] = f"抓取完成：共 {len(ok_map)} 个账号、{tot} 条 SKU"

    threading.Thread(target=_work, name="mc-compete-fetch", daemon=True).start()
    return {"ok": True, "message": "已启动收品池抓取任务", "accounts": keys}


# ---------------------------------------------------------------- 自有 SKU 目录与池子合并
def _load_merged_pool(account: str, area_id: int | str, day: str | None = None) -> tuple[dict, dict[str, dict]]:
    """读取单账号或全部合并池子，同时返回上一快照 map。"""
    acc_key = str(account or "main").strip() or "main"
    a_id = int(area_id or get_config()["areaId"])

    if acc_key.lower() == "all":
        pools = list_available_pools(a_id)
        if not pools:
            return {
                "account": "all", "accountLabel": "全部已抓取账号（合并）", "areaId": a_id,
                "day": "", "days": [], "fetchedAt": "", "shopName": "", "activityTitle": "",
                "activityId": get_config()["activityId"], "items": [], "prevDay": "", "sources": [],
            }, {}
        all_days = sorted({d for p in pools for d in p["days"]}, reverse=True)
        target_day = _norm_day(day) if day and _norm_day(day) in all_days else all_days[0]
        merged: dict[str, dict] = {}
        latest_fetch = ""
        sources = []
        act_title = ""
        act_id = get_config()["activityId"]
        for p in pools:
            use_day = target_day if target_day in p["days"] else p["days"][0]
            snap = load_snapshot(p["account"], a_id, use_day)
            if not snap:
                continue
            sources.append({"account": p["account"], "label": p["accountLabel"], "day": use_day,
                            "count": len(snap.get("items") or []), "shopName": snap.get("shopName") or ""})
            if (snap.get("fetchedAt") or "") > latest_fetch:
                latest_fetch = snap.get("fetchedAt") or ""
            if not act_title and snap.get("activityTitle"):
                act_title = snap["activityTitle"]
            if snap.get("activityId"):
                act_id = int(snap["activityId"])
            for it in snap.get("items") or []:
                sid = str(it.get("skuId") or "")
                if not sid:
                    continue
                cur = merged.get(sid)
                copy_it = dict(it)
                copy_it["poolAccount"] = p["account"]
                copy_it["poolAccountLabel"] = p["accountLabel"]
                if cur is None or _i(copy_it.get("sales7d")) > _i(cur.get("sales7d")):
                    merged[sid] = copy_it
        items = sorted(merged.values(), key=lambda x: (-_i(x.get("sales7d")), -_f(x.get("estGmv7d")), x["skuId"]))
        # 上一日期
        older = [d for d in all_days if d < target_day]
        prev_day = older[0] if older else ""
        prev_map: dict[str, dict] = {}
        if prev_day:
            for p in pools:
                if prev_day not in p["days"]:
                    continue
                psnap = load_snapshot(p["account"], a_id, prev_day)
                for it in (psnap or {}).get("items") or []:
                    sid = str(it.get("skuId") or "")
                    if sid and (sid not in prev_map or _i(it.get("sales7d")) > _i(prev_map[sid].get("sales7d"))):
                        prev_map[sid] = it
        return {
            "account": "all",
            "accountLabel": "全部已抓取账号（合并）",
            "areaId": a_id,
            "activityId": act_id,
            "activityTitle": act_title or "便宜包邮-长期资源位",
            "shopName": "、".join(s["shopName"] for s in sources if s.get("shopName")),
            "day": target_day,
            "days": all_days,
            "fetchedAt": latest_fetch,
            "realTotalCnt": len(items),
            "items": items,
            "prevDay": prev_day,
            "sources": sources,
        }, prev_map

    days = list_snapshot_days(acc_key, a_id)
    snap = load_snapshot(acc_key, a_id, day)
    if not snap:
        return {
            "account": acc_key, "accountLabel": _acct_label(acc_key), "areaId": a_id,
            "day": "", "days": days, "fetchedAt": "", "shopName": "", "activityTitle": "",
            "activityId": get_config()["activityId"], "items": [], "prevDay": "", "sources": [],
        }, {}
    prev_day, prev_map = _prev_snapshot_map(acc_key, a_id, snap.get("day") or "")
    items = [dict(it, poolAccount=acc_key, poolAccountLabel=_acct_label(acc_key)) for it in (snap.get("items") or [])]
    return {
        "account": acc_key,
        "accountLabel": snap.get("accountLabel") or _acct_label(acc_key),
        "areaId": a_id,
        "activityId": snap.get("activityId") or get_config()["activityId"],
        "activityTitle": snap.get("activityTitle") or "便宜包邮-长期资源位",
        "shopName": snap.get("shopName") or "",
        "venderId": snap.get("venderId") or "",
        "startTime": snap.get("startTime") or "",
        "duration": snap.get("duration") or "",
        "day": snap.get("day") or "",
        "days": days,
        "fetchedAt": snap.get("fetchedAt") or "",
        "realTotalCnt": _i(snap.get("realTotalCnt") or len(items)),
        "items": items,
        "prevDay": prev_day,
        "sources": [{"account": acc_key, "label": snap.get("accountLabel") or _acct_label(acc_key),
                     "day": snap.get("day") or "", "count": len(items),
                     "shopName": snap.get("shopName") or ""}],
    }, prev_map


def list_own_skus(pool_items: list[dict] | None = None) -> list[dict]:
    """汇总本地近 30 天（含近 7 天）商智商品明细，按 SKU 去重并保留主要归属账号。"""
    end = settings.today()
    s7 = (end - dt.timedelta(days=6)).isoformat()
    s30 = (end - dt.timedelta(days=29)).isoformat()
    end_iso = end.isoformat()
    pool_map = {str(it.get("skuId")): it for it in (pool_items or []) if it.get("skuId")}

    per: dict[str, dict] = {}
    for a in settings.ad_accounts():
        key = a["key"]
        label = a.get("label") or key
        try:
            p30 = pricewatch.build(key, s30, end_iso)
        except Exception:  # noqa: BLE001
            p30 = {"rows": []}
        try:
            p7 = pricewatch.build(key, s7, end_iso)
        except Exception:  # noqa: BLE001
            p7 = {"rows": []}
        map7 = {str(r.get("skuId")): r for r in (p7.get("rows") or []) if r.get("skuId")}
        for r in p30.get("rows") or []:
            sid = str(r.get("skuId") or "").strip()
            if not sid:
                continue
            r7 = map7.get(sid) or {}
            q30 = _i(r.get("qty"))
            q7 = _i(r7.get("qty"))
            a7 = _f(r7.get("amt"))
            price = _opt_f(r7.get("priceLatest")) or _opt_f(r.get("priceLatest"))
            img = _img_url(r.get("img") or r7.get("img"))
            nm = str(r.get("itemName") or r7.get("itemName") or "").strip()
            cur = per.get(sid)
            if cur is None:
                short_nm = ""
                try:
                    short_nm = report2._short_name(nm) or nm[:26]
                except Exception:  # noqa: BLE001
                    short_nm = nm[:26]
                per[sid] = {
                    "skuId": sid,
                    "skuName": nm,
                    "shortName": short_nm,
                    "img": img,
                    "accountKey": key,
                    "accountLabel": label,
                    "accounts": [label],
                    "ownQty7d": q7,
                    "ownAmt7d": round(a7, 2),
                    "ownQty30d": q30,
                    "ownAmt30d": round(_f(r.get("amt")), 2),
                    "ownPrice": price,
                    "specG": parse_spec_grams(nm),
                    "terms": extract_product_terms(nm),
                }
            else:
                if label not in cur["accounts"]:
                    cur["accounts"].append(label)
                # 取件数更大的账号为准，避免跨账号重复相加
                if q30 > cur["ownQty30d"] or (q30 == cur["ownQty30d"] and q7 > cur["ownQty7d"]):
                    cur["accountKey"] = key
                    cur["accountLabel"] = label
                    cur["ownQty30d"] = q30
                    cur["ownAmt30d"] = round(_f(r.get("amt")), 2)
                    cur["ownQty7d"] = q7
                    cur["ownAmt7d"] = round(a7, 2)
                    if price:
                        cur["ownPrice"] = price
                    if img:
                        cur["img"] = img

    rows = []
    for sid, item in per.items():
        pi = pool_map.get(sid)
        if pi:
            item["inPool"] = True
            item["poolSales7d"] = _i(pi.get("sales7d"))
            item["poolPrice"] = pi.get("pPrice")
            item["poolMinPrice"] = pi.get("minPrice")
            item["poolLow30d"] = _opt_price(pi.get("lowPrice30d"))
            item["poolStock"] = _i(pi.get("stock"))
            item["poolCate3"] = pi.get("cate3") or ""
            item["poolBrand"] = pi.get("brand") or ""
            item["poolErp"] = pi.get("erp") or ""
            item["poolOpportunity"] = bool(pi.get("opportunity"))
            item["poolAppliedStatus"] = _i(pi.get("appliedStatus"))
            item["poolAppliedReason"] = pi.get("appliedReason") or ""
            item["poolAppliedSupplier"] = pi.get("appliedSupplier") or ""
            if not item.get("img") and pi.get("img"):
                item["img"] = pi["img"]
            if not item.get("specG") and pi.get("specG"):
                item["specG"] = pi["specG"]
        else:
            item["inPool"] = False
            item["poolSales7d"] = None
            item["poolPrice"] = None
            item["poolMinPrice"] = None
            item["poolLow30d"] = None
            item["poolStock"] = None
            item["poolCate3"] = ""
            item["poolBrand"] = ""
            item["poolErp"] = ""
            item["poolOpportunity"] = False
            item["poolAppliedStatus"] = 0
            item["poolAppliedReason"] = ""
            item["poolAppliedSupplier"] = ""
        price_ref = item["poolPrice"] or item["ownPrice"]
        item["unitPrice500g"] = (
            round(price_ref / (item["specG"] / 500.0), 2)
            if (price_ref and item.get("specG") and item["specG"] > 0)
            else None
        )
        rows.append(item)

    rows.sort(key=lambda x: (-x["ownQty7d"], -x["ownAmt7d"], -x["ownQty30d"], x["skuId"]))
    return rows


# ---------------------------------------------------------------- 池子总览视图
def load_pool_view(account: str | None = None, day: str | None = None,
                   area_id: int | None = None) -> dict:
    cfg = get_config()
    acc_key = str(account or cfg["defaultAccount"] or "main").strip()
    a_id = int(area_id or cfg["areaId"])
    pool, prev_map = _load_merged_pool(acc_key, a_id, day)
    items = pool.get("items") or []
    own_skus = list_own_skus(items)
    own_id_map = {x["skuId"]: x for x in own_skus}
    custom_all = load_custom_matches()

    # 给池子每行标注是否本店 SKU 与较上次快照差值
    cate_agg: dict[str, dict] = {}
    brand_agg: dict[str, dict] = {}
    erp_agg: dict[str, dict] = {}
    tot_sales = 0
    tot_gmv = 0.0
    active_cnt = 0
    opp_cnt = 0
    own_in_pool = 0
    enriched_items = []

    for it in items:
        row = dict(it)
        sid = row["skuId"]
        own_info = own_id_map.get(sid)
        row["isOwn"] = bool(own_info)
        row["ownAccount"] = own_info["accountLabel"] if own_info else ""
        prev = prev_map.get(sid)
        if prev is not None:
            row["salesDelta"] = _i(row.get("sales7d")) - _i(prev.get("sales7d"))
            if row.get("pPrice") is not None and prev.get("pPrice") is not None:
                row["priceDelta"] = round(_f(row["pPrice"]) - _f(prev["pPrice"]), 2)
            else:
                row["priceDelta"] = None
        else:
            row["salesDelta"] = None
            row["priceDelta"] = None
        enriched_items.append(row)

        s7 = _i(row.get("sales7d"))
        gmv = _f(row.get("estGmv7d"))
        tot_sales += s7
        tot_gmv += gmv
        if s7 > 0:
            active_cnt += 1
        if row.get("opportunity"):
            opp_cnt += 1
        if row["isOwn"]:
            own_in_pool += 1

        c3 = row.get("cate3") or "未分类"
        ca = cate_agg.setdefault(c3, {"name": c3, "count": 0, "active": 0, "sales7d": 0, "gmv7d": 0.0})
        ca["count"] += 1
        ca["active"] += (1 if s7 > 0 else 0)
        ca["sales7d"] += s7
        ca["gmv7d"] += gmv

        br = row.get("brand") or "未知品牌"
        ba = brand_agg.setdefault(br, {"name": br, "count": 0, "sales7d": 0, "gmv7d": 0.0})
        ba["count"] += 1
        ba["sales7d"] += s7
        ba["gmv7d"] += gmv

        ep = row.get("erp") or "未知"
        ea = erp_agg.setdefault(ep, {"name": ep, "count": 0, "sales7d": 0, "gmv7d": 0.0})
        ea["count"] += 1
        ea["sales7d"] += s7
        ea["gmv7d"] += gmv

    cates = sorted(cate_agg.values(), key=lambda x: (-x["sales7d"], -x["count"]))
    for c in cates:
        c["gmv7d"] = round(c["gmv7d"], 2)
    brands = sorted(brand_agg.values(), key=lambda x: (-x["sales7d"], -x["count"]))
    for b in brands:
        b["gmv7d"] = round(b["gmv7d"], 2)
    erps = sorted(erp_agg.values(), key=lambda x: (-x["sales7d"], -x["count"]))
    for e in erps:
        e["gmv7d"] = round(e["gmv7d"], 2)

    # 给自有 SKU 附加自定义竞品数量
    for ox in own_skus:
        cm = custom_all.get(ox["skuId"]) or {}
        ox["pinnedCount"] = len(cm.get("pinned") or [])
        ox["hasCustomKw"] = bool(cm.get("keywords"))

    avail_pools = list_available_pools(a_id)
    acct_options = [{"key": a["key"], "label": a.get("label") or a["key"],
                     "hasData": any(p["account"] == a["key"] for p in avail_pools)}
                    for a in settings.ad_accounts() if a["key"] != "b"]

    return {
        "ok": True,
        "config": cfg,
        "account": pool["account"],
        "accountLabel": pool["accountLabel"],
        "areaId": pool["areaId"],
        "activityId": pool["activityId"],
        "activityTitle": pool["activityTitle"],
        "shopName": pool.get("shopName") or "",
        "day": pool.get("day") or "",
        "days": pool.get("days") or [],
        "prevDay": pool.get("prevDay") or "",
        "fetchedAt": pool.get("fetchedAt") or "",
        "sources": pool.get("sources") or [],
        "accountOptions": acct_options,
        "summary": {
            "total": len(enriched_items),
            "realTotalCnt": _i(pool.get("realTotalCnt") or len(enriched_items)),
            "active": active_cnt,
            "sales7d": tot_sales,
            "estGmv7d": round(tot_gmv, 2),
            "opportunity": opp_cnt,
            "ownInPool": own_in_pool,
            "ownTotal": len(own_skus),
        },
        "categories": cates,
        "brands": brands,
        "erps": erps,
        "ownSkus": own_skus,
        "items": enriched_items,
        "job": runtime_status(),
    }


# ---------------------------------------------------------------- 智能竞品匹配
def _median(vals: list[float]) -> float | None:
    arr = sorted(float(x) for x in vals if x is not None)
    if not arr:
        return None
    n = len(arr)
    mid = n // 2
    return round(arr[mid], 2) if n % 2 else round((arr[mid - 1] + arr[mid]) / 2.0, 2)


def match_competitors(own_sku: str, *, account: str | None = None, day: str | None = None,
                      area_id: int | None = None, keywords: list[str] | None = None,
                      scope: str = "smart", include_own_other: bool = False,
                      same_spec: bool = False, only_sales: bool = False,
                      only_opp: bool = False) -> dict:
    """为选中的自有 SKU 生成完整的竞品对标分析数据。"""
    cfg = get_config()
    acc_key = str(account or cfg["defaultAccount"] or "main").strip()
    a_id = int(area_id or cfg["areaId"])
    pool, prev_map = _load_merged_pool(acc_key, a_id, day)
    pool_items = pool.get("items") or []
    own_skus = list_own_skus(pool_items)
    own_id_map = {x["skuId"]: x for x in own_skus}
    pool_map = {str(it.get("skuId")): it for it in pool_items if it.get("skuId")}

    sku_s = str(own_sku or "").strip()
    own_info = own_id_map.get(sku_s)
    if not own_info and sku_s in pool_map:
        pi = pool_map[sku_s]
        own_info = {
            "skuId": sku_s,
            "skuName": pi.get("skuName") or "",
            "shortName": pi.get("shortName") or "",
            "img": pi.get("img") or "",
            "accountKey": acc_key,
            "accountLabel": _acct_label(acc_key),
            "accounts": [_acct_label(acc_key)],
            "ownQty7d": 0,
            "ownAmt7d": 0.0,
            "ownQty30d": 0,
            "ownAmt30d": 0.0,
            "ownPrice": pi.get("pPrice"),
            "specG": pi.get("specG"),
            "terms": extract_product_terms(pi.get("skuName") or ""),
            "inPool": True,
            "poolSales7d": pi.get("sales7d"),
            "poolPrice": pi.get("pPrice"),
            "poolMinPrice": pi.get("minPrice"),
            "poolLow30d": pi.get("lowPrice30d"),
            "poolStock": pi.get("stock"),
            "poolCate3": pi.get("cate3") or "",
            "poolBrand": pi.get("brand") or "",
            "poolErp": pi.get("erp") or "",
            "poolOpportunity": bool(pi.get("opportunity")),
            "poolAppliedStatus": _i(pi.get("appliedStatus")),
            "poolAppliedReason": pi.get("appliedReason") or "",
            "poolAppliedSupplier": pi.get("appliedSupplier") or "",
            "unitPrice500g": pi.get("unitPrice500g"),
        }
    if not own_info:
        return {"ok": False, "error": f"未找到 SKU {sku_s}"}

    custom = get_custom_match(sku_s)
    own_cls = classify_product(own_info.get("skuName") or "")
    auto_terms = [own_cls["canonical"]] if own_cls.get("canonical") else []
    if keywords is not None:
        clean_kw = [str(x).strip() for x in keywords if str(x).strip()]
        active_kws = clean_kw if clean_kw else auto_terms
        kw_source = "temp" if clean_kw else "auto"
    elif custom["keywords"]:
        active_kws = custom["keywords"]
        kw_source = "custom"
    else:
        active_kws = auto_terms
        kw_source = "auto"

    pinned_set = set(custom["pinned"])
    excluded_set = set(custom["excluded"])
    own_cate3 = own_info.get("poolCate3") or ""
    own_spec = own_info.get("specG")
    own_price = own_info.get("poolPrice") or own_info.get("ownPrice")
    own_unit = own_info.get("unitPrice500g")
    own_sales_pool = own_info.get("poolSales7d")
    own_sales_eff = _i(own_sales_pool) if own_info.get("inPool") else _i(own_info.get("ownQty7d"))
    own_canon = own_cls.get("canonical") or ""
    own_parent = own_cls.get("parent")
    own_is_fb = bool(own_cls.get("isFallback"))
    own_head = own_cls.get("head") or ""

    # 构建手动关键词及其同义词集合
    kw_groups = [(kw, expand_synonyms(kw)) for kw in active_kws]
    scope_norm = scope if scope in ("smart", "cate3", "pinned") else "smart"

    matched_rows: list[dict] = []
    for it in pool_items:
        sid = str(it.get("skuId") or "")
        if not sid or sid == sku_s:
            continue
        is_pinned = sid in pinned_set
        is_excluded = sid in excluded_set
        is_own_other = sid in own_id_map and sid != sku_s

        if is_excluded and not is_pinned:
            continue
        if is_own_other and not include_own_other and not is_pinned:
            continue

        title = str(it.get("skuName") or "")
        cate3 = str(it.get("cate3") or "")
        spec_g = it.get("specG")
        score = 0
        match_tier = 0
        hit_terms: list[str] = []

        if scope_norm == "pinned":
            if not is_pinned:
                continue
            score = 300
            match_tier = 3
            hit_terms = ["已锁定"]
        elif scope_norm == "cate3":
            if own_cate3:
                if cate3 != own_cate3 and not is_pinned:
                    continue
            score = 300 if is_pinned else 20
            match_tier = 3 if is_pinned else 1
            if is_pinned:
                hit_terms.append("已锁定")
            if cate3 == own_cate3 and own_cate3:
                hit_terms.append(f"同类目:{cate3}")
        else:
            # smart 模式：自动模式走「主体品类双向核验」；手动/临时词走「去赠品+主体区优先」
            comp_cls = classify_product(title)
            comp_canon = comp_cls.get("canonical") or ""
            comp_parent = comp_cls.get("parent")
            comp_head = comp_cls.get("head") or ""
            comp_clean = comp_cls.get("clean") or ""
            comp_is_fb = bool(comp_cls.get("isFallback"))

            if kw_source == "auto" and own_canon:
                if comp_canon and comp_canon == own_canon:
                    score = 100
                    match_tier = 2
                    hit_terms = [comp_canon]
                elif own_is_fb and comp_is_fb and comp_canon and (
                    (own_canon in comp_head) or (comp_canon in own_head)
                ):
                    score = 80
                    match_tier = 2
                    hit_terms = [comp_canon]
                elif own_parent and comp_parent == own_parent and comp_canon != own_canon:
                    score = 60
                    match_tier = 1
                    hit_terms = [f"{comp_canon}·同品类"]
            else:
                # 手动 / 临时关键词：始终先剥离赠品子句，优先核验主体区与标准品类
                for kw, syns in kw_groups:
                    if not kw:
                        continue
                    if (kw in comp_head) or (kw == comp_canon) or (comp_parent and kw == comp_parent):
                        score = max(score, 100)
                        match_tier = max(match_tier, 2)
                        if kw not in hit_terms:
                            hit_terms.append(kw)
                        continue
                    hit_syn = next(
                        (sy for sy in syns if sy and (
                            (sy in comp_head) or (sy == comp_canon) or (comp_parent and sy == comp_parent)
                        )),
                        None,
                    )
                    if hit_syn:
                        score = max(score, 85)
                        match_tier = max(match_tier, 2)
                        if hit_syn not in hit_terms:
                            hit_terms.append(hit_syn)
                        continue
                    # 仅当主体区未识别为其他已知品类时，才允许在去赠品的后缀中弱匹配
                    if comp_is_fb:
                        if kw in comp_clean:
                            score = max(score, 55)
                            match_tier = max(match_tier, 1)
                            if kw not in hit_terms:
                                hit_terms.append(kw)
                        else:
                            hit_syn2 = next((sy for sy in syns if sy and sy in comp_clean), None)
                            if hit_syn2:
                                score = max(score, 45)
                                match_tier = max(match_tier, 1)
                                if hit_syn2 not in hit_terms:
                                    hit_terms.append(hit_syn2)

            if not is_pinned and score == 0:
                continue
            if own_cate3 and cate3 == own_cate3:
                score += 15
            if own_spec and spec_g and abs(spec_g - own_spec) / max(own_spec, 1) <= 0.3:
                score += 10
            if is_pinned:
                score += 200
                match_tier = 3
                if "已锁定" not in hit_terms:
                    hit_terms.insert(0, "已锁定")

        if same_spec and not is_pinned:
            if not (own_spec and spec_g and abs(spec_g - own_spec) / max(own_spec, 1) <= 0.3):
                continue
        if only_sales and _i(it.get("sales7d")) <= 0 and not is_pinned:
            continue
        if only_opp and not it.get("opportunity") and not is_pinned:
            continue

        row = dict(it)
        p_price = row.get("pPrice")
        u_price = row.get("unitPrice500g")
        prev = prev_map.get(sid)
        row.update({
            "matchScore": score,
            "matchTier": match_tier,
            "matchedTerms": hit_terms,
            "isSelf": False,
            "isOwnOther": is_own_other,
            "ownAccount": own_id_map[sid]["accountLabel"] if is_own_other else "",
            "isPinned": is_pinned,
            "isExcluded": is_excluded,
            "priceDiff": round(p_price - own_price, 2) if (p_price is not None and own_price) else None,
            "priceDiffPct": round((p_price - own_price) / own_price * 100, 1) if (p_price is not None and own_price) else None,
            "unitPriceDiffPct": round((u_price - own_unit) / own_unit * 100, 1) if (u_price is not None and own_unit) else None,
            "salesDelta": (_i(row.get("sales7d")) - _i(prev.get("sales7d"))) if prev else None,
            "priceDelta": (round(_f(p_price) - _f(prev.get("pPrice")), 2)
                           if (prev and p_price is not None and prev.get("pPrice") is not None) else None),
        })
        matched_rows.append(row)

    # 锁定置顶 -> 精准同款(Tier>=2)优先于姐妹品系(Tier=1) -> 销量降序 -> 匹配分降序 -> 价格升序
    matched_rows.sort(key=lambda x: (
        0 if x["isPinned"] else 1,
        0 if x.get("matchTier", 1) >= 2 else 1,
        -_i(x.get("sales7d")),
        -x["matchScore"],
        _f(x.get("pPrice"), 999999),
    ))

    # 计算历史曲线（只取自有 + 前 25 名竞品，控制体积和速度）
    hist_ids = {sku_s} | {r["skuId"] for r in matched_rows[:25]}
    hist_acc = acc_key if acc_key.lower() != "all" else (cfg["defaultAccount"] or "main")
    hist_map = _history_by_sku(hist_acc, a_id, hist_ids, max_days=14)
    for r in matched_rows:
        r["history"] = hist_map.get(r["skuId"]) or []

    # 统计竞品口径 KPI（剔除「我司其他SKU」避免污染竞品中位数）
    pure_comps = [r for r in matched_rows if not r["isOwnOther"]]
    comp_prices = [r["pPrice"] for r in pure_comps if r.get("pPrice") is not None and r["pPrice"] > 0]
    comp_units = [r["unitPrice500g"] for r in pure_comps if r.get("unitPrice500g") is not None and r["unitPrice500g"] > 0]
    comp_mins = [r["minPrice"] for r in pure_comps if r.get("minPrice") is not None and r["minPrice"] > 0]
    comp_sales = [_i(r.get("sales7d")) for r in pure_comps]
    comp_active_sales = [s for s in comp_sales if s > 0]
    comp_total_sales = sum(comp_sales)
    comp_total_gmv = round(sum(_f(r.get("estGmv7d")) for r in pure_comps), 2)

    median_price = _median(comp_prices)
    avg_price = round(sum(comp_prices) / len(comp_prices), 2) if comp_prices else None
    median_unit = _median(comp_units)
    median_sales = _median(comp_active_sales) if comp_active_sales else 0.0
    min_threshold = min(comp_mins) if comp_mins else None

    # 本店销量在「本店 + 竞品」中的排名
    higher_cnt = sum(1 for r in pure_comps if _i(r.get("sales7d")) > own_sales_eff)
    own_rank = higher_cnt + 1
    total_with_own = len(pure_comps) + 1
    market_denom = comp_total_sales + own_sales_eff
    own_share_pct = round(own_sales_eff / market_denom * 100, 1) if market_denom > 0 else 0.0

    # 头部爆品
    top_comp = pure_comps[0] if pure_comps else None
    price_vs_median_pct = (
        round((own_price - median_price) / median_price * 100, 1)
        if (own_price and median_price)
        else None
    )
    unit_vs_median_pct = (
        round((own_unit - median_unit) / median_unit * 100, 1)
        if (own_unit and median_unit)
        else None
    )

    # ECharts 散点图（限制最多 120 个最相关/高销点，确保清晰）
    scatter = []
    if own_price:
        scatter.append({
            "skuId": sku_s,
            "name": own_info.get("shortName") or own_info.get("skuName") or sku_s,
            "price": own_price,
            "unitPrice": own_unit,
            "sales7d": own_sales_eff,
            "gmv7d": round(own_price * own_sales_eff, 2),
            "brand": own_info.get("poolBrand") or own_info.get("accountLabel") or "本店",
            "erp": own_info.get("poolErp") or "",
            "isSelf": True,
            "isOwnOther": False,
            "opportunity": bool(own_info.get("poolOpportunity")),
        })
    for r in matched_rows[:120]:
        if r.get("pPrice") is None:
            continue
        scatter.append({
            "skuId": r["skuId"],
            "name": r.get("shortName") or r.get("skuName") or r["skuId"],
            "price": r["pPrice"],
            "unitPrice": r.get("unitPrice500g"),
            "sales7d": _i(r.get("sales7d")),
            "gmv7d": _f(r.get("estGmv7d")),
            "brand": r.get("brand") or "",
            "erp": r.get("erp") or "",
            "isSelf": False,
            "isOwnOther": bool(r.get("isOwnOther")),
            "opportunity": bool(r.get("opportunity")),
        })

    # TOP 10 竞品对比条形图（始终带本店）
    top_bar = [
        {
            "skuId": r["skuId"],
            "name": r.get("shortName") or r["skuId"],
            "sales7d": _i(r.get("sales7d")),
            "price": r.get("pPrice"),
            "unitPrice": r.get("unitPrice500g"),
            "brand": r.get("brand") or "",
            "isSelf": False,
            "isOwnOther": bool(r.get("isOwnOther")),
        }
        for r in matched_rows[:10]
    ]
    top_bar.append({
        "skuId": sku_s,
        "name": f"★ {own_info.get('shortName') or sku_s}",
        "sales7d": own_sales_eff,
        "price": own_price,
        "unitPrice": own_unit,
        "brand": "本店",
        "isSelf": True,
        "isOwnOther": False,
    })
    top_bar.sort(key=lambda x: (-x["sales7d"], 0 if x["isSelf"] else 1))

    # 补充自有 SKU 历史曲线与较上次快照差值
    own_out = dict(own_info)
    own_prev = prev_map.get(sku_s)
    own_out["effectiveSales7d"] = own_sales_eff
    own_out["salesSource"] = "收品池7日" if own_info.get("inPool") else "商智7日(池外)"
    own_out["salesDelta"] = (
        (_i(own_sales_pool) - _i(own_prev.get("sales7d")))
        if (own_info.get("inPool") and own_prev is not None)
        else None
    )
    own_out["priceDelta"] = (
        round(_f(own_price) - _f(own_prev.get("pPrice")), 2)
        if (own_prev is not None and own_price is not None and own_prev.get("pPrice") is not None)
        else None
    )
    own_out["history"] = hist_map.get(sku_s) or []

    return {
        "ok": True,
        "own": own_out,
        "poolMeta": {
            "account": pool["account"],
            "accountLabel": pool["accountLabel"],
            "areaId": pool["areaId"],
            "day": pool.get("day") or "",
            "prevDay": pool.get("prevDay") or "",
            "fetchedAt": pool.get("fetchedAt") or "",
        },
        "matching": {
            "scope": scope_norm,
            "autoTerms": auto_terms,
            "activeKeywords": active_kws,
            "keywordSource": kw_source,
            "ownCategory": {"canonical": own_canon, "parent": own_parent},
            "pinned": custom["pinned"],
            "excluded": custom["excluded"],
            "sameSpec": bool(same_spec),
            "onlySales": bool(only_sales),
            "onlyOpp": bool(only_opp),
            "includeOwnOther": bool(include_own_other),
        },
        "kpi": {
            "compCount": len(pure_comps),
            "compActiveCount": len(comp_active_sales),
            "compTotalSales": comp_total_sales,
            "compTotalGmv": comp_total_gmv,
            "ownSales7d": own_sales_eff,
            "ownRank": own_rank,
            "totalWithOwn": total_with_own,
            "ownSharePct": own_share_pct,
            "medianPrice": median_price,
            "avgPrice": avg_price,
            "minPrice": min(comp_prices) if comp_prices else None,
            "maxPrice": max(comp_prices) if comp_prices else None,
            "minThreshold": min_threshold,
            "medianUnitPrice": median_unit,
            "medianSales": median_sales,
            "priceVsMedianPct": price_vs_median_pct,
            "unitVsMedianPct": unit_vs_median_pct,
            "topComp": {
                "skuId": top_comp["skuId"],
                "shortName": top_comp.get("shortName") or "",
                "sales7d": _i(top_comp.get("sales7d")),
                "pPrice": top_comp.get("pPrice"),
                "brand": top_comp.get("brand") or "",
            } if top_comp else None,
        },
        "scatter": scatter,
        "topBar": top_bar,
        "items": matched_rows,
    }


# ---------------------------------------------------------------- Excel 导出
def export_xlsx(rows: list[dict], title: str = "收品池竞品销量", mode: str = "pool") -> bytes:
    """导出为带暖墨风格表头的 .xlsx 字节流。"""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\\/*?:\[\]]", "_", title)[:28] or "竞品销量"

    if mode == "match":
        headers = [
            "SKU编号", "SPU编号", "商品名称", "归属/锁定", "品牌", "三级类目", "所属采销",
            "近7天销量", "销量变化Δ", "估算7日GMV(元)", "京东价(元)", "较本店价差%",
            "折合元/斤", "门槛价(元)", "30天最低价(元)", "库存", "可售天数",
            "机会商品", "报名状态", "已报名供应商", "提报说明", "匹配词",
        ]
    else:
        headers = [
            "SKU编号", "SPU编号", "商品名称", "本店SKU", "品牌", "一级类目", "二级类目", "三级类目",
            "所属采销", "近7天销量", "销量变化Δ", "估算7日GMV(元)", "京东价(元)", "折合元/斤",
            "门槛价(元)", "30天最低价(元)", "库存", "可售天数", "机会商品", "报名状态",
            "已报名供应商", "提报说明",
        ]

    header_fill = PatternFill("solid", fgColor="181715")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FAF9F5")
    body_font = Font(name="Microsoft YaHei", size=9, color="252523")
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col_idx)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 24

    for r in rows:
        status_txt = "已提报/重复" if _i(r.get("appliedStatus")) == 1 else "可报名"
        opp_txt = "是" if r.get("opportunity") else "否"
        if mode == "match":
            tag = "已锁定" if r.get("isPinned") else ("本店其他" if r.get("isOwnOther") else "竞品")
            vals = [
                r.get("skuId"), r.get("spuId"), r.get("skuName"), tag,
                r.get("brand"), r.get("cate3"), r.get("erp"),
                _i(r.get("sales7d")), r.get("salesDelta"), r.get("estGmv7d"),
                r.get("pPrice"), r.get("priceDiffPct"), r.get("unitPrice500g"),
                r.get("minPrice"), r.get("lowPrice30d"), _i(r.get("stock")),
                r.get("stockDays"), opp_txt, status_txt, r.get("appliedSupplier"),
                r.get("appliedReason"), "、".join(r.get("matchedTerms") or []),
            ]
        else:
            vals = [
                r.get("skuId"), r.get("spuId"), r.get("skuName"),
                (r.get("ownAccount") or "是") if r.get("isOwn") else "",
                r.get("brand"), r.get("cate1"), r.get("cate2"), r.get("cate3"),
                r.get("erp"), _i(r.get("sales7d")), r.get("salesDelta"), r.get("estGmv7d"),
                r.get("pPrice"), r.get("unitPrice500g"), r.get("minPrice"),
                r.get("lowPrice30d"), _i(r.get("stock")), r.get("stockDays"),
                opp_txt, status_txt, r.get("appliedSupplier"), r.get("appliedReason"),
            ]
        ws.append(vals)

    for row_cells in ws.iter_rows(min_row=2, max_row=ws.max_row):
        for cell in row_cells:
            cell.font = body_font
            cell.alignment = Alignment(vertical="center")

    widths = [15, 15, 42, 11, 10, 12, 14, 11, 10, 14, 11, 12, 11, 11, 13, 10, 10, 9, 12, 16, 36, 18]
    for i, w in enumerate(widths[:len(headers)], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "D2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(ws.max_row, 1)}"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- /cache 页面接入
def cache_entries() -> list[dict]:
    root = _data_root()
    out: list[dict] = []
    if not root.exists():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        m = re.match(r"^([a-zA-Z0-9_-]+)_(\d+)$", d.name)
        if not m:
            continue
        acc, aid = m.group(1), m.group(2)
        for fp in sorted(d.glob("*.json.gz")):
            dm = re.match(r"^(\d{4}-\d{2}-\d{2})\.json\.gz$", fp.name)
            if not dm:
                continue
            day = dm.group(1)
            snap = _read_gz(fp) or {}
            st = fp.stat()
            items = snap.get("items") or []
            tot_sales = sum(_i(x.get("sales7d")) for x in items)
            out.append({
                "mode": "mc_compete",
                "account": acc,
                "accountLabel": f"{_acct_label(acc)} · 池{aid}",
                "start": day,
                "end": day,
                "rows": len(items),
                "total": tot_sales,
                "jobId": snap.get("fetchedAt"),
                "savedAt": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                "sizeKB": round(st.st_size / 1024, 1),
                "files": [f"{d.name}/{fp.name}"],
                "legacy": False,
                "stale": snap.get("schema") != SCHEMA,
            })
    return out


def delete_cache(account: str, start: str, end: str, file: str = "") -> dict:
    root = _data_root()
    deleted = []
    if file and "/" in file and ".." not in file:
        target = root / file
        if target.exists():
            target.unlink()
            deleted.append(file)
            return {"ok": True, "deleted": deleted, "error": None}
    cfg = get_config()
    day = _norm_day(start or end)
    fp = _snapshot_path(account or cfg["defaultAccount"], cfg["areaId"], day)
    if fp.exists():
        fp.unlink()
        deleted.append(f"{fp.parent.name}/{fp.name}")
    return {"ok": True, "deleted": deleted, "error": None if deleted else "没有找到对应的快照文件"}
