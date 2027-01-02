# 京东广告运营分析服务（JD Ad ROI Service）

把「京准通 + 商智 + ERP 成本」的抓取、按天入库、区间聚合、利润/花费核算与可视化报表封装成一个可 Docker 部署的常驻服务：

- **多账号**：每个店铺独立扫码登录、独立持久化 Profile，广告按 SKU 跨账号合并，成交按 SKU 去重取数。
- **定时抓取 + 自动补洞**：默认每天 01:00（带 ±30 分钟抖动）抓取；停机期间缺的天自动补齐，上限 `JD_MAX_BACKFILL_DAYS`。
- **回刷修正**：京准通是点击后 15 天归因、商智成交 T+1 未定稿，因此每晚回刷最近 15 天（`JD_REFRESH_DAYS`）。
- **本地缓存优先**：同账号同区间直接读本地文件，不重复打接口；只有显式点「重新抓取」才重抓。批量请求带 0.8–1.6 秒随机间隔，避免风控。
- **Web 控制台**：任意区间报表、环比、操作日志复盘、CPS/京准通花费、月度利润、毛保、团长活动、POP 订单、AI 解读等。
- **单 worker**：FastAPI + Playwright + APScheduler，浏览器会话与抓取任务共用一把锁，必须 `--workers 1`。

技术栈：Python 3.12 / FastAPI / Playwright（持久化 Profile）/ APScheduler / httpx / openpyxl。报表为自包含 HTML，内联 ECharts，离线可看。

---

## 1. 快速开始

```bash
git clone git@github.com:ZJDqtjs/JD_AdOperation.git jd-ad
cd jd-ad
cp .env.example .env          # 按需修改，端口 / 调度 / Token 等
docker compose up -d --build
```

打开 `http://localhost:8000`（`JD_WEB_PORT` 可改；当前生产机映射为 `8011:8000`）。

首次启动需要扫码登录：

1. 打开 `/login`，选择账号，点「开始登录」；
2. 用手机京东 App 扫描页面上的二维码；
3. 状态变成「已登录」即成功；**每个账号要分别登录**；
4. 回到控制台，点「补近 3 天」或选日期「立即抓取」。

登录态保存在 `docker-auth/<账号key>/`（浏览器持久化 Profile）。`sdtoken` 约 30 分钟过期，服务常驻时靠 `JD_KEEPALIVE=1` 定时续期；`jd_state.json` 只是备份，单独拷它无效。

---

## 2. 数据流与目录

```text
京准通 / 商智 / ERP
        │  Playwright 抓取（限速、失败降级、断点续跑）
        ▼
docker-data/daily/<账号>/<YYYY-MM-DD>/<source>.json.gz
        │  dailystore 区间聚合（纯本地，秒级）
        ▼
analyze2 / profit / report2 / fill_excel
        │
        ▼
Web 页面（FastAPI） + 自包含 HTML 报表 + Excel 回填
```

| 路径 | 说明 |
|---|---|
| `jd_roi/` | 全部业务代码：抓取、入库、分析、报表、Web API |
| `jd_roi/webapp.py` | FastAPI 路由、页面、后台任务、登录会话 |
| `jd_roi/report_ui/` | 全站导航与报表前端公共样式/脚本 |
| `jd_roi/assets/echarts.min.js` | 内联到报表，离线可看（第三方 Apache-2.0，见 `NOTICE`） |
| `docker-data/` → `/data` | 按天原始数据、CPS/花费/利润等缓存、运行状态 |
| `docker-auth/` → `/auth` | 浏览器 Profile / 登录态（**不要提交**） |
| `docker-config/` → `/config` | `accounts.json`、`costs.json`、成本表 Excel |
| `config/*.example.*` | 账号与成本配置模板，复制成上面 `/config` 里的真实文件 |
| `scripts/` | 运维/调试辅助脚本（同步登录态、导出、探测等） |
| `tests/` | 测试套件，`run_all.py` 是入口 |
| `docs/` | 数据来源与口径、趋势接口等说明 |

按天入库的常见 `source`：

| source | 含义 |
|---|---|
| `jzt_campaign` | 京准通概览-计划（账户总额、全站智能推广） |
| `jst_campaign` / `jst_sku` | 智能投放-计划 / 商品（含 `skuId`） |
| `jst_searchword` / `kw` | 智能投放搜索词 / 快车关键词 |
| `sz_product` / `sz_flow` | 商智商品明细 / 流量概况 |
| `kw_ad` | 快车创意报表（关键词花费按 SKU 归因） |
| `oplog` | 京准通操作日志（调整复盘） |

