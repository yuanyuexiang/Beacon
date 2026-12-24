# 手机助手 APK 体积分析

2026-12-24 本地测量。对照包为 1.0.4（构建号 5），候选包为 1.0.5（构建号 6）。全部为独立安装的正式签名 APK。表内按文件实际字节数除以 1,048,576，沿用[下载页面](../apps/web/src/components/MobileAppDownloads.tsx)的换算口径。

## 选哪一个文件

| 版本及文件 | 大小（MiB） | 相对原版减少 | 使用场景 |
| --- | ---: | ---: | --- |
| 1.0.4 通用对照 | 112.84 | — | 保留用于比较 |
| 1.0.4 仅压缩原生库的试包 | 49.63 | 56.0% | 对照实验，未作为新版本分发 |
| 1.0.5 通用 `Beacon-1.0.5-6-release.apk` | 43.57 | 61.4% | **默认推荐**，保留四种架构，适合混合设备 |
| 1.0.5 双 ARM `Beacon-1.0.5-6-arm-release.apk` | 23.92 | 78.8% | 手机支持 armeabi-v7a 或 arm64-v8a |
| 1.0.5 ARM64 `Beacon-1.0.5-6-arm64-v8a-release.apk` | 16.10 | 85.7% | 已确认支持 arm64-v8a 的设备 |

截图中的 Xiaomi 14 Pro 可优先选 ARM64 版。该机型有[运行 Android AArch64 的公开实测记录](https://browser.geekbench.com/v7/cpu/1120162)，本次没有连接这台手机。

[工作台分发服务](../apps/api/app/modules/mobile/app_releases.py)只有一个当前版本，扫码下载时不会自动挑选架构。建议网页发布通用版。专用版适合直接交付已确认兼容的机群。三份文件属于同一版，选择一份即可。ARM 专用包不含 x86 或 x86_64 的原生库。

## 体积花在哪里

用 [APK 检查脚本](../scripts/inspect_mobile_apk.py) 读取 ZIP 中每个条目实际存储的字节数，将签名、对齐填充、目录等剩余开销单列。下表的各项按两位小数展示。

| 包内部分 | 1.0.4 通用 | 1.0.5 通用 | 1.0.5 ARM64 |
| --- | ---: | ---: | ---: |
| 原生库 | 98.85 | 36.49 | 9.03 |
| DEX | 7.52 | 3.23 | 3.23 |
| JS 包 | 2.05 | 0.87 | 0.87 |
| Android 资源和索引 | 2.39 | 1.82 | 1.82 |
| 其他资产 | 0.84 | 0.84 | 0.84 |
| 其余开销 | 1.19 | 0.31 | 0.30 |

原包的 108 个原生库均未压缩，合计占 87.6%。四份架构代码分别占 x86 27.93、x86_64 27.34、arm64-v8a 25.90、armeabi-v7a 17.68 MiB。其中 React Native 主库合计 25.58 MiB，扫码库 19.29 MiB，Hermes 10.20 MiB。原版已启用 R8 代码压缩。仅开启原生库压缩，下载文件就减少 63.21 MiB。其余优化在此基础上再减少约 6.06 MiB。通用包换成 ARM64 包还可少下载 27.47 MiB。

## 改动和取舍

- [Expo 配置](../apps/mobile-agent/app.json)启用 `useLegacyPackaging`、`enableBundleCompression` 和资源裁剪，保留 R8。[Release 构建脚本](../apps/mobile-agent/plugins/android-release.gradle)仅对正式版启用 DEX 压缩。参见 [Expo SDK 58 构建选项](https://docs.expo.dev/versions/v58.0.0/sdk/build-properties/)和 [Android DEX 打包说明](https://developer.android.com/reference/tools/gradle-api/8.1/com/android/build/api/dsl/DexPackaging)。
- 下载量与安装占用不同。Android 安装时会[提取匹配的原生库](https://developer.android.com/guide/topics/manifest/application-element#extractNativeLibs)。在 ARM64 设备上，这份原生库解压后约 25.90 MiB，且安装包仍会保留。缓存、编译产物和业务数据还会占用空间。JS 包压缩可能影响冷启动，未用实机量测。
- 保留二维码配对。对照本机 ML Kit 17.3.0 依赖，`libbarhopper_v3.so` 和三个模型均来自该库。在新版 ARM64 包中合计约 2.85 MiB。替换成[动态下载扫码模型](https://developers.google.com/ml-kit/vision/barcode-scanning/android)需要处理 Google Play 服务和首次下载，可能影响第一次配对，当前没有引入这个依赖。
- 维持工作台直接下载独立 APK 的方式。若未来要按机型自动选包，需要同时处理架构识别、下载入口、签名与回退。现有 [APK 校验](../apps/api/app/modules/mobile/apktools.py)不接受 AAB。

## 验证与边界

按[构建和检查说明](../apps/mobile-agent/README.md#安装包大小与设备架构)生成文件。运行下列命令可从本地 `data/releases/` 复核体积，目录中的安装包和校验文件不提交到仓库。

```sh
python3 scripts/inspect_mobile_apk.py data/releases/Beacon-1.0.4-5-release.apk data/releases/Beacon-1.0.5-6-*.apk
```

三份 APK 的 DEX、JS 包和资源索引解压后逐字节相同。通用包包含 108 个原生库，双 ARM 包包含 54 个，ARM64 包包含 27 个。各自保留的原生库解压后都与 1.0.4 对应文件相同。每份 APK 均通过 22 项分发测试，包含真实文件分段上传、签名迁移及下载校验。Android 原生 58 项测试通过。

安装包均使用 `com.beacon.mobile`，沿用正式证书，最低 Android API 30，目标 API 36。核对项目包括包名、版本、签名、架构、原生库清单、ZIP 对齐、权限、扫码模型、图标字体、品牌图片、无障碍服务、连接服务、通知监听及待核对功能的界面文本。分发测试使用隔离数据库与真实 APK，在本机运行，未发布。

实机验收建议先暂停执行，覆盖安装同签名旧版后检查配对、权限、扫码、通知、记录，以及首次和再次启动耗时。记录系统设置中的实际占用，分开看应用大小、数据和缓存。未在用户手机上安装，未向客户发消息。1.0.0 旧开发签名仍适用[首次换签流程](../docs/操作手册.md#首次切换正式签名)。
