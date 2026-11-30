from __future__ import annotations

import unittest
from pathlib import Path

from control_center.application import create_app as create_center_app
from server_node.local_application import create_app as create_node_app


class ArchitectureBoundaryTests(unittest.TestCase):
    def test_each_application_exposes_only_its_own_pages(self) -> None:
        center = create_center_app()
        node = create_node_app()

        def paths(routes) -> set[str]:
            result = {route.path for route in routes if hasattr(route, "path")}
            for route in routes:
                included = getattr(route, "original_router", None)
                if included is not None:
                    result.update(paths(included.routes))
            return result

        center_paths = paths(center.routes)
        node_paths = paths(node.routes)

        self.assertIn("/nodes", center_paths)
        self.assertIn("/agents", center_paths)
        self.assertNotIn("/control-center", center_paths)
        self.assertIn("/control-center", node_paths)
        self.assertNotIn("/nodes", node_paths)
        self.assertNotIn("/agents", node_paths)
        self.assertEqual(center.title, "1C Session Control — Control Center")
        self.assertEqual(node.title, "1C Session Control — Server Node")

    def test_application_packages_do_not_import_each_other(self) -> None:
        root = Path(__file__).resolve().parents[1]
        for package, forbidden in (("control_center", "server_node"), ("server_node", "control_center")):
            for path in (root / package).rglob("*.py"):
                source = path.read_text(encoding="utf-8-sig")
                self.assertNotIn(f"from {forbidden}", source, str(path))
                self.assertNotIn(f"import {forbidden}", source, str(path))


if __name__ == "__main__":
    unittest.main()

