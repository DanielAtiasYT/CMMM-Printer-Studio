from __future__ import annotations

import math
import tkinter as tk
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .cmmm_sprites import (
    ExactCmmmSpritePackError,
    load_exact_cmmm_sprite_pack,
)
from .model import (
    CHUNK_SIZE,
    Bounds,
    PixelCommand,
    SparseBitmap,
    bresenham,
)


@dataclass(frozen=True, slots=True)
class SelectionClipboard:
    width: int
    height: int
    pixels: tuple[tuple[int, int], ...]

    def transformed(self, operation: str) -> "SelectionClipboard":
        """Return this full selection frame after one geometric transform."""
        if operation == "rotate_left":
            width, height = self.height, self.width
            pixels = (
                (y, self.width - 1 - x)
                for x, y in self.pixels
            )
        elif operation == "rotate_right":
            width, height = self.height, self.width
            pixels = (
                (self.height - 1 - y, x)
                for x, y in self.pixels
            )
        elif operation in {"flip_left", "flip_right"}:
            width, height = self.width, self.height
            pixels = (
                (self.width - 1 - x, y)
                for x, y in self.pixels
            )
        else:
            raise ValueError(f"unknown selection transform: {operation}")
        return SelectionClipboard(
            width=width,
            height=height,
            pixels=tuple(sorted(pixels)),
        )


