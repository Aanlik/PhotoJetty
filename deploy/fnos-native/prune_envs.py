"""List unused slots, or remove one after stopping the package for maintenance."""
import argparse
from pathlib import Path
import pwd
import re
import shutil
import subprocess


SLOT = re.compile(r"env\.[A-Za-z0-9]{8}")


def selection(payload: Path) -> str:
    result = subprocess.run(
        ["/bin/bash", str(Path(__file__).resolve().with_name("runtime_path.sh")),
         "--slot", str(payload.resolve(strict=True))],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise ValueError(f"缺少有效的环境记录：{payload / '.pj-python-env'}")
    return result.stdout.removesuffix("\n")


def candidates(state: Path, app: Path, rollback_apps: list[Path]) -> list[Path]:
    slots = state.resolve(strict=True) / "python-envs"
    if slots.is_symlink() or not slots.is_dir():
        raise ValueError(f"环境目录不存在或不是普通目录：{slots}")
    keep = {selection(payload) for payload in (app, *rollback_apps)}
    return sorted(
        entry for entry in slots.iterdir()
        if SLOT.fullmatch(entry.name) and entry.name not in keep
        and not entry.is_symlink() and entry.is_dir()
    )


def prune(state: Path, app: Path, rollback_apps: list[Path], slot: str, account: str) -> None:
    try:
        owner = pwd.getpwnam(account).pw_uid
    except KeyError as exc:
        raise ValueError(f"找不到应用账号：{account}") from exc
    if owner == 0:
        raise ValueError("应用账号不能是 root。")
    eligible = {entry.name: entry for entry in candidates(state, app, rollback_apps)}
    if slot not in eligible:
        raise ValueError(f"环境不存在、仍被引用或不允许清理：{slot}")
    current = state / "python-envs" / selection(app)
    marker = app / ".pj-python-env"
    if (current.is_symlink() or not current.is_dir()
            or any(path.stat().st_uid != owner for path in (marker, current, eligible[slot]))):
        raise ValueError("环境或记录的归属与指定应用账号不一致；未清理任何环境。")
    # A stranded task may have no PID file. Check the actual package account.
    check = subprocess.run(["pgrep", "-u", str(owner)], stdout=subprocess.DEVNULL)
    if check.returncode != 1:
        raise ValueError("无法确认应用及备份进程已停止；未清理任何环境。")
    if eligible[slot] not in candidates(state, app, rollback_apps):
        raise ValueError(f"环境已变更或仍被引用：{slot}")
    shutil.rmtree(eligible[slot])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--app", required=True, type=Path)
    rollback = parser.add_mutually_exclusive_group(required=True)
    rollback.add_argument("--rollback-app", action="append", type=Path)
    rollback.add_argument("--no-rollback-apps", action="store_true")
    parser.add_argument("--remove", metavar="SLOT", help="仅删除指定槽；省略则只列出")
    parser.add_argument("--account", help="飞牛实际的应用运行账号；删除时必填")
    args = parser.parse_args()
    if args.remove and not args.account:
        parser.error("--remove 需要同时指定 --account")
    try:
        rollback_apps = args.rollback_app or []
        if args.remove:
            prune(args.state, args.app, rollback_apps, args.remove, args.account)
            print(f"已清理：{args.remove}")
        else:
            for entry in candidates(args.state, args.app, rollback_apps):
                print(entry.name)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
