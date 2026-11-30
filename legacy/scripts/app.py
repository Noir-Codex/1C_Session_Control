"""Archived compatibility entry point. Use control_center.application."""

from control_center.application import api, create_app, main


if __name__ == "__main__":
    raise SystemExit(main())
