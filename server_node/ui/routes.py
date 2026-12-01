from __future__ import annotations

import asyncio
import ipaddress
from datetime import datetime
import logging
import os
import platform
import ssl
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from server_node import VERSION
from server_node.local_config import ConfigurationError, RasServer, Settings, _find_rac
from server_node.monitor import is_user_session
from server_node.onec.rac import (
    RacAuthError,
    RacClient,
    RacConnectionError,
    RacError,
    classify_rac_message,
    probe_ras_endpoint,
)
from server_node.communication import NodeApiClient, NodeApiError, validate_center_url
from server_node.paths import data_dir
from server_node.storage import NodeConfig, load_json, save_json
from shared import PROTOCOL_VERSION
from shared.auth import ClusterCredentials
from shared.ui.routes import (
    current_credentials,
    dashboard_data,
    form_fields,
    redirect,
    render_page,
)


log = logging.getLogger(__name__)
ABOUT_RAC_VERSION_TIMEOUT_SECONDS = 2.0
ABOUT_RAC_VERSION_MAX_WAIT_SECONDS = 2.25
router = APIRouter()
templates = Jinja2Templates(directory=[
    Path(__file__).parent / "templates",
    Path(__file__).resolve().parents[2] / "shared" / "ui" / "templates",
])


def _ras_connection_error(error: RacError | str) -> bool:
    if isinstance(error, RacConnectionError):
        return True
    if isinstance(error, RacAuthError):
        return False
    return issubclass(classify_rac_message(str(error)), RacConnectionError)


def _mark_ras_unavailable(application, endpoint: str, error: RacError) -> RacError:
    application.state.ras_unavailable = True
    detail = str(error)
    return RacConnectionError(
        f"RAS {endpoint} недоступен: {detail}. Проверьте, что служба RAS (ras.exe) запущена и адрес с портом "
        "указаны верно; служба агента 1С (ragent) и порт кластера 1541 не заменяют RAS. "
        "Учётные данные не проверялись; откройте настройки подключения."
    )


def _trusted_rac_location(path: Path) -> bool:
    """Accept only rac executables from a standard 1C platform installation.

    Used for unauthenticated recovery from the loopback address: any local
    user (for example on a terminal server) can reach it, and the service runs
    rac with its own privileges, so an arbitrary executable must be refused.
    """
    try:
        resolved = path.resolve()
    except OSError:
        return False
    if resolved.name.casefold() not in {"rac.exe", "rac"} or not resolved.is_file():
        return False
    roots = [
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "1cv8",
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "1cv8",
        Path("/opt/1cv8"),
    ]
    for root in roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except (OSError, ValueError):
            continue
    return False


def _recovery_rac_path(request: Request, raw: str) -> Path:
    """Resolve rac for settings actions; restrict it when nobody is signed in."""
    rac_path = _find_rac(raw)
    if current_credentials(request) is None and not _trusted_rac_location(rac_path):
        raise ValueError(
            "Без входа администратора можно использовать только rac.exe из каталога установки 1С "
            "(Program Files\\1cv8\\<версия>\\bin). Оставьте поле пустым для автопоиска"
        )
    return rac_path


def _local_recovery_mode(request: Request) -> bool:
    """Allow anonymous connection recovery only from the local machine."""
    client = getattr(request, "client", None)
    host = str(getattr(client, "host", "")).strip().casefold()
    try:
        is_loopback = ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        is_loopback = host == "localhost"
    if not is_loopback:
        return False
    settings = getattr(request.app.state, "settings", None)
    return bool(getattr(settings, "rac_error", "") or getattr(request.app.state, "ras_unavailable", False))


def validate_credentials(application, credentials: ClusterCredentials) -> None:
    checks: list[tuple[str, str]] = []
    for server in application.state.settings.servers:
        try:
            clusters = application.state.rac.list_clusters(server.endpoint)
        except RacError as exc:
            if _ras_connection_error(exc):
                raise _mark_ras_unavailable(application, server.endpoint, exc) from None
            # Ambiguous RAC text: check the TCP port so an unreachable RAS is
            # not reported to the operator as a wrong login or password.
            unreachable = probe_ras_endpoint(server.endpoint)
            if unreachable:
                raise _mark_ras_unavailable(
                    application, server.endpoint,
                    RacConnectionError(f"порт не принимает подключения ({unreachable}); {exc}"),
                ) from None
            raise
        checks.extend(
            (server.endpoint, cluster_id)
            for item in clusters
            if isinstance(item, dict)
            if (cluster_id := str(item.get("cluster", "")).strip())
        )
    # A successful topology request proves RAS is reachable. Clear a stale
    # recovery flag before checking the supplied cluster credentials.
    application.state.ras_unavailable = False
    if not checks:
        raise ValueError("RAS не вернул доступных кластеров")

    # Keep validation on every discovered cluster (cluster administrators can
    # differ by cluster), but bound concurrent RAC processes so sign-in time
    # grows by batches rather than the sum of every serial infobase query.
    worker_count = min(4, len(checks))
    with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="rac-login") as executor:
        futures = [
            executor.submit(
                application.state.rac.list_infobases,
                endpoint,
                cluster_id,
                credentials.username,
                credentials.password,
            )
            for endpoint, cluster_id in checks
        ]
        for future in futures:
            try:
                future.result()
            except RacError as exc:
                # RAC timeout/error strings can include their full command line.
                # Never allow the supplied cluster password into login HTML/logs.
                message = str(exc)
                if credentials.password:
                    message = message.replace(credentials.password, "***")
                if _ras_connection_error(exc) or _ras_connection_error(message):
                    raise _mark_ras_unavailable(
                        application, endpoint, RacConnectionError(message)
                    ) from None
                if isinstance(exc, RacAuthError):
                    raise RacAuthError(
                        f"RAS доступен, но учётные данные администратора кластера отклонены: {message}"
                    ) from None
                raise RacError(message) from None


