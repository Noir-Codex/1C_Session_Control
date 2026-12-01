from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import ssl
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from contextlib import asynccontextmanager, suppress
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles

from control_center import VERSION
from control_center.api.nodes import router as nodes_api_router
from control_center.monitor import DistributedMonitor, company_enforcing
from control_center.nodes.store import NodeStore
from control_center.registration import InvitationFlashStore, RegistrationCodeStore
from control_center.settings import (
    CenterSettings,
    admin_password_is_default,
    center_runtime_root,
    initialize_center_settings,
    load_center_settings,
    local_health_ssl_context,
)
from control_center.ui.routes import router as center_ui_router
from control_center.ui.routes import templates, validate_credentials
from control_center.agents.store import AgentStore
from control_center.api.agents import router as agents_api_router
from control_center.events import EventStore
from shared.auth import CredentialStore
from shared.company_store import CompanyStore
from shared.ui.routes import router as common_ui_router
from shared.ui.csrf import enforce_same_origin

log = logging.getLogger(__name__)


async def _watch_component_states(application: FastAPI, interval: float) -> None:
    """Journal component availability transitions without requiring UI traffic."""
    company_limit_sync_due = False
    next_prune = 0.0
    while True:
        try:
            if time.monotonic() >= next_prune:
                next_prune = time.monotonic() + 3600.0
                await run_in_threadpool(application.state.events.prune)
            nodes, agents = await asyncio.gather(
                run_in_threadpool(application.state.nodes.list_nodes),
                run_in_threadpool(application.state.agents.list_agents),
            )
            state_changes = await run_in_threadpool(application.state.events.sync_component_states, nodes, agents)
            company_limit_sync_due = company_limit_sync_due or bool(state_changes)
            if company_limit_sync_due:
                await _sync_company_limit_states(application)
                company_limit_sync_due = False
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Не удалось синхронизировать состояния компонентов для журнала")
        await asyncio.sleep(interval)


async def _sync_company_limit_states(application: FastAPI) -> None:
    companies = await run_in_threadpool(application.state.companies.list_companies)
    active = [
        company for company in companies
        if company.session_limit > 0
        and company_enforcing(company)
    ]
    counts = await run_in_threadpool(
        lambda: {str(company.id): application.state.monitor.user_session_count(company) for company in active}
    )
    await run_in_threadpool(
        application.state.events.sync_company_limit_states,
        [{
            "company_id": company.id,
            "company_name": company.name,
            "mode": company.mode,
            "enforcement_enabled": company.enforcement_enabled,
            "session_limit": company.session_limit,
            "session_count": counts.get(str(company.id), 0),
        } for company in companies],
    )


def configure_logging(log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%d.%m.%Y %H:%M:%S"
    )
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    handlers.append(RotatingFileHandler(log_file, maxBytes=10 * 1024 * 1024, backupCount=10, encoding="utf-8"))
    for handler in handlers:
        handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)


@asynccontextmanager
async def lifespan(application: FastAPI):
    config_path = Path(os.environ.get("SESSION_CONTROL_CONFIG", "config.toml"))
    settings = initialize_center_settings(config_path)
    settings.validate_network()
    configure_logging(settings.log_file)
    default_data_directory = center_runtime_root(config_path) / "data"
    data_directory = Path(os.environ.get("SESSION_CONTROL_DATA_DIR", str(default_data_directory)))
    database = data_directory / "session-control.db"
    application.state.settings = settings
    application.state.config_path = config_path
    application.state.auth_cookie_name = "session_control_center_auth"
    application.state.company_management_mode = "central"
    application.state.credentials = CredentialStore()
    application.state.companies = CompanyStore(database)
    application.state.agents = AgentStore(database, offline_seconds=settings.component_offline_seconds)
    application.state.nodes = NodeStore(database, offline_seconds=settings.component_offline_seconds)
    application.state.monitor = DistributedMonitor(
        application.state.nodes, application.state.companies, application.state.agents
    )
    application.state.registration_codes = RegistrationCodeStore(database)
    application.state.invitation_flashes = InvitationFlashStore()
    application.state.events = EventStore(database)
    application.state.templates = templates
    application.state.validate_credentials = lambda credentials: validate_credentials(application, credentials)
    application.state.page_context = lambda: {
        "can_terminate_sessions": True,
        "app_role": "control_center",
        "product_version": VERSION,
        "api_status": "Доступен",
        "notification_count": application.state.events.count_recent_notifications(),
        "admin_password_warning": admin_password_is_default(application.state.settings),
    }
    watcher = asyncio.create_task(
        _watch_component_states(
            application,
            max(1.0, min(5.0, float(settings.component_offline_seconds) / 3.0)),
        ),
        name="control-center-component-event-watcher",
    )
    application.state.component_event_watcher = watcher
    try:
        yield
    finally:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


def _bundle_root() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))


