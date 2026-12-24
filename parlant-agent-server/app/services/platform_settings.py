"""平台配置服务：证据融合配置校验 + MySQL 持久化 + 乐观锁（version）。"""

from __future__ import annotations

import logging
from typing import Any

from app.repository.platform_setting_repository import PlatformSettingRepository
from app.utils.log_format import log_info

logger = logging.getLogger(__name__)

ALLOWED_KEYS = frozenset({"evidence_fusion"})

ERR_INVALID = "PLATFORM_SETTING_INVALID"
ERR_NOT_FOUND = "PLATFORM_SETTING_NOT_FOUND"
ERR_CONFLICT = "PLATFORM_SETTING_VERSION_CONFLICT"

_BOOL_FIELDS = {"enabled", "use_embedding", "use_llm_judge", "use_llm_rerank"}
_RANGE_FIELDS: dict[str, tuple[float, float, bool]] = {
    "min_final_score": (0.0, 1.0, False),
    "top_k": (1, 20, True),
    "conflict_tolerance": (0.0, 0.2, False),
    "max_items": (1, 100, True),
    "max_item_chars": (100, 2000, True),
    "max_prompt_chars": (1000, 50000, True),
    "llm_timeout_seconds": (1.0, 60.0, False),
    "llm_max_items": (2, 30, True),
    "max_conflicts": (1, 20, True),
}
_KNOWN_FIELDS = _BOOL_FIELDS | set(_RANGE_FIELDS) | {"weights"}
_WEIGHT_FIELDS = ("alpha", "beta", "gamma", "delta")


class PlatformSettingError(Exception):
    def __init__(self, status_code: int, detail: str, error_code: str) -> None:
        self.status_code = status_code
        self.detail = detail
        self.error_code = error_code
        super().__init__(detail)


def validate_platform_value(key: str, value: Any) -> None:
    if key not in ALLOWED_KEYS:
        raise PlatformSettingError(404, f"未知平台配置 key：{key}", ERR_NOT_FOUND)
    if not isinstance(value, dict):
        raise PlatformSettingError(422, "value 必须是 JSON 对象", ERR_INVALID)
    if key == "evidence_fusion":
        unknown = set(value.keys()) - _KNOWN_FIELDS
        if unknown:
            raise PlatformSettingError(422, f"evidence_fusion 含未知字段：{sorted(unknown)}", ERR_INVALID)
        for name in _BOOL_FIELDS:
            if name in value and not isinstance(value[name], bool):
                raise PlatformSettingError(422, f"{name} 必须是 bool", ERR_INVALID)
        for name, (lo, hi, is_int) in _RANGE_FIELDS.items():
            if name not in value:
                continue
            raw = value[name]
            if isinstance(raw, bool) or (is_int and not isinstance(raw, int)):
                raise PlatformSettingError(422, f"{name} 类型非法", ERR_INVALID)
            if not isinstance(raw, (int, float)) or not (lo <= raw <= hi):
                raise PlatformSettingError(422, f"{name} 超出范围 [{lo}, {hi}]", ERR_INVALID)
        if "weights" in value:
            weights = value["weights"]
            if not isinstance(weights, dict) or set(weights.keys()) != set(_WEIGHT_FIELDS):
                raise PlatformSettingError(
                    422, f"weights 必须包含且仅包含 {list(_WEIGHT_FIELDS)}", ERR_INVALID
                )
            total = 0.0
            for name in _WEIGHT_FIELDS:
                w = weights[name]
                if isinstance(w, bool) or not isinstance(w, (int, float)) or w < 0:
                    raise PlatformSettingError(422, f"weights.{name} 必须 >=0 的数字", ERR_INVALID)
                total += float(w)
            if abs(total - 1.0) > 1e-6:
                raise PlatformSettingError(422, f"weights 之和必须为 1（当前 {total}）", ERR_INVALID)


class PlatformSettingsService:
    def __init__(self, repo: PlatformSettingRepository) -> None:
        self._repo = repo

    async def list_all(self) -> dict[str, Any]:
        rows = await self._repo.list_all()
        return {r["key"]: r for r in rows}

    async def get(self, key: str) -> dict[str, Any] | None:
        return await self._repo.get(key)

    async def get_value(self, key: str) -> dict[str, Any]:
        row = await self._repo.get(key)
        if not row or not isinstance(row.get("value"), dict):
            return {}
        return row["value"]

    async def update(
        self,
        key: str,
        value: dict[str, Any],
        *,
        expected_version: int | None = None,
        operator: str | None = None,
    ) -> dict[str, Any]:
        if key not in ALLOWED_KEYS:
            raise PlatformSettingError(404, f"未知平台配置 key：{key}", ERR_NOT_FOUND)
        validate_platform_value(key, value)
        existing = await self._repo.get(key)
        if existing is None:
            if expected_version is not None:
                raise PlatformSettingError(
                    409, f"平台配置未初始化（期望 version={expected_version}）", ERR_CONFLICT
                )
            row = await self._repo.create(key, value, operator)
            log_info(logger, "platform-settings", f"创建平台配置 key={key} version={row['version']}")
            return row
        current_version = int(existing["version"])
        if expected_version is None or expected_version != current_version:
            raise PlatformSettingError(
                409,
                f"版本冲突：当前 version={current_version}，请刷新后重试",
                ERR_CONFLICT,
            )
        updated = await self._repo.update_atomic(key, value, current_version, operator)
        if updated is None:
            raise PlatformSettingError(409, "版本冲突：配置已被并发修改", ERR_CONFLICT)
        log_info(
            logger,
            "platform-settings",
            f"更新平台配置 key={key} version={updated['version']}",
        )
        return updated
