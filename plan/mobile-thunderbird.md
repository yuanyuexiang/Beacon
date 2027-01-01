# 手机邮件切换到 Thunderbird

2027-01-01 · 手机助手 1.0.11，构建号 14，协议 8。升级前的 Gmail 操作和历史记录见[手机助手 1.0.10](mobile-gmail.md)。

## 销售人员的操作

在「销售线索」或「客户沟通」选择已有邮箱，编辑主题和正文，选择手机执行和已安装 Thunderbird 的本人手机。预览中显示 **Thunderbird · 执行手机 · 当前账号 · 收件人 · 完整内容**。网页确认一次，助手在对应手机的 Thunderbird 内核对并尝试发送一次，结果回到原会话。无需在网页另绑邮箱，也不再把预填当作完成。

「我的手机」和助手「设备」把 Thunderbird 与其他应用并列，显示应用安装情况。能打开写信页不代表已登录。实际发件地址只在手机上核对。多账号时先在应用中选定工作身份，助手不代切账号。请关闭客户端自动签名和自动抄送，避免修改已确认的原文和收件人。身份无法辨认或在核对期间发生变化时停止。保留草稿和其他渠道的使用，不自动改走 Gmail App、Gmail 接口或人工任务。

## 已知事实和待验证项

- Android 从 API 34 起可以对普通无障碍服务隐藏标为敏感的节点。是否可用取决于当前应用页面和服务实际可见的内容。见 [Android 敏感节点说明](https://developer.android.com/reference/androidx/core/view/accessibility/AccessibilityNodeInfoCompat#setAccessibilityDataSensitive(boolean))。上轮小米上的 Gmail 实测见[记录](mobile-gmail.md)。
- [Thunderbird Android 官方项目](https://github.com/thunderbird/thunderbird-android)列出稳定版包名 `net.thunderbird.android`。[外部写信入口](https://github.com/thunderbird/thunderbird-android/blob/fb74f0127de26d34b8ce0ea5897ed500ec32c389/legacy/ui/legacy/src/main/java/com/fsck/k9/ui/compose/IntentDataMapper.kt#L16-L42)支持 `ACTION_SENDTO`。优先使用限定包名的 [Android 邮件 Intent](https://developer.android.com/guide/components/intents-common#Email)，收件地址只传一次，主题与正文分开传入，核对实际显示值。
- 官方源码的[写信页](https://github.com/thunderbird/thunderbird-android/blob/fb74f0127de26d34b8ce0ea5897ed500ec32c389/legacy/ui/legacy/src/main/java/com/fsck/k9/activity/MessageCompose.java#L1914-L1920)启动异步发送后关闭窗口。[发送逻辑](https://github.com/thunderbird/thunderbird-android/blob/fb74f0127de26d34b8ce0ea5897ed500ec32c389/legacy/core/src/main/java/com/fsck/k9/controller/MessagingController.kt#L1474-L1496)先写发件箱，再处理待发邮件。窗口关闭无法证明发送成功。
- 本轮小米 14 Pro 使用 Android 17 和 Thunderbird 26.1（36）。用虚构地址和 USB 测试工具验证了加号地址、中文多行正文以及发送按钮，错址被拦截。该测试没有发送邮件，不能替代正式助手验收。

## 第一轮 · 小米验证，默认禁止点击发送

1. 确认客户端包名、版本、普通无障碍服务绑定状态与手机配对。复用已有证据，仅补测缺项。USB 用于安装和检查，退出可能影响普通无障碍服务的 UI 自动化会话。
2. 在隔离任务中用虚构地址和固定文本打开一封新邮件。仅用正式助手同等权限读取本次写信窗口。检查发件身份、唯一收件地址、抄送和密送、主题、完整正文、签名、附件和发送按钮。诊断只输出状态及数量，不截图、读取收件箱或保存正文。
3. 覆盖多账号、自动签名、换行和中文、加号地址、旧草稿、锁屏和切换应用。核对不了必要字段、打开了旧窗口或存在额外内容时停止，不能按坐标猜测或修改系统保护。用本地样例先验证发送结果分类。

**通过条件**　无 USB 界面代操作时，助手可独立识别本次写信页，全部异常样例均不会点击发送。写信页可用和发送结果可验证分别记录。首轮不创建真实客户任务。

## 第二轮 · 接入原有队列和工作台

| 范围 | 实现 | 必验结果 |
| --- | --- | --- |
| 业务与协议 | 保留销售渠道 `email`、执行方式 `mobile` 和动作 `send_email`。仅新手机执行快照使用 `channel=thunderbird`、`engine=thunderbird-app-v1`、`protocol=8`。复用设备能力及任务快照字段。 | 旧 Gmail 限制只对 Gmail 有效。未安装时无法选用，写信控件不可读时不点击发送。协议 8 不进入旧版绑定或社媒分支。 |
| [手机执行器](../apps/mobile-agent/modules/beacon-executor/android/src/main/java/com/beacon/executor/PhoneService.kt) | 更新包可见性和无障碍应用范围，新增 Thunderbird 专用写信、核对与回执处理。保留领取、点击前持久记录、结果补传和重启恢复。前后台心跳同步上报能力。 | 一次确认最多点击一次。只有目标应用、本次窗口、身份及内容一致才可点击。禁用邮件截图、通用 AI 导航和社媒通知读取。 |
| [后端](../apps/api/app/modules/mobile/routes.py) | 在[快照和防重](../apps/api/app/modules/mobile/mail.py)、[确认](../apps/api/app/modules/sales/sendflow.py)、领取、发送前复查及[结果校验](../apps/api/app/modules/mobile/settlement.py)统一识别手机邮件。后端按设备和应用复核，手机在本次写信时核对发件身份是否稳定。 | 保留门店可见权限、本人设备、拒收和逐条确认。相同收件人和正文的在途、结果未知邮件跨新旧客户端和原接口防重。无效邮件不阻塞社媒任务。 |
| [网页编辑器](../apps/web/src/components/MessageComposer.tsx)与[手机助手](../apps/mobile-agent/App.tsx) | 同步更新单家、批量准备、会话、设备、执行详情、历史回填及帮助文字。以任务原始快照展示实际应用和状态。 | 无额外发信许可步骤。草稿可继续编辑。旧版预填、待核对和迟到回执保留原义。其他渠道与独立 Gmail 服务继续使用原规则。 |

**升级和回退**　先让后端兼容新旧协议，再更新网页和手机。在升级手机时使未开始的旧邮件确认失效，保留原文供重新预览。已开始的任务按原快照核对，不重放。未升级的其他设备不被改写。回退时停止创建新 Thunderbird 任务，先处理在途和未知结果，保留数据及配对。

## 第三轮 · 回归、授权实发与发布

| 实际观察 | 回填与处理 |
| --- | --- |
| 点击前发现错址、账号变化、额外签名、附件或控件不可读 | 提示具体原因，明确未点击，保留草稿。 |
| 已尝试点击，只观察到窗口关闭、离线、异常退出或超时 | 转入待核对。不能据此认定已提交、标记成功或自动重发。 |
| 可与本次任务唯一对应的发送成功回执 | 标记「已发送」，不推断收件人已读或已送达。结果上传失败只补传回执。 |
| 有本次邮件进入发件箱的明确证据，暂无成功回执 | 保留核对入口，核对已发送或收件结果后再记录。 |

- 自动化覆盖后端协议与防重、网页和手机规则、Android 原生核对和中断恢复。复用[编辑器](../scripts/verify_simple_send_ui.py)、[会话](../scripts/verify_customer_conversations_ui.py)、[设备](../scripts/verify_mobile_ui.py)模拟回归。对照旧 Gmail 记录、混合设备和其他社媒。
- 正式包核对签名、版本、架构和校验和，保留在 `data/releases/`。在小米验证保留配对覆盖升级、连接恢复和普通助手执行。
- 端到端验收需覆盖网页确认、普通助手执行、Thunderbird 的真实结果与工作台回填。本次授权在云端新建「Beacon 内部测试」，保留回填结果，仅向指定邮箱发送一封指定原文。其他邮件不在授权范围内。
