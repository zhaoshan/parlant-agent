"""RAGFlow 检索器（retrievers[].type = "ragflow_http"）——HTTP 检索 + 结果整理。

RAGFlow v1.0.0 HTTP API：POST {endpoint}/retrieval（docs/references/http_api_reference.md
「Retrieve chunks」）：

    body:     {"question": ..., "dataset_ids": [...], "page_size": N,
               "similarity_threshold": 0.2, "document_ids": [...]}
    response: {"code": 0, "data": {"chunks": [{"content", "document_keyword",
               "similarity", "dataset_id", "document_id", ...}], "total": N}}

配置在定义层 `retrievers.retrievers[]`（RetrieverDef，见 app/models/definition.py）：
- endpoint: RAGFlow API 基址，如 http://localhost/api/v1（代码拼 /retrieval）
- api_key: ragflow-xxx；留空回退 runtime 环境变量 RAGFLOW_API_KEY
- dataset_ids: 知识库 ID 列表（必填，否则视为未配置跳过）
- top_k: 返回 chunk 数；min_score → similarity_threshold；timeout_seconds 超时
- status=active 才生效；global=true → Agent 级（每轮自动检索，见 app/extensions/retrieval.py）

失败策略（与 remote 工具一致）：网络/超时/HTTP 错误/code≠0 → 记 warning 返回 None，
不打断对话（不注入任何检索数据）。
"""

from __future__ import annotations

import os
from typing import Any

import httpx
import structlog

from app.models.definition import RetrieverDef

logger = structlog.get_logger()

# 单 chunk 截断字数（prompt token 预算）：检索结果 data 会原样进 STAGED EVENTS
MAX_CHUNK_CHARS = 500


def resolve_api_key(retriever: RetrieverDef) -> str:
    """API Key：定义层配置优先，回退 runtime 环境变量 RAGFLOW_API_KEY。"""
    return (retriever.api_key or "").strip() or os.environ.get("RAGFLOW_API_KEY", "").strip()


def is_configured(retriever: RetrieverDef) -> bool:
    """可参与装配的检索器：active + endpoint + dataset_ids + api_key 齐全。"""
    return (
        (retriever.status or "active") == "active"
        and bool((retriever.endpoint or "").strip())
        and bool(retriever.dataset_ids)
        and bool(resolve_api_key(retriever))
    )


def _truncate(text: str) -> str:
    text = text or ""
    return text if len(text) <= MAX_CHUNK_CHARS else text[:MAX_CHUNK_CHARS] + "…"


async def retrieve(retriever: RetrieverDef, query: str) -> dict[str, Any] | None:
    """执行一次 RAGFlow 检索，返回注入 LLM 的 data（{results, total}）；失败/无结果返回 None。"""
    query = (query or "").strip()
    if not query or len(query) < int(retriever.min_query_length or 0):
        return None
    api_key = resolve_api_key(retriever)
    if not api_key:
        logger.warning(f"[retriever:{retriever.id}] 无 api_key（定义层未填且 env RAGFLOW_API_KEY 未设），跳过")
        return None

    endpoint = (retriever.endpoint or "").rstrip("/")
    url = endpoint if endpoint.endswith("/retrieval") else f"{endpoint}/retrieval"
    top_k = max(1, int(retriever.top_k or 5))
    page_size = max(top_k, int(retriever.fetch_limit or 0))
    body: dict[str, Any] = {
        "question": query,
        "dataset_ids": list(retriever.dataset_ids),
        "page_size": page_size,
    }
    if retriever.document_ids:
        body["document_ids"] = list(retriever.document_ids)
    if retriever.min_score is not None:
        try:
            body["similarity_threshold"] = float(retriever.min_score)
        except (TypeError, ValueError):
            pass
    timeout = float(retriever.timeout_seconds or 30.0)

    try:
        # trust_env=False：本机 127.0.0.1 请求不能被系统代理劫持（同 http_tools 约定）
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await client.post(
                url,
                json=body,
                headers={"Authorization": f"Bearer {api_key}"},
            )
        # HTTP 200 也可能是业务错误（code≠0），需分开判断
        payload = resp.json() if resp.content else {}
    except Exception as exc:  # noqa: BLE001 - 检索失败不打断对话
        logger.warning(f"[retriever:{retriever.id}] 请求失败 {type(exc).__name__}: {exc} | {url}")
        return None

    if resp.status_code >= 400:
        logger.warning(
            f"[retriever:{retriever.id}] HTTP {resp.status_code}: {url} -> {str(payload)[:200]}"
        )
        return None
    if str(payload.get("code")) != "0":
        logger.warning(
            f"[retriever:{retriever.id}] RAGFlow 业务错误 code={payload.get('code')} "
            f"message={payload.get('message')!r}"
        )
        return None

    data = payload.get("data") or {}
    chunks = data.get("chunks") or []
    results: list[dict[str, Any]] = []
    for chunk in chunks:
        try:
            score: float | None = float(chunk.get("similarity"))
        except (TypeError, ValueError):
            score = None
        results.append(
            {
                "content": _truncate(str(chunk.get("content") or "")),
                "source": chunk.get("document_keyword") or chunk.get("document_id") or "",
                "score": round(score, 4) if score is not None else None,
            }
        )
    # 相似度降序（None 垫底），截断 top_k
    results.sort(key=lambda x: (x["score"] is None, -(x["score"] or 0.0)))
    results = results[:top_k]
    if not results:
        logger.info(f"[retriever:{retriever.id}] query={query[:40]!r} -> 0 条命中")
        return None

    logger.info(
        f"[retriever:{retriever.id}] query={query[:40]!r} -> {len(results)} 条"
        f"（total={data.get('total')}）"
    )
    return {"results": results, "total": data.get("total", len(results))}