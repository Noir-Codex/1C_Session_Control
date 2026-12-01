from __future__ import annotations

import base64
import logging
import re
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from shared.auth import ClusterCredentials
from shared.company_store import AssignedInfobase, Company, CompanyStoreError
from shared.protocol import CommandRequest, CommandType, parse_update_company_payload
from shared.session_rules import application_name, is_user_session


log = logging.getLogger(__name__)
router = APIRouter()
AUTH_COOKIE = "session_control_auth"
AUTH_MAX_AGE = 8 * 60 * 60


def auth_cookie_name(request: Request) -> str:
    """Return the cookie namespace for the current application.

    Control Center and Server Node may be opened from the same host but on
    different ports. Browsers scope cookies by host rather than port, so a
    shared cookie name would make logging in to one panel replace the other
    panel's opaque token.
    """
    return str(getattr(request.app.state, "auth_cookie_name", AUTH_COOKIE))


def base_key(server_endpoint: str, cluster_id: str, infobase_id: str) -> str:
    raw = "\0".join((server_endpoint, cluster_id, infobase_id)).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unique_messages(items: list[object], text_key: str) -> list[dict[str, object]]:
    seen: set[tuple[str, str, str]] = set()
    result: list[dict[str, object]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = (
            str(item.get("server") or ""),
            str(item.get("endpoint") or ""),
            " ".join(str(item.get(text_key) or "").split()),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def available_bases(snapshots: list[dict[str, object]]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for server in snapshots:
        if not isinstance(server, dict):
            continue
        endpoint = str(server.get("endpoint") or "")
        server_name = str(server.get("server_name") or endpoint)
        source_online = bool(server.get("online", True))
        source_status = str(server.get("source_status") or server.get("node_state") or (
            "ONLINE" if source_online else "OFFLINE"
        )).upper()
        for cluster_snapshot in server.get("clusters") or []:  # type: ignore[index]
            if not isinstance(cluster_snapshot, dict):
                continue
            cluster = cluster_snapshot.get("cluster") if isinstance(cluster_snapshot.get("cluster"), dict) else {}
            cluster_id = str(cluster.get("id") or "")
            cluster_name = str(cluster.get("name") or cluster_id)
            sessions_by_base: dict[str, list[dict[str, object]]] = {}
            for session in cluster_snapshot.get("sessions") or []:
                if not isinstance(session, dict):
                    continue
                infobase_id = str(session.get("infobase_id") or "")
                if not infobase_id:
                    continue
                item = dict(session)
                item.pop("raw", None)
                item["app_name"] = application_name(item.get("app_id", ""))
                item["server_endpoint"] = endpoint
                item["cluster_id"] = cluster_id
                item["base_id"] = infobase_id
                item["session_id"] = str(item.get("id", ""))
                item["node_id"] = str(server.get("node_id", ""))
                item["target_id"] = str(server.get("node_id", ""))
                item["source_type"] = "server_node"
                item["source_id"] = f"node:{server.get('node_id')}" if server.get("node_id") else f"local:{endpoint}"
                item["source_name"] = str(server.get("node_name") or server_name)
                item["endpoint"] = str(server.get("local_endpoint") or endpoint)
                sessions_by_base.setdefault(infobase_id, []).append(item)
            for infobase in cluster_snapshot.get("infobases") or []:
                if not isinstance(infobase, dict) or not infobase.get("id"):
                    continue
                infobase_id = str(infobase["id"])
                sessions = sessions_by_base.get(infobase_id, [])
                result.append({
                    "key": base_key(endpoint, cluster_id, infobase_id),
                    "node_id": str(server.get("node_id", "")),
                    "node_name": str(server.get("node_name", "")),
                    "source_type": "server_node",
                    "source_id": str(server.get("node_id", "")),
                    "server_endpoint": endpoint,
                    "server_name": server_name,
                    "cluster_id": cluster_id,
                    "cluster_name": cluster_name,
                    "infobase_id": infobase_id,
                    "base_id": infobase_id,
                    "infobase_name": str(infobase.get("name") or infobase_id),
                    "base_path": "",
                    # Preserve the last known inventory for offline nodes, but
                    # never present sessions from that stale snapshot as live.
                    "sessions": sessions if source_online else [],
                    "session_count": len(sessions) if source_online else 0,
                    "online": source_online,
                    "assignable": source_online,
                    "source_status": source_status,
                    "node_state": str(server.get("node_state") or source_status),
                    "node_enabled": bool(server.get("node_enabled", True)),
                })
    return sorted(result, key=lambda item: str(item["infobase_name"]).casefold())


def client_agent_bases(agents: list[dict[str, object]]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for agent in agents:
        agent_id = str(agent.get("id", ""))
        if not agent_id:
            continue
        endpoint = f"agent::{agent_id}"
        sessions_by_base: dict[str, list[dict[str, object]]] = {}
        for raw_session in agent.get("sessions", []):
            if not isinstance(raw_session, dict):
                continue
            session = dict(raw_session)
            base_id = str(session.get("base_id", ""))
            session_id = str(session.get("session_id", ""))
            if not base_id or not session_id:
                continue
            session.update({
                "id": f"{agent_id}:{session_id}",
                "session_id": session_id,
                "source_id": f"agent:{agent_id}",
                "source_type": "client_agent",
                "agent_id": agent_id,
                "target_id": agent_id,
                "source_name": str(agent.get("name") or agent.get("hostname") or agent_id),
                "infobase_id": base_id,
                "infobase_name": str(session.get("base_name", base_id)),
                "host": str(session.get("host") or agent.get("hostname", "")),
                "client_ip": str(agent.get("ip_address", "")),
                "app_id": str(session.get("app_id") or "1cv8c"),
                "app_name": str(session.get("application") or "Клиент 1С"),
                "server_endpoint": endpoint,
                "cluster_id": "",
            })
            sessions_by_base.setdefault(base_id, []).append(session)
        bases = agent.get("bases", [])
        if not isinstance(bases, list):
            continue
        for raw_base in bases:
            if not isinstance(raw_base, dict):
                continue
            base_id = str(raw_base.get("base_id", ""))
            if not base_id:
                continue
            sessions = sessions_by_base.get(base_id, [])
            online = bool(agent.get("online")) and bool(raw_base.get("available", True))
            result.append({
                "key": base_key(endpoint, "", base_id),
                "source_type": "client_agent",
                "source_id": agent_id,
                "agent_id": agent_id,
                "node_id": "",
                "node_name": "",
                "server_endpoint": endpoint,
                "server_name": str(agent.get("name") or agent.get("hostname") or agent_id),
                "cluster_id": "",
                "cluster_name": "",
                "infobase_id": base_id,
                "base_id": base_id,
                "infobase_name": str(raw_base.get("name") or base_id),
                "base_path": str(raw_base.get("path", "")),
                "sessions": sessions if online else [],
                "session_count": len(sessions) if online else 0,
                "online": online,
                "assignable": online,
                "source_status": "ONLINE" if online else "OFFLINE",
            })
    return sorted(result, key=lambda item: str(item["infobase_name"]).casefold())


def company_views(
    companies: tuple[Company, ...],
    bases: list[dict[str, object]],
    cluster_admin: str = "",
) -> list[dict[str, object]]:
    available_by_key = {str(base["key"]): base for base in bases}
    views: list[dict[str, object]] = []
    for company in companies:
        assigned_keys: list[str] = []
        assigned_bases: list[dict[str, object]] = []
        all_sessions: list[dict[str, object]] = []
        for stored_base in company.bases:
            key = base_key(stored_base.server_endpoint, stored_base.cluster_id, stored_base.infobase_id)
            assigned_keys.append(key)
            current = available_by_key.get(key)
            if current is None:
                assigned_bases.append({
                    "key": key,
                    "source_type": stored_base.source_type,
                    "source_id": stored_base.source_id,
                    "server_endpoint": stored_base.server_endpoint,
                    "cluster_id": stored_base.cluster_id,
                    "infobase_id": stored_base.infobase_id,
                    "infobase_name": stored_base.infobase_name,
                    "base_path": stored_base.base_path,
                    "server_name": stored_base.source_id or stored_base.server_endpoint,
                    "sessions": [],
                    "session_count": 0,
                    "online": False,
                    "reported": False,
                    "source_status": "OFFLINE",
                })
            else:
                current["reported"] = True
                assigned_bases.append(current)
                all_sessions.extend(current["sessions"])  # type: ignore[arg-type]
        user_sessions = [
            session for session in all_sessions
            if is_user_session(session, cluster_admin=cluster_admin, excluded_users=company.excluded_users)
        ]
        limit = company.session_limit
        server_source_ids = {
            base.source_id or base.server_endpoint.split("::", 1)[0]
            for base in company.bases if base.source_type == "server_node"
        }
        agent_source_ids = {
            base.source_id or base.server_endpoint.removeprefix("agent::")
            for base in company.bases if base.source_type == "client_agent"
        }
        views.append({
            "id": company.id,
            "name": company.name,
            "description": company.description,
            "node_id": company.node_id,
            "session_limit": limit,
            "mode": company.mode,
            "mode_label": {"monitor": "Только мониторинг", "warn": "Предупреждать", "enforce": "Ограничивать"}.get(company.mode, company.mode),
            "offline_policy": company.offline_policy,
            "reservation_seconds": company.reservation_seconds,
            "enforcement_enabled": company.enforcement_enabled,
            "server_node_count": sum(1 for value in server_source_ids if value),
            "client_agent_count": sum(1 for value in agent_source_ids if value),
            "usage_percent": round(len(user_sessions) / limit * 100) if limit > 0 else 0,
            "excluded_users": company.excluded_users,
            "remaining_sessions": max(limit - len(user_sessions), 0) if limit > 0 else None,
            "over_limit": limit > 0 and len(user_sessions) > limit,
            "assigned_keys": assigned_keys,
            "bases": assigned_bases,
            "sessions": user_sessions,
            "user_session_count": len(user_sessions),
            "ignored_session_count": len(all_sessions) - len(user_sessions),
        })
    return views


def reported_companies(server_nodes: list[dict[str, object]]) -> tuple[tuple[Company, ...], dict[str, dict[str, object]]]:
    companies: list[Company] = []
    sources: dict[str, dict[str, object]] = {}
    for node in server_nodes:
        node_id = str(node.get("id", ""))
        snapshot = node.get("snapshot")
        if not node_id or not isinstance(snapshot, dict):
            continue
        reports = snapshot.get("reported_companies")
        if not isinstance(reports, list):
            continue
        for report in reports:
            if not isinstance(report, dict):
                continue
            local_id = str(report.get("company_id", report.get("id", "")))
            if not re.fullmatch(r"[1-9][0-9]{0,18}", local_id):
                continue
            try:
                if int(local_id) > 9_223_372_036_854_775_807:
                    continue
            except ValueError:
                continue
            name = str(report.get("company_name", report.get("name", ""))).strip()
            if not local_id or not name:
                continue
            try:
                limit = max(0, int(report.get("session_limit", report.get("limit", 0))))
            except (TypeError, ValueError):
                limit = 0
            reported_enforcement = bool(report.get("enforcement_enabled", report.get("control_enabled", False)))
            reported_mode = str(report.get("mode") or ("enforce" if reported_enforcement else "monitor"))
            if reported_mode not in {"monitor", "warn", "enforce"}:
                reported_mode = "enforce" if reported_enforcement else "monitor"
            reported_offline_policy = str(report.get("offline_policy") or "last_policy")
            if reported_offline_policy not in {"last_policy", "reserve", "deny_new", "monitor"}:
                reported_offline_policy = "last_policy"
            try:
                reported_reservation = int(report.get("reservation_seconds", 300))
            except (TypeError, ValueError):
                reported_reservation = 300
            if reported_reservation < 0 or reported_reservation > 31_536_000:
                reported_reservation = 300
            assigned_bases: list[AssignedInfobase] = []
            bases = report.get("bases")
            for base in bases if isinstance(bases, list) else []:
                if not isinstance(base, dict):
                    continue
                endpoint = str(base.get("server_endpoint", base.get("endpoint", "")))
                if endpoint and not endpoint.startswith(f"{node_id}::"):
                    endpoint = f"{node_id}::{endpoint}"
                cluster_id = str(base.get("cluster_id", ""))
                infobase_id = str(base.get("infobase_id", ""))
                if not endpoint or not cluster_id or not infobase_id:
                    continue
                assigned_bases.append(AssignedInfobase(
                    server_endpoint=endpoint,
                    cluster_id=cluster_id,
                    infobase_id=infobase_id,
                    infobase_name=str(base.get("infobase_name", infobase_id)),
                    source_type="server_node",
                    source_id=node_id,
                ))
            company_id = f"{node_id}:{local_id}"
            excluded_users = report.get("excluded_users")
            description = str(report.get("description") or "").strip()[:1000]
            enforcement_enabled = reported_mode == "enforce"
            companies.append(Company(
                id=company_id,
                name=name,
                node_id=node_id,
                session_limit=limit,
                bases=tuple(assigned_bases),
                enforcement_enabled=enforcement_enabled,
                excluded_users=tuple(
                    value for value in excluded_users
                    if isinstance(value, str)
                ) if isinstance(excluded_users, list) else (),
                description=description,
                mode=reported_mode,
                offline_policy=reported_offline_policy,
                reservation_seconds=reported_reservation,
            ))
            sources[company_id] = {**node, "local_company_id": local_id}
    return tuple(companies), sources


def dashboard_data(request: Request, credentials: ClusterCredentials) -> dict[str, object]:
    state = request.app.state.monitor.state()
    server_nodes = request.app.state.nodes.list_nodes()
    client_agents = request.app.state.agents.list_agents()
    bases = available_bases(state["servers"])
    bases.extend(client_agent_bases(client_agents))
    component_by_id = {
        (source_type, str(component.get("id", ""))): component
        for source_type, components in (("server_node", server_nodes), ("client_agent", client_agents))
        for component in components
        if component.get("id")
    }
    for base in bases:
        component = component_by_id.get((str(base.get("source_type", "")), str(base.get("source_id", ""))))
        if component and component.get("last_error"):
            base["online"] = False
            base["assignable"] = False
            base["source_status"] = "DEGRADED"
            base["sessions"] = []
            base["session_count"] = 0
    if getattr(request.app.state, "company_management_mode", "") == "central":
        managed_companies = request.app.state.companies.list_companies()
        reported, reporting_nodes = reported_companies(server_nodes)
        managed_names = {company.name.casefold() for company in managed_companies}
        managed_base_keys = {
            base_key(base.server_endpoint, base.cluster_id, base.infobase_id)
            for company in managed_companies for base in company.bases
        }
        legacy_companies = tuple(
            replace(
                company,
                bases=tuple(
                    base for base in company.bases
                    if base_key(base.server_endpoint, base.cluster_id, base.infobase_id) not in managed_base_keys
                ),
            )
            for company in reported
            if company.name.casefold() not in managed_names
            and any(
                base_key(base.server_endpoint, base.cluster_id, base.infobase_id) not in managed_base_keys
                for base in company.bases
            )
        )
        companies = (*managed_companies, *legacy_companies)
    else:
        companies = request.app.state.companies.list_companies()
        reporting_nodes = {}
    cluster_admin = "" if getattr(request.app.state, "company_management_mode", "") == "central" else credentials.username
    views = company_views(companies, bases, cluster_admin)
    for company in views:
        source = reporting_nodes.get(str(company["id"]))
        if source:
            company["read_only"] = True
            company["source_node_id"] = str(source["id"])
            company["source_local_company_id"] = str(source.get("local_company_id", ""))
            company["source_server_name"] = str(source.get("name") or source.get("hostname") or source["id"])
            company["source_server_host"] = str(source.get("hostname") or source.get("ip_address") or "")
            capabilities = source.get("capabilities")
            company["source_company_editing"] = (
                isinstance(capabilities, dict) and bool(capabilities.get("company_editing"))
            )
        else:
            company["read_only"] = False
    owners = {key: company["name"] for company in views for key in company["assigned_keys"]}
    for base in bases:
        base["company_name"] = owners.get(base["key"], "")

    for company in views:
        company["control_status"] = state["control_status"].get(company["id"], {})
        limit = int(company["session_limit"])
        count = int(company["user_session_count"])
        mode = str(company.get("mode") or ("enforce" if company["enforcement_enabled"] else "monitor"))
        enabled = mode == "enforce" and limit > 0
        company["usage_percent"] = round(count / limit * 100) if limit > 0 else 0
        if limit > 0 and count > limit:
            company["status_key"], company["status_label"] = "danger", "Превышение"
        elif limit > 0 and count == limit:
            company["status_key"], company["status_label"] = "warning", "Лимит"
        elif mode == "warn" and limit > 0 and count >= limit:
            company["status_key"], company["status_label"] = "warning", "Предупреждение"
        else:
            company["status_key"], company["status_label"] = "success", "Норма"

    company_by_base = {
        str(key): company for company in views for key in company["assigned_keys"]
    }
    all_sessions: list[dict[str, object]] = []
    for base in bases:
        company = company_by_base.get(str(base["key"]))
        base["company_id"] = company["id"] if company else None
        base["company_name"] = company["name"] if company else ""
        excluded = tuple(company["excluded_users"]) if company else ()
        user_sessions = [
            session for session in base["sessions"]
            if is_user_session(session, cluster_admin=cluster_admin, excluded_users=excluded)
        ]
        base["user_session_count"] = len(user_sessions)
        base["ignored_session_count"] = len(base["sessions"]) - len(user_sessions)
        for session in base["sessions"]:
            item = dict(session)
            item["company_id"] = company["id"] if company else None
            item["company_name"] = company["name"] if company else ""
            item["counted"] = is_user_session(
                session, cluster_admin=cluster_admin, excluded_users=excluded
            )
            item["source_type"] = str(base.get("source_type", "server_node"))
            item["source_name"] = str(base.get("server_name") or base.get("node_name") or "")
            item["source_id"] = str(session.get("source_id") or base.get("source_id", ""))
            item["target_id"] = str(session.get("target_id") or base.get("source_id", ""))
            item["source_status"] = str(base.get("source_status") or ("ONLINE" if base.get("online") else "OFFLINE"))
            item["infobase_id"] = str(base.get("infobase_id", ""))
            item["infobase_name"] = str(base.get("infobase_name", ""))
            all_sessions.append(item)

    server_views = []
    for server in state["servers"]:
        clusters = server["clusters"]
        server_online = bool(server.get("online", True))
        server_views.append({
            "name": server["server_name"],
            "endpoint": server["endpoint"],
            "cluster_count": len(clusters),
            "base_count": sum(len(cluster["infobases"]) for cluster in clusters),
            "session_count": sum(len(cluster["sessions"]) for cluster in clusters) if server_online else 0,
            "online": server_online,
            "source_status": str(server.get("source_status") or ("ONLINE" if server_online else "OFFLINE")),
        })
    company_problems = sum(1 for company in views if company["status_key"] in {"warning", "danger"})
    intentionally_off = {"DISABLED", "DETACHED"}
    component_problems = sum(
        1 for item in (*server_nodes, *client_agents)
        if str(item.get("state") or "").upper() not in intentionally_off
        and (not item.get("online") or item.get("last_error"))
    )
    component_errors = list(state.get("errors", []))
    component_notices = list(state.get("notices", []))
    for agent in client_agents:
        if str(agent.get("state") or "").upper() in intentionally_off:
            component_notices.append({
                "server": str(agent.get("name") or agent.get("hostname") or agent.get("id", "Client Agent")),
                "endpoint": str(agent.get("hostname") or agent.get("ip_address") or agent.get("id", "")),
                "state": str(agent.get("state") or "").upper(),
                "at": "",
                "message": "Client Agent отключён администратором в Control Center",
            })
        elif not agent.get("online"):
            component_errors.append({
                "server": str(agent.get("name") or agent.get("hostname") or agent.get("id", "Client Agent")),
                "endpoint": str(agent.get("hostname") or agent.get("ip_address") or agent.get("id", "")),
                "error": "Client Agent не в сети",
            })
        elif agent.get("last_error"):
            component_errors.append({
                "server": str(agent.get("name") or agent.get("hostname") or agent.get("id", "Client Agent")),
                "endpoint": str(agent.get("hostname") or agent.get("ip_address") or agent.get("id", "")),
                "error": str(agent["last_error"]),
            })
    component_updates = [
        str(item.get("last_seen") or "")
        for item in (*server_nodes, *client_agents)
        if item.get("last_seen")
    ]
    latest_component_update = max(component_updates, default=str(state.get("last_updated") or "")) or None
    total_user_sessions = sum(1 for session in all_sessions if session["counted"])
    return {
        **state,
        # The same failure can be reported by the snapshot and by the
        # component record; show each distinct problem only once.
        "errors": _unique_messages(component_errors, "error"),
        "notices": _unique_messages(component_notices, "message"),
        "last_updated": latest_component_update,
        "available_bases": bases,
        "companies": views,
        "total_user_sessions": total_user_sessions,
        "assigned_user_sessions": sum(int(company["user_session_count"]) for company in views),
        "total_ignored_sessions": len(all_sessions) - total_user_sessions,
        "active_controls": sum(
            1 for company in views
            if company["enforcement_enabled"] and int(company["session_limit"]) > 0
        ),
        "problem_count": company_problems + component_problems,
        "total_free_sessions": sum(
            int(company["remaining_sessions"])
            for company in views if company["remaining_sessions"] is not None
        ),
        "all_sessions": all_sessions,
        "server_views": server_views,
        "server_nodes": server_nodes,
        "client_agents": client_agents,
        "total_server_nodes": len(server_nodes),
        "total_client_agents": len(client_agents),
        "total_bases": len(bases),
        "total_active_sessions": sum(len(base["sessions"]) for base in bases),
        "total_clusters": sum(int(server["cluster_count"]) for server in server_views),
        "api_status": "ONLINE" if state.get("last_updated") else "CONNECTING",
        "online_node_count": sum(1 for item in server_nodes if item.get("online")),
        "online_agent_count": sum(1 for item in client_agents if item.get("online")),
        "offline_node_count": sum(1 for item in server_nodes if not item.get("online")),
        "offline_agent_count": sum(1 for item in client_agents if not item.get("online")),
    }


def current_credentials(request: Request) -> ClusterCredentials | None:
    return request.app.state.credentials.get(request.cookies.get(auth_cookie_name(request)))


async def record_structured_event(
    request: Request,
    event_type: str,
    *,
    level: str = "INFO",
    **values: object,
) -> None:
    """Record shared UI mutations in the optional Control Center audit store."""
    event_store = getattr(request.app.state, "events", None)
    if event_store is None:
        return
    credentials = current_credentials(request)
    values.setdefault("user_name", credentials.username if credentials else "")
    values.setdefault(
        "source_type",
        "control_center" if getattr(request.app.state, "company_management_mode", "") == "central" else "server_node",
    )
    values.setdefault("source_name", str(getattr(request.app, "title", "1C Session Control")))
    try:
        await run_in_threadpool(event_store.record, event_type, level=level, **values)
    except Exception:
        log.exception("Не удалось записать структурированное событие %s", event_type)


def redirect(
    *,
    message: str | None = None,
    error: str | None = None,
    path: str = "/",
    query_params: dict[str, str | int] | None = None,
) -> RedirectResponse:
    values: dict[str, str | int | None] = {"message": message, "error": error}
    values.update(query_params or {})
    query = urlencode({key: value for key, value in values.items() if value is not None and value != ""})
    return RedirectResponse(url=f"{path}{'?' + query if query else ''}", status_code=303)


async def form_fields(request: Request) -> dict[str, list[str]]:
    if "application/x-www-form-urlencoded" not in request.headers.get("content-type", ""):
        return {}
    return parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)


def login_page(request: Request, error: str | None = None, username: str = "") -> HTMLResponse:
    settings = getattr(request.app.state, "settings", None)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "error": error,
            "username": username,
            "settings_recovery": bool(
                getattr(request.app.state, "ras_unavailable", False)
                or getattr(settings, "rac_error", "")
            ),
        },
        status_code=401 if error else 200,
    )


async def render_page(
    request: Request,
    template_name: str,
    *,
    active_page: str,
    page_title: str,
    page_description: str,
    extra: dict[str, object] | None = None,
) -> HTMLResponse:
    credentials = current_credentials(request)
    if credentials is None:
        response = login_page(request)
        cookie_name = auth_cookie_name(request)
        if request.cookies.get(cookie_name):
            response.delete_cookie(cookie_name)
        return response
    data = await run_in_threadpool(dashboard_data, request, credentials)
    context_provider = getattr(request.app.state, "page_context", None)
    role_context = context_provider() if context_provider else {}
    return request.app.state.templates.TemplateResponse(
        request=request,
        name=template_name,
        context={
            **data,
            **role_context,
            "cluster_user": credentials.username,
            "active_page": active_page,
            "page_title": page_title,
            "page_description": page_description,
            "message": request.query_params.get("message"),
            "page_error": request.query_params.get("error"),
            **(extra or {}),
        },
    )


def read_log_entries(path: Path, limit: int = 250) -> list[dict[str, str]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return []
    entries: list[dict[str, str]] = []
    for line in reversed(lines):
        parts = line.split(" ", 3)
        date, clock, level, message = parts if len(parts) == 4 else ("", "", "INFO", line)
        source, separator, event = message.partition(": ")
        source, event = (source, event) if separator else ("application", message)
        termination = re.fullmatch(r"Terminated excess user session (\S+) for company (.+)", event)
        if termination:
            event = f"Завершён лишний пользовательский сеанс {termination.group(1)} для компании «{termination.group(2)}»"
        entries.append({"date": date, "time": clock, "level": level.upper(), "source": source, "event": event})
    return entries


@router.get("/api/snapshots", tags=["monitoring"])
async def snapshots(request: Request) -> dict[str, object]:
    if current_credentials(request) is None:
        raise HTTPException(status_code=401, detail="Требуется вход администратора")
    return request.app.state.monitor.state()


@router.get("/api/dashboard", tags=["monitoring"])
async def dashboard_api(request: Request) -> dict[str, object]:
    credentials = current_credentials(request)
    if credentials is None:
        raise HTTPException(status_code=401, detail="Требуется вход администратора")
    return await run_in_threadpool(dashboard_data, request, credentials)


@router.post("/api/refresh", tags=["monitoring"])
async def refresh_api(request: Request) -> dict[str, str]:
    if current_credentials(request) is None:
        raise HTTPException(status_code=401, detail="Требуется вход администратора")
    request.app.state.monitor.refresh_now(topology=True)
    return {"status": "accepted"}


@router.post("/login", include_in_schema=False)
async def login(request: Request) -> HTMLResponse:
    fields = await form_fields(request)
    username = fields.get("username", [""])[0].strip()
    password = fields.get("password", [""])[0]
    if not username:
        return login_page(request, "Введите имя администратора", username)
    credentials = ClusterCredentials(username=username, password=password)
    try:
        await run_in_threadpool(request.app.state.validate_credentials, credentials)
    except Exception as exc:
        log.warning("Не удалось выполнить вход: %s", exc)
        return login_page(request, f"Не удалось войти: {exc}", username)
    token = request.app.state.credentials.create(credentials)
    request.app.state.monitor.set_credentials(credentials)
    on_login = getattr(request.app.state, "on_login", None)
    if on_login:
        on_login(credentials)
    response = RedirectResponse(url="/", status_code=303)
    response.set_cookie(
        auth_cookie_name(request), token, max_age=AUTH_MAX_AGE, httponly=True,
        samesite="lax", secure=request.url.scheme == "https",
    )
    return response


@router.post("/logout", include_in_schema=False)
async def logout(request: Request) -> RedirectResponse:
    cookie_name = auth_cookie_name(request)
    request.app.state.credentials.delete(request.cookies.get(cookie_name))
    request.app.state.monitor.clear_credentials()
    on_logout = getattr(request.app.state, "on_logout", None)
    if on_logout:
        on_logout()
    response = RedirectResponse(url="/", status_code=303)
    response.delete_cookie(cookie_name)
    return response


@router.post("/companies", include_in_schema=False)
async def create_company(request: Request) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Сначала войдите как администратор", path="/companies")
    management_mode = getattr(request.app.state, "company_management_mode", "")
    if management_mode == "remote":
        return redirect(error="Управление компаниями недоступно в этом приложении", path="/")
    fields = await form_fields(request)
    credentials = current_credentials(request)
    if credentials is None:
        return redirect(error="Сначала войдите как администратор", path="/companies")
    node_id = fields.get("node_id", [""])[0].strip()
    selected_keys = set(fields.get("base", []))
    data = await run_in_threadpool(dashboard_data, request, credentials)
    known_nodes = {
        str(node["id"]): node
        for node in data["server_nodes"]
    }
    bases_by_key = {str(base["key"]): base for base in data["available_bases"]}
    selected_bases = [bases_by_key[key] for key in selected_keys if key in bases_by_key]

    if management_mode == "central":
        clean_name = " ".join(fields.get("name", [""])[0].split())
        if not clean_name:
            return redirect(error="Введите название компании", path="/companies")
        if len(clean_name) > 120:
            return redirect(error="Название компании не должно превышать 120 символов", path="/companies")
        existing_names = {str(company["name"]).casefold() for company in data["companies"]}
        if clean_name.casefold() in existing_names:
            return redirect(error="Компания с таким названием уже существует", path="/companies")
        if len(selected_bases) != len(selected_keys):
            return redirect(error="Список баз изменился. Обновите страницу и повторите", path="/companies")
        if any(not base.get("assignable", base.get("online", True)) for base in selected_bases):
            return redirect(
                error="Нельзя назначить базу с недоступного источника. Восстановите связь и повторите",
                path="/companies",
            )
        if any(base.get("company_name") for base in selected_bases):
            return redirect(error="Одна из выбранных баз уже назначена компании", path="/companies")
        assignments = [
            AssignedInfobase(
                server_endpoint=str(base["server_endpoint"]),
                cluster_id=str(base["cluster_id"]),
                infobase_id=str(base["infobase_id"]),
                infobase_name=str(base["infobase_name"]),
                source_type=str(base.get("source_type") or "server_node"),
                source_id=str(base.get("source_id") or base.get("node_id") or ""),
                base_path=str(base.get("base_path", "")),
            )
            for base in selected_bases
        ]
        try:
            company_id = await run_in_threadpool(
                request.app.state.companies.create_company,
                clean_name,
                "",
                assignments,
                description=fields.get("description", [""])[0],
                session_limit=int(fields.get("session_limit", ["0"])[0] or 0),
                mode=fields.get("mode", ["monitor"])[0],
            )
        except (ValueError, CompanyStoreError) as exc:
            return redirect(error=str(exc), path="/companies")
        await record_structured_event(
            request,
            "company_created",
            company_id=company_id,
            company_name=clean_name,
            object_type="company",
            object_id=str(company_id),
            result="created",
            description=f"Создана центральная компания; привязано баз: {len(assignments)}",
        )
        return redirect(message="Компания создана. Теперь можно привязать базы из разных источников", path="/companies")

    if management_mode == "local" and node_id:
        return redirect(error="В Server Node нельзя выбрать удалённый узел", path="/companies")
    if node_id and node_id not in known_nodes:
        return redirect(error="Выбранный Server Node не найден. Обновите страницу", path="/companies")
    if node_id and not known_nodes[node_id].get("online"):
        return redirect(error="Выбранный Server Node не в сети. Подключите его и обновите страницу", path="/companies")
    if management_mode == "local" and not selected_bases:
        return redirect(error="Выберите хотя бы одну информационную базу", path="/companies")
    if management_mode == "local" and len(selected_bases) != len(selected_keys):
        return redirect(error="Список баз изменился. Обновите страницу и повторите", path="/companies")
    if management_mode == "local" and any(
        not base.get("assignable", base.get("online", True)) for base in selected_bases
    ):
        return redirect(
            error="Нельзя назначить базу с недоступного источника. Восстановите связь и повторите",
            path="/companies",
        )
    if management_mode == "local":
        errors = data.get("errors", [])
        if not isinstance(errors, list):
            errors = []
        error_endpoints = {
            str(item.get("endpoint", ""))
            for item in errors if isinstance(item, dict)
        }
        if "" in error_endpoints or any(str(base["server_endpoint"]) in error_endpoints for base in selected_bases):
            return redirect(error="Не удалось подтвердить доступность одной из баз. Проверьте связь с RAS и повторите", path="/companies")
    if node_id and (not selected_bases or len(selected_bases) != len(selected_keys)):
        return redirect(error="Выберите хотя бы одну доступную базу выбранного Server Node", path="/companies")
    if node_id and any(str(base.get("node_id", "")) != node_id for base in selected_bases):
        return redirect(error="Можно выбрать только базы указанного Server Node", path="/companies")
    if any(base.get("company_name") for base in selected_bases):
        return redirect(error="Одна из выбранных баз уже назначена другой компании", path="/companies")
    try:
        assignments = [
            AssignedInfobase(
                server_endpoint=str(base["server_endpoint"]),
                cluster_id=str(base["cluster_id"]),
                infobase_id=str(base["infobase_id"]),
                infobase_name=str(base["infobase_name"]),
                source_type=str(base.get("source_type") or "server_node"),
                source_id=str(base.get("source_id") or base.get("node_id") or ""),
                base_path=str(base.get("base_path", "")),
            )
            for base in selected_bases
        ]
        mode = fields.get("mode", ["enforce" if fields.get("enforcement_enabled", [""])[0] == "on" else "monitor"])[0]
        company_id = await run_in_threadpool(
            request.app.state.companies.create_company,
            fields.get("name", [""])[0],
            node_id,
            assignments,
            description=fields.get("description", [""])[0],
            session_limit=int(fields.get("session_limit", ["0"])[0] or 0),
            mode=mode,
            offline_policy=fields.get("offline_policy", ["last_policy"])[0],
            reservation_seconds=int(fields.get("reservation_seconds", ["300"])[0] or 0),
        )
    except (ValueError, CompanyStoreError) as exc:
        return redirect(error=str(exc), path="/companies")
    await record_structured_event(
        request,
        "company_created",
        company_id=company_id,
        company_name=fields.get("name", [""])[0],
        object_type="company",
        object_id=str(company_id),
        result="created",
        description=f"Создана компания; привязано баз: {len(assignments)}",
    )
    message = "Компания создана и базы назначены" if management_mode == "local" else "Компания создана"
    return redirect(message=message, path="/companies")


@router.post("/companies/{company_id}/bases", include_in_schema=False)
async def update_company_bases(request: Request, company_id: int) -> RedirectResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return redirect(error="Сначала войдите как администратор", path=f"/companies/{company_id}")
    management_mode = getattr(request.app.state, "company_management_mode", "")
    if management_mode == "remote":
        return redirect(error="Управление компаниями недоступно в этом приложении", path="/companies")
    fields = await form_fields(request)
    selected_keys = set(fields.get("base", []))
    data = await run_in_threadpool(dashboard_data, request, credentials)
    available_by_key = {str(base["key"]): base for base in data["available_bases"]}
    company = next((item for item in request.app.state.companies.list_companies() if item.id == company_id), None)
    if company is None:
        return redirect(error="Компания не найдена", path="/companies")
    existing_by_key = {
        base_key(base.server_endpoint, base.cluster_id, base.infobase_id): base
        for base in company.bases
    }
    if management_mode == "local" and company.node_id:
        available_by_key = {
            key: base for key, base in available_by_key.items()
            if str(base.get("node_id", "")) == company.node_id
        }
        existing_by_key = {
            key: base for key, base in existing_by_key.items()
            if base.source_type != "server_node" or base.server_endpoint.startswith(f"{company.node_id}::")
        }
    known_keys = set(available_by_key) | set(existing_by_key)
    if selected_keys.difference(known_keys):
        return redirect(error="Список баз изменился. Обновите страницу", path=f"/companies/{company_id}")
    if any(
        key not in existing_by_key
        and not available_by_key[key].get("assignable", available_by_key[key].get("online", True))
        for key in selected_keys.intersection(available_by_key)
    ):
        return redirect(
            error="Нельзя привязать базу: её источник сейчас недоступен. Восстановите связь и повторите",
            path=f"/companies/{company_id}",
        )
    assignments: list[AssignedInfobase] = []
    for key in selected_keys:
        base = available_by_key.get(key)
        if base is not None:
            if not base.get("assignable", base.get("online", True)):
                # Preserve an existing stale assignment unchanged. It can be
                # removed by unchecking it, but not newly assigned offline.
                assignments.append(existing_by_key[key])
                continue
            assignments.append(AssignedInfobase(
                server_endpoint=str(base["server_endpoint"]),
                cluster_id=str(base["cluster_id"]),
                infobase_id=str(base["infobase_id"]),
                infobase_name=str(base["infobase_name"]),
                source_type=str(base.get("source_type") or "server_node"),
                source_id=str(base.get("source_id") or base.get("node_id") or ""),
                base_path=str(base.get("base_path", "")),
            ))
        else:
            # Keep an explicitly selected stale assignment while letting admins
            # uncheck it in the picker to remove it from the company.
            assignments.append(existing_by_key[key])
    try:
        await run_in_threadpool(request.app.state.companies.replace_bases, company_id, assignments)
    except CompanyStoreError as exc:
        return redirect(error=str(exc), path=f"/companies/{company_id}")
    await record_structured_event(
        request,
        "company_bases_changed",
        company_id=company.id,
        company_name=company.name,
        object_type="company_bases",
        object_id=str(company_id),
        result="saved",
        description=f"Сохранены привязки информационных баз: {len(assignments)}",
    )
    return redirect(message="Привязки баз сохранены", path=f"/companies/{company_id}")


@router.post("/companies/{company_id}/control", include_in_schema=False)
async def update_control(request: Request, company_id: int) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Сначала войдите как администратор", path=f"/companies/{company_id}")
    if getattr(request.app.state, "company_management_mode", "") == "remote":
        return redirect(error="Управление компаниями недоступно в этом приложении", path="/companies")
    fields = await form_fields(request)
    try:
        limit = int(fields.get("session_limit", [""])[0].strip())
        enabled = fields.get("enforcement_enabled", [""])[0] == "on"
        mode = fields.get("mode", ["enforce" if enabled else "monitor"])[0]
        reservation = int(fields.get("reservation_seconds", [""])[0]) if fields.get("reservation_seconds") else None
        await run_in_threadpool(
            request.app.state.companies.update_control_settings,
            company_id,
            limit,
            enabled,
            fields.get("excluded_users", [""])[0],
            mode=mode,
            offline_policy=fields.get("offline_policy", [""])[0] or None,
            reservation_seconds=reservation,
        )
    except (ValueError, CompanyStoreError) as exc:
        return redirect(error=str(exc) or "Введите целое число", path=f"/companies/{company_id}")
    company = next((item for item in request.app.state.companies.list_companies() if item.id == company_id), None)
    await record_structured_event(
        request,
        "limit_policy_changed",
        level="WARNING" if mode == "enforce" else "INFO",
        company_id=company_id,
        company_name=company.name if company else "",
        object_type="company_limit",
        object_id=str(company_id),
        result="saved",
        description=f"Режим {mode}; лимит {limit}; политика offline {fields.get('offline_policy', ['last_policy'])[0] or 'last_policy'}",
    )
    request.app.state.monitor.refresh_now()
    return redirect(message="Настройки контроля сохранены", path=f"/companies/{company_id}")


@router.post("/companies/{company_id}/session-limit", include_in_schema=False)
async def update_legacy_limit(request: Request, company_id: int) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Сначала войдите как администратор", path=f"/companies/{company_id}")
    if getattr(request.app.state, "company_management_mode", "") == "remote":
        return redirect(error="Управление компаниями недоступно в этом приложении", path="/companies")
    fields = await form_fields(request)
    try:
        await run_in_threadpool(
            request.app.state.companies.update_session_limit,
            company_id,
            int(fields.get("session_limit", [""])[0].strip()),
        )
    except (ValueError, CompanyStoreError) as exc:
        return redirect(error=str(exc) or "Введите целое число", path=f"/companies/{company_id}")
    company = next((item for item in request.app.state.companies.list_companies() if item.id == company_id), None)
    await record_structured_event(
        request,
        "company_limit_changed",
        company_id=company_id,
        company_name=company.name if company else "",
        object_type="company_limit",
        object_id=str(company_id),
        result="saved",
        description=f"Сохранён лимит пользовательских сеансов: {fields.get('session_limit', [''])[0].strip()}",
    )
    return redirect(message="Лимит сохранён", path=f"/companies/{company_id}")


@router.post("/companies/{company_id}/delete", include_in_schema=False)
async def delete_company(request: Request, company_id: int) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Сначала войдите как администратор", path="/companies")
    if getattr(request.app.state, "company_management_mode", "") == "remote":
        return redirect(error="Управление компаниями недоступно в этом приложении", path="/companies")
    company = next((item for item in request.app.state.companies.list_companies() if item.id == company_id), None)
    try:
        await run_in_threadpool(request.app.state.companies.delete_company, company_id)
    except CompanyStoreError as exc:
        return redirect(error=str(exc), path="/companies")
    await record_structured_event(
        request,
        "company_deleted",
        level="WARNING",
        company_id=company_id,
        company_name=company.name if company else "",
        object_type="company",
        object_id=str(company_id),
        result="deleted",
        description=f"Удалена компания «{company.name}»" if company else "Удалена компания",
    )
    return redirect(message="Компания удалена", path="/companies")


@router.post("/companies/{company_id}/details", include_in_schema=False)
async def update_company_details(request: Request, company_id: int) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Сначала войдите как администратор", path=f"/companies/{company_id}")
    if getattr(request.app.state, "company_management_mode", "") == "remote":
        return redirect(error="Управление компаниями недоступно в этом приложении", path="/companies")
    fields = await form_fields(request)
    previous = next((item for item in request.app.state.companies.list_companies() if item.id == company_id), None)
    try:
        await run_in_threadpool(
            request.app.state.companies.update_company_details,
            company_id,
            fields.get("name", [""])[0],
            fields.get("description", [""])[0],
        )
    except CompanyStoreError as exc:
        return redirect(error=str(exc), path=f"/companies/{company_id}")
    await record_structured_event(
        request,
        "company_details_changed",
        company_id=company_id,
        company_name=fields.get("name", [""])[0],
        object_type="company",
        object_id=str(company_id),
        result="saved",
        description=f"Изменены сведения компании «{previous.name if previous else ''}»",
    )
    return redirect(message="Сведения о компании сохранены", path=f"/companies/{company_id}")


@router.get("/companies", response_class=HTMLResponse, include_in_schema=False)
async def companies_page(request: Request) -> HTMLResponse:
    return await render_page(
        request, "companies.html", active_page="companies", page_title="Компании",
        page_description="Группировка информационных баз и лимиты пользовательских сеансов.",
    )


@router.get("/companies/{company_id}", response_class=HTMLResponse, include_in_schema=False)
async def company_page(request: Request, company_id: str) -> HTMLResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return login_page(request)
    data = await run_in_threadpool(dashboard_data, request, credentials)
    company = next((item for item in data["companies"] if str(item["id"]) == company_id), None)
    if company is None:
        return redirect(error="Компания не найдена", path="/companies")
    context_provider = getattr(request.app.state, "page_context", None)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="company_detail.html",
        context={
            **data,
            **(context_provider() if context_provider else {}),
            "company": company,
            "cluster_user": credentials.username,
            "active_page": "companies",
            "page_title": str(company["name"]),
            "page_description": (
                f"Получено с Server Node «{company['source_server_name']}». Лимит, базы и пользовательские сеансы компании."
                if company.get("source_server_name")
                else "Лимит, базы и пользовательские сеансы компании."
            ),
            "message": request.query_params.get("message"),
            "page_error": request.query_params.get("error"),
            "pending_command_id": request.query_params.get("command_id", ""),
            "pending_command_target": request.query_params.get("target_id", ""),
        },
    )


async def _reported_company_edit_context(
    request: Request,
    company_key: str,
    credentials: ClusterCredentials,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], int]:
    """Resolve a reported company back to its source node and local ID.

    The browser-supplied key is only used to find the current synthesized view;
    the command target and local company ID always come from that view and its
    stored Server Node snapshot.
    """
    if getattr(request.app.state, "company_management_mode", "") != "central":
        raise CompanyStoreError("Редактировать локальную компанию можно только из Control Center")
    data = await run_in_threadpool(dashboard_data, request, credentials)
    company = next(
        (item for item in data["companies"] if str(item.get("id")) == company_key),
        None,
    )
    if not company or not company.get("read_only"):
        raise CompanyStoreError("Локальная компания не найдена в актуальном состоянии узла")
    node_id = str(company.get("source_node_id") or "")
    local_company_id = str(company.get("source_local_company_id") or "")
    if not node_id:
        raise CompanyStoreError("Не удалось определить исходный Server Node компании")
    if not re.fullmatch(r"[1-9][0-9]{0,18}", local_company_id):
        raise CompanyStoreError("Локальный идентификатор компании недействителен")
    numeric_local_id = int(local_company_id)
    if numeric_local_id > 9_223_372_036_854_775_807:
        raise CompanyStoreError("Локальный идентификатор компании недействителен")
    expected_company_key = f"{node_id}:{numeric_local_id}"
    if (
        company_key != expected_company_key
        or str(company.get("id")) != expected_company_key
        or str(company.get("node_id")) != node_id
    ):
        raise CompanyStoreError("Локальная компания не соответствует исходному Server Node")

    node = next(
        (item for item in data["server_nodes"] if str(item.get("id")) == node_id),
        None,
    )
    if node is None:
        raise CompanyStoreError("Исходный Server Node больше не зарегистрирован")
    if not node.get("enabled"):
        raise CompanyStoreError("Исходный Server Node отключён в Control Center")
    capabilities = node.get("capabilities")
    if not isinstance(capabilities, dict) or not capabilities.get("company_editing"):
        raise CompanyStoreError("Обновите Server Node для редактирования локальных компаний")
    snapshot = node.get("snapshot")
    reports = snapshot.get("reported_companies", []) if isinstance(snapshot, dict) else []
    if not isinstance(reports, list):
        reports = []
    exists_in_snapshot = any(
        isinstance(report, dict)
        and str(report.get("company_id", report.get("id", ""))) == str(numeric_local_id)
        for report in reports
    )
    if not exists_in_snapshot:
        raise CompanyStoreError("Локальная компания больше не передаётся этим Server Node")
    return data, company, node, numeric_local_id


