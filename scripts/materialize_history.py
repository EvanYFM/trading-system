"""把部署仓的历史快照复制回本地，供离线预览历史日期。

默认构建是只读穿透（历史从部署仓补读、不落盘），所以本地 data/snapshots 只有当期一份。
本地打开站点翻历史时会 404；需要时跑 `make history-local` 把全量取回来。
用完可再删掉，不影响线上。
"""
import pathlib
import re
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from build_research_dashboard import ROOT, SNAPSHOT_DIR, resolve_deploy_snapshots  # noqa: E402


def main() -> int:
    deployed = resolve_deploy_snapshots()
    if deployed is None:
        print("未找到部署仓快照目录（可设 PUBLIC_REPO_DIR 指定）")
        return 1
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    copied = 0
    for path in deployed.glob("*.json"):
        if not re.fullmatch(r"\d{8}", path.stem):
            continue
        target = SNAPSHOT_DIR / path.name
        if target.exists():
            continue
        shutil.copy2(path, target)
        copied += 1
    total = sum(1 for _ in SNAPSHOT_DIR.glob("*.json"))
    print(f"从 {deployed} 复制 {copied} 份到 {SNAPSHOT_DIR}")
    print(f"本地现有 {total} 份，约 {sum(p.stat().st_size for p in SNAPSHOT_DIR.glob('*.json')) / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