class InfiniteCanvas(tk.Canvas):
    BACKGROUND = "#11161D"
    GRID_MINOR = "#202832"
    GRID_MAJOR = "#33404D"
    PIXEL = "#54D8FF"
    PIXEL_EDGE = "#A7EEFF"
    YELLOW = "#FFD84A"
    RESET_GREEN = "#79E39B"
    SELECTION = "#FF8CE8"
    MAX_MOVER_SPRITE_CACHE_ITEMS = 32
    MAX_DETAILED_CELL_ITEMS = 16_000

    def __init__(
        self,
        master: tk.Misc,
        bitmap: SparseBitmap,
        *,
        reset_blocks: Callable[[], int],
        on_command: Callable[[PixelCommand], None],
        on_cursor: Callable[[int, int], None],
        on_view_changed: Callable[[], None],
        on_selection_changed: Callable[[], None],
    ) -> None:
        super().__init__(
            master,
            background=self.BACKGROUND,
            highlightthickness=1,
            highlightbackground="#344252",
            highlightcolor=self.YELLOW,
            cursor="crosshair",
            takefocus=True,
        )
        self.bitmap = bitmap
        self._reset_blocks = reset_blocks
        self._on_command = on_command
        self._on_cursor = on_cursor
        self._on_view_changed = on_view_changed
        self._on_selection_changed = on_selection_changed

        self.zoom = 24.0
        self.pan_x = 300.0
        self.pan_y = 220.0
        self.tool = "draw"
        self.keyboard_cursor = (0, 0)
        self.selection: Bounds | None = None
        self.selection_visible = True
        self._selection_anchor: tuple[int, int] | None = None
        self._selection_clipboard: SelectionClipboard | None = None
        self._placement_payload: SelectionClipboard | None = None
        self._placement_mode: str | None = None
        self._placement_target: tuple[int, int] | None = None
        self._placement_offset = (0, 0)
        self._move_source_pixels: frozenset[tuple[int, int]] = frozenset()
        self._move_source_chunk_masks: dict[tuple[int, int], int] = {}

        self._render_pending = False
        self._initialized = False
        self._space_down = False
        self._panning = False
        self._pan_anchor = (0, 0)
        self._pan_origin = (0.0, 0.0)
        self._stroke_value = True
        self._stroke_before: dict[tuple[int, int], bool] = {}
        self._stroke_after: dict[tuple[int, int], bool] = {}
        self._last_cell: tuple[int, int] | None = None
        self._mover_sprite_source: tk.PhotoImage | None = None
        self._mover_sprite_cache: OrderedDict[int, tk.PhotoImage] = OrderedDict()
        self._load_exact_mover_sprite()

        self.bind("<Configure>", self._on_configure)
        self.bind("<ButtonPress-1>", self._on_left_press)
        self.bind("<B1-Motion>", self._on_left_drag)
        self.bind("<ButtonRelease-1>", self._on_left_release)
        self.bind("<ButtonPress-3>", self._on_right_press)
        self.bind("<B3-Motion>", self._on_right_drag)
        self.bind("<ButtonRelease-3>", self._on_right_release)
        self.bind("<ButtonPress-2>", self._on_middle_press)
        self.bind("<B2-Motion>", self._on_middle_drag)
        self.bind("<ButtonRelease-2>", self._on_middle_release)
        self.bind("<MouseWheel>", self._on_mouse_wheel)
        self.bind("<Motion>", self._on_motion)
        self.bind("<KeyPress-space>", self._on_space_press)
        self.bind("<KeyRelease-space>", self._on_space_release)
        self.bind("<KeyPress-Up>", lambda event: self._move_keyboard(0, -1))
        self.bind("<KeyPress-Down>", lambda event: self._move_keyboard(0, 1))
        self.bind("<KeyPress-Left>", lambda event: self._move_keyboard(-1, 0))
        self.bind("<KeyPress-Right>", lambda event: self._move_keyboard(1, 0))
        self.bind("<KeyPress-Return>", self._keyboard_apply)
        self.bind("<KeyPress-Delete>", self._keyboard_erase)
        self.bind("<KeyPress-BackSpace>", self._keyboard_erase)
        self.bind("<KeyPress-Escape>", self._cancel_selection_action)

    def _load_exact_mover_sprite(self) -> None:
        """Load CMMM's original right-facing Mover from the user's game."""

        self._mover_sprite_source = None
        self._mover_sprite_cache.clear()
        try:
            pack = load_exact_cmmm_sprite_pack()
            source = tk.PhotoImage(master=self, file=str(pack.path_for(3)))
            if (source.width(), source.height()) != (16, 16):
                raise tk.TclError("CMMM mover.png did not load as a 16 x 16 image")
        except (ExactCmmmSpritePackError, OSError, tk.TclError):
            # The editor stays usable before CMMM has created its Default pack.
            # In that case the existing blue square remains as a clear fallback.
            return
        self._mover_sprite_source = source

    def _scaled_mover_sprite(self) -> tk.PhotoImage | None:
        """Return a cached nearest-neighbour Mover at the current cell size."""

        source = self._mover_sprite_source
        if source is None:
            return None
        size = max(1, int(round(self.zoom)))
        cached = self._mover_sprite_cache.get(size)
        if cached is not None:
            self._mover_sprite_cache.move_to_end(size)
            return cached
        scaled = source.zoom(size, size).subsample(16, 16)
        self._mover_sprite_cache[size] = scaled
        if len(self._mover_sprite_cache) > self.MAX_MOVER_SPRITE_CACHE_ITEMS:
            self._mover_sprite_cache.popitem(last=False)
        return scaled

    def _draw_exact_mover(
        self,
        x: int,
        y: int,
        *,
        tags: tuple[str, ...],
    ) -> bool:
        """Draw one exact right-facing Mover and report if it was available."""

        image = self._scaled_mover_sprite()
        if image is None:
            return False
        left, top = self.world_to_screen(x, y)
        right, bottom = self.world_to_screen(x + 1, y + 1)
        self.create_image(
            (left + right) / 2,
            (top + bottom) / 2,
            image=image,
            tags=tags,
        )
        return True

    def set_bitmap(self, bitmap: SparseBitmap) -> None:
        self.bitmap = bitmap
        self.clear_selection(clear_clipboard=True)
        self.schedule_render()

    def set_tool(self, tool: str) -> None:
        if tool not in {"draw", "select", "erase", "pan"}:
            raise ValueError(f"unknown canvas tool: {tool}")
        self.cancel_transient(notify=False)
        self.tool = tool
        self._restore_tool_cursor()
        self._notify_selection_changed()

    def _restore_tool_cursor(self) -> None:
        self.configure(
            cursor={
                "draw": "crosshair",
                "select": "tcross",
                "erase": "dotbox",
                "pan": "fleur",
            }[self.tool]
        )

    def cancel_transient(self, *, notify: bool = True) -> None:
        for (x, y), original in self._stroke_before.items():
            self.bitmap.set(x, y, original)
        self._selection_anchor = None
        self._last_cell = None
        self._stroke_before = {}
        self._stroke_after = {}
        self._cancel_placement(notify=False)
        self.schedule_render()
        if notify:
            self._notify_selection_changed()

    @property
    def clipboard_available(self) -> bool:
        return bool(
            self._selection_clipboard is not None
            and self._selection_clipboard.pixels
        )

    @property
    def selection_clipboard(self) -> SelectionClipboard | None:
        return self._selection_clipboard

    @property
    def placement_mode(self) -> str | None:
        return self._placement_mode

    @property
    def placement_target(self) -> tuple[int, int] | None:
        return self._placement_target

    @property
    def placement_dimensions(self) -> tuple[int, int] | None:
        payload = self._placement_payload
        if self._placement_mode is None or payload is None:
            return None
        return payload.width, payload.height

    def selection_pixel_count(self) -> int:
        if self.selection is None:
            return 0
        return sum(1 for _pixel in self.bitmap.iter_pixels(self.selection))

    def set_selection_visible(self, visible: bool) -> None:
        self.selection_visible = visible
        if not visible:
            self._cancel_placement()
        self.schedule_render()
        self._notify_selection_changed()

    def clear_selection(self, *, clear_clipboard: bool = False) -> None:
        self.selection = None
        self._selection_anchor = None
        self.selection_visible = True
        self._cancel_placement(notify=False)
        if clear_clipboard:
            self._selection_clipboard = None
        self.schedule_render()
        self._notify_selection_changed()

    def copy_selection(self) -> int:
        selection = self.selection
        if selection is None:
            return 0
        pixels = tuple(
            (x - selection.min_x, y - selection.min_y)
            for x, y in self.bitmap.iter_pixels(selection)
        )
        self._selection_clipboard = SelectionClipboard(
            width=selection.width,
            height=selection.height,
            pixels=pixels,
        )
        self._notify_selection_changed()
        return len(pixels)

    def load_selection_clipboard(
        self,
        width: int,
        height: int,
        pixels: tuple[tuple[int, int], ...],
    ) -> int:
        if width <= 0 or height <= 0:
            raise ValueError("clipboard dimensions must be positive")
        normalized = tuple(sorted(set(pixels)))
        if any(
            x < 0 or y < 0 or x >= width or y >= height
            for x, y in normalized
        ):
            raise ValueError("clipboard pixels must be inside its dimensions")
        self.selection = None
        self._selection_anchor = None
        self.selection_visible = True
        self._cancel_placement(notify=False)
        self._selection_clipboard = (
            SelectionClipboard(width, height, normalized)
            if normalized
            else None
        )
        self.schedule_render()
        self._notify_selection_changed()
        return len(normalized)

    def begin_paste(self) -> bool:
        payload = self._selection_clipboard
        if payload is None or not payload.pixels:
            return False
        self._placement_mode = "paste"
        self._placement_payload = payload
        self._placement_target = self.keyboard_cursor
        self._placement_offset = (0, 0)
        self._set_move_source_pixels(())
        self.selection_visible = True
        self.focus_set()
        self.schedule_render()
        self._notify_selection_changed()
        return True

    def begin_move(self) -> bool:
        selection = self.selection
        if selection is None:
            return False
        source_pixels = frozenset(self.bitmap.iter_pixels(selection))
        if not source_pixels:
            return False
        payload = SelectionClipboard(
            width=selection.width,
            height=selection.height,
            pixels=tuple(
                (x - selection.min_x, y - selection.min_y)
                for x, y in source_pixels
            ),
        )
        self._placement_mode = "move"
        self._placement_payload = payload
        self._placement_target = (selection.min_x, selection.min_y)
        self._placement_offset = (0, 0)
        self.keyboard_cursor = self._placement_target
        self._on_cursor(*self.keyboard_cursor)
        self._set_move_source_pixels(source_pixels)
        self.selection_visible = True
        self.focus_set()
        self.schedule_render()
        self._notify_selection_changed()
        return True

    def transform_selection(self, operation: str) -> bool:
        """Transform the active selection or the currently armed placement."""
        if operation not in {
            "rotate_left",
            "rotate_right",
            "flip_left",
            "flip_right",
        }:
            raise ValueError(f"unknown selection transform: {operation}")
        if self._selection_anchor is not None:
            return False

        payload = self._placement_payload
        target = self._placement_target
        if self._placement_mode is not None:
            if payload is None or target is None or not payload.pixels:
                return False
            transformed = payload.transformed(operation)
            target_dx = 0
            if operation == "flip_left":
                target_dx = -payload.width
            elif operation == "flip_right":
                target_dx = payload.width
            self._placement_payload = transformed
            self._placement_target = (target[0] + target_dx, target[1])
            self._placement_offset = (
                self._placement_offset[0] + target_dx,
                self._placement_offset[1],
            )
            self.schedule_render()
            self._notify_selection_changed()
            return True

        selection = self.selection
        if self.tool != "select" or selection is None:
            return False
        source_pixels = frozenset(self.bitmap.iter_pixels(selection))
        if not source_pixels:
            return False
        source = SelectionClipboard(
            width=selection.width,
            height=selection.height,
            pixels=tuple(
                sorted(
                    (x - selection.min_x, y - selection.min_y)
                    for x, y in source_pixels
                )
            ),
        )
        transformed = source.transformed(operation)
        target_x = selection.min_x
        if operation == "flip_left":
            target_x -= source.width
        elif operation == "flip_right":
            target_x += source.width
        target = (target_x, selection.min_y)
        target_pixels = frozenset(
            (target[0] + x, target[1] + y)
            for x, y in transformed.pixels
        )

        desired = {coordinate: False for coordinate in source_pixels}
        desired.update({coordinate: True for coordinate in target_pixels})
        before: dict[tuple[int, int], bool] = {}
        after: dict[tuple[int, int], bool] = {}
        for coordinate, value in desired.items():
            old = self.bitmap.has(*coordinate)
            if old == value:
                continue
            before[coordinate] = old
            after[coordinate] = value
            self.bitmap.set(*coordinate, value)

        labels = {
            "rotate_left": "Rotate selection left",
            "rotate_right": "Rotate selection right",
            "flip_left": "Flip selection left",
            "flip_right": "Flip selection right",
        }
        self.selection = Bounds(
            target[0],
            target[1],
            target[0] + transformed.width - 1,
            target[1] + transformed.height - 1,
        )
        self.selection_visible = True
        if after:
            self._on_command(PixelCommand(labels[operation], before, after))
        self.schedule_render()
        self._notify_selection_changed()
        return True

    def delete_selection(self) -> int:
        selection = self.selection
        if selection is None:
            return 0
        selected_pixels = tuple(self.bitmap.iter_pixels(selection))
        if not selected_pixels:
            self.clear_selection()
            return 0
        before = {coordinate: True for coordinate in selected_pixels}
        after = {coordinate: False for coordinate in selected_pixels}
        for x, y in selected_pixels:
            self.bitmap.set(x, y, False)
        self._on_command(PixelCommand("Delete selection", before, after))
        self.clear_selection()
        return len(selected_pixels)

    def pan_view(
        self,
        camera_dx: float,
        camera_dy: float,
        *,
        pixels: float,
    ) -> None:
        self.pan_x -= camera_dx * pixels
        self.pan_y -= camera_dy * pixels
        self.schedule_render()
        self._on_view_changed()

    def _notify_selection_changed(self) -> None:
        self._on_selection_changed()

    def _set_move_source_pixels(
        self,
        pixels: Iterable[tuple[int, int]],
    ) -> None:
        """Retain move sources plus chunk masks used by zoomed-out LOD."""

        source_pixels = frozenset(pixels)
        chunk_masks: dict[tuple[int, int], int] = {}
        for x, y in source_pixels:
            chunk_x = x // CHUNK_SIZE
            chunk_y = y // CHUNK_SIZE
            local_x = x - chunk_x * CHUNK_SIZE
            local_y = y - chunk_y * CHUNK_SIZE
            bit = local_y * CHUNK_SIZE + local_x
            key = (chunk_x, chunk_y)
            chunk_masks[key] = chunk_masks.get(key, 0) | (1 << bit)
        self._move_source_pixels = source_pixels
        self._move_source_chunk_masks = chunk_masks

    def schedule_render(self) -> None:
        if self._render_pending:
            return
        self._render_pending = True
        self.after_idle(self.render)

    def _on_configure(self, _event: tk.Event) -> None:
        if not self._initialized and self.winfo_width() > 50:
            self.pan_x = self.winfo_width() * 0.42
            self.pan_y = self.winfo_height() * 0.42
            self._initialized = True
        self.schedule_render()

    def world_to_screen(self, x: float, y: float) -> tuple[float, float]:
        return self.pan_x + x * self.zoom, self.pan_y + y * self.zoom

    def screen_to_world(self, x: float, y: float) -> tuple[float, float]:
        return (x - self.pan_x) / self.zoom, (y - self.pan_y) / self.zoom

    def screen_to_cell(self, x: float, y: float) -> tuple[int, int]:
        world_x, world_y = self.screen_to_world(x, y)
        return math.floor(world_x), math.floor(world_y)

    def visible_bounds(self) -> Bounds:
        width = max(1, self.winfo_width())
        height = max(1, self.winfo_height())
        left, top = self.screen_to_cell(0, 0)
        right, bottom = self.screen_to_cell(width, height)
        return Bounds(left - 2, top - 2, right + 2, bottom + 2)

    def render(self) -> None:
        self._render_pending = False
        self.delete("all")
        visible = self.visible_bounds()
        self._draw_grid(visible)
        self._draw_boundary()
        self._draw_pixels(visible)
        if not self.bitmap:
            self._draw_empty_hint()
        self._draw_placement_preview(visible)
        self._draw_selection()
        self._draw_keyboard_cursor()

    def _draw_empty_hint(self) -> None:
        center_x = self.winfo_width() / 2
        center_y = self.winfo_height() / 2
        self.create_text(
            center_x,
            center_y - 12,
            text="DRAW YOUR MESSAGE",
            fill="#DCE8F2",
            font=("Segoe UI Semibold", 17),
        )
        self.create_text(
            center_x,
            center_y + 18,
            text="Left-drag to place Mover blocks  •  Mouse wheel to zoom",
            fill="#8797A7",
            font=("Segoe UI", 10),
        )

    def _draw_grid(self, visible: Bounds) -> None:
        if self.zoom < 7:
            # Axes remain useful when the individual grid is too dense.
            axis_x, _ = self.world_to_screen(0, 0)
            _, axis_y = self.world_to_screen(0, 0)
            self.create_line(
                axis_x,
                0,
                axis_x,
                self.winfo_height(),
                fill=self.GRID_MAJOR,
                width=2,
            )
            self.create_line(
                0,
                axis_y,
                self.winfo_width(),
                axis_y,
                fill=self.GRID_MAJOR,
                width=2,
            )
            return

        for x in range(visible.min_x, visible.max_x + 2):
            screen_x, _ = self.world_to_screen(x, 0)
            color = self.GRID_MAJOR if x % 5 == 0 else self.GRID_MINOR
            self.create_line(
                screen_x,
                0,
                screen_x,
                self.winfo_height(),
                fill=color,
                width=2 if x == 0 else 1,
            )
        for y in range(visible.min_y, visible.max_y + 2):
            _, screen_y = self.world_to_screen(0, y)
            color = self.GRID_MAJOR if y % 5 == 0 else self.GRID_MINOR
            self.create_line(
                0,
                screen_y,
                self.winfo_width(),
                screen_y,
                fill=color,
                width=2 if y == 0 else 1,
            )

    def _draw_pixels(self, visible: Bounds) -> None:
        detailed = self.zoom >= 2.5
        if detailed:
            visible_items = 0
            for chunk_x, chunk_y, mask in self.bitmap.iter_chunks(visible):
                mask &= ~self._move_source_chunk_masks.get(
                    (chunk_x, chunk_y),
                    0,
                )
                visible_items += mask.bit_count()
                if visible_items > self.MAX_DETAILED_CELL_ITEMS:
                    detailed = False
                    break

        if detailed:
            inset = 1 if self.zoom >= 8 else 0
            for x, y in self.bitmap.iter_pixels(visible):
                if (
                    self._placement_mode == "move"
                    and (x, y) in self._move_source_pixels
                ):
                    continue
                if self._draw_exact_mover(
                    x,
                    y,
                    tags=("drawing-pixel", "mover-sprite"),
                ):
                    continue
                left, top = self.world_to_screen(x, y)
                right, bottom = self.world_to_screen(x + 1, y + 1)
                self.create_rectangle(
                    left + inset,
                    top + inset,
                    right - inset,
                    bottom - inset,
                    fill=self.PIXEL,
                    outline=self.PIXEL_EDGE if self.zoom >= 12 else self.PIXEL,
                    width=1,
                    tags=("drawing-pixel", "mover-fallback"),
                )
            return

        # At very low zoom, a chunk summary avoids creating hundreds of
        # thousands of sub-pixel canvas objects.
        for chunk_x, chunk_y, mask in self.bitmap.iter_chunks(visible):
            mask &= ~self._move_source_chunk_masks.get(
                (chunk_x, chunk_y),
                0,
            )
            density = mask.bit_count() / (CHUNK_SIZE * CHUNK_SIZE)
            if density <= 0:
                continue
            left, top = self.world_to_screen(
                chunk_x * CHUNK_SIZE, chunk_y * CHUNK_SIZE
            )
            right, bottom = self.world_to_screen(
                (chunk_x + 1) * CHUNK_SIZE,
                (chunk_y + 1) * CHUNK_SIZE,
            )
            blue = min(255, 90 + int(165 * density))
            color = f"#35{blue:02x}d8"
            self.create_rectangle(
                left,
                top,
                right,
                bottom,
                fill=color,
                outline=self.PIXEL,
                width=1,
                tags=("drawing-lod",),
            )

    def _draw_boundary(self) -> None:
        bounds = self.bitmap.bounds()
        if bounds is None:
            return
        try:
            reset = max(0, self._reset_blocks())
        except (TypeError, ValueError):
            reset = 0

        left, top = self.world_to_screen(bounds.min_x, bounds.min_y)
        drawing_right, bottom = self.world_to_screen(
            bounds.max_x + 1, bounds.max_y + 1
        )
        period_right, _ = self.world_to_screen(
            bounds.max_x + 1 + reset, bounds.max_y + 1
        )

        self.create_rectangle(
            left,
            top,
            drawing_right,
            bottom,
            outline=self.YELLOW,
            width=3,
            tags=("drawing-boundary",),
        )
        if reset > 0:
            self.create_rectangle(
                drawing_right,
                top,
                period_right,
                bottom,
                outline=self.RESET_GREEN,
                width=3,
                tags=("reset-boundary",),
            )
        drawing_width = bounds.width
        print_period = drawing_width + reset
        label = (
            f"PRINT PERIOD  {drawing_width:,} drawing + "
            f"{reset:,} reset = {print_period:,}"
        )
        label_y = top - 20 if top > 26 else top + 18
        label_id = self.create_text(
            left + 8,
            label_y,
            text=label,
            anchor="w",
            fill="#15120A",
            font=("Segoe UI Semibold", 10),
        )
        box = self.bbox(label_id)
        if box is not None:
            background = self.create_rectangle(
                box[0] - 5,
                box[1] - 3,
                box[2] + 5,
                box[3] + 3,
                fill=self.YELLOW,
                outline="#806B12",
            )
            self.tag_lower(background, label_id)

    def _draw_selection(self) -> None:
        selection = self.selection
        if selection is None or not self.selection_visible:
            return
        left, top = self.world_to_screen(selection.min_x, selection.min_y)
        right, bottom = self.world_to_screen(
            selection.max_x + 1,
            selection.max_y + 1,
        )
        self.create_rectangle(
            left,
            top,
            right,
            bottom,
            outline=self.SELECTION,
            width=3,
            tags=("selection-boundary",),
        )
        handle = max(3, min(7, self.zoom / 5))
        for x, y in (
            (left, top),
            (right, top),
            (left, bottom),
            (right, bottom),
        ):
            self.create_rectangle(
                x - handle,
                y - handle,
                x + handle,
                y + handle,
                fill=self.SELECTION,
                outline="#2A1328",
                tags=("selection-handle",),
            )

    def _draw_placement_preview(self, visible: Bounds) -> None:
        payload = self._placement_payload
        target = self._placement_target
        if self._placement_mode is None or payload is None or target is None:
            return
        target_x, target_y = target
        left, top = self.world_to_screen(target_x, target_y)
        right, bottom = self.world_to_screen(
            target_x + payload.width,
            target_y + payload.height,
        )
        self.create_rectangle(
            left,
            top,
            right,
            bottom,
            outline=self.RESET_GREEN,
            width=3,
            tags=("placement-preview",),
        )
        if self.zoom < 4 or len(payload.pixels) > 5000:
            return
        for offset_x, offset_y in payload.pixels:
            x = target_x + offset_x
            y = target_y + offset_y
            if not visible.contains(x, y):
                continue
            if self._draw_exact_mover(
                x,
                y,
                tags=("placement-preview", "placement-mover", "mover-sprite"),
            ):
                continue
            cell_left, cell_top = self.world_to_screen(x, y)
            cell_right, cell_bottom = self.world_to_screen(x + 1, y + 1)
            inset = max(0.5, min(2.0, self.zoom / 8))
            self.create_rectangle(
                cell_left + inset,
                cell_top + inset,
                cell_right - inset,
                cell_bottom - inset,
                fill="#255E3F",
                outline=self.RESET_GREEN,
                width=max(1.0, min(2.0, self.zoom / 4)),
                tags=("placement-preview", "placement-mover", "mover-fallback"),
            )

    def _draw_keyboard_cursor(self) -> None:
        if self.focus_get() is not self:
            return
        x, y = self.keyboard_cursor
        left, top = self.world_to_screen(x, y)
        right, bottom = self.world_to_screen(x + 1, y + 1)
        self.create_rectangle(
            left + 2,
            top + 2,
            right - 2,
            bottom - 2,
            outline="#FFFFFF",
            width=2,
            dash=(3, 2),
        )

    def _on_motion(self, event: tk.Event) -> None:
        x, y = self.screen_to_cell(event.x, event.y)
        self.keyboard_cursor = (x, y)
        if self._placement_mode is not None:
            self._placement_target = (
                x + self._placement_offset[0],
                y + self._placement_offset[1],
            )
        self._on_cursor(x, y)
        if self.focus_get() is self or self._placement_mode is not None:
            self.schedule_render()

    def _begin_selection(self, event: tk.Event) -> None:
        self.focus_set()
        cell = self.screen_to_cell(event.x, event.y)
        self._cancel_placement(notify=False)
        self._selection_anchor = cell
        self.selection = Bounds(cell[0], cell[1], cell[0], cell[1])
        self.selection_visible = True
        self.schedule_render()
        self._notify_selection_changed()

    def _continue_selection(self, event: tk.Event) -> None:
        anchor = self._selection_anchor
        if anchor is None:
            return
        cell = self.screen_to_cell(event.x, event.y)
        self.selection = Bounds(
            min(anchor[0], cell[0]),
            min(anchor[1], cell[1]),
            max(anchor[0], cell[0]),
            max(anchor[1], cell[1]),
        )
        self.schedule_render()
        self._notify_selection_changed()

    def _finish_selection(self) -> None:
        if self._selection_anchor is None:
            return
        self._selection_anchor = None
        self.schedule_render()
        self._notify_selection_changed()

    def _begin_stroke(self, event: tk.Event, value: bool) -> None:
        self.focus_set()
        self._stroke_value = value
        self._stroke_before = {}
        self._stroke_after = {}
        self._last_cell = self.screen_to_cell(event.x, event.y)
        self._apply_stroke_segment(self._last_cell)

    def _apply_stroke_segment(self, cell: tuple[int, int]) -> None:
        start = self._last_cell or cell
        for x, y in bresenham(start, cell):
            old = self.bitmap.has(x, y)
            if old == self._stroke_value:
                continue
            self._stroke_before.setdefault((x, y), old)
            self.bitmap.set(x, y, self._stroke_value)
            self._stroke_after[(x, y)] = self._stroke_value
        self._last_cell = cell
        self.schedule_render()

    def _finish_stroke(self) -> None:
        if self._stroke_after:
            label = "Draw" if self._stroke_value else "Erase"
            self._on_command(
                PixelCommand(
                    label=label,
                    before=self._stroke_before,
                    after=self._stroke_after,
                )
            )
        self._stroke_before = {}
        self._stroke_after = {}
        self._last_cell = None

    def _begin_pan(self, event: tk.Event) -> None:
        if self._placement_mode is None:
            self.cancel_transient()
        self.focus_set()
        self._panning = True
        self._pan_anchor = (event.x, event.y)
        self._pan_origin = (self.pan_x, self.pan_y)
        self.configure(cursor="fleur")

    def _continue_pan(self, event: tk.Event) -> None:
        if not self._panning:
            return
        self.pan_x = self._pan_origin[0] + event.x - self._pan_anchor[0]
        self.pan_y = self._pan_origin[1] + event.y - self._pan_anchor[1]
        self.schedule_render()

    def _finish_pan(self) -> None:
        if self._panning:
            self._panning = False
            self._restore_tool_cursor()
            self._on_view_changed()

    def _on_left_press(self, event: tk.Event) -> None:
        if self.tool == "pan" or self._space_down:
            self._begin_pan(event)
        elif self._placement_mode is not None:
            self.focus_set()
            self.keyboard_cursor = self.screen_to_cell(event.x, event.y)
            self._placement_target = (
                self.keyboard_cursor[0] + self._placement_offset[0],
                self.keyboard_cursor[1] + self._placement_offset[1],
            )
            self._commit_placement(self._placement_target)
        elif self.tool == "select":
            self._begin_selection(event)
        else:
            self._begin_stroke(event, self.tool == "draw")

    def _on_left_drag(self, event: tk.Event) -> None:
        if self._panning:
            self._continue_pan(event)
        elif self._selection_anchor is not None:
            self._continue_selection(event)
        elif self._last_cell is not None:
            self._apply_stroke_segment(self.screen_to_cell(event.x, event.y))

    def _on_left_release(self, _event: tk.Event) -> None:
        if self._panning:
            self._finish_pan()
        elif self._selection_anchor is not None:
            self._finish_selection()
        else:
            self._finish_stroke()

    def _on_right_press(self, event: tk.Event) -> None:
        if self._placement_mode is not None:
            self._cancel_placement()
            return
        if self.tool == "select":
            self.clear_selection()
            return
        self._begin_stroke(event, False)

    def _on_right_drag(self, event: tk.Event) -> None:
        if self._last_cell is not None:
            self._apply_stroke_segment(self.screen_to_cell(event.x, event.y))

    def _on_right_release(self, _event: tk.Event) -> None:
        if self._placement_mode is None:
            self._finish_stroke()

    def _on_middle_press(self, event: tk.Event) -> None:
        self._begin_pan(event)

    def _on_middle_drag(self, event: tk.Event) -> None:
        self._continue_pan(event)

    def _on_middle_release(self, _event: tk.Event) -> None:
        self._finish_pan()

    def _commit_placement(self, target: tuple[int, int]) -> None:
        mode = self._placement_mode
        payload = self._placement_payload
        if mode is None or payload is None:
            return

        target_pixels = frozenset(
            (target[0] + offset_x, target[1] + offset_y)
            for offset_x, offset_y in payload.pixels
        )
        if mode == "move":
            desired = {
                coordinate: False for coordinate in self._move_source_pixels
            }
            desired.update({coordinate: True for coordinate in target_pixels})
            label = "Move selection"
        else:
            desired = {coordinate: True for coordinate in target_pixels}
            label = "Paste selection"

        before: dict[tuple[int, int], bool] = {}
        after: dict[tuple[int, int], bool] = {}
        for coordinate, value in desired.items():
            old = self.bitmap.has(*coordinate)
            if old == value:
                continue
            before[coordinate] = old
            after[coordinate] = value
            self.bitmap.set(*coordinate, value)

        self.selection = Bounds(
            target[0],
            target[1],
            target[0] + payload.width - 1,
            target[1] + payload.height - 1,
        )
        self.selection_visible = True
        self._cancel_placement(notify=False)
        if after:
            self._on_command(PixelCommand(label, before, after))
        self.schedule_render()
        self._notify_selection_changed()

    def _cancel_placement(self, *, notify: bool = True) -> None:
        self._placement_mode = None
        self._placement_payload = None
        self._placement_target = None
        self._placement_offset = (0, 0)
        self._set_move_source_pixels(())
        self.schedule_render()
        if notify:
            self._notify_selection_changed()

    def _cancel_selection_action(self, _event: tk.Event | None = None) -> str:
        if self._placement_mode is not None:
            self._cancel_placement()
        else:
            self.clear_selection()
        return "break"

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        factor = 1.16 if event.delta > 0 else 1 / 1.16
        self.zoom_at(event.x, event.y, self.zoom * factor)

    def zoom_at(self, screen_x: float, screen_y: float, new_zoom: float) -> None:
        new_zoom = min(96.0, max(0.15, new_zoom))
        world_x, world_y = self.screen_to_world(screen_x, screen_y)
        self.zoom = new_zoom
        self.pan_x = screen_x - world_x * self.zoom
        self.pan_y = screen_y - world_y * self.zoom
        self.schedule_render()
        self._on_view_changed()

    def zoom_in(self) -> None:
        self.zoom_at(
            self.winfo_width() / 2,
            self.winfo_height() / 2,
            self.zoom * 1.25,
        )

    def zoom_out(self) -> None:
        self.zoom_at(
            self.winfo_width() / 2,
            self.winfo_height() / 2,
            self.zoom / 1.25,
        )

    def fit_drawing(self) -> None:
        bounds = self.bitmap.bounds()
        if bounds is None:
            self.zoom = 24.0
            self.pan_x = self.winfo_width() / 2
            self.pan_y = self.winfo_height() / 2
        else:
            try:
                reset = max(0, self._reset_blocks())
            except (TypeError, ValueError):
                reset = 0
            period_width = bounds.width + reset
            usable_width = max(100, self.winfo_width() - 90)
            usable_height = max(100, self.winfo_height() - 90)
            self.zoom = min(
                64.0,
                max(
                    0.15,
                    min(
                        usable_width / max(1, period_width),
                        usable_height / max(1, bounds.height),
                    ),
                ),
            )
            content_width = period_width * self.zoom
            content_height = bounds.height * self.zoom
            self.pan_x = (
                (self.winfo_width() - content_width) / 2
                - bounds.min_x * self.zoom
            )
            self.pan_y = (
                (self.winfo_height() - content_height) / 2
                - bounds.min_y * self.zoom
            )
        self.schedule_render()
        self._on_view_changed()

    def _on_space_press(self, _event: tk.Event) -> str:
        if self._placement_mode is None:
            self.cancel_transient()
        self._space_down = True
        self.configure(cursor="fleur")
        return "break"

    def _on_space_release(self, _event: tk.Event) -> str:
        self._space_down = False
        if not self._panning:
            self._restore_tool_cursor()
        return "break"

    def _move_keyboard(self, dx: int, dy: int) -> str:
        x, y = self.keyboard_cursor
        self.keyboard_cursor = (x + dx, y + dy)
        if self._placement_mode is not None:
            self._placement_target = (
                self.keyboard_cursor[0] + self._placement_offset[0],
                self.keyboard_cursor[1] + self._placement_offset[1],
            )
        self._on_cursor(*self.keyboard_cursor)
        screen_x, screen_y = self.world_to_screen(
            self.keyboard_cursor[0] + 0.5,
            self.keyboard_cursor[1] + 0.5,
        )
        margin = 35
        if screen_x < margin:
            self.pan_x += margin - screen_x
        elif screen_x > self.winfo_width() - margin:
            self.pan_x -= screen_x - (self.winfo_width() - margin)
        if screen_y < margin:
            self.pan_y += margin - screen_y
        elif screen_y > self.winfo_height() - margin:
            self.pan_y -= screen_y - (self.winfo_height() - margin)
        self.schedule_render()
        return "break"

    def _keyboard_change(self, value: bool, label: str) -> str:
        x, y = self.keyboard_cursor
        old = self.bitmap.has(x, y)
        if old != value:
            self.bitmap.set(x, y, value)
            self._on_command(
                PixelCommand(
                    label=label,
                    before={(x, y): old},
                    after={(x, y): value},
                )
            )
            self.schedule_render()
        return "break"

    def _keyboard_apply(self, _event: tk.Event) -> str:
        if self._placement_mode is not None:
            self._commit_placement(
                self._placement_target or self.keyboard_cursor
            )
            return "break"
        if self.tool == "select":
            return "break"
        return self._keyboard_change(self.tool != "erase", "Keyboard draw")

    def _keyboard_erase(self, _event: tk.Event) -> str:
        if self._placement_mode is not None:
            return "break"
        if self.tool == "select" and self.selection is not None:
            self.delete_selection()
            return "break"
        return self._keyboard_change(False, "Keyboard erase")