async def _queue_reported_company_update(
    request: Request,
    company: dict[str, Any],
    node: dict[str, Any],
    local_company_id: int,
    section: str,
    payload: dict[str, Any],
) -> RedirectResponse:
    try:
        validated_payload = parse_update_company_payload(payload).model_dump()
        command_id = await run_in_threadpool(
            request.app.state.nodes.queue_command,
            str(node["id"]),
            "update_company",
            validated_payload,
        )
    except (TypeError, ValueError) as exc:
        return redirect(error=str(exc), path=f"/companies/{company['id']}")
    await record_structured_event(
        request,
        "local_company_update_queued",
        source_type="server_node",
        source_id=str(node["id"]),
        source_name=str(node.get("name") or node.get("hostname") or node["id"]),
        company_id=str(company["id"]),
        company_name=str(company["name"]),
        object_type="company",
        object_id=str(local_company_id),
        result="queued",
        description=f"Изменение раздела {section} локальной компании поставлено в очередь командой {command_id}",
    )
    if node.get("online"):
        message = "Изменения отправлены на Server Node и применяются автоматически. Состояние обновится после ответа узла."
    else:
        message = "Узел не в сети. Изменения автоматически применятся после восстановления связи."
    return redirect(
        message=message,
        path=f"/companies/{company['id']}",
        query_params={"command_id": command_id, "target_id": str(node["id"])},
    )


