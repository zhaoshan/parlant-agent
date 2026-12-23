# Web Widget 渠道：域名白名单与会话令牌（存量能力补规格）

- **需求范围**：安全边界 / 输入校验 / 错误处理（渠道接入鉴权）
- **规格来源**：`docs/03-production/07-web-widget渠道接入.md` §安全模型；`parlant-agent-server/app/routers/widget.py`
- **被测对象**：`_origin_allowed(origin, allowed_domains)`、`_make_token(secret, session_id)`
- **说明**：这是对**已实现能力**的追溯验收标准（characterization spec），不改变现有行为。

## 验收标准（EARS）

| AC 编号 | 需求范围 | 验收标准 | 测试用例 |
|---|---|---|---|
| AC-WIDGET-01 | 功能主路径 / 输入边界 | WHEN Origin 的 hostname 与 `allowed_domains` 中某条目大小写不敏感地完全相等（比较只看 host，忽略 scheme/端口/路径），THE SYSTEM SHALL 允许该 Origin（返回 True） | `tests/test_widget_origin.py::test_exact_host_match_ignores_scheme_port_path__AC_WIDGET_01` |
| AC-WIDGET-02 | 安全边界 / 输入边界 | WHEN 白名单条目为 `*.example.com` 形式，THE SYSTEM SHALL 允许 host 等于 `example.com` 或以 `.example.com` 结尾的子域名，且拒绝形如 `notexample.com` / `example.com.evil.com` 的欺骗域名 | `tests/test_widget_origin.py::test_wildcard_suffix_match_and_spoofing__AC_WIDGET_02` |
| AC-WIDGET-03 | 安全边界（设计接受的风险） | IF `allowed_domains` 为空列表，THEN THE SYSTEM SHALL 不限制 Origin（直接返回 True；非浏览器客户端伪造 Origin 为设计接受的边界，见设计文档） | `tests/test_widget_origin.py::test_empty_whitelist_allows_any_origin__AC_WIDGET_03` |
| AC-WIDGET-04 | 错误处理 / 安全 | IF 白名单非空且请求缺少 Origin/Referer（origin 为 None 或空串），THEN THE SYSTEM SHALL 拒绝（返回 False → 上层 403） | `tests/test_widget_origin.py::test_missing_origin_denied_when_whitelist_non_empty__AC_WIDGET_04` |
| AC-WIDGET-05 | 错误处理 / 输入边界 | WHEN Origin hostname 与白名单所有条目均不匹配，或 Origin 无法解析出 hostname，或白名单条目全为空白串，THE SYSTEM SHALL 拒绝（返回 False；空白条目被忽略） | `tests/test_widget_origin.py::test_mismatch_malformed_and_blank_entries_denied__AC_WIDGET_05` |
| AC-WIDGET-06 | 功能主路径 / 安全 | WHEN 使用部署实例 secret 与会话 session_id 生成 widget_token，THE SYSTEM SHALL 产出确定性的 `HMAC-SHA256(secret, session_id)` 十六进制前 32 字符，且 secret 或 session_id 任一变化都会改变令牌 | `tests/test_widget_origin.py::test_make_token_deterministic_hmac__AC_WIDGET_06` |
