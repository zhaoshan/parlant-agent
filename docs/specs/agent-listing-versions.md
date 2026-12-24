# Agent 列表版本选择修复

- **AC-LIST-01**：WHEN 某 Agent 存在 `published` 版本（即使旧 `archived` 版本的 `updated_at` 更新），`GET /api/agents` 列表的 `name/description/summary` SHALL 取 `draft`（若有）或当前 `published` 版本定义，不得取旧 `archived` 版本。
- **AC-LIST-02**：WHEN 存在 `draft` 版本，列表的 `name/description/latest_version/latest_status` SHALL 以 `draft` 为准；`published_version` 仍返回当前已发布版本。
