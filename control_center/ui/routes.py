from __future__ import annotations

import hmac
import logging
import threading
import time
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from control_center.agents.store import AgentStoreError
from control_center.nodes.store import NodeStoreError
from control_center.registration import InvitationFlashStore
from control_center.settings import (
    CenterConfigurationError,
    hash_admin_password,
    resolve_center_path,
    save_center_settings,
    verify_admin_password,
)
from shared.auth import ClusterCredentials, CredentialStore
from shared.company_store import CompanyStoreError
from shared.session_rules import application_name
from shared.ui.routes import (
    AUTH_MAX_AGE,
    auth_cookie_name,
    current_credentials,
    dashboard_data,
    form_fields,
    login_page,
    redirect,
    render_page,
)


router = APIRouter()
templates = Jinja2Templates(directory=[
    Path(__file__).parent / "templates",
    Path(__file__).resolve().parents[2] / "shared" / "ui" / "templates",
])


def _invitation_flash_store(request: Request) -> InvitationFlashStore:
    store = getattr(request.app.state, "invitation_flashes", None)
    if store is None:
        store = InvitationFlashStore()
        request.app.state.invitation_flashes = store
    return store


def _consume_invitation_flash(
    request: Request, component_type: str
) -> dict[str, object] | None:
    key = request.query_params.get("invitation_flash", "")
    invitation = _invitation_flash_store(request).consume(key)
    if invitation is None or invitation.get("component_type") != component_type:
        return None
    return invitation


_LOGIN_FAILURE_WINDOW_SECONDS = 300.0
_LOGIN_MAX_FAILURES = 5
_LOGIN_LOCKOUT_SECONDS = 60.0
_login_failures: dict[str, list[float]] = {}
_login_lock = threading.Lock()


def _secret_equal(supplied: str, expected: str) -> bool:
    # hmac.compare_digest() rejects non-ASCII *str* values with TypeError, so
    # Cyrillic logins/passwords must be compared as UTF-8 bytes.
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def _login_key(username: str) -> str:
    return username.strip().casefold()


def _login_blocked(username: str, now: float) -> bool:
    with _login_lock:
        recent = [moment for moment in _login_failures.get(_login_key(username), []) if now - moment < _LOGIN_FAILURE_WINDOW_SECONDS]
        if recent:
            _login_failures[_login_key(username)] = recent
        else:
            _login_failures.pop(_login_key(username), None)
        return len(recent) >= _LOGIN_MAX_FAILURES and now - recent[-1] < _LOGIN_LOCKOUT_SECONDS


def _register_login_result(username: str, success: bool, now: float) -> None:
    with _login_lock:
        key = _login_key(username)
        if success:
            _login_failures.pop(key, None)
            return
        failures = _login_failures.setdefault(key, [])
        failures.append(now)
        del failures[:-_LOGIN_MAX_FAILURES * 2]
        if len(_login_failures) > 10_000:
            _login_failures.clear()


def validate_credentials(application, credentials: ClusterCredentials) -> None:
    settings = application.state.settings
    now = time.monotonic()
    if _login_blocked(credentials.username, now):
        raise ValueError("слишком много неудачных попыток входа, повторите через минуту")
    valid = _secret_equal(credentials.username, settings.admin_username) & verify_admin_password(
        credentials.password, settings.admin_password
    )
    _register_login_result(credentials.username, valid, now)
    if not valid:
        raise ValueError("неверное имя пользователя или пароль Control Center")


async def _record_admin_event(
    request: Request,
    event_type: str,
    *,
    level: str = "INFO",
    company_id: str | int | None = None,
    company_name: str = "",
    source_type: str = "",
    source_id: str = "",
    source_name: str = "",
    object_type: str = "",
    object_id: str = "",
    result: str = "",
    description: str = "",
) -> None:
    store = getattr(request.app.state, "events", None)
    if store is None:
        return
    credentials = current_credentials(request)
    await run_in_threadpool(
        store.record,
        event_type,
        level=level,
        company_id=company_id,
        company_name=company_name,
        source_type=source_type,
        source_id=source_id,
        source_name=source_name,
        user_name=credentials.username if credentials else "",
        object_type=object_type,
        object_id=object_id,
        result=result,
        description=description,
    )


