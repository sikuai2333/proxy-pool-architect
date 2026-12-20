# Spec — Web 强制登录、中性登录页与前端全面重构

## 背景

当前 Web 端存在以下问题：

1. 鉴权默认关闭，未登录也能看到完整管理页面与数据；登录页仅在开启鉴权后出现。
2. 未登录时 `index.html`、静态 JS、`/docs`、`/openapi.json` 及 `/api/health` 暴露产品名称与"代理池/代理抓取"方向。
3. 登录页文案、标题包含 ProxyPool / proxy pool operations 等字样。
4. 登录没有 Cloudflare 人机过滤（Turnstile）。
5. 前端为 React 18 + 手写 hash 路由 + 每页 `useEffect + fetch`：无查询缓存、变更后手工重载、`window.location.reload()` 处理鉴权、无全局 401 处理、无统一反馈与表单校验，组件与样式重复。

## 目标

1. **强制管理员登录**：所有管理页面与管理 API 默认必须登录（会话 Cookie 或 HTTP Basic）；下游 `/api/proxy`、`/api/proxy/list` 允许 API Key；订阅端点保持令牌鉴权。
2. **登录页中性化与隔离**：未登录访问任何页面只返回独立、自包含的通用登录页（不加载管理端 JS/CSS/接口文档，HTML 标题与全部文案不出现 "代理/ProxyPool/proxy" 等字样）。
3. **首次部署引导**：无环境变量账号且无运行时账号时，启动日志输一次性 setup token，中性登录页显示"初始化管理员"表单，凭 token 创建首个管理员并自动登录；已配置账号时关闭 setup。
4. **Cloudflare Turnstile**：登录与初始化提交必须携带 Turnstile token，服务端调用 siteverify 校验（支持 expected hostname/action、超时与失败关闭），失败拒绝登录并计入登录限流；通过环境变量配置，本地开发可关闭或使用 CF 测试密钥。
5. **管理员凭据管理**：登录后可在设置中修改用户名/密码（需验证当前密码），凭据以 PBKDF2 哈希存 SQLite，不支持关闭登录。
6. **隐藏公开暴露面**：关闭 `/docs`、`/redoc`、`/openapi.json`；`/api/health` 仅返回最小 `{"status":"ok"|"error"}`；错误信息与 Basic realm 中性化；Cookie 默认名 `admin_session`；HTML 响应带 no-store/noindex/安全头，登录页带 CSP。
7. **前端技术栈重构**：React 18 + TypeScript + Vite + React Router 6（BrowserRouter，`/console/` 前缀）+ TanStack Query 5 + Zustand + Ant Design 5；移除 hash 路由、手写 mock 数据层与 `window.location.reload()` 式交互。
8. **交互体验重构**：
   - 真实 URL 路由与浏览器前进/后退、深链直达；未登录访问 `/console/*` 由服务端重定向到登录页。
   - 统一 API 层（超时、错误解析、401 自动清理状态并回登录页）；TanStack Query 缓存与 mutation 失效刷新，不再手动刷新列表。
   - 统一 AntD 表单校验、Modal 新建/编辑、Popconfirm 删除、全局 message 反馈、表格加载/空状态/错误重试。
   - 响应式侧边栏 + 暗色/亮色主题 + 中英文切换，保留现有全部后端能力页面（概览、代理、来源、规则、API 密钥、地理、验证、日志、设置、文档）。

## 非目标

- 不修改代理抓取、验证、评分、网关等核心业务逻辑（仅补 `/api/proxy/options` 过滤选项接口）。
- 不引入 Node 运行时；仍由 FastAPI 托管构建产物。
- 不迁移到 Next.js 或 Vue。

## 验收标准

1. 未登录 `GET /` 返回 200 中性登录页，正文/标题不含 `proxy`/`ProxyPool`/`代理` 字样；登录页不引用管理端 JS。
2. 未登录 `GET /console/` → 302 `/`；未登录请求 `/console/assets/*` → 404；`/docs`、`/redoc`、`/openapi.json` → 404；`/api/health` 仅返回 `{"status":"ok"}`（DB 故障 503 `{"status":"error"}`）。
3. 未登录调用任意管理 API（stats/providers/sources/rules/api-keys/config/settings/events/proxy 详情等）→ 401；带 API Key 的 `/api/proxy`、`/api/proxy/list` → 200。
4. 首次启动无账号：`GET /api/auth/session` 返回 `setup_required=true`；错误 setup token 被拒绝；正确 token + 用户名 + ≥8 位密码创建管理员、返回会话 Cookie、`setup_required` 变为 false，重启后仍有效。
5. Turnstile 开启后：登录/初始化缺少 token 或校验失败 → 400 且不建立会话；校验通过且凭据正确 → 200；连续失败触发 429；未配置 key 而开启开关时启动配置校验报错。
6. 登录后 `GET /console/` 返回管理端 SPA；刷新任意 `/console/<page>` 仍可访问；API 返回 401 时前端自动回到登录页。
7. 修改管理员凭据需提供当前密码；错误当前密码被拒绝；新密码生效且旧密码失效。
8. 后端 `pytest` 全部通过、`ruff check app tests` 通过；前端 `pnpm test`、`pnpm build` 通过；本地启动后可完成登录 → 各页面浏览 → 增删改操作无需整页刷新。