@router.post("/companies/{company_key}/local/details", include_in_schema=False)
async def update_reported_company_details(request: Request, company_key: str) -> RedirectResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return redirect(error="Сначала войдите как администратор", path=f"/companies/{company_key}")
    try:
        _data, company, node, local_company_id = await _reported_company_edit_context(
            request, company_key, credentials
        )
    except CompanyStoreError as exc:
        return redirect(error=str(exc), path=f"/companies/{company_key}")
    fields = await form_fields(request)
    name = " ".join(fields.get("name", [""])[0].split())
    description = " ".join(fields.get("description", [""])[0].split())
    if not name:
        return redirect(error="Введите название компании", path=f"/companies/{company_key}")
    if len(name) > 120 or len(description) > 1000:
        return redirect(error="Проверьте длину названия и описания компании", path=f"/companies/{company_key}")
    return await _queue_reported_company_update(
        request,
        company,
        node,
        local_company_id,
        "details",
        {"company_id": local_company_id, "section": "details", "name": name, "description": description},
    )


@router.post("/companies/{company_key}/local/control", include_in_schema=False)
async def update_reported_company_control(request: Request, company_key: str) -> RedirectResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return redirect(error="Сначала войдите как администратор", path=f"/companies/{company_key}")
    try:
        _data, company, node, local_company_id = await _reported_company_edit_context(
            request, company_key, credentials
        )
    except CompanyStoreError as exc:
        return redirect(error=str(exc), path=f"/companies/{company_key}")
    fields = await form_fields(request)
    try:
        session_limit = int(fields.get("session_limit", [""])[0].strip())
        reservation_seconds = int(fields.get("reservation_seconds", [""])[0].strip())
    except (ValueError, IndexError):
        return redirect(error="Введите целые значения лимита и времени резерва", path=f"/companies/{company_key}")
    mode = fields.get("mode", [""])[0].strip()
    offline_policy = fields.get("offline_policy", [""])[0].strip()
    if not 0 <= session_limit <= 1_000_000:
        return redirect(error="Лимит должен быть от 0 до 1 000 000", path=f"/companies/{company_key}")
    if mode not in {"monitor", "warn", "enforce"}:
        return redirect(error="Выберите корректный режим контроля", path=f"/companies/{company_key}")
    if offline_policy not in {"last_policy", "reserve", "deny_new", "monitor"}:
        return redirect(error="Выберите корректную политику работы без связи", path=f"/companies/{company_key}")
    if not 0 <= reservation_seconds <= 31_536_000:
        return redirect(error="Срок резерва должен быть от 0 до 365 дней", path=f"/companies/{company_key}")
    raw_users = fields.get("excluded_users", [""])[0]
    normalized_users: list[str] = []
    seen_users: set[str] = set()
    for raw_user in raw_users.replace(";", ",").replace("\r", "\n").replace("\n", ",").split(","):
        user = " ".join(raw_user.split())
        key = user.casefold()
        if user and key not in seen_users:
            seen_users.add(key)
            normalized_users.append(user)
    if len(normalized_users) > 200 or any(len(user) > 255 for user in normalized_users):
        return redirect(error="Проверьте список исключённых пользователей", path=f"/companies/{company_key}")
    return await _queue_reported_company_update(
        request,
        company,
        node,
        local_company_id,
        "control",
        {
            "company_id": local_company_id,
            "section": "control",
            "session_limit": session_limit,
            "mode": mode,
            "offline_policy": offline_policy,
            "reservation_seconds": reservation_seconds,
            "excluded_users": normalized_users,
        },
    )