> **换机器 / 重新部署时，`docker-data/` 必须手工搬**：compose 只是把它当挂载目录，全新部署会得到空目录。
> 迁移 `docker-data/daily/` 即可，`state.json` 不用搬；日期重叠时**只补缺失日期、别整段覆盖**（新抓的数据归因更完整）。

---

## 3. 配置

全部走环境变量，完整清单见 `.env.example` 与 `docker-compose.yml`。常用项：

| 变量 | 默认 | 说明 |
|---|---|---|
| `TZ` | `Asia/Shanghai` | 决定「0 点」是哪个时区 |
| `JD_WEB_HOST` / `JD_WEB_PORT` | `0.0.0.0` / `8000` | 容器内监听地址与宿主机映射端口 |
| `JD_SCHEDULE_HOUR` / `JD_SCHEDULE_MINUTE` | `1` / `0` | 每日抓取时间；01:00 是为了等前一天商智结算 |
| `JD_SCHEDULE_JITTER` | `30` | 基准时间 ±N 分钟随机浮动，避免固定节奏被风控 |
| `JD_REFRESH_DAYS` | `15` | 每晚回刷最近多少天（对齐 15 天归因窗口） |
| `JD_MAX_BACKFILL_DAYS` | `120` | 停机后最多补多少天 |
| `JD_RUN_ON_START` / `JD_ENABLE_SCHEDULER` | `1` / `1` | 启动补跑 / 定时任务开关 |
| `JD_KEEPALIVE` / `JD_KEEPALIVE_INTERVAL` | `1` / `1200` | 登录态保活开关与续期间隔（秒，须 < 30 分钟） |
| `JD_SCOPE` | 空 | 只处理指定账号（逗号分隔 `key`） |
| `JD_HEADLESS` | `1` | 容器内必须无头 |
| `JD_SW_MAX_ROWS` | `2000` | 搜索词按花费降序截断行数，避免限流 |
| `JD_COSTS_URL` / `JD_COSTS_TOKEN` | 空 | 供货方 ERP 成本接口；**Token 只写 `.env`** |
| `JD_COSTS_TTL_RANGE` / `JD_COSTS_TTL_FULL` / `JD_COSTS_REFRESH_TIMEOUT` | `600` / `3600` / `90` | 区间/全量成本缓存秒数（对齐上游快照）、refresh=1 超时 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | 空 | OpenAI 兼容端点，用于 AI 解读；Key 只写 `.env` |
| `JD_AI_ENABLED` / `JD_AI_RANGE_DAYS` | `1` / `7` | 夜间自动生成最近 N 天 AI 解读 |
| `JD_INDUSTRY` / `JD_INDUSTRY_AUTO_FETCH` | `1` / `1` | 行业大盘页签与缺缓存自动补抓 |
| `JD_HOURLY` / `JD_HOURLY_PLANS` | `1` / `20` | 夜间抓分时趋势（只抓昨天、前 N 个计划） |
| `JD_POP_ORDER` / `JD_CPS_DAYS` | `1` / `1` | POP 店订单 / CPS 订单明细按天缓存 |
| `JD_URL_PREFIX` | 空 | 反代到子路径（如 `/jdfenxi`）时补齐页面链接与跳转 |

### 账号

优先级：`JD_ACCOUNTS` 环境变量 > `/config/accounts.json` > 内置默认。格式见 `config/accounts.example.json`：

```json
[
  {"key": "main", "label": "主账号", "account_id": 10000000001, "main": true},
  {"key": "b", "label": "账号B", "account_id": 10000000002}
]
```

- 数组顺序决定页面账号下拉与登录页顺序；`↑/↓` 会写回文件。
- 主账号用 `main: true` 显式标记，不等于第一位。
- **换店要新开 `key`**，不要改老 key 的 `account_id`，否则花费会命中旧店铺缓存。

### 成本与保本 ROI

成本口径按优先级自动降级：① 供货方 ERP 接口（每 SKU 结算价/货款/运费/包材/人工）→ ② `/config/costs.json` → ③ `config/roi-template.xlsx`「计算公式」sheet → ④ 内置示例（客单价 100 / 成本 70 / 运费 5 → 毛利率 25% → 保本 ROI 4.00）。未命中前两层的 SKU 在报表里标 `*`。

字段口径：