@router.get("/health", tags=["service"])
async def health(request: Request) -> dict[str, object]:
    state = request.app.state.monitor.state()
    link = request.app.state.node_link.status()
    return {
        "status": "ok",
        "mode": "SELECTIVE_CONTROL",
        "center_configured": bool(link["enabled"]),
        "center_online": bool(link["online"]),
        "last_updated": state["last_updated"],
    }


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def overview(request: Request) -> HTMLResponse:
    if current_credentials(request) is None and _local_recovery_mode(request):
        # An installation without RAC cannot accept a valid cluster login yet.
        # Land directly on the normal settings page so the operator can recover
        # the executable path instead of getting trapped on the login form.
        return await settings_page(request)
    return await render_page(
        request,
        "overview.html",
        active_page="overview",
        page_title="Обзор локального сервера",
        page_description="Состояние RAS, информационных баз и локального контроля сеансов.",
    )


def _session_id(record: dict[str, object]) -> str:
    return str(record.get("session", record.get("session-id", "")))


def _record_value(record: dict[str, object], *names: str) -> str:
    for name in names:
        value = record.get(name)
        if value is not None:
            return str(value)
    return ""


def validate_live_session_target(
    rac,
    *,
    allowed_endpoint: str,
    endpoint: str,
    cluster_id: str,
    session_id: str,
    username: str,
    password: str,
    expected: dict[str, str] | None = None,
) -> dict[str, object]:
    """Confirm the target still belongs to this local RAS and matches the UI row."""
    if not endpoint or endpoint != allowed_endpoint or not cluster_id or not session_id:
        raise ValueError("Цель сеанса не принадлежит этому Server Node")
    sessions = rac.list_sessions(endpoint, cluster_id, username, password)
    matches = [item for item in sessions if _session_id(item) == session_id]
    if len(matches) != 1:
        raise ValueError("Сеанс уже завершён, изменился или не найден. Обновите список")
    current = matches[0]
    fields = {
        "infobase_id": ("infobase", "infobase-id"),
        "user_name": ("user-name", "user"),
        "host": ("host", "computer"),
        "app_id": ("app-id", "application"),
    }
    for expected_name, candidates in fields.items():
        expected_value = str((expected or {}).get(expected_name, ""))
        current_value = _record_value(current, *candidates)
        if expected_value and current_value.casefold() != expected_value.casefold():
            raise ValueError("Сеанс изменился после загрузки страницы. Обновите список и повторите")
    return current


def _configured_server(request: Request, endpoint: str) -> RasServer | None:
    return next((server for server in request.app.state.settings.servers if server.endpoint == endpoint), None)


def _server_rows(request: Request) -> list[dict[str, object]]:
    state = request.app.state.monitor.state()
    snapshots = {str(server.get("endpoint", "")): server for server in state.get("servers", [])}
    errors = {
        str(item.get("endpoint", "")): str(item.get("error", "Ошибка RAS"))
        for item in state.get("errors", []) if isinstance(item, dict)
    }
    rows: list[dict[str, object]] = []
    for index, configured in enumerate(request.app.state.settings.servers):
        snapshot = snapshots.get(configured.endpoint)
        clusters = snapshot.get("clusters", []) if isinstance(snapshot, dict) else []
        rows.append({
            "index": index,
            "name": configured.name,
            "endpoint": configured.endpoint,
            "host": configured.host,
            "port": configured.port,
            "computer_name": platform.node(),
            "os_version": platform.platform(),
            "online": bool(snapshot is not None and configured.endpoint not in errors and "" not in errors),
            "error": errors.get(configured.endpoint, errors.get("", "")),
            "cluster_count": len(clusters),
            "base_count": sum(len(item.get("infobases", [])) for item in clusters),
            "session_count": sum(len(item.get("sessions", [])) for item in clusters),
            "clusters": clusters,
            "snapshot": snapshot,
            "last_updated": state.get("last_updated"),
        })
    return rows


@router.get("/sessions", response_class=HTMLResponse, include_in_schema=False)
async def sessions_page(request: Request) -> HTMLResponse:
    return await render_page(
        request,
        "sessions.html",
        active_page="sessions",
        page_title="Сеансы",
        page_description="Пользовательские и технические сеансы этого Server Node.",
        extra={"server_name": request.app.state.settings.servers[0].name if request.app.state.settings.servers else "Локальный RAS"},
    )


