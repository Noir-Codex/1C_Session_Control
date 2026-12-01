from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from server_node.local_config import ConfigurationError, RasServer, Settings, _find_rac
from server_node.onec.rac import RacClient
from server_node import VERSION
from server_node.paths import config_path, data_dir
from server_node.runtime import ServerNodeRuntime
from server_node.storage import NodeConfig, NodeEventOutbox
from server_node.windows_service import configure_logging
from shared.auth import ClusterCredentials, CredentialStore
from shared.company_store import AssignedInfobase, CompanyStore, CompanyStoreError
from shared.protocol import (
    CompanyBasesUpdatePayload,
    CompanyControlUpdatePayload,
    CompanyDetailsUpdatePayload,
    CompanyUpdatePayload,
)
from server_node.monitor import MonitorService
from server_node.ui.routes import router as node_ui_router
from server_node.ui.routes import templates, validate_credentials
from shared.ui.routes import router as common_ui_router
from shared.ui.csrf import enforce_same_origin


class EmptyComponentStore:
    """Local server UI has no child nodes or file agents of its own."""

    offline_seconds = 60

    @staticmethod
    def list_nodes() -> list[dict[str, Any]]:
        return []

    @staticmethod
    def list_agents() -> list[dict[str, Any]]:
        return []

    @staticmethod
    def get_node(_component_id: str) -> None:
        return None

    @staticmethod
    def get_agent(_component_id: str) -> None:
        return None


