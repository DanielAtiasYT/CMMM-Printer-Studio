from __future__ import annotations

import json
import msvcrt
import os
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable, Iterator


SCHEMATICS_FORMAT = "CMMM Printer Studio schematics"
SCHEMATICS_SCHEMA = 1
MAX_SCHEMATIC_NAME_LENGTH = 80
MAX_SCHEMATIC_DIMENSION = 1_000_000
MAX_SCHEMATIC_PIXELS = 1_000_000
MAX_SCHEMATICS = 10_000
MAX_LIBRARY_PIXELS = 5_000_000
MAX_LIBRARY_FILE_BYTES = 64 * 1024 * 1024
LIBRARY_LOCK_TIMEOUT_SECONDS = 3.0


class SchematicValidationError(ValueError):
    """A schematic or schematic library contains invalid data."""


class DuplicateSchematicNameError(SchematicValidationError):
    """A schematic name is already present in the library."""


def normalize_schematic_name(value: str) -> str:
    name = str(value).strip()
    if not name:
        raise SchematicValidationError("Schematic names cannot be empty.")
    if len(name) > MAX_SCHEMATIC_NAME_LENGTH:
        raise SchematicValidationError(
            f"Schematic names can have at most {MAX_SCHEMATIC_NAME_LENGTH} characters."
        )
    if any(ord(character) < 32 or ord(character) == 127 for character in name):
        raise SchematicValidationError(
            "Schematic names cannot contain line breaks or control characters."
        )
    return name


@dataclass(frozen=True, slots=True)
class Schematic:
    name: str
    width: int
    height: int
    pixels: tuple[tuple[int, int], ...]

    def __post_init__(self) -> None:
        name = normalize_schematic_name(self.name)
        width = _strict_int(self.width, "width")
        height = _strict_int(self.height, "height")
        if not 1 <= width <= MAX_SCHEMATIC_DIMENSION:
            raise SchematicValidationError(
                f"Schematic width must be between 1 and {MAX_SCHEMATIC_DIMENSION:,}."
            )
        if not 1 <= height <= MAX_SCHEMATIC_DIMENSION:
            raise SchematicValidationError(
                f"Schematic height must be between 1 and {MAX_SCHEMATIC_DIMENSION:,}."
            )

        normalized: set[tuple[int, int]] = set()
        for raw_pixel in self.pixels:
            if not isinstance(raw_pixel, (tuple, list)) or len(raw_pixel) != 2:
                raise SchematicValidationError(
                    "Each schematic pixel must contain an x and y coordinate."
                )
            x = _strict_int(raw_pixel[0], "pixel x")
            y = _strict_int(raw_pixel[1], "pixel y")
            if x < 0 or y < 0 or x >= width or y >= height:
                raise SchematicValidationError(
                    "Schematic pixels must stay inside the saved frame."
                )
            normalized.add((x, y))
            if len(normalized) > MAX_SCHEMATIC_PIXELS:
                raise SchematicValidationError(
                    f"A schematic can contain at most {MAX_SCHEMATIC_PIXELS:,} blocks."
                )
        if not normalized:
            raise SchematicValidationError(
                "A schematic must contain at least one block."
            )

        object.__setattr__(self, "name", name)
        object.__setattr__(self, "width", width)
        object.__setattr__(self, "height", height)
        object.__setattr__(self, "pixels", tuple(sorted(normalized)))

    @property
    def block_count(self) -> int:
        return len(self.pixels)


def schematics_path() -> Path:
    local_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_data) if local_data else Path.home() / "AppData" / "Local"
    return base / "CMMM Printer Studio" / "schematics.json"