async def _terminate_selected_session(
    request: Request,
    credentials: ClusterCredentials,
    *,
    endpoint: str,
    cluster_id: str,
    session_id: str,
    expected: dict[str, str],
    reason: str,
) -> RedirectResponse:
    configured = _configured_server(request, endpoint)
    if configured is None:
        return redirect(error="Сервер сеанса не принадлежит этому Server Node", path="/sessions")
    try:
        await run_in_threadpool(
            validate_live_session_target,
            request.app.state.rac,
            allowed_endpoint=configured.endpoint,
            endpoint=endpoint,
            cluster_id=cluster_id,
            session_id=session_id,
            username=credentials.username,
            password=credentials.password,
            expected=expected,
        )
        await run_in_threadpool(
            request.app.state.rac.terminate_session,
            endpoint,
            cluster_id,
            session_id,
            credentials.username,
            credentials.password,
            reason,
        )
    except (RacError, ValueError) as exc:
        return redirect(error=f"Не удалось завершить сеанс: {exc}", path="/sessions")
    log.warning(
        "Локально завершён сеанс %s в кластере %s пользователем %s. Причина: %s",
        session_id,
        cluster_id,
        credentials.username,
        reason,
    )
    request.app.state.monitor.refresh_now()
    return redirect(message="Сеанс завершён", path="/sessions")


@router.post("/sessions/terminate", include_in_schema=False)
async def terminate_selected_session(request: Request) -> RedirectResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return redirect(error="Требуется вход администратора кластера", path="/sessions")
    fields = await form_fields(request)
    endpoint = fields.get("endpoint", [""])[0].strip()
    cluster_id = fields.get("cluster_id", [""])[0].strip()
    session_id = fields.get("session_id", [""])[0].strip()
    reason = " ".join(fields.get("reason", [""])[0].split())
    if not reason or len(reason) > 512:
        return redirect(error="Укажите причину (не более 512 символов)", path="/sessions")
    data = await run_in_threadpool(dashboard_data, request, credentials)
    session = next((
        item for item in data["all_sessions"]
        if str(item.get("id", "")) == session_id
        and str(item.get("cluster_id", "")) == cluster_id
        and str(item.get("server_endpoint", "")) == endpoint
        and item.get("source") != "agent"
    ), None)
    if session is None:
        return redirect(error="Сеанс не найден в локальном снимке. Обновите список", path="/sessions")
    if not session.get("counted") or not is_user_session(session, cluster_admin=credentials.username):
        return redirect(error="Завершать можно только пользовательские сеансы", path="/sessions")
    return await _terminate_selected_session(
        request,
        credentials,
        endpoint=endpoint,
        cluster_id=cluster_id,
        session_id=session_id,
        expected={
            "infobase_id": str(session.get("infobase_id", "")),
            "user_name": str(session.get("user_name", "")),
            "host": str(session.get("host", "")),
            "app_id": str(session.get("app_id", "")),
        },
        reason=reason,
    )


@router.post("/sessions/{session_id}/terminate", include_in_schema=False)
async def legacy_terminate_session(request: Request, session_id: str) -> RedirectResponse:
    """Reject legacy ID-only commands instead of targeting an ambiguous session."""
    return redirect(error="Обновите список сеансов и подтвердите завершение с указанием причины", path="/sessions")


@router.get("/sessions/{cluster_id}/{session_id}", response_class=HTMLResponse, response_model=None, include_in_schema=False)
async def session_detail(request: Request, cluster_id: str, session_id: str) -> HTMLResponse | RedirectResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return redirect(error="Требуется вход администратора кластера", path="/sessions")
    data = await run_in_threadpool(dashboard_data, request, credentials)
    session = next((
        item for item in data["all_sessions"]
        if str(item.get("id", "")) == session_id
        and str(item.get("cluster_id", "")) == cluster_id
        and item.get("source") != "agent"
    ), None)
    if session is None:
        return redirect(error="Сеанс уже завершён или не найден", path="/sessions")
    return await render_page(
        request,
        "session_detail.html",
        active_page="sessions",
        page_title="Сеанс 1С",
        page_description="Подробности локального сеанса и его источник.",
        extra={
            "session": session,
            "server_name": next((server.name for server in request.app.state.settings.servers if server.endpoint == str(session.get("server_endpoint", ""))), "Локальный RAS"),
        },
    )


async def _bounded_rac_version(request: Request) -> str:
    """Display-only RAC version probe that cannot hang page navigation."""
    settings = request.app.state.settings
    if getattr(settings, "rac_error", ""):
        return "Не удалось определить"
    rac = RacClient(
        settings.rac_path,
        timeout_seconds=min(float(settings.command_timeout_seconds), ABOUT_RAC_VERSION_TIMEOUT_SECONDS),
    )
    try:
        future = asyncio.get_running_loop().run_in_executor(None, rac.version)
        return await asyncio.wait_for(future, timeout=ABOUT_RAC_VERSION_MAX_WAIT_SECONDS) or "Не удалось определить"
    except (RacError, asyncio.TimeoutError):
        return "Не удалось определить"


