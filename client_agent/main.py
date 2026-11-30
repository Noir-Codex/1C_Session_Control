from __future__ import annotations

# PyInstaller must see the platform adapter; runtime selection remains platform-aware.
try:  # pragma: no cover - the import is packaging metadata on non-Windows systems
    import client_agent.platform.windows as _windows_platform
except ImportError:  # pragma: no cover
    _windows_platform = None

import argparse
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from client_agent.core.runtime import AgentRuntime
from client_agent.platform import current_platform
from client_agent.storage.config import AgentConfig, load_json


def configure_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="1C Session Control Agent")
    parser.add_argument("--config", type=Path)
    subparsers = parser.add_subparsers(dest="command")
    setup = subparsers.add_parser("setup", help="configure this agent")
    setup.add_argument("--server", required=True)
    setup.add_argument("--registration-token", required=True)
    setup.add_argument("--name", default="")
    setup.add_argument("--base-root", action="append", default=[])
    setup.add_argument("--no-verify-tls", action="store_true")
    subparsers.add_parser("run", help="run in the foreground")
    subparsers.add_parser("once", help="run one monitoring cycle")
    subparsers.add_parser("status", help="print cached status")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    platform = current_platform()
    data_dir = platform.paths.data_dir()
    config_path = args.config or data_dir / "config" / "agent.json"
    configure_logging(data_dir / "logs" / "agent.log")
    if args.command == "setup":
        config = AgentConfig.load(config_path)
        config.server_url = args.server.rstrip("/")
        config.registration_token = args.registration_token
        config.agent_token = ""
        config.name = args.name
        config.base_roots = args.base_root
        config.verify_tls = not args.no_verify_tls
        config.save(config_path)
        print(f"Конфигурация агента сохранена: {config_path}")
        return 0
    if args.command == "status":
        print(load_json(data_dir / "status.json", {"status": "нет данных"}))
        return 0
    config = AgentConfig.load(config_path)
    if not config.server_url:
        print("Агент не настроен. Выполните setup или запустите установщик.")
        return 2
    runtime = AgentRuntime(platform, config_path)
    if args.command == "once":
        runtime.cycle()
    else:
        runtime.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

