from collections import defaultdict
from dataclasses import replace

from darksort.locks import entry_units, snap_boundary
from darksort.models import (
    LibraryLock,
    ModGroup,
    Profile,
    ProfileEntry,
    ProfileLock,
    ResolvedEntry,
    path_key,
)

MAX_MOD_GROUPS = 250
MAX_GROUP_MEMBERS = 20_000


def members_in_plan(group: ModGroup | LibraryLock, entries: list[ProfileEntry]) -> dict[str, ProfileEntry]:
    by_reference = defaultdict(list)
    by_id = {entry.id: entry for entry in entries}
    for entry in entries:
        by_reference[entry.reference].append(entry)
    members = {}
    for member in group.members:
        candidates = by_reference[member.reference]
        if (entry := by_id.get(member.id)) and entry.reference == member.reference:
            members[member.id] = entry
        elif isinstance(group, LibraryLock) and member.pinned_path and member.path:
            # A pinned Workshop member can coexist with a different installed copy of the same Mod.
            exact = [entry for entry in candidates if entry.path and path_key(entry.path) == path_key(member.path)]
            if len(exact) == 1:
                members[member.id] = exact[0]
            elif exact:
                raise ValueError(f"「{member.name}」在计划中有多个相同安装。")
        elif len(candidates) == 1:
            members[member.id] = candidates[0]
        elif candidates:
            raise ValueError(f"「{member.name}」在计划中有多个安装，请先匹配这一组使用的安装。")
    return members


def library_locks_after_removal(profile, locks, entries):
    available = list(profile.library_locks)
    if not locks:
        return available
    by_id = {entry.id: entry for entry in entries}
    existing = {lock_group_entry_ids(group, entries) for group in profile.mod_groups if group.locked}
    for lock in locks:
        if frozenset(lock.members) not in existing:
            members = tuple(replace(by_id[mid], pinned_path=bool(by_id[mid].path)) for mid in lock.members)
            available.append(LibraryLock(lock.title, members))
    return available


def lock_group_entry_ids(group: ModGroup, entries: list[ProfileEntry]) -> frozenset[str]:
    try:
        matched = members_in_plan(group, entries)
    except ValueError:
        return frozenset()
    if len(matched) != len(group.members):
        return frozenset()
    return frozenset(entry.id for entry in matched.values())


def check_complete_locks(profile: Profile, entries) -> None:
    identities = {entry.id for entry in entries}
    for lock in profile.locks:
        if identities.intersection(lock.members) and not identities.issuperset(lock.members):
            raise ValueError(f"分组只包含联锁「{lock.title}」的一部分。把其余成员加进分组，或先解除联锁。")


def insert_group_block(profile: Profile, block: list[ProfileEntry], boundary: int | None) -> list[ProfileEntry]:
    selected = {entry.id for entry in block}
    positions = [index for index, entry in enumerate(profile.entries) if entry.id in selected]
    if boundary is None:
        boundary = min(positions, default=len(profile.entries))
    if not 0 <= boundary <= len(profile.entries):
        raise ValueError("无效的分组插入位置。")
    boundary = snap_boundary(entry_units(profile.entries, profile.locks), boundary)
    target = boundary - sum(index < boundary for index in positions)
    entries = [entry for entry in profile.entries if entry.id not in selected]
    entries[target:target] = block
    return entries


def enable_group(
    profile: Profile, group: ModGroup | LibraryLock, installed: list[ResolvedEntry], boundary: int | None = None,
) -> tuple[Profile, int]:
    """Make a single block at the target boundary while retaining entry IDs and completed locks."""
    occupied = members_in_plan(group, profile.entries)
    check_complete_locks(profile, occupied.values())
    locks_by_member = {member: lock for lock in profile.locks for member in lock.members}
    occupied_by_id = {entry.id: entry for entry in occupied.values()}
    selected, skipped, block = set(), 0, []
    used_ids = {entry.id for entry in profile.entries}
    used_installs = {row.mod.key for row in installed if row.mod and row.entry.id in occupied}
    for row in installed:
        existing = occupied.get(row.entry.id)
        if existing:
            if existing.id in selected:
                continue
            lock = locks_by_member.get(existing.id)
            if lock and not isinstance(group, LibraryLock):
                block.extend(occupied_by_id[identity] for identity in lock.members)
                selected.update(lock.members)
            else:
                block.append(existing)
                selected.add(existing.id)
        elif row.mod and row.mod.key not in used_installs:
            entry = ProfileEntry.from_mod(row.mod, pinned=row.entry.pinned_path)
            if row.entry.id not in used_ids:
                entry = replace(entry, id=row.entry.id)
            block.append(entry)
            used_ids.add(entry.id)
            used_installs.add(row.mod.key)
        else:
            skipped += 1
    locked = isinstance(group, LibraryLock) or group.locked
    if locked and (skipped or len(block) != len(group.members)):
        raise ValueError(f"联锁分组「{group.title}」需要匹配全部组员才能加入计划。")
    if not block:
        return profile, skipped

    entries = insert_group_block(profile, block, boundary)
    locks = profile.locks
    if locked:
        locks = [lock for lock in locks if selected.isdisjoint(lock.members)]
        locks.append(ProfileLock(group.title, tuple(entry.id for entry in block)))
    library_locks = [lock for lock in profile.library_locks if lock.id != group.id] if isinstance(
        group, LibraryLock
    ) else profile.library_locks
    return replace(profile, entries=entries, locks=locks, library_locks=library_locks), skipped
