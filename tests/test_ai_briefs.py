"""Regression tests for local evidence, file choices and scoped suggestions."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from darksort.ai_client import AIError
from darksort.ai_tasks import (
    parse_ai_order,
    preview_ai_order,
    prioritize,
    priority_choices,
    sort_payload,
    sort_scope,
)
from darksort.assistant_brief import (
    MAX_BRIEF_BYTES,
    PlanFacts,
    bounded_lines,
    diagnosis_brief,
    plan_brief,
)
from darksort.author_clues import author_clues
from darksort.classification import Category, Classification
from darksort.conflicts import Conflict, ConflictReport, FileStatus, Provider
from darksort.diagnostics import PlanProblem
from darksort.log_diagnosis import DiagnosticEvidence, DiagnosticGroup, DiagnosticReport
from darksort.models import (
    OrderRule,
    ProfileEntry,
    ProfileLock,
    ResolvedEntry,
    ScanResult,
    WorkshopUpdate,
)
from darksort.plan_query import lookup_plan
from darksort.profiles import ProfileStore
from darksort.sorting import preview_order


def rows(mods):
    return tuple(ResolvedEntry(ProfileEntry.from_mod(m), m) for m in mods)


@pytest.fixture
def case(mods):
    mods = [
        replace(mods[0], name="外观A", skin_targets=("bounty_hunter",)),
        replace(mods[1], name="补丁B", skin_targets=("bounty_hunter",)),
        replace(mods[2], name="数值C", hero_definitions=("bounty_hunter",)),
    ]
    hits = []
    for kind in ("art", "info"):
        providers = []
        relative = f"heroes/bounty_hunter/bounty_hunter.{kind}.darkest"
        for n, mod in enumerate(mods, 1):
            file = Path(mod.path) / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            content = "combat_skill: .id test\n" * n + "note: UNSHARED SCRIPT\n"
            if n == 3 or kind == "info":
                content += "riposte_skill: .id an_action\n"
            file.write_text(content, encoding="utf-8")
            providers.append(Provider(n, mod, relative, file.stat().st_size, kind != "info" or n != 1))
        winner = next(p for p in providers if p.listed)
        hits.append(Conflict(relative, tuple(providers), FileStatus.OVERWRITE, winner))
    updates = [WorkshopUpdate(mods[1].key, 1762426800, 1765465200)]
    return PlanFacts(
        rows(mods), (), ConflictReport(tuple(hits)),
        ScanResult(mods=mods, workshop_checked=2, workshop_updates=updates),
    )


@pytest.mark.parametrize("question", ("＃１和#2谁覆盖#3，能反击吗？", "赏金猎人的数值到底谁生效？", "外观A和补丁B有冲突吗？"))
def test_hero_compare_uses_actual_manifest_and_declared_counts(case, question):
    brief = plan_brief(case, question)
    assert brief.comparison == (1, 2, 3)
    assert "外观预计用 #01" in brief.text and "数值预计用 #02" in brief.text
    assert "#01 未列入清单" in brief.text and "反击声明不一致" in brief.text
    assert "技能声明 3，反击声明 1" in brief.text and "不是游戏内实测" in brief.text
    assert "UNSHARED" not in brief.text and case.rows[0].mod.path not in brief.text
    assert set(brief.entry_ids) == {r.entry.id for r in case.rows}
    assert priority_choices(case.conflicts, brief.comparison)[3] == ((1, 2, 3), "外观、数值")


def test_hero_compare_counts_ids_not_levels_and_skips_ambiguous_values(case):
    _, first, second = case.conflicts.conflicts[1].providers
    first.path.write_text(
        'combat_skill: .id "unique" .level 0 .dmg -80% // .dmg -65%\n'
        'combat_skill: .id varied .level 0 .atk 999\n'
        'riposte_skill: .id "test_a"\n',
        encoding="utf-8",
    )
    second.path.write_text(
        'combat_skill: .id unique .level 0 .dmg -75%\n'
        'combat_skill: .id varied .level 0 .atk 998\n'
        'combat_skill: .id varied .level 0 .atk 997\n'
        'riposte_skill: .id "test_b"\n',
        encoding="utf-8",
    )
    answer = plan_brief(case, "#1 #2 #3 谁覆盖谁").text
    assert "两份的 2 个战斗技能 ID 相同" in answer and "varied 1→2" in answer
    assert ".dmg -80%→-75%" in answer and ".atk" not in answer
    assert "test_a（第 3 行）" in answer and "test_b（第 4 行）" in answer


def test_hero_compare_warns_when_counts_match_but_riposte_ids_differ(case):
    case.conflicts.conflicts[0].winner.path.write_text(
        'riposte_skill: .id "OtherAnimation"\n', encoding="utf-8",
    )
    answer = plan_brief(case, "赏金猎人能反击吗？").text
    assert "反击 ID 不同" in answer and "OtherAnimation" in answer and "an_action" in answer
    assert "反击声明不一致" not in answer


def test_hero_compare_does_not_infer_from_partial_files_or_ambiguous_ids(case):
    first = case.conflicts.conflicts[1].winner.path
    first.write_text('combat_skill: .id one .id two\nriposte_skill: .id "not an id"\n', encoding="utf-8")
    answer = plan_brief(case, "#1 #2 #3 谁覆盖谁").text
    assert "有 ID 未识别" in answer and "数值对照" not in answer and "not an id" not in answer
    first.write_text('combat_skill: .id one\n' + 'x' * 70000 + '\nriposte_skill: .id hidden\n', encoding="utf-8")
    answer = plan_brief(case, "#1 #2 #3 谁覆盖谁").text
    assert "只读前段" in answer and "数值对照" not in answer and "hidden" not in answer
    assert "反击声明不一致" not in answer


def test_hero_compare_avoids_false_certainty_for_missing_files_or_stale_priority(case):
    file = case.conflicts.conflicts[0].winner.path
    file.unlink()
    brief = plan_brief(case, "#1和#2有冲突吗")
    assert "无法读取" in brief.text and "反击声明不一致" not in brief.text
    for report in (None, ConflictReport(failed=True), ConflictReport(cancelled=True)):
        brief = plan_brief(replace(case, conflicts=report), "#1和#2有冲突吗")
        assert not brief.comparison and "尚未完成" in brief.text
        assert "预计生效" not in brief.text
    assert "序号不存在" in plan_brief(case, "#1 #9999 谁在上").text
    assert "选中一个" in plan_brief(case, kind="selection").text
    assert "选中一个" in plan_brief(case, "选中项有冲突吗").text


def test_health_uses_visible_counts_and_flags_expected_patches_without_prescribing_a_swap(mods):
    pair = rows([replace(mods[0], workshop_id="3025352993"), replace(mods[1], workshop_id="2200558948")])
    expected = PlanProblem(
        "warning", "数值文件", "通常覆盖", "按需选择",
        ((pair[0].entry.id, "生效"), (pair[1].entry.id, "被覆盖")),
    )
    hidden = replace(expected, title="已忽略的备注", level="error")
    review = replace(expected, title="待确认", level="review", targets=((pair[0].entry.id, "待核实"),))
    facts = PlanFacts(pair, (expected, hidden, review), ConflictReport(), ScanResult(), ignored={hidden.key})
    brief = plan_brief(facts, "幻术师和莉莉丝谁应该放上面？")
    assert "1/1" in brief.text and "不必" in brief.text and "作者要求" in brief.text
    assert "需处理 0 组" in brief.text and "已忽略的备注" not in brief.text
    assert "待核实 1 组" in brief.text and "警告 1 组" in brief.text
    assert plan_brief(facts, "帮我检查一下mod顺序").title == "方案体检"
    assert "不能判断是否最新" in plan_brief(facts, kind="updates").text
    assert plan_brief(facts, "我的怪物 Mod 有几个？") is None
    assert plan_brief(facts, "DarkSort 有没有更新？") is None


def test_update_scope_excludes_inactive_by_default_and_follows_identity(case):
    current = plan_brief(case, "我有哪些 Mod 需要更新？")
    assert "#02 补丁B" in current.text and "外观A" not in current.text
    assert current.entry_ids == (case.rows[1].entry.id,)
    assert "0 项" in plan_brief(case, "#1 需要更新吗？").text
    assert "本地或未定位" in plan_brief(case, "#3 需要更新吗？").text
    reduced = replace(case, rows=case.rows[:1])
    assert "未启用 · 补丁B" in plan_brief(reduced, kind="updates").text
    assert "补丁B" not in plan_brief(reduced, "哪些 Mod 需要更新").text
    assert "补丁B" in plan_brief(reduced, "全库有哪些更新").text
    assert "不能判断" in plan_brief(replace(case, scan=replace(case.scan, cancelled=True)), kind="updates").text
    assert "序号不存在" in plan_brief(reduced, "它需要更新吗？", previous=current.lookup()).text


def test_snapshot_is_bounded_and_masks_names_and_one_diagnosis_group(case):
    assert len(bounded_lines(["名字" * 700] * 50).encode("utf-8")) <= MAX_BRIEF_BYTES
    source = r"来自D:\PrivateFolder\profiles\record"
    first = DiagnosticEvidence("E001", "app.log", "游戏", "observed", "别组内容")
    selected = DiagnosticEvidence(
        "E007", "app.log", "游戏", "observed", "Could not open EON file key-123",
        related_mods=((case.rows[2].entry.id, case.rows[2].mod.name),), advice=source,
    )
    report = DiagnosticReport((
        DiagnosticGroup("WARN", 2, "L5", "L7", (first,)),
        DiagnosticGroup("ERROR", 1, "L972", "L972", (selected,)),
    ), ("还有别组内容",), 17)
    item = diagnosis_brief(report, case.rows, group=2, secret="key-123")
    assert "[E007]" in item.text and "#03" in item.text
    assert "别组内容" not in item.text and "E001" not in item.text
    assert "PrivateFolder" not in item.text and "key-123" not in item.text
    assert item.report.groups == (report.groups[1],) and not item.report.omitted_groups
    with pytest.raises(ValueError):
        diagnosis_brief(report, case.rows, group=3)


def make_plan(tmp_path, case):
    profile = ProfileStore(tmp_path).new("试验", [row.entry for row in case.rows])
    categories = {
        row.mod.key: Classification(Category.SKIN if i < 2 else Category.HERO, "测试分类")
        for i, row in enumerate(case.rows)
    }
    return profile, categories


def test_partial_json_exposes_only_selected_rows_and_validates_original_ids(tmp_path, case):
    profile, categories = make_plan(tmp_path, case)
    local = preview_order(profile, case.rows, categories)
    only = sort_scope("＃１、#3", 3)
    assert only == (1, 3)
    assert sort_scope("1 至 2；3", 3) == (1, 2, 3)
    payload = sort_payload(profile, case.rows, categories, local, only=only, conflicts=case.conflicts)
    parsed = json.loads(payload)
    assert [row["id"] for row in parsed["mods"]] == [1, 3]
    assert parsed["hero_overrides"][1]["participants"] == [2, 3]
    assert set(parsed["hero_overrides"][1]["declarations"]) == {"3"}
    assert parsed["hero_overrides"][1]["declarations"]["3"]["unique_combat_ids"] == 1
    assert parsed["hero_overrides"][1]["declarations"]["3"]["riposte_ids"] == ["an_action"]
    assert parsed["hero_overrides"][0]["declarations"]["1"]["riposte_skill"] == 0
    assert "补丁B" not in payload and "UNSHARED" not in payload
    parsed_order = parse_ai_order('{"order":[3,1]}', 3, only=only)
    assert parsed_order.order == (3, 2, 1)
    for text in ("2", "0-3", "-1", "1-4", "3-1", "#2、2", "1;2;delete", ",,"):
        with pytest.raises(AIError):
            sort_scope(text, 3)
    for reply in ([1, 2, 3], [1, 1], [1], [3, 2], [True, 3], [3, 1.0]):
        with pytest.raises(AIError):
            parse_ai_order(json.dumps({"order": reply}), 3, only=only)


def test_explicit_priority_distinguishes_a_user_choice_from_model_json(tmp_path, case):
    profile, categories = make_plan(tmp_path, case)
    proposed = parse_ai_order('{"order":[3,1,2],"preferred_file":3}', 3, only=(1, 2, 3))
    original = tuple(profile.entries)
    checked = preview_ai_order(profile, case.rows, categories, proposed, conflicts=case.conflicts)
    assert checked.entries == original  # automatic skin pairing remains on for model proposals
    direct = prioritize(3, 3, (1, 2, 3))
    checked = preview_ai_order(
        profile, case.rows, categories, direct, conflicts=case.conflicts, preferred_file=3,
    )
    assert checked.entries == (original[2], original[0], original[1]) and not checked.blockers
    assert "原 #1 → 原 #3" in checked.notices[1] and "原 #2 → 原 #3" in checked.notices[2]
    assert tuple(profile.entries) == original
    profile.rules = [OrderRule(original[0].reference, original[2].reference),
                     OrderRule(original[1].reference, original[2].reference)]
    denied = preview_ai_order(
        profile, case.rows, categories, direct, conflicts=case.conflicts, preferred_file=3,
    )
    assert denied.blockers and denied.entries == original


def test_partial_order_rejects_broken_locks_and_out_of_scope_moves(tmp_path, case):
    profile, categories = make_plan(tmp_path, case)
    original = tuple(profile.entries)
    profile.locks = [ProfileLock("连着排", (original[0].id, original[1].id))]
    local = preview_order(profile, case.rows, categories)
    with pytest.raises(AIError, match="联锁"):
        sort_payload(profile, case.rows, categories, local, only=(2, 3))
    profile.locks = []
    profile.rules = [OrderRule(original[2].reference, original[0].reference)]
    reversed_pair = parse_ai_order('{"order":[2,1]}', 3, only=(1, 2))
    blocked = preview_ai_order(profile, case.rows, categories, reversed_pair)
    assert blocked.entries == original and blocked.blockers and "范围外" in blocked.blockers[0]
    with pytest.raises(AIError, match="尚未定位"):
        sort_payload(
            profile, (*case.rows[:2], replace(case.rows[2], mod=None)), categories, local, only=(1, 3),
        )


def test_description_clues_are_bounded_local_prose_and_not_new_rules(tmp_path, case):
    text = (
        "not shared\n\n[b]Load order[/b]\nPut this at the very bottom of your load order. "
        "https://private.example/author\n[h2]前置需求[/h2]\n需要测试 DLC 才能加载\n"
    )
    hints = author_clues(text)
    assert hints[0].line == 4 and hints[0].direction == "偏下" and "private" not in hints[0].text
    assert hints[1].line == 6 and "DLC" in hints[1].text
    assert author_clues("Do not put this at the top of the load order.")[0].direction == ""
    assert author_clues("请将本MOD放在最上方")[0].direction == "偏上"
    changed = replace(case.rows[0], mod=replace(case.rows[0].mod, description=text))
    case = replace(case, rows=(changed, *case.rows[1:]))
    health = plan_brief(case, kind="check")
    assert "偏下" in health.text and "见简介第 4 行" in health.text and "not shared" not in health.text
    handout = plan_brief(case, "哪些mod作者要求置顶或置底？")
    assert "bottom" in handout.text and "#01 外观A" in handout.text and "private" not in handout.text
    profile, categories = make_plan(tmp_path, case)
    original = tuple(profile.entries)
    local = preview_order(profile, case.rows, categories)
    payload = json.loads(sort_payload(profile, case.rows, categories, local))
    assert "bottom" in payload["mods"][0]["author_clues"][0]
    assert "not shared" not in str(payload)
    assert not profile.rules and tuple(profile.entries) == original


def test_aliases_improve_local_search_but_are_not_exposed_to_a_tool(case):
    aliases = {case.rows[2].entry.reference: "海星法师"}
    selected = lookup_plan("介绍海星法师", case.rows, {}, aliases=aliases)
    assert selected.focus == case.rows[2].entry.id and "海星法师" not in selected.text
    assert lookup_plan("介绍海星法师", case.rows, {}, aliases=aliases, metadata_only=True) is None
    aliases[case.rows[1].entry.reference] = "海星法师"
    ambiguous = lookup_plan("介绍海星法师", case.rows, {}, aliases=aliases)
    assert not ambiguous.focus and len(ambiguous.matches) == 2
    assert lookup_plan("海星法师 #03", case.rows, {}, aliases=aliases).focus == case.rows[2].entry.id


def test_explicit_compact_ranges_do_not_turn_into_unrelated_global_summaries(case):
    for question in ("#1-3 谁生效？", "1、2和3 有冲突吗？", "#1 至 #3 谁覆盖谁？"):
        result = plan_brief(case, question)
        assert result.title == "核对 #01、#02、#03" and result.comparison == (1, 2, 3)
    assert "序号不存在" in plan_brief(case, "#1-90000 谁生效？").text
