"""预置东方财富 3 个技能到技能市场（financial-data / financial-search / select-stock）。

数据源：https://github.com/meission/eastmoney/tree/master/skills（GitHub Contents API 递归拉取）
写入：MySQL `skills`（元数据）+ MinIO bucket（文件内容，见 server .env 的 MINIO_* 配置）
标记：source=preset、category=金融数据、tags=[东方财富, 金融数据]

运行（MinIO S3 API 可达后；幂等：同名技能 overwrite=True 覆盖）：
    cd parlant-agent-server && .venv/bin/python scripts/seed_eastmoney_skills.py
"""

from __future__ import annotations

import asyncio
import base64
import io
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.boundary import MinioClient  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.databases import MySqlConnection  # noqa: E402
from app.models.skill import SOURCE_PRESET  # noqa: E402
from app.repository.skill_repository import SkillRepository  # noqa: E402
from app.services.skills import SkillService  # noqa: E402

GH_API = "https://api.github.com/repos/meission/eastmoney/contents"
GH_REF = "master"
SKILL_DIRS = ["financial-data", "financial-search", "select-stock"]


async def _collect_files(client: httpx.AsyncClient, dir_path: str, prefix: str = "") -> dict[str, bytes]:
    """递归拉取目录下全部文件：{相对路径: bytes}。"""
    r = await client.get(f"{GH_API}/{dir_path}", params={"ref": GH_REF})
    r.raise_for_status()
    items: list[dict[str, Any]] = r.json()
    files: dict[str, bytes] = {}
    for it in items:
        name = it["name"]
        rel = f"{prefix}{name}"
        if it["type"] == "dir":
            files.update(await _collect_files(client, f"{dir_path}/{name}", f"{rel}/"))
        elif it["type"] == "file":
            # 逐文件走 contents API（返回 base64 content）；raw.githubusercontent.com 可能超时/被限
            fr = await client.get(f"{GH_API}/{dir_path}/{name}", params={"ref": GH_REF})
            fr.raise_for_status()
            fd = fr.json()
            if fd.get("encoding") == "base64" and fd.get("content"):
                files[rel] = base64.b64decode(fd["content"])
            else:
                raw = await client.get(fd["download_url"])
                raw.raise_for_status()
                files[rel] = raw.content
    return files



def _patch_financial_data_script(files: dict[str, bytes]) -> dict[str, bytes]:
    """修正 upstream query.py 的返回路径判断：表格实际在 data.data.searchDataResultDTO.dataTableDTOList。

    上游只检查 data.dataTableDTOList → 任何查询都打印「查询结果为空」（2026-12-21 实测）。
    预置技能只读，故在 seed 时打补丁（幂等：已修正则原样返回）。
    """
    key = "scripts/query.py"
    if key not in files:
        return files
    src = files[key].decode("utf-8", errors="replace")
    old = '        # 检查是否有数据返回\n        if not result.get("data") or not result["data"].get("dataTableDTOList"):\n            print("查询结果为空，建议到东方财富妙想AI查询更详细的信息。")\n            sys.exit(0)'
    new = '        # 检查是否有数据返回（东财接口把表格放在 data.data.searchDataResultDTO.dataTableDTOList）\n        def _find_tables(obj):\n            if isinstance(obj, dict):\n                if isinstance(obj.get("dataTableDTOList"), list) and obj["dataTableDTOList"]:\n                    return obj["dataTableDTOList"]\n                for v in obj.values():\n                    found = _find_tables(v)\n                    if found:\n                        return found\n            elif isinstance(obj, list):\n                for v in obj:\n                    found = _find_tables(v)\n                    if found:\n                        return found\n            return []\n        if not _find_tables(result):\n            print("查询结果为空，建议到东方财富妙想AI查询更详细的信息。")\n            sys.exit(0)'
    if old not in src:
        return files
    files = dict(files)
    files[key] = src.replace(old, new).encode("utf-8")
    return files