| 术语 | 含义 | 代码字段 |
|---|---|---|
| 前台件单价 | 消费者实付 ÷ 件 = 商智成交额 ÷ 成交件数 | `frontPrice` |
| 到手结算价 | 京东结算给我们的每件金额（已扣点） | `supply` |
| 到手率 | 到手结算价 ÷ 前台件单价 | `settleRate` |
| 单件贡献 | 到手结算价 − 货款 − 运费 − 包材 − 人工 | `grossPerOrder` |

```text
单件贡献 = 到手结算价 − 货款 − 运费 − 包材 − 人工
毛利率   = 单件贡献 ÷ 前台件单价
保本 ROI = 1 ÷ 毛利率 ＝ 前台件单价 ÷ 单件贡献
放量 ROI = 保本 ROI × 1.25
```

**分母必须是前台件单价**：京准通报的 ROI 分子是前台成交额，拿「到手结算口径」的线去比会把线放低 15%–30%，把亏损品误判为达标。报表同时显示两个口径，判定只用「占前台」。详见 `SKU成本接口对接说明.md`。

---

## 4. Web 页面

| 页面 | 说明 |
|---|---|
| `/` | 控制台：区间选择、数据覆盖日历、手动抓取/补数、任务与登录状态 |
| `/report` | 任意区间聚合报表：总结 / 商品 ROI / 调整复盘 / 计划明细 / 搜索词诊断 / 行动清单 / 行业大盘 |
| `/vs` | 两区间对比（「史上最强 vs 现代最强」） |
| `/gmv-spend` | 成交额与花费：入仓品常温/冷冻两区间费比与净利 |
| `/ai` | AI 分析台：每日解读 + 追问对话 |
| `/paycomm` | CPS 付款佣金花费（按 SKU） |
| `/paycomm/spend` | 京准通花费：智能投放 + 全站推广（按 SKU） |
| `/cashflow` | 广告费流水：余额、充值/消费、每日流水 |
| `/profit` | 月度利润：行集看京准通投放，花费跟投放账号，成交按 SKU 跨账号去重 |
| `/maobao` | 毛保诊断：商智 + ERP 预估 vs 返利单实际 |
| `/price` | SKU 前台价逐日走势与降价探寻 |
| `/activity` | 团长活动报名日历与出单效果 |
| `/pop` | POP 店订单统计与发货 Excel 导出 |
| `/cache` | 本地缓存查看与单条删除 |
| `/login` | 扫码/密码登录、账号顺序与主账号设置 |
| `/phone` | **移动端 PWA**（手机上加到桌面即可全屏打开）：概览 / 广告 / 利润 / 价格 / 活动 五个页签 |
| `/api/docs` | FastAPI 自动生成的 API 文档 |

区间报表以所选区间为最新一期，自动向前取两个**等长**区间做环比。看绝对效率用 7–14 天（受归因延迟影响小），看即时反应用 1–3 天。

### 4.1 移动端 PWA（`/phone`）

给手机用的**只读驾驶舱**，不是把桌面端塞进窄屏：

| 页签 | 内容 |
|---|---|
| 概览 | 花费 / 成交额 / ROI / 订单 + 环比、**保本线/放量线结论条**、逐日走势、待处理预警、利润·价格·活动速览 |
| 广告效果 | 12 项广告指标、逐日走势、账号对比、计划榜与商品榜；**每个 SKU 标自己的保本线**，低于保本 = 花钱买亏，高于放量线 = 可加投 |
| 月度利润 | **上月 / 上上月 / 本月 / 自定义区间**；净利 / 净利率 / 毛利 / 花费、SKU 净利榜；**「只看亏损」**一按就把亏得最狠的顶到最前 |
| SKU 前台价 | 涨跌家数、**短名称（与桌面端同一套分词）+ 名称/SKU 搜索**、供货价 / 优惠券 / 秒杀标签；点开抽屉看完整价格曲线 |
| 团长活动 | **今日实时**区间、总览（订单/GMV/费用/团长）、**SKU 效果列表**（出单量、团长、佣金、服务费、生效期）、点开看报名明细 |

实现要点：

