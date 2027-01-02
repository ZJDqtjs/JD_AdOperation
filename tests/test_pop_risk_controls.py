# -*- coding: utf-8 -*-
"""POP 账号防风控与隔离回归测试。

验证：
  1. itemprobe._probe_pool_accounts / _pick_idle_account 排除 POP 订单账号与纯联盟账号；
  2. unionprice._default_union_account 优先非 POP 联盟账号，不再硬编码回退到 acct4；
  3. pop_orders._consignee_delay_ms 在 400ms ± 100ms（300~500ms）内随机抖动；
  4. LoginSession._keepalive_once 对 POP 账号按 KEEPALIVE_POP_INTERVAL 放宽频率，
     跳过期间保留上次在线计数，且 force=True 时立即续期。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMPROOT = ROOT / "tmp"
_TMPROOT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="jdroi_poprisk_", dir=str(_TMPROOT)))

os.environ["JD_DATA_DIR"] = str(TMP / "data")
os.environ.setdefault("JD_COSTS_URL", "")
os.environ["JD_AUTH_DIR"] = str(TMP / "auth")
os.environ["JD_CONFIG_DIR"] = str(TMP / "config")
os.environ["JD_EXCEL_PATH"] = str(TMP / "config" / "missing.xlsx")
os.environ["JD_HEADLESS"] = "1"
os.environ["JD_ENABLE_SCHEDULER"] = "0"
os.environ["JD_RUN_ON_START"] = "0"
os.environ["JD_KEEPALIVE_INTERVAL"] = "1200"
os.environ["JD_KEEPALIVE_POP_INTERVAL"] = "7200"

(TMP / "config").mkdir(parents=True, exist_ok=True)
(TMP / "config" / "accounts.json").write_text(json.dumps([
    {"key": "main", "label": "梓云茶", "account_id": 1001, "main": True},
    {"key": "b", "label": "雨润禾", "account_id": 1002},
    {"key": "acct4", "label": "沛沛佳pop", "account_id": 0, "login_type": "pop", "orders_only": True},
    {"key": "acct5", "label": "ZJD京东联盟", "account_id": 0, "login_type": "union"},
], ensure_ascii=False), encoding="utf-8")

for k in ("main", "b", "acct4", "acct5"):
    (TMP / "auth" / k).mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(ROOT))
from jd_roi import browser, itemprobe, pop_orders, profile_lock, settings, unionprice, webapp  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: got={got!r} want={want!r}")
    if not ok:
        FAILS.append(name)


def check_true(name: str, cond: bool) -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        FAILS.append(name)


def main() -> int:
    print("[1] 商品前台价查价池必须排除 POP 与纯联盟账号")
    pool_keys = [k for k, _ in itemprobe._probe_pool_accounts()]
    check("分片查价池只含广告账号", pool_keys, ["main", "b"])
    check("直接传入 acct4 也不会选到 acct4", itemprobe._pick_idle_account("acct4") != "acct4", True)

    # 即使 main 被锁，也不会挑到 acct4
    assert profile_lock.acquire("main", timeout=5, name="test")
    try:
        picked = itemprobe._pick_idle_account("main")
        check("main 被锁时挑到空闲广告账号 b 而非 acct4", picked, "b")
    finally:
        profile_lock.release("main")

    # 即使 acct4 临时挂了 pop+union，也不进分片查价池
    settings.update_account("acct4", purposes=["pop", "union"])
    pool_keys2 = [k for k, _ in itemprobe._probe_pool_accounts()]
    check("双用途 POP+联盟 仍不进分片查价池", pool_keys2, ["main", "b"])
    u_key, _ = unionprice._default_union_account()
    check("默认联盟账号优先非 POP 账号 acct5", u_key, "acct5")
    settings.update_account("acct4", purposes=["pop"], login_type="pop")

    print("\n[2] 收件人解密请求间隔：400ms ± 100ms 随机抖动")
    check("默认基准间隔 400ms", pop_orders.CONSIGNEE_DELAY_MS, 400)
    check("默认抖动 100ms", pop_orders.CONSIGNEE_JITTER_MS, 100)
    samples = [pop_orders._consignee_delay_ms() for _ in range(100)]
    check_true("100 次采样均落在 [300, 500] ms", all(300 <= x <= 500 for x in samples))
    check_true("100 次采样存在真实随机变化", len(set(samples)) >= 10)

    print("\n[3] POP 账号保活频率放宽（2 小时），普通账号仍每轮保活")
    check("默认 POP 保活间隔 7200s", settings.KEEPALIVE_POP_INTERVAL, 7200)
    launched: list[str] = []

    class _FakePage:
        def __init__(self):
            self.url = "https://shop.jd.com/jdm/trade/orders/order-list"

        def on(self, *_a, **_k):
            pass

        def goto(self, url, **_k):
            self.url = url

        def wait_for_timeout(self, _ms):
            pass

        def evaluate(self, _js):
            return True

    class _FakeCtx:
        def __init__(self):
            self.pages = [_FakePage()]

        def cookies(self):
            return [{"name": "thor", "value": "tok", "domain": ".jd.com", "path": "/"}]

        def close(self):
            pass

    class _FakePW:
        def stop(self):
            pass

    def fake_launch(headless=None, account=None):
        launched.append(str(account))
        return _FakePW(), _FakeCtx()

    orig_launch = browser.launch_persistent
    orig_session_ok = browser.session_ok
    orig_union_ok = browser.union_session_ok
    orig_pop_ok = browser.pop_session_ok
    orig_dwell = settings.KEEPALIVE_DWELL_MS
    browser.launch_persistent = fake_launch
    browser.session_ok = lambda _p: True
    browser.union_session_ok = lambda _c, _p: True
    browser.pop_session_ok = lambda _c, _p: True
    settings.KEEPALIVE_DWELL_MS = 10
    try:
        ls = webapp.LoginSession()
        n1 = ls._keepalive_once(force=False)
        check("第 1 轮全部 4 个账号都参与保活", launched, ["main", "b", "acct4", "acct5"])
        check("第 1 轮返回 4 个在线", n1, 4)

        launched.clear()
        n2 = ls._keepalive_once(force=False)
        check("第 2 轮自动跳过冷却中的 POP 账号 acct4", launched, ["main", "b", "acct5"])
        check("第 2 轮跳过 POP 但保留其在线计数（仍为 4）", n2, 4)
        snap = ls.keepalive_snapshot()
        check("keepalive_snapshot 暴露 popIntervalSec=7200", snap.get("popIntervalSec"), 7200)
        check("keepalive_snapshot 保留 acct4=True", snap["accounts"].get("acct4"), True)

        launched.clear()
        n3 = ls._keepalive_once(force=True)
        check("手动 force=True 时立即检查包含 POP 在内的全部账号", launched, ["main", "b", "acct4", "acct5"])
        check("force=True 返回 4 个在线", n3, 4)

        # 模拟超过 POP 保活周期后再次自动触发
        ls.keep_last_at_by_account["acct4"] -= 7300
        launched.clear()
        n4 = ls._keepalive_once(force=False)
        check("超过 2 小时后 POP 账号重新参与保活", launched, ["main", "b", "acct4", "acct5"])
        check("超期轮次返回 4 个在线", n4, 4)
    finally:
        browser.launch_persistent = orig_launch
        browser.session_ok = orig_session_ok
        browser.union_session_ok = orig_union_ok
        browser.pop_session_ok = orig_pop_ok
        settings.KEEPALIVE_DWELL_MS = orig_dwell

    print("\n" + ("ALL PASS" if not FAILS else f"FAILURES({len(FAILS)}): {FAILS}"))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    code = main()
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
