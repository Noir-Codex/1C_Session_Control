from __future__ import annotations

import hmac
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from control_center.agents.store import AgentStoreError
from control_center.events import EventStoreError, parse_component_events
from control_center.monitor import company_enforcing
from shared import PROTOCOL_VERSION

log = logging.getLogger("agents")
router = APIRouter(prefix="/api/v1/agents", tags=["agents"])


def _bearer(request: Request) -> str:
    value = request.headers.get("authorization", "")
    return value[7:].strip() if value.lower().startswith("bearer ") else ""


async def _json(request: Request) -> dict[str, Any]:
    try:
        value = await request.json()
    except Exception as exc:
        raise HTTPException(400, "Некорректный JSON") from exc
    if not isinstance(value, dict):
        raise HTTPException(400, "Ожидался JSON-объект")
    version = value.get("protocol_version", PROTOCOL_VERSION)
    if isinstance(version, bool) or not isinstance(version, (int, str)):
        raise HTTPException(400, "Некорректная версия протокола")
    try:
        version = int(version)
    except ValueError as exc:
        raise HTTPException(400, "Некорректная версия протокола") from exc
    if version != PROTOCOL_VERSION:
        raise HTTPException(409, "Несовместимая версия протокола")
    return value


async def _record_event(request: Request, event_type: str, **values: Any) -> None:
    store = getattr(request.app.state, "events", None)
    if store is not None:
        await run_in_threadpool(store.record, event_type, **values)


def _authenticate(request: Request, agent_id: str) -> None:
    if not request.app.state.agents.authenticate(agent_id, _bearer(request)):
        raise HTTPException(401, "Неверные учётные данные агента")


@router.post("/register", status_code=201)
async def register_agent(request: Request) -> dict[str, Any]:
    payload = await _json(request)
    supplied = str(payload.pop("registration_token", ""))
    try:
        request.app.state.agents.validate_identity(payload)
    except AgentStoreError as exc:
        raise HTTPException(400, str(exc)) from exc
    accepted = await run_in_threadpool(
        request.app.state.registration_codes.consume, "client_agent", supplied
    )
    # Keep the historical shared token as a compatibility path for agents
    # deployed before one-time invitations were introduced.
    expected = request.app.state.settings.agent_registration_token
    legacy_accepted = bool(
        expected and supplied and hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
    )
    if not accepted and not legacy_accepted:
        raise HTTPException(403, "Неверный код регистрации")
    try:
        agent_id, token = await run_in_threadpool(request.app.state.agents.register, payload)
    except AgentStoreError as exc:
        if accepted:
            await run_in_threadpool(request.app.state.registration_codes.release, "client_agent", supplied)
        raise HTTPException(409, str(exc)) from exc
    log.warning("Зарегистрирован новый агент %s (%s)", payload.get("hostname"), agent_id)
    await _record_event(
        request,
        "registration",
        source_type="client_agent",
        source_id=agent_id,
        source_name=str(payload.get("name") or payload.get("hostname") or agent_id),
        object_type="Client Agent",
        object_id=agent_id,
        result="accepted",
        description="Клиентский агент зарегистрирован",
    )
    return {"protocol_version": PROTOCOL_VERSION, "agent_id": agent_id, "agent_token": token}


@router.post("/{agent_id}/heartbeat")
async def heartbeat(request: Request, agent_id: str) -> dict[str, Any]:
    _authenticate(request, agent_id)
    payload = await _json(request)
    try:
        component_events = parse_component_events(payload["events"]) if "events" in payload else []
    except EventStoreError as exc:
        # Reject malformed event batches before AgentStore changes bases/sessions.
        raise HTTPException(400, str(exc)) from exc
    try:
        policy = await run_in_threadpool(
            request.app.state.agents.heartbeat,
            agent_id,
            payload,
            request.client.host if request.client else "",
        )
    except AgentStoreError as exc:
        raise HTTPException(404, str(exc)) from exc
    agent = await run_in_threadpool(request.app.state.agents.get_agent, agent_id)
    source_name = str((agent or {}).get("name") or (agent or {}).get("hostname") or agent_id)
    event_store = getattr(request.app.state, "events", None)
    if event_store is not None and component_events:
        await run_in_threadpool(
            event_store.record_component_events,
            component_events,
            source_type="client_agent",
            source_id=agent_id,
            source_name=source_name,
        )
    # Routine agent heartbeats are not journaled: availability transitions are
    # recorded by the component-state watcher (offline/reconnect events).
    if event_store is not None and _good_session_snapshot(payload):
        normalized = _agent_session_records(
            payload,
            agent_id,
            await _agent_company_lookup(request, agent_id, agent, payload.get("bases", [])),
        )
        if normalized is not None:
            await run_in_threadpool(
                event_store.record_session_deltas,
                normalized,
                source_type="client_agent",
                source_id=agent_id,
                source_name=source_name,
            )
            await _sync_company_limit_events(request)
    component_enabled = bool(policy.pop("_enabled", True))
    if component_enabled:
        policy.update(await run_in_threadpool(
            request.app.state.monitor.agent_policy,
            agent_id,
            int(policy["company_id"]) if policy.get("company_id") is not None else None,
        ))
        policy.setdefault("companies", [])
    else:
        policy.update({
            "companies": [],
            "control_enabled": False,
            "limit_active": False,
            "limit": 0,
            "commands": [],
        })
    return {"protocol_version": PROTOCOL_VERSION, "policy": policy}


