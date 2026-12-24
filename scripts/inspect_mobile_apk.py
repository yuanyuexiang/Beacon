"""Compare local APK download sizes by component, without extracting or installing anything."""

from __future__ import annotations

import argparse
import zipfile
from collections import Counter
from pathlib import Path

ABIS = {
    "arm64": {"arm64-v8a"},
    "arm": {"armeabi-v7a", "arm64-v8a"},
    "universal": {"armeabi-v7a", "arm64-v8a", "x86", "x86_64"},
}


def inspect_apk(path: Path, expected: str | None = None) -> None:
    total = path.stat().st_size
    groups: Counter[str] = Counter()
    architectures: Counter[str] = Counter()
    libraries: Counter[str] = Counter()
    with zipfile.ZipFile(path) as apk:
        for entry in apk.infolist():
            name = entry.filename
            size = entry.compress_size
            if name.startswith("lib/") and name.endswith(".so") and name.count("/") == 2:
                _, abi, lib = name.split("/")
                architectures[abi] += size
                libraries[lib] += size
                groups["原生库"] += size
            elif name.startswith("classes") and name.endswith(".dex"):
                groups["DEX"] += size
            elif name == "assets/index.android.bundle":
                groups["JS 包"] += size
            elif name == "resources.arsc" or name.startswith("res/"):
                groups["资源"] += size
            elif name.startswith("assets/"):
                groups["其他资产"] += size

    # Include ZIP headers, alignment, the APK signing block and any other entries.
    groups["其余"] = total - sum(groups.values())
    print(f"{path.name}  {total:,} 字节  {total / 2**20:.2f} MiB")
    for label, items in (("组成", groups), ("架构", architectures), ("最大的原生库（各架构合计）", libraries)):
        limit = 5 if items is libraries else None
        print(f"  {label}  " + "  ".join(f"{k} {v / 2**20:.2f}" for k, v in items.most_common(limit)))
    if expected and set(architectures) != ABIS[expected]:
        raise ValueError(f"{path.name} 架构与 {expected} 不符，预期 {sorted(ABIS[expected])}")


def main() -> None:
    parser = argparse.ArgumentParser(description="按包内实际压缩大小统计 Beacon APK，单位 MiB")
    parser.add_argument("apks", nargs="+", type=Path)
    parser.add_argument("--expect", choices=ABIS, help="核对所有输入文件的目标架构")
    args = parser.parse_args()
    for path in args.apks:
        try:
            inspect_apk(path, args.expect)
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            parser.error(str(exc))


if __name__ == "__main__":
    main()