def load_schematics(path: Path | None = None) -> tuple[Schematic, ...]:
    """Load a valid library without hiding damage to an existing file."""

    target = path or schematics_path()
    try:
        file_size = target.stat().st_size
    except FileNotFoundError:
        return ()
    if file_size > MAX_LIBRARY_FILE_BYTES:
        raise SchematicValidationError(
            "The schematics library is too large to open safely."
        )
    try:
        serialized = target.read_bytes()
        if len(serialized) > MAX_LIBRARY_FILE_BYTES:
            raise SchematicValidationError(
                "The schematics library is too large to open safely."
            )
        payload = json.loads(serialized.decode("utf-8"))
    except FileNotFoundError:
        # An atomic replacement can briefly race the initial stat. Treat a
        # genuinely missing library the same as a first launch.
        return ()
    except UnicodeError as error:
        raise SchematicValidationError(
            "The schematics library is not valid UTF-8 text."
        ) from error
    except SchematicValidationError:
        raise
    except (ValueError, RecursionError, OverflowError, MemoryError) as error:
        raise SchematicValidationError(
            "The schematics library contains damaged JSON data."
        ) from error

    if not isinstance(payload, dict):
        raise SchematicValidationError(
            "The schematics library does not contain a valid object."
        )
    if payload.get("format") != SCHEMATICS_FORMAT:
        raise SchematicValidationError(
            "This file is not a CMMM Printer Studio schematics library."
        )
    schema = _strict_int(payload.get("schema"), "schema")
    if schema != SCHEMATICS_SCHEMA:
        raise SchematicValidationError(
            f"Unsupported schematics library schema: {schema}."
        )
    raw_schematics = payload.get("schematics")
    if not isinstance(raw_schematics, list):
        raise SchematicValidationError(
            "The schematics library is missing its item list."
        )
    if len(raw_schematics) > MAX_SCHEMATICS:
        raise SchematicValidationError(
            f"The library contains more than {MAX_SCHEMATICS:,} schematics."
        )

    loaded: list[Schematic] = []
    used_names: set[str] = set()
    remaining_pixel_budget = MAX_LIBRARY_PIXELS
    for index, raw_schematic in enumerate(raw_schematics, start=1):
        try:
            schematic = _decode_schematic(
                raw_schematic,
                pixel_budget=remaining_pixel_budget,
            )
        except (TypeError, ValueError, SchematicValidationError) as error:
            raise SchematicValidationError(
                f"Schematic entry {index} is invalid: {error}"
            ) from error
        folded_name = schematic.name.casefold()
        if folded_name in used_names:
            raise DuplicateSchematicNameError(
                f'The library contains more than one "{schematic.name}" schematic.'
            )
        used_names.add(folded_name)
        loaded.append(schematic)
        remaining_pixel_budget -= schematic.block_count
    return _sorted_schematics(loaded)


def save_schematics(
    schematics: Iterable[Schematic],
    path: Path | None = None,
) -> tuple[Schematic, ...]:
    """Atomically save a validated, deterministically ordered library."""

    normalized = _validated_library(schematics)
    target = path or schematics_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        payload = {
            "format": SCHEMATICS_FORMAT,
            "schema": SCHEMATICS_SCHEMA,
            "author": "DanielAtias",
            "schematics": [_encode_schematic(item) for item in normalized],
        }
        serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        serialized_bytes = serialized.encode("utf-8")
    except MemoryError as error:
        raise SchematicValidationError(
            "The schematics library is too large to prepare safely."
        ) from error
    if len(serialized_bytes) > MAX_LIBRARY_FILE_BYTES:
        raise SchematicValidationError(
            "The schematics library is too large to save safely."
        )
    del serialized
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=target.parent,
        text=False,
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(serialized_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, target)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise
    return normalized


def upsert_schematic(
    schematics: Iterable[Schematic],
    schematic: Schematic,
    *,
    replace_existing: bool = False,
) -> tuple[Schematic, ...]:
    """Add a schematic, optionally replacing a case-insensitive name match."""

    existing = list(_validated_library(schematics))
    matching = [
        index
        for index, item in enumerate(existing)
        if item.name.casefold() == schematic.name.casefold()
    ]
    if matching and not replace_existing:
        raise DuplicateSchematicNameError(
            f'A schematic named "{schematic.name}" already exists.'
        )
    if matching:
        existing[matching[0]] = schematic
    else:
        if len(existing) >= MAX_SCHEMATICS:
            raise SchematicValidationError(
                f"The library can contain at most {MAX_SCHEMATICS:,} schematics."
            )
        existing.append(schematic)
    return _validated_library(existing)


def update_schematic_library(
    schematic: Schematic,
    *,
    replace_existing: bool = False,
    path: Path | None = None,
) -> tuple[Schematic, ...]:
    """Lock, reload, merge, and atomically save one library mutation."""

    target = path or schematics_path()
    with _library_lock(target):
        updated = upsert_schematic(
            load_schematics(target),
            schematic,
            replace_existing=replace_existing,
        )
        return save_schematics(updated, target)


def _strict_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SchematicValidationError(f"Schematic {label} must be a whole number.")
    return value


def _sorted_schematics(
    schematics: Iterable[Schematic],
) -> tuple[Schematic, ...]:
    return tuple(sorted(schematics, key=lambda item: (item.name.casefold(), item.name)))


def _validated_library(
    schematics: Iterable[Schematic],
) -> tuple[Schematic, ...]:
    items = tuple(schematics)
    if len(items) > MAX_SCHEMATICS:
        raise SchematicValidationError(
            f"The library can contain at most {MAX_SCHEMATICS:,} schematics."
        )
    used_names: set[str] = set()
    total_pixels = 0
    for item in items:
        if not isinstance(item, Schematic):
            raise SchematicValidationError(
                "The schematic library contains an unsupported item."
            )
        folded_name = item.name.casefold()
        if folded_name in used_names:
            raise DuplicateSchematicNameError(
                f'A schematic named "{item.name}" already exists.'
            )
        used_names.add(folded_name)
        total_pixels += item.block_count
        if total_pixels > MAX_LIBRARY_PIXELS:
            raise SchematicValidationError(
                f"The library can contain at most {MAX_LIBRARY_PIXELS:,} blocks."
            )
    return _sorted_schematics(items)


