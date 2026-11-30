"""Archived mixed-role router; excluded from all application builds."""
from __future__ import annotations

import base64
import hmac
import logging
import re
import ssl
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from control_center.settings import (
    CenterConfigurationError,
    CenterSettings,
    save_center_settings,
)
from control_center.nodes.store import NodeStoreError
from control_center.agents.store import AgentStoreError
from server_node.local_config import RasServer, Settings, _find_rac
from server_node.onec.rac import RacError
from server_node.storage import NodeConfig
from shared.auth import ClusterCredentials
from shared.company_store import AssignedInfobase, Company, CompanyStoreError
from shared.session_rules import application_name, is_user_session

log = logging.getLogger(__name__)
router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
AUTH_COOKIE = "session_control_auth"
AUTH_MAX_AGE = 8 * 60 * 60


def _is_control_center(request: Request) -> bool:
    return getattr(request.app.state, "deployment_role", "control_center") == "control_center"


def _validate_credentials(request: Request, credentials: ClusterCredentials) -> None:
    if not _is_control_center(request):
        checked = 0
        for server in request.app.state.settings.servers:
            for item in request.app.state.rac.list_clusters(server.endpoint):
                cluster_id = item.get("cluster", "")
                if not cluster_id:
                    continue
                request.app.state.rac.list_infobases(
                    server.endpoint, cluster_id, credentials.username, credentials.password
                )
                checked += 1
        if checked == 0:
            raise ValueError("RAS не вернул доступных кластеров")
        return
    settings = request.app.state.settings
    if not (
        hmac.compare_digest(credentials.username, settings.admin_username)
        and hmac.compare_digest(credentials.password, settings.admin_password)
    ):
        raise ValueError("неверное имя пользователя или пароль")


def _base_key(server_endpoint: str, cluster_id: str, infobase_id: str) -> str:
    raw = "\0".join((server_endpoint, cluster_id, infobase_id)).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _available_bases(snapshots: list[dict[str, object]]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for server in snapshots:
        endpoint = str(server["endpoint"])
        server_name = str(server["server_name"])
        for cluster_snapshot in server["clusters"]:  # type: ignore[index]
            cluster = cluster_snapshot["cluster"]
            cluster_id = str(cluster["id"])
            cluster_name = str(cluster["name"] or cluster_id)
            sessions_by_base: dict[str, list[dict[str, object]]] = {}
            for session in cluster_snapshot["sessions"]:
                infobase_id = str(session["infobase_id"])
                if not infobase_id:
                    continue
                item = dict(session)
                item.pop("raw", None)
                item["app_name"] = application_name(item.get("app_id", ""))
                item["server_endpoint"] = endpoint
                item["cluster_id"] = cluster_id
                sessions_by_base.setdefault(infobase_id, []).append(item)
            for infobase in cluster_snapshot["infobases"]:
                infobase_id = str(infobase["id"])
                sessions = sessions_by_base.get(infobase_id, [])
                result.append(
                    {
                        "key": _base_key(endpoint, cluster_id, infobase_id),
                        "server_endpoint": endpoint,
                        "server_name": server_name,
                        "cluster_id": cluster_id,
                        "cluster_name": cluster_name,
                        "infobase_id": infobase_id,
                        "infobase_name": str(infobase["name"] or infobase_id),
                        "sessions": sessions,
                        "session_count": len(sessions),
                        "online": True,
                    }
                )
    return sorted(result, key=lambda item: str(item["infobase_name"]).casefold())


def _company_views(
    companies: tuple[Company, ...],
    available_bases: list[dict[str, object]],
    cluster_admin: str = "",
) -> list[dict[str, object]]:
    available_by_key = {str(base["key"]): base for base in available_bases}
    views: list[dict[str, object]] = []
    for company in companies:
        assigned_keys: list[str] = []
        assigned_bases: list[dict[str, object]] = []
        all_sessions: list[dict[str, object]] = []
        for stored_base in company.bases:
            key = _base_key(stored_base.server_endpoint, stored_base.cluster_id, stored_base.infobase_id)
            assigned_keys.append(key)
            current = available_by_key.get(key)
            if current is None:
                assigned_bases.append(
                    {
                        "key": key,
                        "server_endpoint": stored_base.server_endpoint,
                        "cluster_id": stored_base.cluster_id,
                        "infobase_id": stored_base.infobase_id,
                        "infobase_name": stored_base.infobase_name,
                        "sessions": [],
                        "session_count": 0,
                        "online": False,
                    }
                )
            else:
                assigned_bases.append(current)
                all_sessions.extend(current["sessions"])  # type: ignore[arg-type]
        user_sessions = [
            session
            for session in all_sessions
            if is_user_session(
                session,
                cluster_admin=cluster_admin,
                excluded_users=company.excluded_users,
            )
        ]
        limit = company.session_limit
        views.append(
            {
                "id": company.id,
                "name": company.name,
                "session_limit": limit,
                "enforcement_enabled": company.enforcement_enabled,
                "excluded_users": company.excluded_users,
                "remaining_sessions": max(limit - len(user_sessions), 0) if limit > 0 else None,
                "over_limit": limit > 0 and len(user_sessions) > limit,
                "assigned_keys": assigned_keys,
                "bases": assigned_bases,
                "sessions": user_sessions,
                "user_session_count": len(user_sessions),
                "ignored_session_count": len(all_sessions) - len(user_sessions),
            }
        )
    return views


def _current_credentials(request: Request) -> ClusterCredentials | None:
    return request.app.state.credentials.get(request.cookies.get(AUTH_COOKIE))


def _redirect(
    *,
    message: str | None = None,
    error: str | None = None,
    path: str = "/",
) -> RedirectResponse:
    query = urlencode({key: value for key, value in {"message": message, "error": error}.items() if value})
    return RedirectResponse(url=f"{path}{'?' + query if query else ''}", status_code=303)


async def _form_fields(request: Request) -> dict[str, list[str]]:
    if "application/x-www-form-urlencoded" not in request.headers.get("content-type", ""):
        return {}
    return parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)


