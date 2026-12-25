"""技能市场 ORM 实体（MySQL `skills` 表）——技能包元数据。

技能包 = Agent Skills 格式（`SKILL.md` + 可选 `scripts/`、`references/`、`assets/`、`_meta.json`）。
**文件内容存 MinIO**（bucket `parlant-skills`，key `{skill_id}/{version}/{path}`）；本表只存
元数据 + 文件清单（`files` JSON：path / size / content_type / sha256），供列表/详情/检索。

与 `chat_session`（UserSession/SessionMessage）共享同一个 `Base`——`create_all` 统一建表。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.chat_session import Base

# 技能来源（展示 + 筛选）
SOURCE_PRESET = "preset"  # 平台预置（如东方财富 3 个）
SOURCE_MANUAL = "manual"  # 控制台手动创建（仅 SKILL.md）
SOURCE_ZIP = "zip"  # zip 包导入
SOURCES = (SOURCE_PRESET, SOURCE_MANUAL, SOURCE_ZIP)

# 技能作用域：agent=Agent 级（可被 invoke_skill 工具调用）；system=系统级（仅平台内部流程使用，不暴露给 Agent 工具）
SCOPE_AGENT = "agent"
SCOPE_SYSTEM = "system"
SCOPES = (SCOPE_AGENT, SCOPE_SYSTEM)


class Skill(Base):
    """技能市场技能包元数据（`skills`）。"""

    __tablename__ = "skills"

    # skl_<12hex>（业务 id；SKILL.md frontmatter name 可能后续可变，id 稳定）
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # SKILL.md frontmatter.name（唯一；导入/创建按此去重）
    name: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    category: Mapped[str] = mapped_column(String(64), default="", index=True)
    tags: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    # preset / manual / zip
    source: Mapped[str] = mapped_column(String(16), default=SOURCE_MANUAL, index=True)
    # 作用域：agent（默认，可被 Agent 工具调用）/ system（系统级，不允许 Agent 工具调用）
    scope: Mapped[str] = mapped_column(String(16), default=SCOPE_AGENT, index=True)
    # 是否系统预置（如东方财富 3 技能）：预置技能不允许界面修改/删除（后端也拦截）
    is_preset: Mapped[bool] = mapped_column(Boolean, default=False)
    # 来源包 _meta.json 的 ownerId / slug（有则记，无则空）
    owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    slug: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # SKILL.md frontmatter 要求的运行环境变量（列表，如 ["EASTMONEY_APIKEY"]）
    required_env_vars: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    # 原始 frontmatter（license/compatibility/metadata/credentials 等原样留存）
    frontmatter: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # 技能输出是否参与 evidence_fusion（true=融合为统一证据块；false=完整保留 invoke_skill 原始结果）
    evidence_fusion: Mapped[bool] = mapped_column(Boolean, default=False)
    # 输出契约（frontmatter output_contract / output_contract.json；可选，兼容老技能）
    # 结构见 app/services/skill_contract.py 与 docs/specs/evidence-fusion.md
    output_contract: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # 文件清单 [{path, size, content_type, sha256}]
    files: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    total_size: Mapped[int] = mapped_column(BigInteger, default=0)
    # MinIO 对象前缀（= "{id}/{version}"；文件 key = "{storage_prefix}/{path}"）
    storage_prefix: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)  # active / disabled
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)