class NodeLinkManager:
    """Owns the optional outgoing Control Center connection."""

    def __init__(self, application: FastAPI) -> None:
        self.application = application
        self._lock = threading.RLock()
        self.runtime: ServerNodeRuntime | None = None
        self.thread: threading.Thread | None = None

    def _new_runtime(self) -> ServerNodeRuntime:
        return ServerNodeRuntime(
            config_path(),
            data_dir(),
            snapshot_provider=self.application.state.monitor.state,
            companies_provider=self._company_inventory,
            company_creator=self._create_company,
            company_updater=self._update_company,
            credentials_provider=lambda: self.application.state.runtime_credentials,
            event_outbox=self.application.state.event_outbox,
            refresh_callback=self.application.state.monitor.refresh_now,
        )

    def _create_company(self, name: str, bases: list[dict[str, Any]]) -> object:
        assignments = [
            AssignedInfobase(
                server_endpoint=str(base.get("endpoint", "")),
                cluster_id=str(base.get("cluster_id", "")),
                infobase_id=str(base.get("infobase_id", "")),
                infobase_name=str(base.get("infobase_name", base.get("infobase_id", ""))),
            )
            for base in bases
        ]
        if any(not item.server_endpoint or not item.cluster_id or not item.infobase_id for item in assignments):
            raise CompanyStoreError("В запросе есть база без полного идентификатора")

        state = self.application.state.monitor.state()
        if not state.get("last_updated"):
            raise CompanyStoreError("Сначала войдите в локальный кластер 1С и обновите список баз")
        state_errors = state.get("errors", [])
        if not isinstance(state_errors, list):
            state_errors = []
        error_endpoints = {
            str(item.get("endpoint", ""))
            for item in state_errors if isinstance(item, dict)
        }
        current_bases = {
            (str(server.get("endpoint", "")), str(cluster.get("cluster", {}).get("id", "")), str(base.get("id", "")))
            for server in state.get("servers", []) if isinstance(server, dict)
            for cluster in server.get("clusters", []) if isinstance(cluster, dict)
            for base in cluster.get("infobases", []) if isinstance(base, dict)
        }
        for item in assignments:
            key = (item.server_endpoint, item.cluster_id, item.infobase_id)
            if key not in current_bases or not item.server_endpoint or item.server_endpoint in error_endpoints or "" in error_endpoints:
                raise CompanyStoreError("Server Node не подтвердил наличие выбранной базы. Обновите список и повторите")

        clean_name = " ".join(name.split())
        existing = next(
            (company for company in self.application.state.companies.list_companies()
             if company.name.casefold() == clean_name.casefold()),
            None,
        )
        if existing is not None:
            existing_bases = {
                (base.server_endpoint, base.cluster_id, base.infobase_id)
                for base in existing.bases
            }
            requested_bases = {
                (base.server_endpoint, base.cluster_id, base.infobase_id)
                for base in assignments
            }
            if existing_bases == requested_bases:
                return existing.id
            raise CompanyStoreError("Компания с таким названием уже существует на этом Server Node")
        return self.application.state.companies.create_company(clean_name, bases=assignments)

    def _update_company(self, update: CompanyUpdatePayload) -> str:
        """Apply one validated section update to a local company record."""
        companies: CompanyStore = self.application.state.companies
        company_id = int(update.company_id)
        current = next(
            (company for company in companies.list_companies() if int(company.id) == company_id),
            None,
        )
        if current is None:
            raise CompanyStoreError("Компания не найдена на этом Server Node")

        if isinstance(update, CompanyDetailsUpdatePayload):
            companies.update_company_details(company_id, update.name, update.description)
            return f"Сведения компании {company_id} обновлены"

        if isinstance(update, CompanyControlUpdatePayload):
            companies.update_control_settings(
                company_id,
                update.session_limit,
                update.mode == "enforce",
                "\n".join(update.excluded_users),
                mode=update.mode,
                offline_policy=update.offline_policy,
                reservation_seconds=update.reservation_seconds,
            )
            return f"Настройки контроля компании {company_id} обновлены"

        if isinstance(update, CompanyBasesUpdatePayload):
            existing_by_key = {
                (base.server_endpoint, base.cluster_id, base.infobase_id): base
                for base in current.bases
            }
            state = self.application.state.monitor.state()
            state_errors = state.get("errors", [])
            if not isinstance(state_errors, list):
                state_errors = []
            error_endpoints = {
                str(item.get("endpoint", ""))
                for item in state_errors if isinstance(item, dict)
            }
            current_base_keys = {
                (
                    str(server.get("endpoint", "")),
                    str(cluster.get("cluster", {}).get("id", "")),
                    str(base.get("id", "")),
                )
                for server in state.get("servers", []) if isinstance(server, dict)
                for cluster in server.get("clusters", []) if isinstance(cluster, dict)
                for base in cluster.get("infobases", []) if isinstance(base, dict)
            }
            assignments: list[AssignedInfobase] = []
            for item in update.bases:
                key = (item.endpoint, item.cluster_id, item.infobase_id)
                existing = existing_by_key.get(key)
                if existing is None:
                    if (
                        not state.get("last_updated")
                        or "" in error_endpoints
                        or item.endpoint in error_endpoints
                        or key not in current_base_keys
                    ):
                        raise CompanyStoreError(
                            "Server Node не подтвердил наличие новой базы. Обновите список и повторите"
                        )
                    source_type, source_id, base_path = "server_node", "", ""
                else:
                    source_type, source_id, base_path = (
                        existing.source_type,
                        existing.source_id,
                        existing.base_path,
                    )
                assignments.append(AssignedInfobase(
                    server_endpoint=item.endpoint,
                    cluster_id=item.cluster_id,
                    infobase_id=item.infobase_id,
                    infobase_name=item.infobase_name,
                    source_type=source_type,
                    source_id=source_id,
                    base_path=base_path,
                ))
            companies.replace_bases(company_id, assignments)
            return f"Привязки баз компании {company_id} обновлены"

        raise CompanyStoreError("Неизвестный раздел изменений компании")

    def _company_inventory(self) -> list[dict[str, Any]]:
        return [
            {
                "company_id": company.id,
                "company_name": company.name,
                "description": company.description,
                "session_limit": company.session_limit,
                "enforcement_enabled": company.enforcement_enabled,
                "mode": company.mode,
                "offline_policy": company.offline_policy,
                "reservation_seconds": company.reservation_seconds,
                "excluded_users": list(company.excluded_users),
                "bases": [
                    {
                        "endpoint": base.server_endpoint,
                        "cluster_id": base.cluster_id,
                        "infobase_id": base.infobase_id,
                        "infobase_name": base.infobase_name,
                    }
                    for base in company.bases
                ],
            }
            for company in self.application.state.companies.list_companies()
        ]

    def start(self) -> bool:
        with self._lock:
            config = NodeConfig.load(config_path())
            if not config.center_enabled or not config.center_url:
                return False
            if self.thread is not None and self.thread.is_alive():
                if self.runtime is not None:
                    self.runtime.config = config
                    self.runtime.wake_event.set()
                return True
            self.runtime = self._new_runtime()
            self.thread = threading.Thread(
                target=self.runtime.run,
                name="control-center-link",
                daemon=True,
            )
            self.thread.start()
            return True

    def stop(self) -> None:
        with self._lock:
            runtime, thread = self.runtime, self.thread
            self.runtime = None
            self.thread = None
        if runtime is not None:
            # Keep an in-flight registration cycle from saving a stale
            # center_enabled value over a disconnect or updated connection.
            runtime.config = NodeConfig.load(config_path())
            runtime.stop()
        if thread is not None:
            thread.join(timeout=5)

    def restart(self) -> bool:
        self.stop()
        return self.start()

    def wake(self) -> None:
        with self._lock:
            if self.runtime is not None:
                self.runtime.config = NodeConfig.load(config_path())
                self.runtime.wake_event.set()

    def status(self) -> dict[str, Any]:
        from server_node.storage import load_json

        config = NodeConfig.load(config_path())
        saved = load_json(data_dir() / "status.json", {})
        policy = load_json(data_dir() / "policy.json", {"companies": []})
        snapshot = self.application.state.monitor.state()
        base_names: dict[tuple[str, str, str], str] = {}
        for server in snapshot.get("servers", []):
            endpoint = str(server.get("endpoint", ""))
            for cluster in server.get("clusters", []):
                cluster_id = str(cluster.get("cluster", {}).get("id", ""))
                for base in cluster.get("infobases", []):
                    key = (endpoint, cluster_id, str(base.get("id", "")))
                    base_names[key] = str(base.get("name") or base.get("id", ""))
        companies = []
        policy_companies = policy.get("companies", []) if isinstance(policy, dict) else []
        if not isinstance(policy_companies, list):
            policy_companies = []
        for company in policy_companies:
            if not isinstance(company, dict):
                continue
            item = dict(company)
            company_bases = company.get("bases", [])
            if not isinstance(company_bases, list):
                company_bases = []
            item["bases"] = [
                {
                    **base,
                    "infobase_name": base_names.get(
                        (str(base.get("endpoint", "")), str(base.get("cluster_id", "")), str(base.get("infobase_id", ""))),
                        str(base.get("infobase_id", "")),
                    ),
                }
                for base in company_bases if isinstance(base, dict)
            ]
            companies.append(item)
        running = bool(self.thread and self.thread.is_alive())
        enabled = bool(config.center_enabled and config.center_url)
        return {
            **saved,
            "online": bool(enabled and running and saved.get("online")),
            "enabled": enabled,
            "node_enabled": saved.get("node_enabled", True),
            "running": running,
            "registered": bool(config.node_token),
            "center_url": config.center_url,
            "node_name": config.name,
            "companies": companies,
        }