@router.get("/servers", response_class=HTMLResponse, include_in_schema=False)
async def servers_page(request: Request) -> HTMLResponse:
    rac_version = await _bounded_rac_version(request)
    return await render_page(
        request,
        "servers.html",
        active_page="servers",
        page_title="Серверы 1С",
        page_description="Локальный RAS и обнаруженная топология серверов 1С.",
        extra={"local_servers": _server_rows(request), "rac_version": rac_version},
    )


@router.get("/servers/{server_index}", response_class=HTMLResponse, response_model=None, include_in_schema=False)
async def server_detail(request: Request, server_index: int) -> HTMLResponse | RedirectResponse:
    server = next((item for item in _server_rows(request) if item["index"] == server_index), None)
    if server is None:
        return redirect(error="RAS-сервер не найден", path="/servers")
    rac_version = await _bounded_rac_version(request)
    return await render_page(
        request,
        "server_detail.html",
        active_page="servers",
        page_title=str(server["name"]),
        page_description="Состояние RAS-сервера и локальная топология 1С.",
        extra={"local_server": server, "rac_version": rac_version},
    )


@router.get("/clusters", response_class=HTMLResponse, include_in_schema=False)
async def clusters_page(request: Request) -> HTMLResponse:
    clusters = [
        {
            "server_index": server["index"],
            "server_name": server["name"],
            "server_endpoint": server["endpoint"],
            "cluster": cluster.get("cluster", {}),
            "base_count": len(cluster.get("infobases", [])),
            "session_count": len(cluster.get("sessions", [])),
            "online": server["online"],
        }
        for server in _server_rows(request) for cluster in server["clusters"]
    ]
    return await render_page(
        request,
        "clusters.html",
        active_page="clusters",
        page_title="Кластеры 1С",
        page_description="Кластеры, обнаруженные локальным RAS.",
        extra={"local_clusters": clusters},
    )


@router.get("/infobases", response_class=HTMLResponse, include_in_schema=False)
async def infobases_page(request: Request) -> HTMLResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return redirect(error="Требуется вход администратора кластера", path="/infobases")
    data = await run_in_threadpool(dashboard_data, request, credentials)
    index_by_endpoint = {str(item["endpoint"]): int(item["index"]) for item in _server_rows(request)}
    company_by_id = {str(item["id"]): item for item in data["companies"]}
    local_bases = []
    for base in data["available_bases"]:
        company = company_by_id.get(str(base.get("company_id", "")), {})
        local_bases.append({
            **base,
            "server_index": index_by_endpoint.get(str(base.get("server_endpoint", "")), 0),
            "enforcement_enabled": bool(company.get("enforcement_enabled", False)),
        })
    return await render_page(
        request,
        "infobases.html",
        active_page="infobases",
        page_title="Информационные базы",
        page_description="Серверные базы, обнаруженные локальным RAS.",
        extra={"local_bases": local_bases},
    )


@router.get("/clusters/{server_index}/{cluster_id}", response_class=HTMLResponse, response_model=None, include_in_schema=False)
async def cluster_detail(request: Request, server_index: int, cluster_id: str) -> HTMLResponse | RedirectResponse:
    server = next((item for item in _server_rows(request) if item["index"] == server_index), None)
    if server is None:
        return redirect(error="RAS-сервер не найден", path="/clusters")
    cluster_snapshot = next((
        item for item in server["clusters"]
        if str(item.get("cluster", {}).get("id", "")) == cluster_id
    ), None)
    if cluster_snapshot is None:
        return redirect(error="Кластер не найден. Обновите список", path="/clusters")
    return await render_page(
        request,
        "cluster_detail.html",
        active_page="clusters",
        page_title=str(cluster_snapshot.get("cluster", {}).get("name") or cluster_id),
        page_description="Базы и активные сеансы выбранного кластера.",
        extra={"local_server": server, "cluster_snapshot": cluster_snapshot},
    )


@router.get("/infobases/{server_index}/{cluster_id}/{base_id}", response_class=HTMLResponse, response_model=None, include_in_schema=False)
async def infobase_detail(
    request: Request,
    server_index: int,
    cluster_id: str,
    base_id: str,
) -> HTMLResponse | RedirectResponse:
    credentials = current_credentials(request)
    if credentials is None:
        return redirect(error="Требуется вход администратора кластера", path="/infobases")
    server = next((item for item in _server_rows(request) if item["index"] == server_index), None)
    if server is None:
        return redirect(error="RAS-сервер не найден", path="/infobases")
    cluster_snapshot = next((
        item for item in server["clusters"]
        if str(item.get("cluster", {}).get("id", "")) == cluster_id
    ), None)
    if cluster_snapshot is None:
        return redirect(error="Кластер не найден. Обновите список", path="/infobases")
    base = next((item for item in cluster_snapshot.get("infobases", []) if str(item.get("id", "")) == base_id), None)
    if base is None:
        return redirect(error="Информационная база не найдена. Обновите список", path="/infobases")
    data = await run_in_threadpool(dashboard_data, request, credentials)
    company_by_id = {str(item["id"]): item for item in data["companies"]}
    base_view = next((
        item for item in data["available_bases"]
        if str(item.get("server_endpoint", "")) == str(server["endpoint"])
        and str(item.get("cluster_id", "")) == cluster_id
        and str(item.get("infobase_id", "")) == base_id
    ), {})
    company = company_by_id.get(str(base_view.get("company_id", "")), {})
    base_view = {**base_view, "enforcement_enabled": bool(company.get("enforcement_enabled", False))}
    return await render_page(
        request,
        "infobase_detail.html",
        active_page="infobases",
        page_title=str(base.get("name") or base_id),
        page_description="Информационная база локального кластера 1С.",
        extra={"local_server": server, "local_cluster": cluster_snapshot["cluster"], "local_base": base, "base_view": base_view},
    )


