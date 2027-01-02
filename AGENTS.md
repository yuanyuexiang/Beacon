# 仓库贡献指南

## 项目结构与模块组织

Beacon 是餐厅菜单销售线索工具。T0/T1 技术探索已完成（`plan/exploration.md`），研究脚本位于 `scripts/`，现有工作台持续迭代。

2026-12-30 门店池与销售线索。管理员／销售总监按范围预览后建名单或追加，按需只查新成员。跨名单按门店去重，成员只见自己的门店。旧名单可直接查看已存联系方式。先更新后端和名单进程，再更新网页，无新增迁移，无需更换手机助手。详见[操作手册](docs/操作手册.md#门店池与销售线索)。

- 后端专项 `cd apps/api && uv run pytest tests/test_sales_workspace.py tests/test_directory_join.py tests/test_list_workflows.py tests/test_assignment.py -q`。
- 网页专项 `pnpm --filter beacon-web test tests/sales-workspace.test.ts tests/directory-join.test.ts tests/list-workflow.test.ts`。
- 浏览器在本机 3000 端口运行网页后执行 `uv run --project apps/api --extra maps-worker python scripts/verify_sales_workspace_ui.py`。同样运行 `scripts/verify_directory_ui.py`、`scripts/verify_list_workflows_ui.py`、`scripts/verify_lead_list_ui.py` 和 `scripts/verify_assignment_ui.py`。全部使用模拟接口，不写真实名单，不发送消息。

手机助手 1.0.14（构建号 17，协议 8）使用 Thunderbird 当前账号，与 WhatsApp 等渠道共用设备、任务队列、网页确认和回填。业务渠道仍为 `email`。发送前核对原文与收发件身份。成功点击发送且写信窗口正常关闭、无异常时回填 `submitted`（已提交发送），不自动打开邮箱复核，不计入已确认发送。旧手机邮件按原协议核对，升级不重放，结果不明不重试。迁移头仍为 `d187a0010001`。先更新后端和网页，再升级手机。实际发送须单独授权。见[手机 Thunderbird](plan/mobile-thunderbird.md)与[旧版 Gmail](plan/mobile-gmail.md)。

- 后端专项 `cd apps/api && uv run pytest tests/test_mobile_thunderbird.py tests/test_mobile_gmail.py tests/test_migrations.py tests/test_sendflow.py tests/test_mobile.py tests/test_gmail.py tests/test_conversations.py -q`，网页及手机渠道规则用 `pnpm --filter beacon-web test`。
- 全模拟浏览器用 `uv run --project apps/api --extra maps-worker python scripts/verify_simple_send_ui.py`、`scripts/verify_mobile_ui.py`、`scripts/verify_customer_conversations_ui.py`（同样通过 uv 运行）。
- 在 `apps/mobile-agent/android` 运行 `./gradlew :beacon-executor:testDebugUnitTest :app:assembleRelease`。正式助手暂停工作时，可在已解锁的测试手机打开虚构地址的 Thunderbird 写信页，运行 `adb shell dumpsys activity service com.beacon.mobile/com.beacon.executor.PhoneService thunderbird-controls`。诊断仅检查写信页控件数量，不返回正文，不点击发送。

工作台基础迁移 `d186a0010001` 与验收边界见[五轮优化说明](plan/workbench-optimization.md)。可选独立名单进程为 `cd apps/api && uv run python -m app.modules.leads.worker`，采用时关闭 API 内的名单线程。默认部署不变。专项验证为 `cd apps/api && uv run pytest tests/test_communication.py tests/test_assignment.py tests/test_conversations.py tests/test_mobile.py tests/test_mobile_notifications.py tests/test_workflow_worker.py -q`。浏览器回归按说明使用全模拟接口。

Android 正式包的签名与版本见[手机助手构建说明](apps/mobile-agent/README.md#android-正式签名)。在 `apps/mobile-agent/android` 运行 `apksigner verify --verbose --print-certs app/build/outputs/apk/release/app-release.apk` 核对正式证书。 在仓库根目录运行 `python3 scripts/inspect_mobile_apk.py --expect universal apps/mobile-agent/android/app/build/outputs/apk/release/app-release.apk` 核对通用包架构与大小。专用包改用 `--expect arm` 或 `--expect arm64`，见[APK 体积分析](plan/mobile-apk-size.md)。

分发换签验收在 `apps/api` 运行 `uv run pytest tests/test_mobile_app_releases.py -q`。设置可用的 `JAVA_HOME`，并将 `BEACON_TEST_LEGACY_APK`、`BEACON_TEST_APK` 分别指向旧版和正式版 APK 的绝对路径，可追加两份真实文件的隔离测试。只允许已登记的旧开发证书一次性切换至指定正式证书，操作见[管理员换签说明](docs/操作手册.md#首次切换正式签名)。

- `欧洲餐厅菜单设计与印刷获客系统方案.md`：主要产品方案。
- `plan/roadmap.md`：验证阶段、开发顺序与实施边界。
- `plan/validation.md`：抽样、证据、渠道准入、指标与阶段判定条件。
- `plan/development.md`：开发任务、依赖关系与验收用例。
- `plan/archive/`：历史方案，不作为当前执行指令。
- `plan/exploration.md`：T0/T1 探索记录、可测量发现、复现命令。
- `plan/validation-report-v1.md`：V 第一批 50 家的漏斗、提取质量、成本与工具问题。
- `plan/model-eval-v1.md`：DeepSeek 转录评测（准确率、观察精确率、成本）。
- `apps/web/public/brand/`：客户（南京小当家文化咨询有限公司）官网的 logo 与主视觉，仅用于客户自己的内部工作台；主题色红 #cf010e、金 #fab736 取自官网。
- 名单来源：`app/integrations/fsa.py`（FSA API）、`app/integrations/overture.py`（Overture Places，缓存在数据目录）；不使用 Google Maps 抓取；Google Places 官方 API 作为单家人工确认后的可选实时补充（D41），价格与照片不持久化；D44 允许经人工核对采用官网 URL，官网菜单发现复用现有抓取与分析，不依赖 Google 登录。
- `plan/tasks.md`、`plan/decisions.md`：任务进度与决策记录。
- `scripts/`：抽样、抓取、探针、提取、样稿渲染脚本；`templates/`：样稿模板；`data/`：受控数据（gitignore）。
- `reports/`：综合研究报告。
- `research_notes/`：按报告主题组织的研究资料。
- `汇报/`：演示材料（`.pptx`）。

采用 Monorepo：`apps/api/`（FastAPI）、`apps/web/`（Next.js + Ant Design）、`apps/mobile-agent/`（Expo 手机执行器）、`services/`（Gmail、Maps 独立服务），共享包按需放 `packages/`（尚未创建，前端手写 `apps/web/src/lib/api.ts`）；根目录 `templates/`（样稿模板）、`infra/`（compose、备份恢复脚本）、`scripts/`（研究脚本）、`docs/操作手册.md`。模块边界见 `plan/development.md`。

## 构建、测试与开发命令

研究脚本（已实测）：

- `python3 scripts/fsa_sample.py <raw.json> --seed N --n K --exclude-awaiting --out <csv>`
- `uv run --python 3.12 --no-project scripts/fetch_evidence.py --fhrsid <id> <url>...`
- `uv run --python 3.12 --no-project --with pdfplumber scripts/menu_probe.py data/evidence --out <json>`
- `uv run --python 3.12 --no-project --with pdfplumber scripts/extract_items.py <pdf> --out <json>`
- `python3 scripts/render_sample.py <spec.json> --out <path>`（本机 Chrome 无头渲染）
- `python3 scripts/assign_arms.py <leads.json> --seed N --prefix data/records/<batch> [--single-arm]`（真人计时工作表；`--single-arm` 全部进工具组，说明见 `docs/真人计时操作说明.md`）

Docker 全套（已实测）：`cp infra/.env.example infra/.env && docker compose -f infra/docker-compose.yml up -d --build`（postgres + api 自动迁移 + web，http://localhost:3000）；容器内测试 `docker compose -f infra/docker-compose.yml --profile test run --rm api-test`。

后端（`apps/api`，本机开发，需先 `docker compose -f infra/docker-compose.yml up -d postgres`）：

- `docker compose -f infra/docker-compose.yml up -d postgres`：只启动 PostgreSQL 16（端口 5433，开发库 `beacon`、测试库 `beacon_test`）。
- `cd apps/api && uv sync`：安装依赖（Python 3.12，`.python-version`）。
- `cp apps/api/.env.example apps/api/.env`：填写 `BEACON_*` 变量；`BEACON_DATA_DIR` 必须是绝对路径。模型转录需 `BEACON_LLM_PROVIDER=deepseek` 与 `BEACON_DEEPSEEK_API_KEY`（默认 fake，不调用模型；评测记录 `plan/model-eval-v1.md`）。主体候选检索需 `BEACON_COMPANIES_HOUSE_API_KEY`（可选；只给候选，人工确认，见 D34/D35）。
- `cd apps/api && uv run alembic upgrade head`：迁移；`uv run alembic revision --autogenerate -m "..."` 生成新迁移。
- `cd apps/api && uv run uvicorn app.main:app --reload --port 8000`：启动 API（`/api/health`、`/api/health/db`）。
- `cd apps/api && uv run pytest`：测试（自动对 `beacon_test` 做 upgrade/downgrade，不依赖网络与真实模型）。
- `cd apps/api && uv run ruff check . && uv run ruff format --check . && uv run mypy app tests`：lint 与类型检查。

前端（`apps/web`，已实测）：

- `pnpm install`：根目录 workspace 安装（`pnpm-workspace.yaml` 的 `allowBuilds` 已放行 esbuild、unrs-resolver）。
- `pnpm --filter beacon-web dev`：开发服务器 3000 端口，`/api/*` 重写到 `BEACON_API_URL`（默认 http://localhost:8000）。
- `pnpm --filter beacon-web typecheck`、`lint`、`test`（Vitest）、`build`（Next 生产构建）。
- 名单流程界面回归：仓库根目录 `uv run --project apps/api --extra maps-worker python scripts/verify_list_workflows_ui.py`（需 localhost:3000 和本机 Chrome；全部 API 使用模拟数据，不写真实名单，截图在 `data/devchecks/`）。
- 门店池后台：`cd apps/api && uv run python -m app.modules.directory.worker`；Compose 服务 `directory-worker`。界面回归：仓库根目录 `uv run --project apps/api --extra maps-worker python scripts/verify_directory_ui.py`（模拟 API，不写真实数据）。
- 页面（管理系统布局：左侧导航 + 顶部面包屑，导航按角色显示）：`/login`、`/`（仪表盘）、`/directory`（FSA 门店池，member 不可见）、`/leads`（销售线索／我的门店，跨名单查看、筛选、分配、补查、导入与导出）、`/leads/[id]`（单家销售工作区：销售准备、菜单资料、来源与历史）、`/tasks`（客户沟通：客户列表与联系人会话、消息确认、回复）、`/devices`（我的手机：配对、设备、App 下载与执行提示，viewer 不可见）、`/settings`（管理员：我们的服务、客户筛选与核验、数据补充、AI 模型、Gmail、操作指南等分类，`?section=` 定位）、`/users`（管理员／销售总监用户管理）、`/account`（个人账号、密码、头像与英文署名）、`/privacy`、`/terms`（公开说明页）。

文档工作可使用：

- `rg --files`：查看仓库文件。
- `git diff --check`：检查已跟踪文件改动中的空白字符错误。
- `git diff --stat`、`git status --short`：检查改动范围及新增文件。

新增或变更验证命令时同步本文件和 `CLAUDE.md`；CI 实际执行的检查以 `.github/workflows/ci-cd.yml` 为准。

## 编码风格与命名约定

项目文档使用中文，采用清晰的标题、相对链接和对比表格。保留按主题命名的文件及现有列表缩进。研究结论注明来源，明确区分建议与已确认决策。

后端使用 Ruff（lint + format，行宽 120，配置在 `apps/api/pyproject.toml`）和 mypy（`check_untyped_defs`）；前端与手机端使用 ESLint 和 `tsc --noEmit`。CI 会执行 `ruff format --check`，提交前需格式化。

## 测试要求

文档修改需检查链接、路径，以及方案、路线图和任务清单的一致性，并预览修改后的 Markdown 或演示材料。

后端 pytest（`apps/api/tests/test_<主题>.py`，依赖真实 PostgreSQL 测试库），前端 Vitest（`apps/web/tests/*.test.ts`，测试 `src/lib` 纯逻辑），界面回归为 Playwright 脚本 `scripts/verify_*_ui.py`（全 API 模拟）。优先覆盖渠道准入、审批、拒收抑制及重试规则的成功和失败路径，暂不设全局覆盖率目标。测试夹具放在 `apps/api/tests/fixtures/`；普通测试使用本地夹具和 `FakeProvider`，不联网、不调用真实模型。

## 提交与合并请求规范

沿用近期历史：提交标题以 `feat: ` 开头，后接中文说明（修复类同样使用 `feat:`），多项改动用分号连接，例如 `feat: 新增 Google Places API Key 管理功能，支持管理员配置、测试和保存 Key；更新相关文档和测试用例`。

每次改动保持聚焦。PR 应说明目的、涉及的文档或里程碑、关联问题或任务，以及已完成的验证。演示材料或未来界面发生变化时附截图。

## 协作流程

开展功能工作前，阅读 `CLAUDE.md`、产品方案和路线图。开始或完成跟踪任务时，更新任务复选框与进度；确定的设计选择记录到 `plan/decisions.md`。

先做技术探索，再开发工具；销售验证独立推进。流程获认可不代表获准联系潜在客户。保留工作区中与当前任务无关的改动。

D45：单家 AI 自动补全允许真实 DeepSeek + 程序证据校验自动采用官网、导入菜单并生成待审核分析，异常才人工复核；Fake 不允许自动采用。原人工路径保留，Google 价格/照片不送模型，渠道与内容审批不变。API 后台任务首版仅支持单 worker；重启后手动重跑，hash 去重与既有审核保留。

D46（2026-10-11 用户授权例外）：工作台支持单家 Maps 菜单浏览器获取、受控资产及待审核 AI 转录。名单仍来自 FSA/Overture；专用会话不复制日常 Chrome、不自动登录、不批量抓取。执行器命令：`python3 scripts/configure_maps_worker.py` 后重建 API，再运行 `uv run --project apps/api --extra maps-worker python scripts/maps_menu_worker.py --token-file data/browser-profiles/maps-worker.token`。配置、服务器与有限视图限制见 [手册](docs/操作手册.md#google-maps-菜单获取d46)。


D47（2026-10-12 用户授权实施）：扩展此前“系统不发送”边界，Gmail 独立容器支持凭据管理、完整邮件预览确认、单家发送回填、已发送线程回复头同步及审批后批量队列；其他渠道仍人工。2026-10-26 起新确认邮件由持久队列执行，发送前复核准入、审批和抑制。未知结果不自动重试。施工步骤见 [Gmail 服务计划](plan/gmail-service.md)。本次开发不授权向客户发送测试邮件。

Gmail 服务配置：首次 Compose 启动前运行 `python3 scripts/configure_gmail_service.py`；启动后可用 `python3 scripts/configure_gmail_service.py --import-opc` 导入本机已有授权（不发送邮件）。新增验证命令 `cd services/gmail && uv sync --python 3.12 && uv run pytest -q && uv run ruff check gmail_service tests`。详细步骤见 [Gmail 服务操作](docs/Gmail邮件服务.md)。

D48 社媒服务（2026-12-02 已停用）：调研确认无法通过 Meta API 主动触达客户，`services/meta`、outreach 接口／worker、设置页“Meta API（可选）”与部署中的 meta-service 已删除；FB／INS 等社媒统一走手机执行或人工执行。历史社媒表只读保留，结果未知的历史记录由管理员调用 `/api/outreach/legacy/deliveries/{id}/resolve` 结案。

D49 GitHub 自动部署：用户本地验证后自行提交并推送 main，自动检查、构建 GHCR 并部署测试服务器，无需二次确认；PR 仅检查。2026-10-22 用户明确澄清此规则，取代此前手动发布解释。生产文件 `infra/docker-compose.production.yaml` 与独立 Traefik 基础栈分开。操作及首次配置见 [GitHub 自动部署](docs/GitHub自动部署.md)。部署验证命令：`uv run --project apps/api python infra/deploy/validate.py`、`uv run --project apps/api python -m pytest tests/deploy -q`、`uv run --project apps/api ruff check --config apps/api/pyproject.toml infra/deploy tests/deploy`、`actionlint .github/workflows/ci-cd.yml`。禁止提交管理 PEM、CI 私钥、服务器登录文件或 runtime.env；Compose／gateway 修改需先同步服务器固定规范，不能自动绕过 hash 或 pending 检查。

D50 服务器 Maps 执行器：`services/maps/` 独立镜像，Playwright Chrome + Xvfb；纳入 production Compose、GHCR 发布与浏览器数据卷备份。验证 `shellcheck services/maps/entrypoint.sh`、`cd apps/api && uv run pytest tests/test_maps_menu.py -q`；服务器实际有限视图和菜单缺失不能算采集成功，见操作手册 D50。

D58：设置页可配置筛选与 Google 按需补充策略；任务冻结版本，人工官网和筛选保留。浏览器回归 `uv run --project apps/api --extra maps-worker python scripts/verify_lead_policy_ui.py`（全部 API 模拟）；后端专项 `cd apps/api && uv run pytest tests/test_lead_policy.py -q`。本地验收前不发布，详见操作手册 D58。

D59 用户与权限：`/account` 个人资料／改密，`/users` 管理员管理用户；管理员／业务／只读，同一工作空间。初始密码强制修改、版本化会话撤销、最后管理员保护。迁移 `d159a0010001`。专项 `cd apps/api && uv run pytest tests/test_users.py tests/test_auth.py tests/test_gmail.py tests/test_outreach.py -q`；界面 `uv run --project apps/api --extra maps-worker python scripts/verify_users_ui.py`（全模拟，无真实账号或外部发送）。详见操作手册 D59；只本地更新，用户确认前不发布。

D60 名单到沟通工作台：单家／批量准备草稿、严格转换任务、负责人／来源名单／执行方式／提醒、多渠道人工执行、会话回填及沟通进展。见 [操作说明](docs/客户沟通工作台.md)。界面回归 `uv run --project apps/api --extra maps-worker python scripts/verify_communication_ui.py`（模拟 API，不触达）。迁移 head `d160a0010001`；仅本地验收，未发布服务器。

D61 联系方式读取：任务保存独立快照与页面失败原因，区分完成／部分／失败，独立候选门店数；旧数据不能可靠还原时标记未知。当前迁移 head `d161a0010001`。界面 `uv run --project apps/api --extra maps-worker python scripts/verify_contact_read_ui.py`（全模拟、不写真实名单）。仅本地更新，未发布。详见操作手册 D61。

D62 官网 AI：已有官网独立核验与经营识别，必要时 Google 回退；保留原文、人工结果和 FSA，失败状态分流，混合餐食服务不单凭 cafe／pub 排除。名单／详情可单家 AI 重试。界面 `uv run --project apps/api --extra maps-worker python scripts/verify_website_review_ui.py`（全模拟）。无需迁移，仅本地更新；见操作手册 D62。

D63 客户流程：四个工作区域，菜单详情“获取菜单→AI 分析→核对事实→准备触达”；样稿可选、共用准备抽屉。`engine=auto` 自动选择规则提取或真实模型，运行中不可完成事实核对。界面 `uv run --project apps/api --extra maps-worker python scripts/verify_menu_journey_ui.py`（全模拟、不发送）。无迁移，只本地更新，见手册 D63。

D64 Google 优先：首次／过期／异常时查询当前官网，不因 Overture 有值或 AI 曾核验即跳过；自动官网可更新，人工／导入官网保留候选，Overture 不覆盖高优先级结果。时效用于执行补充时判断，不新增定时批量。专项 tests/test_website_freshness.py；界面 scripts/verify_website_freshness_ui.py 与 scripts/verify_lead_policy_ui.py（模拟 API）。无迁移，只本地更新，详见手册 D64。

D65 联系方式 AI：显式 POST contact-review 与批量共用候选 ID／原文引用校验，最多每类两项优先推荐；不再按数量／邮箱前缀／Overture 同号直接自动记录。无真实 AI 不新增自动记录，GET 只读，旧渠道与准入保留。专项 tests/test_contact_ranking.py、tests/test_contacts.py；界面 scripts/verify_contact_ranking_ui.py（模拟）。无迁移，只本地更新，详见手册 D65。

D66 联系方式确认闭环：每行 AI 自动核验／人工确认／准入设置，整页引用可按同源及联系值绑定，不以内部片段 ID 单独拒绝真实证据。人工事实独立保存、AI 不覆盖；准入人工流程版本自动填写，不代替允许依据。专项 tests/test_contact_ranking.py，界面 scripts/verify_contact_confirmation_ui.py（全模拟）。无迁移，只本地更新，见手册 D66。


D67 AI 自动准入：用户授权模型提取证据、版本化规则写入真实准入；首版可自动允许英国公司通用业务邮箱，电话／社媒仍须补对应证据。人工结果保护，发送前复查规则／设置／证据／时效及抑制；不自动发送。专项 `cd apps/api && uv run pytest tests/test_admission.py -q`；界面 `uv run --project apps/api --extra maps-worker python scripts/verify_auto_admission_ui.py`（模拟 API）。无迁移，只本地更新，见手册 D67。


D68 无菜单询问：详情页可直接准备询问菜单／负责人的短文案，mode=menu_inquiry 不依赖分析；审批／准入／抑制与发送检查保持生效。收到菜单后仍走原分析路径。专项 tests/test_menu_inquiry.py，界面 scripts/verify_menu_inquiry_ui.py（全模拟、不发送）。无需迁移，只本地更新，见手册 D68。


D69（2026-10-20）：Google 单任务调用上限移除，旧 google_request_limit 忽略，Google 阶段旧额度耗尽检查点可恢复；项目分钟／每日保护保留。专项 tests/test_lead_policy.py、tests/test_google_places.py；界面 scripts/verify_lead_policy_ui.py。无需迁移，只本地更新，见手册 D69。


D70 销售总监／门店分配（2026-10-20）：director 可分配全量业务门店，member 请求按 Lead.assigned_to 隔离关联资源及文件、统计、导出；历史门店保持未分配。任务默认继承归属，交接暂停并撤销待发确认，未知结果先对账，发送前复查归属。迁移 d170a0010001，专项 tests/test_assignment.py；界面 scripts/verify_assignment_ui.py（全 API 模拟、不发送）。只本地更新，用户确认前不发布，见操作手册 D70。


D71 单家销售工作区（2026-10-20）：详情分销售准备／菜单资料／来源与历史，与名单共用沟通进展；单家直接读取既有草稿，查看不创建或发送。官网未保存输入及并发覆盖保护；菜单批量读取、所有导入入口获取后分析、显式强制生成新分析版本，左右核对、问题三态、文案选择来源分析。整家联系核验与当前项操作区分，准入仍由后台复核。专项 `cd apps/api && uv run pytest tests/test_detail_workspace.py -q`；界面 `uv run --project apps/api --extra maps-worker python scripts/verify_detail_workspace_ui.py`（全 API 模拟，不发送）。无需迁移，仅本地更新，见 [客户沟通工作台](docs/客户沟通工作台.md)。

D72 AI 触达消息：设置页管理员维护公司与服务资料，真实 DeepSeek 结合门店、已核对菜单及有引用的经营／联系人信息起草。主题和正文共同版本化确认，不自动发送；服务／菜单／门店变化重新生成。专项 `cd apps/api && uv run pytest tests/test_outreach_ai.py tests/test_content.py tests/test_gmail.py -q`；界面 `scripts/verify_detail_workspace_ui.py`、`scripts/verify_outreach_profile_ui.py`（全 API 模拟）。无迁移，仅本地更新。操作见客户沟通工作台 D72。

2026-10-20 发布状态：用户授权后 D68～D72 及此前本地修复已发布，云端提交 d14c3d1、迁移 d170a0010001，Actions 39415861487 全流程成功，公网双端版本与服务状态已核验。后续新变更仍须用户确认才发布。

D73（2026-10-22）：Gmail 网页授权为主入口，分开发送与回复 metadata 权限，管理员／浏览器绑定＋PKCE、失败保留原连接，成功暂停发送并过期旧预览。测试 `cd services/gmail && uv run pytest -q`、`cd apps/api && uv run pytest tests/test_gmail.py tests/test_gmail_oauth.py tests/test_auth.py -q`；模拟界面 `uv run --project apps/api --extra maps-worker python scripts/verify_gmail_oauth_ui.py`。无 PostgreSQL 迁移，仅本地更新，真实 Google 授权和发送需另行验收，未发布。

用户头像（2026-10-24）：个人账号上传／更换／恢复默认，缩略图存 PostgreSQL，迁移 `d174a0010001`。专项 `cd apps/api && uv run pytest tests/test_avatars.py tests/test_users.py tests/test_auth.py -q`；模拟 UI `uv run --project apps/api --extra maps-worker python scripts/verify_avatar_ui.py`，不修改真实用户。

设置三栏（2026-10-24）：分类按需加载、内存草稿保护、授权返回定位；模拟回归 `uv run --project apps/api --extra maps-worker python scripts/verify_settings_navigation_ui.py`，不写真实配置或发送消息。

2026-10-25 四轮优化：名单 `/resume` 持久化入队，API 生命周期后台线程推进，历史任务显式继续；HTML 缓存一小时／最多500项、AI调用记录；销售摘要、菜单提取质量、回复理解与跟进待确认文案。真实 Gmail 正文读取未开启。专项 `tests/test_workflow_worker.py tests/test_evidence_quality.py tests/test_sales_assistance.py`；模拟界面 `scripts/verify_sales_assistance_ui.py`、`scripts/verify_list_workflows_ui.py`。计划和边界见 `plan/system-optimization.md`。本地验证后由用户提交推送，不自动发送或发布。

单家持续完善（2026-10-25）：详情顶部资料概览＋操作抽屉，continue／refresh 分项执行；复用持久化 Workflow 队列，单家 kind=single 与批量进度兼容隔离、跨名单冲突检查、后台归属复查。菜单 hash 去重、人工官网保护、重分析新版本；不自动 Maps 或发送。专项 `cd apps/api && uv run pytest tests/test_lead_enrichment.py tests/test_workflow_worker.py tests/test_auto_research.py -q`；模拟 UI `uv run --project apps/api --extra maps-worker python scripts/verify_lead_enrichment_ui.py`。无迁移，用户本地验收后自行推送发布。

2026-10-25 英国客户服务资料：中文事实、英文身份、en-GB 首触达／跟进、AI 整理待采用、非持久化邮件示例；个人署名在 /account 维护，按当前用户隔离。无迁移，操作见 docs/客户沟通工作台.md。专项 `cd apps/api && uv run pytest tests/test_profile_tools.py tests/test_outreach_ai.py tests/test_sales_assistance.py tests/test_content.py -q`；模拟 UI `uv run --project apps/api --extra maps-worker python scripts/verify_outreach_profile_ui.py`。不自动保存 AI 建议或发送消息，用户验收后自行提交发布。

2026-10-26 全渠道联系条件：将联系人事实、业务推荐、联系依据与 API 执行能力分开；新增明确加入／移出准备待办，缺项不阻止保存。详情、准备与沟通页共用结构化核对；客户请求回复绑定已确认内容 ID/hash，发送前复核依据／到期／抑制。AI 邮件规则 v3 支持有原文证明的职务邮箱，不以免费域名直接否决；人工记录保护。迁移 `d176a0010001`；专项 `tests/test_channel_conditions.py tests/test_admission.py tests/test_communication.py`，模拟 UI `scripts/verify_channel_conditions_ui.py`、`scripts/verify_communication_ui.py`。计划见 [全渠道联系条件](plan/channel-conditions.md)。不新增 WhatsApp／TikTok／LinkedIn API 或 TPS 服务，不自动发送；本地验收后由用户自行提交推送。

2026-10-26 简化客户沟通：MessageComposer 共用单家／批量编辑；/communication/drafts/{id}/message 自动保存，/preview 只读，/confirm 最终确认绑定快照并批准／创建／提交，重复确认复用任务。专项 tests/test_sendflow.py；模拟界面 scripts/verify_simple_send_ui.py 替代旧独立审批／创建任务场景。无迁移，不自动发送或发布。见 plan/simple-outreach.md。

2026-10-29 AI模型配置：设置页 /settings?section=ai，管理员维护加密连接／默认及用途路由／固定样本能力测试／调用诊断。统一 ai_runtime，后台任务绑定配置revision；环境配置可导入，网页配置不静默回退。迁移 d178a0010001；主密钥位于数据卷 ai/encryption.key，须随数据库一起备份。专项 tests/test_ai_settings.py，模拟UI scripts/verify_ai_settings_ui.py，不真实发送。详见 plan/ai-model-settings.md，本地验证后由用户推送发布。

2026-11-05 手机渠道第一轮：在现有 API 内新增 `app/modules/mobile`，短时单次配对、设备凭据摘要、本人设备管理、WhatsApp 既有任务预览确认、领取／发送前复核／幂等结果／取消与未知核对。迁移 `d180a0010001`，compatibility 同步，保守不声明旧版本回滚兼容。网页设置 `section=mobile` 与任务手机面板；Expo 客户端位于 `apps/mobile-agent`，原生本地模块负责执行日志及 WhatsApp 控件操作。真实 APK 验收状态见 [实施计划](plan/mobile-channel.md)，不要将 USB 测试等同原生 APK 验收。验证：API `tests/test_mobile.py`；Web 原有 typecheck/test/build；`pnpm --filter beacon-mobile typecheck`、`pnpm --filter beacon-mobile export`；模拟设置页 `scripts/verify_mobile_ui.py`（localhost:3001，全 API 模拟，不配对或发送）。不代用户提交推送，不新增真实客户测试发送。

2026-11-06 多渠道手机执行开发版：协议 v2、分平台账号／目标／动作、FB／INS／LinkedIn／TikTok／YouTube／X 语义适配与人工接管、当前会话回复候选／手动确认回填，保留 WhatsApp v1。无迁移；专项 `cd apps/api && uv run pytest tests/test_mobile.py tests/test_mobile_channels.py tests/test_sendflow.py -q`，全模拟 UI `uv run --project apps/api --extra maps-worker python scripts/verify_mobile_channels_ui.py`（3001 端口），Android `:beacon-executor:testDebugUnitTest :app:assembleRelease`。本轮用户延期真实平台测试，不操作真实账号、不发送、不安装验收；代码通过不代表各平台实机通过。见 plan/mobile-multichannel.md。

2026-11-06 实机 FB 验收：用户随后明确允许测试，指定 https://www.facebook.com/aberdeenairport 和原文“你好”。社媒改用官方 App 当前登录账号，不再强制手工填写；WhatsApp 本方号码保留。FB 实际无稳定 resource-id，按语义标题／私信输入描述适配；首次“开始”可能真实发出消息，执行器不自动点击。当前验收结果见 plan/mobile-multichannel.md，不能把前文“延期测试”理解为本次仍禁止测试。

2026-11-06 手机通知回复：原生 NotificationListenerService，默认关闭、按渠道开启、用户授予 Beacon 通知使用权；持久化待关联收件箱，首次人工关联、稳定会话后续明确入站自动回填，交接／幂等／撤销检查，不自动发送。迁移 d181a0010001，compatibility.json 同步，回滚兼容范围为空。专项 tests/test_mobile_notifications.py；模拟 UI scripts/verify_mobile_notifications_ui.py；原生 NotificationPolicyTest。当前仅本地及手机安装，真实通知验收见 plan/mobile-notifications.md。


2026-11-10 客户沟通：`/tasks` 改为客户／具体联系方式连续会话，联系人草稿隔离、下一条消息独立确认、执行详情截图、人工回复、未关联历史与按用户已读。AI 可用当前联系人历史起草跟进／回复或缩短草稿。迁移 `d182a0010001`，compatibility 已同步；历史内容保留，降级额外草稿取消保留。专项 `tests/test_conversations.py tests/test_sendflow.py tests/test_communication.py`，全模拟 UI `scripts/verify_customer_conversations_ui.py`（默认 localhost:3001）；旧 verify_communication_ui.py 转调该回归。详见 plan/customer-conversations.md。本地验收后用户自行提交推送，不自动真实发送或云发布。

2026-11-18 App 分发：`/devices`“我的手机”支持管理员上传／校验／显式发布 APK 和上一版回退，业务人员／销售总监下载及限时二维码。包名固定、签名一致，256 MB 流式上限；APK 存数据卷 mobile-apps，元数据／发布记录用 AuditLog，无迁移。API 镜像新增 aapt、apksigner、Java；只重启旧镜像不足。专项 `cd apps/api && uv run pytest tests/test_mobile_app_releases.py tests/test_mobile.py tests/test_auth.py -q`；`BEACON_TEST_APK` 指向真实 APK 可追加隔离大文件验收，需可用 JAVA_HOME。UI `BEACON_UI_BASE=http://localhost:3001 uv run --project apps/api --extra maps-worker python scripts/verify_mobile_app_downloads_ui.py`（全 API 模拟、不真实发布）。本轮功能与真实 APK 隔离链路通过；本机 Debian 网络超时导致容器构建未通过，镜像验收待完成。未发布云端。见操作手册“我的手机：App 安装包上传与下载”。

2026-12-29 社媒联系方式：从独立官网提取社媒主页，直接提供的社媒地址只识别账号，不抓平台正文。平台功能页从当前列表和触达目标中排除，原记录和沟通历史保留。专项 `cd apps/api && uv run pytest tests/test_social_profiles.py tests/test_social_intake.py tests/test_social_counts.py tests/test_social_visibility.py -q`，使用本地样例与隔离测试库。无迁移，无需重装手机助手。见 [操作手册](docs/操作手册.md)。

2026-12-30 [按联系方式触达](docs/操作手册.md#按联系方式触达)。新消息和已建任务都不要求补录联系依据。手机和 Gmail 按预览确认的收件人和消息执行。保留拒收、禁联、无效目标、归属、内容和重复执行检查。先更新后端再更新网页，无迁移，无需更新手机助手。专项 `cd apps/api && uv run pytest tests/test_phone_whatsapp.py tests/test_phone_preparation.py tests/test_channel_conditions.py tests/test_sendflow.py tests/test_review_fixes.py tests/test_communication.py tests/test_mobile_channels.py tests/test_mobile.py tests/test_gmail.py tests/test_sales.py tests/test_admission.py -q`、`pnpm --filter beacon-web test`。本机网页 3000 端口，运行 `uv run --project apps/api --extra maps-worker python scripts/verify_readiness_ui.py`，以同一方式运行 `scripts/verify_phone_preparation_ui.py`、`scripts/verify_channel_conditions_ui.py` 和 `scripts/verify_simple_send_ui.py`。全部接口模拟，不拨号、不发送。

2026-12-30 邮箱查找与补查：联系方式默认全部展示，名单「完善名单 → 补查缺失邮箱」只新增待核对邮箱。专项 `cd apps/api && uv run pytest tests/test_email_extraction.py tests/test_contact_sources.py tests/test_email_backfill.py tests/test_contact_ranking.py tests/test_contacts.py -q`，前端 `pnpm --filter beacon-web test tests/contact-ranking.test.ts tests/list-workflow.test.ts`。在本地生产构建的 3000 端口运行全模拟界面 `uv run --project apps/api --extra maps-worker python scripts/verify_contact_ranking_ui.py` 和 `uv run --project apps/api --extra maps-worker python scripts/verify_list_workflows_ui.py`。无迁移，无需更换手机助手，不自动补查或发送。见[补查缺失邮箱](docs/操作手册.md#补查缺失邮箱)。

2026-12-31 [来源同步与历史补录](docs/操作手册.md#来源同步与历史补录)在同步时记录已有联系方式，名单后台进程分批补录历史门店。专项验证 `cd apps/api && uv run pytest tests/test_source_import.py tests/test_source_contacts.py tests/test_source_sync.py tests/test_overture.py tests/test_overture_cache.py tests/test_directory_join.py tests/test_sales_workspace.py -q`。模拟界面沿用 `scripts/verify_sales_workspace_ui.py`、`scripts/verify_list_workflows_ui.py`、`scripts/verify_detail_workspace_ui.py` 和 `scripts/verify_directory_ui.py`。不调用真实服务，无需数据库迁移或更新手机助手。

2027-01-02 [跟进状态与触达渠道](docs/操作手册.md#跟进状态与触达渠道)按门店汇总历史收发、各渠道最近结果和待跟进时间。专项验证 `cd apps/api && uv run pytest tests/test_touch_progress.py tests/test_touch_filters.py tests/test_sales_workspace.py tests/test_mobile_thunderbird.py -q`。模拟界面 `uv run --project apps/api --extra maps-worker python scripts/verify_sales_workspace_ui.py`。先更新 API 再更新网页，无需迁移或更新手机助手，不自动发送。