def settings_from_node(config: NodeConfig) -> Settings:
    try:
        rac_path = _find_rac(config.rac_path)
        rac_error = ""
    except ConfigurationError as exc:
        # A missing RAC executable should leave the local desktop panel usable;
        # an operator can correct the path from the settings page.
        rac_path = Path(config.rac_path).expanduser() if config.rac_path else Path("rac.exe")
        rac_error = str(exc)
    return Settings(
        rac_path=rac_path,
        command_timeout_seconds=30.0,
        log_file=data_dir() / "logs" / "server-node.log",
        servers=(RasServer(config.ras_name or config.ras_host, config.ras_host, int(config.ras_port)),),
        poll_interval_seconds=max(0.5, float(config.poll_interval_seconds)),
        topology_refresh_seconds=max(10.0, float(config.topology_refresh_seconds)),
        rac_error=rac_error,
    )


def _bundle_root() -> Path:
    import sys

    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))


@asynccontextmanager
async def lifespan(application: FastAPI):
    configure_logging()
    node_config = NodeConfig.load(config_path())
    settings = settings_from_node(node_config)
    if not node_config.rac_path and not settings.rac_error:
        node_config.rac_path = str(settings.rac_path)
    node_config.local_setup_complete = True
    # Persist the generated node identity, safe defaults, and removal of legacy
    # saved 1C credentials on first launch.
    node_config.save(config_path())
    database = data_dir() / "data" / "session-control.db"
    application.state.settings = settings
    application.state.config_path = config_path()
    application.state.auth_cookie_name = "session_control_node_auth"
    application.state.company_management_mode = "local"
    application.state.node_config = node_config
    application.state.event_outbox = NodeEventOutbox(data_dir() / "event_outbox.json")
    application.state.credentials = CredentialStore()
    application.state.runtime_credentials = None
    application.state.rac_error = settings.rac_error
    application.state.ras_unavailable = False
    application.state.companies = CompanyStore(database)
    application.state.nodes = EmptyComponentStore()
    application.state.agents = EmptyComponentStore()
    application.state.rac = RacClient(settings.rac_path, settings.command_timeout_seconds)
    application.state.monitor = MonitorService(
        application.state.rac,
        settings.servers,
        application.state.companies,
        poll_seconds=settings.poll_interval_seconds,
        topology_seconds=settings.topology_refresh_seconds,
        event_reporter=application.state.event_outbox.update_active,
        active_event_provider=application.state.event_outbox.active_fingerprints,
    )
    application.state.monitor.start()

    link = NodeLinkManager(application)
    application.state.node_link = link
    application.state.templates = templates
    application.state.validate_credentials = lambda credentials: validate_credentials(application, credentials)
    def on_login(credentials: ClusterCredentials) -> None:
        application.state.runtime_credentials = credentials
        application.state.monitor.set_credentials(credentials)

    def on_logout() -> None:
        # shared.ui.routes clears its login-bound monitor credentials on logout.
        # Restore the process-level credential so a Windows Service keeps
        # monitoring after the administrator closes the panel.
        credentials = application.state.runtime_credentials
        if credentials is not None:
            application.state.monitor.set_credentials(credentials)

    application.state.on_login = on_login
    application.state.on_logout = on_logout
    application.state.page_context = lambda: {
        "central_status": application.state.node_link.status(),
        "can_terminate_sessions": True,
        "app_role": "server_node",
    }
    link.start()
    try:
        yield
    finally:
        link.stop()
        application.state.monitor.stop()
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            if isinstance(handler, logging.FileHandler):
                root_logger.removeHandler(handler)
                handler.close()


def create_app() -> FastAPI:
    application = FastAPI(
        title="1C Session Control — Server Node",
        description="Local RAS/RAC monitoring server connected to Control Center",
        version=VERSION,
        lifespan=lifespan,
    )
    application.mount("/static", StaticFiles(directory=_bundle_root() / "shared" / "ui" / "static"), name="static")
    application.middleware("http")(enforce_same_origin)
    application.include_router(node_ui_router)
    application.include_router(common_ui_router)
    return application


api = create_app()
