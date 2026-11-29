from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

from darksort import updates
from darksort.ui import updates as ui_updates

FILES = {"DarkSort.exe": b"new program", "_internal/runtime.dll": b"new runtime"}


def package(path, *, version="9.0.0", files=None, installed=None):
    files = FILES if files is None else files
    manifest = {
        "format": 1, "platform": "windows-x64", "version": version,
        "files": {name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                  for name, data in files.items()},
    }
    with ZipFile(path, "w") as archive:
        archive.writestr(f"DarkSort/{updates.MANIFEST}", json.dumps(manifest))
        for name, data in (installed if installed is not None else files).items():
            archive.writestr(f"DarkSort/{name}", data)
    return path


def test_update_stage_validates_size_hash_and_owned_paths(tmp_path):
    root = tmp_path / "install"
    root.mkdir()
    data_dir = root / "data"
    data_dir.mkdir()
    settings = data_dir / "settings.json"
    settings.write_bytes(b"user configuration")
    archive = tmp_path / "update.zip"

    with pytest.raises(ValueError, match="校验失败"):
        updates.stage_update(package(archive, installed=FILES | {"DarkSort.exe": b"old program"}), root, data_dir, "1.0.0")
    with pytest.raises(ValueError, match="清单无效"):
        updates.stage_update(package(archive, files=FILES | {"_internal/../data/settings.json": b"overwritten"}), root, data_dir, "1.0.0")
    with pytest.raises(ValueError, match="未高于"):
        updates.stage_update(package(archive, version="1.0.0"), root, data_dir, "1.0.0")
    with pytest.raises(ValueError, match="数据目录"):
        updates.stage_update(package(archive), root, root / updates.AREA / "data", "1.0.0")

    stage = updates.stage_update(package(archive), root, data_dir, "1.0.0")
    assert stage.version == "9.0.0"
    assert (stage.directory / "_internal/runtime.dll").read_bytes() == FILES["_internal/runtime.dll"]
    assert settings.read_bytes() == b"user configuration"
    assert set(stage.directory.parent.iterdir()) == {stage.directory.parent / "owner", stage.directory}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows updater process locking")
@pytest.mark.parametrize("failure", [None, "probe", "restart", "switch"])
def test_apply_update_restarts_or_recovers_without_replacing_data(tmp_path, monkeypatch, failure):
    root = tmp_path / "install"
    root.mkdir()
    executable = root / updates.PROGRAM
    executable.write_bytes(b"base program")
    data_dir = root / "my-data"
    protected = {
        "settings.json": b'{"mod_aliases":{"a":"b"}}',
        "profiles/plan.json": b'{"groups":[{"name":"saved group"}]}',
        "scan-cache.sqlite3": b"SQLite format 3\0",
        "tags.json": b"user tags",
    }
    for name, payload in protected.items():
        path = data_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    archive = tmp_path / "update.zip"
    prior = updates.stage_update(package(archive, version="8.0.0"), root, data_dir, "1.0.0")
    updates.atomic_json(prior.directory.parent / "current.json", {"directory": prior.directory.name})
    old = prior.directory / updates.PROGRAM
    stage = updates.stage_update(package(archive), root, data_dir, prior.version)
    seen = []

    class Process:
        def __init__(self, code):
            self.code = code

        def poll(self):
            return self.code

        def wait(self, timeout=None):
            return self.code

        def kill(self):
            self.code = 1

    def run(program, args, *, hidden=False):
        seen.append((program, args))
        if "--update-probe" in args:
            assert hidden and Path(args[-1]) != data_dir
            return Process(int(failure == "probe"))
        if "--update-ready" in args:
            assert args[:3] == ["--data-dir", str(data_dir), "--no-auto-scan"]
            if failure == "restart":
                return Process(1)
            Path(args[-1]).write_text(stage.version, encoding="ascii")
        return Process(None)

    monkeypatch.setattr(updates, "wait_for_exit", lambda pid: seen.append(pid))
    monkeypatch.setattr(updates, "start_program", run)
    if failure == "switch":
        def failed_switch(*_args, **_kwargs):
            raise OSError("simulated pointer write error")
        monkeypatch.setattr(updates, "atomic_json", failed_switch)
    assert updates.apply_staged_update(old, stage.directory.name, 123, data_dir, no_auto_scan=True) == int(bool(failure))
    assert seen[0] == 123
    assert updates.active_program(stage.directory.parent) == (prior if failure else stage)
    if failure:
        assert seen[-1][0] == old and "--update-error" in seen[-1][1]
        assert not stage.directory.exists()
    else:
        assert seen[-1][0] == stage.directory / updates.PROGRAM
    assert executable.read_bytes() == b"base program" and old.read_bytes() == FILES["DarkSort.exe"]
    assert {name: (data_dir / name).read_bytes() for name in protected} == protected


def test_manual_check_and_retry_use_the_same_verified_update_component(qtbot, tmp_path, monkeypatch):
    from darksort.ui.main_window import MainWindow

    window = MainWindow(tmp_path, auto_scan=False)
    qtbot.addWidget(window)
    calls = []

    class Sparkle:
        def __init__(self, url, data_dir, installer, restart, status):
            calls.append((url, data_dir))

        def call(self, operation, _types):
            calls.append(operation)

    monkeypatch.setattr(ui_updates, "WinSparkle", Sparkle)
    monkeypatch.setattr(ui_updates, "packaged", lambda: True)
    window.updates = controller = ui_updates.UpdateController(window)
    controller.save_preferences(False, "http://example.invalid/appcast.xml")
    assert not controller.settings_file.exists()
    controller.save_preferences(False, "https://example.invalid/appcast.xml")
    controller.check(manual=False)
    assert not calls
    controller.show_settings()
    controller.check()
    controller.check()
    assert calls == [
        ("https://example.invalid/appcast.xml", tmp_path), "check_update_with_ui", "check_update_with_ui",
    ]
    assert controller.dialog.status.text() == "正在检查最新正式版…"
    controller.dialog.close()