def _login_page(request: Request, error: str | None = None, username: str = "") -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="login_v2.html",
        context={
            "error": error,
            "username": username,
            "deployment_role": getattr(request.app.state, "deployment_role", "control_center"),
        },
        status_code=401 if error else 200,
    )


def _dashboard_data(request: Request, credentials: ClusterCredentials) -> dict[str, object]:
    state = request.app.state.monitor.state()
    available = _available_bases(state["servers"])
    companies = request.app.state.companies.list_companies()
    views = _company_views(companies, available, credentials.username)
    owners = {key: company["name"] for company in views for key in company["assigned_keys"]}
    for base in available:
        base["company_name"] = owners.get(base["key"], "")
    agent_sessions: list[dict[str, object]] = []
    company_by_id = {int(company["id"]): company for company in views}
    for agent in request.app.state.agents.list_agents():
        company = company_by_id.get(int(agent["company_id"])) if agent["company_id"] is not None else None
        if company is None or not agent["online"]:
            continue
        excluded = tuple(company["excluded_users"])
        for session in agent["sessions"]:
            item = {
                "id": f"{agent['id']}:{session['session_id']}",
                "agent_id": agent["id"],
                "session_id": session["session_id"],
                "company_id": company["id"],
                "company_name": company["name"],
                "infobase_id": session["base_id"],
                "infobase_name": session["base_name"],
                "user_name": session["user_name"],
                "host": agent["hostname"],
                "client_ip": agent["ip_address"],
                "app_id": "1CV8C",
                "app_name": session["application"] or "Клиент 1С",
                "started_at": session["started_at"],
                "source": "agent",
            }
            item["counted"] = is_user_session(
                item, cluster_admin=credentials.username, excluded_users=excluded
            )
            agent_sessions.append(item)
            if item["counted"]:
                company["sessions"].append(item)
                company["user_session_count"] = int(company["user_session_count"]) + 1
            else:
                company["ignored_session_count"] = int(company["ignored_session_count"]) + 1
        limit = int(company["session_limit"])
        company["remaining_sessions"] = max(limit - int(company["user_session_count"]), 0) if limit > 0 else None
        company["over_limit"] = limit > 0 and int(company["user_session_count"]) > limit
    for company in views:
        company["control_status"] = state["control_status"].get(company["id"], {})
        limit = int(company["session_limit"])
        count = int(company["user_session_count"])
        enabled = bool(company["enforcement_enabled"]) and limit > 0
        company["usage_percent"] = round(count / limit * 100) if limit > 0 else 0
        if not enabled:
            company["status_key"] = "disabled"
            company["status_label"] = "Выключен"
        elif count > limit:
            company["status_key"] = "danger"
            company["status_label"] = "Превышение"
        elif count == limit:
            company["status_key"] = "warning"
            company["status_label"] = "Лимит"
        else:
            company["status_key"] = "success"
            company["status_label"] = "Норма"

    company_by_base: dict[str, dict[str, object]] = {
        str(key): company
        for company in views
        for key in company["assigned_keys"]
    }
    all_sessions: list[dict[str, object]] = []
    for base in available:
        company = company_by_base.get(str(base["key"]))
        base["company_id"] = company["id"] if company else None
        base["company_name"] = company["name"] if company else ""
        excluded = tuple(company["excluded_users"]) if company else ()
        user_sessions = [
            session
            for session in base["sessions"]
            if is_user_session(session, cluster_admin=credentials.username, excluded_users=excluded)
        ]
        base["user_session_count"] = len(user_sessions)
        base["ignored_session_count"] = len(base["sessions"]) - len(user_sessions)
        for session in base["sessions"]:
            item = dict(session)
            item["company_id"] = company["id"] if company else None
            item["company_name"] = company["name"] if company else ""
            item["counted"] = is_user_session(
                session,
                cluster_admin=credentials.username,
                excluded_users=excluded,
            )
            all_sessions.append(item)
    all_sessions.extend(agent_sessions)

    server_views: list[dict[str, object]] = []
    for server in state["servers"]:
        clusters = server["clusters"]
        server_views.append(
            {
                "name": server["server_name"],
                "endpoint": server["endpoint"],
                "cluster_count": len(clusters),
                "base_count": sum(len(cluster["infobases"]) for cluster in clusters),
                "session_count": sum(len(cluster["sessions"]) for cluster in clusters),
                "online": True,
            }
        )
    server_nodes = request.app.state.nodes.list_nodes()
    client_agents = request.app.state.agents.list_agents()
    company_problems = sum(1 for company in views if company["status_key"] in {"warning", "danger"})
    component_problems = sum(1 for item in (*server_nodes, *client_agents) if not item.get("online"))
    return {
        **state,
        "available_bases": available,
        "companies": views,
        "total_user_sessions": sum(int(company["user_session_count"]) for company in views),
        "total_ignored_sessions": sum(int(company["ignored_session_count"]) for company in views),
        "active_controls": sum(
            1
            for company in views
            if company["enforcement_enabled"] and int(company["session_limit"]) > 0
        ),
        "problem_count": company_problems + component_problems,
        "total_free_sessions": sum(
            int(company["remaining_sessions"])
            for company in views
            if company["remaining_sessions"] is not None
        ),
        "all_sessions": all_sessions,
        "server_views": server_views,
        "server_nodes": server_nodes,
        "client_agents": client_agents,
        "total_clusters": sum(int(server["cluster_count"]) for server in server_views),
    }


