"""Interactive, draft-only fixes for documented DD1 companion pairs."""

from dataclasses import replace

from PySide6.QtWidgets import QInputDialog

from darksort.companions import violated_order_rules
from darksort.profiles import resolve_entries
from darksort.sorting import move_entries
from darksort.ui.plan_dialogs import confirmation_dialog


def _proposal(owner, problem, key=None):
    source_id = problem.targets[0][0]
    source = owner.plan_positions[source_id]
    anchor = next(unit for unit in owner.plan_units if source in unit)
    entries = owner.profile.entries
    if key:
        added = owner.new_entries([key])
        if not added:
            raise ValueError("所选前置已不在可用列表，请重新扫描。")
        # Pin a selected copy, otherwise duplicate Workshop installations cannot resolve.
        chosen = replace(added[0], pinned_path=True)
        target_id = chosen.id
        draft = replace(owner.profile, entries=entries[:anchor.stop] + [chosen] + entries[anchor.stop:])
        draft, _ = owner.prepare_activation(draft)
    else:
        target_id = problem.targets[1][0]
        target = owner.plan_positions[target_id]
        before = next(unit.start for unit in owner.plan_units if target in unit)
        draft = replace(owner.profile, entries=move_entries(entries, list(anchor), before))
    resolved = resolve_entries(draft.entries, owner.mods)
    positions = {row.entry.id: i for i, row in enumerate(resolved) if row.mod}
    if target_id not in positions or source_id not in positions or positions[source_id] >= positions[target_id]:
        raise ValueError("现有联锁或待匹配项使建议顺序无法生效，请先核对安装和联锁。")
    marks = owner.rule_marks()
    if violated_order_rules(draft, resolved, marks) - violated_order_rules(owner.profile, owner.resolved, marks):
        raise ValueError("这次调整会违反已有排序规则，未改动方案。请先核对「工具 → 用户规则」。")
    before = owner.plan_positions
    changes = []
    for index, row in enumerate(resolved, 1):
        old = before.get(row.entry.id)
        if old is None:
            changes.append(f"新增 → #{index:02d}  {row.entry.name}")
        elif old + 1 != index:
            changes.append(f"#{old + 1:02d} → #{index:02d}  {row.entry.name}")
    return draft, changes


def resolve_companion(owner, problem):
    if not problem or not problem.companion or problem not in owner.plan_problems:
        return
    action, identifier = problem.companion
    if action == "workshop":
        owner.open_workshop(identifier=identifier)
        return
    context = owner.sort_context()
    selected = None
    if action == "add":
        options = [m for m in owner.mods if m.workshop_id == identifier and m.key in owner.available_keys]
        if not options:
            owner.statusBar().showMessage("可用列表已变化，请重新扫描。", 5000)
            return
        selected = options[0]
        if len(options) > 1:
            choices = [f"{m.source.label} · {m.name}  |  {m.path}" for m in options]
            choice, ok = QInputDialog.getItem(
                owner, "选择前置安装", "存在多份安装，请核对目录：", choices, 0, False,
            )
            if not ok:
                return
            selected = options[choices.index(choice)]
    if not owner.sort_context_matches(context):
        owner.statusBar().showMessage("方案或扫描结果已变化，请重新预览。", 5000)
        return
    try:
        draft, changes = _proposal(owner, problem, selected.key if selected else None)
    except ValueError as exc:
        owner.error("无法调整配套 Mod", str(exc))
        return
    title = "补入前置" if selected else "调整配套顺序"
    introduction = [problem.message, problem.details.partition("\n")[0]]
    if selected:
        introduction.extend([f"选用{selected.source.label}：{selected.name}", selected.path])
    introduction.extend([
        "", "仅修改当前草稿，Ctrl+Z 可撤销。不改存档、订阅或已有规则。",
        "以下按完整计划显示，包括因插入或联锁而顺延的项：", "", *changes,
    ])
    if not confirmation_dialog(owner, "预览" + title, "\n".join(introduction), "应用到草稿"):
        return
    if not owner.sort_context_matches(context) or (selected and selected.key not in owner.available_keys):
        owner.statusBar().showMessage("方案或扫描结果已变化，未应用。请重新预览。", 5000)
        return
    if owner.edit_profile(title, draft):
        owner.jump_to_problem_mod(problem.targets[0][0])
        owner.statusBar().showMessage(f"已{title}，仅修改草稿。Ctrl+Z 可撤销。", 6000)
