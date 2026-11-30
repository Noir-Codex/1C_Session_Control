"""Archived duplicate agent API."""
from __future__ import annotations

import hmac
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from server.agents.store import AgentStoreError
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
    if int(value.get("protocol_version", PROTOCOL_VERSION)) != PROTOCOL_VERSION:
        raise HTTPException(409, "Несовместимая версия протокола")
    return value


def _authenticate(request: Request, agent_id: str) -> None:
    if not request.app.state.agents.authenticate(agent_id, _bearer(request)):
        raise HTTPException(401, "Неверные учётные данные агента")


@router.post("/register", status_code=201)
async def register_agent(request: Request) -> dict[str, Any]:
    payload = await _json(request)
    supplied = str(payload.pop("registration_token", ""))
    expected = request.app.state.settings.agent_registration_token
    if not expected or not hmac.compare_digest(supplied, expected):
        raise HTTPException(403, "Неверный код регистрации")
    try:
        agent_id, token = await run_in_threadpool(request.app.state.agents.register, payload)
    except AgentStoreError as exc:
        raise HTTPException(409, str(exc)) from exc
    log.warning("Зарегистрирован новый агент %s (%s)", payload.get("hostname"), agent_id)
    return {"protocol_version": PROTOCOL_VERSION, "agent_id": agent_id, "agent_token": token}


@router.post("/{agent_id}/heartbeat")
async def heartbeat(request: Request, agent_id: str) -> dict[str, Any]:
    _authenticate(request, agent_id)
    payload = await _json(request)
    try:
        policy = await run_in_threadpool(
            request.app.state.agents.heartbeat,
            agent_id,
            payload,
            request.client.host if request.client else "",
        )
    except AgentStoreError as exc:
        raise HTTPException(404, str(exc)) from exc
    policy.update(await run_in_threadpool(
        request.app.state.monitor.agent_policy,
        agent_id,
        int(policy["company_id"]) if policy.get("company_id") is not None else None,
    ))
    return {"protocol_version": PROTOCOL_VERSION, "policy": policy}


@router.post("/{agent_id}/commands/{command_id}/ack")
async def acknowledge_command(request: Request, agent_id: str, command_id: int) -> dict[str, bool]:
    _authenticate(request, agent_id)
    payload = await _json(request)
    try:
        await run_in_threadpool(
            request.app.state.agents.acknowledge,
            agent_id,
            command_id,
            bool(payload.get("success")),
            str(payload.get("result", "")),
        )
    except AgentStoreError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}