@router.get("/about", response_class=HTMLResponse, include_in_schema=False)
async def about_page(request: Request) -> HTMLResponse:
    config = NodeConfig.load(request.app.state.config_path)
    settings = request.app.state.settings
    rac_version = "Не удалось определить"
    if not settings.rac_error:
        # Keep About navigation responsive even if RAC is stuck. Use an
        # independent client so this display-only probe cannot change the
        # timeout used by the background monitor.
        rac = RacClient(
            settings.rac_path,
            timeout_seconds=min(
                float(settings.command_timeout_seconds),
                ABOUT_RAC_VERSION_TIMEOUT_SECONDS,
            ),
        )
        try:
            version_future = asyncio.get_running_loop().run_in_executor(None, rac.version)
            rac_version = await asyncio.wait_for(
                version_future,
                timeout=ABOUT_RAC_VERSION_MAX_WAIT_SECONDS,
            )
        except (RacError, asyncio.TimeoutError):
            pass
    return await render_page(
        request,
        "about.html",
        active_page="about",
        page_title="О программе",
        page_description="Версия и идентификаторы этого Server Node.",
        extra={
            "app_version": VERSION,
            "build_version": os.environ.get("SESSION_CONTROL_BUILD", VERSION),
            "protocol_version": PROTOCOL_VERSION,
            "component_id": config.node_id,
            "node_name": config.name or platform.node(),
            "os_version": platform.platform(),
            "rac_version": rac_version,
        },
    )


@router.get("/settings", response_class=HTMLResponse, include_in_schema=False)
async def settings_page(request: Request) -> HTMLResponse:
    config = NodeConfig.load(request.app.state.config_path)
    settings = request.app.state.settings
    if current_credentials(request) is None and _local_recovery_mode(request):
        # On a new or broken install, allow the operator to reach only the RAC
        # settings needed to recover login. All monitoring and other actions
        # remain protected by the cluster administrator login.
        state = request.app.state.monitor.state()
        context = {
            **state,
            **request.app.state.page_context(),
            "available_bases": [],
            "cluster_user": "",
            "active_page": "settings",
            "page_title": "Настройки Server Node",
            "page_description": "Укажите путь к RAC, чтобы подключиться к локальному серверу 1С.",
            "message": request.query_params.get("message"),
            "page_error": request.query_params.get("error"),
            "setup_mode": True,
            "config_path": str(request.app.state.config_path),
            "rac_path": config.rac_path,
            "rac_error": settings.rac_error,
            "ras_name": config.ras_name,
            "ras_host": config.ras_host,
            "ras_port": config.ras_port,
            "poll_interval_seconds": config.poll_interval_seconds,
            "topology_refresh_seconds": config.topology_refresh_seconds,
        }
        return templates.TemplateResponse(request=request, name="settings.html", context=context)
    return await render_page(
        request,
        "settings.html",
        active_page="settings",
        page_title="Настройки Server Node",
        page_description="Локальное подключение к RAC и RAS на этом компьютере.",
        extra={
            "config_path": str(request.app.state.config_path),
            "rac_path": config.rac_path,
            "rac_error": settings.rac_error,
            "ras_name": config.ras_name,
            "ras_host": config.ras_host,
            "ras_port": config.ras_port,
            "poll_interval_seconds": config.poll_interval_seconds,
            "topology_refresh_seconds": config.topology_refresh_seconds,
        },
    )


@router.post("/settings/find-rac", include_in_schema=False)
async def find_rac(request: Request) -> RedirectResponse:
    if current_credentials(request) is None and not _local_recovery_mode(request):
        return redirect(error="Сначала войдите как администратор кластера", path="/settings")
    config = NodeConfig.load(request.app.state.config_path)
    try:
        rac_path = _recovery_rac_path(request, "")
        config.rac_path = str(rac_path)
        await run_in_threadpool(config.save, request.app.state.config_path)
        old = request.app.state.settings
        settings = Settings(
            rac_path=rac_path,
            command_timeout_seconds=old.command_timeout_seconds,
            log_file=old.log_file,
            servers=old.servers,
            poll_interval_seconds=old.poll_interval_seconds,
            topology_refresh_seconds=old.topology_refresh_seconds,
            rac_error="",
        )
        rac = request.app.state.rac.__class__(settings.rac_path, settings.command_timeout_seconds)
        request.app.state.settings = settings
        request.app.state.rac_error = ""
        request.app.state.rac = rac
        request.app.state.node_config = config
        request.app.state.monitor.reconfigure(
            rac,
            settings.servers,
            poll_seconds=settings.poll_interval_seconds,
            topology_seconds=settings.topology_refresh_seconds,
        )
        if request.app.state.runtime_credentials is not None:
            request.app.state.monitor.set_credentials(request.app.state.runtime_credentials)
    except (ValueError, OSError, RacError) as exc:
        return redirect(error=f"Не удалось найти RAC: {exc}", path="/settings")
    return redirect(message=f"RAC найден: {rac_path}", path="/settings")


