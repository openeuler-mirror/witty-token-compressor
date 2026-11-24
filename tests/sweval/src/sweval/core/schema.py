# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""schema 版本戳。每个落盘 JSON 顶层带 schema_version。

读时版本缺失或不匹配即报错，不静默兼容。
比较用 str(v) 归一（index/manifest 习惯写 int 1，同样接受）。
"""
from typing import Any, Dict

SCHEMA_VERSION = "1"


class SchemaError(Exception):
    pass


def stamp(obj: Dict[str, Any]) -> Dict[str, Any]:
    """注入 schema_version；已存在且不同则报错。"""
    existing = obj.get("schema_version")
    if existing is not None and str(existing) != SCHEMA_VERSION:
        raise SchemaError(
            "schema_version 已存在且不符: %r（期望 %r）"
            % (existing, SCHEMA_VERSION))
    obj["schema_version"] = SCHEMA_VERSION
    return obj


def check(obj: Dict[str, Any], what: str) -> None:
    if not isinstance(obj, dict):
        raise SchemaError("%s: 顶层应为对象，实际 %s"
                          % (what, type(obj).__name__))
    version = obj.get("schema_version")
    if str(version) != SCHEMA_VERSION:
        raise SchemaError("%s: schema_version 缺失或不符（期望 %s，实际 %r）"
                          % (what, SCHEMA_VERSION, version))
