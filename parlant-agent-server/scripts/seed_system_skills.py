"""预置系统级技能（scope=system，不供 Agent 工具调用）：会话诊断 SOP。

运行：cd parlant-agent-server && .venv/bin/python scripts/seed_system_skills.py
幂等：source=preset + overwrite=True 覆盖同名系统技能。
"""

from __future__ import annotations

import asyncio
import io
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.boundary import MinioClient
from app.config import get_settings
from app.databases import MySqlConnection
from app.models.skill import SCOPE_SYSTEM, SOURCE_PRESET
from app.repository.skill_repository import SkillRepository
from app.services.diagnosis import DEFAULT_DIAGNOSIS_SOP
from app.services.skills import SkillService


async def main() -> None:
    settings = get_settings()
    mysql = MySqlConnection(settings.mysql_uri)
    repo = SkillRepository(mysql)
    await repo.ensure_schema()
    storage = MinioClient(
        settings.minio_endpoint,
        settings.minio_access_key,
        settings.minio_secret_key,
        settings.minio_secure,
    )
    await asyncio.to_thread(storage.ensure_bucket, settings.minio_skills_bucket)
    svc = SkillService(repo, storage, settings.minio_skills_bucket)

    md = (
        "---\n"
        "name: session_diagnosis\n"
        "description: 系统级会话诊断 SOP：按轮核验客服 Agent 回复是否符合预期，定位失败模式并给出原因与建议"
        "（仅平台会话诊断流程使用，不供 Agent 工具调用）。\n"
        "---\n\n" + DEFAULT_DIAGNOSIS_SOP + "\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SKILL.md", md.encode("utf-8"))
    row = await svc.import_zip(
        buf.getvalue(),
        category="系统诊断",
        tags=["系统级", "会话诊断"],
        overwrite=True,
        source=SOURCE_PRESET,
        scope=SCOPE_SYSTEM,
        preset=True,
        operator="seed",
    )
    print(f"✅ seeded system skill {row['name']} scope={row.get('scope')} id={row['id']} files={row['file_count']}")
    await mysql.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