@router.get("/health", tags=["service"])
async def health(request: Request) -> dict[str, object]:
    state = request.app.state.monitor.state()
    if not _is_control_center(request):
        config = request.app.state.node_config
        return {
            "status": "ok",
            "mode": "SELECTIVE_CONTROL",
            "center_configured": bool(config.center_enabled and config.center_url),
            "last_updated": state["last_updated"],
        }
    return {
        "status": "ok",
        "mode": "DISTRIBUTED_CONTROL",
        "nodes_configured": len(request.app.state.nodes.list_nodes()),
        "last_updated": state["last_updated"],
    }


@router.get("/api/snapshots", tags=["monitoring"])
async def snapshots(request: Request) -> dict[str, object]:
    if _current_credentials(request) is None:
        raise HTTPException(status_code=401, detail="Требуется вход администратора Control Center")
    return request.app.state.monitor.state()


@router.get("/api/dashboard", tags=["monitoring"])
async def dashboard_api(request: Request) -> dict[str, object]:
    credentials = _current_credentials(request)
    if credentials is None:
        raise HTTPException(status_code=401, detail="Требуется вход администратора Control Center")
    return await run_in_threadpool(_dashboard_data, request, credentials)


@router.post("/api/refresh", tags=["monitoring"])
async def refresh_api(request: Request) -> dict[str, str]:
    if _current_credentials(request) is None:
        raise HTTPException(status_code=401, detail="Требуется вход администратора Control Center")
    request.app.state.monitor.refresh_now(topology=True)
    return {"status": "accepted"}