@router.post("/settings/test-ras", include_in_schema=False)
async def test_ras(request: Request) -> RedirectResponse:
    if current_credentials(request) is None and not _local_recovery_mode(request):
        return redirect(error="Сначала войдите как администратор кластера", path="/settings")
    fields = await form_fields(request)
    try:
        host = fields.get("ras_host", [""])[0].strip()
        port = int(fields.get("ras_port", ["1545"])[0])
        if not host or not 1 <= port <= 65535:
            raise ValueError("Проверьте адрес и порт RAS")
        rac_path = _recovery_rac_path(request, fields.get("rac_path", [""])[0].strip())
        rac = request.app.state.rac.__class__(rac_path, request.app.state.settings.command_timeout_seconds)
        endpoint = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
        clusters = await run_in_threadpool(rac.list_clusters, endpoint)
    except RacError as exc:
        unreachable = await run_in_threadpool(probe_ras_endpoint, endpoint)
        if unreachable:
            return redirect(
                error=f"RAS недоступен на {endpoint}: порт не принимает подключения ({unreachable}). "
                "Проверьте, что служба RAS запущена на этом порту",
                path="/settings",
            )
        return redirect(error=f"RAS ответил ошибкой: {exc}", path="/settings")
    except (ValueError, OSError) as exc:
        return redirect(error=f"RAS недоступен: {exc}", path="/settings")
    return redirect(message=f"RAS доступен; обнаружено кластеров: {len(clusters)}", path="/settings")


@router.post("/settings", include_in_schema=False)
async def update_settings(request: Request) -> RedirectResponse:
    if current_credentials(request) is None and not _local_recovery_mode(request):
        return redirect(error="Сначала войдите как администратор кластера", path="/settings")
    fields = await form_fields(request)
    config = NodeConfig.load(request.app.state.config_path)
    try:
        host = fields.get("ras_host", [""])[0].strip()
        port = int(fields.get("ras_port", ["1545"])[0])
        poll_interval = float(fields.get("poll_interval_seconds", [str(config.poll_interval_seconds)])[0])
        topology_interval = float(fields.get("topology_refresh_seconds", [str(config.topology_refresh_seconds)])[0])
        if not host or not 1 <= port <= 65535:
            raise ValueError("Проверьте адрес и порт RAS")
        if not 0.5 <= poll_interval <= 60:
            raise ValueError("Интервал опроса должен быть от 0,5 до 60 секунд")
        if not 10 <= topology_interval <= 3600:
            raise ValueError("Обновление структуры должно быть от 10 до 3600 секунд")
        runtime_credentials = request.app.state.runtime_credentials
        rac_input = fields.get("rac_path", [""])[0].strip()
        try:
            rac_path = _recovery_rac_path(request, rac_input)
            rac_error = ""
        except ConfigurationError as exc:
            # Save the attempted path and settings even without RAC so the
            # panel remains recoverable. Login will continue to report the
            # missing executable until a valid path is selected.
            rac_path = Path(os.path.expandvars(rac_input)).expanduser() if rac_input else Path("rac.exe")
            rac_error = str(exc)
        config.rac_path = rac_input
        config.ras_name = fields.get("ras_name", [""])[0].strip() or host
        config.ras_host = host
        config.ras_port = port
        config.poll_interval_seconds = poll_interval
        config.topology_refresh_seconds = topology_interval
        config.local_setup_complete = True
        await run_in_threadpool(config.save, request.app.state.config_path)
        settings = Settings(
            rac_path=rac_path,
            command_timeout_seconds=30.0,
            log_file=request.app.state.settings.log_file,
            servers=(RasServer(config.ras_name, host, port),),
            poll_interval_seconds=poll_interval,
            topology_refresh_seconds=topology_interval,
            rac_error=rac_error,
        )
        rac = request.app.state.rac.__class__(settings.rac_path, settings.command_timeout_seconds)
        request.app.state.settings = settings
        request.app.state.rac_error = rac_error
        request.app.state.rac = rac
        request.app.state.node_config = config
        request.app.state.runtime_credentials = runtime_credentials
        request.app.state.monitor.reconfigure(
            rac, settings.servers,
            poll_seconds=settings.poll_interval_seconds,
            topology_seconds=settings.topology_refresh_seconds,
        )
        if runtime_credentials is None:
            request.app.state.monitor.clear_credentials()
        else:
            request.app.state.monitor.set_credentials(runtime_credentials)
    except (ValueError, OSError, RacError) as exc:
        return redirect(error=str(exc), path="/settings")
    log.info("Локальные настройки RAC/RAS сохранены")
    return redirect(message="Настройки сохранены и применены", path="/settings")


