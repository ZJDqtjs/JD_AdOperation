# -*- coding: utf-8 -*-
"""抓取结果的本地缓存：以 JSON 落地，便于复跑与分步处理。

支持多账号：account=None/主账号 -> data/；其他账号 -> data/<account>/。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import config


def _path(name: str, account: str | None = None) -> Path:
    d = config.account_dir(account)
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{name}.json"


def save(name: str, payload: Any, account: str | None = None) -> Path:
    p = _path(name, account)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def save_merge_map(name: str, payload: dict, account: str | None = None) -> Path:
    """按 `map` 的 key 合并落盘：新抓到的条目覆盖同 key，旧条目保留。

    SPU/计划级 SKU 名单是「历史累积」的：计划停投或从推广管理列表消失后，
    新一次抓取就查不到它了。整份覆盖会让历史区间的计划丢掉「在投 SKU」映射，
    报表只能退回 SPU 全量（含黑名单）甚至把 SPU 当 SKU。所以这里做增量合并。
    """
    old = load(name, account) or {}
    merged = dict(old.get("map") or {})
    merged.update(payload.get("map") or {})
    out = dict(payload)
    out["map"] = merged
    out["prevFetchedAt"] = old.get("fetchedAt")
    return save(name, out, account)


def load(name: str, account: str | None = None) -> Any:
    p = _path(name, account)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def exists(name: str, account: str | None = None) -> bool:
    return _path(name, account).exists()
