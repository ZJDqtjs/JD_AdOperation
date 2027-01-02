# -*- coding: utf-8 -*-
"""跑全部测试，并做一次 Dockerfile 一致性检查。

    python tests/run_all.py
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

SUITES = [
    ("移动端 POP 订单查询与隐私", "tests/test_mobile_pop_orders.py"),
    ("区间聚合（按天入库 → 任意区间加总）", "tests/test_range_agg.py"),
    ("按 SKU 真实成本（收入口径/单位换算/回落/加权保本线）", "tests/test_sku_costs.py"),
    ("利润页花费归属（按京准通投放账号，不按商智成交搬运）", "tests/test_profit_attribution.py"),
    ("利润页断点续抓（复用本地前缀、只补抓尾段、按天本地优先）", "tests/test_profit_resume.py"),
    ("利润缓存账号校验（新登录的店不命中旧表）", "tests/test_profit_cache_accounts.py"),
    ("ERP 成本表按区间隔离 + 拼接按本次区间重算毛利", "tests/test_cost_range.py"),
    ("京准通花费按 SKU 归集（四路口径 + 未归因 + 计划级对账）", "tests/test_spend_allocate.py"),
    ("商智按 SKU 跨账号归集（成交跟着 SKU 走，不相加）", "tests/test_merge_sz.py"),
    ("「全部账号」总览合并（花费相加、成交/毛利只取一份）", "tests/test_profit_all.py"),
    ("利润双视图（全部商品/仅投放 SKU：拼接、总览、重算、导出）", "tests/test_profit_scope.py"),
    ("商智维度缓存（按账号并集，防半个类目树整类漏抓）", "tests/test_sz_dims.py"),
    ("花费一览「全部账号」合并（花费相加、CPS 比率不瞎合并）", "tests/test_paycomm_all.py"),
    ("缓存管理（清单/删除/「全部账号」部分命中先出表）", "tests/test_cache_manage.py"),
    ("行业大盘（缓存/本店 vs 行业/地域词缺口/AI 摘要/页签）", "tests/test_industry.py"),
    ("按天索引缓存（跨进程可见性）", "tests/test_day_cache.py"),
    ("团长活动商品效果（看板未结算全 0 → 回退本地订单明细）", "tests/test_activity_sku_fallback.py"),
    ("抓取锁（成功/异常都释放、可取消、stale 可解锁）", "tests/test_scrape_lock.py"),
    ("按账号 Profile 锁（多账号并发/同账号串行/并发上限/stale 回收）", "tests/test_profile_lock.py"),
    ("任务中心（登记/失败/取消/重跑/落盘）", "tests/test_tasks.py"),
    ("端到端管线（冷启动/抓取编排/聚合/报表/HTTP）", "tests/test_pipeline_e2e.py"),
    ("真实浏览器 + 打桩京东接口（分页/限流/isDaily/商智capture/操作日志）", "tests/test_scrape_live_http.py"),
    ("停机补数（缺口 ∪ 回刷窗口 + 上限）", "tests/test_catchup.py"),
    ("调度（0:05 触发 + 回刷窗口）", "tests/test_scheduler.py"),
    ("容器契约（Dockerfile ENV + 目录约定 + 该布局下跑 Web）", "tests/test_container_layout.py"),
    ("扫码登录流程（真实浏览器 + 打桩登录页）", "tests/test_login_flow.py"),
    ("账号密码交互登录（Xvfb 真有头 + CDP 画面/拖拽 + HTTP/WS 双通道）", "tests/test_login_password_live.py"),
    ("保活在线状态同步、持久化恢复与卡片紧凑展示", "tests/test_keepalive_status.py"),
]

FAILS = []


def docker_checks() -> None:
    print("=" * 78)
    print("Docker 制品一致性检查")
    print("=" * 78)
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    # 1) COPY 源必须存在
    for m in re.finditer(r"^COPY\s+(\S+)\s+(\S+)\s*$", dockerfile, re.M):
        src = m.group(1)
        exists = (ROOT / src).exists()
        ok = exists or src.endswith("entrypoint.sh") is False and src == "requirements.txt"
        status = "PASS" if (ROOT / src).exists() else "FAIL"
        print(f"  [{status}] COPY 源存在: {src}")
        if not (ROOT / src).exists():
            FAILS.append("COPY " + src)

    # 2) requirements 里的包都能 import
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8").strip().splitlines()
    import importlib.util
    for line in req:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        pkg = re.split(r"[=<\[\]]", line)[0].strip()
        mod = {"uvicorn": "uvicorn"}.get(pkg, pkg.replace("-", "_"))
        found = importlib.util.find_spec(mod) is not None
        print(f"  [{'PASS' if found else 'FAIL'}] requirements 可导入: {line}")
        if not found:
            FAILS.append("req " + pkg)

    # 3) EXPOSE 端口与 compose 一致
    expose = re.search(r"^EXPOSE\s+(\d+)", dockerfile, re.M)
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    port_ok = expose is not None and expose.group(1) in compose
    print(f"  [{'PASS' if port_ok else 'FAIL'}] EXPOSE 与 compose 端口一致 ({expose.group(1) if expose else '?'})")
    if not port_ok:
        FAILS.append("EXPOSE")

    # 4) entrypoint 引用的 app 可导入
    ep = (ROOT / "docker/entrypoint.sh").read_text(encoding="utf-8")
    has_app = "jd_roi.webapp:app" in ep
    print(f"  [{'PASS' if has_app else 'FAIL'}] entrypoint 指向 jd_roi.webapp:app")
    if not has_app:
        FAILS.append("entrypoint app")

    # 5) 挂载目录的默认值要和 settings 用的环境变量对上
    for var in ("JD_DATA_DIR", "JD_AUTH_DIR", "JD_CONFIG_DIR"):
        ok = var in dockerfile and var in (ROOT / ".env.example").read_text(encoding="utf-8") or var in dockerfile
        print(f"  [{'PASS' if var in dockerfile else 'FAIL'}] Dockerfile 声明了 {var}")
        if var not in dockerfile:
            FAILS.append(var)

    # 6) 所有 JD_* 变量都必须真的被 settings 读取（拼错=静默失效）
    settings_src = (ROOT / "jd_roi" / "settings.py").read_text(encoding="utf-8")
    declared = set()
    for path in ("Dockerfile", "docker-compose.yml", ".env.example"):
        declared |= set(re.findall(r"\bJD_[A-Z_]+\b", (ROOT / path).read_text(encoding="utf-8")))
    declared |= set(re.findall(r"\bTZ\b", (ROOT / "Dockerfile").read_text(encoding="utf-8")))
    ignored = {"JD_WEB_PORT"}   # 由 uvicorn 命令行用，settings 也读，下面会命中
    unread = sorted(v for v in declared if v not in ignored and ('"' + v + '"') not in settings_src)
    print(f"  [{'PASS' if not unread else 'FAIL'}] Dockerfile/compose/.env 里的 JD_* 都被 settings 读取"
          + (f"（未读取: {unread}）" if unread else ""))
    if unread:
        FAILS.append("unread env: " + ",".join(unread))

    # 7) echarts 资源会随 jd_roi 一起进镜像
    asset = ROOT / "jd_roi" / "assets" / "echarts.min.js"
    print(f"  [{'PASS' if asset.exists() else 'FAIL'}] echarts 资源存在（随 COPY jd_roi 进镜像）")
    if not asset.exists():
        FAILS.append("echarts asset")
    print("")


def main() -> int:
    docker_checks()
    results = []
    for title, path in SUITES:
        print("=" * 78)
        print("跑测试：" + title)
        print("=" * 78)
        p = subprocess.run([PY, str(ROOT / path)], cwd=str(ROOT))
        results.append((title, p.returncode))
        print("")

    print("=" * 78)
    print("汇总")
    print("=" * 78)
    for title, code in results:
        print(("  [PASS] " if code == 0 else "  [FAIL] ") + title)
    for f in FAILS:
        print("  [FAIL] docker check: " + f)
    bad = [t for t, c in results if c != 0] + FAILS
    print("")
    print("ALL GREEN" if not bad else f"{len(bad)} 项失败")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
