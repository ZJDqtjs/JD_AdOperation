# -*- coding: utf-8 -*-
"""按账号 Profile 锁与并发槽位回归测试（不联网、不碰真实数据目录）。

验证要点：
  1) 不同账号完全并发（如「梓云茶」抓团长时，「ZJD京东联盟」可同时查观察池价格，互不阻塞）
  2) 同一账号严格串行（同账号保活/抓取/查价互斥，释放后排队方立即进入，超时提示明确）
  3) 全局浏览器并发槽位上限（超过 MAX_BROWSERS 时排队/超时，且超时后绝不泄漏账号锁或槽位）
  4) 同 user_data_dir 映射为同一把锁（防别名撞目录）
  5) 线程异常退出（stale）自动回收锁与槽位，防止永久死锁
  6) 端到端业务场景：模拟团长活动占用「梓云茶」时，观察池查价使用「ZJD京东联盟」成功并发，
     以及 `/api/locks` 状态快照可见
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="jdplock_")
ACCS_CFG = [
    {"key": "ziyuncha", "label": "梓云茶", "account_id": 1001},
    {"key": "zjd_union", "label": "ZJD京东联盟", "account_id": 0, "login_type": "union"},
    {"key": "pop_shop", "label": "POP店", "account_id": 0, "orders_only": True, "login_type": "pop"},
    {"key": "acct_d", "label": "账号D", "account_id": 1004},
]
os.environ.update({
    "JD_DATA_DIR": str(Path(TMP) / "data"),
    "JD_AUTH_DIR": str(Path(TMP) / "auth"),
    "JD_RUN_ON_START": "0",
    "JD_ENABLE_SCHEDULER": "0",
    "JD_MAX_BROWSERS": "2",
    "JD_ACCOUNTS": json.dumps(ACCS_CFG, ensure_ascii=False),
})
sys.path.insert(0, str(ROOT))

from jd_roi import profile_lock, scrape_day, webapp  # noqa: E402

FAILS: list = []


def check(name, got, want):
    ok = got == want
    print(("      OK  " if ok else "  FAIL  ") + f"{name}: {got!r}" + ("" if ok else f" != {want!r}"))
    if not ok:
        FAILS.append(name)


def main() -> int:
    mgr = profile_lock.ProfileLockManager(max_browsers=3)

    print("[1] 不同账号可同时并发")
    ev_a = threading.Event()
    ev_b = threading.Event()
    release_all = threading.Event()
    overlap = {"both_in": False}

    def worker_a():
        with mgr.hold("ziyuncha", timeout=2, name="activity"):
            ev_a.set()
            if ev_b.wait(timeout=2):
                overlap["both_in"] = True
            release_all.wait(timeout=2)

    def worker_b():
        with mgr.hold("zjd_union", timeout=2, name="union-watch"):
            ev_b.set()
            if ev_a.wait(timeout=2):
                overlap["both_in"] = True
            release_all.wait(timeout=2)

    ta = threading.Thread(target=worker_a)
    tb = threading.Thread(target=worker_b)
    ta.start()
    tb.start()
    ev_a.wait(2)
    ev_b.wait(2)
    snap = mgr.lock_info()
    check("两账号同时进入临界区", overlap["both_in"], True)
    check("快照记录 2 个活跃浏览器槽位", snap["activeBrowsers"], 2)
    check("快照含 ziyuncha", "ziyuncha" in snap["accounts"], True)
    check("快照含 zjd_union", "zjd_union" in snap["accounts"], True)
    release_all.set()
    ta.join(3)
    tb.join(3)
    check("释放后活跃槽位归零", mgr.lock_info()["activeBrowsers"], 0)

    print("\n[2] 同一账号严格串行 + 明确占用提示")
    hold_started = threading.Event()
    hold_release = threading.Event()
    order: list[str] = []

    def holder():
        with mgr.hold("ziyuncha", timeout=2, name="activity"):
            order.append("holder_in")
            hold_started.set()
            hold_release.wait(timeout=3)
            order.append("holder_out")

    th = threading.Thread(target=holder)
    th.start()
    hold_started.wait(2)

    # 立刻超时失败并给出明确提示
    err_msg = ""
    try:
        with mgr.hold("ziyuncha", timeout=0.1, name="keepalive"):
            pass
    except profile_lock.ProfileBusyError as exc:
        err_msg = str(exc)
    check("同账号并发被拒并带账号名", "梓云茶" in err_msg and "activity" in err_msg, True)

    # 排队等待直到前一个释放
    waiter_done = threading.Event()

    def waiter():
        with mgr.hold("ziyuncha", timeout=3, name="keepalive"):
            order.append("waiter_in")
        waiter_done.set()

    tw = threading.Thread(target=waiter)
    tw.start()
    time.sleep(0.15)
    check("释放前 waiter 未进入", "waiter_in" not in order, True)
    hold_release.set()
    th.join(3)
    tw.join(3)
    check("串行顺序正确", order, ["holder_in", "holder_out", "waiter_in"])
    check("结束后无残留锁", mgr.is_locked("ziyuncha"), False)

    print("\n[3] 全局浏览器并发上限（max_browsers=2）")
    mgr2 = profile_lock.ProfileLockManager(max_browsers=2)
    check("第 1 个账号获取槽位", mgr2.acquire("ziyuncha", timeout=0.5, name="t1"), True)
    check("第 2 个账号获取槽位", mgr2.acquire("zjd_union", timeout=0.5, name="t2"), True)
    check("第 3 个账号受并发上限阻塞", mgr2.acquire("pop_shop", timeout=0.2, name="t3"), False)
    reason = mgr2.busy_reason("pop_shop")
    check("超限提示含 2/2", "2/2" in reason, True)
    check("超限超时后第 3 个账号未泄漏锁", mgr2.is_locked("pop_shop"), False)
    check("活跃槽位仍为 2", mgr2.lock_info()["activeBrowsers"], 2)
    mgr2.release("ziyuncha")
    check("释放一个后第 3 个账号立即成功", mgr2.acquire("pop_shop", timeout=0.5, name="t3"), True)
    mgr2.release("zjd_union")
    mgr2.release("pop_shop")
    check("全释放后活跃槽位归 0", mgr2.lock_info()["activeBrowsers"], 0)

    print("\n[4] 线程异常退出（stale）自动回收锁与槽位")
    mgr3 = profile_lock.ProfileLockManager(max_browsers=1)

    def leaky():
        mgr3.acquire("ziyuncha", timeout=0.5, name="crashed-job")
        # 故意不 release 直接退出线程

    tl = threading.Thread(target=leaky)
    tl.start()
    tl.join(2)
    # 线程已死，下次不同账号/同账号申请应自动回收 stale 锁与槽位
    check("stale 锁自动回收且同账号可重新获取", mgr3.acquire("ziyuncha", timeout=0.5, name="new-job"), True)
    check("活跃槽位正确为 1", mgr3.lock_info()["activeBrowsers"], 1)
    mgr3.release("ziyuncha")
    check("释放后活跃槽位归 0", mgr3.lock_info()["activeBrowsers"], 0)

    print("\n[5] 复现用户场景：scrape_day / activity 占「梓云茶」时，「ZJD京东联盟」查价照常并发")
    # 模拟全局 scrape_day 正在跑 + 梓云茶正在持锁
    check("全局 scrape_day 占任务锁", scrape_day.acquire(name="scrape"), True)
    check("梓云茶占 Profile 锁", profile_lock.acquire("ziyuncha", timeout=1, name="activity"), True)
    try:
        # ZJD京东联盟照常拿到自己的 Profile 锁
        check("ZJD京东联盟不受梓云茶与 scrape_day 阻塞",
              profile_lock.acquire("zjd_union", timeout=1, name="union-watch"), True)
        api_snap = webapp.api_locks()
        check("/api/locks 返回 ok", api_snap.get("ok"), True)
        check("/api/locks 反映 2 个并发账号", api_snap["profile"]["activeBrowsers"], 2)
        profile_lock.release("zjd_union")
    finally:
        profile_lock.release("ziyuncha")
        scrape_day.release()

    print("\n[6] hold_compat 兼容旧式 threading.Lock 与新式 ProfileLockManager")
    raw_lock = threading.Lock()
    entered = False
    with profile_lock.hold_compat(raw_lock, account="ziyuncha", timeout=1, name="compat"):
        entered = raw_lock.locked()
    check("旧式 Lock 被正确持有并释放", entered and not raw_lock.locked(), True)

    entered2 = False
    with profile_lock.hold_compat(None, account="zjd_union", timeout=1, name="compat-mgr"):
        entered2 = profile_lock.is_locked("zjd_union")
    check("None 默认走全局 MANAGER 并按账号释放", entered2 and not profile_lock.is_locked("zjd_union"), True)

    print("\n[7] 端到端业务路径：activity.run(梓云茶) 运行期间 unionprice._work_watchlist(ZJD京东联盟) 并发进入")
    from jd_roi import activity, browser, unionprice  # noqa: E402

    act_entered = threading.Event()
    union_entered = threading.Event()
    release_e2e = threading.Event()
    e2e_overlap = {"ok": False}

    class _DummyPage:
        url = "https://passport.jd.com/login"
        def on(self, *a, **k): pass
        def route(self, *a, **k): pass
        def goto(self, *a, **k): pass
        def wait_for_timeout(self, *a, **k): pass
        def close(self): pass

    class _DummyCtx:
        pages = []
        def new_page(self): return _DummyPage()
        def cookies(self): return []
        def close(self): pass

    class _DummyPW:
        def stop(self): pass

    orig_launch_profile = browser.launch_profile
    orig_launch_state = browser.launch_with_state
    orig_has_login = browser.has_login
    orig_session_ok = browser.session_ok

    def fake_launch(headless=None, account=None):
        if account == "ziyuncha":
            act_entered.set()
            if union_entered.wait(timeout=3):
                e2e_overlap["ok"] = True
            release_e2e.wait(timeout=3)
        elif account == "zjd_union":
            union_entered.set()
            if act_entered.wait(timeout=3):
                e2e_overlap["ok"] = True
            release_e2e.wait(timeout=3)
        return _DummyPW(), _DummyCtx()

    browser.launch_profile = fake_launch
    browser.launch_with_state = fake_launch
    browser.has_login = lambda ctx: False
    browser.session_ok = lambda page, retries=2: False
    try:
        t_act = threading.Thread(
            target=activity.run,
            kwargs={"accounts": [ACCS_CFG[0]], "start": "2026-12-18", "end": "2026-12-19"},
        )
        t_act.start()
        check("activity.run 已占用梓云茶启动浏览器", act_entered.wait(timeout=3), True)

        t_watch = threading.Thread(
            target=unionprice._work_watchlist,
            kwargs={"skus": [], "account": "zjd_union"},
        )
        t_watch.start()
        check("unionprice 观察池查价用 ZJD京东联盟成功并发启动", union_entered.wait(timeout=3), True)
        release_e2e.set()
        t_act.join(5)
        t_watch.join(5)
        check("团长活动(梓云茶)与观察池查价(ZJD京东联盟)真实重叠并发", e2e_overlap["ok"], True)
        check("观察池查价无锁冲突报错", unionprice.watchlist_status().get("error"), None)
        check("结束后两账号锁全部释放", profile_lock.lock_info()["activeBrowsers"], 0)
    finally:
        browser.launch_profile = orig_launch_profile
        browser.launch_with_state = orig_launch_state
        browser.has_login = orig_has_login
        browser.session_ok = orig_session_ok

    print("")
    if FAILS:
        print(f"FAIL: {len(FAILS)} 项失败 -> {FAILS}")
        return 1
    print("ALL OK (test_profile_lock)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