@router.post("/login", include_in_schema=False)
async def login(request: Request) -> HTMLResponse:
    if "application/x-www-form-urlencoded" not in request.headers.get("content-type", ""):
        return _login_page(request, "Неверный формат запроса")
    fields = await _form_fields(request)
    username = fields.get("username", [""])[0].strip()
    password = fields.get("password", [""])[0]
    if not username:
        return _login_page(request, "Введите имя администратора", username)
    credentials = ClusterCredentials(username=username, password=password)
    try:
        await run_in_threadpool(_validate_credentials, request, credentials)
    except (ValueError, RacError) as exc:
        target = "Control Center" if _is_control_center(request) else "кластера 1С"
        log.warning("Не удалось выполнить вход администратора %s: %s", target, exc)
        return _login_page(request, f"Не удалось войти: {exc}", username)
    token = request.app.state.credentials.create(credentials)
    request.app.state.monitor.set_credentials(credentials)
    if not _is_control_center(request):
        request.app.state.runtime_credentials = credentials
    response = RedirectResponse(url="/", status_code=303)
    response.set_cookie(
        AUTH_COOKIE,
        token,
        max_age=AUTH_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    return response


@router.post("/logout", include_in_schema=False)
async def logout(request: Request) -> RedirectResponse:
    request.app.state.credentials.delete(request.cookies.get(AUTH_COOKIE))
    request.app.state.monitor.clear_credentials()
    if not _is_control_center(request):
        request.app.state.runtime_credentials = None
    response = RedirectResponse(url="/", status_code=303)
    response.delete_cookie(AUTH_COOKIE)
    return response


@router.post("/companies", include_in_schema=False)
async def create_company(request: Request) -> RedirectResponse:
    if _current_credentials(request) is None:
        return _redirect(error="Сначала войдите как администратор кластера")
    fields = await _form_fields(request)
    try:
        await run_in_threadpool(request.app.state.companies.create_company, fields.get("name", [""])[0])
    except CompanyStoreError as exc:
        return _redirect(error=str(exc))
    return _redirect(message="Компания создана")


@router.post("/companies/{company_id}/bases", include_in_schema=False)
async def update_company_bases(request: Request, company_id: int) -> RedirectResponse:
    credentials = _current_credentials(request)
    if credentials is None:
        return _redirect(error="Сначала войдите как администратор кластера")
    fields = await _form_fields(request)
    selected_keys = set(fields.get("base", []))
    data = await run_in_threadpool(_dashboard_data, request, credentials)
    available = data["available_bases"]
    available_by_key = {str(base["key"]): base for base in available}
    if selected_keys.difference(available_by_key):
        return _redirect(error="Список баз изменился. Обновите страницу и повторите")
    stored = request.app.state.companies.list_companies()
    company = next((item for item in stored if item.id == company_id), None)
    if company is None:
        return _redirect(error="Компания не найдена")
    assignments = [
        AssignedInfobase(
            server_endpoint=str(available_by_key[key]["server_endpoint"]),
            cluster_id=str(available_by_key[key]["cluster_id"]),
            infobase_id=str(available_by_key[key]["infobase_id"]),
            infobase_name=str(available_by_key[key]["infobase_name"]),
        )
        for key in selected_keys
    ]
    for old in company.bases:
        key = _base_key(old.server_endpoint, old.cluster_id, old.infobase_id)
        if key not in available_by_key:
            assignments.append(old)
    try:
        await run_in_threadpool(request.app.state.companies.replace_bases, company_id, assignments)
    except CompanyStoreError as exc:
        return _redirect(error=str(exc))
    return _redirect(message=f"Базы компании «{company.name}» сохранены")


@router.post("/companies/{company_id}/control", include_in_schema=False)
async def update_control(request: Request, company_id: int) -> RedirectResponse:
    if _current_credentials(request) is None:
        return _redirect(error="Сначала войдите как администратор кластера")
    fields = await _form_fields(request)
    try:
        limit = int(fields.get("session_limit", [""])[0].strip())
    except ValueError:
        return _redirect(error="Введите целое число сеансов")
    enabled = fields.get("enforcement_enabled", [""])[0] == "on"
    excluded = fields.get("excluded_users", [""])[0]
    try:
        await run_in_threadpool(
            request.app.state.companies.update_control_settings,
            company_id,
            limit,
            enabled,
            excluded,
        )
    except CompanyStoreError as exc:
        return _redirect(error=str(exc))
    request.app.state.monitor.refresh_now()
    state = "включён" if enabled and limit > 0 else "выключен"
    return _redirect(message=f"Настройки сохранены. Контроль {state}")


@router.post("/companies/{company_id}/session-limit", include_in_schema=False)
async def update_legacy_limit(request: Request, company_id: int) -> RedirectResponse:
    if _current_credentials(request) is None:
        return _redirect(error="Сначала войдите как администратор кластера")
    fields = await _form_fields(request)
    fields.setdefault("excluded_users", [""])
    try:
        limit = int(fields.get("session_limit", [""])[0].strip())
        await run_in_threadpool(request.app.state.companies.update_session_limit, company_id, limit)
    except (ValueError, CompanyStoreError) as exc:
        return _redirect(error=str(exc) or "Введите целое число сеансов")
    return _redirect(message="Лимит сеансов сохранён")


@router.post("/companies/{company_id}/delete", include_in_schema=False)
async def delete_company(request: Request, company_id: int) -> RedirectResponse:
    if _current_credentials(request) is None:
        return _redirect(error="Сначала войдите как администратор кластера")
    try:
        await run_in_threadpool(request.app.state.companies.delete_company, company_id)
    except CompanyStoreError as exc:
        return _redirect(error=str(exc))
    return _redirect(message="Компания удалена")


async def _render_admin_page(
    request: Request,
    template_name: str,
    *,
    active_page: str,
    page_title: str,
    page_description: str,
    extra: dict[str, object] | None = None,
) -> HTMLResponse:
    credentials = _current_credentials(request)
    if credentials is None:
        response = _login_page(request)
        if request.cookies.get(AUTH_COOKIE):
            response.delete_cookie(AUTH_COOKIE)
        return response
    data = await run_in_threadpool(_dashboard_data, request, credentials)
    if not _is_control_center(request):
        data["central_status"] = request.app.state.node_link.status()
    return templates.TemplateResponse(
        request=request,
        name=template_name,
        context={
            **data,
            "cluster_user": credentials.username,
            "active_page": active_page,
            "page_title": page_title,
            "page_description": page_description,
            "deployment_role": getattr(request.app.state, "deployment_role", "control_center"),
            "message": request.query_params.get("message"),
            "page_error": request.query_params.get("error"),
            **(extra or {}),
        },
    )


def _read_log_entries(path: Path, limit: int = 250) -> list[dict[str, str]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return []
    entries: list[dict[str, str]] = []
    for line in reversed(lines):
        parts = line.split(" ", 3)
        if len(parts) == 4:
            date, clock, level, message = parts
        else:
            date, clock, level, message = "", "", "INFO", line
        source, separator, event = message.partition(": ")
        source = source if separator else "application"
        event = event if separator else message
        legacy_termination = re.fullmatch(
            r"Terminated excess user session (\S+) for company (.+)", event
        )
        if legacy_termination:
            event = (
                f"Завершён лишний пользовательский сеанс {legacy_termination.group(1)} "
                f"для компании «{legacy_termination.group(2)}»"
            )
        legacy_prefixes = {
            "Cluster administrator authentication failed: ": "Не удалось выполнить вход администратора кластера: ",
            "Cannot refresh sessions for cluster ": "Не удалось обновить сеансы кластера ",
            "Cannot refresh RAS topology ": "Не удалось обновить структуру RAS ",
            "Cannot terminate session ": "Не удалось завершить сеанс ",
            "Unexpected background monitor failure": "Непредвиденная ошибка фонового мониторинга",
            "rac.exe failed (code ": "Ошибка rac.exe (код ",
            "Skipping unavailable cluster ": "Пропущен недоступный кластер ",
        }
        for old_prefix, new_prefix in legacy_prefixes.items():
            if event.startswith(old_prefix):
                event = new_prefix + event[len(old_prefix):]
                break
        source = {
            "web.monitor": "Контроль сеансов",
            "web.routes_v2": "Веб-интерфейс",
            "onec.rac": "RAC",
            "onec.discovery": "Опрос 1С",
            "application": "Приложение",
        }.get(source, source)
        entries.append(
            {
                "date": date,
                "time": clock,
                "level": level.upper(),
                "source": source,
                "event": event,
            }
        )
    return entries


@router.get("/companies", response_class=HTMLResponse, include_in_schema=False)
async def companies_page(request: Request) -> HTMLResponse:
    return await _render_admin_page(
        request,
        "companies.html",
        active_page="companies",
        page_title="Компании",
        page_description="Группировка информационных баз и общие лимиты пользовательских сеансов.",
    )


@router.get("/companies/{company_id}", response_class=HTMLResponse, include_in_schema=False)
async def company_page(request: Request, company_id: int) -> HTMLResponse:
    credentials = _current_credentials(request)
    if credentials is None:
        return _login_page(request)
    data = await run_in_threadpool(_dashboard_data, request, credentials)
    company = next((item for item in data["companies"] if item["id"] == company_id), None)
    if company is None:
        return _redirect(error="Компания не найдена")
    return templates.TemplateResponse(
        request=request,
        name="company_detail.html",
        context={
            **data,
            "company": company,
            "cluster_user": credentials.username,
            "active_page": "companies",
            "page_title": str(company["name"]),
            "page_description": "Общий лимит, базы и активные пользовательские сеансы компании.",
            "message": request.query_params.get("message"),
            "page_error": request.query_params.get("error"),
        },
    )


@router.get("/infobases", response_class=HTMLResponse, include_in_schema=False)
async def infobases_page(request: Request) -> HTMLResponse:
    return await _render_admin_page(
        request,
        "infobases.html",
        active_page="infobases",
        page_title="Информационные базы",
        page_description="Все базы, обнаруженные на подключённых серверах RAS.",
    )


@router.get("/sessions", response_class=HTMLResponse, include_in_schema=False)
async def sessions_page(request: Request) -> HTMLResponse:
    return await _render_admin_page(
        request,
        "sessions.html",
        active_page="sessions",
        page_title="Активные сеансы",
        page_description="Пользовательские и технические подключения к базам 1С.",
    )


@router.post("/sessions/{session_id}/terminate", include_in_schema=False)
async def terminate_local_session(request: Request, session_id: str) -> RedirectResponse:
    credentials = _current_credentials(request)
    if credentials is None:
        return _redirect(error="Требуется вход администратора кластера", path="/sessions")
    if _is_control_center(request):
        return _redirect(error="Выберите Server Node и отправьте команду ему", path="/sessions")
    data = await run_in_threadpool(_dashboard_data, request, credentials)
    session = next((item for item in data["all_sessions"] if str(item.get("id")) == session_id), None)
    if session is None:
        return _redirect(error="Сеанс уже завершён или не найден", path="/sessions")
    endpoint = str(session.get("server_endpoint", ""))
    cluster_id = str(session.get("cluster_id", ""))
    try:
        await run_in_threadpool(
            request.app.state.rac.terminate_session,
            endpoint,
            cluster_id,
            session_id,
            credentials.username,
            credentials.password,
            "Сеанс завершён администратором локального Server Node",
        )
    except RacError as exc:
        return _redirect(error=f"Не удалось завершить сеанс: {exc}", path="/sessions")
    log.warning("Локально завершён сеанс %s пользователем %s", session_id, credentials.username)
    request.app.state.monitor.refresh_now()
    return _redirect(message="Сеанс завершён", path="/sessions")


@router.get("/servers", response_class=HTMLResponse, include_in_schema=False)
async def servers_page(request: Request) -> HTMLResponse:
    return await _render_admin_page(
        request,
        "servers.html",
        active_page="servers",
        page_title="Серверы 1С",
        page_description="Состояние серверов администрирования, кластеров и информационных баз.",
    )


@router.get("/agents", response_class=HTMLResponse, include_in_schema=False)
async def agents_page(request: Request) -> HTMLResponse:
    agents = await run_in_threadpool(request.app.state.agents.list_agents)
    company_names = {company.id: company.name for company in request.app.state.companies.list_companies()}
    for agent in agents:
        agent["company_name"] = company_names.get(agent["company_id"], "Не назначена")
    return await _render_admin_page(
        request,
        "agents.html",
        active_page="agents",
        page_title="Клиентские агенты",
        page_description="Компьютеры с файловыми информационными базами 1С.",
        extra={"agents": agents},
    )


@router.get("/agents/{agent_id}", response_class=HTMLResponse, include_in_schema=False)
async def agent_page(request: Request, agent_id: str) -> HTMLResponse:
    credentials = _current_credentials(request)
    if credentials is None:
        return _login_page(request)
    agent = await run_in_threadpool(request.app.state.agents.get_agent, agent_id)
    if agent is None:
        return _redirect(error="Агент не найден", path="/agents")
    companies = request.app.state.companies.list_companies()
    company_names = {company.id: company.name for company in companies}
    agent["company_name"] = company_names.get(agent["company_id"], "Не назначена")
    data = await run_in_threadpool(_dashboard_data, request, credentials)
    return templates.TemplateResponse(
        request=request,
        name="agent_detail.html",
        context={
            **data,
            "agent": agent,
            "companies_list": companies,
            "cluster_user": credentials.username,
            "active_page": "agents",
            "page_title": str(agent["name"]),
            "page_description": "Состояние, файловые базы, сеансы и команды клиентского агента.",
            "message": request.query_params.get("message"),
            "page_error": request.query_params.get("error"),
        },
    )


@router.get("/nodes", response_class=HTMLResponse, include_in_schema=False)
async def nodes_page(request: Request) -> HTMLResponse:
    return await _render_admin_page(
        request,
        "nodes.html",
        active_page="nodes",
        page_title="Серверные узлы",
        page_description="Server Node, подключённые к центральному приложению.",
        extra={"nodes": await run_in_threadpool(request.app.state.nodes.list_nodes)},
    )


@router.get("/nodes/{node_id}", response_class=HTMLResponse, include_in_schema=False)
async def node_page(request: Request, node_id: str) -> HTMLResponse:
    credentials = _current_credentials(request)
    if credentials is None:
        return _login_page(request)
    node = await run_in_threadpool(request.app.state.nodes.get_node, node_id)
    if node is None:
        return _redirect(error="Серверный узел не найден", path="/nodes")
    clusters: list[dict[str, object]] = []
    sessions: list[dict[str, object]] = []
    for server in node["snapshot"].get("servers", []):
        for cluster in server.get("clusters", []):
            cluster_item = dict(cluster)
            cluster_item["endpoint"] = server.get("endpoint", "")
            clusters.append(cluster_item)
            for session in cluster.get("sessions", []):
                item = dict(session)
                item["endpoint"] = server.get("endpoint", "")
                item["cluster_id"] = cluster.get("cluster", {}).get("id", "")
                item["app_name"] = application_name(item.get("app_id", ""))
                sessions.append(item)
    return await _render_admin_page(
        request,
        "node_detail.html",
        active_page="nodes",
        page_title=str(node["name"]),
        page_description="Кластеры, базы и сеансы локального Server Node.",
        extra={"node": node, "node_clusters": clusters, "node_sessions": sessions},
    )


@router.post("/nodes/{node_id}/commands", include_in_schema=False)
async def send_node_command(request: Request, node_id: str) -> RedirectResponse:
    if _current_credentials(request) is None:
        return _redirect(error="Сначала войдите как администратор", path="/nodes")
    fields = await _form_fields(request)
    command_type = fields.get("command_type", [""])[0]
    payload = {
        key: values[0]
        for key, values in fields.items()
        if key != "command_type" and values
    }
    try:
        command_id = await run_in_threadpool(
            request.app.state.nodes.queue_command, node_id, command_type, payload
        )
    except NodeStoreError as exc:
        return _redirect(error=str(exc), path=f"/nodes/{node_id}")
    log.warning("Серверному узлу %s поставлена команда %s №%s", node_id, command_type, command_id)
    return _redirect(message="Команда поставлена в очередь", path=f"/nodes/{node_id}")


@router.post("/agents/{agent_id}/settings", include_in_schema=False)
async def update_agent_settings(request: Request, agent_id: str) -> RedirectResponse:
    if _current_credentials(request) is None:
        return _redirect(error="Сначала войдите как администратор кластера", path="/agents")
    fields = await _form_fields(request)
    company_text = fields.get("company_id", [""])[0].strip()
    try:
        company_id = int(company_text) if company_text else None
        limit = int(fields.get("local_limit", ["0"])[0])
        await run_in_threadpool(
            request.app.state.agents.update_settings,
            agent_id,
            company_id,
            fields.get("control_enabled", [""])[0] == "on",
            limit,
            fields.get("excluded_users", [""])[0],
        )
    except (ValueError, AgentStoreError) as exc:
        return _redirect(error=str(exc) or "Некорректные настройки", path=f"/agents/{agent_id}")
    log.warning("Изменены настройки агента %s", agent_id)
    return _redirect(message="Настройки отправлены агенту", path=f"/agents/{agent_id}")


@router.post("/agents/{agent_id}/commands", include_in_schema=False)
async def send_agent_command(request: Request, agent_id: str) -> RedirectResponse:
    if _current_credentials(request) is None:
        return _redirect(error="Сначала войдите как администратор кластера", path="/agents")
    fields = await _form_fields(request)
    command_type = fields.get("command_type", [""])[0]
    payload: dict[str, str] = {}
    if fields.get("session_id", [""])[0].strip():
        payload["session_id"] = fields["session_id"][0].strip()
    try:
        command_id = await run_in_threadpool(
            request.app.state.agents.queue_command, agent_id, command_type, payload
        )
    except AgentStoreError as exc:
        return _redirect(error=str(exc), path=f"/agents/{agent_id}")
    log.warning("Агенту %s поставлена команда %s №%s", agent_id, command_type, command_id)
    return _redirect(message="Команда поставлена в очередь", path=f"/agents/{agent_id}")


@router.get("/logs", response_class=HTMLResponse, include_in_schema=False)
async def logs_page(request: Request) -> HTMLResponse:
    entries = await run_in_threadpool(_read_log_entries, request.app.state.settings.log_file)
    return await _render_admin_page(
        request,
        "logs.html",
        active_page="logs",
        page_title="Журнал",
        page_description="Последние события мониторинга и управления сеансами.",
        extra={"log_entries": entries},
    )


def _positive_number(fields: dict[str, list[str]], name: str, label: str) -> float:
    raw = fields.get(name, [""])[0].strip().replace(",", ".")
    try:
        value = float(raw)
    except ValueError as exc:
        raise CenterConfigurationError(f"{label}: введите положительное число") from exc
    if value <= 0:
        raise CenterConfigurationError(f"{label}: значение должно быть больше нуля")
    return value


def _settings_from_form(request: Request, fields: dict[str, list[str]]) -> CenterSettings:
    log_value = fields.get("log_file", [""])[0].strip()
    if not log_value:
        raise CenterConfigurationError("Укажите путь к файлу журнала")
    current = request.app.state.settings
    username = fields.get("admin_username", [""])[0].strip()
    password = fields.get("admin_password", [""])[0]
    agent_token = fields.get("agent_registration_token", [""])[0].strip()
    node_token = fields.get("node_registration_token", [""])[0].strip()
    if not username:
        raise CenterConfigurationError("Укажите имя администратора")
    if not agent_token or not node_token:
        raise CenterConfigurationError("Укажите оба кода регистрации")
    return CenterSettings(
        log_file=Path(log_value).expanduser(),
        admin_username=username,
        admin_password=password or current.admin_password,
        agent_registration_token=fields.get("agent_registration_token", [""])[0].strip(),
        node_registration_token=node_token,
        component_offline_seconds=int(_positive_number(
            fields, "component_offline_seconds", "Тайм-аут компонентов"
        )),
    )


def _replace_log_handler(log_file: Path) -> None:
    target = log_file.resolve()
    root = logging.getLogger()
    current_handlers = [handler for handler in root.handlers if isinstance(handler, logging.FileHandler)]
    if any(Path(handler.baseFilename).resolve() == target for handler in current_handlers):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    new_handler = RotatingFileHandler(
        target, maxBytes=10 * 1024 * 1024, backupCount=10, encoding="utf-8"
    )
    new_handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%d.%m.%Y %H:%M:%S",
    ))
    root.addHandler(new_handler)
    for handler in current_handlers:
        root.removeHandler(handler)
        handler.close()