- 静态资源在仓库根的 `mobile/`，容器里 bind mount 到 `/app/mobile`；接口在 `jd_roi/mobile_api.py`（`/api/mobile/*`）。
- 图表全部自绘 SVG，**不加载桌面端那 1MB 的 ECharts** —— 手机弱网下这是最省的一笔。
- 数字口径与桌面端报表一致：同一套 `dailystore` 按天聚合，两边对得上。
- **保本线复用桌面端 `analyze2.sku_cost_of`**（前台件单价 ÷ ERP 毛利 → 毛利率 → 保本 ROI = 1/毛利率，放量线 = 保本 × 1.25）。没有保本线的 ROI 只是个数字，有了它才知道该不该加投。
- `/api/mobile/*` **只读**，任何接口都不会触发抓取；只有「计算本期利润」按钮会显式调桌面端已有的 `/api/profit/run`（会跑浏览器抓数，界面上有说明）。
- **利润区间**：自然月口径（本月=1 号~最新数据日，上月/上上月到月末）。命中顺序 = 精确缓存 → 相邻段拼接 → 覆盖段 → 同起点短段，每次都回显**实际**数据区间；和所选不一致时区间条转黄提示。
- 活动页的「出单量」用数据看板 SKU 级 `orderCnt`（与桌面「商品效果」同源），成交额用支付口径 `fiOrderGmv`；团长是**列表**（一个 SKU 可能同时被多个团长报名），列表行显示当期生效团长（按天裁定，佣金+服务费最高者胜），抽屉里列全部报名。
- 反代到子路径时（`X-Forwarded-Prefix`）也能用：页面用相对路径，`/phone` → `/phone/` 的重定向会带上前缀。
- Service Worker 对外壳（html/css/js）走 network-first：改了代码刷新即可生效，不用等缓存过期。

---

## 5. 常用 API

```bash
BASE=http://localhost:8000
curl $BASE/healthz
curl $BASE/api/status
curl $BASE/api/coverage
curl "$BASE/api/analysis?start=2026-10-01&end=2026-10-03"
curl "$BASE/api/mobile/overview?account=all&days=7"
curl "$BASE/api/mobile/ads?account=main&start=2026-10-01&end=2026-10-03"
curl -X POST "$BASE/api/run?start=2026-10-01&end=2026-10-03&force=1"
curl -X POST "$BASE/api/login/check?account=main&force=1"
```

完整接口见 `/api/docs`。所有重抓都走后台任务，轮询 `/api/*/status`；页面刷新或服务重启不会丢任务状态。

---

## 6. 部署与更新

### 常规更新（代码已 bind mount）

当前生产容器 `jd-roi` 把 `jd_roi/` 直接挂到 `/app/jd_roi`，因此拉代码后**只需重启容器**：

```bash
git pull origin dev
docker restart jd-roi
```

⚠️ 线上容器的环境变量里有 `JD_COSTS_TOKEN`、`LLM_API_KEY` 等敏感值，而仓库根没有 `.env`。**不要对已有容器执行 `docker compose up` 重建**，否则这些变量会变空、登录与成本接口失效。需要改 compose 配置时先把真实值写进 `.env`（已在 `.gitignore`），或显式注入环境变量。

> 目标机 `/opt/jd-roi/.env` 是存在的（`docker compose` 从这里读），所以在那台机器上 `docker compose up -d` 重建是安全的；上面的警告针对的是在**仓库目录**里误跑 compose 的情况。
>
> 移动端的静态资源靠 bind mount 挂进容器（`./JD_AdOperation/mobile:/app/mobile:ro`，写在 `/opt/jd-roi/docker-compose.override.yml`）。**改了 `mobile/` 里的文件不需要重启**，浏览器直接刷新即可；只有改了 `jd_roi/` 里的 Python 才要 `docker restart jd-roi`。

### 镜像更新（新增依赖或基础环境变更）

本机拉不动 docker.io 时，用 `docker/Dockerfile.deploy` 在现有镜像上叠加构建：

```bash
docker tag jd-roi:latest jd-roi:pre-$(date +%Y%m%d)
docker build -f docker/Dockerfile.deploy \
  --build-arg BASE_IMAGE=jd-roi:pre-$(date +%Y%m%d) -t jd-roi:new .
docker tag jd-roi:new jd-roi:latest
docker restart jd-roi
```

回滚：把 `jd-roi:pre-<日期>` 重新打成 `latest` 再重启即可。容器已配置 `init: true` 回收 Chromium 孤儿进程。

### 本地开发

```bash
uv venv && uv pip install -r requirements.txt
python -m playwright install chromium
export JD_DATA_DIR=./data JD_AUTH_DIR=./auth JD_CONFIG_DIR=./config
python -m uvicorn jd_roi.webapp:app --host 0.0.0.0 --port 8000 --workers 1
```

或用独立的开发容器（端口 8012，源码热重载，数据与登录态用 `docker-dev/` 独立副本）：

```bash
docker compose -f docker-compose.dev.yml up -d
./scripts/dev_sync_auth.sh        # 需要时从线上同步冷冻 Profile
```

开发容器**必须关闭** `JD_ENABLE_SCHEDULER` / `JD_RUN_ON_START` / `JD_KEEPALIVE`（compose 里已关），否则会和线上同时登录同一账号、互相顶掉。

