from __future__ import annotations

from collections.abc import Callable, Set
from dataclasses import dataclass, replace
from typing import Any

from darksort.classification import Classification
from darksort.conflicts import DigestCache, analyze_conflicts
from darksort.models import Profile, ResolvedEntry
from darksort.operations import Operation, OperationLog
from darksort.plan_query import PlanLookup, lookup_plan
from darksort.sorting import preview_order

TOOL_VERSION = 1
PLAN_READ = "plan.read"
FILES_READ = "mod_files.read"
QUESTION_LIMIT = 2500


@dataclass(frozen=True)
class ToolResult:
    value: Any = None
    status: str = "succeeded"
    code: str = ""
    message: str = ""
    operation: Operation | None = None

    @property
    def succeeded(self) -> bool:
        return self.status == "succeeded"

    @property
    def failure_message(self) -> str:
        message = self.message or "操作失败。"
        return f"{message}\n操作编号：{self.operation.op_id}" if self.operation else message


@dataclass(frozen=True)
class ModelTool:
    name: str
    description: str
    parameters: dict

    def definition(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters,
        }}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    permission: str
    validate: Callable[[dict], None]
    run: Callable[[dict, Any], ToolResult]
    version: int = TOOL_VERSION
    model: ModelTool | None = None


class ToolRegistry:
    def __init__(self, operations: OperationLog, specs: tuple[ToolSpec, ...]):
        self.operations = operations
        self._specs = {(spec.name, spec.version): spec for spec in specs}
        if len(self._specs) != len(specs):
            raise ValueError("工具名称与版本重复。")
        exposed = [spec for spec in specs if spec.model and spec.version == TOOL_VERSION]
        self._model_tools = {spec.model.name: spec for spec in exposed}
        if len(self._model_tools) != len(exposed):
            raise ValueError("模型工具名称重复。")

    def model_tool(self, name: str) -> ToolSpec | None:
        return self._model_tools.get(name)

    def invoke(
        self, name: str, args: object, *, context: object, permissions: Set[str], source: str,
        version: int = TOOL_VERSION, parent: Operation | None = None,
    ) -> ToolResult:
        spec = self._specs.get((name, version)) if isinstance(name, str) and type(version) is int else None
        operation = self.operations.start(
            spec.name if spec else "tool.unknown", source, parent=parent,
            version=version if spec else None,
        )
        error = None
        if spec is None:
            result = ToolResult(status="invalid", code="TOOL_UNKNOWN", message="工具或版本不可用。")
        elif spec.permission not in permissions:
            result = ToolResult(status="denied", code="TOOL_DENIED", message="本次操作没有工具权限。")
        else:
            try:
                if not isinstance(args, dict):
                    raise ValueError("工具参数必须是对象。")
                spec.validate(args)
            except ValueError as exc:
                result = ToolResult(status="invalid", code="TOOL_INVALID_ARGUMENTS", message=str(exc))
            else:
                try:
                    result = spec.run(args, context)
                except Exception as exc:
                    error = exc
                    result = ToolResult(status="failed", code="TOOL_FAILED", message="工具执行失败。")
        self.operations.record(operation, result.status, code=result.code, error=error)
        return replace(result, operation=operation)


@dataclass(frozen=True)
class LookupContext:
    entries: list[ResolvedEntry]
    classifications: dict[str, Classification]
    previous: PlanLookup | None = None
    selected: str = ""
    metadata_only: bool = False
    aliases: dict[str, str] | None = None


@dataclass(frozen=True)
class SortContext:
    profile: Profile
    entries: list[ResolvedEntry]
    classifications: dict[str, Classification]
    marks: dict


@dataclass(frozen=True)
class ConflictContext:
    entries: list[ResolvedEntry]
    progress: Callable[[int, int, str], None]
    cancelled: Callable[[], bool]
    digest_cache: DigestCache | None = None


def validate_lookup(args: dict) -> None:
    question = args.get("question")
    if set(args) != {"question"} or not isinstance(question, str) or not question.strip():
        raise ValueError("请提供问题文本。")
    if len(question) > QUESTION_LIMIT:
        raise ValueError(f"问题最多 {QUESTION_LIMIT} 字。")


def validate_sort(args: dict) -> None:
    if args.keys() - {"rules_only"} or type(args.get("rules_only", False)) is not bool:
        raise ValueError("排序预览只接收布尔类型的 rules_only。")


def validate_empty(args: dict) -> None:
    if args:
        raise ValueError("文件冲突检查使用当前方案，无需参数。")


def run_lookup(args: dict, context: LookupContext) -> ToolResult:
    return ToolResult(lookup_plan(
        args["question"], context.entries, context.classifications,
        previous=context.previous, selected=context.selected, metadata_only=context.metadata_only,
        aliases=context.aliases if not context.metadata_only else None,
    ))


def run_sort(args: dict, context: SortContext) -> ToolResult:
    return ToolResult(preview_order(
        context.profile, context.entries,
        None if args.get("rules_only", False) else context.classifications,
        **context.marks,
    ))


def run_conflicts(_args: dict, context: ConflictContext) -> ToolResult:
    report = analyze_conflicts(
        context.entries, progress=context.progress, cancelled=context.cancelled,
        digest_cache=context.digest_cache,
    )
    if report.cancelled:
        return ToolResult(report, status="cancelled")
    if report.failed:
        return ToolResult(report, status="failed", code="FILE_CHECK_INCOMPLETE")
    return ToolResult(report)


def core_tools(operations: OperationLog, additional: tuple[ToolSpec, ...] = ()) -> ToolRegistry:
    lookup = ModelTool("plan_lookup", "按名称、当前序号或分类查询当前方案的 Mod 元数据。", {
        "type": "object",
        "properties": {"question": {"type": "string", "maxLength": QUESTION_LIMIT}},
        "required": ["question"],
        "additionalProperties": False,
    })
    return ToolRegistry(operations, (
        ToolSpec("plan.lookup", PLAN_READ, validate_lookup, run_lookup, model=lookup),
        ToolSpec("plan.sort.preview", PLAN_READ, validate_sort, run_sort),
        ToolSpec("conflicts.check", FILES_READ, validate_empty, run_conflicts),
        *additional,
    ))
