from __future__ import annotations

from dataclasses import dataclass
from typing import Any


SENSITIVE_KEYS = {
    "password",
    "secret",
    "api_key",
    "authorization",
    "token",
    "session",
}


@dataclass(frozen=True)
class DurablePayloadPolicy:
    max_dict_depth: int = 8
    max_list_items: int = 128
    max_string_length: int = 1_000
    max_payload_chars: int = 40_000
    max_payload_value_length: int = 8_000


def sanitize_value(value: Any, policy: DurablePayloadPolicy = DurablePayloadPolicy(), depth: int = 0) -> Any:
    if depth >= policy.max_dict_depth:
        return "[max depth reached]"

    if isinstance(value, dict):
        output = {}
        for k, v in value.items():
            if isinstance(k, str) and k.lower() in SENSITIVE_KEYS:
                output[k] = "[redacted]"
                continue
            output[k] = sanitize_value(v, policy=policy, depth=depth + 1)
        return output

    if isinstance(value, list):
        if len(value) > policy.max_list_items:
            return [
                sanitize_value(v, policy=policy, depth=depth + 1)
                for v in value[: policy.max_list_items]
            ] + [f"[truncated_list:{len(value)}]"]

        return [sanitize_value(v, policy=policy, depth=depth + 1) for v in value]

    if isinstance(value, str):
        if len(value) > policy.max_string_length:
            return f"{value[: policy.max_string_length]}... [truncated]"
        return value

    return value


def sanitize_payload(payload: Any, policy: DurablePayloadPolicy = DurablePayloadPolicy()) -> dict:
    if payload is None:
        return {}

    safe_payload = sanitize_value(payload, policy=policy)

    if not isinstance(safe_payload, dict):
        safe_payload = {"value": safe_payload}

    payload_json = str(safe_payload)
    if len(payload_json) > policy.max_payload_chars:
        return {"_truncated": "payload_too_large", "summary": payload_json[: policy.max_payload_value_length]}

    return safe_payload
