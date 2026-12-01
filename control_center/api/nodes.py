from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from control_center.nodes.store import NodeStoreError
from control_center.events import EventStoreError, parse_component_events
from control_center.monitor import company_enforcing
from shared import PROTOCOL_VERSION
from shared.protocol import ServerNodeHeartbeatResponse

log = logging.getLogger("server-nodes")
router = APIRouter(prefix="/api/v1/nodes", tags=["server-nodes"])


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


def _authenticate(request: Request, node_id: str) -> None:
    if not request.app.state.nodes.authenticate(node_id, _bearer(request)):
        raise HTTPException(401, "Неверные учётные данные серверного узла")


@router.post("/register", status_code=201)
async def register_node(request: Request) -> dict[str, Any]:
    payload = await _json(request)
    supplied = str(payload.pop("registration_token", ""))
    try:
        # Validate the identity first so a malformed request never consumes
        # the administrator's one-time code.
        request.app.state.nodes.validate_identity(payload)
    except NodeStoreError as exc:
        raise HTTPException(400, str(exc)) from exc
    accepted = await run_in_threadpool(
        request.app.state.registration_codes.consume, "server_node", supplied
    )
    if not accepted:
        raise HTTPException(
            403, "Неверный, использованный или просроченный код регистрации серверного узла"
        )
    try:
        node_id, token = await run_in_threadpool(request.app.state.nodes.register, payload)
    except NodeStoreError as exc:
        # A rejected identity must not burn the administrator's one-time code.
        await run_in_threadpool(request.app.state.registration_codes.release, "server_node", supplied)
        raise HTTPException(409, str(exc)) from exc
    log.warning("Зарегистрирован серверный узел %s (%s)", payload.get("hostname"), node_id)
    await _record_event(
        request,
        "registration",
        source_type="server_node",
        source_id=node_id,
        source_name=str(payload.get("name") or payload.get("hostname") or node_id),
        object_type="Server Node",
        object_id=node_id,
        result="accepted",
        description="Серверный узел зарегистрирован",
    )
    return {"protocol_version": PROTOCOL_VERSION, "node_id": node_id, "node_token": token}


@router.post("/{node_id}/heartbeat")
async def heartbeat(request: Request, node_id: str) -> dict[str, Any]:
    _authenticate(request, node_id)
    payload = await _json(request)
    try:
        component_events = parse_component_events(payload["events"]) if "events" in payload else []
    except EventStoreError as exc:
        # Validate the additive event batch before NodeStore mutates its snapshot.
        raise HTTPException(400, str(exc)) from exc
    previous = await run_in_threadpool(request.app.state.nodes.get_node, node_id)
    previous_error = str((previous or {}).get("last_error") or "")
    try:
        commands = await run_in_threadpool(
            request.app.state.nodes.heartbeat,
            node_id,
            payload,
            request.client.host if request.client else "",
        )
    except NodeStoreError as exc:
        raise HTTPException(404, str(exc)) from exc
    node = await run_in_threadpool(request.app.state.nodes.get_node, node_id)
    source_name = str((node or {}).get("name") or (node or {}).get("hostname") or node_id)
    event_store = getattr(request.app.state, "events", None)
    if event_store is not None and component_events:
        await run_in_threadpool(
            event_store.record_component_events,
            component_events,
            source_type="server_node",
            source_id=node_id,
            source_name=source_name,
        )
    current_error = str(payload.get("error") or "")[:4000]
    if current_error != previous_error:
        # Routine heartbeats arrive every few seconds; journal only changes of
        # the reported error state so the audit log stays bounded and useful.
        await _record_event(
            request,
            "heartbeat",
            level="WARNING" if current_error else "INFO",
            source_type="server_node",
            source_id=node_id,
            source_name=source_name,
            object_type="Server Node",
            object_id=node_id,
            result="degraded" if current_error else "recovered",
            description=current_error or "Серверный узел сообщил об устранении ошибки",
        )
    if event_store is not None and _good_session_snapshot(payload):
        normalized = _node_session_records(payload["snapshot"], await _node_company_lookup(request, node_id))
        if normalized is not None:
            await run_in_threadpool(
                event_store.record_session_deltas,
                normalized,
                source_type="server_node",
                source_id=node_id,
                source_name=source_name,
            )
            await _sync_company_limit_events(request)
    company_policies = []
    if node and node.get("enabled"):
        company_policies = await run_in_threadpool(
            request.app.state.monitor.policies_for_node, node_id
        )
    return ServerNodeHeartbeatResponse(
        protocol_version=PROTOCOL_VERSION,
        node_enabled=bool(node and node.get("enabled")),
        policy={
            "companies": company_policies,
            "commands": commands,
        },
    ).model_dump(mode="json")