def _probe_control_center(url: str, verify_tls: bool) -> str:
    url = validate_center_url(url)
    context = None if verify_tls else ssl._create_unverified_context()
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=5, context=context) as response:
            payload = response.read().decode("utf-8", errors="replace")
        if response.status != 200 or "DISTRIBUTED_CONTROL" not in payload:
            raise ValueError("адрес не является Control Center")
        return "Control Center доступен"
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise ValueError(f"Control Center недоступен: {exc}") from exc


def _read_node_link_status(request: Request) -> dict[str, object]:
    node_link = getattr(request.app.state, "node_link", None)
    provider = getattr(node_link, "status", None)
    if not callable(provider):
        return {}
    try:
        status = provider()
    except Exception:
        log.exception("Не удалось прочитать состояние связи Server Node с Control Center")
        return {}
    return status if isinstance(status, dict) else {}


def _public_center_url(value: object) -> str:
    """Hide userinfo, query values, and fragments from the status API."""
    try:
        parsed = urllib.parse.urlsplit(str(value or ""))
        if not parsed.scheme or not parsed.hostname:
            return ""
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return urllib.parse.urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except ValueError:
        return ""


def _safe_node_link_status(request: Request, raw: dict[str, object] | None = None) -> dict[str, object]:
    status = raw if raw is not None else _read_node_link_status(request)
    try:
        config = NodeConfig.load(request.app.state.config_path)
        secrets = (config.node_token, config.registration_token, config.cluster_password)
    except Exception:
        secrets = ()

    def safe_text(value: object, limit: int = 2000) -> str:
        text = str(value or "")
        for secret in secrets:
            if secret:
                text = text.replace(secret, "[redacted]")
        return text[:limit]

    node_enabled = status.get("node_enabled", True)
    return {
        "online": status.get("online") is True,
        "enabled": status.get("enabled") is True,
        "registered": status.get("registered") is True,
        # Older Control Centers did not return this field; retain the
        # compatibility default used by NodeLinkManager.status().
        "node_enabled": node_enabled if isinstance(node_enabled, bool) else True,
        "state_message": safe_text(status.get("state_message")),
        "error": safe_text(status.get("error")),
        "last_sync": safe_text(status.get("last_sync"), 128) or None,
        "center_url": _public_center_url(status.get("center_url")),
    }


@router.get("/control-center", response_class=HTMLResponse, include_in_schema=False)
async def control_center_page(request: Request) -> HTMLResponse:
    config = NodeConfig.load(request.app.state.config_path)
    return await render_page(
        request,
        "control_center.html",
        active_page="control-center",
        page_title="Подключение к Control Center",
        page_description="Необязательная исходящая связь с центральной панелью.",
        extra={
            "node_config": config,
            "node_link_status": request.app.state.node_link.status(),
            "protocol_version": PROTOCOL_VERSION,
            "node_version": VERSION,
        },
    )


@router.get("/api/control-center/status", tags=["service"])
async def control_center_status(request: Request) -> dict[str, object]:
    if current_credentials(request) is None:
        raise HTTPException(status_code=401, detail="Требуется локальный вход администратора")
    raw = await run_in_threadpool(_read_node_link_status, request)
    return _safe_node_link_status(request, raw)


@router.get("/central-monitoring", include_in_schema=False)
async def old_control_center_page() -> RedirectResponse:
    return RedirectResponse("/control-center", status_code=308)


@router.post("/control-center/connect", include_in_schema=False)
async def connect_control_center(request: Request) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется локальный вход администратора", path="/control-center")
    fields = await form_fields(request)
    config = NodeConfig.load(request.app.state.config_path)
    try:
        url = fields.get("center_url", [""])[0].strip().rstrip("/")
        code = fields.get("registration_token", [""])[0].strip()
        interval = int(fields.get("heartbeat_interval", ["10"])[0])
        if not url:
            raise ValueError("Укажите адрес Control Center")
        url = validate_center_url(url)
        if interval < 5:
            raise ValueError("Интервал синхронизации должен быть не меньше 5 секунд")
        status_provider = getattr(request.app.state.node_link, "status", None)
        link_status = status_provider() if callable(status_provider) else {}
        if link_status.get("authorization_rejected") and not code:
            raise ValueError(
                "Control Center больше не принимает сохранённый ключ Server Node. "
                "Создайте новый одноразовый код в Control Center и введите его для повторной регистрации"
            )
        if code:
            config.registration_token = code
            config.node_token = ""
        if not config.node_token and not config.registration_token:
            raise ValueError("Укажите одноразовый код регистрации из Control Center")
        config.center_url = url
        config.center_enabled = True
        config.name = fields.get("node_name", [""])[0].strip()
        config.heartbeat_interval = interval
        config.verify_tls = fields.get("verify_tls", [""])[0] == "on"
        await run_in_threadpool(config.save, request.app.state.config_path)
        await run_in_threadpool(request.app.state.node_link.restart)
    except (ValueError, OSError) as exc:
        return redirect(error=str(exc), path="/control-center")
    if not config.verify_tls:
        log.warning("Проверка TLS-сертификата Control Center отключена администратором %s", credentials_name(request))
        outbox = getattr(request.app.state, "event_outbox", None)
        if outbox is not None:
            try:
                await run_in_threadpool(outbox.append, {
                    "event_type": "settings_changed",
                    "level": "WARNING",
                    "user_name": credentials_name(request)[:255] or None,
                    "object_type": "control_center_link",
                    "object_id": config.center_url[:255],
                    "result": "tls_verification_disabled",
                    "description": "Проверка TLS-сертификата Control Center отключена",
                })
            except Exception:
                log.exception("Не удалось записать событие об отключении проверки TLS")
        return redirect(
            message="Подключение запущено. ВНИМАНИЕ: проверка сертификата отключена — соединение уязвимо "
            "для подмены центра; используйте только в доверенной сети",
            path="/control-center",
        )
    return redirect(message="Подключение запущено. Регистрация выполняется в фоне", path="/control-center")


