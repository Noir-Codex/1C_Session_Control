from __future__ import annotations

import copy
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from control_center.nodes.store import NodeStore
from control_center.snapshots import normalize_node_snapshot
from shared.company_store import Company, CompanyStore
from shared.session_rules import is_user_session


def node_endpoint(node_id: str, endpoint: str) -> str:
    return f"{node_id}::{endpoint}"


def company_enforcing(company: Any) -> bool:
    """Whether a company's limit is actively enforced.

    Server Node applies a limit only for ``mode == "enforce"``; the legacy
    ``enforcement_enabled`` flag on a ``monitor`` company must not make the
    center report or distribute an active limit that no node will apply.
    """
    mode = company.get("mode") if isinstance(company, dict) else getattr(company, "mode", "")
    return str(mode or "").casefold() == "enforce"


class DistributedMonitor:
    """Compatibility view over snapshots pushed by registered Server Nodes."""

    def __init__(self, nodes: NodeStore, companies: CompanyStore, agents: Any) -> None:
        self.nodes = nodes
        self.companies = companies
        self.agents = agents
        self._revision = 0

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def set_credentials(self, _credentials: Any) -> None:
        return None

    def clear_credentials(self) -> None:
        return None

    def refresh_now(self, *, topology: bool = False) -> None:
        self._revision += 1

    def reconfigure(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def set_external_session_count(self, _provider: Any) -> None:
        return None

    def state(self) -> dict[str, Any]:
        servers: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        notices: list[dict[str, str]] = []
        last_updated: str | None = None
        nodes = self.nodes.list_nodes()
        for node in nodes:
            node_online = bool(node.get("online"))
            node_enabled = bool(node.get("enabled", True))
            node_state = str(node.get("state") or (
                "ONLINE" if node_online else "DISABLED" if not node_enabled else "OFFLINE"
            )).upper()
            raw_snapshot = node.get("snapshot")
            snapshot = normalize_node_snapshot(raw_snapshot if isinstance(raw_snapshot, dict) else {})
            for raw in snapshot["servers"]:
                server = copy.deepcopy(raw)
                local_endpoint = str(server.get("endpoint", ""))
                server["endpoint"] = node_endpoint(str(node["id"]), local_endpoint)
                server["local_endpoint"] = local_endpoint
                server["node_id"] = node["id"]
                server["node_name"] = node["name"]
                server["node_enabled"] = node_enabled
                server["online"] = node_online
                server["node_state"] = node_state
                server["source_status"] = node_state
                if not node_online:
                    # Preserve the last known inventory for the base picker,
                    # but never present stale sessions as currently active.
                    for cluster in server.get("clusters", []):
                        if isinstance(cluster, dict):
                            cluster["sessions"] = []
                servers.append(server)

            if node_online:
                # Only a currently online node's heartbeat makes the aggregate
                # dashboard timestamp fresh. A saved snapshot from an offline
                # or administratively disabled node is inventory, not freshness.
                seen = str(node.get("last_seen") or "")
                if seen and (last_updated is None or seen > last_updated):
                    last_updated = seen
            elif node_state in {"DISABLED", "DETACHED"}:
                # A deliberate disconnection is not a link failure: report it
                # as an informational notice instead of a component problem.
                reason = str(node.get("detach_reason") or "").strip()
                notices.append({
                    "server": str(node["name"]),
                    "endpoint": str(node["hostname"]),
                    "state": node_state,
                    "at": str(node.get("detached_at") or ""),
                    "message": (
                        "Узел отключён администратором в Control Center"
                        if node_state == "DISABLED"
                        else "Server Node отключил связь с Control Center"
                        + (f": {reason}" if reason else "")
                    ),
                })
                continue
            else:
                errors.append({
                    "server": str(node["name"]),
                    "endpoint": str(node["hostname"]),
                    "error": "Серверный узел не в сети",
                })
            if node.get("last_error"):
                errors.append({
                    "server": str(node["name"]),
                    "endpoint": str(node["hostname"]),
                    "error": str(node["last_error"]),
                })
        return {
            "servers": servers,
            "errors": errors,
            "notices": notices,
            "last_updated": last_updated,
            "refreshing": False,
            "revision": self._revision + sum(hash(str(node["last_seen"])) for node in nodes),
            "control_status": {},
        }

    @staticmethod
    def _company_node_sessions(company: Company, node: dict[str, Any]) -> list[dict[str, Any]]:
        assigned = {
            (base.server_endpoint, base.cluster_id, base.infobase_id)
            for base in company.bases
            if base.source_type == "server_node"
        }
        result: list[dict[str, Any]] = []
        if not node["online"]:
            return result
        for server in normalize_node_snapshot(node.get("snapshot"))["servers"]:
            endpoint = node_endpoint(str(node["id"]), server["endpoint"])
            for cluster in server["clusters"]:
                cluster_id = cluster["cluster"]["id"]
                for session in cluster["sessions"]:
                    if (endpoint, cluster_id, str(session.get("infobase_id", ""))) not in assigned:
                        continue
                    item = dict(session)
                    item["source_id"] = f"node:{node['id']}"
                    item["source_session_id"] = str(session.get("id", ""))
                    result.append(item)
        return result

    def _company_sessions(self, company: Company) -> list[dict[str, Any]]:
        sessions: list[dict[str, Any]] = []
        for node in self.nodes.list_nodes():
            sessions.extend(self._company_node_sessions(company, node))
        excluded = {value.casefold() for value in company.excluded_users}
        for agent in self.agents.list_agents():
            if not agent["online"]:
                continue
            assigned_base_ids = {
                base.infobase_id
                for base in company.bases
                if base.source_type == "client_agent" and base.source_id == str(agent["id"])
            }
            legacy_agent_assignment = (
                not any(base.source_type == "client_agent" for base in company.bases)
                and str(agent.get("company_id")) == str(company.id)
            )
            if not assigned_base_ids and not legacy_agent_assignment:
                continue
            for session in agent.get("sessions") or []:
                if not isinstance(session, dict):
                    continue
                if assigned_base_ids and str(session.get("base_id", "")) not in assigned_base_ids:
                    continue
                if str(session.get("user_name", "")).casefold() in excluded:
                    continue
                sessions.append({
                    **session,
                    "id": session.get("session_id", ""),
                    "app_id": "1cv8c",
                    "source_id": f"agent:{agent['id']}",
                    "source_session_id": str(session.get("session_id", "")),
                })
        return [
            item for item in sessions
            if is_user_session(item, excluded_users=company.excluded_users)
        ]

    def _company_source_ids(self, company: Company) -> set[str]:
        sources: set[str] = set()
        has_client_agent_bases = False
        for base in company.bases:
            if base.source_type == "client_agent":
                has_client_agent_bases = True
                agent_id = base.source_id or base.server_endpoint.removeprefix("agent::")
                if agent_id:
                    sources.add(f"agent:{agent_id}")
            elif base.source_type == "server_node":
                node_id = base.source_id or (
                    base.server_endpoint.partition("::")[0]
                    if "::" in base.server_endpoint else company.node_id
                )
                if node_id:
                    sources.add(f"node:{node_id}")

        # Older agent assignments only carried company_id on the agent record.
        if not has_client_agent_bases:
            list_agents = getattr(self.agents, "list_agents", None)
            if callable(list_agents):
                sources.update(
                    f"agent:{agent['id']}"
                    for agent in list_agents()
                    if str(agent.get("company_id")) == str(company.id)
                )
        return sources

    def source_allowance(self, company: Company, source_id: str) -> int:
        """Allocate source caps whose total equals the finite company limit.

        An unlimited company returns zero with its policy inactive. For a finite
        limit, idle capacity is assigned to sources so a new source can admit
        sessions; when already over limit, the globally earliest sessions retain
        the available slots.
        """
        limit = max(0, int(company.session_limit))
        if limit == 0:
            return 0

        sessions = self._company_sessions(company)
        sessions.sort(key=lambda item: (
            str(item.get("started_at", "")),
            str(item.get("source_id", "")),
            str(item.get("source_session_id", "")),
        ))
        sources = self._company_source_ids(company)
        usage = Counter(str(item.get("source_id", "")) for item in sessions)
        sources.update(key for key in usage if key)
        if source_id not in sources or not sources:
            return 0

        if len(sessions) > limit:
            # The company is already over its global cap: retain the same
            # deterministic oldest-first order used by session aggregation.
            quotas = Counter(str(item.get("source_id", "")) for item in sessions[:limit])
        else:
            quotas = Counter({key: usage.get(key, 0) for key in sources})
            remaining = limit - len(sessions)
            ordered_sources = sorted(sources)

            # Give idle sources one slot before distributing remaining capacity.
            # If the company cap is smaller than its source count, some sources
            # necessarily receive a zero-capacity policy.
            for key in ordered_sources:
                if remaining <= 0:
                    break
                if usage.get(key, 0) == 0:
                    quotas[key] += 1
                    remaining -= 1

            share, remainder = divmod(remaining, len(ordered_sources))
            for index, key in enumerate(ordered_sources):
                quotas[key] += share + (1 if index < remainder else 0)

        return int(quotas.get(source_id, 0))

    def user_session_count(self, company: Company) -> int:
        return len(self._company_sessions(company))

    def policies_for_node(self, node_id: str) -> list[dict[str, Any]]:
        prefix = f"{node_id}::"
        policies: list[dict[str, Any]] = []
        for company in self.companies.list_companies():
            assigned = [
                base for base in company.bases
                if base.source_type == "server_node"
                and (
                    base.source_id == node_id
                    or base.server_endpoint.startswith(prefix)
                )
            ]
            if not assigned:
                continue
            enforcing = company_enforcing(company)
            limit_active = enforcing and company.session_limit > 0
            allowance = self.source_allowance(company, f"node:{node_id}") if limit_active else 0
            policies.append({
                "company_id": company.id,
                "company_name": company.name,
                "mode": company.mode,
                "control_enabled": bool(limit_active),
                "limit_active": bool(limit_active),
                "limit": allowance,
                "company_limit": int(company.session_limit) if limit_active else 0,
                "excluded_users": list(company.excluded_users),
                "offline_policy": company.offline_policy,
                "reservation_seconds": company.reservation_seconds,
                "bases": [
                    {
                        "endpoint": (
                            base.server_endpoint[len(prefix):]
                            if base.server_endpoint.startswith(prefix)
                            else base.server_endpoint
                        ),
                        "cluster_id": base.cluster_id,
                        "infobase_id": base.infobase_id,
                    }
                    for base in assigned
                ],
            })
        return policies

    def agent_policy(self, agent_id: str, company_id: int | None = None) -> dict[str, Any]:
        policies: list[dict[str, Any]] = []
        for company in self.companies.list_companies():
            assigned = [
                base for base in company.bases
                if base.source_type == "client_agent"
                and (base.source_id == agent_id or base.server_endpoint == f"agent::{agent_id}")
            ]
            legacy_assignment = (
                not assigned
                and company_id is not None
                and str(company.id) == str(company_id)
                and not any(base.source_type == "client_agent" for base in company.bases)
            )
            if not assigned and not legacy_assignment:
                continue
            enforcing = company_enforcing(company)
            limit_active = enforcing and company.session_limit > 0
            allowance = self.source_allowance(company, f"agent:{agent_id}") if limit_active else 0
            policies.append({
                "company_id": company.id,
                "company_name": company.name,
                "mode": company.mode,
                "control_enabled": bool(limit_active),
                "limit_active": bool(limit_active),
                "limit_scope": "company",
                "limit": allowance,
                "company_limit": int(company.session_limit) if limit_active else 0,
                "excluded_users": list(company.excluded_users),
                "offline_policy": company.offline_policy,
                "reservation_seconds": company.reservation_seconds,
                "bases": [
                    {"base_id": base.infobase_id, "name": base.infobase_name, "path": base.base_path}
                    for base in assigned
                ],
            })
        legacy = policies[0] if len(policies) == 1 else None
        return {
            "companies": policies,
            "control_enabled": bool(legacy and legacy["control_enabled"]),
            "limit_active": bool(legacy and legacy["limit_active"]),
            "limit": int(legacy["limit"]) if legacy else 0,
            "company_limit": int(legacy["company_limit"]) if legacy else 0,
            "excluded_users": list(legacy["excluded_users"]) if legacy else [],
        }
