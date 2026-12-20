# Plan — Web 重构实施计划

## 阶段 1：后端强制鉴权与公开面收敛

1. `app/core/config.py`
   - Cookie 默认名改为 `admin_session`。
   - 新增 `TURNSTILE_ENABLED`、`TURNSTILE_SITE_KEY`、`TURNSTILE_SECRET_KEY`、`TURNSTILE_VERIFY_URL`、`TURNSTILE_TIMEOUT_SECONDS`、`TURNSTILE_EXPECTED_HOSTNAME`；开启时强制要求 site/secret key。
   - 移除 `AUTH_ENABLED` 需配套账号的校验（账号改由运行时记录 / env / 首次 setup 提供；`auth_enabled` 字段保留仅兼容旧配置）。
2. `app/services/turnstile_service.py`（新增）
   - `TurnstileService.verify(token, remote_ip, expected_action) -> TurnstileResult`，调用 siteverify，校验 success / hostname / action，异常时失败关闭。
3. `app/services/auth_service.py`
   - `configured` / `setup_required` / `current_username`；`verify_admin_credentials` 对运行时记录（忽略旧 enabled=false）或 env 生效；去掉"disabled"语义。
4. `app/models/auth.py`
   - `AuthStatusResponse`：authenticated / username / expires_at / auth_method / setup_required / turnstile_enabled / turnstile_site_key。
   - 新增 `AuthSetupRequest`；`AuthLoginRequest` 增加 `turnstile_token`。
   - `SecuritySettingsUpdate`：current_password + 可选 username/password。
5. `app/api/auth.py`
   - 统一强制鉴权；中性 realm；`require_proxy_access` 仅允许管理员会话/Basic 或 API Key。
6. `app/api/routes_auth.py`
   - `GET /api/auth/session`（公开）：返回状态、setup_required、Turnstile 公钥。
   - `POST /api/auth/login`：限流 → Turnstile → 凭据 → 会话 Cookie。
   - `POST /api/auth/setup`：仅未配置时可用；校验限流、setup token、Turnstile、密码策略 → 保存运行时凭据 → 自动登录。
   - `POST /api/auth/logout`。
7. `app/api/routes_runtime.py`
   - `GET/PUT /api/settings/security`：不再支持关闭登录；PUT 需 `current_password`，更新用户名/密码并写入 SQLite 运行时凭据。
8. 公开接口与健康检查
   - `app/models/health.py` / `health_service.py` / `routes_health.py`：仅 `{"status": ...}`。
   - `app/main.py`：关闭 docs/openapi；未登录只提供 `dashboard/login.html`；`/console` 与 `/console/assets/*` 需会话；`/` 与 `/login` 登录页；安全响应头 + 登录页 CSP；启动时按需打印 setup token。
9. `/api/proxy/options` 过滤选项接口（countries / sources）。

## 阶段 2：中性登录页

- `dashboard/login.html`：自包含 HTML/CSS/JS，无管理端依赖。
  - 自动检测 `GET /api/auth/session`：已登录跳 `/console/`；未配置显示初始化表单；否则登录表单。
  - 中英文中性文案、无产品名称/方向暗示。
  - Turnstile 显式渲染（`api.js?render=explicit`），提交携带 token，失败重置。
  - 错误统一提示、429 锁定提示、提交中禁用。

## 阶段 3：前端架构重构（React + AntD）

1. 依赖：`antd`、`@ant-design/icons`、`react-router-dom@6`、`@tanstack/react-query@5`、`zustand`。
2. Vite：`base: "/console/"`，开发代理 `/api` → `http://127.0.0.1:8000`；移除 mock 数据模式。
3. 目录：
   - `src/api/http.ts`（fetch 封装、超时、错误、401 回调）、`src/api/endpoints.ts`（按领域划分的类型化 API）。
   - `src/stores/auth.ts`、`src/stores/ui.ts`（Zustand：会话、主题、语言）。
   - `src/router.tsx`（BrowserRouter basename `/console`，RequireAuth 守卫）、`src/layouts/AdminLayout.tsx`。
   - `src/pages/*`：Overview、Proxies、Providers（Providers/Sources/Health 三 Tab）、Rules（规则/测试器/权重）、ApiKeys、Geo、Validation、Logs、Settings（运行时设置/管理员凭据/清理/配置备份）、Doc、NotFound。
   - `src/components/*`：通用状态标签、复制按钮、用量抽屉等小组件。
4. 交互规范：
   - 所有列表/详情使用 TanStack Query；所有 mutation 成功后 `invalidateQueries` 对应 key；删除用 Popconfirm；创建/编辑用 Modal + Form。
   - HTTP 401 触发 auth store 清理 + `location.replace("/")`。
   - 顶栏：菜单折叠、语言切换、主题切换、当前管理员与退出。
   - 表格统一 loading/empty、分页、错误 Alert + 重试。

## 阶段 4：测试、构建与文档

1. 更新后端测试：
   - `test_auth.py`：强制登录、setup 流程、Turnstile 校验、401。
   - 新增登录页隔离/公开路由/健康检查/凭据修改测试。
   - 现有 API 测试辅助函数自动附加管理员 Basic 凭据。
   - 更新 `test_health.py`、`test_config.py`、`test_hardening_and_runtime.py`、`test_access_policy_features.py`。
2. 前端测试：`http` 封装（超时/错误/401）与翻译完整性；移除旧 mock 测试。
3. 文档：`README.md`、`.env.example`（登录强制、Turnstile、setup token、`/console/`）、Dockerfile 复制 `login.html`、`docs/se/*`。
4. 验证：`pytest`、`ruff`、`pnpm test`、`pnpm build`、本地启动 + 浏览器/curl 冒烟。

## 风险与对策

- 强制鉴权影响既有测试：统一在测试 helper 注入运行时凭据并设置 `client.auth`；新增未认证断言单独使用无凭据 client。
- 管理员锁死风险：setup token 仅打印在服务端日志；提供 env 账号作为部署时兜底；修改凭据必须验证当前密码。
- Turnstile 本地不可用：默认关闭；开启后本地可用 Cloudflare 官方测试密钥；失败关闭。
- SPA 资源保护：管理端资源统一在 `/console/assets/*` 下校验会话；未登录仅暴露登录页文件。