@router.post("/companies/{company_key}/local/bases", include_in_schema=False)
async def update_reported_company_bases(request: Request, company_key: str) -> RedirectResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return redirect(error="Сначала войдите как администратор", path=f"/companies/{company_key}")
    try:
        data, company, node, local_company_id = await _reported_company_edit_context(
            request, company_key, credentials
        )
    except CompanyStoreError as exc:
        return redirect(error=str(exc), path=f"/companies/{company_key}")
    selected_keys = set((await form_fields(request)).get("base", []))
    if not selected_keys:
        return redirect(error="У локальной компании должна остаться хотя бы одна база", path=f"/companies/{company_key}")
    node_id = str(node["id"])
    prefix = f"{node_id}::"
    available_by_key = {
        str(base["key"]): base
        for base in data["available_bases"]
        if base.get("source_type") == "server_node" and str(base.get("source_id", "")) == node_id
    }
    existing_by_key = {
        str(base["key"]): base
        for base in company["bases"]
        if base.get("source_type") == "server_node" and str(base.get("source_id", "")) == node_id
    }
    if selected_keys.difference(set(available_by_key) | set(existing_by_key)):
        return redirect(error="Список баз изменился или выбран другой Server Node. Обновите страницу", path=f"/companies/{company_key}")
    for other in data["companies"]:
        if str(other.get("id")) != company_key and selected_keys.intersection(str(key) for key in other.get("assigned_keys", [])):
            return redirect(error="Одна из баз уже назначена другой компании", path=f"/companies/{company_key}")

    assignments: list[dict[str, str]] = []
    for key in sorted(selected_keys):
        available_base = available_by_key.get(key)
        if (
            available_base is not None
            and not available_base.get("assignable", available_base.get("online", True))
            and key not in existing_by_key
        ):
            return redirect(
                error="Нельзя привязать базу: её Server Node сейчас недоступен",
                path=f"/companies/{company_key}",
            )
        base = (
            existing_by_key.get(key)
            if available_base is not None
            and not available_base.get("assignable", available_base.get("online", True))
            else available_base or existing_by_key.get(key)
        )
        if base is None:
            continue
        endpoint = str(base.get("server_endpoint") or "")
        if not endpoint.startswith(prefix):
            return redirect(error="Выбранная база не принадлежит исходному Server Node", path=f"/companies/{company_key}")
        cluster_id = str(base.get("cluster_id") or "")
        infobase_id = str(base.get("infobase_id") or "")
        infobase_name = str(base.get("infobase_name") or infobase_id)
        if not cluster_id or not infobase_id or not infobase_name:
            return redirect(error="Для одной из баз не хватает идентификаторов", path=f"/companies/{company_key}")
        assignments.append({
            "endpoint": endpoint[len(prefix):],
            "cluster_id": cluster_id,
            "infobase_id": infobase_id,
            "infobase_name": infobase_name,
        })
    try:
        parse_update_company_payload({
            "company_id": local_company_id,
            "section": "bases",
            "bases": assignments,
        })
    except (TypeError, ValueError) as exc:
        return redirect(error=str(exc), path=f"/companies/{company_key}")
    return await _queue_reported_company_update(
        request,
        company,
        node,
        local_company_id,
        "bases",
        {"company_id": local_company_id, "section": "bases", "bases": assignments},
    )


