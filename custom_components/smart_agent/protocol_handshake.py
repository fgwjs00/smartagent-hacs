# Generated from contracts/python/protocol_handshake.py; do not edit.
"""Shared Core <-> HA bridge protocol handshake contract (single source of truth)."""
from __future__ import annotations
from typing import Any, Mapping

BRIDGE_PROTOCOL_HEADER = "X-SA-Bridge-Protocol"
BRIDGE_PROTOCOL_VERSION = 2
MIN_COMPATIBLE_PROTOCOL_VERSION = 2
EVENT_ENVELOPE_VERSION = 1
REQUIRED_SCHEMA_EPOCH = "m23"

def protocol_contract_descriptor() -> dict[str, Any]:
    return {"bridge_protocol_version": BRIDGE_PROTOCOL_VERSION, "min_compatible_protocol_version": MIN_COMPATIBLE_PROTOCOL_VERSION, "event_envelope_version": EVENT_ENVELOPE_VERSION, "required_schema_epoch": REQUIRED_SCHEMA_EPOCH}

def evaluate_protocol_handshake(*, ha_integration_version: str, ha_protocol_version: int, core_version: str, core_protocol_version: int = BRIDGE_PROTOCOL_VERSION, min_compatible_protocol_version: int = MIN_COMPATIBLE_PROTOCOL_VERSION) -> dict[str, Any]:
    ok = type(ha_protocol_version) is int and min_compatible_protocol_version <= ha_protocol_version <= core_protocol_version
    ha_v, core_v = str(ha_integration_version or "unknown").strip() or "unknown", str(core_version or "unknown").strip() or "unknown"
    return {"ok": ok, "http_status": 200 if ok else 426, "error": "" if ok else "protocol_mismatch", "retryable": False, "ha_integration_version": ha_v, "core_runtime_version": core_v, "version_aligned": ha_v != "unknown" and ha_v == core_v, "ha_protocol_version": ha_protocol_version, "core_protocol_version": core_protocol_version, "min_compatible_protocol_version": min_compatible_protocol_version, "required_schema_epoch": REQUIRED_SCHEMA_EPOCH}

def extract_core_runtime_version(payload: Mapping[str, Any] | None) -> str:
    return next((str(payload.get(k) or "").strip() for k in ("core_runtime_version", "addon_version", "release_version", "runtime_version", "version") if isinstance(payload, Mapping) and str(payload.get(k) or "").strip().lower() not in {"", "unknown"}), "")