@router.get("/health", tags=["service"])
async def health(request: Request) -> dict[str, object]:
    state = request.app.state.monitor.state()
    return {
        "status": "ok",
        "mode": "DISTRIBUTED_CONTROL",
        "nodes_configured": len(request.app.state.nodes.list_nodes()),
        "last_updated": state["last_updated"],
    }


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def overview(request: Request) -> HTMLResponse:
    return await render_page(
        request,
        "overview.html",
        active_page="overview",
        page_title="Общий обзор",
        page_description="Централизованный мониторинг инфраструктуры 1С.",
    )


@router.get("/nodes", response_class=HTMLResponse, include_in_schema=False)
async def nodes_page(request: Request) -> HTMLResponse:
    invitations = await run_in_threadpool(
        request.app.state.registration_codes.list_recent, "server_node"
    )
    invitation = (
        _consume_invitation_flash(request, "server_node")
        if current_credentials(request) is not None
        else None
    )
    response = await render_page(
        request,
        "nodes.html",
        active_page="nodes",
        page_title="Серверные узлы",
        page_description="Зарегистрированные Server Node и их локальное состояние.",
        extra={
            "nodes": await run_in_threadpool(request.app.state.nodes.list_nodes),
            "registration_codes": invitations,
            "invitation": invitation,
        },
    )
    if invitation is not None:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
    return response


@router.post("/nodes/invitations", response_class=HTMLResponse, include_in_schema=False)
async def create_node_invitation(request: Request) -> HTMLResponse:
    if current_credentials(request) is None:
        return login_page(request)
    fields = await form_fields(request)
    try:
        lifetime = int(fields.get("lifetime_minutes", ["30"])[0])
        code_id, code, expires_at = await run_in_threadpool(
            request.app.state.registration_codes.create, "server_node", lifetime
        )
    except ValueError as exc:
        return await render_page(
            request, "nodes.html", active_page="nodes", page_title="Серверные узлы",
            page_description="Зарегистрированные Server Node и их локальное состояние.",
            extra={
                "nodes": request.app.state.nodes.list_nodes(),
                "registration_codes": request.app.state.registration_codes.list_recent("server_node"),
                "invitation_error": str(exc),
            },
        )
    await _record_admin_event(
        request,
        "registration_code_created",
        source_type="server_node",
        source_name="Server Node invitation",
        object_type="registration_code",
        object_id=str(code_id),
        result="created",
        description=f"Создан одноразовый код для Server Node, истекает {expires_at}",
    )
    flash_key = _invitation_flash_store(request).create({
        "component_type": "server_node",
        "id": code_id,
        "code": code,
        "expires_at": expires_at,
        "center_url": str(request.base_url).rstrip("/"),
    })
    query = urlencode({"invitation_flash": flash_key})
    return RedirectResponse(url=f"/nodes?{query}", status_code=303)


@router.post("/nodes/invitations/{code_id}/cancel", include_in_schema=False)
async def cancel_node_invitation(request: Request, code_id: int) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/nodes")
    canceled = await run_in_threadpool(request.app.state.registration_codes.cancel, code_id)
    if canceled:
        await _record_admin_event(
            request,
            "registration_code_canceled",
            source_type="server_node",
            object_type="registration_code",
            object_id=str(code_id),
            result="canceled",
            description="Отменён код регистрации Server Node",
        )
    return redirect(message="Код регистрации отменён", path="/nodes")


