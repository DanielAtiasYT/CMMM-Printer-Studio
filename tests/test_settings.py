from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from test_support import SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.printer import (
    DEFAULT_PRINTER_DESIGN,
    DEFAULT_PRINTER_OPTIMIZATION,
    PRINTER_DESIGN_LESS_LAGGY_LARGER,
    PRINTER_DESIGN_SMALLER_LAGGIER,
    PRINTER_OPTIMIZATION_COMPACT,
    PRINTER_OPTIMIZATION_FULL,
)
from cmmm_printer_studio.settings import (
    DEFAULT_TEXT_FONT,
    DEFAULT_TEXT_LETTER_SPACING,
    DEFAULT_TEXT_LINE_SPACING,
    DEFAULT_TEXT_WORD_SPACING,
    SELECTION_CLEAR,
    SELECTION_KEEP_HIDDEN,
    SUPPORTED_TEXT_FONTS,
    AppSettings,
    load_settings,
    save_settings,
)


class SettingsTests(unittest.TestCase):
    def test_defaults_match_v11_controls(self) -> None:
        settings = AppSettings()
        self.assertEqual(settings.output_format, "V3")
        self.assertEqual(
            settings.printer_design,
            PRINTER_DESIGN_SMALLER_LAGGIER,
        )
        self.assertEqual(settings.printer_design, DEFAULT_PRINTER_DESIGN)
        self.assertEqual(
            settings.printer_optimization,
            PRINTER_OPTIMIZATION_FULL,
        )
        self.assertTrue(settings.merge_empty_structure_gaps)
        self.assertEqual(settings.selection_when_pen, SELECTION_CLEAR)
        self.assertEqual(settings.pan_pixels, 48)
        self.assertEqual(settings.fast_pan_multiplier, 4)
        self.assertEqual(settings.text_font_id, DEFAULT_TEXT_FONT)
        self.assertEqual(
            settings.text_letter_spacing,
            DEFAULT_TEXT_LETTER_SPACING,
        )
        self.assertEqual(
            settings.text_word_spacing,
            DEFAULT_TEXT_WORD_SPACING,
        )
        self.assertEqual(
            settings.text_line_spacing,
            DEFAULT_TEXT_LINE_SPACING,
        )
        self.assertGreaterEqual(len(SUPPORTED_TEXT_FONTS), 3)

    def test_settings_roundtrip_preserves_hidden_selection_and_movement(
        self,
    ) -> None:
        chosen = AppSettings(
            output_format="V3",
            printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
            printer_optimization=PRINTER_OPTIMIZATION_COMPACT,
            merge_empty_structure_gaps=False,
            selection_when_pen=SELECTION_KEEP_HIDDEN,
            pan_pixels=72,
            fast_pan_multiplier=6,
            text_font_id=SUPPORTED_TEXT_FONTS[1],
            text_letter_spacing=4,
            text_word_spacing=11,
            text_line_spacing=5,
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "settings.json"
            saved = save_settings(chosen, path)
            loaded = load_settings(path)

            self.assertEqual(saved, chosen)
            self.assertEqual(loaded, chosen)
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["settings"]["output_format"], "V3")
            self.assertEqual(
                payload["settings"]["printer_design"],
                PRINTER_DESIGN_LESS_LAGGY_LARGER,
            )
            self.assertEqual(
                payload["settings"]["printer_optimization"],
                PRINTER_OPTIMIZATION_COMPACT,
            )
            self.assertFalse(
                payload["settings"]["merge_empty_structure_gaps"]
            )
            self.assertEqual(
                payload["settings"]["text_font_id"],
                SUPPORTED_TEXT_FONTS[1],
            )
            self.assertEqual(
                payload["settings"]["text_letter_spacing"],
                4,
            )
            self.assertEqual(payload["settings"]["text_word_spacing"], 11)
            self.assertEqual(payload["settings"]["text_line_spacing"], 5)
            self.assertFalse(
                any(candidate.suffix == ".tmp" for candidate in path.parent.iterdir())
            )

    def test_invalid_or_out_of_range_settings_fall_back_safely(self) -> None:
        validated = AppSettings(
            output_format="V999",
            printer_design="tiny_and_instant",
            printer_optimization="delete_everything_even_the_drawing",
            merge_empty_structure_gaps="maybe",  # type: ignore[arg-type]
            selection_when_pen="show_an_ugly_box",
            pan_pixels=-500,
            fast_pan_multiplier=500,
            text_font_id="font_that_does_not_exist",
            text_letter_spacing=-50,
            text_word_spacing=500,
            text_line_spacing=500,
        ).validated()
        self.assertEqual(validated.output_format, "V3")
        self.assertEqual(validated.printer_design, DEFAULT_PRINTER_DESIGN)
        self.assertEqual(
            validated.printer_optimization,
            DEFAULT_PRINTER_OPTIMIZATION,
        )
        self.assertTrue(validated.merge_empty_structure_gaps)
        self.assertEqual(validated.selection_when_pen, SELECTION_CLEAR)
        self.assertEqual(validated.pan_pixels, 12)
        self.assertEqual(validated.fast_pan_multiplier, 10)
        self.assertEqual(validated.text_font_id, DEFAULT_TEXT_FONT)
        self.assertEqual(validated.text_letter_spacing, 0)
        self.assertEqual(validated.text_word_spacing, 40)
        self.assertEqual(validated.text_line_spacing, 20)

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "settings.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(load_settings(path), AppSettings())

    def test_literal_v11_schema_one_settings_gain_text_defaults(self) -> None:
        legacy_payload = {
            "format": "CMMM Printer Studio settings",
            "schema": 1,
            "settings": {
                "output_format": "V3",
                "selection_when_pen": SELECTION_KEEP_HIDDEN,
                "pan_pixels": 84,
                "fast_pan_multiplier": 7,
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "settings.json"
            path.write_text(
                json.dumps(legacy_payload, indent=2) + "\n",
                encoding="utf-8",
            )

            loaded = load_settings(path)

        self.assertEqual(loaded.output_format, "V3")
        self.assertEqual(loaded.printer_design, DEFAULT_PRINTER_DESIGN)
        self.assertEqual(
            loaded.printer_optimization,
            PRINTER_OPTIMIZATION_FULL,
        )
        self.assertTrue(loaded.merge_empty_structure_gaps)
        self.assertEqual(
            loaded.selection_when_pen,
            SELECTION_KEEP_HIDDEN,
        )
        self.assertEqual(loaded.pan_pixels, 84)
        self.assertEqual(loaded.fast_pan_multiplier, 7)
        self.assertEqual(loaded.text_font_id, DEFAULT_TEXT_FONT)
        self.assertEqual(
            loaded.text_letter_spacing,
            DEFAULT_TEXT_LETTER_SPACING,
        )
        self.assertEqual(
            loaded.text_word_spacing,
            DEFAULT_TEXT_WORD_SPACING,
        )
        self.assertEqual(
            loaded.text_line_spacing,
            DEFAULT_TEXT_LINE_SPACING,
        )


if __name__ == "__main__":
    unittest.main()