def _good_session_snapshot(payload: dict[str, Any]) -> bool:
    status = str(payload.get("state") or payload.get("status") or "").strip().upper()
    if payload.get("error") or status in {"DEGRADED", "ERROR", "OFFLINE"}:
        return False
    snapshot = payload.get("snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("servers"), list):
        return False
    errors = snapshot.get("errors", [])
    return isinstance(errors, list) and not errors


async def _node_company_lookup(request: Request, node_id: str) -> dict[tuple[str, str, str], tuple[str, str]]:
    store = getattr(request.app.state, "companies", None)
    if store is None:
        return {}
    try:
        companies = await run_in_threadpool(store.list_companies)
    except Exception:
        log.exception("Не удалось загрузить компании для событий сеансов Server Node %s", node_id)
        return {}
    result: dict[tuple[str, str, str], tuple[str, str]] = {}
    prefix = f"{node_id}::"
    for company in companies:
        for base in company.bases:
            if base.source_type != "server_node":
                continue
            if base.source_id and base.source_id != node_id:
                continue
            endpoint = str(base.server_endpoint)
            if endpoint.startswith(prefix):
                endpoint = endpoint[len(prefix):]
            elif base.source_id != node_id:
                continue
            result[(endpoint, str(base.cluster_id), str(base.infobase_id))] = (str(company.id), str(company.name))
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


def _node_session_records(
    snapshot: dict[str, Any],
    company_lookup: dict[tuple[str, str, str], tuple[str, str]],
) -> list[dict[str, str]] | None:
    servers = snapshot.get("servers")
    if not isinstance(servers, list):
        return None
    result: list[dict[str, str]] = []
    for server in servers:
        if not isinstance(server, dict) or not isinstance(server.get("clusters"), list):
            return None
        endpoint = str(server.get("endpoint") or "")
        for cluster in server["clusters"]:
            if not isinstance(cluster, dict) or not isinstance(cluster.get("sessions"), list):
                return None
            cluster_info = cluster.get("cluster") if isinstance(cluster.get("cluster"), dict) else {}
            cluster_id = str(cluster_info.get("id") or cluster.get("cluster_id") or "")
            bases = cluster.get("infobases") if isinstance(cluster.get("infobases"), list) else []
            names = {
                str(base.get("id") or ""): str(base.get("name") or "")
                for base in bases if isinstance(base, dict) and base.get("id")
            }
            for session in cluster["sessions"]:
                if not isinstance(session, dict):
                    return None
                session_id = str(session.get("id") or session.get("session_id") or "").strip()
                base_id = str(session.get("infobase_id") or session.get("base_id") or "").strip()
                if not session_id or not base_id:
                    return None
                company_id, company_name = company_lookup.get((endpoint, cluster_id, base_id), ("", ""))
                result.append({
                    "session_id": session_id,
                    "base_id": base_id,
                    "base_name": str(session.get("infobase_name") or session.get("base_name") or names.get(base_id, "")),
                    "cluster_id": cluster_id,
                    "endpoint": endpoint,
                    "user_name": str(session.get("user_name") or ""),
                    "host": str(session.get("host") or session.get("client_ip") or ""),
                    "app_id": str(session.get("app_id") or session.get("application") or ""),
                    "started_at": str(session.get("started_at") or ""),
                    "company_id": company_id,
                    "company_name": company_name,
                })
    return result


@router.post("/{node_id}/detach")
async def detach(request: Request, node_id: str) -> dict[str, Any]:
    """The Server Node announces that its administrator stopped the link."""
    _authenticate(request, node_id)
    payload = await _json(request)
    reason = payload.get("reason", "")
    if not isinstance(reason, str):
        raise HTTPException(400, "Поле reason должно быть строкой")
    try:
        await run_in_threadpool(request.app.state.nodes.detach, node_id, reason)
    except NodeStoreError as exc:
        raise HTTPException(404, str(exc)) from exc
    node = await run_in_threadpool(request.app.state.nodes.get_node, node_id)
    log.warning("Server Node %s отключил связь с Control Center", node_id)
    await _record_event(
        request,
        "component_detached",
        level="INFO",
        source_type="server_node",
        source_id=node_id,
        source_name=str((node or {}).get("name") or node_id),
        object_type="Server Node",
        object_id=node_id,
        result="detached",
        description=("Server Node отключил связь с Control Center" + (f": {reason.strip()[:300]}" if reason.strip() else "")),
    )
    return {"protocol_version": PROTOCOL_VERSION, "ok": True}


@router.post("/{node_id}/commands/{command_id}/ack")
async def acknowledge(request: Request, node_id: str, command_id: int) -> dict[str, bool]:
    _authenticate(request, node_id)
    payload = await _json(request)
    success = payload.get("success")
    if not isinstance(success, bool):
        raise HTTPException(400, "Поле success должно быть логическим значением")
    result = payload.get("result", "")
    if not isinstance(result, str):
        raise HTTPException(400, "Поле result должно быть строкой")
    try:
        await run_in_threadpool(
            request.app.state.nodes.acknowledge,
            node_id,
            command_id,
            success,
            result,
        )
    except NodeStoreError as exc:
        raise HTTPException(404, str(exc)) from exc
    node = await run_in_threadpool(request.app.state.nodes.get_node, node_id)
    await _record_event(
        request,
        "command_result",
        level="INFO" if success else "ERROR",
        source_type="server_node",
        source_id=node_id,
        source_name=str((node or {}).get("name") or node_id),
        object_type="command",
        object_id=str(command_id),
        result="completed" if success else "failed",
        description=result,
    )
    return {"ok": True}