@router.post("/settings", include_in_schema=False)
async def update_settings(request: Request) -> RedirectResponse:
    if _current_credentials(request) is None:
        return _redirect(error="Сначала войдите как администратор кластера", path="/settings")
    fields = await _form_fields(request)
    if not _is_control_center(request):
        current = NodeConfig.load(request.app.state.config_path)
        try:
            ras_host = fields.get("ras_host", [""])[0].strip()
            ras_port = int(fields.get("ras_port", ["1545"])[0])
            if not ras_host or not 1 <= ras_port <= 65535:
                raise ValueError("Проверьте адрес и порт RAS")
            current.rac_path = str(_find_rac(fields.get("rac_path", [""])[0].strip()))
            current.ras_host = ras_host
            current.ras_port = ras_port
            current.save(request.app.state.config_path)
            request.app.state.node_config = current
            settings = Settings(
                rac_path=Path(current.rac_path),
                command_timeout_seconds=30.0,
                log_file=request.app.state.settings.log_file,
                servers=(RasServer(current.ras_name or current.ras_host, current.ras_host, current.ras_port),),
                poll_interval_seconds=2.0,
                topology_refresh_seconds=60.0,
            )
            rac = request.app.state.rac.__class__(settings.rac_path, settings.command_timeout_seconds)
            request.app.state.settings = settings
            request.app.state.rac = rac
            request.app.state.monitor.reconfigure(
                rac,
                settings.servers,
                poll_seconds=settings.poll_interval_seconds,
                topology_seconds=settings.topology_refresh_seconds,
            )
            request.app.state.node_link.wake()
        except (ValueError, OSError) as exc:
            return _redirect(error=str(exc), path="/settings")
        log.info("Настройки локального сервера и подключения к Control Center сохранены")
        return _redirect(message="Настройки сохранены и применены", path="/settings")
    try:
        settings = _settings_from_form(request, fields)
        config_path = request.app.state.config_path
        await run_in_threadpool(save_center_settings, config_path, settings)
        await run_in_threadpool(_replace_log_handler, settings.log_file)
    except (CenterConfigurationError, OSError) as exc:
        return _redirect(error=str(exc), path="/settings")

    request.app.state.settings = settings
    request.app.state.agents.offline_seconds = settings.component_offline_seconds
    request.app.state.nodes.offline_seconds = settings.component_offline_seconds
    log.info("Настройки сохранены через веб-интерфейс")
    return _redirect(message="Настройки сохранены и применены", path="/settings")