@router.get("/nodes/{node_id}", response_class=HTMLResponse, include_in_schema=False)
async def node_page(request: Request, node_id: str) -> HTMLResponse:
    if current_credentials(request) is None:
        return login_page(request)
    node = await run_in_threadpool(request.app.state.nodes.get_node, node_id)
    if node is None:
        return redirect(error="Серверный узел не найден", path="/nodes")
    clusters: list[dict[str, object]] = []
    sessions: list[dict[str, object]] = []
    for server in node["snapshot"].get("servers", []):
        for cluster in server.get("clusters", []):
            item = dict(cluster)
            item["endpoint"] = server.get("endpoint", "")
            clusters.append(item)
            for session in cluster.get("sessions", []):
                session_item = dict(session)
                session_item["endpoint"] = server.get("endpoint", "")
                session_item["cluster_id"] = cluster.get("cluster", {}).get("id", "")
                session_item["app_name"] = application_name(session_item.get("app_id", ""))
                sessions.append(session_item)
    return await render_page(
        request, "node_detail.html", active_page="nodes", page_title=str(node["name"]),
        page_description="Состояние, базы, сеансы и команды выбранного Server Node.",
        extra={
            "node": node,
            "node_clusters": clusters,
            "node_sessions": sessions,
            "requested_command": next(
                (
                    dict(item)
                    for item in node.get("commands", [])
                    if str(item.get("id", "")) == request.query_params.get("command_id", "").strip()
                ),
                None,
            ),
        },
    )


# Commands an administrator may send directly from a component page. Company
# changes and settings travel only through their dedicated, validated routes.
UI_COMMAND_TYPES = frozenset({"refresh_state", "restart_monitoring", "terminate_session"})


def _component_path(prefix: str, component_id: str) -> str:
    return f"{prefix}/{quote(component_id, safe='')}"