def credentials_name(request: Request) -> str:
    credentials = current_credentials(request)
    return credentials.username if credentials is not None else ""


@router.post("/control-center/disconnect", include_in_schema=False)
async def disconnect_control_center(request: Request) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется локальный вход администратора", path="/control-center")
    config = NodeConfig.load(request.app.state.config_path)
    # Notify Control Center first, then stop the link, so the center shows a
    # deliberate disconnection instead of a "component not responding" error.
    notified, notify_error = await run_in_threadpool(_notify_center_detach, config, credentials_name(request))
    config.center_enabled = False
    await run_in_threadpool(config.save, request.app.state.config_path)
    await run_in_threadpool(request.app.state.node_link.stop)
    status_path = data_dir() / "status.json"
    status = load_json(status_path, {})
    if not isinstance(status, dict):
        status = {}
    status.update({
        "online": False,
        "error": "",
        "node_enabled": status.get("node_enabled", True),
        "state_message": "Связь с Control Center отключена на Server Node. Локальный мониторинг продолжает работать.",
        "authorization_rejected": False,
        "center_notified": notified,
    })
    save_json(status_path, status)
    if notified:
        return redirect(
            message="Связь с Control Center отключена. Центр уведомлён об отключении; локальный контроль продолжает работать",
            path="/control-center",
        )
    if notify_error:
        return redirect(
            message=(
                "Связь с Control Center отключена, но уведомить центр не удалось "
                f"({notify_error}). В центре узел будет показан как «не в сети». "
                "Локальный контроль продолжает работать"
            ),
            path="/control-center",
        )
    return redirect(message="Связь с центром отключена. Локальный контроль продолжает работать", path="/control-center")


def _display_time(value: str) -> str:
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%d.%m.%Y %H:%M:%S")
    except ValueError:
        return value


def _notify_center_detach(config: NodeConfig, user_name: str) -> tuple[bool, str]:
    """Best-effort, short notification that the node stops its link."""
    if not (config.center_enabled and config.center_url and config.node_id and config.node_token):
        return False, ""
    reason = f"связь отключена администратором Server Node{f' ({user_name})' if user_name else ''}"
    try:
        NodeApiClient(config.center_url, verify_tls=config.verify_tls, timeout=5).detach(
            config.node_id, config.node_token, reason
        )
    except NodeApiError as exc:
        text = str(exc)
        for secret in (config.node_token, config.registration_token):
            if secret:
                text = text.replace(secret, "[redacted]")
        log.warning("Не удалось уведомить Control Center об отключении связи: %s", text)
        return False, text[:300]
    return True, ""


@router.post("/control-center/test", include_in_schema=False)
async def test_control_center(request: Request) -> RedirectResponse:
    if current_credentials(request) is None:
        return redirect(error="Требуется локальный вход администратора", path="/control-center")
    fields = await form_fields(request)
    config = NodeConfig.load(request.app.state.config_path)
    try:
        tested_url = validate_center_url(
            fields.get("center_url", [config.center_url])[0].strip()
        )
        message = await run_in_threadpool(
            _probe_control_center,
            tested_url,
            fields.get("verify_tls", [""])[0] == "on",
        )
        try:
            saved_url = validate_center_url(config.center_url) if config.center_url else ""
        except ValueError:
            saved_url = ""
        if saved_url and tested_url == saved_url and not config.center_enabled:
            message = (
                "Control Center доступен по сети, но связь этого Server Node с ним отключена здесь, "
                "на узле: синхронизация и команды не выполняются. Нажмите «Подключить», чтобы возобновить связь"
            )
        elif saved_url and tested_url == saved_url:
            raw_status = await run_in_threadpool(_read_node_link_status, request)
            status = _safe_node_link_status(request, raw_status)
            if status["registered"] and status["last_sync"]:
                heartbeat_at = _display_time(str(status["last_sync"]))
                if status["node_enabled"] is False:
                    message = (
                        "Control Center доступен, но узел отключён администратором "
                        f"(по последнему heartbeat: {heartbeat_at})"
                    )
                else:
                    message = (
                        "Control Center доступен. Статус регистрации узла берётся из heartbeat "
                        f"(последний heartbeat: {heartbeat_at}); эта проверка не подтверждает, "
                        "что узел активен сейчас"
                    )
            else:
                message = (
                    "Control Center доступен. Статус регистрации узла определяется по heartbeat; "
                    "ответ /health не подтверждает состояние узла"
                )
    except ValueError as exc:
        return redirect(error=str(exc), path="/control-center")
    return redirect(message=message, path="/control-center")
