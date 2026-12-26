"""MinIO 对象存储客户端（技能市场文件内容用；boto3 path-style，与 data-platform-service 同款）。

- boto3 是同步客户端 → async 调用方经 ``asyncio.to_thread`` 包装（见 app/services/skills.py）
- 独立 bucket（默认 ``parlant-skills``），不与 RAGFlow / data-platform 的 bucket 共用
- 对象 key 约定：``{skill_id}/{version}/{relative_path}``（每个技能一个目录，按版本分子目录）
"""

from __future__ import annotations

from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


class MinioClient:
    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        secure: bool = False,
    ) -> None:
        # 传 https:// 开头的 endpoint 时强制走 TLS（use_ssl 与 endpoint scheme 保持一致）
        use_ssl = secure or endpoint.lower().startswith("https://")
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name="us-east-1",
            use_ssl=use_ssl,
            # 短连接超时 + 少量重试：MinIO 未开放时启动探活/接口调用不长时间阻塞
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=3,
                read_timeout=60,
                retries={"max_attempts": 2},
                # 显式禁用系统/环境代理：macOS 系统代理会劫持 HTTPS 上传（SSL EOF），
                # 与 RuntimeClient/LangfuseClient 的 trust_env=False 约定一致。
                proxies={},
            ),
        )

    def ensure_bucket(self, bucket: str) -> None:
        try:
            self._client.head_bucket(Bucket=bucket)
        except ClientError:
            try:
                self._client.create_bucket(Bucket=bucket)
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                if code not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                    raise

    def ping(self) -> bool:
        try:
            self._client.list_buckets()
            return True
        except Exception:  # noqa: BLE001 - 探活
            return False

    def put_bytes(
        self,
        bucket: str,
        key: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> None:
        self._client.put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type)

    def get_bytes(self, bucket: str, key: str) -> bytes:
        resp = self._client.get_object(Bucket=bucket, Key=key)
        body = resp["Body"]
        try:
            return body.read()
        finally:
            body.close()

    def delete_object(self, bucket: str, key: str) -> None:
        """删除单个对象（artifact 过期清理等）；对象不存在不抛错。"""
        try:
            self._client.delete_object(Bucket=bucket, Key=key)
        except ClientError:
            return

    def object_exists(self, bucket: str, key: str) -> bool:
        try:
            self._client.head_object(Bucket=bucket, Key=key)
            return True
        except ClientError:
            return False

    def list_objects(self, bucket: str, prefix: str = "") -> list[dict[str, Any]]:
        """列出 bucket 下某前缀的全部对象：[{key, size}]（分页取完）。"""
        out: list[dict[str, Any]] = []
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents", []) or []:
                out.append({"key": item["Key"], "size": int(item.get("Size", 0))})
        return out

    def delete_prefix(self, bucket: str, prefix: str) -> int:
        """删除某前缀下全部对象（先列出再批量删，每次 ≤1000 个）。返回删除数。"""
        keys = [o["key"] for o in self.list_objects(bucket, prefix)]
        if not keys:
            return 0
        for i in range(0, len(keys), 1000):
            batch = keys[i : i + 1000]
            self._client.delete_objects(
                Bucket=bucket,
                Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True},
            )
        return len(keys)