# -*- coding: utf-8 -*-
"""账号类型（京准通 / POP / 普通京东联盟）与控制台报表展示过滤测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMPROOT = ROOT / "tmp"
_TMPROOT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="jdroi_acccfg_", dir=str(_TMPROOT)))

os.environ["JD_DATA_DIR"] = str(TMP / "data")
os.environ.setdefault("JD_COSTS_URL", "")
os.environ["JD_AUTH_DIR"] = str(TMP / "auth")
os.environ["JD_CONFIG_DIR"] = str(TMP / "config")
os.environ["JD_EXCEL_PATH"] = str(TMP / "config" / "missing.xlsx")
os.environ["JD_HEADLESS"] = "1"
os.environ["JD_LOGIN_TIMEOUT"] = "60"
os.environ["JD_ENABLE_SCHEDULER"] = "0"
os.environ["JD_RUN_ON_START"] = "0"

# 先写一份初始 accounts.json（覆盖默认、隐藏、POP、普通京东联盟四种场景）
(TMP / "config").mkdir(parents=True, exist_ok=True)
(TMP / "config" / "accounts.json").write_text(json.dumps([
    {"key": "main", "label": "梓云茶", "account_id": 1001, "main": True},
    {"key": "veg", "label": "蛇吞象蔬菜", "account_id": 1002, "show_in_reports": False},
    {"key": "pop1", "label": "沛沛佳pop", "account_id": 1003, "orders_only": True},
    {"key": "uni1", "label": "ZJD京东联盟", "account_id": 0, "login_type": "union"},
], ensure_ascii=False), encoding="utf-8")

sys.path.insert(0, str(ROOT))
from jd_roi import browser, settings, webapp  # noqa: E402

FAILS = []


def check(name, got, want):
    ok = got == want
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: got={got!r} want={want!r}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    print("[1] 初始配置解析与过滤")
    check("ad_accounts 仅含展示中的广告账号",
          [a["key"] for a in settings.ad_accounts()], ["main"])
    check("order_accounts 仅含 POP 订单店",
          [a["key"] for a in settings.order_accounts()], ["pop1"])
    check("union_accounts 仅含普通京东/联盟账号",
          [a["key"] for a in settings.union_accounts()], ["uni1"])
    check("veg login_type 默认为 jzt",
          settings.account_login_type("veg"), "jzt")
    check("pop1 login_type 自动推断为 pop",
          settings.account_login_type("pop1"), "pop")
    check("uni1 login_type 为 union",
          settings.account_login_type("uni1"), "union")

    print("\n[2] 动态切换控制台展示开关与账号类型")
    settings.update_account("veg", show_in_reports=True)
    check("打开 veg 开关后进入 ad_accounts",
          [a["key"] for a in settings.ad_accounts()], ["main", "veg"])
    settings.update_account("veg", show_in_reports=False)
    check("关闭 veg 开关后再次隐藏",
          [a["key"] for a in settings.ad_accounts()], ["main"])
    settings.update_account("uni1", show_in_reports=True)
    check("union 账号不可进入 ad_accounts",
          [a["key"] for a in settings.ad_accounts()], ["main"])

    acc_new = settings.add_account("测试联盟2", login_type="union")
    check("新增 union 账号默认不进报表", acc_new["show_in_reports"], False)
    check("新增 union 账号 login_type=union", acc_new["login_type"], "union")

    print("\n[3] 持久化落盘后重新 load_accounts 一致")
    reloaded = settings.load_accounts()
    check("重新加载后 ad_accounts 一致",
          [a["key"] for a in settings.ad_accounts(reloaded)], ["main"])
    check("重新加载后 union_accounts 一致",
          [a["key"] for a in settings.union_accounts(reloaded)], ["uni1", acc_new["key"]])

    print("\n[4] 普通京东 / 京东联盟扫码登录流程（打桩 passport.jd.com → union.jd.com）")
    state = {"scanned": False}
    qr_svg = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='172' height='172'"
              "%3E%3Crect width='172' height='172' fill='%23fff'/%3E"
              "%3Crect x='20' y='20' width='40' height='40' fill='%23000'/%3E%3C/svg%3E")
    passport_html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>京东-欢迎登录</title></head><body>"
        "<div class='qrcode-img'><img id='passport-main-qrcode-img' src='" + qr_svg
        + "' width='172' height='172'></div>"
        "<script>setInterval(async()=>{const r=await fetch('https://passport.jd.com/check_scan');"
        "const j=await r.json();if(j.ok)location.href='https://union.jd.com/overview';},400);</script>"
        "</body></html>"
    )
    union_ok_html = "<!DOCTYPE html><html><head><title>京东联盟</title></head><body><h1>联盟概览</h1></body></html>"

    def fake_launch(headless=None, account=None):
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(TMP / "prof_union"), headless=True,
            viewport={"width": 1200, "height": 800})

        def _route(route):
            u = route.request.url
            if "passport.jd.com/check_scan" in u:
                if state["scanned"]:
                    ctx.add_cookies([
                        {"name": "thor", "value": "tok123", "domain": ".jd.com", "path": "/"},
                        {"name": "unick", "value": "ZJD_User", "domain": ".jd.com", "path": "/"},
                    ])
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": state["scanned"]}))
                return
            if "passport.jd.com" in u:
                route.fulfill(status=200, content_type="text/html; charset=utf-8",
                              body=passport_html)
                return
            if "union.jd.com/overview" in u:
                if state["scanned"]:
                    route.fulfill(status=200, content_type="text/html; charset=utf-8",
                                  body=union_ok_html)
                else:
                    route.fulfill(status=302, headers={
                        "location": "https://union.jd.com/index?returnUrl=https%3A%2F%2Funion.jd.com%2Foverview"})
                return
            route.fulfill(status=200, content_type="text/html; charset=utf-8",
                          body="<html><body><iframe src='https://passport.jd.com/common/loginPage'></iframe></body></html>")

        ctx.route("**/*", _route)
        return pw, ctx

    orig = browser.launch_persistent
    browser.launch_persistent = fake_launch
    try:
        login = webapp.LoginSession()
        check("start(uni1) 返回 True", login.start("uni1"), True)
        snap = {}
        for _ in range(40):
            time.sleep(0.5)
            snap = login.snapshot()
            if snap["hasQr"]:
                break
        check("进入 waiting 且识别为 union 通道", (snap["state"], snap["loginType"]), ("waiting", "union"))
        check("拿到非空 PNG 二维码", bool(login.qr_png) and login.qr_png[:4] == b"\x89PNG", True)

        time.sleep(2)
        check("未扫码前保持 waiting", login.snapshot()["state"], "waiting")

        state["scanned"] = True
        for _ in range(40):
            time.sleep(0.5)
            snap = login.snapshot()
            if snap["state"] == "logged_in":
                break
        check("扫码跳转 union.jd.com/overview 后变为 logged_in", snap["state"], "logged_in")
        check("账号态快照同步更新为 logged_in",
              login.accounts_snapshot()["accounts"]["uni1"]["state"], "logged_in")
    finally:
        browser.launch_persistent = orig

    print("\n" + ("ALL PASS" if not FAILS else f"FAILURES({len(FAILS)}): {FAILS}"))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    code = main()
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