@router.get("/settings", response_class=HTMLResponse, include_in_schema=False)
async def settings_page(request: Request) -> HTMLResponse:
    settings = request.app.state.settings
    if not _is_control_center(request):
        node = NodeConfig.load(request.app.state.config_path)
        return await _render_admin_page(
            request,
            "server_settings.html",
            active_page="settings",
            page_title="Настройки серверного приложения",
            page_description="Локальное подключение к RAS и связь с Control Center.",
            extra={
                "config_path": str(request.app.state.config_path),
                "rac_path": node.rac_path,
                "ras_host": node.ras_host,
                "ras_port": node.ras_port,
            },
        )
    return await _render_admin_page(
        request,
        "settings.html",
        active_page="settings",
        page_title="Настройки",
        page_description="Текущая конфигурация подключения и параметры обновления.",
        extra={
            "log_file": str(settings.log_file),
            "admin_username": settings.admin_username,
            "agent_registration_token": settings.agent_registration_token,
            "node_registration_token": settings.node_registration_token,
            "component_offline_seconds": settings.component_offline_seconds,
            "config_path": str(request.app.state.config_path),
        },
    )


def _probe_control_center(url: str, verify_tls: bool) -> str:
    context = None if verify_tls else ssl._create_unverified_context()
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=5, context=context) as response:
            payload = response.read().decode("utf-8", errors="replace")
        if response.status != 200 or "DISTRIBUTED_CONTROL" not in payload:
            raise ValueError("адрес не является Control Center")
        return "Control Center доступен"
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise ValueError(f"Control Center недоступен: {exc}") from exc