@router.get("/infobases", response_class=HTMLResponse, include_in_schema=False)
async def infobases_page(request: Request) -> HTMLResponse:
    return await render_page(
        request, "infobases.html", active_page="infobases", page_title="Информационные базы",
        page_description="Обнаруженные информационные базы 1С.",
    )


@router.get("/sessions", response_class=HTMLResponse, include_in_schema=False)
async def sessions_page(request: Request) -> HTMLResponse:
    return await render_page(
        request, "sessions.html", active_page="sessions", page_title="Активные сеансы",
        page_description="Пользовательские и технические подключения к базам 1С.",
    )


@router.post("/sessions/terminate", include_in_schema=False)
async def terminate_distributed_session(request: Request) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/sessions")
    if getattr(request.app.state, "company_management_mode", "") != "central":
        return redirect(error="Удалённое завершение доступно только из Control Center", path="/sessions")
    fields = await form_fields(request)
    source_type = fields.get("source_type", [""])[0].strip()
    target_id = fields.get("target_id", [""])[0].strip()
    session_id = fields.get("session_id", [""])[0].strip()
    base_id = fields.get("base_id", [""])[0].strip()
    cluster_id = fields.get("cluster_id", [""])[0].strip()
    reason = " ".join(fields.get("reason", [""])[0].split())
    if not reason:
        return redirect(error="Укажите причину завершения сеанса", path="/sessions")
    if len(reason) > 500:
        return redirect(error="Причина не должна превышать 500 символов", path="/sessions")
    if source_type not in {"server_node", "client_agent"} or not target_id or not session_id or not base_id:
        return redirect(error="Не удалось определить источник выбранного сеанса", path="/sessions")
    credentials = current_credentials(request)
    data = await run_in_threadpool(dashboard_data, request, credentials)
    session = next((
        item for item in data["all_sessions"]
        if item.get("source_type") == source_type
        and str(item.get("target_id", "")) == target_id
        and str(item.get("session_id", "")) == session_id
        and str(item.get("base_id", item.get("infobase_id", ""))) == base_id
        and (source_type != "server_node" or str(item.get("cluster_id", "")) == cluster_id)
    ), None)
    if session is None:
        return redirect(error="Сеанс уже завершён или обновите данные источника", path="/sessions")
    if str(session.get("source_status", "")) != "ONLINE":
        return redirect(error="Источник сеанса не передал свежие данные", path="/sessions")
    if not session.get("counted"):
        return redirect(error="Технические сеансы нельзя завершать из общей таблицы", path="/sessions")

    payload: dict[str, object] = {"session_id": session_id, "base_id": base_id, "reason": reason}
    if source_type == "server_node":
        endpoint = str(session.get("endpoint", ""))
        if not cluster_id or not endpoint:
            return redirect(error="Не удалось проверить кластер и сервер сеанса", path="/sessions")
        payload.update({"endpoint": endpoint, "cluster_id": cluster_id})
    created_at = datetime.now(timezone.utc)
    try:
        command = CommandRequest(
            command_id=1,
            target_id=target_id,
            command_type=CommandType.TERMINATE_SESSION,
            created_at=created_at,
            payload=payload,
            reason=reason,
        )
        store = request.app.state.nodes if source_type == "server_node" else request.app.state.agents
        command_id = await run_in_threadpool(store.queue_command, target_id, command.command_type.value, command.payload)
        CommandRequest(
            command_id=command_id,
            target_id=target_id,
            command_type=command.command_type,
            created_at=created_at,
            payload=payload,
            reason=reason,
        )
    except (ValueError, TypeError) as exc:
        return redirect(error=f"Не удалось поставить команду в очередь: {exc}", path="/sessions")
    source_name = str(session.get("source_name") or target_id)
    log.warning(
        "Администратор %s запросил завершение сеанса %s на %s: %s",
        credentials.username, session_id, source_name, reason,
    )
    await record_structured_event(
        request,
        "session_termination_requested",
        level="WARNING",
        company_id=session.get("company_id"),
        company_name=str(session.get("company_name") or ""),
        source_type=source_type,
        source_id=str(session.get("source_id") or target_id),
        source_name=source_name,
        object_type="session",
        object_id=session_id,
        result="queued",
        description=f"Причина: {reason}",
    )
    return redirect(message=f"Команда завершения отправлена на {source_name}", path="/sessions")


