"""阶段2.1：agent-definition.json 的 pydantic 模型 + 校验。

依据 agent-definition.json 提炼 Schema（见 plan/阶段2 任务 2.1）。设计原则：
- 全字段可选、extra="ignore"：样本里有大量空/可空字段（relationships/observations/
  experience_criteria 等），Schema 只约束 loader 真正消费的字段，其余容忍。
- 字段名与 JSON 一致（都是 snake_case），无需 alias。
- 校验集中在值语义（枚举取值、id 引用），报错信息清晰。

与 Parlant 实体的映射关系见 app/loader.py（阶段2.3 通用转换器）。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore")


# ---------------------------------------------------------------- agent
class Boundary(_Base):
    allowed: list[str] = Field(default_factory=list)
    prohibited: list[str] = Field(default_factory=list)
    emergency_action: str = ""


class Utterances(_Base):
    greeting: list[str] = Field(default_factory=list)
    preamble: list[str] = Field(default_factory=list)
    system_error_fallback: str = ""
    timeout_fallback: str = ""


class AgentDef(_Base):
    id: str
    name: str = ""
    description: str = ""
    composition_mode: str = "fluid"
    default_language: str = "zh-CN"
    version: str = "1.0.0"
    boundary: Boundary = Field(default_factory=Boundary)
    utterances: Utterances = Field(default_factory=Utterances)
    preamble: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- glossary / canned / variable
class TermDef(_Base):
    id: str
    name: str
    description: str = ""
    synonyms: list[str] | str = Field(default_factory=list)
    bound_to: str = ""
    tags: list[str] = Field(default_factory=list)


class CannedResponseDef(_Base):
    id: str
    template: str = ""
    title: str = ""
    signals: list[str] = Field(default_factory=list)
    usage_context: str = ""
    bound_to: str = ""
    field_dependencies: list[str] = Field(default_factory=list)
    description: str = ""
    tags: list[str] = Field(default_factory=list)


class VariableDef(_Base):
    id: str
    name: str
    type: str = "string"
    description: str = ""
    default_value: Any = None
    freshness_rules: str | None = None
    tool: str = ""
    allowed_values: list[Any] = Field(default_factory=list)
    bound_to: str = ""


class Glossary(_Base):
    glossary: list[TermDef] = Field(default_factory=list)


class CannedResponses(_Base):
    responses: list[CannedResponseDef] = Field(default_factory=list)


class Variables(_Base):
    variables: list[VariableDef] = Field(default_factory=list)


# ---------------------------------------------------------------- guideline / journey
class GuidelineDef(_Base):
    id: str
    condition: str = ""
    action: str | None = ""
    description: str = ""
    criticality: str = "medium"
    priority: int = 0
    enabled: bool = True
    track: bool = True
    composition_mode: str = "fluid"
    journey_ids: list[str] = Field(default_factory=list)
    canned_responses: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    # 检索器绑定（id 列表）：命中该指南时自动触发非 global 检索器（global=true 仍每轮自动跑）。
    # 由 runtime app/extensions/retrieval.py 按 context.state 命中指南判定后执行。
    retrievers: list[str] = Field(default_factory=list)
    variable_conditions: list[Any] = Field(default_factory=list)
    variable_updates_on_match: list[Any] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)

    @field_validator("criticality")
    @classmethod
    def _check_criticality(cls, v: str) -> str:
        if v.lower() not in {"low", "medium", "high"}:
            raise ValueError(f"criticality 取值须为 low/medium/high，收到 '{v}'")
        return v.lower()


class TransitionDef(_Base):
    transition_id: str = ""
    condition: str = ""
    to: str = ""
    timeout_branch: bool = False
    canned_responses: list[str] = Field(default_factory=list)
    variable_conditions: list[Any] = Field(default_factory=list)


class StateDef(_Base):
    id: str
    type: Literal["chat", "tool", "fork"] = "chat"
    title: str = ""
    description: str = ""
    chat_state: str = ""
    tool_instruction: str = ""
    tool_state: list[str] = Field(default_factory=list)
    composition_mode: str = "fluid"
    priority: int = 0
    canned_responses: list[str] = Field(default_factory=list)
    # 检索器绑定（id 列表）：该旅程状态被匹配/激活时自动触发非 global 检索器。
    retrievers: list[str] = Field(default_factory=list)
    transitions: list[TransitionDef] = Field(default_factory=list)
    variable_updates_on_enter: list[Any] = Field(default_factory=list)
    variable_updates_on_exit: list[Any] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)


class JourneyDef(_Base):
    id: str
    title: str = ""
    description: str = ""
    entry_node: str = ""
    triggers: list[str] = Field(default_factory=list)
    composition_mode: str = "fluid"
    priority: int = 0
    states: list[StateDef] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)

    @field_validator("states")
    @classmethod
    def _check_entry_node(cls, v: list[StateDef], info: Any) -> list[StateDef]:
        entry = info.data.get("entry_node")
        if entry and all(s.id != entry for s in v):
            raise ValueError(f"entry_node '{entry}' 不在 states[] 中")
        return v


class Guidelines(_Base):
    guidelines: list[GuidelineDef] = Field(default_factory=list)


class Journeys(_Base):
    journeys: list[JourneyDef] = Field(default_factory=list)



# ---------------------------------------------------------------- evidence fusion (docs/specs/evidence-fusion.md)
class EvidenceWeights(_Base):
    alpha: float = 0.4
    beta: float = 0.5
    gamma: float = 0.1
    delta: float = 0.0

    @field_validator("alpha", "beta", "gamma", "delta")
    @classmethod
    def _non_negative(cls, v: float) -> float:
        if v < 0:
            raise ValueError("证据融合权重必须 >= 0")
        return v


class EvidenceFusionConfig(_Base):
    """证据归一化 / rerank / 融合配置（定义层可选覆盖；缺省走 env/默认值）。"""

    enabled: bool = True
    min_final_score: float = 0.45
    top_k: int = 6
    weights: EvidenceWeights = Field(default_factory=EvidenceWeights)
    use_embedding: bool = True
    use_llm_judge: bool = False
    use_llm_rerank: bool = False
    conflict_tolerance: float = 0.005
    max_items: int = 30
    max_item_chars: int = 600
    max_prompt_chars: int = 12000
    llm_timeout_seconds: float = 8.0
    llm_max_items: int = 12
    max_conflicts: int = 5

    @field_validator("min_final_score", "conflict_tolerance")
    @classmethod
    def _unit_range(cls, v: float, info: Any) -> float:
        lo = 0.0
        hi = 1.0 if info.field_name == "min_final_score" else 0.2
        if not (lo <= v <= hi):
            raise ValueError(f"{info.field_name} 必须在 [{lo}, {hi}] 内")
        return v

    @field_validator("top_k")
    @classmethod
    def _top_k(cls, v: int) -> int:
        if not (1 <= v <= 20):
            raise ValueError("top_k 必须在 [1, 20] 内")
        return v

    @field_validator("max_items")
    @classmethod
    def _max_items(cls, v: int) -> int:
        if not (1 <= v <= 100):
            raise ValueError("max_items 必须在 [1, 100] 内")
        return v

    @field_validator("max_item_chars")
    @classmethod
    def _max_item_chars(cls, v: int) -> int:
        if not (100 <= v <= 2000):
            raise ValueError("max_item_chars 必须在 [100, 2000] 内")
        return v

    @field_validator("max_prompt_chars")
    @classmethod
    def _max_prompt_chars(cls, v: int) -> int:
        if not (1000 <= v <= 50000):
            raise ValueError("max_prompt_chars 必须在 [1000, 50000] 内")
        return v

    @field_validator("llm_timeout_seconds")
    @classmethod
    def _llm_timeout(cls, v: float) -> float:
        if not (1.0 <= v <= 60.0):
            raise ValueError("llm_timeout_seconds 必须在 [1, 60] 内")
        return v

    @field_validator("llm_max_items")
    @classmethod
    def _llm_max_items(cls, v: int) -> int:
        if not (2 <= v <= 30):
            raise ValueError("llm_max_items 必须在 [2, 30] 内")
        return v

    @field_validator("max_conflicts")
    @classmethod
    def _max_conflicts(cls, v: int) -> int:
        if not (1 <= v <= 20):
            raise ValueError("max_conflicts 必须在 [1, 20] 内")
        return v

    @field_validator("weights")
    @classmethod
    def _weights_sum(cls, v: EvidenceWeights) -> EvidenceWeights:
        total = v.alpha + v.beta + v.gamma + v.delta
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"weights 之和必须为 1（当前 {total}）")
        return v


# ---------------------------------------------------------------- tools / retrievers / misc
class ToolDef(_Base):
    id: str
    name: str = ""
    type: str = "builtin"
    source: str = "builtin"
    description: str = ""
    timeout_seconds: float = 30.0
    consequential: bool = True
    input_schema: dict[str, Any] = Field(default_factory=dict)
    # remote 远程服务（source="remote"）专用：通用 HTTP 工具配置
    # （实现见 app/services/http_tools.py —— 每个 remote 工具 = 绑定此配置的闭包）
    method: str = "GET"
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    # 工具结果 → 变量自动回写（仅成功响应；HTTP 失败/超时不动变量）：
    # {变量名: 结果取值路径}，路径基于 ToolResult.data（{"status":.., "data":..}）
    # 点号寻址，支持列表下标（如 "data.items.0.code"）；写入 key=customer_id
    # （客户级覆盖，与 variable_update 一致）。配了它即可摘掉变量上的 tool 绑定，
    # 避免引擎每条消息自动代调外部接口（2026-11-07 排查实证）。
    variable_mappings: dict[str, str] = Field(default_factory=dict)
    # 工具级配置（内置工具用；如 tavily_search 的 {"api_key": "tvly-..."}）。
    # load 时由 builder 登记进 builtin_tools 配置表，调用时按 (agent_id, 工具名) 取用
    # （ToolEntry 全局共享，无法按 agent 闭包捕获配置）。容旧数据 null。
    # ⚠️ 存于定义层 Mongo（明文）——页面按配置字段编辑，文档标注为管理台可见密钥。
    config: dict[str, Any] | None = None


class Tools(_Base):
    tools: list[ToolDef] = Field(default_factory=list)


class RetrieverDef(_Base):
    id: str
    type: str = "ragflow_http"
    title: str = ""
    description: str = ""
    # RAGFlow HTTP 检索（docs/03-production/08-ragflow本地部署.md）：
    # endpoint = API 基址（如 http://localhost/api/v1；代码拼 /retrieval）；
    # api_key = ragflow-xxx（留空回退 runtime 环境变量 RAGFLOW_API_KEY）；
    # dataset_ids = RAGFlow 知识库（Dataset）ID 列表（必填）。
    endpoint: str = ""
    api_key: str = ""
    dataset_ids: list[str] = Field(default_factory=list)
    document_ids: list[str] = Field(default_factory=list)
    top_k: int = 5
    fetch_limit: int | None = None
    min_score: Any = None  # → RAGFlow similarity_threshold；null=用默认 0.2
    min_query_length: int = 2
    timeout_seconds: float = 30.0
    collection: str = ""  # 旧占位字段（已弃用；RAGFlow 用 dataset_ids）
    status: str = "active"  # active 才装配；inactive 跳过
    global_: bool = Field(default=True, alias="global")  # true=Agent 级每轮自动检索


class Retrievers(_Base):
    initialized: bool = False
    context_min_score_default: Any = 0.3
    retrievers: list[RetrieverDef] = Field(default_factory=list)


class RelationshipDef(_Base):
    id: str = ""
    source: str = ""
    target: str = ""
    kind: str = ""


class Relationships(_Base):
    relationships: list[RelationshipDef] = Field(default_factory=list)


class Observations(_Base):
    observations: list[GuidelineDef] = Field(default_factory=list)


# ---------------------------------------------------------------- 顶层定义
class AgentDefinition(_Base):
    """顶层 agent-definition.json，覆盖 loader 消费的全部组件。"""

    agent: AgentDef
    glossary: Glossary = Field(default_factory=Glossary)
    canned_responses: CannedResponses = Field(default_factory=CannedResponses)
    variables: Variables = Field(default_factory=Variables)
    guidelines: Guidelines = Field(default_factory=Guidelines)
    journeys: Journeys = Field(default_factory=Journeys)
    tools: Tools = Field(default_factory=Tools)
    retrievers: Retrievers = Field(default_factory=Retrievers)
    relationships: Relationships = Field(default_factory=Relationships)
    observations: Observations = Field(default_factory=Observations)
    # 证据归一化/rerank/融合配置（可选；缺省继承平台/env 默认，兼容旧定义）
    evidence_fusion: EvidenceFusionConfig | None = None


def parse_definition(data: dict[str, Any]) -> AgentDefinition:
    """解析并校验一份定义；失败抛出 pydantic.ValidationError（含清晰路径）。"""
    return AgentDefinition.model_validate(data)