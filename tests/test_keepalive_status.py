# -*- coding: utf-8 -*-
"""保活在线状态同步、持久化恢复与前端紧凑展示测试。

覆盖：
  1. _keepalive_once() 检查后直接回写 accounts_state（logged_in / logged_out + source='keepalive' + at）；
  2. 账号被 profile_lock 占用时保留原已知状态，不误判掉线；
  3. 状态快照落盘到 DATA_DIR/login_status.json（无 Cookie/凭据），重建 LoginSession 后立即可读；
  4. /api/login/accounts 与 /api/accounts 返回全量账号 + keepalive 汇总；
  5. 真实无头 Chromium 打开 /（控制台）与 /login：零 pageerror，控制台登录卡片紧凑展示状态点胶囊，
     /login 账号表直接显示「自动保活 · X 秒前」与顶部保活状态。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMPROOT = ROOT / "tmp"
_TMPROOT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="jdroi_keepst_", dir=str(_TMPROOT)))

ACCOUNTS_CFG = [
    {"key": "main", "label": "梓云茶", "account_id": 1001, "login_type": "jzt", "show_in_reports": True, "main": True},
    {"key": "b", "label": "雨润禾", "account_id": 1002, "login_type": "jzt", "show_in_reports": True},
    {"key": "acct1", "label": "蛇吞象水果", "account_id": 1003, "login_type": "jzt", "show_in_reports": True},
    {"key": "acct3", "label": "蛇吞象蔬菜", "account_id": 1004, "login_type": "jzt", "show_in_reports": True},
    {"key": "acct2", "label": "沛沛佳", "account_id": 1005, "login_type": "jzt", "show_in_reports": True},
    {"key": "acct4", "label": "沛沛佳pop", "account_id": 0, "login_type": "pop", "purposes": ["pop"], "show_in_reports": False},
    {"key": "acct5", "label": "ZJD京东联盟", "account_id": 0, "login_type": "union", "purposes": ["union"], "show_in_reports": False},
]

os.environ["JD_DATA_DIR"] = str(TMP / "data")
os.environ.setdefault("JD_COSTS_URL", "")
os.environ["JD_AUTH_DIR"] = str(TMP / "auth")
os.environ["JD_CONFIG_DIR"] = str(TMP / "config")
os.environ["JD_EXCEL_PATH"] = str(TMP / "config" / "missing.xlsx")
os.environ["JD_ACCOUNTS"] = json.dumps(ACCOUNTS_CFG, ensure_ascii=False)
os.environ["JD_HEADLESS"] = "1"
os.environ["JD_ENABLE_SCHEDULER"] = "0"
os.environ["JD_RUN_ON_START"] = "0"
os.environ["JD_KEEPALIVE"] = "1"
os.environ["JD_KEEPALIVE_DWELL"] = "100"
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jd_roi import browser, settings, webapp  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = str(got) == str(want)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: got={got} want={want}")
    if not ok:
        FAILS.append(name)


def check_true(name: str, cond: bool, extra: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f" ({extra})" if extra else ""))
    if not cond:
        FAILS.append(name)


class FakePage:
    def __init__(self, account: str):
        self.account = account
        self.url = ""

    def on(self, *_a, **_kw):
        pass

    def goto(self, url: str, **_kw):
        self.url = url

    def wait_for_timeout(self, _ms: int):
        pass


class FakeCtx:
    def __init__(self, account: str, online: bool):
        self.account = account
        self.online = online
        self.pages = [FakePage(account)]

    def cookies(self):
        if not self.online:
            return []
        return [{"name": "thor", "value": "fake_ticket", "domain": ".jd.com", "path": "/"}]

    def close(self):
        pass


class FakePW:
    def stop(self):
        pass


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    settings.ensure_dirs()
    online_map = {
        "main": True,
        "b": True,
        "acct1": False,   # 模拟该账号掉线
        "acct3": True,
        "acct2": True,
        "acct4": True,
        "acct5": True,
    }

    orig_launch = browser.launch_persistent
    orig_has = browser.has_login
    orig_jzt = browser.session_ok
    orig_pop = browser.pop_session_ok
    orig_union = browser.union_session_ok
    orig_pin = browser.jd_cookie_pin
    try:
        browser.launch_persistent = lambda headless=None, account=None: (
            FakePW(), FakeCtx(account or "main", online_map.get(account or "main", False))
        )
        browser.has_login = lambda ctx: bool(ctx.online)
        browser.session_ok = lambda page: online_map.get(page.account, False)
        browser.pop_session_ok = lambda ctx, page: online_map.get(page.account, False)
        browser.union_session_ok = lambda ctx, page: online_map.get(page.account, False)
        browser.jd_cookie_pin = lambda ctx: "jd_union_demo"

        print("[1] _keepalive_once 自动回写 accounts_state 并落盘")
        login = webapp._login
        login.keep_state = "running"
        n_ok = login._keepalive_once(force=True)
        with login._lock:
            login.keep_last_at = time.time()
            login.keep_count = 1
        login._save_status_cache()

        check("保活统计在线数", n_ok, 6)
        snap = login.accounts_snapshot()["accounts"]
        check("main 状态为 logged_in", snap["main"]["state"], "logged_in")
        check("main 来源为 keepalive", snap["main"]["source"], "keepalive")
        check("acct1 掉线判为 logged_out", snap["acct1"]["state"], "logged_out")
        check("acct4 POP 在线", snap["acct4"]["state"], "logged_in")
        check("acct5 联盟在线含昵称", "jd_union_demo" in snap["acct5"]["message"], True)

        cache_file = Path(settings.DATA_DIR) / "login_status.json"
        check_true("login_status.json 已落盘", cache_file.exists())
        raw = cache_file.read_text(encoding="utf-8")
        check_true("状态文件不含 Cookie/thor 凭据", "fake_ticket" not in raw)

        print("\n[2] 重启模拟：新 LoginSession 自动从磁盘恢复状态")
        reborn = webapp.LoginSession()
        rsnap = reborn.accounts_snapshot()["accounts"]
        check("重启后 main 立刻恢复 logged_in", rsnap["main"]["state"], "logged_in")
        check("重启后 acct1 立刻恢复 logged_out", rsnap["acct1"]["state"], "logged_out")
        check_true("重启后恢复 keep_last_at_by_account", reborn.keep_last_at_by_account.get("acct4", 0) > 0)

        print("\n[3] Profile 锁被抓取占用时，保活跳过且不误判掉线")
        # 临时把 _profile_lock.acquire 模拟成忙
        orig_acq = login._profile_lock.acquire
        login._profile_lock.acquire = lambda *a, **kw: False
        try:
            n_busy = login._keepalive_once(force=True)
        finally:
            login._profile_lock.acquire = orig_acq
        check("锁忙时保留原已知在线数", n_busy, 6)
        check("锁忙时 main 仍保持 logged_in", login.accounts_snapshot()["accounts"]["main"]["state"], "logged_in")

        print("\n[4] API 返回结构校验（/api/login/accounts 与 /api/accounts）")
        client = TestClient(webapp.app)
        r1 = client.get("/api/login/accounts").json()
        check("/api/login/accounts 返回全量 7 个账号", len(r1["accounts"]), 7)
        check_true("/api/login/accounts 包含 keepalive 汇总", isinstance(r1.get("keepalive"), dict))
        r2 = client.get("/api/accounts").json()
        check("/api/accounts 返回全量 7 个账号", len(r2["accounts"]), 7)
        check_true("/api/accounts 包含 keepalive 汇总", isinstance(r2.get("keepalive"), dict))
        by_k = {a["key"]: a for a in r2["accounts"]}
        check("acct1 source=keepalive", by_k["acct1"]["source"], "keepalive")
        check_true("acct4 保活周期为 7200s", by_k["acct4"]["keepaliveIntervalSec"] >= 7200)

        print("\n[5] 真实 Chromium 验收 /（控制台卡片）与 /login（表格），零 pageerror")
        port = pick_free_port()
        cfg = uvicorn.Config(webapp.app, host="127.0.0.1", port=port, log_level="error")
        server = uvicorn.Server(cfg)
        t = threading.Thread(target=server.run, daemon=True)
        t.start()
        for _ in range(50):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True)
            c = b.new_context(viewport={"width": 1440, "height": 900})
            p = c.new_page()
            errs: list[str] = []
            p.on("pageerror", lambda e: errs.append(str(e)))

            # 控制台页
            p.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle", timeout=30000)
            p.wait_for_function("() => document.querySelectorAll('#loginChips .lg-chip').length === 7", timeout=10000)
            val_txt = p.inner_text("#loginVal").strip()
            chips_txt = p.inner_text("#loginChips")
            chip_cnt = p.locator("#loginChips .lg-chip").count()
            bad_cnt = p.locator("#loginChips .lg-chip.bad").count()
            strip_box = p.locator("#loginStrip").bounding_box()
            check_true("控制台全量汇总显示掉线提醒", "1 个掉线" in val_txt and "6/7" in val_txt, val_txt)
            check("控制台直接展开全部 7 个账号（含 POP 与联盟）", chip_cnt, 7)
            check_true("沛沛佳pop 与 ZJD京东联盟均直接可见", "沛沛佳pop" in chips_txt and "ZJD京东联盟" in chips_txt)
            check("掉线账号胶囊标红", bad_cnt, 1)
            check_true("通栏登录状态条高度紧凑 (< 130px)", bool(strip_box and strip_box["height"] < 130),
                       f"height={strip_box['height'] if strip_box else None}")

            # 截图留作视觉复核（写到临时目录，随后自动清理或可选查看）
            if os.environ.get("KEEP_TEST_SHOTS"):
                shot_dir = Path(os.environ["KEEP_TEST_SHOTS"])
                shot_dir.mkdir(parents=True, exist_ok=True)
                p.screenshot(path=str(shot_dir / "dashboard.png"), full_page=False)

            # /login 页
            p.goto(f"http://127.0.0.1:{port}/login", wait_until="networkidle", timeout=30000)
            p.wait_for_function("() => document.getElementById('statLogged').textContent === '6'", timeout=10000)
            keep_pill = p.inner_text("#loginKeepPill").strip()
            tbl_txt = p.inner_text("#accBody")
            check_true("/login 顶部保活胶囊显示自动保活", "自动保活" in keep_pill, keep_pill)
            check_true("/login 表格显示自动保活时间与已掉线", "自动保活" in tbl_txt and "已掉线" in tbl_txt)
            if os.environ.get("KEEP_TEST_SHOTS"):
                p.locator(".card").nth(1).scroll_into_view_if_needed()
                p.wait_for_timeout(100)
                p.screenshot(path=str(Path(os.environ["KEEP_TEST_SHOTS"]) / "login_table.png"), full_page=False)

            check("前端零 pageerror", len(errs), 0)
            if errs:
                print("      pageerrors:", errs)
            c.close()
            b.close()

        server.should_exit = True
        t.join(timeout=5)
    finally:
        browser.launch_persistent = orig_launch
        browser.has_login = orig_has
        browser.session_ok = orig_jzt
        browser.pop_session_ok = orig_pop
        browser.union_session_ok = orig_union
        browser.jd_cookie_pin = orig_pin

    print("")
    print("ALL PASS" if not FAILS else f"FAILURES({len(FAILS)}): {FAILS}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    code = main()
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
