"""Fast-path submission through the existing execution and audit boundaries."""

from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from .fast_path_request import FastPathRequest, schedule_fast_path_remainder
from .fast_path_response import FastPathResponse
from .fast_path_rollout import FastPathRollout
from .service_contracts import STATEFUL_EXECUTION_DOMAINS
from .action_execution_context import self_trigger_scope

_CROSS_COMFORT_SHADING_DOMAINS = frozenset({"climate", "cover", "fan", "humidifier", "water_heater"})
_CROSS_COMFORT_SHADING_CAPABILITIES = frozenset({
    "climate", "cover", "shading", "fan", "hvac", "air_conditioner", "humidifier",
})


@dataclass(frozen=True, slots=True)
class FastPathExecution:
    request: FastPathRequest
    response: dict
    decision: FastPathResponse
    rollout: FastPathRollout
    trace: dict
    result_payload: dict
    suppressed_reason: str
    audit_pending: bool


def _first_space_field(info: dict[str, Any]) -> str:
    for key in ("space_id", "room", "area"):
        val = str(info.get(key, "")).strip()
        if val:
            return val
    return ""


def _resolve_trigger_space(request: FastPathRequest, raw_result: dict[str, Any]) -> str:
    rl = raw_result.get("room_lighting")
    rl_space = rl.get("space_id", "") if isinstance(rl, dict) else ""
    diag_space = request.diagnostics.get("active_space", "") if isinstance(request.diagnostics, dict) else ""
    for candidate in (raw_result.get("trigger_room", ""), rl_space, diag_space):
        val = str(candidate or "").strip()
        if val:
            return val
    dev_info = getattr(request.host, "device_info", None)
    if isinstance(dev_info, dict) and isinstance(dev_info.get(request.trigger.entity_id), dict):
        return _first_space_field(dev_info[request.trigger.entity_id])
    return ""


def _is_eligible_cross_domain_device(eid: str, info: dict[str, Any], active_space: str) -> bool:
    if info.get("managed", True) is False or str(info.get("control_mode", "")).lower() == "ha":
        return False
    dom = str(info.get("domain", "")).lower()
    if not dom and "." in eid:
        dom = eid.split(".", 1)[0].lower()
    cap = str(info.get("capability") or info.get("type") or "").lower()
    if dom not in _CROSS_COMFORT_SHADING_DOMAINS and cap not in _CROSS_COMFORT_SHADING_CAPABILITIES:
        return False
    if not active_space:
        return True
    return _first_space_field(info) == active_space


def _room_has_pending_cross_domain_devices(
    request: FastPathRequest,
    raw_result: dict[str, Any],
    actions: list[dict[str, Any]],
) -> bool:
    active_space = _resolve_trigger_space(request, raw_result)
    handled = {str(a.get("entity_id", "")).strip() for a in actions if isinstance(a, dict)}
    snap = request.snapshot if isinstance(request.snapshot, dict) else {}
    for source in (getattr(request.host, "device_info", None), snap.get("device_info"), snap.get("device_capability_snapshot")):
        if not isinstance(source, dict):
            continue
        for eid, info in source.items():
            if isinstance(info, dict) and str(eid) not in handled and _is_eligible_cross_domain_device(str(eid), info, active_space):
                return True
    return False


def _should_schedule_slow_audit(
    request: FastPathRequest,
    decision: FastPathResponse,
    rollout: FastPathRollout,
    raw_result: dict[str, Any],
    suppressed_reason: str,
) -> bool:
    if not decision.matched or suppressed_reason or not decision.policy.validation.allowed:
        return False
    if raw_result.get("source") in {"room_lighting", "reflex_kernel", "explicit_command"}:
        return False
    if not request.host._fast_path_result_allows_slow_audit(rollout.selection.actions):
        return False
    if bool(getattr(request.host, "_fast_path_slow_audit_enabled", False)) or bool(raw_result.get("slow_audit_required")):
        return True
    return (
        isinstance(rollout.payload, dict)
        and rollout.payload.get("mode") == "canary"
        and raw_result.get("decision_reason") == "proactive_priority_handoff"
    )


def _maybe_schedule_fast_path_remainder(context: FastPathExecution) -> None:
    if context.suppressed_reason:
        return
    if not context.rollout.decision.allow_execution:
        return
    if bool(getattr(context.request.host, "_learning_mode", False)):
        return
    if not isinstance(context.response.get("room_remainder_ref"), dict):
        return
    raw_result = context.decision.result if isinstance(context.decision.result, dict) else {}
    if not _room_has_pending_cross_domain_devices(
        context.request, raw_result, list(context.rollout.selection.actions or ()),
    ):
        return
    schedule_fast_path_remainder(context.request, context.response)


