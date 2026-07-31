from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from test_support import SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.model import SparseBitmap
from cmmm_printer_studio.project_io import (
    LEGACY_PROJECT_EXTENSION,
    PROJECT_EXTENSION,
    ProjectData,
    load_project,
    save_project,
)


class ProjectIoTests(unittest.TestCase):
    def test_primary_extension_save_load_roundtrip_and_deterministic_bytes(
        self,
    ) -> None:
        self.assertEqual(PROJECT_EXTENSION, ".cmmmps")
        self.assertEqual(LEGACY_PROJECT_EXTENSION, ".cmmmprinter")
        project = ProjectData(
            bitmap=SparseBitmap(
                {
                    (-20, 7),
                    (-19, 7),
                    (4, 7),
                    (1, 11),
                    (100, -5),
                }
            ),
            reset_blocks=13,
            pan_x=-123.25,
            pan_y=987.5,
            zoom=3.75,
        )
        with tempfile.TemporaryDirectory() as temporary:
            first = Path(temporary) / f"first{PROJECT_EXTENSION}"
            second = Path(temporary) / f"second{PROJECT_EXTENSION}"
            save_project(first, project)
            save_project(second, project)
            self.assertEqual(first.read_bytes(), second.read_bytes())

            loaded = load_project(first)
            self.assertEqual(
                set(loaded.bitmap.iter_pixels()),
                set(project.bitmap.iter_pixels()),
            )
            self.assertEqual(loaded.reset_blocks, 13)
            self.assertEqual(loaded.pan_x, -123.25)
            self.assertEqual(loaded.pan_y, 987.5)
            self.assertEqual(loaded.zoom, 3.75)
            self.assertFalse(
                any(path.suffix == ".tmp" for path in Path(temporary).iterdir())
            )

    def test_legacy_cmmmprinter_project_still_loads(self) -> None:
        project = ProjectData(
            bitmap=SparseBitmap({(-2, 4), (8, 11)}),
            reset_blocks=7,
            pan_x=12.5,
            pan_y=-9.25,
            zoom=31.0,
        )
        with tempfile.TemporaryDirectory() as temporary:
            primary = Path(temporary) / f"source{PROJECT_EXTENSION}"
            legacy = Path(temporary) / f"legacy{LEGACY_PROJECT_EXTENSION}"
            save_project(primary, project)
            legacy.write_bytes(primary.read_bytes())

            loaded = load_project(legacy)
            self.assertEqual(
                set(loaded.bitmap.iter_pixels()),
                {(-2, 4), (8, 11)},
            )
            self.assertEqual(loaded.reset_blocks, 7)
            self.assertEqual(loaded.pan_x, 12.5)
            self.assertEqual(loaded.pan_y, -9.25)
            self.assertEqual(loaded.zoom, 31.0)

    def test_load_rejects_wrong_format_schema_and_negative_reset(self) -> None:
        base = {
            "format": "CMMM Printer Studio",
            "schema": 1,
            "drawing": {"rows": []},
            "printer": {"reset_blocks": 2},
            "view": {},
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bad.cmmmprinter"
            for change in (
                {"format": "Something else"},
                {"schema": 99},
                {"printer": {"reset_blocks": -1}},
            ):
                payload = dict(base)
                payload.update(change)
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.subTest(change=change):
                    with self.assertRaises(ValueError):
                        load_project(path)

    def test_loaded_zoom_is_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "zoom.cmmmprinter"
            payload = {
                "format": "CMMM Printer Studio",
                "schema": 1,
                "drawing": {"rows": []},
                "printer": {"reset_blocks": 0},
                "view": {"zoom": 10_000},
            }
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(load_project(path).zoom, 80.0)
            payload["view"]["zoom"] = 0
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(load_project(path).zoom, 0.2)


if __name__ == "__main__":
    unittest.main()
