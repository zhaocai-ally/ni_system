# -*- coding: utf-8 -*-
"""月度全量备份：复用 archive.build_manifest('full', True)，生成固定名 zip，
本月原子覆盖上月，backups/ 内只保留一份压缩包。供 monthly_backup.bat 调用。

注：archive.build_manifest 在 Windows 上生成反斜杠相对路径，而 zipfile 写入时
会规范为正斜杠，导致 archive.verify_zip 的路径比对失败。本脚本在打包前把
manifest 的 path 统一为正斜杠，保证 zip 内条目与清单一致、可逐项 sha256 校验；
不改 archive.py 及全局 data/manifest.json。
"""
import json
import os
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import archive as AR  # noqa: E402

NAME = "期货风控备份-月度全量.zip"


def main():
    out_dir = os.path.join(ROOT, "backups")
    os.makedirs(out_dir, exist_ok=True)
    final = os.path.join(out_dir, NAME)
    tmp = final + ".tmp"

    m = AR.build_manifest("full", True)
    if not m["files"]:
        print("  ✕ 月度备份失败：没有任何数据文件可打包")
        return 1
    for it in m["files"]:
        it["path"] = it["path"].replace("\\", "/")

    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for it in m["files"]:
                z.write(AR._full_path(it["path"]), it["path"])
            z.writestr("manifest.json", json.dumps(m, ensure_ascii=False, indent=1))
            z.writestr("README.txt", AR._readme(m))

        # Syncthing / 索引程序可能短暂占用目标文件，短暂重试即可
        replaced = False
        for attempt in range(6):
            try:
                os.replace(tmp, final)
                replaced = True
                break
            except PermissionError:
                if attempt < 5:
                    time.sleep(0.6)
        if not replaced:
            print("  ✕ 月度备份失败：目标压缩包被其他程序占用，无法覆盖")
            print("    （可能需暂时暂停 Syncthing 同步后重跑）")
            return 1

        v = AR.verify_zip(final)
        if not v.get("ok"):
            print("  ✕ 月度备份校验失败：%s" % v.get("msg"))
            print("    已校验 %s/%s，损坏 %s，缺失 %s"
                  % (v.get("verified"), v.get("total"),
                     (v.get("corrupted") or [])[:5], (v.get("missing") or [])[:5]))
            return 1
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass

    size_mb = os.path.getsize(final) / 1024 / 1024
    zips = [f for f in os.listdir(out_dir) if f.lower().endswith(".zip")]
    print("=" * 62)
    print("  月度全量备份 · 本月覆盖上月（仅保留一份压缩包）")
    print("-" * 62)
    print("  文件      %s" % final)
    print("  大小      %.2f MB" % size_mb)
    print("  生成时间  %s" % m["created"])
    print("  文件数    %d（关键数据 %d 项，历史行情 %d 文件 / %.2f MB）"
          % (len(m["files"]), m["critical_count"],
             m.get("history_count", 0), m.get("history_size", 0) / 1024 / 1024))
    print("  校验      ZIP 完整，sha256 逐项一致（%s/%s）"
          % (v.get("verified"), v.get("total")))
    print("  压缩包数  backups/ 内 %d 份：%s" % (len(zips), "、".join(zips)))
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
