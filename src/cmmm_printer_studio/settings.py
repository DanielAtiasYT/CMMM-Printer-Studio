from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from .printer import (
    DEFAULT_MERGE_EMPTY_STRUCTURE_GAPS,
    DEFAULT_PRINTER_DESIGN,
    DEFAULT_PRINTER_OPTIMIZATION,
    PRINTER_DESIGN_LESS_LAGGY_LARGER,
    PRINTER_DESIGN_SMALLER_LAGGIER,
    PRINTER_OPTIMIZATION_COMPACT,
    PRINTER_OPTIMIZATION_FULL,
    PRINTER_OPTIMIZATION_LEGACY,
    SUPPORTED_PRINTER_DESIGNS,
    SUPPORTED_PRINTER_OPTIMIZATIONS,
)
from .text_tools import (
    DEFAULT_FONT_ID,
    DEFAULT_LETTER_SPACING,
    DEFAULT_LINE_SPACING,
    DEFAULT_WORD_SPACING,
    FONT_IDS,
)


SETTINGS_SCHEMA = 1
SELECTION_CLEAR = "clear"
SELECTION_KEEP_HIDDEN = "keep_hidden"
SUPPORTED_OUTPUT_FORMATS = ("V3",)
PRINTER_OPTIMIZATION_OPTIONS = (
    (
        PRINTER_OPTIMIZATION_FULL,
        "Full optimizations (recommended)",
    ),
    (
        PRINTER_OPTIMIZATION_COMPACT,
        "Optimized compact printer",
    ),
    (
        PRINTER_OPTIMIZATION_LEGACY,
        "Legacy original printer",
    ),
)
PRINTER_DESIGN_OPTIONS = (
    (PRINTER_DESIGN_SMALLER_LAGGIER, "Smaller, Laggier"),
    (PRINTER_DESIGN_LESS_LAGGY_LARGER, "Less laggy, Larger"),
)
DEFAULT_TEXT_FONT = DEFAULT_FONT_ID
SUPPORTED_TEXT_FONTS = FONT_IDS
DEFAULT_TEXT_LETTER_SPACING = DEFAULT_LETTER_SPACING
DEFAULT_TEXT_WORD_SPACING = DEFAULT_WORD_SPACING
DEFAULT_TEXT_LINE_SPACING = DEFAULT_LINE_SPACING


@dataclass(slots=True)
class AppSettings:
    output_format: str = "V3"
    printer_design: str = DEFAULT_PRINTER_DESIGN
    printer_optimization: str = DEFAULT_PRINTER_OPTIMIZATION
    merge_empty_structure_gaps: bool = DEFAULT_MERGE_EMPTY_STRUCTURE_GAPS
    selection_when_pen: str = SELECTION_CLEAR
    pan_pixels: int = 48
    fast_pan_multiplier: int = 4
    text_font_id: str = DEFAULT_TEXT_FONT
    text_letter_spacing: int = DEFAULT_TEXT_LETTER_SPACING
    text_word_spacing: int = DEFAULT_TEXT_WORD_SPACING
    text_line_spacing: int = DEFAULT_TEXT_LINE_SPACING

    def validated(self) -> "AppSettings":
        output_format = (
            self.output_format
            if self.output_format in SUPPORTED_OUTPUT_FORMATS
            else "V3"
        )
        printer_optimization = (
            self.printer_optimization
            if self.printer_optimization in SUPPORTED_PRINTER_OPTIMIZATIONS
            else DEFAULT_PRINTER_OPTIMIZATION
        )
        printer_design = (
            self.printer_design
            if self.printer_design in SUPPORTED_PRINTER_DESIGNS
            else DEFAULT_PRINTER_DESIGN
        )
        merge_empty_structure_gaps = (
            self.merge_empty_structure_gaps
            if isinstance(self.merge_empty_structure_gaps, bool)
            else DEFAULT_MERGE_EMPTY_STRUCTURE_GAPS
        )
        selection_when_pen = (
            self.selection_when_pen
            if self.selection_when_pen
            in {SELECTION_CLEAR, SELECTION_KEEP_HIDDEN}
            else SELECTION_CLEAR
        )
        pan_pixels = min(240, max(12, int(self.pan_pixels)))
        fast_pan_multiplier = min(
            10, max(2, int(self.fast_pan_multiplier))
        )
        text_font_id = (
            self.text_font_id
            if self.text_font_id in SUPPORTED_TEXT_FONTS
            else DEFAULT_TEXT_FONT
        )
        text_letter_spacing = min(
            20, max(0, int(self.text_letter_spacing))
        )
        text_word_spacing = min(40, max(1, int(self.text_word_spacing)))
        text_line_spacing = min(20, max(0, int(self.text_line_spacing)))
        return AppSettings(
            output_format=output_format,
            printer_design=printer_design,
            printer_optimization=printer_optimization,
            merge_empty_structure_gaps=merge_empty_structure_gaps,
            selection_when_pen=selection_when_pen,
            pan_pixels=pan_pixels,
            fast_pan_multiplier=fast_pan_multiplier,
            text_font_id=text_font_id,
            text_letter_spacing=text_letter_spacing,
            text_word_spacing=text_word_spacing,
            text_line_spacing=text_line_spacing,
        )


def settings_path() -> Path:
    local_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_data) if local_data else Path.home() / "AppData" / "Local"
    return base / "CMMM Printer Studio" / "settings.json"


def load_settings(path: Path | None = None) -> AppSettings:
    target = path or settings_path()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
        if int(payload.get("schema", -1)) != SETTINGS_SCHEMA:
            return AppSettings()
        raw = payload.get("settings", {})
        return AppSettings(
            output_format=str(raw.get("output_format", "V3")),
            printer_design=str(
                raw.get("printer_design", DEFAULT_PRINTER_DESIGN)
            ),
            printer_optimization=str(
                raw.get(
                    "printer_optimization",
                    DEFAULT_PRINTER_OPTIMIZATION,
                )
            ),
            merge_empty_structure_gaps=raw.get(
                "merge_empty_structure_gaps",
                DEFAULT_MERGE_EMPTY_STRUCTURE_GAPS,
            ),
            selection_when_pen=str(
                raw.get("selection_when_pen", SELECTION_CLEAR)
            ),
            pan_pixels=int(raw.get("pan_pixels", 48)),
            fast_pan_multiplier=int(raw.get("fast_pan_multiplier", 4)),
            text_font_id=str(
                raw.get("text_font_id", DEFAULT_TEXT_FONT)
            ),
            text_letter_spacing=int(
                raw.get(
                    "text_letter_spacing",
                    DEFAULT_TEXT_LETTER_SPACING,
                )
            ),
            text_word_spacing=int(
                raw.get("text_word_spacing", DEFAULT_TEXT_WORD_SPACING)
            ),
            text_line_spacing=int(
                raw.get("text_line_spacing", DEFAULT_TEXT_LINE_SPACING)
            ),
        ).validated()
    except (FileNotFoundError, OSError, TypeError, ValueError, json.JSONDecodeError):
        return AppSettings()


def save_settings(
    settings: AppSettings,
    path: Path | None = None,
) -> AppSettings:
    validated = settings.validated()
    target = path or settings_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": "CMMM Printer Studio settings",
        "schema": SETTINGS_SCHEMA,
        "settings": asdict(validated),
    }
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=target.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, target)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise
    return validated
