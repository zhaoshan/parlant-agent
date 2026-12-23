# 规格与验收标准（docs/specs）

每个新功能/缺陷修复先在此目录（或对应设计文档的 `## 验收标准` 章节）写规格，再实现与写测试。
规则见 `.claude/rules/testing.md`。

## 模板

```markdown
# <功能名> 规格

## 背景与范围
- In scope:
- Out of scope:

## 验收标准（EARS）

| AC 编号 | 验收标准（WHEN/IF/WHILE/WHERE ... THE SYSTEM SHALL ...） | 测试用例（文件::用例） |
|---|---|---|
| AC-XXX-01 | WHEN 用户提交无效邮箱，THE SYSTEM SHALL 返回 400 并附带字段级错误信息 | `tests/test_xxx.py::test_invalid_email_returns_400__AC_XXX_01` |
| AC-XXX-02 | IF 库存不足，THEN THE SYSTEM SHALL 拒绝下单并返回 `INSUFFICIENT_STOCK` | ... |

## 边界/错误/并发/多副本/安全/兼容/可观测检查点
- ...
```

> 要求：每条 AC 可判定、至少对应一个可执行测试；测试文件/用例必须引用 `AC-` 编号。