def _encode_schematic(schematic: Schematic) -> dict[str, object]:
    grouped: dict[int, list[int]] = {}
    for x, y in schematic.pixels:
        grouped.setdefault(y, []).append(x)
    rows: list[dict[str, object]] = []
    for y, xs in sorted(grouped.items()):
        sorted_xs = sorted(xs)
        runs: list[list[int]] = []
        start = previous = sorted_xs[0]
        for x in sorted_xs[1:]:
            if x == previous + 1:
                previous = x
                continue
            runs.append([start, previous - start + 1])
            start = previous = x
        runs.append([start, previous - start + 1])
        rows.append({"y": y, "runs": runs})
    return {
        "name": schematic.name,
        "width": schematic.width,
        "height": schematic.height,
        "rows": rows,
    }


def _decode_schematic(
    raw: object,
    *,
    pixel_budget: int = MAX_LIBRARY_PIXELS,
) -> Schematic:
    if not isinstance(raw, dict):
        raise SchematicValidationError("A schematic entry must be an object.")
    name = normalize_schematic_name(raw.get("name", ""))
    width = _strict_int(raw.get("width"), "width")
    height = _strict_int(raw.get("height"), "height")
    if not 1 <= width <= MAX_SCHEMATIC_DIMENSION:
        raise SchematicValidationError("Schematic width is outside the supported range.")
    if not 1 <= height <= MAX_SCHEMATIC_DIMENSION:
        raise SchematicValidationError("Schematic height is outside the supported range.")
    raw_rows = raw.get("rows")
    if not isinstance(raw_rows, list):
        raise SchematicValidationError("Schematic rows must be a list.")

    parsed_runs: list[tuple[int, int, int]] = []
    intervals_by_row: dict[int, list[tuple[int, int]]] = {}
    decoded_pixel_count = 0
    for raw_row in raw_rows:
        if not isinstance(raw_row, dict):
            raise SchematicValidationError("Each schematic row must be an object.")
        y = _strict_int(raw_row.get("y"), "row y")
        if y < 0 or y >= height:
            raise SchematicValidationError("A schematic row is outside its frame.")
        raw_runs = raw_row.get("runs")
        if not isinstance(raw_runs, list):
            raise SchematicValidationError("Schematic row runs must be a list.")
        for raw_run in raw_runs:
            if not isinstance(raw_run, list) or len(raw_run) != 2:
                raise SchematicValidationError(
                    "Each schematic row run must be [start, length]."
                )
            start = _strict_int(raw_run[0], "run start")
            length = _strict_int(raw_run[1], "run length")
            if start < 0 or length <= 0 or start + length > width:
                raise SchematicValidationError(
                    "A schematic row run is outside its frame."
                )
            decoded_pixel_count += length
            if decoded_pixel_count > MAX_SCHEMATIC_PIXELS:
                raise SchematicValidationError(
                    "A schematic contains too many blocks."
                )
            if decoded_pixel_count > pixel_budget:
                raise SchematicValidationError(
                    "The schematics library contains too many decoded blocks."
                )
            parsed_runs.append((y, start, length))
            intervals_by_row.setdefault(y, []).append((start, start + length))

    for intervals in intervals_by_row.values():
        previous_end = -1
        for start, end in sorted(intervals):
            if start < previous_end:
                raise SchematicValidationError(
                    "A schematic contains overlapping row runs."
                )
            previous_end = end

    pixels = tuple(
        (x, y)
        for y, start, length in parsed_runs
        for x in range(start, start + length)
    )
    return Schematic(name=name, width=width, height=height, pixels=tuple(pixels))


@contextmanager
def _library_lock(target: Path) -> Iterator[None]:
    """Hold a Windows byte-range lock that releases automatically on exit."""

    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(f".{target.name}.lock")
    handle: BinaryIO = lock_path.open("a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + LIBRARY_LOCK_TIMEOUT_SECONDS
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise OSError(
                        "The schematics library is busy in another app window. "
                        "Try saving again."
                    ) from error
                time.sleep(0.05)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        handle.close()


__all__ = [
    "DuplicateSchematicNameError",
    "Schematic",
    "SchematicValidationError",
    "load_schematics",
    "normalize_schematic_name",
    "save_schematics",
    "schematics_path",
    "update_schematic_library",
    "upsert_schematic",
]