@router.get("/servers", response_class=HTMLResponse, include_in_schema=False)
async def servers_page(request: Request) -> HTMLResponse:
    return await render_page(
        request, "servers.html", active_page="servers", page_title="Серверы 1С",
        page_description="Серверы администрирования, кластеры и информационные базы.",
    )


@router.get("/logs", response_class=HTMLResponse, include_in_schema=False)
async def logs_page(request: Request) -> HTMLResponse:
    event_store = getattr(request.app.state, "events", None)
    if event_store is None:
        entries = await run_in_threadpool(read_log_entries, request.app.state.settings.log_file)
        return await render_page(
            request, "logs.html", active_page="logs", page_title="Журнал событий",
            page_description="Последние события мониторинга и управления.",
            extra={"log_entries": entries, "event_entries": None},
        )

    filters = {
        "date_from": request.query_params.get("date_from", "")[:40],
        "date_to": request.query_params.get("date_to", "")[:40],
        "company_id": request.query_params.get("company_id", request.query_params.get("company", ""))[:128],
        "source_type": request.query_params.get("source_type", "")[:32],
        "source_id": request.query_params.get("source_id", "")[:128],
        "event_type": request.query_params.get("event_type", "")[:80],
        "level": request.query_params.get("level", "")[:16],
        "user_name": request.query_params.get("user_name", "")[:255],
    }
    filter_error = ""
    try:
        records = await run_in_threadpool(event_store.list_events, filters, limit=500)
    except ValueError as exc:
        records = []
        filter_error = str(exc)
    options = await run_in_threadpool(event_store.filter_options)
    entries: list[dict[str, str]] = []
    for record in records:
        occurred_at = str(record.get("occurred_at", ""))
        try:
            parsed = datetime.fromisoformat(occurred_at.replace("Z", "+00:00")).astimezone()
            date_text, time_text = parsed.strftime("%Y-%m-%d"), parsed.strftime("%H:%M:%S")
        except ValueError:
            date_text, time_text = occurred_at[:10], occurred_at[11:19]
        description = str(record.get("description") or "")
        result = str(record.get("result") or "")
        if result:
            description = f"{description} · {result}" if description else result
        entries.append({
            **{key: str(value or "") for key, value in record.items()},
            "date": date_text,
            "time": time_text,
            "source": str(record.get("source_name") or record.get("source_type") or "Control Center"),
            "event": description or str(record.get("object_id") or record.get("event_type") or "Событие"),
        })
    return await render_page(
        request, "logs.html", active_page="logs", page_title="Журнал событий",
        page_description="Аудит действий, лимитов, регистрации и связи с источниками.",
        extra={
            "log_entries": None,
            "event_entries": entries,
            "event_filter_options": options,
            "event_filters": filters,
            "event_filter_error": filter_error,
        },
    )
