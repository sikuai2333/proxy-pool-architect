# ProxyPool Architect

一个基于 **FastAPI + SQLite** 的代理池管理与调度系统：多来源采集、协议/连通性/匿名性三层验证、评分与冷却淘汰，并通过受保护的管理控制台完成抓取源、选择规则、API 密钥、清理策略与配置备份的全部运维操作。

> 本项目仅用于合法的、经授权的网络测试与代理质量管理。请勿用于绕过验证码、反爬对抗、凭据滥用、垃圾信息或攻击第三方系统。

---

## 目录

- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [首次登录与访问控制](#首次登录与访问控制)
- [管理控制台](#管理控制台)
- [后台可配置能力](#后台可配置能力)
- [架构概览](#架构概览)
- [API 速览](#api-速览)
- [监控指标与 Grafana](#监控指标与-grafana)
- [部署与安全清单](#部署与安全清单)
- [配置项](#配置项)
- [测试与质量检查](#测试与质量检查)
- [常见问题](#常见问题)

---

## 功能特性

**采集与调度**

- 多来源采集：静态代理、URL 列表（纯文本/JSON）、Clash/V2Ray 订阅、内置公开来源目录、本地 Tor / 适配器核心。
- 后台可新增/编辑/启停抓取源（`url_list` / `clash` / `static`），随调度器抓取，也可立即执行。
- APScheduler 定时抓取（默认 6 小时，可配置为 12 小时等）；每轮抓取完成后立即在后台连续分批验证新代理，直到 `raw` 积压清空，另有周期性复检；SQLite 单文件存储，无需 Redis 等外部服务。

**验证与质量**

- 协议、连通性（响应必须包含预期标记，防止假 200 页面）、匿名性（精确 IP 匹配）三层验证。
- 验证器底层优化：连接阶段独立快速失败（死代理不再占满整个超时窗口）、同一代理的连通性与匿名性探测共享总超时预算、整批结果单事务批量落库、动态并发信号量；实测同环境下批次吞吐提升 3 倍以上（500 条/批从约 35–43 秒降至约 11 秒）。
- 服务器性能调度：采样 CPU / 内存 / 每核负载，过载时自动降低验证并发并在批次间指数退避休眠降频（周期性验证也会让路），负载恢复后逐级调高并发，避免小内存服务器被验证任务拖死。
- `raw → checked / elite / dead` 生命周期与 `cooldown` 冷却池，连续失败自动淘汰。
- 可按国家 / ASN  GeoIP 富化（本地 CIDR CSV，可用 `scripts/build_geo_csv.py` 从 DB-IP Lite 生成；前缀哈希/区间索引实现，百万级 CIDR 查表不拖慢抓取）。
- 来源健康度统计：历史有效率、延迟、抓取失败次数，连续失败或长期零有效自动停用异常来源。
- 代理库自动清理：每来源保留上限、长期低分清理、过期未验证 raw 清理、`host:port` 端点去重。

**接口与分发**

- `GET /api/proxy` / `GET /api/proxy/list`：按协议、国家、匿名度、来源、评分、延迟、会话亲和筛选。
- 下游 API 密钥：多密钥、协议/国家限制、每分钟滑动窗口限流、每日配额、用量统计（仅存哈希，明文只显示一次）。
- 订阅导出：每个密钥附带可轮换订阅令牌，可按密钥配置导出条数（默认 30）、匿名等级（默认 `elite` + `anonymous`）与最大验证时长（默认 15 分钟），仅导出近期验证过的 `elite`/`anonymous` 代理为 Clash / V2Ray（v2rayN base64）/ 纯文本；Clash 配置内置 `AUTO`（`url-test`）自动测速切换组。订阅导出限制不影响程序 API 调用可用的完整代理池。
- 选择规则：allow/deny 按优先级首条命中生效，支持协议、国家、ASN、匿名度、来源、主机正则、评分、延迟、星期与 UTC 时间段；支持来源权重与规则测试器。
- 可选本地 HTTP CONNECT 代理网关（HTTP/SOCKS4/SOCKS5 上游、私有目标拦截、可选 Basic 鉴权）。

**安全与管理端**

- 强制管理员登录：未登录只返回独立、自包含的中性登录页；管理端位于 `/console/`，未登录不可见且不加载管理端 JS。
- 登录/首次初始化支持 **Cloudflare Turnstile** 服务端校验（`siteverify`，失败关闭）。首次部署可用启动日志中的一次性 setup token 创建管理员。
- 管理员密码以 PBKDF2-SHA256 存于 SQLite，修改凭据需验证当前密码；登录与 Basic 认证均有按客户端限流锁定。
- 前端使用 React 18 + TypeScript + Vite + React Router 6 + TanStack Query 5 + Zustand + Ant Design 5：真实 URL 路由、查询缓存自动刷新、统一表单/通知/确认交互、响应式侧栏、明暗主题、中英文切换。
- 配置 JSON/YAML 导出导入（merge / replace）；Prometheus 指标与 Grafana 面板；Docker 非 root / 只读根文件系统 / 可选 Caddy 自动 HTTPS。

---

## 快速开始

### 方式一：Docker Compose（推荐）

```bash
git clone <your-repo-url> && cd proxy-pool-architect
cp .env.example .env                # 按需修改，至少建议配置管理员账号或 Turnstile

docker compose up -d --build
docker compose logs -f proxy-pool   # 首次启动查看管理员初始化 token
```

默认只将 `8000` 端口绑定在宿主机 `127.0.0.1`（配合 Caddy 或本机反向代理）。需要局域网直连时在 `.env` 中设置：

```env
PROXY_POOL_BIND_ADDRESS=0.0.0.0
```

访问：

- 登录页：`http://<服务器IP>:8000/`
- 管理控制台（登录后）：`http://<服务器IP>:8000/console/`
- 代理接口：`http://<服务器IP>:8000/api/proxy`

数据持久化与备份：SQLite 存于命名卷 `proxy-pool-data`（容器内 `/app/data`），权限自动匹配容器 UID `10001`。

```bash
docker compose cp proxy-pool:/app/data/proxy_pool.db ./proxy_pool-$(date +%F).db
```

若更习惯宿主机目录挂载，将 `compose.yaml` 中数据卷改为 `./data:/app/data`，并先执行 `sudo chown -R 10001:10001 ./data`。

更新：

```bash
git pull && docker compose up -d --build
```

> 修改 `pyproject.toml` 依赖后需更新锁文件：
> `uv lock && uv export --frozen --no-dev --no-hashes --no-emit-project -o requirements.lock`

### 方式二：Docker + Caddy 自动 HTTPS（公网推荐）

```bash
DOMAIN=proxy.example.com docker compose -f compose.yaml -f compose.caddy.yaml up -d --build
```

`compose.caddy.yaml` 会用 Caddy 为 `DOMAIN` 自动申请/续期证书，并自动开启 `AUTH_SESSION_SECURE=true` 与 `ALLOWED_HOSTS=$DOMAIN`。域名需解析到本机并放行 80/443。

### 方式三：本地开发

```bash
# 后端依赖（Python 3.11+）
uv sync

# 构建管理端（首次或前端改动后）
cd dashboard && pnpm install && pnpm build && cd ..

# 启动（默认 false，按需开启调度器）
SCHEDULER_ENABLED=true uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

打开 `http://localhost:8000/` 按提示完成首次管理员初始化或登录。

前端热更新开发：先在后端 `http://localhost:8000/` 完成登录（设置 `localhost` 会话 Cookie），再启动 Vite，通过 `http://localhost:5173/console/` 访问（`/api` 已代理到 8000 端口）：

```bash
cd dashboard && pnpm dev
```

健康检查（最小公开响应）：

```bash
curl http://localhost:8000/api/health
# {"status":"ok"}
```

---

## 首次登录与访问控制

### 管理员账号来源（优先级从高到低）

1. **运行时凭据**：登录后在「设置 → 管理员凭据」保存，存于 SQLite `kv_store` 的 `runtime:auth`，密码为加盐 PBKDF2 哈希。
2. **环境变量**：`AUTH_ADMIN_USERNAME` / `AUTH_ADMIN_PASSWORD`，用于部署时直接初始化账号（不写库）。
3. **首次初始化令牌（setup token）**：未配置以上两者时，服务端每次启动生成一次性 token 并打印在日志中：

   ```text
   No administrator account is configured. Open the login page and enter this one-time setup token to create the first administrator: <token>
   ```

   打开 `/` 输入令牌、用户名与密码（≥8 位）即可创建首个管理员并自动登录；令牌仅可使用一次，已配置账号后初始化入口关闭。

### 登录流程

- `GET /` 与 `GET /login`：未登录时返回独立的 `dashboard/login.html`（中性标题「登录」、无产品方向文案、不加载管理端构建产物、带 CSP / no-store / noindex）。已登录则 302 到 `/console/`。
- `POST /api/auth/login`：按客户端限流检查 → Turnstile 校验（若启用）→ 账号密码校验 → 写入 HttpOnly 会话 Cookie（默认名 `admin_session`）。
- `POST /api/auth/setup`：仅未配置账号时可用，校验限流、setup token、Turnstile 与密码策略。
- `GET /api/auth/session`：返回登录状态、是否需要初始化、Turnstile 公钥。
- `POST /api/auth/logout`：删除服务端会话并清除 Cookie。
- 失败累计 5 次锁定 5 分钟（返回 `429` + `Retry-After`），覆盖 JSON 登录与 HTTP Basic。

### Cloudflare Turnstile（人机过滤）

在 Cloudflare 控制台创建 Turnstile 站点（添加部署域名），然后在 `.env` 配置：

```env
TURNSTILE_ENABLED=true
TURNSTILE_SITE_KEY=0x4AAAAAAA...
TURNSTILE_SECRET_KEY=0x4AAAAAAA...
# 可选：校验返回的 hostname，进一步防止跨站复用
TURNSTILE_EXPECTED_HOSTNAME=proxy.example.com
```

开启后登录与初始化页面会渲染 Turnstile 组件，服务端调用 `siteverify` 校验 `success`、`hostname`、`action`（`login` / `setup`）；缺少令牌、校验失败、HTTP 异常或超时均**失败关闭**（拒绝登录，不计入会话）。本地联调可使用 Cloudflare 官方测试密钥：

```env
TURNSTILE_ENABLED=true
TURNSTILE_SITE_KEY=1x00000000000000000000AA
TURNSTILE_SECRET_KEY=1x0000000000000000000000000000000AA
```

### 访问边界

| 路径 | 鉴权要求 |
| --- | --- |
| `/`、`/login` | 公开（中性登录页；已登录重定向 `/console/`） |
| `/api/health` | 公开，仅返回 `{"status":"ok"｜"error"}` |
| `/api/auth/session`、`/api/auth/login`、`/api/auth/setup`、`/api/auth/logout` | 公开 |
| `/console/`、`/console/assets/*` | 管理员会话（未登录重定向 `/`，资源返回 404） |
| `/api/subscription/{token}/clash｜v2ray｜text` | 订阅令牌（按密钥订阅设置导出近期高匿/匿名代理，默认 30 条） |
| `/api/proxy`、`/api/proxy/list` | 管理员会话 / Basic **或** API Key（`X-API-Key` 或 `Bearer`） |
| 其余 `/api/*`（统计、来源、规则、密钥、设置、清理、备份、日志、指标等） | 管理员会话或 HTTP Basic |
| `/docs`、`/redoc`、`/openapi.json` | 已关闭（404）；接口说明见控制台「API 文档」页 |

> API Key 只能访问 `/api/proxy` 与 `/api/proxy/list`；`/api/proxy/report`、删除与所有设置类接口仅管理员可用。脚本可用 HTTP Basic（账号密码 + 限流）或先调用 `/api/auth/login` 保存 Cookie。

---

## 管理控制台

管理端源码位于 `dashboard/`，构建产物由 FastAPI 托管在 `/console/`（资源路径 `/console/assets/*`）。

- **技术栈**：React 18、TypeScript、Vite 5、React Router 6（BrowserRouter，`basename=/console`）、TanStack Query 5、Zustand、Ant Design 5。
- **数据层**：`src/api/http.ts` 统一处理超时、错误解析与 401（自动清理缓存并回到登录页）；`src/api/endpoints.ts` 提供类型化接口；所有写操作通过 mutation 成功后自动失效对应查询，不再整页刷新。
- **会话守卫**：进入 `/console/*` 先校验 `/api/auth/session`，未登录由服务端直接重定向；退出登录清空 Query 缓存并回到 `/`。
- **交互**：Ant Design `Form` 校验、`Modal` 新建/编辑、`Popconfirm` 删除、全局 `message` 反馈、表格加载/空状态/错误重试、分页。
- **外观**：响应式折叠侧栏、明暗主题与中英文切换（持久化到 `localStorage`）。

| 页面 | 路由 | 主要能力 |
| --- | --- | --- |
| 概览 | `/console/overview` | 代理池统计、调度器/数据库状态、池分布、最近事件 |
| 代理 | `/console/proxies` | 条件筛选与分页、详情抽屉、URL 导入、删除 |
| 来源 | `/console/providers` | Providers 列表、抓取源管理、来源健康度 |
| 规则 | `/console/rules` | 规则 CRUD、规则测试器、来源权重 |
| API 密钥 | `/console/apikeys` | 创建/编辑/启停/删除、一次性明文与订阅地址、令牌轮换、用量 |
| 地理 | `/console/geo` | GeoIP 覆盖率、国家/ASN 分布与延迟 |
| 验证 | `/console/validation` | 手动触发验证、任务历史与统计 |
| 日志 | `/console/logs` | 运行事件，可自动刷新 |
| 设置 | `/console/settings` | 运行设置、管理员凭据、清理策略、配置备份 |
| API 文档 | `/console/doc` | 登录后可见的接口速查与示例 |

---

## 后台可配置能力

以下能力均在登录后的管理控制台提供，也可直接调用对应 API（需管理员凭据）。

### 抓取源（来源 → 抓取源管理）

- 类型：`url_list`（纯文本/JSON 列表）、`clash`（Clash/V2Ray 订阅）、`static`（显式代理 URL）。
- 持久化于 SQLite `fetch_sources`，每次调度抓取自动合并；支持立即抓取、启停、编辑、删除。
- `SAFE_BLOCK_PRIVATE_NETWORKS=true` 时拒绝本地/私网 URL 与静态代理；下载大小受限；不执行任何本机命令（`core_adapter` / `custom` 仍仅限配置文件）。

### 来源健康度（来源 → 来源健康度）

- 记录每个来源的抓取轮次、失败次数、连续失败、验证尝试与成功数，并结合代理库统计有效率、延迟与尝试成功率。
- 后台配置的来源自动停用条件：
  - 连续抓取失败/空结果达到 `SOURCE_MAX_CONSECUTIVE_FAILURES`（默认 5）；
  - 累计验证达到 `SOURCE_ZERO_VALID_MIN_ATTEMPTS`（默认 50）次仍无有效代理。
- 在界面重新启用来源会清空计数；自动停用原因显示在健康度表格中。

### 规则与来源权重（规则）

- 规则字段：`name`、`action`（allow/deny）、`priority`（-1000..1000）、`schemes`、`countries`、`asns`、`anonymity`、`sources`、`host_pattern`、`min_score`、`max_latency_ms`、`weekdays`（0=周一..6=周日）、`active_from` / `active_to`（UTC，`HH:MM`，开始大于结束时跨午夜）。
- 评估顺序：优先级高者先，创建时间/名称次之；命中第一条即生效；未命中默认允许。
- **来源权重**：每个来源 -50..50 的评分偏移，仅影响 `/api/proxy` 与网关选择排序，不修改存储评分。
- **规则测试器**：`POST /api/rules/test` 返回参与评估数、允许/拒绝数、各规则生效命中/条件匹配数、将选中的代理与样例。

### API 密钥与订阅（API 密钥）

- 调用方式：`X-API-Key: pp_...` 或 `Authorization: Bearer pp_...`。
- 限制：允许协议、允许国家、每分钟请求数、每日配额（0 表示不限）；超限返回 `429` + `Retry-After`，请求不允许的过滤条件返回 `403`。
- 用量：今日/累计请求数、最近使用时间、按天记录（保留 90 天）。
- 密钥与订阅令牌均只保存 SHA-256 哈希，明文仅创建时返回一次。
- 订阅地址（仅导出近期验证且匿名级别符合密钥订阅设置的代理，并受密钥限制与选择规则约束；默认最多 30 条、`elite`+`anonymous`、15 分钟内验证过）：

  ```text
  GET /api/subscription/<token>             # 默认 Clash
  GET /api/subscription/<token>/clash       # Clash YAML（内置 AUTO url-test 自动切换组，SOCKS4 自动跳过）
  GET /api/subscription/<token>/v2ray       # v2rayN base64 列表
  GET /api/subscription/<token>/text        # scheme://[user:pass@]host:port
  ```

  重置订阅令牌后旧令牌立即失效；禁用或删除密钥后订阅返回 404。
- 订阅导出与程序调用分离：`subscription_limit`（1..500，默认 30）、`subscription_anonymities`（`elite` / `anonymous`，默认两者都导出）、`subscription_max_age_seconds`（默认 900 秒，0 表示不限）只约束订阅下载；同一密钥调用 `/api/proxy`、`/api/proxy/list` 仍可使用完整的可选中代理池。

### 代理库清理（设置 → 代理库清理）

每次验证任务结束后自动运行，也可在界面或 `POST /api/settings/cleanup/run` 手动触发：

| 策略 | 说明 |
| --- | --- |
| 来源保留上限 | 每个来源最多保留 N 条（0 不限），保留顺序：`elite > checked > raw > cooldown > dead`，其次评分、延迟、最近检测时间 |
| 低分清理 | 非 raw 代理评分 ≤ 阈值且超过指定时间未复检则删除 |
| 过期 raw 清理 | 从未完成验证且超过指定时间的 raw 代理删除 |
| 端点去重 | 相同 `host:port` 只保留排名最高的一条（可在界面关闭） |

### 配置备份（设置 → 配置备份）

- `GET /api/config/export?format=json|yaml`：导出抓取源、选择规则、来源权重与清理策略；**不包含**管理员凭据、API 密钥或订阅令牌（来源 URL 可能自带凭据，请妥善保管备份）。
- `POST /api/config/import`：`{"content": "<JSON 或 YAML>", "mode": "merge" | "replace"}`。导入前完整校验，继续拒绝私网来源；`merge` 按名称更新/新增；`replace` 删除文档中不存在的抓取源与规则。

---

## 架构概览

```text
app/
  main.py                 FastAPI 工厂、lifespan、安全响应头、登录页与受保护 /console 路由
  api/
    auth.py               require_admin_auth / require_proxy_access（会话、Basic、API Key）
    routes_auth.py        session / login / setup / logout（Turnstile + 限流）
    routes_access.py      API 密钥管理 + 订阅导出
    routes_proxy.py       /api/proxy、/list、/options、/{id}、/report
    routes_runtime.py     sources、rules、rules/test、source-health、selection、cleanup、config
    routes_dashboard_api.py  providers、import-url、geo、validation、events、settings
    routes_stats.py / routes_health.py / routes_metrics.py
  core/
    config.py             Settings（pydantic-settings）
    scheduler.py          抓取 / 验证 / 来源健康度 / 清理
  models/                 Pydantic 模型
  providers/              静态、URL 列表、Clash 订阅、目录、Tor、适配器核心 + 命名去重
  validators/             协议、连通性、匿名性、原始 IP
  services/
    auth_service.py       PBKDF2、会话、登录限流
    turnstile_service.py  siteverify 校验（失败关闭）
    api_key_service.py    密钥哈希、限流/配额、用量
    subscription_service.py  Clash / V2Ray / 文本导出
    rule_service.py       规则评估、来源权重、规则测试
    source_service.py     抓取源 CRUD 与 Provider 构建
    source_health_service.py 来源健康度与自动停用
    cleanup_service.py    保留上限 / 低分 / 过期 raw / 去重
    config_service.py     配置导入导出
    proxy_service.py / fetch_service.py / validate_service.py / metrics_service.py ...
  storage/sqlite_store.py SQLite 访问（aiosqlite）
  gateway/proxy_gateway.py 本地 HTTP CONNECT 网关
  utils/                  URL 解析、代理文本解析、安全抓取（SSRF 校验）
dashboard/                管理端 React 源码（login.html 为独立中性登录页）
deploy/                   Caddyfile、Grafana 面板与 Prometheus 示例
tests/                    pytest 测试（服务级 + TestClient 集成）
docs/se/                  需求 / 规格 / 计划 / 任务记录
```

**数据表**：`proxies`、`kv_store`（会话、运行时凭据、选择权重、清理策略）、`fetch_sources`、`proxy_rules`、`api_keys`、`api_key_usage`、`source_health`。迁移采用 `PRAGMA user_version` 渐进升级。

**代理生命周期**：`raw` → 验证 → `elite`（匿名 `elite` 且评分 ≥ `MIN_ELITE_SCORE`）/ `checked` / `cooldown`（默认冷却 5 分钟后回到 `raw` 重试）/ `dead`（连续失败 ≥ `DEAD_FAIL_THRESHOLD`，默认 2 次即淘汰）。周期验证或抓取后的验证排空会自动释放到期冷却代理并继续验证，避免冷却池长期堆积。抓取只插入未见过的代理，不会重置已验证代理的评分与状态。

**调度任务**：抓取任务按 `FETCH_INTERVAL_SECONDS`（默认 6 小时）合并配置与后台抓取源；抓取结束后立即启动后台验证排空循环，连续分批验证 `raw` 与到期复检的代理，直到积压清空；周期验证任务按 `VALIDATE_INTERVAL_SECONDS` 兜底复检并执行来源健康度评估与代理库清理。`SCHEDULER_ENABLED=false` 时仅支持界面/接口手动触发。

**运行日志与分页**：事件日志与验证任务日志保存在内存环形缓冲区（默认上限 500 条事件 / 200 条任务，TTL 分别 24 小时 / 7 天），超出上限或过期自动清理，重启后清空，不写入磁盘数据库；`/api/events`、`/api/validation/jobs` 均支持 `limit` / `offset` 分页，控制台日志页与验证页使用服务端分页。服务进程输出到 systemd journal，由 journald 的容量与保留期策略自动轮转清理。

---

## API 速览

所有接口位于 `/api` 前缀下；除公开端点外均需管理员会话、HTTP Basic 或（仅代理接口）API Key。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/health` | 最小健康检查 `{"status":"ok"}`；数据库异常返回 503 `{"status":"error"}` |
| `GET /api/stats` | 代理池统计、平均延迟、成功率、调度器/数据库状态 |
| `GET /api/proxy` | 返回一个可用代理；参数 `scheme`、`anonymity`、`country`、`min_score`、`session_id`、`format=json\|text` |
| `GET /api/proxy/list` | 分页列表；参数 `pool`、`scheme`、`anonymity`、`country`、`source`、`q`、`min_score`、`limit`、`offset` |
| `GET /api/proxy/options` | 可筛选的国家与来源列表 |
| `GET /api/proxy/{id}` / `DELETE /api/proxy/{id}` | 详情（凭据脱敏）/ 删除 |
| `POST /api/proxy/report` | 上报代理成功/失败，调整评分与池 |
| `POST /api/providers/import-url` | 从 URL 导入代理（`url`、`file_type`） |
| `GET /api/providers` | 配置来源与最近抓取状态 |
| `GET/POST /api/sources`、`PATCH/DELETE /api/sources/{id}`、`POST /api/sources/{id}/run` | 抓取源管理与立即执行 |
| `GET /api/source-health` | 来源健康度与自动停用原因 |
| `GET/POST /api/rules`、`PATCH/DELETE /api/rules/{id}`、`POST /api/rules/test` | 选择规则与规则测试器 |
| `GET/PUT /api/settings/selection` | 来源权重 |
| `GET/POST /api/api-keys`、`PATCH/DELETE /api/api-keys/{id}`、`POST /api/api-keys/{id}/rotate-subscription`、`GET /api/api-keys/{id}/usage` | API 密钥与订阅令牌、用量 |
| `GET /api/subscription/{token}[/clash\|v2ray\|text]` | 订阅导出（令牌鉴权） |
| `GET/PATCH /api/settings` | 运行设置（抓取/验证间隔、并发、超时、评分、安全网络） |
| `GET/PUT /api/settings/security` | 查看/修改管理员凭据（PUT 需 `current_password`） |
| `GET/PUT /api/settings/cleanup`、`POST /api/settings/cleanup/run` | 清理策略与立即清理 |
| `GET /api/config/export?format=json\|yaml`、`POST /api/config/import` | 配置导出/导入 |
| `GET /api/geo/summary` | GeoIP 覆盖率与国家/ASN 分布 |
| `GET /api/validation/jobs`、`POST /api/validation/run` | 验证历史 / 手动验证 |
| `GET /api/events` | 运行事件日志 |
| `GET /api/metrics` | Prometheus 指标（需 Basic 鉴权） |

完整接口说明与示例见登录后的「API 文档」页面（`/console/doc`）。

---

## 监控指标与 Grafana

`GET /api/metrics` 暴露 Prometheus 文本指标，且**始终需要管理员 HTTP Basic 凭据**：

- 池规模与总体质量：`proxy_pool_proxies{pool}`、`proxy_pool_total_proxies`、`proxy_pool_average_latency_ms`、`proxy_pool_success_rate`。
- 来源维度：`proxy_pool_source_proxies`、`_valid_proxies`、`_elite_proxies`、`_valid_rate`、`_average_latency_ms`、`_attempt_success_rate`、`_fetch_runs`、`_fetch_failures`、`_consecutive_failures`、`_auto_disabled`。
- 最近验证任务：`proxy_pool_validation_last_checked|success|fail|timeout` 与 `_last_run_timestamp_seconds`。
- API 密钥：`proxy_pool_api_key_requests_total{id,name}`、`proxy_pool_api_key_today_requests`、`proxy_pool_subscription_requests_total`。

`deploy/grafana/` 提供：
- `prometheus.yml.example`：带 `basic_auth` 的抓取配置；
- `proxy-pool-dashboard.json`：可直接导入的 Grafana 面板；
- `README.md`：导入与数据源说明。

---

## 部署与安全清单

1. **管理员账号**：通过 `AUTH_ADMIN_USERNAME` / `AUTH_ADMIN_PASSWORD` 预置，或首次启动使用日志中的一次性 setup token 立即创建（日志按敏感信息保管）。
2. **HTTPS 与 Cookie**：经 HTTPS 反向代理时设置 `AUTH_SESSION_SECURE=true` 与 `ALLOWED_HOSTS`；Docker 可直接使用 `compose.caddy.yaml`。
3. **Turnstile**：公网部署建议开启 `TURNSTILE_ENABLED=true` 并配置真实站点密钥与 `TURNSTILE_EXPECTED_HOSTNAME`。
4. **端口暴露**：Compose 默认绑定 `127.0.0.1`，仅在确有需要时设置 `PROXY_POOL_BIND_ADDRESS=0.0.0.0` 并用防火墙限制来源。
5. **私网拦截**：保持 `SAFE_BLOCK_PRIVATE_NETWORKS=true`，避免 URL 导入、抓取源与配置导入探测内网服务。
6. **代理网关**：如需启用 `GATEWAY_ENABLED=true`，保持 `GATEWAY_HOST=127.0.0.1` 或配置 `GATEWAY_USERNAME` / `GATEWAY_PASSWORD`；`GATEWAY_BLOCK_PRIVATE_TARGETS=true` 拒绝私网/回环 CONNECT 目标。
7. **密钥管理**：API Key 与订阅令牌仅显示一次；泄露后立即禁用/重置。导出配置可能包含带凭据的来源 URL，请保护备份文件。
8. **数据备份**：定期备份 `proxy-pool-data` 卷（SQLite 内含代理、来源、规则、权重、清理策略、API Key 哈希与运行时管理员凭据）。
9. **指标访问**：`/api/metrics` 使用受保护的 `password_file` 提供 Basic 凭据，不要公开暴露。
10. **只读根文件系统**：`compose.yaml` 已启用 `read_only`、`cap_drop: ALL`、`no-new-privileges` 与 tmpfs `/tmp`；容器以 UID `10001` 运行。

---

## 配置项

配置读取自环境变量或本地 `.env`（完整示例见 `.env.example`）。

### 服务与存储

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_ENV` | `dev` | 环境标识 |
| `APP_HOST` / `APP_PORT` | `0.0.0.0` / `8000` | 本地启动命令使用的地址与端口 |
| `DB_PATH` | `data/proxy_pool.db` | SQLite 数据库文件 |
| `LOG_LEVEL` / `LOG_JSON` | `INFO` / `false` | 日志级别 / 结构化 JSON 日志 |
| `RUNTIME_EVENT_LIMIT` / `RUNTIME_EVENT_RETENTION_SECONDS` | `500` / `86400` | 事件日志条数上限 / 过期清理秒数 |
| `RUNTIME_VALIDATION_JOB_LIMIT` / `RUNTIME_VALIDATION_JOB_RETENTION_SECONDS` | `200` / `604800` | 验证任务日志条数上限 / 过期清理秒数 |
| `CORS_ALLOWED_ORIGINS` | `["http://localhost:5173","http://127.0.0.1:5173"]` | 允许的 CORS 来源 |
| `ALLOWED_HOSTS` | `[]` | 受信 Host 列表（反向代理部署时设置） |
| `GZIP_MINIMUM_SIZE` | `1024` | Gzip 压缩阈值（0 关闭） |

### 管理员登录与 Turnstile

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AUTH_ADMIN_USERNAME` / `AUTH_ADMIN_PASSWORD` | 空 | 可选引导管理员账号；未配置时走首次 setup token |
| `AUTH_SESSION_COOKIE_NAME` | `admin_session` | 会话 Cookie 名称 |
| `AUTH_SESSION_TTL_SECONDS` | `43200` | 会话有效期（秒） |
| `AUTH_SESSION_SECURE` | `false` | Cookie 仅通过 HTTPS 发送 |
| `AUTH_SESSION_SAMESITE` | `lax` | Cookie SameSite 策略 |
| `TURNSTILE_ENABLED` | `false` | 开启登录/初始化 Turnstile 校验（需同时配置密钥） |
| `TURNSTILE_SITE_KEY` / `TURNSTILE_SECRET_KEY` | 空 | Turnstile 站点/密钥 |
| `TURNSTILE_EXPECTED_HOSTNAME` | 未设置 | 可选：校验 siteverify 返回的 hostname |
| `TURNSTILE_VERIFY_URL` | Cloudflare siteverify | 校验地址 |
| `TURNSTILE_TIMEOUT_SECONDS` | `5` | 校验超时（超时失败关闭） |

### 采集与来源

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PROVIDER_STATIC_ENABLED` / `PROVIDER_STATIC_PROXIES` | `true` / `[]` | 静态代理来源 |
| `PROVIDER_URL_LISTS_ENABLED` / `PROVIDER_URL_LIST_URLS` | `false` / `[]` | URL 列表来源 |
| `PROVIDER_SOURCE_CATALOG_ENABLED` | `false`（镜像内 `true`） | 启用内置公开来源目录（支持 `url_list` 纯列表与 `clash` 订阅，自动跳过需适配器核心的节点） |
| `PROVIDER_SOURCE_CATALOG_FILE` | `config/github_proxy_sources.yaml` | 来源目录文件 |
| `PROVIDER_CONFIG_FILE` | `config/providers.yaml` | 可选 YAML Provider 配置（git 忽略） |
| `GITHUB_MIRRORS` | `[]` | GitHub 加速镜像前缀 |
| `PROVIDER_URL_TIMEOUT_SECONDS` / `PROVIDER_URL_CONCURRENCY` | `10` / `5` | 来源下载超时与并发 |
| `PROVIDER_URL_MAX_BYTES` / `PROVIDER_SOURCE_MAX_PROXIES` | `5242880` / `20000` | 单来源下载大小与代理数量上限 |
| `GEO_ENABLED` / `GEO_FILE` | `false` / `config/geo.csv` | 本地 CIDR GeoIP 富化；CSV 列为 `cidr,country,asn` |
| `SOURCE_AUTO_DISABLE_ENABLED` | `true` | 自动停用异常后台来源 |
| `SOURCE_MAX_CONSECUTIVE_FAILURES` | `5` | 连续抓取失败阈值 |
| `SOURCE_ZERO_VALID_MIN_ATTEMPTS` | `50` | 零有效自动停用所需累计验证次数 |

### 验证、评分与调度

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `VALIDATE_CONCURRENCY` | `100` | 验证并发上限（1..500）；`.env.example` 示例为 400，受性能调度动态约束 |
| `VALIDATE_CONNECT_TIMEOUT_SECONDS` | `2.5` | 连接阶段超时（0.1..120），死代理快速失败；整体仍受 `VALIDATE_TIMEOUT_SECONDS` 约束 |
| `VALIDATE_TIMEOUT_SECONDS` | `10` | 验证请求总超时（1..120） |
| `VALIDATE_BATCH_SIZE` | `300` | 每批验证代理数量（`.env.example` 示例为 500） |
| `PERFORMANCE_GOVERNOR_ENABLED` | `true` | 启用服务器性能调度（自动调节并发/降频） |
| `PERFORMANCE_MIN_CONCURRENCY` | `8` | 过载时允许降到的最小并发 |
| `PERFORMANCE_CPU_HIGH_PERCENT` / `PERFORMANCE_CPU_LOW_PERCENT` | `85` / `55` | CPU 过载 / 低负载阈值（%） |
| `PERFORMANCE_MEMORY_HIGH_PERCENT` / `PERFORMANCE_MEMORY_LOW_PERCENT` | `88` / `72` | 内存过载 / 低负载阈值（%） |
| `PERFORMANCE_LOAD_HIGH_PER_CORE` / `PERFORMANCE_LOAD_LOW_PER_CORE` | `1.5` / `0.8` | 每核 1 分钟负载过载 / 低负载阈值 |
| `PERFORMANCE_SAMPLE_INTERVAL_SECONDS` | `1` | 性能采样与并发调节周期（秒） |
| `PERFORMANCE_MAX_THROTTLE_SECONDS` | `30` | 过载时批次间最大休眠秒数（指数退避） |
| `TEST_URL` / `TEST_EXPECT_TEXT` | `https://httpbin.org/ip` / `origin` | 连通性测试地址与响应必须包含的文本 |
| `ANONYMITY_TEST_URL` | `http://httpbin.org/get` | 匿名性测试地址（必须为 http://） |
| `VALIDATOR_ORIGINAL_IP` | 自动探测 | 本机公网 IP，用于识别透明代理 |
| `MIN_ELITE_SCORE` | `80` | 进入 `elite` 池的最低评分 |
| `REVALIDATE_INTERVAL_SECONDS` | `600` | 已通过代理复检周期（保持订阅导出新鲜） |
| `DEAD_RETENTION_SECONDS` | `86400` | `dead` 代理保留时间 |
| `COOLDOWN_SECONDS` | `300` | 冷却时长（秒）；失败代理冷却到期后回 `raw` 重试 |
| `DEAD_FAIL_THRESHOLD` | `2` | 连续失败达到该次数后进入 `dead` 池 |
| `SESSION_AFFINITY_TTL_SECONDS` | `3600` | 会话亲和 TTL |
| `SCHEDULER_ENABLED` | `false`（镜像内 `true`） | 启用后台调度器 |
| `FETCH_INTERVAL_SECONDS` | `21600` | 抓取间隔（60..604800）；默认 6 小时，可设为 43200（12 小时） |
| `VALIDATE_INTERVAL_SECONDS` | `600` | 兜底复检周期（30..604800）；抓取后会有立即执行的连续验证排空 |

### GeoIP 数据（可选）

`GEO_ENABLED=true` 时从 `GEO_FILE`（默认 `config/geo.csv`）读取 `cidr,country,asn`，服务启动时构建内存索引并后台补齐存量代理的国家/ASN，新抓取与 URL 导入的代理在入库前即时富化。仓库不内置 GeoIP 数据，可用 `scripts/build_geo_csv.py` 合并 DB-IP Lite 免费库生成：

```bash
curl -LO https://download.db-ip.com/free/dbip-country-lite-2026-12.csv.gz
curl -LO https://download.db-ip.com/free/dbip-asn-lite-2026-12.csv.gz
python scripts/build_geo_csv.py --country dbip-country-lite-2026-12.csv.gz \
  --asn dbip-asn-lite-2026-12.csv.gz --output config/geo.csv
```

每月重新下载并生成后替换 `config/geo.csv` 并重启服务即可（文件路径、修改时间或大小变化会自动重新加载）。DB-IP Lite 数据遵循 CC BY 4.0，转发/展示时请保留出处 <https://db-ip.com>。

### 清理与安全网络

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CLEANUP_ENABLED` | `true` | 验证后自动清理（后台设置可覆盖） |
| `CLEANUP_SOURCE_RETENTION_LIMIT` | `5000` | 每来源保留上限（0 不限） |
| `CLEANUP_LOW_SCORE_THRESHOLD` | `10` | 低分阈值 |
| `CLEANUP_LOW_SCORE_MAX_AGE_SECONDS` | `259200` | 低分代理最长保留时间 |
| `CLEANUP_STALE_RAW_MAX_AGE_SECONDS` | `604800` | 未验证 raw 最长保留时间 |
| `CLEANUP_DEDUPE_ENDPOINTS` | `true` | `host:port` 去重 |
| `SAFE_BLOCK_PRIVATE_NETWORKS` | `true` | 在导入/来源/校验输入中拦截私网与本地地址 |
| `SAFE_AUTHORIZED_TARGETS_ONLY` | `true` | 仅允许授权目标 |
| `SAFE_MASK_PROXY_CREDENTIALS` | `true` | API 响应隐藏代理凭据 |

### 网关、指标与前端构建

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `GATEWAY_ENABLED` | `false` | 启用本地 HTTP CONNECT 网关 |
| `GATEWAY_HOST` / `GATEWAY_PORT` | `127.0.0.1` / `7890` | 网关监听地址与端口 |
| `GATEWAY_BLOCK_PRIVATE_TARGETS` | `true` | 拒绝私网/回环 CONNECT 目标 |
| `GATEWAY_USERNAME` / `GATEWAY_PASSWORD` | 空 | 网关可选 Basic 鉴权 |
| `GATEWAY_DEFAULT_COUNTRY` / `GATEWAY_DEFAULT_SCHEME` / `GATEWAY_DEFAULT_STRATEGY` | 空 / 空 / `best` | 网关默认路由策略 |
| `METRICS_ENABLED` | `true` | 启用 `/api/metrics`（始终要求管理员 Basic） |
| `PROXY_POOL_BIND_ADDRESS` | `127.0.0.1` | Compose 宿主机监听地址 |
| `DOMAIN` | `localhost` | Caddy 覆盖文件使用的公网域名 |
| `VITE_API_BASE_URL` | `/api` | 前端 API 前缀（构建时） |
| `VITE_API_REQUEST_TIMEOUT_MS` | `15000` | 前端请求超时（构建时） |

---

## 测试与质量检查

```bash
# 后端
uv run pytest                    # pytest-asyncio auto 模式
uv run ruff check .
uv run mypy app

# 前端
cd dashboard
pnpm test                        # vitest：http 客户端、翻译完整性
pnpm build                       # tsc -b + vite build
```

GitHub Actions（`.github/workflows/ci.yml`）在 `main`/`master` 推送与 PR 时运行 Ruff、Mypy、Pytest 与前端构建。

---

## 常见问题

**打开 `/` 只看到登录页，找不到后台入口？**
这是预期行为：未登录只暴露中性登录页；登录成功后自动进入 `/console/`，已登录访问 `/` 会重定向到 `/console/`。

**日志里没有 setup token？**
说明已配置环境变量账号，或 SQLite 中已保存运行时凭据（`runtime:auth`，优先于环境变量）。用已有账号登录即可。若忘记密码：停止服务后删除数据库中 `kv_store` 的 `runtime:auth` 记录（`DELETE FROM kv_store WHERE key='runtime:auth';`），再配置 `AUTH_ADMIN_USERNAME` / `AUTH_ADMIN_PASSWORD` 启动，或使用新的启动日志 setup token 重新初始化。

**开启 Turnstile 后登录报「验证失败 / 验证不可用」？**
检查 `TURNSTILE_SITE_KEY` / `TURNSTILE_SECRET_KEY` 是否属于同一站点、Cloudflare 站点域名是否包含当前访问域名（含 `www` 差异）、`TURNSTILE_EXPECTED_HOSTNAME` 是否与服务端返回一致；服务端访问 Cloudflare siteverify 超时也会失败关闭。

**脚本调用 API 返回 401？**
管理接口需要管理员会话或 HTTP Basic（如 `curl -u admin:password http://localhost:8000/api/stats`）。下游应用调用 `/api/proxy`、`/api/proxy/list` 请使用控制台签发的 API Key（`X-API-Key` 或 `Bearer`）。

**Docker 挂载 `./data` 后数据库无法写入？**
容器以 UID `10001` 运行，请执行 `sudo chown -R 10001:10001 ./data`，或直接使用默认命名卷 `proxy-pool-data`。

**修改管理员密码后其他人仍在线？**
已签发的会话 Cookie 在 `AUTH_SESSION_TTL_SECONDS` 内保持有效（默认 12 小时），会话保存在 SQLite `kv_store` 的 `admin_session:*` 键中。如需立即让所有会话失效，停止服务后执行 `DELETE FROM kv_store WHERE key LIKE 'admin_session:%';`（重启服务本身不会清空会话）。

**为什么 `/docs` 和 `/openapi.json` 是 404？**
为避免未登录时暴露接口与产品方向，公开文档已关闭；登录后可在控制台「API 文档」页面查看接口清单。