def _good_session_snapshot(payload: dict[str, Any]) -> bool:
    status = str(payload.get("state") or payload.get("status") or "").strip().upper()
    return (
        not payload.get("error")
        and status not in {"DEGRADED", "ERROR", "OFFLINE"}
        and isinstance(payload.get("bases"), list)
        and isinstance(payload.get("sessions"), list)
    )


async def _agent_company_lookup(
    request: Request,
    agent_id: str,
    agent: dict[str, Any] | None,
    bases: object,
) -> dict[str, tuple[str, str]]:
    store = getattr(request.app.state, "companies", None)
    if store is None:
        return {}
    try:
        companies = await run_in_threadpool(store.list_companies)
    except Exception:
        log.exception("Не удалось загрузить компании для событий сеансов Client Agent %s", agent_id)
        return {}
    result: dict[str, tuple[str, str]] = {}
    for company in companies:
        company_has_agent_bases = any(base.source_type == "client_agent" for base in company.bases)
        for base in company.bases:
            if base.source_type != "client_agent":
                continue
            if base.source_id == agent_id or base.server_endpoint == f"agent::{agent_id}":
                result[str(base.infobase_id)] = (str(company.id), str(company.name))
        # Compatibility for companies created before per-base agent bindings.
        legacy_company_id = (agent or {}).get("company_id")
        if not company_has_agent_bases and legacy_company_id is not None and str(company.id) == str(legacy_company_id):
            base_ids = {
                str(item.get("base_id") or item.get("path") or "").strip()
                for item in bases if isinstance(item, dict)
            } if isinstance(bases, list) else set()
            for base_id in base_ids:
                if base_id:
                    result[base_id] = (str(company.id), str(company.name))
    return result


async def _sync_company_limit_events(request: Request) -> None:
    event_store = getattr(request.app.state, "events", None)
    companies_store = getattr(request.app.state, "companies", None)
    monitor = getattr(request.app.state, "monitor", None)
    if event_store is None or companies_store is None or monitor is None:
        return
    companies = await run_in_threadpool(companies_store.list_companies)
    active = [
        company for company in companies
        if company.session_limit > 0
        and company_enforcing(company)
    ]
    counts = await run_in_threadpool(
        lambda: {str(company.id): monitor.user_session_count(company) for company in active}
    )
    await run_in_threadpool(
        event_store.sync_company_limit_states,
        [{
            "company_id": company.id,
            "company_name": company.name,
            "mode": company.mode,
            "enforcement_enabled": company.enforcement_enabled,
            "session_limit": company.session_limit,
            "session_count": counts.get(str(company.id), 0),
        } for company in companies],
    )


def _agent_session_records(
    payload: dict[str, Any],
    agent_id: str,
    company_lookup: dict[str, tuple[str, str]],
) -> list[dict[str, str]] | None:
    bases = payload.get("bases")
    sessions = payload.get("sessions")
    if not isinstance(bases, list) or not isinstance(sessions, list):
        return None
    base_names: dict[str, str] = {}
    for base in bases:
        if not isinstance(base, dict):
            return None
        base_id = str(base.get("base_id") or base.get("path") or "").strip()
        if not base_id:
            continue
        base_names[base_id] = str(base.get("name") or base.get("path") or "")
    result: list[dict[str, str]] = []
    for session in sessions:
        if not isinstance(session, dict):
            return None
        session_id = str(session.get("session_id") or "").strip()
        base_id = str(session.get("base_id") or "").strip()
        if not session_id or not base_id:
            return None
        company_id, company_name = company_lookup.get(base_id, ("", ""))
        result.append({
            "session_id": session_id,
            "base_id": base_id,
            "base_name": str(session.get("base_name") or base_names.get(base_id, "")),
            "cluster_id": "",
            "endpoint": f"agent::{agent_id}",
            "user_name": str(session.get("user_name") or ""),
            "host": str(session.get("host") or session.get("ip_address") or ""),
            "app_id": str(session.get("app_id") or session.get("application") or ""),
            "started_at": str(session.get("started_at") or ""),
            "company_id": company_id,
            "company_name": company_name,
        })
    return result


@router.post("/{agent_id}/commands/{command_id}/ack")
async def acknowledge_command(request: Request, agent_id: str, command_id: int) -> dict[str, bool]:
    _authenticate(request, agent_id)
    payload = await _json(request)
    success = payload.get("success")
    if not isinstance(success, bool):
        raise HTTPException(400, "Поле success должно быть логическим значением")
    result = payload.get("result", "")
    if not isinstance(result, str):
        raise HTTPException(400, "Поле result должно быть строкой")
    try:
        await run_in_threadpool(
            request.app.state.agents.acknowledge,
            agent_id,
            command_id,
            success,
            result,
        )
    except AgentStoreError as exc:
        raise HTTPException(404, str(exc)) from exc
    agent = await run_in_threadpool(request.app.state.agents.get_agent, agent_id)
    await _record_event(
        request,
        "command_result",
        level="INFO" if success else "ERROR",
        source_type="client_agent",
        source_id=agent_id,
        source_name=str((agent or {}).get("name") or agent_id),
        object_type="command",
        object_id=str(command_id),
        result="completed" if success else "failed",
        description=result,
    )
    return {"ok": True}

