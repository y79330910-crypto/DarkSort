"""Read-only hero catalog projected from DarkSort's scanned installations and scheme."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

from darksort.actor_assets import Appearance, ArtLayer, LocalAsset
from darksort.conflicts import file_inventory, read_manifest
from darksort.hero_details import (
    DESCRIPTION_COLOR,
    RESISTANCES,
    EquipmentLevel,
    Skill,
    Trinket,
    buff_library,
    camping_skills,
    clean_description,
    combat_skills,
    description_keys,
    effect_by_name,
    effect_library,
    effects_for_skill,
    equipment,
    equipment_stats,
    read_records,
    resolve_effect,
    resolve_modifier,
    trinket_library,
    value,
)
from darksort.hero_localization import LANGUAGES, read_names
from darksort.models import Mod, ResolvedEntry
from darksort.search import search_text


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
class Hero:
    id: str
    name: str
    english: str
    origin: Origin
    active: bool
    source: str
    resistance: tuple[tuple[str, str], ...]
    skills: tuple[Skill, ...]
    appearances: tuple[Appearance, ...]
    mods: tuple[RelatedMod, ...]
    weapons: tuple[EquipmentLevel, ...] = ()
    armours: tuple[EquipmentLevel, ...] = ()
    original_appearances: tuple[Appearance, ...] = ()
    trinkets: tuple[Trinket, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def stats(self) -> tuple[tuple[str, str], ...]:
        return self.stats_at(0, 0)

    def stats_at(self, weapon: int, armour: int) -> tuple[tuple[str, str], ...]:
        return (
            equipment_stats(
                self.weapons[weapon].fields if self.weapons else {},
                self.armours[armour].fields if self.armours else {},
            )
            + self.resistance
        )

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
    effects: list[LocalAsset] = field(default_factory=list)
    buffs: list[LocalAsset] = field(default_factory=list)
    trinkets: list[LocalAsset] = field(default_factory=list)
    trinket_icons: dict[str, LocalAsset] = field(default_factory=dict)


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
    for folder in (
        "heroes",
        "localization",
        "raid/camping",
        "effects",
        "shared/buffs",
        "trinkets",
        "panels/icons_equip/trinket",
    ):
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
        elif len(parts) == 2 and top == "effects" and name.endswith(".effects.darkest"):
            content.effects.append(asset)
        elif (
            len(parts) == 3
            and top == "shared"
            and parts[1].casefold() == "buffs"
            and name.endswith(".buffs.json")
        ):
            content.buffs.append(asset)
        elif len(parts) == 2 and top == "trinkets" and name.endswith(".entries.trinkets.json"):
            content.trinkets.append(asset)
        elif (
            len(parts) == 4
            and tuple(part.casefold() for part in parts[:3]) == ("panels", "icons_equip", "trinket")
            and name.startswith("inv_trinket+")
            and name.endswith(".png")
        ):
            content.trinket_icons.setdefault(name[len("inv_trinket+") : -4], asset)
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


def assets_in_order(providers: list[Content], library: str) -> list[LocalAsset]:
    by_path = {}
    for content in providers:
        for asset in getattr(content, library):
            # An official expansion lives under its own DLC directory.
            namespace = content.path if content.origin == Origin.DLC else None
            by_path.setdefault((namespace, asset.relative.casefold()), asset)
    return list(by_path.values())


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
    keys = (f"{skill.kind}_name_{hero}_{skill.id}", f"{skill.kind}_name_{skill.id}")
    return (*keys, f"combat_skill_name_{skill.id}") if skill.kind == "combat_move_skill" else keys


def trinket_name_keys(key: str) -> tuple[str, ...]:
    return (f"str_inventory_title_trinket{key}", f"trinket_name_{key}")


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
            or mod.key in active_set
            and any(
                (root / folder).is_dir()
                for folder in ("effects", "shared/buffs", "trinkets", "panels/icons_equip/trinket")
            )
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
        content.path: camping_skills(content.camping, hero_ids, issues, cancelled)
        for content in [*primary, *disabled]
        if content.camping
    }
    drafts = []
    needed: set[str] = set()
    labels = {content.path: content.label for content in [*primary, *disabled]}
    primary_trinkets = trinket_library(
        assets_in_order(primary, "trinkets"), labels, issues, cancelled
    )
    effect_ids: set[str] = set()
    buff_ids: set[str] = set()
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
        available_trinkets = primary_trinkets
        if own is not None and own.trinkets:
            available_trinkets = {
                **primary_trinkets,
                **trinket_library(own.trinkets, labels, issues, cancelled),
            }
        trinkets = []
        for item in available_trinkets.values():
            if hero_id not in item.classes:
                continue
            icon = next(
                (
                    source.trinket_icons[item.id.casefold()]
                    for source in layout
                    if item.id.casefold() in source.trinket_icons
                ),
                None,
            )
            trinkets.append(replace(item, icon=icon))
            needed.update(trinket_name_keys(item.id))
            if item.rarity:
                needed.add(f"trinket_rarity_{item.rarity}")
            buff_ids.update(item.buff_ids)
            for _, triggers in item.triggers:
                effect_ids.update(triggers)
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
            for level in skill.levels:
                effect_ids.update(level.fields.get("effect", ()))
                needed.update(
                    f"str_skill_mode_info_{mode}" for mode in level.fields.get("valid_modes", ())
                )
                for effect in level.effects:
                    buff_ids.update(effect.buffs)
        looks = appearances(
            hero_id, layout, [content for content in disabled if content is not own]
        )
        hero = Hero(
            id=hero_id,
            name=hero_id,
            english="",
            origin=native.origin if native else Origin.MOD,
            active=own is None,
            source=selected.label,
            resistance=tuple(
                (RESISTANCES[key], text)
                for kind, fields in info
                if kind == "resistances"
                for key in RESISTANCES
                if (text := value(fields, key))
            ),
            skills=tuple(skills),
            appearances=looks,
            mods=tuple(links),
            weapons=equipment(info, ("weapon",)),
            armours=equipment(info, ("armour", "armor")),
            original_appearances=appearances(
                hero_id, list(reversed(official)) if native else [selected], []
            ),
            trinkets=tuple(trinkets),
            notes=tuple(notes),
        )
        drafts.append((hero, own, entries))

    personal_sources = {own.path for _, own, _ in drafts if own}
    personal = [content for content in disabled if content.path in personal_sources]
    primary_effects = effect_library(
        assets_in_order(primary, "effects"), effect_ids, issues, cancelled
    )
    extra_effects = {
        content.path: effect_library(content.effects, effect_ids, issues, cancelled)
        for content in personal
        if content.effects
    }
    for library in [primary_effects, *extra_effects.values()]:
        for effect in library.values():
            buff_ids.update(effect.buffs)
    primary_buffs = buff_library(assets_in_order(primary, "buffs"), buff_ids, issues, cancelled)
    extra_buffs = {
        content.path: buff_library(content.buffs, buff_ids, issues, cancelled)
        for content in personal
        if content.buffs
    }
    needed.update(f"buff_description_{key}" for key in buff_ids)
    for library in (primary_buffs, *extra_buffs.values()):
        for row in library.values():
            needed.update(description_keys(row))
    localized = {
        content.path: read_names(content.names, needed, issues, cancelled)
        for content in [*primary, *personal]
        if content.names
    }

    def local_name(providers, keys, languages):
        for lang in languages:
            for provider in providers:
                entries = localized.get(provider.path, {})
                for key in keys:
                    if title := DESCRIPTION_COLOR.sub("", entries.get((lang, key), "")).strip():
                        return title
        return ""

    heroes = []
    for hero, own, keys in drafts:
        if cancelled():
            return Catalog()
        providers = [own, *primary] if own else primary
        name = local_name(providers, keys, LANGUAGES)
        english = local_name(providers, keys, ("english",))
        effects = {**primary_effects, **extra_effects.get(own.path, {})} if own else primary_effects
        buffs = {**primary_buffs, **extra_buffs.get(own.path, {})} if own else primary_buffs

        def describe_local(keys):
            for lang in LANGUAGES:
                for provider in providers:
                    entries = localized.get(provider.path, {})
                    for key in keys:
                        if description := clean_description(entries.get((lang, key), "")):
                            return description
            return ""

        skills = tuple(
            replace(
                effects_for_skill(skill, effects, buffs, describe_local),
                name=local_name(providers, skill_keys(hero.id, skill), LANGUAGES) or skill.id,
            )
            for skill in hero.skills
        )
        trinkets = tuple(
            sorted(
                (
                    replace(
                        item,
                        name=local_name(providers, trinket_name_keys(item.id), LANGUAGES)
                        or item.id,
                        rarity=local_name(providers, (f"trinket_rarity_{item.rarity}",), LANGUAGES)
                        or item.rarity,
                        modifiers=tuple(
                            resolve_modifier(key, buffs, describe_local) for key in item.buff_ids
                        ),
                        triggered_effects=tuple(
                            (
                                when,
                                resolve_effect(effect_by_name(key, effects), buffs, describe_local),
                            )
                            for when, names in item.triggers
                            for key in names
                        ),
                    )
                    for item in hero.trinkets
                ),
                key=lambda item: (search_text(item.name), item.id),
            )
        )
        heroes.append(
            replace(hero, name=name or hero.id, english=english, skills=skills, trinkets=trinkets)
        )
    heroes.sort(key=lambda hero: (search_text(hero.name), hero.id))
    return Catalog(tuple(heroes), tuple(dict.fromkeys(issues)))