@router.post("/nodes/{node_id}/commands", include_in_schema=False)
async def send_node_command(request: Request, node_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/nodes")
    fields = await form_fields(request)
    command_type = fields.get("command_type", [""])[0]
    if command_type not in UI_COMMAND_TYPES:
        return redirect(error="Эту команду нельзя отправить со страницы узла", path=_component_path("/nodes", node_id))
    claimed_target = fields.get("target_id", [""])[0].strip()
    if command_type == "terminate_session" and not claimed_target:
        return redirect(error="Не указан целевой Server Node", path=_component_path("/nodes", node_id))
    if command_type != "terminate_session" and not claimed_target:
        claimed_target = node_id
    if claimed_target != node_id:
        return redirect(error="Команда не совпадает с выбранным Server Node", path=_component_path("/nodes", node_id))
    allowed_fields = {"endpoint", "cluster_id", "session_id"}
    payload = {
        key: values[0]
        for key, values in fields.items()
        if key in allowed_fields and values
    }
    if command_type == "terminate_session":
        termination_fields = ("endpoint", "cluster_id", "base_id", "session_id", "reason")
        for key in termination_fields:
            value = fields.get(key, [""])[0].strip()
            if not value:
                return redirect(error="Для завершения сеанса укажите точную цель и причину", path=_component_path("/nodes", node_id))
            payload[key] = value
        if len(payload["reason"]) > 500:
            return redirect(error="Причина не должна превышать 500 символов", path=_component_path("/nodes", node_id))
    try:
        command_id = await run_in_threadpool(
            request.app.state.nodes.queue_command, node_id, command_type, payload
        )
    except NodeStoreError as exc:
        return redirect(error=str(exc), path=_component_path("/nodes", node_id))
    await _record_admin_event(
        request,
        "command_queued",
        source_type="server_node",
        source_id=node_id,
        source_name=node_id,
        object_type="command",
        object_id=str(command_type),
        result="queued",
        description=f"Команда {command_type} поставлена в очередь для узла {node_id}",
    )
    if command_type == "refresh_state":
        message = f"Запрос состояния отправлен узлу (команда {command_id}). Результат проверки связи появится в таблице команд"
    else:
        message = f"Команда {command_type} поставлена в очередь (ID {command_id})"
    query = urlencode({"message": message, "command_id": str(command_id)})
    return RedirectResponse(
        url=f"{_component_path('/nodes', node_id)}?{query}", status_code=303
    )


@router.post("/nodes/{node_id}/disable", include_in_schema=False)
async def disable_node(request: Request, node_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/nodes")
    try:
        await run_in_threadpool(request.app.state.nodes.set_enabled, node_id, False)
    except NodeStoreError as exc:
        return redirect(error=str(exc), path="/nodes")
    await _record_admin_event(
        request,
        "component_disabled",
        level="WARNING",
        source_type="server_node",
        source_id=node_id,
        source_name=node_id,
        object_type="Server Node",
        object_id=node_id,
        result="disabled",
        description="Серверный узел отключён в Control Center",
    )
    return redirect(
        message=(
            "Server Node отключён в Control Center. Регистрация и токен сохранены, "
            "но центр больше не отправляет этому узлу команды."
        ),
        path=_component_path("/nodes", node_id),
    )


@router.post("/nodes/{node_id}/enable", include_in_schema=False)
async def enable_node(request: Request, node_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/nodes")
    try:
        await run_in_threadpool(request.app.state.nodes.set_enabled, node_id, True)
    except NodeStoreError as exc:
        return redirect(error=str(exc), path="/nodes")
    await _record_admin_event(
        request,
        "component_enabled",
        source_type="server_node",
        source_id=node_id,
        source_name=node_id,
        object_type="Server Node",
        object_id=node_id,
        result="enabled",
        description="Серверный узел включён в Control Center",
    )
    return redirect(
        message="Server Node снова включён в Control Center.",
        path=_component_path("/nodes", node_id),
    )


@router.post("/nodes/{node_id}/deregister", include_in_schema=False)
async def deregister_node(request: Request, node_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/nodes")
    try:
        await run_in_threadpool(request.app.state.nodes.deregister, node_id)
    except NodeStoreError as exc:
        return redirect(error=str(exc), path="/nodes")
    await _record_admin_event(
        request,
        "registration_removed",
        level="WARNING",
        source_type="server_node",
        source_id=node_id,
        source_name=node_id,
        object_type="Server Node",
        object_id=node_id,
        result="removed",
        description="Регистрация Server Node удалена",
    )
    return redirect(
        message=(
            "Регистрация Server Node удалена, прежний токен отозван. "
            "Для повторного подключения создайте новый одноразовый код."
        ),
        path="/nodes",
    )


@router.get("/agents", response_class=HTMLResponse, include_in_schema=False)
async def agents_page(request: Request) -> HTMLResponse:
    agents = await run_in_threadpool(request.app.state.agents.list_agents)
    invitation = (
        _consume_invitation_flash(request, "client_agent")
        if current_credentials(request) is not None
        else None
    )
    company_names = {company.id: company.name for company in request.app.state.companies.list_companies()}
    for agent in agents:
        agent["company_name"] = company_names.get(agent["company_id"], "Не назначена")
    response = await render_page(
        request, "agents.html", active_page="agents", page_title="Клиентские агенты",
        page_description="Компьютеры с файловыми информационными базами 1С.",
        extra={
            "agents": agents,
            "registration_codes": await run_in_threadpool(
                request.app.state.registration_codes.list_recent, "client_agent"
            ),
            "invitation": invitation,
        },
    )
    if invitation is not None:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
    return response


@router.post("/agents/invitations", response_class=HTMLResponse, include_in_schema=False)
async def create_agent_invitation(request: Request) -> HTMLResponse:
    if current_credentials(request) is None:
        return login_page(request)
    fields = await form_fields(request)
    try:
        lifetime = int(fields.get("lifetime_minutes", ["30"])[0])
        code_id, code, expires_at = await run_in_threadpool(
            request.app.state.registration_codes.create, "client_agent", lifetime
        )
    except ValueError as exc:
        agents = await run_in_threadpool(request.app.state.agents.list_agents)
        company_names = {company.id: company.name for company in request.app.state.companies.list_companies()}
        for agent in agents:
            agent["company_name"] = company_names.get(agent["company_id"], "Не назначена")
        return await render_page(
            request,
            "agents.html",
            active_page="agents",
            page_title="Клиентские агенты",
            page_description="Компьютеры с файловыми информационными базами 1С.",
            extra={
                "agents": agents,
                "registration_codes": await run_in_threadpool(
                    request.app.state.registration_codes.list_recent, "client_agent"
                ),
                "invitation_error": str(exc),
            },
        )
    await _record_admin_event(
        request,
        "registration_code_created",
        source_type="client_agent",
        source_name="Client Agent invitation",
        object_type="registration_code",
        object_id=str(code_id),
        result="created",
        description=f"Создан одноразовый код для Client Agent, истекает {expires_at}",
    )
    agents = await run_in_threadpool(request.app.state.agents.list_agents)
    company_names = {company.id: company.name for company in request.app.state.companies.list_companies()}
    for agent in agents:
        agent["company_name"] = company_names.get(agent["company_id"], "Не назначена")
    flash_key = _invitation_flash_store(request).create({
        "component_type": "client_agent",
        "id": code_id,
        "code": code,
        "expires_at": expires_at,
        "center_url": str(request.base_url).rstrip("/"),
    })
    query = urlencode({"invitation_flash": flash_key})
    return RedirectResponse(url=f"/agents?{query}", status_code=303)


@router.post("/agents/invitations/{code_id}/cancel", include_in_schema=False)
async def cancel_agent_invitation(request: Request, code_id: int) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/agents")
    canceled = await run_in_threadpool(request.app.state.registration_codes.cancel, code_id)
    if canceled:
        await _record_admin_event(
            request,
            "registration_code_canceled",
            source_type="client_agent",
            object_type="registration_code",
            object_id=str(code_id),
            result="canceled",
            description="Отменён код регистрации Client Agent",
        )
    return redirect(message="Код регистрации отменён", path="/agents")


@router.get("/agents/{agent_id}", response_class=HTMLResponse, include_in_schema=False)
async def agent_page(request: Request, agent_id: str) -> HTMLResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return login_page(request)
    agent = await run_in_threadpool(request.app.state.agents.get_agent, agent_id)
    if agent is None:
        return redirect(error="Агент не найден", path="/agents")
    companies = request.app.state.companies.list_companies()
    names = {company.id: company.name for company in companies}
    agent["company_name"] = names.get(agent["company_id"], "Не назначена")
    data = await run_in_threadpool(dashboard_data, request, credentials)
    context_provider = getattr(request.app.state, "page_context", None)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="agent_detail.html",
        context={
            **data,
            **(context_provider() if context_provider else {}),
            "agent": agent, "companies_list": companies,
            "cluster_user": credentials.username, "active_page": "agents",
            "page_title": str(agent["name"]),
            "page_description": "Состояние, базы, сеансы и команды клиентского агента.",
            "message": request.query_params.get("message"),
            "page_error": request.query_params.get("error"),
        },
    )


@router.post("/agents/{agent_id}/settings", include_in_schema=False)
async def update_agent_settings(request: Request, agent_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/agents")
    fields = await form_fields(request)
    try:
        company_text = fields.get("company_id", [""])[0].strip()
        await run_in_threadpool(
            request.app.state.agents.update_settings,
            agent_id,
            int(company_text) if company_text else None,
            fields.get("control_enabled", [""])[0] == "on",
            int(fields.get("local_limit", ["0"])[0]),
            fields.get("excluded_users", [""])[0],
        )
    except (ValueError, AgentStoreError) as exc:
        return redirect(error=str(exc), path=_component_path("/agents", agent_id))
    await _record_admin_event(
        request,
        "settings_changed",
        company_id=company_text or None,
        source_type="client_agent",
        source_id=agent_id,
        source_name=agent_id,
        object_type="Client Agent settings",
        object_id=agent_id,
        result="queued",
        description="Настройки контроля и компании переданы агенту",
    )
    return redirect(message="Настройки отправлены агенту", path=_component_path("/agents", agent_id))


@router.post("/agents/{agent_id}/commands", include_in_schema=False)
async def send_agent_command(request: Request, agent_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/agents")
    fields = await form_fields(request)
    command_type = fields.get("command_type", [""])[0]
    if command_type not in UI_COMMAND_TYPES:
        return redirect(error="Эту команду нельзя отправить со страницы агента", path=_component_path("/agents", agent_id))
    claimed_target = fields.get("target_id", [""])[0].strip()
    if command_type == "terminate_session" and not claimed_target:
        return redirect(error="Не указан целевой Client Agent", path=_component_path("/agents", agent_id))
    if command_type != "terminate_session" and not claimed_target:
        claimed_target = agent_id
    if claimed_target != agent_id:
        return redirect(error="Команда не совпадает с выбранным Client Agent", path=_component_path("/agents", agent_id))
    payload = {}
    if command_type == "terminate_session":
        termination_fields = ("base_id", "session_id", "reason")
        for key in termination_fields:
            value = fields.get(key, [""])[0].strip()
            if not value:
                return redirect(error="Для завершения сеанса укажите базу, сеанс и причину", path=_component_path("/agents", agent_id))
            payload[key] = value
        if len(payload["reason"]) > 500:
            return redirect(error="Причина не должна превышать 500 символов", path=_component_path("/agents", agent_id))
    elif fields.get("session_id", [""])[0].strip():
        payload["session_id"] = fields["session_id"][0].strip()
    try:
        await run_in_threadpool(
            request.app.state.agents.queue_command,
            agent_id,
            command_type,
            payload,
        )
    except AgentStoreError as exc:
        return redirect(error=str(exc), path=_component_path("/agents", agent_id))
    await _record_admin_event(
        request,
        "command_queued",
        source_type="client_agent",
        source_id=agent_id,
        source_name=agent_id,
        object_type="command",
        object_id=fields.get("command_type", [""])[0],
        result="queued",
        description=f"Команда {fields.get('command_type', [''])[0]} поставлена в очередь для агента {agent_id}",
    )
    return redirect(message="Команда поставлена в очередь", path=_component_path("/agents", agent_id))


@router.post("/agents/{agent_id}/disable", include_in_schema=False)
async def disable_agent(request: Request, agent_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/agents")
    try:
        await run_in_threadpool(request.app.state.agents.set_enabled, agent_id, False)
    except AgentStoreError as exc:
        return redirect(error=str(exc), path="/agents")
    await _record_admin_event(
        request,
        "component_disabled",
        level="WARNING",
        source_type="client_agent",
        source_id=agent_id,
        source_name=agent_id,
        object_type="Client Agent",
        object_id=agent_id,
        result="disabled",
        description="Клиентский агент отключён в Control Center",
    )
    return redirect(message="Клиентский агент отключён", path=_component_path("/agents", agent_id))


@router.post("/agents/{agent_id}/enable", include_in_schema=False)
async def enable_agent(request: Request, agent_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/agents")
    try:
        await run_in_threadpool(request.app.state.agents.set_enabled, agent_id, True)
    except AgentStoreError as exc:
        return redirect(error=str(exc), path="/agents")
    await _record_admin_event(
        request,
        "component_enabled",
        source_type="client_agent",
        source_id=agent_id,
        source_name=agent_id,
        object_type="Client Agent",
        object_id=agent_id,
        result="enabled",
        description="Клиентский агент включён в Control Center",
    )
    return redirect(message="Клиентский агент включён", path=_component_path("/agents", agent_id))


@router.post("/agents/{agent_id}/deregister", include_in_schema=False)
async def deregister_agent(request: Request, agent_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/agents")
    try:
        await run_in_threadpool(request.app.state.agents.deregister, agent_id)
    except AgentStoreError as exc:
        return redirect(error=str(exc), path="/agents")
    await _record_admin_event(
        request,
        "registration_removed",
        level="WARNING",
        source_type="client_agent",
        source_id=agent_id,
        source_name=agent_id,
        object_type="Client Agent",
        object_id=agent_id,
        result="removed",
        description="Регистрация Client Agent удалена",
    )
    return redirect(message="Регистрация Client Agent удалена", path="/agents")


def _replace_log_handler(log_file: Path) -> None:
    target = log_file.resolve()
    root = logging.getLogger()
    current = [handler for handler in root.handlers if isinstance(handler, logging.FileHandler)]
    if any(Path(handler.baseFilename).resolve() == target for handler in current):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(target, maxBytes=10 * 1024 * 1024, backupCount=10, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%d.%m.%Y %H:%M:%S"))
    root.addHandler(handler)
    for old in current:
        root.removeHandler(old)
        old.close()


@router.get("/limits", response_class=HTMLResponse, include_in_schema=False)
async def limits_page(request: Request) -> HTMLResponse:
    central_companies = await run_in_threadpool(request.app.state.companies.list_companies)
    return await render_page(
        request,
        "limits.html",
        active_page="limits",
        page_title="Общие лимиты",
        page_description="Политика сеансов и автономной работы по компаниям.",
        extra={"editable_company_ids": {str(company.id) for company in central_companies}},
    )


def _limit_form_values(fields: dict[str, list[str]]) -> tuple[int, str, str, int, str]:
    try:
        session_limit = int(fields.get("session_limit", [""])[0].strip())
        reservation_seconds = int(fields.get("reservation_seconds", ["300"])[0].strip())
    except (ValueError, IndexError) as exc:
        raise ValueError("Введите целые значения лимита и времени резерва") from exc
    mode = fields.get("mode", ["monitor"])[0].strip()
    offline_policy = fields.get("offline_policy", ["last_policy"])[0].strip()
    excluded_users = fields.get("excluded_users", [""])[0]
    if mode not in {"monitor", "warn", "enforce"}:
        raise ValueError("Выберите корректный режим лимита")
    if offline_policy not in {"last_policy", "reserve", "deny_new", "monitor"}:
        raise ValueError("Выберите корректную политику работы без связи")
    if reservation_seconds < 0 or reservation_seconds > 31_536_000:
        raise ValueError("Время резерва должно быть от 0 до 365 дней")
    return session_limit, mode, offline_policy, reservation_seconds, excluded_users


@router.post("/limits/{company_id}", include_in_schema=False)
async def update_company_limits(request: Request, company_id: str) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/limits")
    try:
        numeric_id = int(company_id)
        fields = await form_fields(request)
        session_limit, mode, offline_policy, reservation_seconds, excluded_users = _limit_form_values(fields)
        current = await run_in_threadpool(request.app.state.companies.list_companies)
        company = next((item for item in current if item.id == numeric_id), None)
        if company is None:
            raise CompanyStoreError("Центральная компания не найдена")
        await run_in_threadpool(
            request.app.state.companies.update_control_settings,
            numeric_id,
            session_limit,
            mode == "enforce",
            excluded_users,
            mode=mode,
            offline_policy=offline_policy,
            reservation_seconds=reservation_seconds,
        )
    except (ValueError, CompanyStoreError) as exc:
        return redirect(error=str(exc), path="/limits")
    await _record_admin_event(
        request,
        "limit_policy_changed",
        company_id=numeric_id,
        company_name=company.name,
        object_type="company_limit",
        object_id=str(numeric_id),
        result="saved",
        description=(
            f"Лимит {session_limit}; режим {mode}; offline policy {offline_policy}; "
            f"резерв {reservation_seconds} сек."
        ),
    )
    return redirect(message="Политика лимита сохранена", path="/limits")


@router.get("/settings", response_class=HTMLResponse, include_in_schema=False)
async def settings_page(request: Request) -> HTMLResponse:
    settings = request.app.state.settings
    return await render_page(
        request, "settings.html", active_page="settings", page_title="Настройки Control Center",
        page_description="Учётная запись центра и параметры состояния компонентов.",
        extra={
            "log_file": str(settings.log_file),
            "admin_username": settings.admin_username,
            "agent_registration_token": settings.agent_registration_token,
            "component_offline_seconds": settings.component_offline_seconds,
            "bind_host": settings.bind_host,
            "port": settings.port,
            "tls_certfile": str(settings.tls_certfile or ""),
            "tls_keyfile": str(settings.tls_keyfile or ""),
            "config_path": str(request.app.state.config_path),
        },
    )


@router.post("/settings", include_in_schema=False)
async def update_settings(request: Request) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется вход администратора", path="/settings")
    fields = await form_fields(request)
    current = request.app.state.settings
    try:
        username = fields.get("admin_username", [""])[0].strip()
        log_file = fields.get("log_file", [""])[0].strip()
        offline = int(fields.get("component_offline_seconds", ["60"])[0])
        bind_host = fields.get("bind_host", ["127.0.0.1"])[0].strip()
        port = int(fields.get("port", ["8000"])[0])
        tls_certfile_value = fields.get("tls_certfile", [""])[0].strip()
        tls_keyfile_value = fields.get("tls_keyfile", [""])[0].strip()
        new_password = fields.get("admin_password", [""])[0]
        if not username or not log_file or offline < 15:
            raise CenterConfigurationError("Проверьте логин, журнал и тайм-аут компонентов")
        if new_password and len(new_password) < 12:
            raise CenterConfigurationError("Новый пароль администратора должен содержать не менее 12 символов")
        settings = replace(
            current,
            log_file=resolve_center_path(request.app.state.config_path, log_file),
            admin_username=username,
            admin_password=hash_admin_password(new_password) if new_password else current.admin_password,
            agent_registration_token=fields.get("agent_registration_token", [""])[0].strip() or current.agent_registration_token,
            component_offline_seconds=offline,
            bind_host=bind_host,
            port=port,
            tls_certfile=(resolve_center_path(request.app.state.config_path, tls_certfile_value) if tls_certfile_value else None),
            tls_keyfile=(resolve_center_path(request.app.state.config_path, tls_keyfile_value) if tls_keyfile_value else None),
        )
        settings.validate_network()
        await run_in_threadpool(save_center_settings, request.app.state.config_path, settings)
        await run_in_threadpool(_replace_log_handler, settings.log_file)
    except (ValueError, OSError, CenterConfigurationError) as exc:
        return redirect(error=str(exc), path="/settings")
    credentials_changed = (
        settings.admin_username != current.admin_username
        or settings.admin_password != current.admin_password
    )
    request.app.state.settings = settings
    request.app.state.agents.offline_seconds = settings.component_offline_seconds
    request.app.state.nodes.offline_seconds = settings.component_offline_seconds
    await _record_admin_event(
        request,
        "settings_changed",
        object_type="Control Center settings",
        result="saved",
        description=(
            "Изменены параметры Control Center и тайм-аут компонентов"
            + ("; учётные данные администратора изменены, прочие сеансы входа завершены" if credentials_changed else "")
        ),
    )
    response = redirect(message="Настройки сохранены. Новые сетевые параметры вступят в силу после перезапуска службы.", path="/settings")
    if credentials_changed:
        # Invalidate every browser session issued for the old credentials and
        # keep only the administrator who made the change signed in.
        old_store = request.app.state.credentials
        new_store = CredentialStore(ttl_seconds=getattr(old_store, "ttl_seconds", 8 * 60 * 60))
        active = current_credentials(request)
        token = new_store.create(ClusterCredentials(
            settings.admin_username, new_password or (active.password if active else ""),
        ))
        request.app.state.credentials = new_store
        response.set_cookie(
            auth_cookie_name(request), token, max_age=AUTH_MAX_AGE, httponly=True,
            samesite="lax", secure=request.url.scheme == "https",
        )
    return response
