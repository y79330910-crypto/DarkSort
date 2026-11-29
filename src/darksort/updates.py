from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from darksort import __version__
from darksort.storage import atomic_json, read_json

REPO = "https://github.com/y79330910-crypto/DarkSort"
RELEASES = REPO + "/releases/latest"
FEED = RELEASES + "/download/darksort-appcast.xml"
PROGRAM = "DarkSort.exe"
AREA = ".darksort-versions"
MANIFEST = "darksort-update.json"
MARKER = b"DarkSort program versions 1\n"
MAX_MANIFEST = 2 * 1024 * 1024
MAX_PAYLOAD = 512 * 1024 * 1024
VERSION = r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})"


def version_key(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or not re.fullmatch(VERSION, value):
        raise ValueError("更新包版本无效。")
    return tuple(map(int, value.split(".")))


def is_redirected(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def program_root(executable: Path) -> Path:
    parent = executable.resolve().parent
    return parent.parent.parent if parent.parent.name == AREA else parent


def packaged() -> bool:
    return sys.platform == "win32" and getattr(sys, "frozen", False) and (
        Path(sys.executable).name.casefold() == PROGRAM.casefold()
    )


def program_area(root: Path, data_dir: Path | None = None, *, create: bool = False) -> Path:
    area = root.resolve() / AREA
    if data_dir is not None and data_dir.resolve().is_relative_to(area):
        raise ValueError("当前数据目录位于程序更新目录内，请使用手动安装。")
    if create:
        try:
            area.mkdir()
        except FileExistsError:
            pass
        else:
            (area / "owner").write_bytes(MARKER)
    marker = area / "owner"
    if (is_redirected(area) or not marker.is_file() or is_redirected(marker)
            or marker.stat().st_size != len(MARKER) or marker.read_bytes() != MARKER):
        raise ValueError("无法确认程序更新目录，请使用手动安装。")
    return area


def payload_path(name: str) -> bool:
    parts = name.split("/")
    return bool(
        (name in (PROGRAM, "使用说明.txt") or (len(parts) > 1 and parts[0] == "_internal"))
        and all(
            part and part not in (".", "..") and not part.endswith((" ", "."))
            and not re.search(r'[<>:"\\|?*\x00-\x1f]', part)
            and not re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", part.split(".")[0])
            for part in parts
        )
    )


def bundle_manifest(data: dict) -> tuple[str, dict]:
    if data.get("format") != 1 or data.get("platform") != "windows-x64":
        raise ValueError("更新包格式无效。")
    version = data.get("version")
    version_key(version)
    files = data.get("files")
    if (not isinstance(files, dict) or PROGRAM not in files or not 1 < len(files) <= 10000
            or not any(name.startswith("_internal/") for name in files)):
        raise ValueError("更新包缺少程序文件。")
    seen = set()
    total = 0
    for name, entry in files.items():
        if (not payload_path(name) or name.casefold() in seen or not isinstance(entry, dict)
                or type(entry.get("size")) is not int or entry["size"] < 0
                or not isinstance(entry.get("sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", entry["sha256"])):
            raise ValueError("更新包文件清单无效。")
        seen.add(name.casefold())
        total += entry["size"]
    if total > MAX_PAYLOAD:
        raise ValueError("更新包解包体积超过限制。")
    return version, files


@dataclass(frozen=True)
class StagedUpdate:
    directory: Path
    version: str


def stage_update(archive_path: Path, root: Path, data_dir: Path, current: str) -> StagedUpdate:
    if archive_path.stat().st_size > MAX_PAYLOAD:
        raise ValueError("更新包体积超过限制。")
    area = program_area(root, data_dir, create=True)
    prefix = "DarkSort/"
    manifest_name = prefix + MANIFEST
    try:
        with ZipFile(archive_path) as archive:
            members = [item for item in archive.infolist() if not item.is_dir()]
            names = {item.filename: item for item in members}
            manifest = names.get(manifest_name)
            if (len(members) != len(names) or not manifest or manifest.file_size > MAX_MANIFEST
                    or any(stat.S_ISLNK(item.external_attr >> 16) for item in members)):
                raise ValueError("更新包包含无效或重复的文件。")
            payload = archive.read(manifest)
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise ValueError("更新包清单无效。")
            version, files = bundle_manifest(data)
            if version_key(version) <= version_key(current):
                raise ValueError("下载的程序版本未高于当前版本。")
            if set(names) != {manifest_name, *(prefix + name for name in files)}:
                raise ValueError("更新包与文件清单不一致。")
            destination = area / f"{version}-{uuid.uuid4().hex}"
            destination.mkdir()
            try:
                for name, entry in files.items():
                    digest = hashlib.sha256()
                    target = destination / name
                    size = entry["size"]
                    item = names[prefix + name]
                    if item.file_size != size:
                        raise ValueError(f"更新包文件大小不符。{name}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(item) as source, target.open("xb") as output:
                        while chunk := source.read(256 * 1024):
                            digest.update(chunk)
                            output.write(chunk)
                    if digest.hexdigest() != entry["sha256"] or target.stat().st_size != size:
                        raise ValueError(f"更新包文件校验失败。{name}")
                (destination / MANIFEST).write_bytes(payload)
            except (OSError, ValueError, BadZipFile, RuntimeError):
                discard_stage(destination, area)
                raise
    except (BadZipFile, RuntimeError) as exc:
        raise ValueError("更新包损坏或无法解包。") from exc
    return StagedUpdate(destination, version)


def discard_stage(directory: Path, area: Path) -> None:
    if (directory.parent == area.resolve() and directory.is_dir() and not is_redirected(directory)
            and re.fullmatch(rf"{VERSION}-[a-f0-9]{{32}}", directory.name)):
        shutil.rmtree(directory, ignore_errors=True)


def staged_program(area: Path, name: str) -> StagedUpdate:
    if not isinstance(name, str) or not re.fullmatch(rf"{VERSION}-[a-f0-9]{{32}}", name):
        raise ValueError("程序更新目录无效。")
    directory = area / name
    executable = directory / PROGRAM
    manifest = directory / MANIFEST
    if any(is_redirected(path) for path in (directory, executable, manifest)) or not executable.is_file():
        raise ValueError("程序更新文件无效。")
    version, _ = bundle_manifest(read_json(manifest, max_bytes=MAX_MANIFEST))
    if name.split("-", 1)[0] != version:
        raise ValueError("程序更新版本与目录不符。")
    return StagedUpdate(directory, version)


def active_program(area: Path) -> StagedUpdate | None:
    pointer = area / "current.json"
    if not pointer.exists():
        return None
    if is_redirected(pointer):
        raise ValueError("程序版本指针无效。")
    current = read_json(pointer, max_bytes=2048)
    return staged_program(area, current.get("directory"))


def verify_staged_files(update: StagedUpdate) -> None:
    root = update.directory
    _, files = bundle_manifest(read_json(root / MANIFEST, max_bytes=MAX_MANIFEST))
    for name, entry in files.items():
        path = root / name
        if (path.resolve() != path or not path.is_file() or is_redirected(path)
                or path.stat().st_size != entry["size"]):
            raise ValueError(f"程序文件已变化。{name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError(f"程序文件校验失败。{name}")


def start_program(executable: Path, args: list[str], *, hidden: bool = False) -> subprocess.Popen:
    # Each frozen executable needs its own PyInstaller runtime environment.
    env = os.environ | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}
    startup = None
    if hidden and sys.platform == "win32":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
    return subprocess.Popen([str(executable), *args], cwd=executable.parent, env=env, startupinfo=startup)


def forward_to_active(executable: Path, args: list[str], version: str) -> bool:
    root = program_root(executable)
    if executable.resolve().parent != root:
        return False
    try:
        active = active_program(program_area(root))
        if active and version_key(active.version) > version_key(version):
            start_program(active.directory / PROGRAM, args)
            return True
    except (OSError, ValueError):
        logging.getLogger(__name__).debug("Using base installation", exc_info=True)
    return False


def wait_for_exit(pid: int) -> None:
    from ctypes import WinDLL, WinError, get_last_error
    from ctypes.wintypes import BOOL, DWORD, HANDLE

    kernel = WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (DWORD, BOOL, DWORD)
    kernel.OpenProcess.restype = HANDLE
    kernel.WaitForSingleObject.argtypes = (HANDLE, DWORD)
    kernel.WaitForSingleObject.restype = DWORD
    kernel.CloseHandle.argtypes = (HANDLE,)
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        if get_last_error() == 87:  # The parent already exited.
            return
        raise WinError(get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 60000) != 0:
            raise OSError("旧版仍在退出，请稍后重试。")
    finally:
        kernel.CloseHandle(handle)


def wait_until_ready(process: subprocess.Popen, marker: Path, version: str) -> None:
    deadline = time.monotonic() + 25
    while process.poll() is None and time.monotonic() < deadline:
        if marker.is_file() and marker.read_text(encoding="ascii") == version:
            return
        time.sleep(0.1)
    raise OSError("新版未能完成启动检查。")


def apply_staged_update(
    executable: Path, folder: str, pid: int, data_dir: Path, *, no_auto_scan: bool = False,
) -> int:
    root = program_root(executable)
    restart_args = ["--data-dir", str(data_dir)]
    if no_auto_scan:
        restart_args.append("--no-auto-scan")
    child = None
    candidate = None
    try:
        wait_for_exit(pid)
    except OSError:
        # The old window is still responsible for this data directory.
        return 1
    try:
        import msvcrt

        area = program_area(root, data_dir)
        lock_path = area / "apply.lock"
        if lock_path.exists() and is_redirected(lock_path):
            raise ValueError("程序更新锁无效。")
        with lock_path.open("a+b") as lock:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            update = staged_program(area, folder)
            before = active_program(area)
            if version_key(update.version) <= max(version_key(__version__), version_key(before.version) if before else ()):
                raise ValueError("已有同版或更新版本。")
            candidate = update.directory
            verify_staged_files(update)
            new_exe = update.directory / PROGRAM
            with tempfile.TemporaryDirectory(prefix="darksort-update-start-") as scratch:
                scratch = Path(scratch)
                probe = start_program(new_exe, ["--update-probe", "--data-dir", str(scratch / "probe")], hidden=True)
                try:
                    if probe.wait(timeout=20) != 0:
                        raise OSError("新版未通过隔离启动检查。")
                finally:
                    if probe.poll() is None:
                        probe.kill()
                        probe.wait()
                marker = scratch / "ready"
                child = start_program(new_exe, [*restart_args, "--update-ready", str(marker)])
                wait_until_ready(child, marker, update.version)
                atomic_json(area / "current.json", {"directory": update.directory.name}, max_bytes=2048)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait()
        if candidate is not None:
            discard_stage(candidate, candidate.parent)
        start_program(executable, [*restart_args, "--update-error", str(exc)[:400]])
        return 1
    return 0