def create_app() -> FastAPI:
    application = FastAPI(
        title="1C Session Control — Control Center",
        description="Central coordination for distributed 1C session control",
        version=VERSION,
        lifespan=lifespan,
    )
    application.mount("/static", StaticFiles(directory=_bundle_root() / "shared" / "ui" / "static"), name="static")
    application.middleware("http")(enforce_same_origin)
    application.include_router(center_ui_router)
    application.include_router(common_ui_router)
    application.include_router(nodes_api_router)
    application.include_router(agents_api_router)
    return application


api = create_app()


def _prepare_runtime_paths() -> None:
    if os.environ.get("SESSION_CONTROL_CONFIG"):
        return
    executable_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    candidates = [executable_dir / "control-center.toml", executable_dir / "config.toml"]
    if executable_dir.name.casefold() == "dist":
        candidates.extend((executable_dir.parent / "control-center.toml", executable_dir.parent / "config.toml"))
    candidates.append(Path.cwd() / "control-center.toml")
    program_root = Path(os.environ.get("ProgramData", "C:/ProgramData")) / "1CSessionControl" / "ControlCenter"
    candidates.append(program_root / "config" / "config.toml")
    config_path = next((item.resolve() for item in candidates if item.is_file()), None)
    if config_path is None:
        program_root = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "1CSessionControl" / "ControlCenter"
        config_path = program_root / "config" / "config.toml"
        initialize_center_settings(config_path)
    runtime_root = center_runtime_root(config_path)
    runtime_root.mkdir(parents=True, exist_ok=True)
    os.environ["SESSION_CONTROL_CONFIG"] = str(config_path)
    os.environ.setdefault("SESSION_CONTROL_DATA_DIR", str(runtime_root / "data"))
    os.chdir(runtime_root)


def _center_base_url(settings: CenterSettings) -> str:
    scheme = "https" if settings.tls_certfile and settings.tls_keyfile else "http"
    host = settings.bind_host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{scheme}://{host}:{settings.port}"


def _health_url() -> str:
    base_url = os.environ.get("SESSION_CONTROL_URL", "").strip()
    if not base_url:
        settings = load_center_settings(Path(os.environ.get("SESSION_CONTROL_CONFIG", "config.toml")))
        base_url = _center_base_url(settings)
    return base_url.rstrip("/") + "/health"


def _health_ssl_context() -> ssl.SSLContext | None:
    settings = load_center_settings(Path(os.environ.get("SESSION_CONTROL_CONFIG", "config.toml")))
    return local_health_ssl_context(settings)


def _listener_options(settings: CenterSettings) -> dict[str, object]:
    settings.validate_network()
    options: dict[str, object] = {"host": settings.bind_host, "port": settings.port}
    if settings.tls_certfile and settings.tls_keyfile:
        options["ssl_certfile"] = str(settings.tls_certfile)
        options["ssl_keyfile"] = str(settings.tls_keyfile)
    return options


def _available() -> bool:
    try:
        with urllib.request.urlopen(_health_url(), timeout=1, context=_health_ssl_context()) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return response.status == 200 and payload.get("status") == "ok"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def main() -> int:
    mode = sys.argv[1].casefold() if len(sys.argv) > 1 else ""
    if mode == "--service":
        sys.argv[:] = [sys.argv[0], *sys.argv[2:]]
        from control_center.windows_service import service_main
        service_main()
        return 0
    _prepare_runtime_paths()
    settings = load_center_settings(Path(os.environ["SESSION_CONTROL_CONFIG"]))
    listener = _listener_options(settings)
    os.environ.setdefault("SESSION_CONTROL_URL", _center_base_url(settings))
    if mode == "--console":
        import uvicorn
        # Pass the application object directly.  A one-file PyInstaller build
        # executes this module as ``__main__``, so importing it later by its
        # package name is not guaranteed to be available in the frozen app.
        uvicorn.run(api, **listener, access_log=False, log_config=None)
        return 0
    if mode in {"--help", "-h", "/?"}:
        return 0
    local_server = None
    local_thread = None
    if not _available():
        import uvicorn
        local_server = uvicorn.Server(uvicorn.Config(
            api, **listener,
            access_log=False, log_level="warning", log_config=None,
        ))
        local_thread = threading.Thread(target=local_server.run, name="control-center", daemon=True)
        local_thread.start()
        for _ in range(300):
            if _available() or not local_thread.is_alive():
                break
            time.sleep(0.1)
    from control_center.desktop import main as desktop_main
    try:
        return desktop_main()
    finally:
        if local_server is not None:
            local_server.should_exit = True
        if local_thread is not None:
            local_thread.join(timeout=10)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        root = Path(os.environ.get("SESSION_CONTROL_DATA_DIR", tempfile.gettempdir()))
        root.mkdir(parents=True, exist_ok=True)
        (root / "control-center-startup-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise
