"""/api/skills/* —— 技能市场（技能包 CRUD / zip 导入 / 文件内容 / 下载）。

- 元数据 MySQL `skills`；文件内容 MinIO（bucket `parlant-skills`，key `{skill_id}/{version}/{path}`）
- 读（列表/详情/文件/下载）：AGENT_READ；写（创建/导入/更新/删除）：AGENT_BUILD
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.authz import AGENT_BUILD, AGENT_READ, AuthorizationContext, require
from app.services.skills import SkillError

skills_router = APIRouter(prefix="/api/skills", tags=["skills"])


def _svc(request: Request) -> Any:
    return request.app.state.skill_service


def _http(exc: SkillError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


class SkillCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=64, description="技能名（SKILL.md frontmatter name）")
    description: str = Field(default="", description="技能描述（何时使用）")
    instructions: str = Field(default="", description="SKILL.md 正文（Markdown 使用说明）")
    category: str = Field(default="", description="分类（如 金融数据）")
    tags: list[str] = Field(default_factory=list)
    version: str = Field(default="1.0.0")
    scope: str = Field(default="agent", description="技能作用域：agent（可被 Agent 工具调用）/ system（系统级，仅平台内部）")


class SkillUpdateBody(BaseModel):
    description: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    status: str | None = Field(default=None, description="active | disabled")
    evidence_fusion: bool | None = Field(default=None, description="输出是否参与证据融合（false=完整保留）")


@skills_router.get("")
async def list_skills(
    request: Request,
    q: str | None = None,
    category: str | None = None,
    source: str | None = None,
    scope: str | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
    ctx: AuthorizationContext = Depends(require(AGENT_READ)),
) -> dict[str, Any]:
    """技能列表（MySQL 元数据；关键词匹配 name/description/category/tags）。"""
    return await _svc(request).list(
        q=q, category=category, source=source, scope=scope, status=status, limit=limit, offset=offset
    )


@skills_router.post("")
async def create_skill(
    body: SkillCreateBody,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    """手动创建技能：填 name/description/instructions → 生成 SKILL.md 并存 MinIO。"""
    try:
        return await _svc(request).create_manual(
            name=body.name,
            description=body.description,
            instructions=body.instructions,
            category=body.category,
            tags=body.tags,
            version=body.version,
            scope=body.scope,
            operator=ctx.user_id,
        )
    except SkillError as exc:
        raise _http(exc) from exc


@skills_router.post("/import")
async def import_skill(
    request: Request,
    file: UploadFile = File(..., description="技能 zip 包（SKILL.md 位于根目录或单一顶层目录）"),
    category: str = Form(default=""),
    tags: str = Form(default="", description="逗号分隔标签"),
    overwrite: bool = Form(default=False),
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    """导入技能 zip 包：解析 SKILL.md frontmatter → 元数据存 MySQL，文件存 MinIO。"""
    data = await file.read()
    tag_list = [t.strip() for t in tags.replace("，", ",").split(",") if t.strip()]
    try:
        return await _svc(request).import_zip(
            data,
            category=category.strip(),
            tags=tag_list,
            overwrite=overwrite,
            operator=ctx.user_id,
        )
    except SkillError as exc:
        raise _http(exc) from exc


class SkillContractBody(BaseModel):
    output_contract: dict[str, Any] | None = None


class SkillPreviewBody(BaseModel):
    output: str = Field(default="", max_length=600_000, description="技能试运行输出文本")


@skills_router.put("/{skill_id}/output-contract")
async def update_skill_output_contract(
    skill_id: str,
    body: SkillContractBody,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    """编辑技能输出契约（预置技能禁止；非法契约返回 SKILL_INVALID_SPEC）。"""
    try:
        return await _svc(request).update_output_contract(skill_id, body.output_contract)
    except SkillError as exc:
        raise _http(exc) from exc


@skills_router.post("/{skill_id}/parse-preview")
async def preview_skill_output(
    skill_id: str,
    body: SkillPreviewBody,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_READ)),
) -> dict[str, Any]:
    """按当前技能契约/通用解析预览输出（试运行 UI 用）。"""
    try:
        return await _svc(request).preview_output(skill_id, body.output)
    except SkillError as exc:
        raise _http(exc) from exc


@skills_router.get("/{skill_id}")
async def get_skill(
    skill_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_READ)),
) -> dict[str, Any]:
    """技能详情：元数据 + SKILL.md 全文 + 文件清单。"""
    try:
        return await _svc(request).get(skill_id)
    except SkillError as exc:
        raise _http(exc) from exc


class SkillTestBody(BaseModel):
    input: str = Field(default="", max_length=4000, description="传给技能脚本的输入文本")


@skills_router.get("/{skill_id}/preflight")
async def preflight_skill(
    skill_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_READ)),
) -> dict[str, Any]:
    """技能预检：执行契约（entry/input_mode/timeout）校验 + Python 语法检查 + env 告警。"""
    try:
        return await _svc(request).preflight(skill_id)
    except SkillError as exc:
        raise _http(exc) from exc


@skills_router.post("/{skill_id}/test")
async def test_skill(
    skill_id: str,
    body: SkillTestBody,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    """试运行技能（管理台用）：按 id/name 执行，返回 {status, output|error, ...}。"""
    try:
        return await _svc(request).invoke(skill_id, body.input)
    except SkillError as exc:
        raise _http(exc) from exc


@skills_router.get("/{skill_id}/file")
async def get_skill_file(
    skill_id: str,
    path: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_READ)),
) -> dict[str, Any]:
    """读取技能内单个文件内容（文本预览）。"""
    try:
        return await _svc(request).get_file(skill_id, path)
    except SkillError as exc:
        raise _http(exc) from exc


@skills_router.get("/{skill_id}/download")
async def download_skill(
    skill_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_READ)),
) -> Response:
    """下载技能 zip 包（解压即得技能目录）。"""
    try:
        filename, data = await _svc(request).build_zip(skill_id)
    except SkillError as exc:
        raise _http(exc) from exc
    from urllib.parse import quote

    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@skills_router.put("/{skill_id}")
async def update_skill(
    skill_id: str,
    body: SkillUpdateBody,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    """更新技能元数据（description/category/tags/status）。"""
    try:
        return await _svc(request).update(
            skill_id,
            description=body.description,
            category=body.category,
            tags=body.tags,
            status=body.status,
            evidence_fusion=body.evidence_fusion,
            operator=ctx.user_id,
        )
    except SkillError as exc:
        raise _http(exc) from exc


@skills_router.delete("/{skill_id}")
async def delete_skill(
    skill_id: str,
    request: Request,
    ctx: AuthorizationContext = Depends(require(AGENT_BUILD)),
) -> dict[str, Any]:
    """删除技能（MySQL 元数据 + MinIO 该技能目录下全部对象）。"""
    try:
        return await _svc(request).delete(skill_id)
    except SkillError as exc:
        raise _http(exc) from exc