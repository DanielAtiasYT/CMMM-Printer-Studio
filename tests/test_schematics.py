from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_support import SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.schematics import (
    MAX_SCHEMATIC_NAME_LENGTH,
    SCHEMATICS_FORMAT,
    SCHEMATICS_SCHEMA,
    DuplicateSchematicNameError,
    Schematic,
    SchematicValidationError,
    load_schematics,
    normalize_schematic_name,
    save_schematics,
    update_schematic_library,
    upsert_schematic,
)


class SchematicPersistenceTests(unittest.TestCase):
    def test_roundtrip_is_deterministic_and_preserves_full_sparse_frames(
        self,
    ) -> None:
        # Neither drawing touches the top-left corner. The saved dimensions are
        # therefore meaningful clipboard frame data and must not be cropped.
        half_adder = Schematic(
            name="Half Adder",
            width=9,
            height=7,
            pixels=((8, 6), (2, 3), (8, 3), (7, 3), (2, 3)),
        )
        unicode_name = Schematic(
            name="  Port Ω  ",
            width=4,
            height=5,
            pixels=((3, 4), (1, 2)),
        )
        self.assertEqual(unicode_name.name, "Port Ω")
        self.assertEqual(
            half_adder.pixels,
            ((2, 3), (7, 3), (8, 3), (8, 6)),
        )

        with tempfile.TemporaryDirectory() as temporary:
            first = Path(temporary) / "first.json"
            second = Path(temporary) / "second.json"

            first_saved = save_schematics(
                (unicode_name, half_adder),
                first,
            )
            second_saved = save_schematics(
                (half_adder, unicode_name),
                second,
            )

            self.assertEqual(first_saved, second_saved)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(load_schematics(first), first_saved)
            self.assertEqual(
                load_schematics(first)[0],
                half_adder,
            )
            self.assertEqual(load_schematics(first)[0].width, 9)
            self.assertEqual(load_schematics(first)[0].height, 7)
            payload = json.loads(first.read_text(encoding="utf-8"))
            self.assertEqual(payload["format"], SCHEMATICS_FORMAT)
            self.assertEqual(payload["schema"], SCHEMATICS_SCHEMA)
            self.assertEqual(payload["author"], "DanielAtias")
            self.assertFalse(
                any(path.suffix == ".tmp" for path in first.parent.iterdir())
            )

    def test_missing_is_empty_but_existing_corruption_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "schematics.json"
            self.assertEqual(load_schematics(path), ())

            corrupt_payloads: tuple[object, ...] = (
                "{not json",
                [],
                {"format": "Another application", "schema": 1, "schematics": []},
                {
                    "format": SCHEMATICS_FORMAT,
                    "schema": SCHEMATICS_SCHEMA + 1,
                    "schematics": [],
                },
                {
                    "format": SCHEMATICS_FORMAT,
                    "schema": SCHEMATICS_SCHEMA,
                    "schematics": "not a list",
                },
            )
            for payload in corrupt_payloads:
                with self.subTest(payload=payload):
                    if isinstance(payload, str):
                        path.write_text(payload, encoding="utf-8")
                    else:
                        path.write_text(
                            json.dumps(payload),
                            encoding="utf-8",
                        )
                    before = path.read_bytes()
                    with self.assertRaises(SchematicValidationError):
                        load_schematics(path)
                    # Recovery is read-only; opening a corrupt library must not
                    # silently destroy evidence that could be manually repaired.
                    self.assertEqual(path.read_bytes(), before)

    def test_any_invalid_entry_blocks_a_lossy_library_rewrite(
        self,
    ) -> None:
        valid = {
            "name": "Good gate",
            "width": 6,
            "height": 4,
            "rows": [
                {"y": 1, "runs": [[1, 2], [4, 1]]},
                {"y": 3, "runs": [[5, 1]]},
            ],
        }
        payload = {
            "format": SCHEMATICS_FORMAT,
            "schema": SCHEMATICS_SCHEMA,
            "schematics": [
                valid,
                None,
                {**valid, "name": "   "},
                {**valid, "name": "Bad width", "width": 0},
                {**valid, "name": "Boolean width", "width": True},
                {**valid, "name": "Bad row", "rows": [{"y": 4, "runs": [[0, 1]]}]},
                {
                    **valid,
                    "name": "Bad run",
                    "rows": [{"y": 0, "runs": [[5, 2]]}],
                },
                {
                    **valid,
                    "name": "Overlap",
                    "rows": [{"y": 0, "runs": [[0, 3], [2, 2]]}],
                },
                # Duplicate names are case-insensitive; the first valid entry wins.
                {**valid, "name": "GOOD GATE", "width": 2, "height": 2},
                {
                    "name": "Second valid",
                    "width": 3,
                    "height": 2,
                    "rows": [{"y": 0, "runs": [[0, 3]]}],
                },
            ],
        }

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "schematics.json"
            path.write_text(json.dumps(payload), encoding="utf-8")

            before = path.read_bytes()
            with self.assertRaisesRegex(
                SchematicValidationError,
                "entry 2",
            ):
                load_schematics(path)
            self.assertEqual(path.read_bytes(), before)

    def test_total_decode_budget_is_checked_before_expanding_runs(self) -> None:
        payload = {
            "format": SCHEMATICS_FORMAT,
            "schema": SCHEMATICS_SCHEMA,
            "schematics": [
                {
                    "name": "Too much",
                    "width": 100,
                    "height": 1,
                    "rows": [{"y": 0, "runs": [[0, 4]]}],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "schematics.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with patch(
                "cmmm_printer_studio.schematics.MAX_LIBRARY_PIXELS",
                3,
            ):
                with self.assertRaisesRegex(
                    SchematicValidationError,
                    "too many decoded blocks",
                ):
                    load_schematics(path)

    def test_extreme_json_parser_failures_become_validation_errors(self) -> None:
        huge_integer = "9" * 5_000
        deeply_nested = "[" * 2_000 + "0" + "]" * 2_000
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "schematics.json"
            for serialized in (
                f'{{"format":"{SCHEMATICS_FORMAT}","schema":{huge_integer}}}',
                deeply_nested,
            ):
                with self.subTest(length=len(serialized)):
                    path.write_text(serialized, encoding="utf-8")
                    with self.assertRaises(SchematicValidationError):
                        load_schematics(path)

    def test_oversized_save_preserves_the_existing_library_bytes(self) -> None:
        schematic = Schematic("Still safe", 2, 2, ((0, 0),))
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "schematics.json"
            previous = b"previous library remains recoverable\n"
            path.write_bytes(previous)
            with patch(
                "cmmm_printer_studio.schematics.MAX_LIBRARY_FILE_BYTES",
                64,
            ):
                with self.assertRaisesRegex(
                    SchematicValidationError,
                    "too large to save",
                ):
                    save_schematics((schematic,), path)
            self.assertEqual(path.read_bytes(), previous)
            self.assertEqual(
                tuple(path.parent.glob(f".{path.name}.*.tmp")),
                (),
            )

    def test_locked_update_reloads_and_preserves_prior_items(self) -> None:
        first = Schematic("First", 2, 2, ((0, 0),))
        second = Schematic("Second", 3, 2, ((2, 1),))
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "schematics.json"
            self.assertEqual(
                update_schematic_library(first, path=path),
                (first,),
            )
            self.assertEqual(
                update_schematic_library(second, path=path),
                (first, second),
            )
            self.assertEqual(load_schematics(path), (first, second))

    def test_names_and_case_insensitive_duplicates_have_explicit_behavior(
        self,
    ) -> None:
        self.assertEqual(normalize_schematic_name("  Carry Out  "), "Carry Out")
        for invalid in (
            "",
            "   ",
            "line\nbreak",
            "tab\tname",
            "x" * (MAX_SCHEMATIC_NAME_LENGTH + 1),
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(SchematicValidationError):
                    normalize_schematic_name(invalid)

        original = Schematic("Half Adder", 3, 2, ((0, 0),))
        replacement = Schematic("half adder", 8, 5, ((7, 4),))
        with self.assertRaises(DuplicateSchematicNameError):
            upsert_schematic((original,), replacement)
        with self.assertRaises(DuplicateSchematicNameError):
            save_schematics((original, replacement), Path("unused.json"))

        replaced = upsert_schematic(
            (original,),
            replacement,
            replace_existing=True,
        )
        self.assertEqual(replaced, (replacement,))

        added = upsert_schematic(
            replaced,
            Schematic("AND Gate", 2, 2, ((0, 0), (1, 1))),
        )
        self.assertEqual(
            tuple(item.name for item in added),
            ("AND Gate", "half adder"),
        )

    def test_atomic_replace_failure_preserves_old_file_and_cleans_temp(
        self,
    ) -> None:
        schematic = Schematic("Safe copy", 2, 2, ((0, 0), (1, 1)))
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "schematics.json"
            original = b"previous library bytes\n"
            path.write_bytes(original)

            with patch(
                "cmmm_printer_studio.schematics.os.replace",
                side_effect=OSError("simulated replace failure"),
            ):
                with self.assertRaisesRegex(OSError, "replace failure"):
                    save_schematics((schematic,), path)

            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(
                tuple(path.parent.glob(f".{path.name}.*.tmp")),
                (),
            )


if __name__ == "__main__":
    unittest.main()
