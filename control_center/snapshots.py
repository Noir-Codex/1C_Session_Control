"""Defensive normalization of component snapshots received by Control Center."""
from __future__ import annotations

from typing import Any


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def normalize_node_snapshot(raw: Any) -> dict[str, Any]:
    """Return a structurally safe copy of a snapshot pushed by a Server Node.

    A single malformed node (``cluster: null``, non-dict items, missing keys)
    must not break policy calculation or every page of the Control Center.
    Unknown keys are preserved; required keys get safe defaults.
    """
    if not isinstance(raw, dict):
        return {"servers": [], "errors": []}
    snapshot = dict(raw)
    servers: list[dict[str, Any]] = []
    for raw_server in raw.get("servers") if isinstance(raw.get("servers"), list) else []:
        if not isinstance(raw_server, dict):
            continue
        server = dict(raw_server)
        server["endpoint"] = _text(raw_server.get("endpoint"))
        server["server_name"] = _text(raw_server.get("server_name") or raw_server.get("name") or server["endpoint"])
        clusters: list[dict[str, Any]] = []
        for raw_cluster in raw_server.get("clusters") if isinstance(raw_server.get("clusters"), list) else []:
            if not isinstance(raw_cluster, dict):
                continue
            cluster_snapshot = dict(raw_cluster)
            info = raw_cluster.get("cluster") if isinstance(raw_cluster.get("cluster"), dict) else {}
            cluster_id = _text(info.get("id") or raw_cluster.get("cluster_id"))
            cluster_snapshot["cluster"] = {**info, "id": cluster_id, "name": _text(info.get("name") or cluster_id)}
            infobases = []
            for raw_base in raw_cluster.get("infobases") if isinstance(raw_cluster.get("infobases"), list) else []:
                if isinstance(raw_base, dict) and _text(raw_base.get("id")).strip():
                    base = dict(raw_base)
                    base["id"] = _text(raw_base.get("id"))
                    base["name"] = _text(raw_base.get("name") or base["id"])
                    infobases.append(base)
            sessions = []
            for raw_session in raw_cluster.get("sessions") if isinstance(raw_cluster.get("sessions"), list) else []:
                if isinstance(raw_session, dict):
                    session = dict(raw_session)
                    session["id"] = _text(raw_session.get("id") or raw_session.get("session_id"))
                    session["infobase_id"] = _text(raw_session.get("infobase_id") or raw_session.get("base_id"))
                    sessions.append(session)
            cluster_snapshot["infobases"] = infobases
            cluster_snapshot["sessions"] = sessions
            clusters.append(cluster_snapshot)
        server["clusters"] = clusters
        servers.append(server)
    snapshot["servers"] = servers
    snapshot["errors"] = raw.get("errors") if isinstance(raw.get("errors"), list) else []
    return snapshot
