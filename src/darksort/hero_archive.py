"""Read-only hero catalog projected from DarkSort's scanned installations and scheme."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

from darksort.actor_assets import Appearance, ArtLayer, LocalAsset
from darksort.conflicts import file_inventory, read_manifest
from darksort.hero_localization import LANGUAGES, read_names, resource_bytes
from darksort.models import Mod, ResolvedEntry
from darksort.search import search_text

MAX_HERO_TEXT = 2 * 1024 * 1024
FIELDS = re.compile(r'//[^\r\n]*|#[^\r\n]*|"((?:[^"\\]|\\.)*)"|([^\s"]+)')
type Fields = dict[str, tuple[str, ...]]
type Record = tuple[str, Fields]


class Origin(StrEnum):
    BASE = "原版"
    DLC = "DLC"
    MOD = "Mod"


@dataclass(frozen=True, slots=True)
class RelatedMod:
    key: str
    title: str
    workshop_id: str | None
    active: bool
    definition: bool


@dataclass(frozen=True, slots=True)
class Skill:
    id: str
    kind: str
    levels: tuple[Fields, ...]
    name: str = ""
    action: str = ""
    icon: LocalAsset | None = None


@dataclass(frozen=True, slots=True)
class Hero:
    id: str
    name: str
    english: str
    origin: Origin
    active: bool
    source: str
    stats: tuple[tuple[str, str], ...]
    skills: tuple[Skill, ...]
    appearances: tuple[Appearance, ...]
    mods: tuple[RelatedMod, ...]
    notes: tuple[str, ...] = ()

    @property
    def status(self) -> str:
        if self.origin == Origin.BASE:
            return "原版内容"
        if self.origin == Origin.DLC:
            return "已安装 DLC"
        return "方案已启用" if self.active else "方案未启用"

    def matches(self, query: str) -> bool:
        titles = (
            self.id,
            self.name,
            self.english,
            self.source,
            *(mod.title for mod in self.mods),
            *(mod.workshop_id or "" for mod in self.mods),
        )
        text = search_text(" ".join(titles))
        return all(part in text for part in query.split())


@dataclass(frozen=True, slots=True)
class Catalog:
    heroes: tuple[Hero, ...] = ()
    issues: tuple[str, ...] = ()


@dataclass(slots=True)
class Content:
    path: Path
    label: str
    origin: Origin
    mod: Mod | None = None
    art: dict[str, dict[str, LocalAsset]] = field(default_factory=dict)
    names: list[LocalAsset] = field(default_factory=list)
    camping: list[LocalAsset] = field(default_factory=list)


def mod_directories(game: Path):
    yield game, "原版", Origin.BASE
    for dlc in child_dirs(game / "dlc"):
        yield dlc, dlc.name, Origin.DLC
        for feature in child_dirs(dlc / "features"):
            yield feature, dlc.name, Origin.DLC


def child_dirs(path: Path) -> list[Path]:
    try:
        if path.is_junction() or path.is_symlink():
            return []
        return sorted(
            (
                p
                for p in path.iterdir()
                if p.is_dir()
                and not p.name.startswith(".")
                and not p.is_symlink()
                and not p.is_junction()
            ),
            key=lambda p: p.name.casefold(),
        )
    except OSError:
        return []


def relevant_files(root: Path, issues: list[str], cancelled):
    for folder in ("heroes", "localization", "raid/camping"):
        directory = root / folder
        if directory.is_dir() and not directory.is_symlink() and not directory.is_junction():
            inventory = file_inventory(directory, cancelled, issues)
            yield from (f"{folder}/{relative}" for relative in inventory)


def load_content(content: Content, issues: list[str], cancelled) -> Content:
    root = content.path
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        return content
    files = None
    if content.mod:
        try:
            files = read_manifest(root / "modfiles.txt")
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            issues.append(f"{content.label} · 清单无法读取，已检查本地文件（{exc}）")
    if files is None:
        files = relevant_files(root, issues, cancelled)
    for relative in sorted(files, key=str.casefold):
        if cancelled():
            break
        parts = relative.split("/")
        top, name = parts[0].casefold(), parts[-1].casefold()
        if any(p.casefold() in ("_template", "unused") or p.startswith(".") for p in parts):
            continue
        asset = LocalAsset(root, relative)
        if top == "heroes" and len(parts) >= 3:
            if name.endswith((".darkest", ".png", ".atlas", ".skel")):
                content.art.setdefault(parts[1], {}).setdefault(
                    "/".join(parts[2:]).casefold(), asset
                )
        elif (
            top == "localization"
            and len(parts) == 2
            and name.endswith((".string_table.xml", ".loc", ".loc2"))
        ):
            content.names.append(asset)
        elif (
            len(parts) == 3
            and top == "raid"
            and parts[1].casefold() == "camping"
            and name.endswith(".camping_skills.json")
        ):
            content.camping.append(asset)
    return content


def definition(content: Content, hero_id: str) -> LocalAsset | None:
    asset = content.art.get(hero_id, {}).get(f"{hero_id.casefold()}.info.darkest")
    if asset is not None:
        try:
            asset.path()
            return asset
        except (OSError, ValueError):
            pass
    return None


def darkest_records(data: bytes) -> list[Record]:
    text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    records = []
    current = None
    field_name = None
    for match in FIELDS.finditer(text.split("\0", 1)[0]):
        quoted, token = match.groups()
        if quoted is None and token is None:
            continue
        if token and token.endswith(":") and token[:-1].isidentifier():
            current = {}
            records.append((token[:-1].casefold(), current))
            field_name = None
        elif current is not None:
            if token and token.startswith(".") and token[1:].isidentifier():
                field_name = token[1:].casefold()
                current[field_name] = []
            elif field_name is not None:
                value = re.sub(r'\\(["\\])', r"\1", quoted) if quoted is not None else token
                current[field_name].append(value)
    return [
        (kind, {key: tuple(values) for key, values in fields.items()}) for kind, fields in records
    ]


def read_records(asset: LocalAsset | None, issues: list[str]) -> list[Record]:
    if asset:
        try:
            return darkest_records(resource_bytes(asset, MAX_HERO_TEXT))
        except (OSError, ValueError) as exc:
            issues.append(f"{asset.relative} · {exc}")
    return []


def value(fields: Fields, key: str, default="") -> str:
    return " ".join(fields.get(key, ())) or default


def base_stats(records: list[Record]) -> tuple[tuple[str, str], ...]:
    base = {}
    for kind, fields in records:
        if kind in ("weapon", "armour", "armor", "resistances"):
            equipment = "armour" if kind == "armor" else kind
            if equipment not in base or value(fields, "name").endswith("_0"):
                base[equipment] = fields
    armour, weapon, resistance = (base.get(key, {}) for key in ("armour", "weapon", "resistances"))
    pairs = [
        ("生命", value(armour, "hp")),
        ("伤害", "–".join(weapon.get("dmg", ()))),
        ("闪避", value(armour, "def")),
        ("防护", value(armour, "prot")),
        ("暴击", value(weapon, "crit")),
        ("速度", value(weapon, "spd")),
    ]
    for key, title in (
        ("stun", "眩晕抗性"),
        ("poison", "腐蚀抗性"),
        ("bleed", "流血抗性"),
        ("disease", "疾病抗性"),
        ("move", "位移抗性"),
        ("debuff", "减益抗性"),
        ("death_blow", "死亡抗性"),
        ("trap", "陷阱解除"),
    ):
        pairs.append((title, value(resistance, key)))
    return tuple((label, text) for label, text in pairs if text)


def combat_skills(
    info: list[Record], art: list[Record], files: dict[str, LocalAsset]
) -> list[Skill]:
    arts = {(kind, value(fields, "id")): fields for kind, fields in art}
    groups = defaultdict(list)
    for kind, fields in info:
        if kind in ("combat_skill", "combat_move_skill") and (key := value(fields, "id")):
            groups[kind, key].append(fields)
    skills = []
    for (kind, key), levels in groups.items():
        metadata = arts.get((kind, key), {})
        icon_name = value(metadata, "icon").casefold()
        icon = next(
            (
                asset
                for path, asset in files.items()
                if icon_name and path.endswith(f".ability.{icon_name}.png")
            ),
            None,
        )
        skills.append(Skill(key, kind, tuple(levels), action=value(metadata, "anim"), icon=icon))
    return skills


def camping_skills(
    content: Content, hero_ids: set[str], issues: list[str]
) -> dict[str, list[Skill]]:
    by_hero = defaultdict(lambda: defaultdict(list))
    for asset in content.camping:
        try:
            data = json.loads(resource_bytes(asset, MAX_HERO_TEXT))
        except (OSError, ValueError, RecursionError) as exc:
            issues.append(f"{asset.relative} · {exc}")
            continue
        rows = data.get("skills", []) if isinstance(data, dict) else []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue
            classes = row.get("hero_classes")
            if not isinstance(classes, list):
                continue
            fields = {
                key: (str(row[key]),)
                for key in ("level", "cost", "use_limit")
                if type(row.get(key)) in (int, float)
            }
            for hero in classes:
                if isinstance(hero, str) and hero in hero_ids:
                    by_hero[hero][row["id"]].append(fields)
    return {
        hero: [Skill(key, "camping_skill", tuple(levels)) for key, levels in groups.items()]
        for hero, groups in by_hero.items()
    }


def appearances(
    hero_id: str, effective: list[Content], inactive: list[Content]
) -> tuple[Appearance, ...]:
    def layer(content: Content):
        return ArtLayer(content.label, content.art[hero_id])

    layers = tuple(layer(content) for content in effective if hero_id in content.art)
    palettes = {}
    for provider in layers:
        for key, name in provider.palettes().items():
            palettes.setdefault(key, (name, provider.label))
    result = [
        Appearance(f"{name} · {source}", key, layers)
        for key, (name, source) in sorted(palettes.items())
    ]
    if not result:
        result = [Appearance("默认外观", "", layers)]
    for content in inactive:
        if hero_id not in content.art:
            continue
        other = layer(content)
        variants = other.palettes()
        if not variants and any(path.startswith("anim/") for path in other.files):
            variants = (
                palettes and {key: value[0] for key, value in palettes.items()} or {"": "默认外观"}
            )
        for key, name in sorted(variants.items()):
            result.append(Appearance(f"{name} · {other.label}（未启用）", key, (other, *layers)))
    return tuple(result)


def skill_keys(hero: str, skill: Skill) -> tuple[str, ...]:
    return (f"{skill.kind}_name_{hero}_{skill.id}", f"{skill.kind}_name_{skill.id}")


def build_catalog(
    game: Path | None,
    mods: tuple[Mod, ...],
    resolved: tuple[ResolvedEntry, ...],
    *,
    display_name: Callable[[Mod], str] = lambda mod: mod.name,
    cancelled: Callable[[], bool] = lambda: False,
) -> Catalog:
    active_keys = tuple(dict.fromkeys(row.mod.key for row in resolved if row.mod))
    active_set = set(active_keys)
    issues = []
    official = (
        [
            load_content(Content(path, title, origin), issues, cancelled)
            for path, title, origin in mod_directories(game)
        ]
        if game
        else []
    )
    installed = {}
    for mod in mods:
        if cancelled():
            return Catalog()
        # Scan records and the existing manifest reader guide discovery. Physical folders also
        # cover cached scans made before hero/skin metadata was available.
        root = Path(mod.path)
        if (
            mod.hero_definitions
            or mod.skin_targets
            or (root / "heroes").is_dir()
            or "translation" in mod.resource_kinds
            or (root / "localization").is_dir()
            or (root / "raid/camping").is_dir()
        ):
            installed[mod.key] = load_content(
                Content(root, display_name(mod), Origin.MOD, mod), issues, cancelled
            )
    enabled = [installed[key] for key in active_keys if key in installed]
    disabled = [content for key, content in installed.items() if key not in active_set]
    primary = [*enabled, *reversed(official)]
    hero_ids = {
        hero
        for content in [*primary, *disabled]
        for hero in content.art
        if f"{hero.casefold()}.info.darkest" in content.art[hero]
    }
    if cancelled():
        return Catalog()
    camps = {
        content.path: camping_skills(content, hero_ids, issues)
        for content in [*primary, *disabled]
        if content.camping
    }
    drafts = []
    needed: set[str] = set()
    for hero_id in sorted(hero_ids, key=str.casefold):
        if cancelled():
            return Catalog()
        native = next((content for content in official if definition(content, hero_id)), None)
        layout = list(primary)
        selected = next((content for content in primary if definition(content, hero_id)), None)
        own = None
        if selected is None:
            own = selected = next(
                (content for content in disabled if definition(content, hero_id)), None
            )
            if selected is None:
                continue
            layout.insert(0, selected)
        files = {}
        for content in reversed(layout):
            files.update(content.art.get(hero_id, {}))
        notes = []
        info = read_records(definition(selected, hero_id), notes)
        if not info and not notes:
            notes.append("职业定义中没有读到可用的记录。")
        art = read_records(files.get(f"{hero_id.casefold()}.art.darkest"), notes)
        skills = combat_skills(info, art, files)
        camp_skills = {}
        for content in layout:
            for skill in camps.get(content.path, {}).get(hero_id, ()):
                camp_skills.setdefault(skill.id, skill)
        skills.extend(camp_skills.values())
        links = [
            RelatedMod(
                content.mod.key,
                content.label,
                content.mod.workshop_id,
                content.mod.key in active_set,
                bool(definition(content, hero_id)),
            )
            for content in [*enabled, *disabled]
            if hero_id in content.art
        ]
        entries = (f"hero_class_name_{hero_id}",)
        needed.update(entries)
        for skill in skills:
            needed.update(skill_keys(hero_id, skill))
        looks = appearances(
            hero_id, layout, [content for content in disabled if content is not own]
        )
        hero = Hero(
            hero_id,
            hero_id,
            "",
            native.origin if native else Origin.MOD,
            own is None,
            selected.label,
            base_stats(info),
            tuple(skills),
            looks,
            tuple(links),
            tuple(notes),
        )
        drafts.append((hero, own, entries))

    personal_sources = {own.path for _, own, _ in drafts if own}
    localized = {
        content.path: read_names(content.names, needed, issues, cancelled)
        for content in [*primary, *(c for c in disabled if c.path in personal_sources)]
        if content.names
    }

    def local_name(providers, keys, languages):
        for lang in languages:
            for provider in providers:
                entries = localized.get(provider.path, {})
                for key in keys:
                    if title := entries.get((lang, key)):
                        return title
        return ""

    heroes = []
    for hero, own, keys in drafts:
        providers = [own, *primary] if own else primary
        name = local_name(providers, keys, LANGUAGES)
        english = local_name(providers, keys, ("english",))
        skills = tuple(
            replace(
                skill, name=local_name(providers, skill_keys(hero.id, skill), LANGUAGES) or skill.id
            )
            for skill in hero.skills
        )
        heroes.append(replace(hero, name=name or hero.id, english=english, skills=skills))
    heroes.sort(key=lambda hero: (search_text(hero.name), hero.id))
    return Catalog(tuple(heroes), tuple(dict.fromkeys(issues)))
