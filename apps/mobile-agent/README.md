# Beacon 手机助手（多渠道开发版）

React Native + Expo SDK 58。手机助手通过本人手机上的 WhatsApp、Facebook、Instagram、Thunderbird 等 App 执行网页已确认的任务。

## 当前实现

- 网页创建短时单次二维码／6 位备用码，手机扫码核对服务器和账号后确认；Android Keystore 加密设备凭据。
- 手机检查已安装应用、无障碍和解锁状态；FB 等直接使用官方 App 当前登录账号，无需手工填写。WhatsApp 本方号码用于本人会话识别。
- 点「开始工作」后，助手逐条领取网页已确认的任务。手机邮件使用 Thunderbird，操作和验收范围见[手机邮件](#手机邮件)。
- 本地 SQLite 先记录、后点击；结果先落盘、再上传；中断恢复仅回填，不重复发送。
- WhatsApp 仅在标题显示目标号码或可明确识别「给自己发消息」时自动操作。仅凭昵称无法核对目标时转人工。
- WhatsApp 发送后须观察到新增文字及已发送／送达／已读状态。Thunderbird 记录本次发送操作和写信窗口关闭结果，不打开已发送邮件。
- 网页可查询执行进度、停止待发任务、核对未知结果。失败记录保留，手机邮件不会自动切换其他执行方式。

<details>
<summary>协议 1、2 的社媒执行与早期实测记录</summary>

2026-11-06：增加协议 v2 分平台账号及安装检查，Facebook／Messenger、Instagram、LinkedIn、TikTok、YouTube、X 目标入口、语义私信适配和人工接管。现有 WhatsApp v1 兼容。连接邀请、InMail、YouTube 联系发现交给用户处理；消息请求单独记录“请求已提交”，不计为私信已发送。

回复支持当前会话可识别入站候选或手动粘贴，由用户确认回填并去重；不支持自动巡检回复、多设备调度和无人值守常驻。通用语义控件尚未在其余真实社媒上验收，无法核对用户名、输入框或回执时转人工。开发与验收状态见 [多渠道实施计划](../../plan/mobile-multichannel.md)。本轮按用户要求仅模拟验证，不安装或执行真实平台测试。

2026-11-05：独立 APK 已在 Xiaomi 14 Pro（Android 16）完成本人 WhatsApp 会话单条发送和真实后台回填。陌生号码跳转曾出现 WhatsApp“无法连接”，不属于已通过范围。执行器可进入唯一匹配的近期号码会话或明确标注“你”的本人会话，进入后仍核对目标；不会凭普通昵称认定联系人。

</details>

## 开发和构建

根目录运行 `pnpm install --frozen-lockfile`。使用 Android SDK 37（平台包 `platforms;android-37.0`、Build Tools 37.0.0）、NDK 27.1.12297006、JDK 17 和 Android 11+ 设备。编译 SDK 37，运行目标 SDK 36：

```sh
pnpm --filter beacon-mobile typecheck
pnpm --filter beacon-mobile lint
pnpm --filter beacon-mobile export
pnpm --filter beacon-mobile exec expo prebuild --platform android
pnpm --filter beacon-mobile android
```

原生服务来自 `modules/beacon-executor/`，Expo autolinking 自动发现；原生更改需重建 APK。Expo Go 无法运行此模块。开发安装后可用 `pnpm --filter beacon-mobile start` 启动 Metro；正式分发使用下方的通用 Release APK。

## Android 正式签名

当前源码版本为 **1.0.13，构建号 16，协议 8**。正式构建沿用 1.0.1 的签名证书。更新时同步 `app.json` 的 `expo.version`、`expo.android.versionCode` 和 `package.json` 的版本。前台展示及心跳读取应用配置，后台服务读取已安装应用的版本。

先更新支持协议 8 的后端和网页。暂停手机领取，等当前任务完成并补传记录后，用同签名 APK 覆盖升级。升级后核对原配对、版本、无障碍服务连接、Thunderbird 工作账号和网页设备状态。协议 4 至 7 的 Gmail 任务不会转交 Thunderbird。已开始的任务按原记录核对，结果不明时切勿补发。尚未开始的旧邮件如仍需发送，请先核实原任务，再在网页重新预览确认。

- 生成目录 `android/` 不提交。Expo 插件 [withReleaseSigning.js](plugins/withReleaseSigning.js) 在 prebuild 时移除 Release 的模板调试签名并应用 [签名配置](plugins/android-release.gradle)。缺少正式密钥或口令时 Release 构建失败。
- 本机 PKCS#12 密钥库为 `~/.config/beacon/android-release/beacon-release.p12`，别名为 `beacon-release`。macOS 钥匙串中的服务为 `com.beacon.mobile.android.release`，账户同别名。其他受控构建环境可通过 `BEACON_ANDROID_STORE_PASSWORD` 提供口令。密钥库与口令须分别安全备份，后续更新复用同一证书。不要将密钥或口令放进项目、日志或安装包。
- 在仓库根目录运行下列命令。保留四种默认架构。签名验证使用 Android SDK Build Tools 的 `apksigner`，确认签名摘要与已登记的正式证书一致。

```sh
pnpm --filter beacon-mobile exec expo prebuild --platform android --no-install
cd apps/mobile-agent/android
./gradlew --no-configuration-cache :beacon-executor:testDebugUnitTest :app:assembleRelease
apksigner verify --verbose --print-certs app/build/outputs/apk/release/app-release.apk
```

2026-12-16 正式证书 SHA-256 为 `036bccb24ab07939f3f23624dcf9ac8842f7ede795deda2454e699ab564984c9`。APK 文件摘要随构建改变。工作台允许已登记的 1.0.0 开发证书一次性切换到该正式证书，须由管理员[核对并确认发布](../../docs/操作手册.md#首次切换正式签名)。旧签名手机无法直接覆盖安装，先处理未结算任务及未同步回复，再卸载重装并重新配对。Android 已禁止系统备份设备凭据和执行日志。

### 安装包大小与设备架构

默认生成四架构通用 APK。Expo 配置启用原生库与 JS 包压缩、R8 和资源裁剪，Release 构建同时压缩 DEX。当前网页只分发一个版本，机型不确定时选通用包。安装后系统会解压匹配的原生库，包体大小不能当作安装后的占用。

需要单独交付 ARM 设备时，在上方 Gradle 构建命令中追加相应参数。每次构建会写入同一输出路径，先按架构另存上一份文件。

| 目标 | Gradle 追加参数 | 体积检查参数 |
| --- | --- | --- |
| 通用，默认发布 | 无 | `--expect universal` |
| 32 位和 64 位 ARM | `-PreactNativeArchitectures=armeabi-v7a,arm64-v8a` | `--expect arm` |
| 仅 64 位 ARM | `-PreactNativeArchitectures=arm64-v8a` | `--expect arm64` |

在仓库根目录核对目标架构和包内各类文件占用。可传多份 APK 比较大小。脚本不负责签名验证，上方 `apksigner` 检查保留。

```sh
python3 scripts/inspect_mobile_apk.py --expect universal apps/mobile-agent/android/app/build/outputs/apk/release/app-release.apk
```

已授权的连接设备可用 `adb shell getprop ro.product.cpu.abilist` 查看支持的架构。仅当结果包含 `arm64-v8a` 时使用 ARM64 专用包。详见[测量结果与实机验收](../../plan/mobile-apk-size.md)。

## 手机邮件

手机助手从 1.0.11 起在「设备 → 渠道账号」将 Thunderbird 与社媒 App 并列。选择「管理全部」可检查是否安装。使用 Thunderbird 当前账号，无需在助手另绑邮箱或授权公共 Gmail 接口。助手不会代切账号。

1. 在本人手机上安装 Android 版 Thunderbird（`net.thunderbird.android`），选择工作账号。**关闭客户端自动签名、自动抄送和自动密送。** 网页正文中已包含的署名请保留，客户端再添一份会导致检查失败。
2. 保持手机解锁、在线且无障碍服务已连接。在助手「任务」点「开始工作」。在网页选择邮箱、「手机邮件」和执行手机，点「预览手机触达」，核对 Thunderbird、手机、收件人、主题和完整正文。勾选后点「确认并交给手机」。
3. 助手核对本次写信窗口中的发件地址有效且前后一致、唯一收件地址、空抄送和密送、主题和正文。发现额外签名、附件、账号变化或无法读清必要字段时停止。检查通过后最多点击一次发送。
4. 在助手「记录」或网页「客户沟通 → 手机执行／查看结果」查看结果。展开「Thunderbird 执行详情」可查看本次回执。

### Thunderbird 发送结果

| 回填结果 | 如何处理 |
| --- | --- |
| 已提交发送 | 助手已点击发送，原写信窗口正常关闭，未观察到错误。任务完成，可以继续下一条，无需人工登记。邮件可能仍在发件箱，提交不证明邮件服务器已接受或对方已收到。 |
| 发送失败 | Thunderbird 明确提示失败。请先检查手机上的失败原因和原邮件，助手不会自动重发。 |
| 需要检查 | 写信页仍未关闭，检查手机上的提示和当前邮件，避免重复点击。 |
| 发送结果待核对 | 观察到撤销、主动关闭、执行中断或无法确认正常关窗。请对照原发件账号的已发送、发件箱和草稿，核实后再登记。 |

新版不会进入「已发送」文件夹或打开邮件。历史「已发送」保留应用提示、自动核对或人工登记的原有依据。 1.0.13 的四种回执依次为 `thunderbird_submitted`、`thunderbird_send_failed`、`thunderbird_compose_open`、`thunderbird_interrupted`。断网时只补传已保存的结果，不重新点击。

协议 8 使用 `channel=thunderbird`、`engine=thunderbird-app-v1`、`action=send_email`、`sender_mode=current_app`。设备通过 `installed` 报告应用安装状态。手机邮件不上传执行截图、不使用社媒 AI 导航，也不读取邮件回复通知。回复请到实际邮箱查看，回网页「记录回复」。

**验收范围**　以上为 1.0.13 的操作说明。实测范围见[手机邮件切换计划](../../plan/mobile-thunderbird.md)，升级及核对见[操作手册](../../docs/操作手册.md#手机邮件)。

<details>
<summary>1.0.10（构建号 13，协议 7）旧版 Gmail 自动执行</summary>

## 手机 Gmail

**这台手机不支持 Gmail 自动发送**　出现这条提示时，系统保护了 Gmail 写信页，助手无法核对收件人和邮件内容。可以保留草稿。系统不会把邮件交给这台手机，不会自动切换邮箱、调用公共接口或改成预填。其他手机渠道仍可使用。见[实机记录](../../plan/mobile-gmail.md)。

**支持的设备在网页确认后自动发送。** 使用本人绑定的手机，发件账号取自手机 Gmail 当前登录状态。助手不读取或绑定发件地址，也不会自动切换账号。开始工作前，请先在 Gmail 选好工作邮箱。

1. 在助手「任务」页点「开始工作」，保持手机解锁、在线且无障碍服务已连接。
2. 在网页选择「手机 Gmail」和对应设备，预览并核对唯一收件人、主题和完整正文。确认发送后，助手会打开 Gmail 写信页，检查收件人、空抄送和密送、主题、正文及发送按钮。检查通过后，助手最多点击一次发送。
3. 在助手「记录」或网页「客户沟通」查看结果。收到明确成功提示才记录「已发送」。若显示「结果待核对」，检查 Gmail 的已发送、发件箱和草稿，再到网页「我的手机」登记结果。仍在排队或无法确定时保留待核对，切勿重发。

已回填的待核对记录（包括旧版预填邮件）不暂停协议 7 的其他任务。相同收件人和相同正文的在途、待核对邮件仍受防重检查。Gmail 任务不上传截图，不自动收集邮箱回复。回复请在 Gmail 查看。

**验收范围**　以上为协议 7 的实现和操作步骤。正式助手在目标手机上从网页确认到自动发送、回填的完整流程仍待验收。USB 工具能读取控件、旧版能打开写信页或人工实发成功，均不能证明新版自动发送可用。参见[协议与验收计划](../../plan/mobile-gmail.md)和[操作手册](../../docs/操作手册.md#手机-gmail-发信)。

</details>

<details>
<summary>1.0.9（构建号 10，协议 6）旧版预填流程</summary>

协议 6 通过本人绑定的设备领取确认过的单封邮件。选好工作邮箱后，在网页点「交给手机预填」。助手通过最终检查后暂停领取，用 `ACTION_SENDTO` 打开 `com.google.android.gm`。收件人、主题和正文走独立参数，使用新文档窗口，避免唤起旧草稿。用户在 Gmail 核对并手动点击发送。

助手不读取 Gmail 写信控件，不自动点击发送，不采集 Gmail 截图或通知。请求交接后记录 `unknown` 和 `gmail_draft_opened`，只表明已发起写信请求。中断恢复仅补传结果。本人核实并在网页记录结果后，回手机点「继续工作」。同一设备后续邮件须等待核对，其他渠道可以继续。操作见[操作手册](../../docs/操作手册.md#手机-gmail-发信)。

</details>

## 手机执行中断与结果核对

1.0.4 配合新版服务器使用时，手机可以在有待核对消息的情况下继续工作。任务页单独列出待核对数量。手动暂停、锁屏及权限检查仍然有效。

- **消息待核对**。结果已上传，自动执行可继续领取其他已确认的任务。原消息不重发。可稍后到网页“我的手机”逐条核实并记录结果。
- **上次执行尚未回填**。点“恢复并回填中断记录”，只上传本机记录，不重复发送。若任务仍在自动执行中，手机会自行重试回填。
- **上一条任务尚未结束**。同一台手机每次只操作一条消息。等当前执行返回，或等领取满 5 分钟后再继续。超时的消息仍保留在核对列表。

旧服务器可能仍要求先核对，单独安装新版 App 无法更改旧服务器的领取规则。详见[中断恢复操作](../../docs/操作手册.md#手机执行中断后如何恢复)。

## 连接本机 Beacon

后端先执行 `cd apps/api && uv run alembic upgrade head`。网页“设置 → 手机执行”点击“绑定新手机”，手机“设备与账号 → 扫码配对”，首次允许相机，扫描后核对服务器和绑定账号，点击“确认绑定”。相机被拒绝时可打开系统权限设置或选择手动配对。二维码 5 分钟有效、只能使用一次，刷新使旧码失效。云端自动使用当前 HTTPS 根地址。

USB 本地验证可执行 `adb reverse tcp:8000 tcp:8000`，二维码会自动填写 `http://127.0.0.1:8000`（手动入口仍可填写）；只允许此回环地址明文通信，其余地址要求 HTTPS。配对码从同一后端的网页生成。手机不接收模型 API Key 或社媒密码。

## 实机步骤

1. 安装来自可信工作台的 APK，打开「设备 → 运行权限」。在「无障碍设置」中找到「Beacon 手机执行」。服务可读取屏幕、截屏和模拟点按，核对权限及来源后自行决定是否开启。
    - 如果系统显示「由受限设置控制」，展开对应帮助，按需打开「Beacon 手机助手」的应用信息。找不到选项时查看系统弹窗的帮助或联系设备管理员。参见 [Android 受限设置说明](https://support.google.com/android/answer/12623953?hl=zh-Hans)。
    - 返回后助手自动刷新状态。「等待系统连接」表示开关已打开，暂时无需再次授权。「已连接」后回到任务页手动开始工作。查看权限说明、打开设置或返回本身不会启动任务。客户回复通知是可选项。
2. 绑定手机并核对本方账号。在任务页点击「开始工作」前，先确认网页中没有不应执行的已确认任务。
3. 在网页核对目标与完整内容后确认执行。自动工作期间手机可立即发送。实发验收只使用明确授权的测试账号、收件人和原文。
4. 查看“记录”和网页任务状态。锁屏、改目标、断网或进程结束后，不点击重复发送；先恢复回填，必要时人工核对。

首版不会清除第三方聊天里已有的草稿，不会解锁手机，不从私人聊天列表批量采集内容。

调试注意：Mobile MCP／UIAutomator 的 UiAutomation 会话可能压制普通无障碍服务。实测出现“系统已启用，但 Beacon 检测未连接”时，先退出该调试会话，再用 `adb shell dumpsys accessibility` 检查 Bound services 是否包含 Beacon。不能仅依据浮动图标判断服务已连接；实际执行期间不要同时运行会占用该通道的手机 UI 检查工具。

## 品牌素材

App 复用 `apps/web/public/brand/logo.png` 与 `banner.jpg`，移动端副本位于 `assets/brand/`，离线可展示。图标按原比例置于 1024 方形白底，标识宽 620，预留 Android 圆形裁切安全区；启动页使用 Expo SplashScreen 白底居中 logo（不人为延时），banner 仅作顶部低对比背景。Android 12+ 由系统控制启动页结构。

macOS 更新原图后运行 `sh scripts/prepare_mobile_brand.sh`，再执行 Expo prebuild 与 release APK 构建；修改图标或启动配置仅热更新 JS 不会生效。

App 各页面内容底部显示“© 当前年份 南京小当家文化咨询有限公司”，年份随设备日期自动更新。


### 回复通知

设备与账号 → 客户回复通知：选择渠道，给 **Beacon 手机助手** 开启系统“通知使用权”（不在系统列表找 Facebook）。默认未选择渠道；本轮先开 Facebook。网页“触达任务与回复 → 手机回复”关联首条通知；稳定 shortcut 会话后续入站通知自动回填，普通通知／无稳定标识继续人工确认。群聊／汇总／本方消息不自动记录，不自动打开应用或回复。

新消息通知不等于完整会话，静音／隐藏正文／系统后台限制可能漏收。手机保留加密待上传队列与重试；关闭清除本机待传，换账号先在网页解除通知会话关联。细节见 [实施计划](../../plan/mobile-notifications.md)。

### 2026-11-07 界面与导航

底部固定任务、记录、设备。顶部紧凑连接状态可打开诊断；账号与配对、权限和通知进入设备分组；版权位于关于页。记录点击展开完整消息、实际结果与回复回填，新增本机更新时间，旧记录不补造日期。任务计数来自后端队列和本机最近记录，不代表全平台今日统计。所有原执行确认保留。

新增检查 `pnpm --filter beacon-mobile lint`、`pnpm --filter beacon-mobile typecheck`；Expo Router 导航文件位于 `src/app/`，控制器复用 `App.tsx`，页面切换不重建任务执行状态。增加原生导航依赖后需执行 `pnpm --filter beacon-mobile exec expo prebuild --platform android --no-install` 并重新构建 APK。最低 Android 11（API 30）保持不变。

## 后台连接（2026-11-08）

连接平台后，Android `remoteMessaging` 前台服务维护跨设备消息会话，常驻通知提供“暂停执行”和“断开连接”。退出 Beacon 页面不再依赖 React Native 定时器保持在线；心跳正常间隔 15 秒，网络失败按 5／10／20／40／60 秒退避重连。通知正文不含客户消息或凭据。需允许 Beacon 显示通知，才能在通知栏操作。

平台连接与社媒执行分开：暂停执行仍可在线和接收回复通知；锁屏／熄屏时不领取任务，服务器保留队列，解锁并恢复新鲜心跳后继续。本机需先回填尚未上传的记录。已上传但结果未知的消息单独待核对，不自动重发，其他任务继续。系统重建连接服务后只恢复通信，自动执行需重新开启。主动断开后不重连，可在“设备 → 连接与配对”重新连接或切换平台。

“后台运行设置”打开本应用系统设置。小米／HyperOS 用户可允许自启动、后台运行，并将省电策略设为无限制；各机型入口不同。无需 VPN、USB 网络转发或长期 WakeLock。前台服务不能保证永不被系统终止：用户强行停止、省电限制和长时间 Doze 仍可能中断网络。深度休眠后先恢复心跳，再领取任务，不沿用旧的在线判断。首次安装／重启手机后请打开 App 检查状态。

实现依据：[Android 前台服务类型](https://developer.android.com/develop/background-work/services/fgs/service-types#remote-messaging)、[后台启动限制](https://developer.android.com/develop/background-work/services/fgs/restrictions-bg-start)。本用途是用户主动开启的跨设备消息任务连续性，不冒充 VPN 服务。

网络切换导致电脑 IP 改变时，在“设备 → 连接与配对 → 平台地址”填入新地址，点击“验证并更新地址”。先使用原设备凭据验证新地址，成功后才保存；保留配对、账号及回复监听配置，暂停执行。若实际换成另一套 Beacon 数据库，验证不通过，应使用“切换 Beacon 平台”重新配对。失败不覆盖旧地址。

2026-11-08 真机复验：Xiaomi 14 Pro 使用手机热点下电脑地址连接，无 ADB reverse 映射。旧设备记录已撤销，原凭据被拒绝；重新配对后 App 显示已连接，后台收到新心跳。退到桌面后心跳继续更新，系统报告连接服务 `isForeground=true`（通知 ID 1801）。本轮保持执行暂停、活动任务为 0，没有发送消息。此前已验证短时服务中断后恢复心跳；长时间 Doze、厂商清理及通知栏按钮仍需独立真机验收，不能据此承诺永久在线。

2026-11-08 无障碍诊断修正：原生状态分别返回系统授权 `accessibilityEnabled` 与实际连接 `accessibility`。已授权但未连接时提示等待系统恢复，不再一律要求开启权限；执行仍以真实服务连接为准。`onUnbind` 立即暂停并清理本实例，旧实例销毁不会清掉后来建立的新实例。真机发现 Mobile MCP 的 DeviceServer／UiAutomation 会压制其他无障碍服务：结束该检查进程后系统自动重新绑定 Beacon。验收 Beacon 无障碍时使用 ADB dumpsys／截图，避免重新启动该工具造成干扰。

### 2026-11-08 导航诊断版本

手机执行按观察→导航→检查变化继续；规则与 AI 共用重复动作检测。找不到入口时保留消息及最多 12 步诊断，网页“手机执行／查看结果”和手机历史记录均可查看。导航后的等待最多 4 秒，不对发送按钮自动重试。

升级顺序为 Beacon API → 新 APK（保留数据覆盖安装）。旧 APK 可继续连接新 API，新 APK 新增的反馈字段需要新 API。当前代码和自动化验证已完成，尚未安装本版到手机；平台真机验收表见 [开工地图](../../plan/mobile-execution-upgrade.md)。

### 任务页工作开关（2026-11-10）

任务页圆形按钮点击“开始工作”后检查连接与必需权限，通过后变绿并持续领取网页已确认任务；再次点击暂停领取，当前任务继续完成及回填。平台中断、锁屏或无障碍断连不显示绿色就绪。权限可在任务页直接处理，返回 App 自动刷新；回复通知权限可选，需在客户回复通知中选择监听渠道。最近结果可展开到记录页查看截图与具体原因。

明确未注册 WhatsApp、未开放私信或对方不接受消息时，本次处理结果为“已完成 · 不可联系”，回填原因／截图后继续队列；不会计入已发送。网络故障、账号需登录等仍需处理，发送结果未知仍需核对，不自动重发。

### 任务结束返回

手机先保存结果，再尝试回填和返回任务页。部分社媒任务会保留截图，手机邮件不截屏。上传失败会保留待同步记录，可在任务页恢复回填，不会重复发送。需要登录、人工处理或核对未知发送结果时保留目标页面。用户切换到其他应用、锁屏或密码输入页时不会抢占前台。Android 若限制自动返回，可点击「任务已处理」通知返回，需允许 Beacon 通知。真实执行自动返回仍待验收。

云端配对网络：Metro 固定 `EXPO_PUBLIC_USE_RN_FETCH=1`，使用 RN 网络层，避免 Expo58 替换全局 fetch 在当前实机 HTTPS 配对时出现取消超时。修改后须重建 APK。二维码切换手动输入会沿用二维码的服务器地址；配对请求不自动重试。
