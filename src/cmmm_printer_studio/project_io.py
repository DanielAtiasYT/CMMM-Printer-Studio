from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .model import SparseBitmap


PROJECT_SCHEMA = 1
PROJECT_EXTENSION = ".cmmmps"
LEGACY_PROJECT_EXTENSION = ".cmmmprinter"


@dataclass(slots=True)
class ProjectData:
    bitmap: SparseBitmap
    reset_blocks: int
    pan_x: float = 0.0
    pan_y: float = 0.0
    zoom: float = 24.0


def save_project(path: Path, project: ProjectData) -> None:
    payload = {
        "format": "CMMM Printer Studio",
        "schema": PROJECT_SCHEMA,
        "author": "DanielAtias",
        "drawing": {"rows": project.bitmap.to_row_runs()},
        "printer": {"reset_blocks": project.reset_blocks},
        "view": {
            "pan_x": project.pan_x,
            "pan_y": project.pan_y,
            "zoom": project.zoom,
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def load_project(path: Path) -> ProjectData:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("format") != "CMMM Printer Studio":
        raise ValueError("This is not a CMMM Printer Studio project.")
    if int(payload.get("schema", -1)) != PROJECT_SCHEMA:
        raise ValueError(
            f"Unsupported project schema: {payload.get('schema')!r}"
        )
    drawing = payload.get("drawing")
    if not isinstance(drawing, dict):
        raise ValueError("The project is missing its drawing data.")
    bitmap = SparseBitmap.from_row_runs(drawing.get("rows", []))
    printer = payload.get("printer", {})
    reset_blocks = int(printer.get("reset_blocks", 2))
    if reset_blocks < 0:
        raise ValueError("Reset blocks cannot be negative.")
    view = payload.get("view", {})
    zoom = min(80.0, max(0.2, float(view.get("zoom", 24.0))))
    return ProjectData(
        bitmap=bitmap,
        reset_blocks=reset_blocks,
        pan_x=float(view.get("pan_x", 0.0)),
        pan_y=float(view.get("pan_y", 0.0)),
        zoom=zoom,
    )
