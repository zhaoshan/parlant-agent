"""MinIO/对象存储客户端无代理配置验收测试（docs/specs/runtime-multi-pod.md AC-MPOD-01）。"""

from __future__ import annotations

from app.boundary.minio_client import MinioClient


def test_minio_client_disables_system_proxy__AC_MPOD_01() -> None:
    client = MinioClient(
        "https://example.invalid",
        "test-access-key",
        "test-secret-key",
        secure=True,
    )
    # boto3/urllib3 默认会读取 macOS/环境系统代理；对象存储上传必须直连。
    assert client._client.meta.config.proxies == {}
