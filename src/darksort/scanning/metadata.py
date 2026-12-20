from __future__ import annotations

import os
from pathlib import Path

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from darksort.models import MAX_LOCAL_TITLE_BYTES, Mod, Source
from darksort.scanning.content import RESOURCE_ROOTS

MAX_PROJECT_SIZE = 4 * 1024 * 1024
PREVIEWS = ("preview_icon.png", "preview.png", "preview.jpg", "thumbnail.png", "icon.png")


def read_project_xml(path: Path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_PROJECT_SIZE + 1)
    if len(raw) > MAX_PROJECT_SIZE:
        raise ValueError("project.xml 超过 4 MiB")
    return ElementTree.fromstring(raw)


def game_project_title(project) -> str:
    title = project.find("Title") if project.tag == "project" else None
    return (title.text or "") if title is not None else ""


def _standalone_tool(folder: Path) -> bool:
    """Distinguish an installer folder from a pre-project.xml content mod by names alone."""
    installer = library = False
    try:
        with os.scandir(folder) as entries:
            for item in entries:
                name = item.name.casefold()
                if name in RESOURCE_ROOTS or name == "modfiles.txt":
                    return False
                if item.is_file(follow_symlinks=False):
                    installer |= name in {"install.ps1", "install.cmd", "install.bat"}
                    library |= name.endswith(".dll")
    except OSError:
        return False
    return installer and library


def parse_mod(folder: Path, source: Source) -> Mod:
    warnings: list[str] = []
    fields: dict[str, str] = {}
    tags: list[str] = []
    title = ""
    project = folder / "project.xml"
    standalone_tool = False
    if not project.is_file():
        standalone_tool = source == Source.LOCAL and _standalone_tool(folder)
        if standalone_tool:
            warnings.append(
                "缺少 project.xml，目录含独立安装脚本与 DLL，疑似外部工具。"
                "请查看作者说明，不要直接当作普通 Mod 加入计划。扫描不会运行脚本。"
            )
        else:
            warnings.append("缺少 project.xml，已按旧版 Mod 识别，请核对名称和类别。")
    else:
        try:
            tree = read_project_xml(project)
            title = game_project_title(tree)
            if tree.tag != "project":
                warnings.append("project.xml 根节点不是 project，请核对元数据。")
            elif not title.strip():
                warnings.append("project.xml 缺少有效的 <Title>，请核对标签及内容。")
            elif source == Source.LOCAL and len(title.encode("utf-8")) > MAX_LOCAL_TITLE_BYTES:
                warnings.append(f"project.xml 的 <Title> 超过 {MAX_LOCAL_TITLE_BYTES} 个 UTF-8 字节。")
            for child in tree:
                tag = child.tag.rsplit("}", 1)[-1].casefold()
                if tag == "tags":
                    nodes = list(child) or [child]
                    tags.extend(text for node in nodes if (text := (node.text or "").strip()))
                else:
                    fields[tag] = "".join(child.itertext()).strip()
        except (OSError, ValueError, LookupError, ElementTree.ParseError, DefusedXmlException) as exc:
            warnings.append(f"project.xml 解析失败，已保留目录：{exc}")
    name = title.strip() or fields.get("title") or folder.name
    workshop_id = fields.get("publishedfileid") or None
    if workshop_id and (
        not workshop_id.isascii()
        or not workshop_id.isdecimal()
        or len(workshop_id) > 20
        or not workshop_id.strip("0")
    ):
        warnings.append("PublishedFileId 无效，已忽略。")
        workshop_id = None
    if (
        source == Source.WORKSHOP and folder.name.isascii() and folder.name.isdecimal()
        and len(folder.name) <= 20 and folder.name.strip("0")
    ):
        if workshop_id and workshop_id != folder.name:
            warnings.append("Workshop ID 与安装目录不一致，使用安装目录 ID。")
        workshop_id = folder.name
    version = fields.get("version", "")
    major, minor = fields.get("versionmajor"), fields.get("versionminor")
    if major is not None or minor is not None:
        version = f"{major or '0'}.{minor or '0'}"
    preview = None
    declared = fields.get("previewiconfile", "")
    candidates = [declared] if declared else []
    candidates.extend(PREVIEWS)
    for candidate in dict.fromkeys(candidates):
        image = (folder / candidate.replace("\\", "/")).resolve()
        if not image.is_relative_to(folder.resolve()):
            warnings.append("缩略图路径超出 Mod 目录，已忽略。")
            continue
        if image.is_file():
            preview = str(image)
            break
    if declared and preview is None:
        warnings.append("声明的缩略图不存在，使用默认图标。")
    return Mod(
        path=str(folder.resolve()),
        source=source,
        name=name,
        description=fields.get("itemdescription") or fields.get("itemdescriptionshort", ""),
        tags=tuple(dict.fromkeys(tags)),
        version=version or "未知",
        workshop_id=workshop_id,
        preview_path=preview,
        warnings=tuple(dict.fromkeys(warnings)),
        target_build=fields.get("targetbuild", ""),
        project_title=title,
        standalone_tool=standalone_tool,
    )
