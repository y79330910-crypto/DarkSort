from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TextIO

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
        report_status(sys.stderr, "报告文件已存在，请选择新文件名。",
                      "The report already exists. Choose a new file name.")
        return 1
    except Exception:
        report_status(sys.stderr, "无法导出报告，请检查数据目录和输出位置。",
                      "Could not export the report. Check the data directory and output path.")
        return 1
    report_status(sys.stdout, "已导出 DarkSort 脱敏诊断报告。",
                  "Exported the redacted DarkSort diagnostic report.")
    return 0


def report_status(stream: TextIO | None, message: str, english: str) -> None:
    if stream is None:
        return
    if stream.encoding:
        try:
            message.encode(stream.encoding)
        except UnicodeEncodeError:
            message = english
    print(message, file=stream)
