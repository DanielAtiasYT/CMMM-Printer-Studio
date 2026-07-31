"""Generate the Windows icon for CMMM Printer Studio.

Created by DanielAtias.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ASSET_DIRECTORY = PROJECT_ROOT / "assets"
ICON_PATH = ASSET_DIRECTORY / "cmmm_printer_studio.ico"
PREVIEW_PATH = ASSET_DIRECTORY / "cmmm_printer_studio_icon.png"

CANVAS_SIZE = 1024
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)

BACKGROUND = "#0D1117"
PANEL = "#171D25"
PANEL_EDGE = "#314052"
CYAN = "#54D8FF"
CYAN_DARK = "#1C829F"
YELLOW = "#FFD84A"
YELLOW_DARK = "#A9820D"
WHITE = "#F4F8FC"


def rounded_rectangle(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    radius: int,
    *,
    fill: str,
    outline: str | None = None,
    width: int = 1,
) -> None:
    draw.rounded_rectangle(
        box,
        radius=radius,
        fill=fill,
        outline=outline,
        width=width,
    )


def build_master_icon() -> Image.Image:
    image = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    outer = (48, 48, 976, 976)
    rounded_rectangle(
        draw,
        outer,
        190,
        fill=BACKGROUND,
        outline=PANEL_EDGE,
        width=28,
    )

    panel = (154, 154, 870, 870)
    rounded_rectangle(
        draw,
        panel,
        92,
        fill=PANEL,
        outline=CYAN_DARK,
        width=20,
    )

    cell_size = 112
    gap = 24
    grid_left = 220
    grid_top = 220
    pattern = (
        (1, 1, 1, 0),
        (1, 0, 0, 0),
        (1, 0, 1, 1),
        (1, 1, 1, 0),
    )

    for row, values in enumerate(pattern):
        for column, occupied in enumerate(values):
            left = grid_left + column * (cell_size + gap)
            top = grid_top + row * (cell_size + gap)
            box = (left, top, left + cell_size, top + cell_size)
            if occupied:
                rounded_rectangle(
                    draw,
                    box,
                    22,
                    fill=CYAN,
                    outline=WHITE,
                    width=8,
                )
            else:
                rounded_rectangle(
                    draw,
                    box,
                    22,
                    fill=BACKGROUND,
                    outline="#344352",
                    width=8,
                )

    boundary_left = grid_left - 42
    boundary_top = grid_top - 42
    boundary_right = grid_left + 4 * (cell_size + gap) + 70
    boundary_bottom = grid_top + 4 * (cell_size + gap) - gap + 42
    draw.rounded_rectangle(
        (boundary_left, boundary_top, boundary_right, boundary_bottom),
        radius=55,
        outline=YELLOW_DARK,
        width=38,
    )
    draw.rounded_rectangle(
        (
            boundary_left + 8,
            boundary_top + 8,
            boundary_right - 8,
            boundary_bottom - 8,
        ),
        radius=47,
        outline=YELLOW,
        width=18,
    )

    marker_center_x = boundary_right
    marker_center_y = (boundary_top + boundary_bottom) // 2
    draw.polygon(
        (
            (marker_center_x + 74, marker_center_y),
            (marker_center_x + 8, marker_center_y - 54),
            (marker_center_x + 8, marker_center_y + 54),
        ),
        fill=YELLOW,
    )

    return image


def main() -> None:
    ASSET_DIRECTORY.mkdir(parents=True, exist_ok=True)
    image = build_master_icon()
    image.save(PREVIEW_PATH, format="PNG", optimize=True)
    image.save(
        ICON_PATH,
        format="ICO",
        sizes=[(size, size) for size in ICON_SIZES],
        bitmap_format="bmp",
    )
    print(f"Wrote {ICON_PATH}")
    print(f"Wrote {PREVIEW_PATH}")


if __name__ == "__main__":
    main()
