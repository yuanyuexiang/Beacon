# Beacon 工作台五轮优化

2026-12-16 本地版本。当前操作见[操作手册](../docs/操作手册.md)、[客户沟通工作台](../docs/客户沟通工作台.md)与 [Gmail 邮件服务](../docs/Gmail邮件服务.md)。[决策记录](decisions.md)保留历史变化，[任务清单](tasks.md)单独跟踪商业验证与工程验收。

## 功能与边界

| 轮次 | 已实现 | 验收要点 |
| --- | --- | --- |
| 一 | 退订抑制、退信定位、重复提交、Gmail 对账与回复同步、批次删除保护 | 邮箱忽略大小写和首尾空格。退信只影响对应联系项，多个候选且无法定位时只记录事件。人工同键冲突返回 409。删除将波及发送中或未知的执行时阻止删除。 |
| 二 | 批量查询、索引、名单分页与变更检测 | 后端先按权限和筛选条件限定集合，再分页组装详情。勾选跨页保留，批量分配须明确选择范围。沟通页每 15 秒检查变更，未变化时跳过详情刷新，正常可见且空闲时每约两分钟完整刷新兜底。 |
| 三 | 今日工作、会话筛选、快捷短语、资料缺项和完善进度 | 待办按可见客户去重，卡片间允许重叠。预计时间按最近一块处理速度估算当前步骤。AI 用量只累计执行期间实际记录的调用，缺失时不估价。 |
| 四 | 手机结果复核、人工接管、过期清理及 Android 验证 | 冲突时撤回这次手机人工结算写入的发送标记，保留原结论与迟到报告。核实后再次结案，重复上报不重新打开。 |
| 五 | 拆分查询和结算模块，补充可选独立名单进程、回归与操作说明 | 默认运行方式保留。未更改线上 Compose、网关或发布配置。 |

## 运行与升级

- PostgreSQL 迁移从 `d185a0010001` 到 `d186a0010001`，仅新增十个普通索引。运行 `cd apps/api && uv run alembic upgrade head`。大表建索引可能阻塞写入，安排维护窗口。部署兼容性声明未放宽回滚范围。
- Gmail 独立服务的 SQLite 在打开审计库时创建 `request_attempts`。新请求在同一事务内绑定尝试编号，旧请求只按原记录中的明确编号和指纹对账。缺少关联时保留未知，禁止按相同文案猜测发送成功。更新时需同时更新 API 与 Gmail 服务。
- 名单处理默认随 API 启动。需要独立运行时，只在 API 进程设置 `BEACON_WORKFLOW_WORKER_ENABLED=false`，另用相同数据库、数据目录和模型配置启动 `cd apps/api && uv run python -m app.modules.leads.worker`。停止信号在当前工作块保存进度后生效。已显式入队的任务可恢复，失败任务仍需人工点重试。
- 手机清理在 API 启动时及以后每 30 分钟执行。未关联通知保留 3 天，已处理通知及已结束任务截图保留 30 天。过期通知不能通过旧链接再关联。测试库关闭定时线程，直接验证清理函数。
- 查询入口分别在 [activity.py](../apps/api/app/modules/sales/activity.py)、[overview.py](../apps/api/app/modules/sales/overview.py)、[inbox.py](../apps/api/app/modules/sales/inbox.py) 和 [desk.py](../apps/api/app/modules/sales/desk.py)。[settlement.py](../apps/api/app/modules/mobile/settlement.py) 处理手机结果与核对，[retention.py](../apps/api/app/modules/mobile/retention.py) 负责清理。

## 性能复测

本地 PostgreSQL 16 临时库，100 家虚构门店，每家一个联系人、一份内容、一个任务、一封邮件。计数从已识别操作者之后开始，包含业务查询，不包含 HTTP、鉴权和页面渲染。

| 场景 | 修改前 SQL 次数 | 最终 SQL 次数 |
| --- | ---: | ---: |
| 客户沟通 20 家 | 350 | 16 |
| 客户沟通 50 家 | 860 | 16 |
| 另有 40 家归档时显示 20 家 | 1,031 | 22 |
| 批次统计 100 家 | 701 | 9 |

最终版本增加了历史社媒会话关联的批量读取。变更检查只需一次查询。名单仍返回可见与匹配的 ID 集合，今日工作和按状态筛选需处理候选客户的会话数据。客户量增长时还应测量耗时、内存和响应大小。查询次数回归见 [test_communication.py](../apps/api/tests/test_communication.py)。

## 本地验收范围

- API 全量 862 项通过，包含 18 项安装包测试。Gmail 独立服务 30 项、Web 49 项、Android 执行器 57 项、部署 20 项通过。后端格式、静态检查、Web 生产构建、手机端类型检查与导出、部署配置校验及 actionlint 通过。Web 详情页仍有两处原有图片标签警告，Gmail 测试客户端有一条依赖弃用提示。
- 临时数据库完成迁移升级与降级。独立名单进程在空测试库轮询两次后，收到 SIGTERM 正常退出。

- Web 使用生产构建与本机 Chrome，所有业务请求均模拟。3000 端口运行 `verify_lead_list_ui.py`、`verify_list_workflows_ui.py`、`verify_assignment_ui.py`，3001 端口运行 `verify_customer_conversations_ui.py`、`verify_mobile_channels_ui.py`。脚本均位于 `scripts/`，截图保存在受控目录 `data/devchecks/`。
- Android Release 含 arm64-v8a、armeabi-v7a、x86 和 x86_64。已检查签名、包名及临时库上传下载流程。测试手机 Android 17，原有 Beacon 1.0.0，通知读取已授权，无障碍服务未开启。仅通过系统包管理器检查入口和虚构链接，未启动渠道应用、修改权限或替换安装包。
- WhatsApp、Facebook、Instagram、LinkedIn、YouTube、X 可解析入口与测试链接。未解析到 Messenger 和受支持的两个 TikTok 包入口。登录、控件匹配、真实消息收发、通知回填和新 APK 实机运行均未验收。没有触达客户、推送代码或部署服务器。
