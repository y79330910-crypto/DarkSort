from __future__ import annotations

import argparse
import sys
from pathlib import Path

from darksort.operations import OperationLog
from darksort.storage import default_data_dir


def data_directory(path: Path | None) -> Path:
    return (path or default_data_dir()).expanduser().resolve()


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if any(argument.split("=", 1)[0] == "--diagnostic-report" for argument in arguments):
        return export_report(arguments)
    try:
        from darksort.app import main as run_desktop
    except Exception as exc:
        capture_import_error(arguments, exc)
        raise
    return run_desktop(arguments)


def capture_import_error(arguments: list[str], error: Exception) -> None:
    try:
        parser = argparse.ArgumentParser(add_help=False, exit_on_error=False)
        parser.add_argument("--data-dir", type=Path)
        args, _ = parser.parse_known_args(arguments)
        path = data_directory(args.data_dir)
        path.mkdir(parents=True, exist_ok=True)
        OperationLog(path).failure("app.import", "startup", error, code="APP_IMPORT_FAILED")
    except Exception:
        pass


def export_report(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(description="在不打开 DarkSort 界面的情况下导出脱敏日志报告")
    parser.add_argument("--data-dir", type=Path, help="使用独立数据目录时指定该目录")
    parser.add_argument("--diagnostic-report", type=Path, required=True, metavar="文件")
    args = parser.parse_args(arguments)
    try:
        from darksort.log_diagnosis import (
            collect_diagnostics,
            render_diagnostics,
            write_diagnostics,
        )

        logs = OperationLog(data_directory(args.data_dir))
        report = render_diagnostics(collect_diagnostics(logs))
        write_diagnostics(args.diagnostic_report, report)
    except FileExistsError:
        if sys.stderr:
            print("报告文件已存在，请选择新文件名。", file=sys.stderr)
        return 1
    except Exception:
        if sys.stderr:
            print("无法导出报告，请检查数据目录和输出位置。", file=sys.stderr)
        return 1
    if sys.stdout:
        print("已导出 DarkSort 脱敏诊断报告。")
    return 0
