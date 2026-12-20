# Goal — 上线前安全加固与后台可配置化

## 目标

1. 修复 code-review 发现的全部 bug / 安全发现（10 项）。
2. 服务器部署所需的加固：API 鉴权可在 WebUI 开启（运行时配置 + PBKDF2 哈希）、
   网关 Basic 鉴权与私有目标拦截、指标端点受保护、健康检查反映数据库故障。
3. 后台 WebUI 可新增/管理「抓取源」（URL 列表 / Clash 订阅 / 静态代理）与
   「选择规则」（allow/deny，按协议、国家、匿名级别、来源、主机正则、评分、延迟）。
4. 保持既有测试与前端构建通过，并补充回归测试。

## 非目标

- 不改变 SQLite 存储模型（仅新增 fetch_sources / proxy_rules 两张表）。
- 不允许从 WebUI 创建会执行本机命令的 provider（core_adapter/custom 仍仅限配置文件）。

## 验收

- `pytest`：125+ 用例通过（含新增 `tests/test_hardening_and_runtime.py`）。
- `ruff check app tests`：通过。
- `pnpm test` 与 `pnpm build`：通过。

## 第二批（头脑风暴项 1/2/3/6/7/8/9/10）

1. 下游 API Key：多 Key、协议/国家限制、每分钟限流、每日配额、用量统计（哈希存储，仅创建时返回明文）。
2. 订阅导出：每个 Key 附带可轮换订阅令牌，导出 Clash / V2Ray(base64) / 纯文本高匿代理。
3. 来源健康度与自动停用：抓取失败/空结果与验证结果按来源累计，连续失败或长期零有效自动停用后台来源。
6. 规则增强：ASN 过滤、星期与 UTC 时间段调度、来源权重（-50..50）、规则测试器。
7. 配置导入导出：JSON/YAML，merge/replace 模式，白名单校验并拒绝私网来源。
8. 容器加固：非 root UID 10001、只读根文件系统、cap_drop、依赖锁文件；可选 `compose.caddy.yaml` 自动 HTTPS。
9. Grafana：扩展 Prometheus 指标 + `deploy/grafana/proxy-pool-dashboard.json` 与抓取示例。
10. 清理策略：每来源保留上限、长期低分清理、过期 raw 清理、host:port 去重，可运行时配置并手动触发。

验收：`pytest` 139 用例通过（新增 `tests/test_access_policy_features.py` 13 项）；ruff 通过；
`pnpm test`/`pnpm build` 通过；Grafana JSON 可解析；Docker 守护进程不可用，未实际构建镜像。

## 第三批（Web 强制登录、中性登录页、Turnstile 与前端全面重构）

1. 强制管理员登录：管理端 `/console/` 与所有管理 API 必须登录（会话 Cookie 或 Basic）；API Key 仅可访问 `/api/proxy`、`/api/proxy/list`。
2. 登录页中性化隔离：未登录只返回独立自包含 `dashboard/login.html`（标题/文案/资源不出现产品方向，不加载管理端 JS）；`/console/*` 与 `/console/assets/*` 受会话保护；关闭 `/docs`、`/redoc`、`/openapi.json`；`/api/health` 仅返回 `{"status":...}`。
3. 首次部署初始化：无 env 账号且无运行时账号时，启动日志打印一次性 setup token，登录页提供初始化表单创建首个管理员并自动登录；登录后可在设置中修改凭据（需当前密码）。
4. Cloudflare Turnstile：登录/初始化服务端 `siteverify` 校验（hostname/action 校验、超时失败关闭），失败计入登录限流；支持 `TURNSTILE_*` 环境变量与官方测试密钥。
5. 前端技术栈重构：React 18 + TypeScript + Vite + React Router 6 + TanStack Query 5 + Zustand + Ant Design 5；真实 URL 路由、路由守卫、统一 API 层与 401 处理、查询缓存与 mutation 自动失效、Modal/Popconfirm/全局消息、响应式侧栏、明暗主题、中英文切换。
6. 页面功能对齐：概览、代理（筛选/分页/详情/导入/删除）、来源（Providers/Fetch sources/Source health）、规则（规则 CRUD/测试器/来源权重）、API 密钥（创建/编辑/启停/轮换/用量/删除）、地理、验证、日志、设置（运行设置/管理员凭据/清理/配置备份）、API 文档。

验收：后端 `pytest` 148 通过、`ruff check app tests` 通过；前端 `pnpm test` 9 通过、`pnpm build` 成功；
本地启动 + 浏览器验证：未登录仅见中性登录页，Turnstile 测试密钥正常渲染并通过，登录后 `/console/overview`、
代理、规则、API 密钥、设置等页面正常加载；`/api/health` 最小响应、`/console/` 未登录 302、`/docs` 404。