单次抓取（不启服务）：

```bash
python -m jd_roi.scrape_day --days 3
python -m jd_roi.scrape_day 2026-09-27 2026-10-03
python -m jd_roi.scrape_day --account=b --force 2026-10-03 2026-10-03
```

---

## 7. 验证

```bash
python tests/run_all.py
```

无需登录、无需联网：测试用打桩替换浏览器与 HTTP，覆盖按天入库、区间聚合、调度、登录流程、端到端管线与容器布局。前提是可 import `requirements.txt` 的依赖，且已安装 Playwright Chromium；部分套件需要在容器内运行（宿主机可能缺依赖）。验收关注两点：新增套件全绿，失败项与改动前的基线一一对应。

---

## 8. 排错

| 现象 | 原因 / 处理 |
|---|---|
| 报表显示「数据不完整」 | 区间内有日期没入库；到控制台按日期补抓 |
| 换机器后没有历史数据 | `docker-data/` 是挂载目录，新部署为空；搬 `docker-data/daily/`，重叠日期只补缺失 |
| 分析报「没有找到 X ~ Y 的数据」 | 区间内只有操作日志，没有广告/商智数据；需先抓取 |
| 「登录态已失效」 | JD 会话过期，打开 `/login` 重新扫码或使用账号密码登录 |
| 账号密码登录需要滑块/短信验证 | 直接在 `/login` 切到「账号密码登录（网页内过滑块）」，容器内会自动通过虚拟屏拉起真实 Chrome 并将实时画面投到网页中，直接用鼠标拖拽滑块或输入短信验证码即可（支持 nginx HTTP 反代） |
| 报表出现「口径降级」 | 缺 `jzt_campaign`，账户总额退化为智能投放口径（不含全站智能推广） |
| 商智某些天为空 | 商智只提供到昨天，且 T+1 约为最终值的 52%–55%，T+3 才定稿；最近 15 天每晚自动回刷 |
| 抓取报 -3010 限流 | 搜索词接口限流，脚本自动退避重试；可调小 `JD_SW_MAX_ROWS` |
| 页面按钮点了没反应 | 多半是内联 JS 报错；用无头浏览器监听 `pageerror` 并检查 `window.PF` / `window.PC` 是否定义 |
| 宿主机堆积 `<defunct>` 进程 | 容器需 `init: true` 注入 tini；compose 已配置，重建容器后生效 |

---

## 9. 文档与口径

- `docs/数据来源与口径梳理.md` —— 每个数字来自哪个平台/接口、为什么两个平台天然对不上。
- `docs/京准通趋势接口与分时分析.md` —— 趋势与分时接口。
- `SKU成本接口对接说明.md` —— 供货方 ERP 成本接口字段与降级规则。
- `jd-ad-roi-optimizer_SKILL.md` —— 优化器完整流程、词分层与定档规则。

---

## 10. 隐私与安全

仓库通过 `.gitignore` 排除以下内容，**请勿用 `-f` 强行提交**：

| 排除项 | 原因 |
|---|---|
| `auth/`、`browser_profile*/`、`docker-auth/` | 登录态 Cookie / localStorage，可被用于操作账号 |
| `docker-data/`、`data/` | 抓取数据含账号、店铺、商品与经营数据 |
| `*.har` | 抓包文件含完整请求头与 Cookie |
| `*.png` / `*.jpg` 等图片 | 页面截图会露出账号昵称与账户 ID |
| `ad_roi_report*.html` | 报告内联了完整经营数据 |
| `*.xlsx`（模板除外） | Excel 含客单价/成本/扣点等经营参数 |
| `jd_roi/local_config.py`、`.env*` | 真实账户 ID、Token 等私有配置 |
| `tmp/`、`*.log`、`__pycache__/`、IDE 目录 | 临时产物与本地环境 |

示例与文档一律使用占位符，不写入真实账号、店铺或金额。提交前自检待提交文件是否含账号名、手机号、店铺昵称与真实账户 ID。

---

## 11. 开源协议

本项目采用 [Apache License 2.0](./LICENSE)。仓库内联的 `jd_roi/assets/echarts.min.js` 来自 Apache ECharts，按其原始 Apache-2.0 许可使用并保留版权声明；其他第三方声明见 [NOTICE](./NOTICE)。

## 12. 免责声明

本工具仅用于**自有店铺**的广告投放数据分析。请遵守京东开放平台及各站点服务条款，合理控制抓取频率，避免对线上服务造成压力。
