# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

与用户交流请使用中文。

## 当前状态与依据

2026-12-30 门店池与销售线索。管理员／销售总监按范围预览后建名单或追加，按需只查新成员。跨名单按门店去重，成员只见自己的门店。旧名单可直接查看已存联系方式。先更新后端和名单进程，再更新网页，无新增迁移，无需更换手机助手。详见[操作手册](docs/操作手册.md#门店池与销售线索)。

- 后端专项 `cd apps/api && uv run pytest tests/test_sales_workspace.py tests/test_directory_join.py tests/test_list_workflows.py tests/test_assignment.py -q`。
- 网页专项 `pnpm --filter beacon-web test tests/sales-workspace.test.ts tests/directory-join.test.ts tests/list-workflow.test.ts`。
- 浏览器在本机 3000 端口运行网页后执行 `uv run --project apps/api --extra maps-worker python scripts/verify_sales_workspace_ui.py`。同样运行 `scripts/verify_directory_ui.py`、`scripts/verify_list_workflows_ui.py`、`scripts/verify_lead_list_ui.py` 和 `scripts/verify_assignment_ui.py`。全部使用模拟接口，不写真实名单，不发送消息。

手机助手 1.0.14（构建号 17，协议 8）使用 Thunderbird 当前账号，与 WhatsApp 等渠道共用设备、任务队列、网页确认和回填。业务渠道仍为 `email`。发送前核对原文与收发件身份。成功点击发送且写信窗口正常关闭、无异常时回填 `submitted`（已提交发送），不自动打开邮箱复核，不计入已确认发送。旧手机邮件按原协议核对，升级不重放，结果不明不重试。迁移头仍为 `d187a0010001`。先更新后端和网页，再升级手机。实际发送须单独授权。见[手机 Thunderbird](plan/mobile-thunderbird.md)与[旧版 Gmail](plan/mobile-gmail.md)。

- 后端专项 `cd apps/api && uv run pytest tests/test_mobile_thunderbird.py tests/test_mobile_gmail.py tests/test_migrations.py tests/test_sendflow.py tests/test_mobile.py tests/test_gmail.py tests/test_conversations.py -q`，网页及手机渠道规则用 `pnpm --filter beacon-web test`。
- 全模拟浏览器用 `uv run --project apps/api --extra maps-worker python scripts/verify_simple_send_ui.py`、`scripts/verify_mobile_ui.py`、`scripts/verify_customer_conversations_ui.py`（同样通过 uv 运行）。
- 在 `apps/mobile-agent/android` 运行 `./gradlew :beacon-executor:testDebugUnitTest :app:assembleRelease`。正式助手暂停工作时，可在已解锁的测试手机打开虚构地址的 Thunderbird 写信页，运行 `adb shell dumpsys activity service com.beacon.mobile/com.beacon.executor.PhoneService thunderbird-controls`。诊断仅检查写信页控件数量，不返回正文，不点击发送。

工作台基础迁移 `d186a0010001` 与验收边界见[五轮优化说明](plan/workbench-optimization.md)。可选独立名单进程为 `cd apps/api && uv run python -m app.modules.leads.worker`，采用时关闭 API 内的名单线程。默认部署不变。专项验证为 `cd apps/api && uv run pytest tests/test_communication.py tests/test_assignment.py tests/test_conversations.py tests/test_mobile.py tests/test_mobile_notifications.py tests/test_workflow_worker.py -q`。浏览器回归按说明使用全模拟接口。

Beacon 是英国餐厅菜单设计与印刷业务的获客工作台：FSA 名单 → 网站／联系方式补全 → 菜单获取与分析 → 人工核对 → AI 起草 → 预览确认后经 Gmail、手机执行器或人工触达 → 回复与会话跟进。T0/T1 技术探索（`plan/exploration.md`）、V 第一批（`plan/validation-report-v1.md`）、DeepSeek 转录评测（`plan/model-eval-v1.md`）已完成；之后功能持续扩展，已有经用户逐次授权的真实发送和回复测试（见 `plan/mobile-multichannel.md`、`plan/mobile-notifications.md`）。研究脚本在 `scripts/`，受控数据在 `data/`（已忽略，不提交）。

先阅读 `AGENTS.md`、`欧洲餐厅菜单设计与印刷获客系统方案.md`、`plan/roadmap.md`、`plan/development.md`、`plan/validation.md`。**`plan/decisions.md` 是决策的完整记录，`plan/tasks.md` 是任务状态**：开始/完成跟踪任务时更新 tasks.md，新确定的设计选择写入 decisions.md，不再在本文件追加 D 条目。本文件只摘录仍有效的边界；与 decisions.md 最新条目或代码冲突时，以后者为准，并顺手修正本文件。功能操作见 `docs/操作手册.md`、`docs/客户沟通工作台.md`（`docs/` 已整体加入 .gitignore：仓库中只有早前已跟踪的文件，新增文档默认不会被提交）。

`plan/archive/` 是历史快照；`reports/` 与 `research_notes/` 是研究输入，不能覆盖当前方案。研究中的“实测”若无可复现产物，应标为未在本仓库复核。汇报 PPT 尚未同步当前版本，不能直接作为当前承诺对外使用。

## 常用命令（与 CI 一致）

后端测试依赖真实 PostgreSQL：先 `docker compose -f infra/docker-compose.yml up -d postgres`（端口 5433，测试库 `beacon_test`）。

```bash
# 后端：CI 实际执行的四项（注意包含 ruff format --check）
cd apps/api && uv run ruff check . && uv run ruff format --check . && uv run mypy app tests && uv run pytest
# 单个测试文件 / 单个用例
cd apps/api && uv run pytest tests/test_sendflow.py -q
cd apps/api && uv run pytest tests/test_sendflow.py::<test_name> -q
# 新迁移（生成后人工检查，再同步 infra/deploy/compatibility.json）
cd apps/api && uv run alembic revision --autogenerate -m "..." && uv run alembic upgrade head

# 前端与手机端（CI 同样执行 lint 与 mobile export）
pnpm --filter beacon-web typecheck && pnpm --filter beacon-web lint && pnpm --filter beacon-web test && pnpm --filter beacon-web build
pnpm --filter beacon-web test tests/sendflow.test.ts      # 单个 Vitest 文件
pnpm --filter beacon-mobile typecheck && pnpm --filter beacon-mobile export

# 独立服务
cd services/gmail && uv sync --python 3.12 && uv run pytest -q && uv run ruff check gmail_service tests

# 部署规范检查（改 infra/、迁移或 workflow 时）
uv run --project apps/api python infra/deploy/validate.py && uv run --project apps/api python -m pytest tests/deploy -q
actionlint .github/workflows/ci-cd.yml
```

本机运行：API `cd apps/api && uv run uvicorn app.main:app --reload --port 8000`，Web `pnpm --filter beacon-web dev`（3000），门店池 worker `cd apps/api && uv run python -m app.modules.directory.worker`。Docker 全套：`cp infra/.env.example infra/.env`，首次启动前运行 `python3 scripts/configure_gmail_service.py`，再 `docker compose -f infra/docker-compose.yml up -d --build`；容器内测试 `--profile test run --rm api-test`。研究脚本用 `uv run --python 3.12 --no-project [--with pdfplumber] scripts/<name>.py`（见 `plan/exploration.md` 六），系统 Python 3.9 不用于抓取。

界面回归 `scripts/verify_*_ui.py`：在仓库根目录 `uv run --project apps/api --extra maps-worker python scripts/verify_<name>_ui.py`，需要已启动的 web（多数脚本写死 localhost:3000，手机相关为 3001，部分支持 `BEACON_UI_BASE`）和本机 Chrome；Playwright 拦截并模拟全部 `/api`，不写真实数据、不发送，截图在 `data/devchecks/`。各功能对应的专项测试与 UI 脚本见 `AGENTS.md`。

## 代码架构

- **API（`apps/api/app/`）**：`main.py` 汇总路由。业务路由挂在 `protected`（依赖 `current_operator`）下；执行器回调（Maps、手机）、Gmail OAuth 回调、APK 下载等走独立的 `worker_router`／`public_router`，用各自 token 鉴权，新增此类入口时要注意不要误挂到登录路由或漏掉鉴权。`core/` 是配置（`BEACON_*` 环境变量，pydantic-settings）、会话鉴权、用户、审计，以及门店归属隔离（`access.py`：member 请求会话里由 SQLAlchemy 事件 + `with_loader_criteria` 按 `Lead.assigned_to` 自动过滤查询并拦截越权写入，后台专用会话不受限。过滤按列名生效：含 `lead_id`/`asset_id`/`task_id`/`analysis_id`/`content_id`/`conversation_id` 列的模型自动隔离，`suppression` 例外全局生效；新表若用别的列名关联门店将不被隔离）；`/api/files` 只开放 `evidence/` 与 `content/`（按 casefold 比较目录名），HTML 等可执行类型以 `Content-Security-Policy: sandbox` 返回；登录与手机配对的失败次数由 `core/throttle.py` 进程内限速。`integrations/` 是外部来源（FSA、Overture、Google Places、Exa、Companies House、网页抓取与缓存、官网联系方式／菜单发现）及 AI；`modules/<领域>/` 按 models/routes/service/worker 组织：`leads`（名单、流水线、补全、策略、分配）、`directory`（FSA 门店池同步）、`menus`（资产、规则/模型分析、审核、Maps）、`content`（样稿与 AI 文案）、`sales`（联系方式、准入、渠道条件、发送流程、会话）、`gmail`、`outreach`（已停用的 Meta API，只剩历史表与管理员结案接口 `legacy.py`）、`mobile`（手机执行器、通知、APK 分发）、`ai`（模型配置）。
- **AI 调用**：业务 AI 一律经 `integrations/ai_runtime.py`（网页配置的连接与用途路由，后台任务绑定配置 revision，无 provider 自动回退）；`integrations/llm.py` 提供 DeepSeek／Anthropic／Fake provider。结果一律 needs_review。
- **后台执行**：名单流水线是 API 进程 lifespan 内的线程（`modules/leads/worker.py`，测试中由 `BEACON_WORKFLOW_WORKER_ENABLED=false` 关闭）；`directory-worker`、`gmail-worker` 是用 API 镜像起的独立进程（`python -m app.modules.<x>.worker`）。`services/gmail` 是持有 Gmail 凭据的独立 HTTP 服务，API 通过 `BEACON_*_SERVICE_URL` + token 文件调用；`services/maps` 是 Playwright Chrome + Xvfb 执行器，主动连 API 领取任务。
- **Web（`apps/web/`）**：Next.js 15 App Router + Ant Design；`next.config.ts` 把 `/api/*` 重写到后端以保持同源 cookie，所有请求走 `src/lib/api.ts`。可测试的纯逻辑放在 `src/lib/*.ts`，Vitest 测试在 `apps/web/tests/`；页面在 `src/app/`，大组件在 `src/components/`。
- **手机端（`apps/mobile-agent/`）**：Expo + 本地原生模块 `modules/beacon-executor`（Android 无障碍／通知监听执行），通过 API `mobile` 模块配对与领取任务；`android/` 由 prebuild 生成、不提交。改 Expo API 前先读该目录的 `AGENTS.md`，原生构建见其 `README.md`。
- Android 正式包的签名与版本见[手机助手构建说明](apps/mobile-agent/README.md#android-正式签名)。在 `apps/mobile-agent/android` 运行 `apksigner verify --verbose --print-certs app/build/outputs/apk/release/app-release.apk` 核对正式证书。 在仓库根目录运行 `python3 scripts/inspect_mobile_apk.py --expect universal apps/mobile-agent/android/app/build/outputs/apk/release/app-release.apk` 核对通用包架构与大小。专用包改用 `--expect arm` 或 `--expect arm64`，见[APK 体积分析](plan/mobile-apk-size.md)。
- 分发换签验收在 `apps/api` 运行 `uv run pytest tests/test_mobile_app_releases.py -q`。设置可用的 `JAVA_HOME`，并将 `BEACON_TEST_LEGACY_APK`、`BEACON_TEST_APK` 分别指向旧版和正式版 APK 的绝对路径，可追加两份真实文件的隔离测试。只允许已登记的旧开发证书一次性切换至指定正式证书，操作见[管理员换签说明](docs/操作手册.md#首次切换正式签名)。

### 改数据模型时的连带修改

1. 新模型必须在 `app/models_all.py` 导入，否则 Alembic autogenerate 与测试看不到。
2. `tests/test_migrations.py` 要求模型与迁移无差异且可完整 downgrade/upgrade 往返。
3. `tests/conftest.py` 的 `db` 夹具按写死的表名列表逐个 truncate，新增表要加进去，否则测试间数据串扰。
4. 迁移 revision 沿用 `d1NNa0010001` 编号；新增迁移后更新 `infra/deploy/compatibility.json` 的 `migration_head`（`validate.py` 会校验），并显式填写 `rollback_compatible_from`。
5. 测试夹具每个会话先 downgrade base 再 upgrade head，并清除 `BEACON_*` 密钥、不读 `apps/api/.env`，所以普通测试不会联网或调用真实模型。

## 产品范围

名单来自 FSA 公开名录（先同步门店池再建名单，CSV 导入与手动新增备用），Overture／Google Places 补网站和联系方式；以目标类型、人工确认问题和至少一个允许渠道建立可联系集合，取消旧六维评分与 70 分门槛。旧 41 人日及报价是历史估计，不作承诺。

仍暂缓：Companies House 主体自动判断（只给候选，人工确认）、复杂评分、无人确认的自动跟进、生产印刷文件、多国、多租户与公开注册、批量 Maps 浏览器抓取。

## 实施原则

- 固定、可审计流程；模糊任务交模型，事实和对外内容由人确认。
- Monorepo：`apps/api`（FastAPI + PostgreSQL）、`apps/web`（Next.js + Ant Design）、`apps/mobile-agent`（Expo）、`services/`（凭据隔离的独立服务）；`packages/` 尚未创建，前端手写 `src/lib/api.ts`。队列用 PostgreSQL 持久化 + 独立 worker 进程，未引入 Celery/Redis；不用 n8n 作重复核心。
- 模型：实际使用 DeepSeek（另有 FakeProvider，Anthropic 适配器未验证），可在设置页 `/settings?section=ai` 配置连接与用途路由；网页配置不静默回退到环境变量。连接 Key 加密存库，主密钥在数据卷 `ai/encryption.key`，须随数据库一起备份。环境密钥只放 `apps/api/.env`。
- 菜单分析 `engine=auto`：HTML／文本 PDF 走规则引擎，图片／图片 PDF 走模型；新分析一律 needs_review，菜单 hash 去重并保留已有审核。Fake 或失败结果不得冒充 AI 结果。
- 模板生成局部样稿；菜名、价格需逐项核对，不用文生图生成整张菜单。
- 人工结果（人工网站、人工联系事实、人工准入、人工审核）不被自动流程或 AI 覆盖。

## 必须落实的边界

- 所有渠道均可在完整预览中逐条确认收件人和消息（2026-12-30，取代 12 月 2 日 WhatsApp 和电话的特殊限制）。有有效联系方式即可起草，核验记录缺失或过期不阻止逐条确认。拒收、退订、明确禁联、无效目标、归属和执行能力仍须检查。
- 确认绑定联系方式 ID、联系值与内容 hash，只有最终确认能写入收件人确认标记。普通审批备注不能代替。保留历史核验和人工记录，不将确认触达写成客户同意或筛查结果。AI 核验只能根据版本化规则与原文记录事实。仅旧接口直接建任务且没有逐条确认时复核原审核范围。已建任务统一复核收件人、有效文案审批、禁联和抑制，执行时核对确认快照。
- 所有对外内容先审核，修改后重新审核；每条消息经完整预览单独确认（`/communication/drafts/{id}/confirm` 绑定快照）。不虚构到店经历、案例、身份、地址或菜单问题；对外品牌与署名由用户配置，不由模型推断，网址由程序补齐。
- 问题附来源和位置证据；不推断菜品利润、过敏原/素食成分，不拿缺双语作确定缺陷，不比较未取得的外卖菜单。AI 消息只使用已核对菜单与带引用的资料，不额外抓取。
- 客户任一联系方式回复后，同一门店所有待发任务暂停（2026-12-02）；拒绝/退订进入抑制记录。同一事件键内容不同返回 409，不静默当作重复。停发从系统收到/录入事件起计，不承诺系统实时看到人工平台回复；Gmail 不读取未授权的正文。
- 发送前复核准入/审批/抑制/归属；未知发送结果不自动重试或重放，先对账；外部已提交消息不承诺撤回。
- Google Places：只持久化 Place ID 与审核元数据；价格、照片和原始响应不入证据库、不进模型。营销衍生用途仍需逐项确认适用许可，TTL 不是许可。
- 不提交真实联系人、凭证或菜单证据；按数据类别设保留期，抑制记录仅保留必要信息，不无限期保留原文。
- 项目依赖政策排除 AGPL/GPL、限制当前用途的托管组件和非官方 WhatsApp 群发库；核查版本与用途，不将包名列表当法律结论。

## 当前有效的授权与例外

各条详细范围以 `plan/decisions.md` 对应条目为准。

- **真实发送**：开发和测试默认不向真实客户或平台发送；真实发送、真实平台测试须用户逐次明确授权并指定目标与原文，不擅自选择测试目标。用户接受方案方向不等于授权代发营销消息。
- **Gmail（D47/D73）**：独立容器持有凭据，网页 OAuth（PKCE、管理员会话绑定）；已确认邮件可由后台直接执行，可暂停待执行邮件。变更邮箱须重新确认，未知结果须先对账。见 `docs/Gmail邮件服务.md`。
- **Meta API 已停用（2026-12-02）**：调研确认无法通过 Meta API 主动触达客户，FB／INS 等社媒全部走手机执行或人工执行。`services/meta`、outreach 接口与 worker、设置页入口已删除；历史社媒表保留只读，结果未知的历史记录由管理员经 `/api/outreach/legacy/deliveries/{id}/resolve` 人工结案。不要重新引入 Meta 发送路径。
- **手机执行（2026-11-05 起）**：网页最终预览确认后入队；手机由用户开启工作模式后自动领取、执行并回填，锁屏、断网或权限阻塞时暂停领取，已回填但结果未知的消息单独核对，其他已确认任务可继续，进程重启不自动恢复发送。模型不能改写已确认的消息；通知监听默认关闭、按渠道开启，会上传所选渠道全部单聊通知，未关联的服务端只留 3 天。代码或模拟通过不代表各平台实机通过，验收记录见 `plan/mobile-*.md`。
- **Maps 菜单（D43/D46/D50）**：仅单家手动触发，专用浏览器会话（不复制日常 Chrome、不自动登录、不存密码），最多菜单区前 5 张，核对名称／地址／邮编；服务器匿名会话可能 limited_view，未证明采集成功。命令见操作手册 D46/D50。
- **网站与联系方式（D44/D64/D65，2026-11-11/12）**：Overture／Google Places 网站直接使用（已取消独立的官网身份 AI 核验），人工／导入网站保留；AI 只在候选地点地址含门店邮编时自动建立 Google 关联，且 Maps 取菜单仍会比对 AI 关联（2026-12-02）；所有未抑制的来源候选都保存为联系方式，AI 只做推荐排序（候选 ID + 原文引用校验）。
- **名单流水线（D54～D57）**：持久化流水线由 API 后台线程推进；新建／追加获取所选地区与类型的全部商户（不随机抽样）；失败任务不锁名单，运行中任务互斥。
- **账号与权限（D59/D70）**：admin／director／member／viewer 同一工作空间；member 按门店归属隔离（见上文 `access.py`）；最后一位有效管理员受保护。

## 发布与提交

- 用户本地验收后自行提交并推送 main，CI 自动检查、构建 GHCR 镜像并部署测试服务器，推送后无需再次确认；PR 只做检查，`workflow_dispatch` 的 deploy 默认 false。**未获指示不代用户提交、推送或手动触发部署。** 被要求提交时，标题沿用 `feat: 中文说明` 格式（见 `AGENTS.md`）。
- 发布不删数据卷、不自动数据库降级、不覆盖未确认的 pending 发布；Compose／gateway 修改需先同步服务器固定规范，不能绕过 hash 或 pending 检查。禁止提交管理 PEM、CI 私钥、服务器登录文件或 runtime.env。修改前读 `docs/GitHub自动部署.md`。

## 验证与完成

区分流程已设计、桌面验证已运行、商业效果已验证。没有名单和结果，不勾选验证任务。关键规则测试优先于全局覆盖率；保留独立验收样本，报告实际分子/分母，不把样本零错误当线上保证。模拟 UI 回归、单元测试通过不等于真实授权、真实发送或云端部署通过，汇报时分开说明；镜像构建等未完成的验收如实标注。

成本分 setup/processing/outreach，人工与工具同质量对照。真实联系须具备经营身份、预算、审核负责人、销售负责人、逐条渠道准入与明确执行安排。

2026-12-29 社媒联系方式：从独立官网提取社媒主页，直接提供的社媒地址只识别账号，不抓平台正文。平台功能页从当前列表和触达目标中排除，原记录和沟通历史保留。专项 `cd apps/api && uv run pytest tests/test_social_profiles.py tests/test_social_intake.py tests/test_social_counts.py tests/test_social_visibility.py -q`，使用本地样例与隔离测试库。无迁移，无需重装手机助手。见 [操作手册](docs/操作手册.md)。

2026-12-30 [按联系方式触达](docs/操作手册.md#按联系方式触达)。新消息和已建任务都不要求补录联系依据。手机和 Gmail 按预览确认的收件人和消息执行。保留拒收、禁联、无效目标、归属、内容和重复执行检查。先更新后端再更新网页，无迁移，无需更新手机助手。专项 `cd apps/api && uv run pytest tests/test_phone_whatsapp.py tests/test_phone_preparation.py tests/test_channel_conditions.py tests/test_sendflow.py tests/test_review_fixes.py tests/test_communication.py tests/test_mobile_channels.py tests/test_mobile.py tests/test_gmail.py tests/test_sales.py tests/test_admission.py -q`、`pnpm --filter beacon-web test`。本机网页 3000 端口，运行 `uv run --project apps/api --extra maps-worker python scripts/verify_readiness_ui.py`，以同一方式运行 `scripts/verify_phone_preparation_ui.py`、`scripts/verify_channel_conditions_ui.py` 和 `scripts/verify_simple_send_ui.py`。全部接口模拟，不拨号、不发送。

2026-12-30 邮箱查找与补查：联系方式默认全部展示，名单「完善名单 → 补查缺失邮箱」只新增待核对邮箱。专项 `cd apps/api && uv run pytest tests/test_email_extraction.py tests/test_contact_sources.py tests/test_email_backfill.py tests/test_contact_ranking.py tests/test_contacts.py -q`，前端 `pnpm --filter beacon-web test tests/contact-ranking.test.ts tests/list-workflow.test.ts`。在本地生产构建的 3000 端口运行全模拟界面 `uv run --project apps/api --extra maps-worker python scripts/verify_contact_ranking_ui.py` 和 `uv run --project apps/api --extra maps-worker python scripts/verify_list_workflows_ui.py`。无迁移，无需更换手机助手，不自动补查或发送。见[补查缺失邮箱](docs/操作手册.md#补查缺失邮箱)。

2026-12-31 [来源同步与历史补录](docs/操作手册.md#来源同步与历史补录)在同步时记录已有联系方式，名单后台进程分批补录历史门店。专项验证 `cd apps/api && uv run pytest tests/test_source_import.py tests/test_source_contacts.py tests/test_source_sync.py tests/test_overture.py tests/test_overture_cache.py tests/test_directory_join.py tests/test_sales_workspace.py -q`。模拟界面沿用 `scripts/verify_sales_workspace_ui.py`、`scripts/verify_list_workflows_ui.py`、`scripts/verify_detail_workspace_ui.py` 和 `scripts/verify_directory_ui.py`。不调用真实服务，无需数据库迁移或更新手机助手。

2027-01-02 [跟进状态与触达渠道](docs/操作手册.md#跟进状态与触达渠道)按门店汇总历史收发、各渠道最近结果和待跟进时间。专项验证 `cd apps/api && uv run pytest tests/test_touch_progress.py tests/test_touch_filters.py tests/test_sales_workspace.py tests/test_mobile_thunderbird.py -q`。模拟界面 `uv run --project apps/api --extra maps-worker python scripts/verify_sales_workspace_ui.py`。先更新 API 再更新网页，无需迁移或更新手机助手，不自动发送。