def prepare_fast_path_execution(
    request: FastPathRequest,
    response: dict,
    decision: FastPathResponse,
    rollout: FastPathRollout,
) -> FastPathExecution:
    reason = decision.policy.execution_suppressed_reason
    if decision.matched and not rollout.decision.allow_execution and not reason:
        reason = rollout.decision.reason
    trace = rollout.decision.as_trace()
    payload = dict(decision.result) if isinstance(decision.result, dict) else {}
    payload["actions"] = rollout.selection.actions
    if rollout.selection.blocked_actions or rollout.selection.blocked_entity_ids:
        payload["rollout_original_actions"] = rollout.selection.original_actions
        payload["rollout_blocked_actions"] = rollout.selection.blocked_actions
    raw_result = decision.result if isinstance(decision.result, dict) else {}
    audit_pending = _should_schedule_slow_audit(request, decision, rollout, raw_result, reason)
    return FastPathExecution(
        request, response, decision, rollout, trace, payload, reason, audit_pending
    )


async def _dispatch(context: FastPathExecution) -> dict[str, Any]:
    request, lineage = context.request, context.decision.plan.lineage
    return await request.host._execute_fast_path_decision_result(
        context.result_payload,
        entity_id=request.trigger.entity_id,
        source_label="AddonFastPath",
        transaction_id=lineage.transaction_id,
        correlation_id=lineage.correlation_id,
        world_snapshot_id=lineage.world_snapshot_id,
        decision_trace=lineage.decision_trace,
        trigger=request.trigger.summary,
        active_ai_rollout=context.rollout.payload,
    )


def _record_suppressed(context: FastPathExecution) -> None:
    request, plan = context.request, context.decision.plan
    lineage, selection = plan.lineage, context.rollout.selection
    extra = (
        {
            "candidate_actions": selection.original_actions,
            "rollout_blocked_actions": selection.blocked_actions,
        }
        if selection.blocked_actions
        else {}
    )
    request.host._enqueue_fast_path_execution_audit(
        transaction_id=lineage.transaction_id,
        correlation_id=lineage.correlation_id,
        world_snapshot_id=lineage.world_snapshot_id,
        decision_trace=lineage.decision_trace,
        trigger=request.trigger.summary,
        scene=plan.scene,
        confidence=plan.confidence,
        actions=selection.actions if selection.blocked_actions else plan.actions,
        execution_result=0,
        execution_suppressed_reason=context.suppressed_reason,
        rollout=context.trace,
        **extra,
    )


async def _report_suppressed(context: FastPathExecution) -> None:
    request = context.request
    if not await context.decision.claim.finalize(
        "fast_path_execution_suppressed",
        required_for_action=False,
    ):
        return
    request.host._sys_log(
        "INFO",
        f"[Add-on FastPath] execution suppressed | entity={request.trigger.entity_id} "
        f"reason={context.suppressed_reason}",
    )
    if context.suppressed_reason.startswith("active_ai_"):
        await _dispatch(context)
    else:
        _record_suppressed(context)
    _maybe_schedule_fast_path_remainder(context)


async def _execute_protected(context: FastPathExecution) -> dict[str, Any]:
    host, entity_id = context.request.host, context.request.trigger.entity_id
    domain = entity_id.split(".")[0]
    entities = {entity_id} if domain in STATEFUL_EXECUTION_DOMAINS else set()
    if domain in STATEFUL_EXECUTION_DOMAINS:
        host._sys_log(
            "INFO",
            f"[自触发保护] FastPath 可控设备触发: {entity_id}，AI 不可反向操作该设备",
        )
    with self_trigger_scope(host, entities):
        return await _dispatch(context)


async def _handoff_audit(
    context: FastPathExecution,
    execution_audit: dict[str, Any],
    causal_event: dict | None,
) -> None:
    request, claim = context.request, context.decision.claim
    if claim.current:
        execution_audit["event_claim"] = dict(claim.current)
    if context.audit_pending and execution_audit.get("final_outcome") == "succeeded":
        request.host._schedule_inference(
            request.trigger.entity_id,
            request.trigger.summary,
            request.trigger.new_state,
            one_off_prompt=request.host._fast_path_slow_audit_prompt(),
            _allow_learning_mode_inference=True,
            causal_event=causal_event,
            source_trace_context=execution_audit,
        )
    elif context.audit_pending:
        await claim.finalize("fast_path_execution_failed", required_for_action=False)


async def submit_fast_path(context: FastPathExecution, causal_event: dict | None) -> None:
    if context.suppressed_reason:
        await _report_suppressed(context)
        return
    if not context.audit_pending and not await context.decision.claim.finalize(
        "fast_path_completed",
        required_for_action=True,
    ):
        return
    context.request.host._sys_log(
        "INFO",
        f"[Add-on FastPath] 命中规则: {context.decision.result.get('scene', 'FastPath')}",
    )
    execution_audit = await _execute_protected(context)
    await _handoff_audit(context, execution_audit, causal_event)
    _maybe_schedule_fast_path_remainder(context)