@router.get("/central-monitoring", response_class=HTMLResponse, include_in_schema=False)
async def central_monitoring_page(request: Request) -> HTMLResponse:
    if _is_control_center(request):
        return _redirect(path="/settings")
    config = NodeConfig.load(request.app.state.config_path)
    status = request.app.state.node_link.status()
    return await _render_admin_page(
        request,
        "central_monitoring.html",
        active_page="central-monitoring",
        page_title="Центральный мониторинг",
        page_description="Дополнительное подключение локального Server Node к Control Center.",
        extra={
            "node_config": config,
            "node_link_status": status,
        },
    )


@router.post("/central-monitoring/connect", include_in_schema=False)
async def central_monitoring_connect(request: Request) -> RedirectResponse:
    if _is_control_center(request) or _current_credentials(request) is None:
        return _redirect(error="Требуется локальный вход администратора", path="/central-monitoring")
    fields = await _form_fields(request)
    config = NodeConfig.load(request.app.state.config_path)
    try:
        center_url = fields.get("center_url", [""])[0].strip().rstrip("/")
        registration = fields.get("registration_token", [""])[0].strip()
        heartbeat = int(fields.get("heartbeat_interval", ["10"])[0])
        if not center_url:
            raise ValueError("Укажите адрес Control Center")
        if heartbeat < 5:
            raise ValueError("Интервал синхронизации должен быть не меньше 5 секунд")
        if registration:
            config.registration_token = registration
            config.node_token = ""
        if not config.node_token and not config.registration_token:
            raise ValueError("Укажите код регистрации из Control Center")
        config.center_url = center_url
        config.center_enabled = True
        config.name = fields.get("node_name", [""])[0].strip()
        config.heartbeat_interval = heartbeat
        config.verify_tls = fields.get("verify_tls", [""])[0] == "on"
        await run_in_threadpool(config.save, request.app.state.config_path)
        await run_in_threadpool(request.app.state.node_link.restart)
    except (ValueError, OSError) as exc:
        return _redirect(error=str(exc), path="/central-monitoring")
    return _redirect(message="Подключение запущено. Регистрация выполняется в фоне.", path="/central-monitoring")