def _patch_select_stock_script(files: dict[str, bytes]) -> dict[str, bytes]:
    """修正 upstream stock_screen.py 的返回结构判断（2026-12-22 实测）。

    实际结构：`data.data.responseCode == "100"`，结果在 `data.data.allResults.result`
    （columns/dataList/total），totalCondition 是字符串；上游按 `data.code == "100"` +
    `data.data.result` 解析 → 任何查询都失败。
    """
    key = "scripts/stock_screen.py"
    if key not in files:
        return files
    src = files[key].decode("utf-8", errors="replace")
    if "ordered_keys" in src:
        return files
    start = src.find("        # 检查接口状态")
    end = src.find('        if not result_data.get("dataList"):')
    if start < 0 or end < 0 or end < start:
        return files
    new_block = (
        "        # 检查接口状态（实际结构：data.data.responseCode == \"100\"，结果在 allResults.result）\n"
        "        if result.get(\"status\") != 0:\n"
        "            print(f\"接口请求失败: {result.get('message', '未知错误')}\")\n"
        "            sys.exit(1)\n"
        "        inner = (result.get(\"data\") or {}).get(\"data\") or {}\n"
        "        if str(inner.get(\"responseCode\")) != \"100\":\n"
        "            print(\"选股查询失败，建议到东方财富妙想AI进行选股。\")\n"
        "            print(f\"错误信息: {inner.get('message') or result.get('message', '未知错误')}\")\n"
        "            sys.exit(1)\n"
        "        result_data = (inner.get(\"allResults\") or {}).get(\"result\") or {}\n"
    )
    src = src[:start] + new_block + src[end:]
    old_cond = (
        "        total_condition = result[\"data\"][\"data\"].get(\"totalCondition\", {})\n"
        "        if total_condition.get(\"describe\"):\n"
        "            print(f\"🔍 筛选条件: {total_condition['describe']}\\n\")\n"
    )
    new_cond = (
        "        total_condition = inner.get(\"totalCondition\", {})\n"
        "        describe = total_condition.get(\"describe\") if isinstance(total_condition, dict) else total_condition\n"
        "        if describe:\n"
        "            print(f\"🔍 筛选条件: {describe}\\n\")\n"
    )
    if old_cond in src:
        src = src.replace(old_cond, new_cond)
    # 预览/CSV 按 columns 顺序输出列（dataList 行内 dict 键顺序无语义，上游直接遍历 keys 会乱序）
    old_colmap = '        column_map = {col["key"]: col["title"] for col in columns}\n'
    new_colmap = '        column_map = {col["key"]: col["title"] for col in columns}\n'
    if old_colmap in src:
        src = src.replace(old_colmap, new_colmap, 1)
    if "ordered_keys" not in src:
        old_dl = '        data_list = result_data["dataList"]\n'
        new_dl = (
            '        data_list = result_data["dataList"]\n'
            '        ordered_keys = [col["key"] for col in columns if col["key"] in data_list[0]]\n'
        )
        if old_dl in src:
            src = src.replace(old_dl, new_dl, 1)
    old_headers = '        headers = [column_map[key] for key in data_list[0].keys() if key in column_map]\n'
    new_headers = '        headers = [column_map[key] for key in ordered_keys]\n'
    if old_headers in src:
        src = src.replace(old_headers, new_headers)
    old_row = '            row_data = [str(row[key]) for key in data_list[0].keys() if key in column_map]\n'
    new_row = '            row_data = [str(row.get(key, "")) for key in ordered_keys]\n'
    if old_row in src:
        src = src.replace(old_row, new_row)
    old_csv = '                csv_row = {column_map[key]: value for key, value in row.items() if key in column_map}\n'
    new_csv = '                csv_row = {column_map[key]: row.get(key, "") for key in ordered_keys}\n'
    if old_csv in src:
        src = src.replace(old_csv, new_csv)
    files = dict(files)
    files[key] = src.encode("utf-8")
    return files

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
    try:
        await asyncio.to_thread(storage.ensure_bucket, settings.minio_skills_bucket)
    except Exception as exc:  # noqa: BLE001
        print(f"MinIO 不可达（{settings.minio_endpoint}）：{type(exc).__name__}: {exc}")
        print("请确认 MINIO_ENDPOINT 指向 S3 API 端口且已开放后重试")
        await mysql.engine.dispose()
        raise SystemExit(1)

    svc = SkillService(repo, storage, settings.minio_skills_bucket)
    async with httpx.AsyncClient(
        timeout=60,
        trust_env=False,
        headers={"User-Agent": "parlant-agent-seed-skills"},
    ) as client:
        for d in SKILL_DIRS:
            files = await _collect_files(client, f"skills/{d}")
            if d == "financial-data":
                files = _patch_financial_data_script(files)
            elif d == "select-stock":
                files = _patch_select_stock_script(files)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for rel, data in files.items():
                    zf.writestr(f"{d}/{rel}", data)
            row = await svc.import_zip(
                buf.getvalue(),
                category="金融数据",
                tags=["东方财富", "金融数据"],
                overwrite=True,
                source=SOURCE_PRESET,
                operator="seed",
            )
            print(f"✅ seeded {row['name']} v{row['version']} id={row['id']} files={row['file_count']}")
    await mysql.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())