"""Regression coverage for desktop interoperability, resource checks and Workshop state."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from darksort.adapters import saves
from darksort.conflicts import FileStatus, analyze_conflicts, read_manifest
from darksort.diagnostics import installation_problems
from darksort.local_mods import folder_name
from darksort.models import Mod, ProfileEntry, ResolvedEntry, ScanRoot, Source
from darksort.resource_import import relative_path
from darksort.scanning.scanner import scan


def _entry(root, files, listed):
    root.mkdir()
    for rel, data in files.items():
        file = root / rel
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(data)
    (root / "modfiles.txt").write_text("\n".join(f"{rel} 3" for rel in listed), encoding="utf-8")
    mod = Mod(str(root), Source.LOCAL, root.name)
    return ResolvedEntry(ProfileEntry.from_mod(mod), mod)


def test_standalone_tool_warning_is_narrow_cached_and_never_executes_files(tmp_path):
    parent = tmp_path / "mods"
    parent.mkdir()
    for name in ("tool", "legacy", "script", "dll", "declared"):
        folder = parent / name
        folder.mkdir()
        if name != "script":
            (folder / "extension.dll").write_bytes(b"test")
        if name != "dll":
            (folder / "Install.cmd").write_text('echo ran > "%~dp0ran.txt"', encoding="ascii")
        if name == "legacy":
            (folder / "heroes").mkdir()
        if name == "declared":
            (folder / "project.xml").write_text("<project><Title>ok</Title></project>", encoding="ascii")
    for expected_hits in (0, 5):
        result = scan([ScanRoot(parent, Source.LOCAL)], tmp_path / "cache.db")
        assert len(result.mods) == 5 and result.cache_hits == expected_hits
        tool, = [m for m in result.mods if m.standalone_tool]
        assert tool.name == "tool" and "外部工具" in tool.warnings[0]
        entries = [ResolvedEntry(ProfileEntry.from_mod(mod), mod) for mod in result.mods]
        issue, = installation_problems(entries, None)
        assert issue.level == "warning" and "独立安装" in issue.title
    assert not list(parent.rglob("ran.txt"))


def test_only_exact_system_file_basenames_are_exempt_on_both_sides(tmp_path):
    noise = ["Desktop.INI", "test/THUMBS.db", "foo/.DS_Store"]
    real = [
        "heroes/mage/mage.art.darkest", "heroes/mage/anim/body.png",
        "ui/desktop.ini.json", "ui/options.ini", "shared/stats.db", "other/preview.png",
    ]
    first = _entry(tmp_path / "one", {}, [*noise, *real])
    second = _entry(tmp_path / "two", dict.fromkeys(noise, b"two"), noise)
    third = _entry(tmp_path / "three", dict.fromkeys(noise, b"aaa"), [])
    assert read_manifest(tmp_path / "one" / "modfiles.txt") == set(real)
    report = analyze_conflicts([first, second, third])
    assert {c.path for c in report.conflicts} == set(real)
    assert all(c.status == FileStatus.MISSING for c in report.conflicts)


def test_case_only_manifest_difference_does_not_manufacture_a_missing_file(tmp_path):
    path = "heroes/h/h.info.darkest"
    first = _entry(tmp_path / "one", {path: b"abc"}, [path.upper()])
    second = _entry(tmp_path / "two", {path: b"def"}, [path])
    (hit,) = analyze_conflicts([first, second]).conflicts
    assert hit.status == FileStatus.OVERWRITE
    assert hit.winner.mod == first.mod and len(hit.providers) == 2


def test_recheck_reuses_only_unchanged_digests_and_reinventories_directories(tmp_path, monkeypatch):
    path = "heroes/mage/mage.info.darkest"
    a, b = [_entry(tmp_path / key, {path: b"old"}, [path]) for key in ("a", "b")]
    cache = {}
    initial = analyze_conflicts([a, b], digest_cache=cache)
    assert len(cache) == 2 and initial.conflicts[0].status == FileStatus.HERO_IDENTICAL
    calls = []
    real_open = Path.open

    def track(self, *args, **kwargs):
        if self.suffix == ".darkest":
            calls.append(self)
        return real_open(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", track)
        assert analyze_conflicts([a, b], digest_cache=cache) == initial
        assert not calls
    target = tmp_path / "b" / path
    previous = target.stat().st_mtime_ns
    target.write_bytes(b"new")
    os.utime(target, ns=(previous, previous + 2_000_000_000))
    changed = analyze_conflicts([b, a], digest_cache=cache)
    assert changed == analyze_conflicts([b, a])
    assert changed.conflicts[0].status == FileStatus.OVERWRITE
    assert changed.conflicts[0].winner.mod == b.mod
    target.unlink()
    missing = analyze_conflicts([a, b], digest_cache=cache)
    assert missing == analyze_conflicts([a, b])
    assert missing.conflicts[0].status == FileStatus.MISSING
    assert not analyze_conflicts([a], digest_cache=cache).conflicts
    assert analyze_conflicts([a, b], digest_cache=cache, cancelled=lambda: True).cancelled


@pytest.mark.parametrize("name", ["CON", "nul.txt", "AUX", "COM1", "lpt4.png"])
def test_windows_names_remain_reserved_across_python_versions(name):
    with pytest.raises(ValueError):
        relative_path("heroes/" + name)
    assert folder_name(name).startswith("Mod ")
    assert relative_path("heroes/console.ini") == "heroes/console.ini"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows tasklist format")
@pytest.mark.parametrize("process", [
    "Darkest.exe", "DDModManager.exe", "DD1 Mod Manager.exe", "DD1 Mod Manager Desktop.EXE",
])
def test_retail_launcher_and_desktop_process_both_protect_writes(monkeypatch, process):
    def run(*args, **kwargs):
        return SimpleNamespace(stdout=f'"{process}","234","Console"\r\n'.encode("oem"))

    monkeypatch.setattr(saves.subprocess, "run", run)
    with pytest.raises(OSError, match="官方 Mod 管理器"):
        saves.require_game_stopped()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows tasklist format")
def test_unrelated_manager_is_allowed_but_an_unreadable_process_table_is_not(monkeypatch):
    result = SimpleNamespace(stdout=b'"RimSort.exe","1"\r\n"Steam.exe","2"\r\n')
    monkeypatch.setattr(saves.subprocess, "run", lambda *_a, **_kw: result)
    saves.require_game_stopped(require_steam=True)
    result.stdout = b"not a process list"
    with pytest.raises(OSError, match="无法确认"):
        saves.require_game_stopped()


def _workshop(tmp_path, name):
    base = tmp_path / name / "workshop"
    root = base / "content" / "262060"
    mod = root / "11"
    mod.mkdir(parents=True)
    (mod / "project.xml").write_text("<project><Title>Sample</Title></project>", encoding="utf-8")
    return ScanRoot(root, Source.WORKSHOP), base / "appworkshop_262060.acf"


def _acf(acf, *, item="11", appid="262060", newer="12", time="101"):
    data = {"AppWorkshop": {
        "appid": appid,
        "NeedsUpdate": "1",
        "WorkshopItemsInstalled": {item: {"manifest": "10", "timeupdated": "100"}},
        "WorkshopItemDetails": {item: {"latest_manifest": newer, "latest_timeupdated": time}},
    }}
    acf.write_text(vdf.dumps(data), encoding="utf-8")


def test_workshop_compares_per_library_even_on_cache_hits_and_ignores_local_copies(tmp_path):
    a, first = _workshop(tmp_path, "a")
    b, second = _workshop(tmp_path, "b")
    local = tmp_path / "local" / "copy"
    local.mkdir(parents=True)
    (local / "project.xml").write_text(
        "<project><Title>Copy</Title><PublishedFileId>11</PublishedFileId></project>", encoding="utf-8",
    )
    _acf(first)
    _acf(second, newer="10", time="100")
    before = first.read_bytes()
    roots = [a, b, ScanRoot(local.parent, Source.LOCAL)]
    cache = tmp_path / "scan.sqlite3"
    result = scan(roots, cache)
    assert result.workshop_checked == 2
    (update,) = result.workshop_updates
    assert update.key == result.mods[0].key
    assert first.read_bytes() == before
    _acf(first, newer="10", time="100")
    cached = scan(roots, cache)
    assert cached.cache_hits == 3 and not cached.workshop_updates
    assert cached.workshop_checked == 2


@pytest.mark.parametrize("opts", [
    {"time": "99"}, {"newer": "0"}, {"newer": "abc"}, {"time": "100"}, {"item": "22"},
    {"time": "99999999999999"}, {"appid": "777"},
])
def test_stale_missing_or_invalid_acf_does_not_claim_an_update(tmp_path, opts):
    root, acf = _workshop(tmp_path, "library")
    _acf(acf, **opts)
    result = scan([root])
    assert not result.workshop_updates and not result.workshop_checked and len(result.mods) == 1


def test_damaged_workshop_table_does_not_hide_the_mod(tmp_path):
    root, acf = _workshop(tmp_path, "library")
    acf.write_bytes(b'"AppWorkshop"\n{\n"appid" "262060"')
    result = scan([root])
    assert len(result.mods) == 1 and not result.workshop_updates
    assert "工坊版本无法核对" in result.issues[0].message