@router.post("/central-monitoring/disconnect", include_in_schema=False)
async def central_monitoring_disconnect(request: Request) -> RedirectResponse:
    if _is_control_center(request) or _current_credentials(request) is None:
        return _redirect(error="Требуется локальный вход администратора", path="/central-monitoring")
    config = NodeConfig.load(request.app.state.config_path)
    config.center_enabled = False
    await run_in_threadpool(config.save, request.app.state.config_path)
    await run_in_threadpool(request.app.state.node_link.stop)
    return _redirect(message="Центральный мониторинг отключён. Локальный контроль продолжает работать.", path="/central-monitoring")


@router.post("/central-monitoring/test", include_in_schema=False)
async def central_monitoring_test(request: Request) -> RedirectResponse:
    if _is_control_center(request) or _current_credentials(request) is None:
        return _redirect(error="Требуется локальный вход администратора", path="/central-monitoring")
    fields = await _form_fields(request)
    config = NodeConfig.load(request.app.state.config_path)
    url = fields.get("center_url", [config.center_url])[0].strip()
    verify_tls = fields.get("verify_tls", [""])[0] == "on"
    try:
        message = await run_in_threadpool(_probe_control_center, url, verify_tls)
    except ValueError as exc:
        return _redirect(error=str(exc), path="/central-monitoring")
    return _redirect(message=message, path="/central-monitoring")


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard(request: Request) -> HTMLResponse:
    title = "Контроль сеансов 1С"
    description = "Мониторинг и ограничение пользовательских подключений к информационным базам 1С."
    if not _is_control_center(request):
        import socket

        node = NodeConfig.load(request.app.state.config_path)
        title = f"Контроль сеансов 1С — {node.name or socket.gethostname()}"
        description = "Локальный мониторинг RAS/RAC и управление сеансами этого сервера 1С."
    return await _render_admin_page(
        request,
        "overview.html",
        active_page="overview",
        page_title=title,
        page_description=description,
    )
