from __future__ import annotations

import math
import queue
import threading
import time
import tkinter as tk
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from tkinter import ttk

from .cmmm_sprites import (
    ExactCmmmSpritePackError,
    load_exact_cmmm_sprite_pack,
)
from .model import Bounds
from .printer_preview import (
    LagHeatmap,
    PreviewCancelled,
    PreviewCell,
    PreviewFrame,
    PreviewOverviewBucket,
    PrinterPreviewSimulator,
)


@dataclass(frozen=True, slots=True)
class _OperationResult:
    session: int
    kind: str
    payload: object


@dataclass(frozen=True, slots=True)
class _RenderedCell:
    """A preview cell whose position may be between two exact grid states."""

    cell_id: int
    cell_type: int
    direction: int
    x: float
    y: float


@dataclass(frozen=True, slots=True)
class _RenderedHeatBucket:
    """Exact totals for one heat-map region at the current level of detail."""

    workload: int
    peak_tick_workload: int
    average_tick_workload: float
    total_events: int
    generator_updates: int
    rotator_updates: int
    mover_updates: int
    push_visits: int
    spawns: int
    deletes: int
    moves: int
    cause_workloads: tuple[int, int, int, int, int, int, int]
    source_regions: int
    dominant_hint: str = ""

    @property
    def heat_score(self) -> int:
        return self.peak_tick_workload


@dataclass(frozen=True, slots=True)
class _LagHeatScale:
    """Four inclusive upper limits dividing workload into five bands."""

    upper_bounds: tuple[int, int, int, int]

    def band(self, workload: int) -> int:
        value = max(0, int(workload))
        for index, upper in enumerate(self.upper_bounds):
            if value <= upper:
                return index
        return 4

    def range_text(self, band: int) -> str:
        lower = 0 if band == 0 else self.upper_bounds[band - 1] + 1
        if band == 4:
            return f"{lower:,}+"
        upper = self.upper_bounds[band]
        if upper < lower:
            return "none"
        if lower == upper:
            return f"{lower:,}"
        return f"{lower:,}-{upper:,}"


def _interpolate_cells(
    previous: PreviewFrame,
    current: PreviewFrame,
    progress: float,
) -> tuple[_RenderedCell, ...]:
    """Match stable cell IDs and interpolate positions between exact ticks.

    Simulation frames remain immutable integer grid states. Only this render
    projection contains fractional positions, so smoothing can never alter the
    machine's behaviour. Newly generated cells appear at their new grid cell;
    cells consumed by trash remain at their last position until the transition
    finishes.
    """

    fraction = max(0.0, min(1.0, float(progress)))
    previous_by_id = {cell.cell_id: cell for cell in previous.cells}
    current_ids: set[int] = set()
    rendered: list[_RenderedCell] = []

    for cell in current.cells:
        current_ids.add(cell.cell_id)
        old = previous_by_id.get(cell.cell_id)
        if old is None:
            x = float(cell.x)
            y = float(cell.y)
            direction = cell.direction
        else:
            x = old.x + (cell.x - old.x) * fraction
            y = old.y + (cell.y - old.y) * fraction
            # Direction changes happen on the exact tick boundary. Holding the
            # old direction during the movement avoids an early visual rotate.
            direction = old.direction if fraction < 1.0 else cell.direction
        rendered.append(
            _RenderedCell(
                cell.cell_id,
                cell.cell_type,
                direction,
                x,
                y,
            )
        )

    if fraction < 1.0:
        for cell in previous.cells:
            if cell.cell_id not in current_ids:
                rendered.append(
                    _RenderedCell(
                        cell.cell_id,
                        cell.cell_type,
                        cell.direction,
                        float(cell.x),
                        float(cell.y),
                    )
                )
    return tuple(rendered)


class PrinterPreviewView(tk.Frame):
    """Full-window renderer and controls for an exact printer simulation.

    Printer construction is owned by the application. Every potentially large
    simulation operation here runs on a daemon worker, while Tk only receives
    immutable, viewport-cropped frames.
    """

    BG = "#0D1117"
    HEADER = "#121820"
    PANEL = "#171D25"
    PANEL_ALT = "#202833"
    TEXT = "#EDF3F8"
    MUTED = "#9BA9B7"
    CYAN = "#54D8FF"
    YELLOW = "#FFD84A"
    GREEN = "#79E39B"
    DANGER = "#FF6B72"
    GRID = "#252E38"
    MAX_DETAILED_AREA = 45_000
    MIN_CELL_SCALE = 1.4
    MIN_ZOOM = 0.04
    MAX_ZOOM = 56.0
    BASE_TICK_MS = 120
    ANIMATION_FRAME_MS = 16
    SPEEDS = (
        "1/8x",
        "1/4x",
        "1/2x",
        "1x",
        "2x",
        "4x",
        "8x",
        "16x",
        "32x",
    )
    SPEED_MULTIPLIERS = dict(
        zip(SPEEDS, (0.125, 0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 32.0))
    )
    DEFAULT_SPEED = "1x"
    MAX_OVERVIEW_BUCKETS = 8_000
    MIN_OVERVIEW_BUCKET_PIXELS = 3.0
    PAN_SNAPSHOT_DELAY_MS = 90
    MIN_PLAY_ANIMATION_SECONDS = 0.004
    MAX_PLAY_BATCH_TICKS = 256
    LAG_HEATMAP_SECONDS = 10.0
    LAG_HEATMAP_TICKS = math.ceil(
        LAG_HEATMAP_SECONDS * 1000.0 / BASE_TICK_MS
    )
    LAG_HEATMAP_MAX_BUCKETS = 12_000
    MAX_RENDERED_HEAT_BUCKETS = 4_000
    LAG_HEATMAP_TIMER_MS = 200
    LAG_HEAT_COLORS = (
        "#238A74",
        "#72B84F",
        "#F2CF4A",
        "#F28E2B",
        "#E64B50",
    )
    LAG_HEAT_LABELS = ("LOW", "LIGHT", "TYPICAL", "HIGH", "HOT")
    LAG_COUNTER_FIELDS = (
        ("generator_updates", "Generators"),
        ("rotator_updates", "Rotators"),
        ("mover_updates", "Movers"),
        ("push_visits", "Push checks"),
        ("spawns", "Spawns"),
        ("deletes", "Deletes"),
        ("moves", "Moves"),
    )
    LAG_CAUSE_NAMES = (
        "generator",
        "rotator",
        "mover",
        "push",
        "spawn",
        "delete",
        "move",
    )

    MAX_SPRITE_CACHE_ITEMS = 288

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_back: Callable[[], None],
        on_cancel: Callable[[], None] | None = None,
        on_heatmap_stopped: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent, background=self.BG)
        self.on_back = on_back
        self.on_cancel = on_cancel
        self.on_heatmap_stopped = on_heatmap_stopped
        self.simulator: PrinterPreviewSimulator | None = None
        self.frame: PreviewFrame | None = None
        self._active = False
        self._playing = False
        self._session = 0
        self._operation_queue: queue.Queue[_OperationResult] = queue.Queue()
        self._operation_thread: threading.Thread | None = None
        self._operation_cancel: threading.Event | None = None
        self._operation_visible: Bounds | None = None
        self._operation_overview_bucket_size: int | None = None
        self._poll_after_id: str | None = None
        self._play_after_id: str | None = None
        self._play_deadline: float | None = None
        self._operation_playback_deadline: float | None = None
        self._operation_kind: str | None = None
        self._animation_after_id: str | None = None
        self._render_after_id: str | None = None
        self._pan_refresh_after_id: str | None = None
        self._animation_from_frame: PreviewFrame | None = None
        self._animation_to_frame: PreviewFrame | None = None
        self._animation_progress = 0.0
        self._animation_last_time: float | None = None
        self._animation_visible: Bounds | None = None
        self._animation_overview_bucket_size: int | None = None
        self._pan_anchor: tuple[int, int, float, float] | None = None
        self._offset_x = 40.0
        self._offset_y = 40.0
        self._scale = 16.0
        self._lod_hidden = False
        self._last_visible: Bounds | None = None
        self._last_overview_bucket_size: int | None = None
        self._speed_keys_down: set[str] = set()
        self._speed_chord_latched = False
        self._heatmap_requested = False
        self._heatmap_autostart = False
        self._heatmap: LagHeatmap | None = None
        self._heatmap_scores: dict[tuple[int, int], int] = {}
        self._rendered_heatmap_scores: dict[tuple[int, int], int] = {}
        self._rendered_heatmap_buckets: dict[
            tuple[int, int], _RenderedHeatBucket
        ] = {}
        self._rendered_heatmap_bucket_size = 1
        self._lag_heat_scale: _LagHeatScale | None = None
        self._heatmap_deadline: float | None = None
        self._heatmap_after_id: str | None = None
        self._oriented_sprites: dict[tuple[int, int], tk.PhotoImage] = {}
        self._scaled_sprites: OrderedDict[
            tuple[int, int, int], tk.PhotoImage
        ] = OrderedDict()

        self.speed_var = tk.StringVar(value=self.DEFAULT_SPEED)
        self.speed_var.trace_add("write", self._speed_changed)
        self.tick_var = tk.StringVar(value="Tick 0")
        self.progress_var = tk.StringVar(value="Output progress: 0%")
        self.stats_var = tk.StringVar(value="Preparing printer preview")
        self.cursor_var = tk.StringVar(value="")
        self.loading_var = tk.StringVar(value="Preparing printer preview...")
        self.icon_status_var = tk.StringVar(
            value="Looking for the original CMMM icon pack..."
        )
        self.heatmap_status_var = tk.StringVar(value="HEATMAP: OFF")

        self._build_layout()
        self._bind_events()

    def _load_exact_cmmm_sprites(self) -> None:
        """Load CMMM's user-owned Default pack without redistributing it."""

        self._oriented_sprites.clear()
        self._scaled_sprites.clear()
        try:
            pack = load_exact_cmmm_sprite_pack()
            for sprite in pack.sprites:
                source = tk.PhotoImage(master=self, file=str(sprite.path))
                if (source.width(), source.height()) != (16, 16):
                    raise tk.TclError(
                        f"{sprite.filename} did not load as a 16 x 16 image"
                    )
                self._oriented_sprites[(sprite.cell_type, 0)] = source
                for direction in range(1, 4):
                    self._oriented_sprites[(
                        sprite.cell_type,
                        direction,
                    )] = self._rotate_photo_clockwise(source, direction)
        except ExactCmmmSpritePackError:
            self._oriented_sprites.clear()
            self.icon_status_var.set(
                "Original CMMM icons unavailable - launch CMMM once to install its Default pack"
            )
        except (OSError, tk.TclError) as error:
            self._oriented_sprites.clear()
            self.icon_status_var.set(
                f"Original CMMM icons could not be loaded: {error}"
            )
        else:
            self.icon_status_var.set(
                "Using the actual original CMMM icons from your installed Default pack"
            )

    def _rotate_photo_clockwise(
        self,
        source: tk.PhotoImage,
        quarter_turns: int,
    ) -> tk.PhotoImage:
        """Return a pixel-exact clockwise rotation using Tk only."""

        turns = quarter_turns % 4
        if turns == 0:
            return source
        width = source.width()
        height = source.height()
        if width != height:
            raise tk.TclError("CMMM directional sprites must be square")
        result = tk.PhotoImage(master=self, width=width, height=height)
        last = width - 1
        for source_y in range(height):
            for source_x in range(width):
                if turns == 1:
                    target_x, target_y = last - source_y, source_x
                elif turns == 2:
                    target_x, target_y = last - source_x, last - source_y
                else:
                    target_x, target_y = source_y, last - source_x
                if source.transparency_get(source_x, source_y):
                    continue
                red, green, blue = source.get(source_x, source_y)[:3]
                result.put(
                    f"#{red:02x}{green:02x}{blue:02x}",
                    to=(target_x, target_y),
                )
        return result

    def _scaled_sprite(
        self,
        cell_type: int,
        direction: int,
    ) -> tk.PhotoImage | None:
        """Return a nearest-neighbour sprite matching the current cell size."""

        size = max(1, int(round(self._scale)))
        key = (cell_type, direction % 4, size)
        cached = self._scaled_sprites.get(key)
        if cached is not None:
            self._scaled_sprites.move_to_end(key)
            return cached
        source = self._oriented_sprites.get((cell_type, direction % 4))
        if source is None:
            return None
        scaled = source.zoom(size, size).subsample(16, 16)
        self._scaled_sprites[key] = scaled
        if len(self._scaled_sprites) > self.MAX_SPRITE_CACHE_ITEMS:
            self._scaled_sprites.popitem(last=False)
        return scaled

    def _button(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        *,
        accent: str | None = None,
        padx: int = 12,
        pady: int = 7,
    ) -> tk.Button:
        background = accent or "#2B3541"
        foreground = "#10212A" if accent in {self.CYAN, self.YELLOW} else "#FFFFFF"
        active = "#72E3FF" if accent == self.CYAN else "#FFE36F" if accent == self.YELLOW else "#394656"
        return tk.Button(
            parent,
            text=text,
            command=command,
            background=background,
            foreground=foreground,
            activebackground=active,
            activeforeground="#10212A" if accent else "#FFFFFF",
            disabledforeground="#687582",
            relief="flat",
            borderwidth=0,
            padx=padx,
            pady=pady,
            cursor="hand2",
            font=("Segoe UI Semibold", 9),
            takefocus=True,
        )

    def _build_layout(self) -> None:
        header = tk.Frame(self, background=self.HEADER, height=64)
        header.pack(fill="x")
        header.pack_propagate(False)

        title = tk.Frame(header, background=self.HEADER)
        title.pack(side="left", padx=18, pady=9)
        tk.Label(
            title,
            text="CMMM  PRINTER PREVIEW",
            background=self.HEADER,
            foreground=self.CYAN,
            font=("Segoe UI Black", 17),
        ).pack(anchor="w")
        tk.Label(
            title,
            text="Watch the generated machine run exactly as it does in game",
            background=self.HEADER,
            foreground=self.MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w")

        # This control belongs to Preview only. Because this whole Frame is
        # unmounted in editor mode, GO BACK cannot cover or appear in the editor.
        self.back_button = self._button(
            header,
            "GO BACK  [ESC]",
            self.on_back,
            accent=self.CYAN,
            padx=18,
            pady=9,
        )
        self.back_button.pack(side="right", padx=16, pady=12)

        controls = tk.Frame(self, background=self.PANEL, height=58)
        controls.pack(fill="x", padx=10, pady=(10, 0))
        controls.pack_propagate(False)

        self.play_button = self._button(
            controls,
            "PLAY  [SPACE]",
            self.toggle_play,
            accent=self.YELLOW,
        )
        self.play_button.pack(side="left", padx=(10, 4), pady=10)
        self.step_button = self._button(controls, "STEP  [RIGHT]", self.step)
        self.step_button.pack(side="left", padx=4, pady=10)
        self.reset_button = self._button(controls, "RESET  [R]", self.reset)
        self.reset_button.pack(side="left", padx=4, pady=10)

        tk.Label(
            controls,
            text="Speed  [, / .]",
            background=self.PANEL,
            foreground=self.MUTED,
            font=("Segoe UI Semibold", 9),
        ).pack(side="left", padx=(14, 5))
        self.speed_menu = tk.OptionMenu(
            controls,
            self.speed_var,
            *self.SPEEDS,
            command=self._speed_menu_selected,
        )
        self.speed_menu.configure(
            background="#2B3541",
            foreground="#FFFFFF",
            activebackground="#394656",
            activeforeground="#FFFFFF",
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI Semibold", 9),
            cursor="hand2",
            width=5,
        )
        self.speed_menu["menu"].configure(
            background="#202833",
            foreground="#FFFFFF",
            activebackground="#31566A",
            activeforeground="#FFFFFF",
        )
        self.speed_menu.pack(side="left", pady=10)

        self.heatmap_button = self._button(
            controls,
            "HEATMAP: OFF",
            self.toggle_lag_heatmap,
            pady=7,
        )
        self.heatmap_button.pack(side="left", padx=(10, 4), pady=10)
        self.heatmap_button.configure(state="disabled")

        view_controls = tk.Frame(controls, background=self.PANEL)
        view_controls.pack(side="right", padx=10, pady=10)
        self._button(
            view_controls,
            "FIT MACHINE  [F]",
            self.fit_machine,
            pady=7,
        ).pack(side="left", padx=3)
        self._button(
            view_controls,
            "FOCUS OUTPUT  [O]",
            self.focus_output,
            pady=7,
        ).pack(side="left", padx=3)
        self._button(view_controls, "−", self.zoom_out, padx=12).pack(
            side="left", padx=(10, 3)
        )
        self._button(view_controls, "+", self.zoom_in, padx=12).pack(
            side="left", padx=3
        )

        body = tk.Frame(self, background=self.BG)
        body.pack(fill="both", expand=True, padx=10, pady=10)
        self.canvas = tk.Canvas(
            body,
            background="#0B0F14",
            highlightthickness=1,
            highlightbackground="#2B3541",
            relief="flat",
            cursor="fleur",
            takefocus=True,
        )
        self.canvas.pack(fill="both", expand=True)

        self.loading_panel = tk.Frame(
            self.canvas,
            background=self.PANEL_ALT,
            highlightbackground=self.CYAN,
            highlightthickness=1,
            padx=30,
            pady=22,
        )
        self.loading_title = tk.Label(
            self.loading_panel,
            text="BUILDING PRINTER PREVIEW",
            background=self.PANEL_ALT,
            foreground=self.TEXT,
            font=("Segoe UI Semibold", 14),
        )
        self.loading_title.pack()
        tk.Label(
            self.loading_panel,
            textvariable=self.loading_var,
            background=self.PANEL_ALT,
            foreground=self.MUTED,
            wraplength=460,
            justify="center",
            font=("Segoe UI", 10),
        ).pack(pady=(8, 12))
        self.loading_progress = ttk.Progressbar(
            self.loading_panel,
            orient="horizontal",
            mode="determinate",
            maximum=100,
            length=380,
            style="Studio.Horizontal.TProgressbar",
        )
        self.loading_progress.pack(fill="x")
        self.loading_panel.place(relx=0.5, rely=0.5, anchor="center")

        footer = tk.Frame(self, background=self.HEADER, height=58)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        tick_group = tk.Frame(footer, background=self.HEADER)
        tick_group.pack(side="left", padx=14, pady=7)
        tk.Label(
            tick_group,
            textvariable=self.tick_var,
            background=self.HEADER,
            foreground=self.YELLOW,
            font=("Consolas", 11, "bold"),
        ).pack(anchor="w")
        tk.Label(
            tick_group,
            textvariable=self.progress_var,
            background=self.HEADER,
            foreground=self.MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w")

        tk.Label(
            footer,
            textvariable=self.stats_var,
            background=self.HEADER,
            foreground=self.TEXT,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=22)
        tk.Label(
            footer,
            textvariable=self.icon_status_var,
            background=self.HEADER,
            foreground=self.MUTED,
            font=("Segoe UI", 8),
        ).pack(side="right", padx=14)
        tk.Label(
            footer,
            textvariable=self.cursor_var,
            background=self.HEADER,
            foreground=self.CYAN,
            font=("Consolas", 9),
        ).pack(side="right", padx=10)

    def _bind_events(self) -> None:
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<ButtonPress-1>", self._pan_start)
        self.canvas.bind("<B1-Motion>", self._pan_drag)
        self.canvas.bind("<ButtonRelease-1>", self._pan_end)
        self.canvas.bind("<ButtonPress-2>", self._pan_start)
        self.canvas.bind("<B2-Motion>", self._pan_drag)
        self.canvas.bind("<ButtonRelease-2>", self._pan_end)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<KeyPress-space>", lambda _event: self._key(self.toggle_play))
        self.canvas.bind("<KeyPress-Right>", lambda _event: self._key(self.step))
        self.canvas.bind("<KeyPress-r>", lambda _event: self._key(self.reset))
        self.canvas.bind("<KeyPress-R>", lambda _event: self._key(self.reset))
        self.canvas.bind("<KeyPress-f>", lambda _event: self._key(self.fit_machine))
        self.canvas.bind("<KeyPress-F>", lambda _event: self._key(self.fit_machine))
        self.canvas.bind("<KeyPress-o>", lambda _event: self._key(self.focus_output))
        self.canvas.bind("<KeyPress-O>", lambda _event: self._key(self.focus_output))
        self.canvas.bind("<KeyPress-plus>", lambda _event: self._key(self.zoom_in))
        self.canvas.bind("<KeyPress-equal>", lambda _event: self._key(self.zoom_in))
        self.canvas.bind("<KeyPress-minus>", lambda _event: self._key(self.zoom_out))
        self.canvas.bind("<FocusOut>", self._preview_focus_out, add="+")

    @staticmethod
    def _key(command: Callable[[], None]) -> str:
        command()
        return "break"

    def _speed_menu_selected(self, _value: str) -> None:
        # Return focus to the simulation so WASD and speed keys keep working
        # immediately after someone uses the visible mouse control.
        if self._active:
            self.after_idle(self.canvas.focus_set)

    def _speed_changed(self, *_args: object) -> None:
        # Re-anchor catch-up timing when the multiplier changes. The current
        # smooth transition still responds immediately through
        # _animation_duration_seconds(); subsequent ticks use the new clock.
        if self._playing:
            self._play_deadline = time.monotonic()

    @staticmethod
    def _speed_direction_from_event(event: tk.Event) -> str | None:
        for value in (
            getattr(event, "keysym", ""),
            getattr(event, "char", ""),
        ):
            key = str(value).casefold()
            if key in {"comma", "less", ",", "<"}:
                return "slower"
            if key in {"period", "greater", ".", ">"}:
                return "faster"
        try:
            keycode = int(getattr(event, "keycode", -1))
        except (TypeError, ValueError):
            return None
        # Windows virtual-key codes keep the physical keys working under
        # non-Latin keyboard layouts.
        return {0xBC: "slower", 0xBE: "faster"}.get(keycode)

    def _preview_key_press(self, event: tk.Event) -> str | None:
        direction = self._speed_direction_from_event(event)
        if direction is None or not self._active:
            return None
        if direction in self._speed_keys_down:
            return "break"
        self._speed_keys_down.add(direction)
        if len(self._speed_keys_down) == 2:
            self.speed_var.set(self.DEFAULT_SPEED)
            self._speed_chord_latched = True
        elif not self._speed_chord_latched:
            self.adjust_speed(-1 if direction == "slower" else 1)
        return "break"

    def _preview_key_release(self, event: tk.Event) -> str | None:
        direction = self._speed_direction_from_event(event)
        if direction is None:
            return None
        was_held = direction in self._speed_keys_down
        self._speed_keys_down.discard(direction)
        if len(self._speed_keys_down) < 2:
            self._speed_chord_latched = False
        return "break" if was_held else None

    def _preview_focus_out(self, _event: tk.Event) -> None:
        self._clear_speed_keys()

    def _clear_speed_keys(self) -> None:
        self._speed_keys_down.clear()
        self._speed_chord_latched = False

    def adjust_speed(self, step: int) -> None:
        """Move one visible speed step, clamping at 1/8x and 32x."""

        if step == 0:
            return
        current = self.speed_var.get()
        try:
            index = self.SPEEDS.index(current)
        except ValueError:
            multiplier = self._speed_multiplier()
            index = min(
                range(len(self.SPEEDS)),
                key=lambda item: abs(
                    self.SPEED_MULTIPLIERS[self.SPEEDS[item]] - multiplier
                ),
            )
        target = max(0, min(len(self.SPEEDS) - 1, index + (1 if step > 0 else -1)))
        self.speed_var.set(self.SPEEDS[target])

    def activate(self, *, start_heatmap: bool = False) -> None:
        self._active = True
        self._session += 1
        self._clear_lag_heatmap(cancel_operation=False)
        self._heatmap_autostart = bool(start_heatmap)
        if not self._oriented_sprites:
            self._load_exact_cmmm_sprites()
        self.after_idle(self.canvas.focus_set)

    def deactivate(self) -> None:
        self._active = False
        self._playing = False
        self._play_deadline = None
        self._clear_lag_heatmap(cancel_operation=True)
        self.loading_progress.stop()
        self.loading_progress.configure(mode="determinate")
        self._clear_speed_keys()
        self._session += 1
        self._cancel_scheduled()
        self._clear_animation()
        if self._operation_cancel is not None:
            self._operation_cancel.set()
        self._operation_cancel = None
        self._operation_visible = None
        self._operation_overview_bucket_size = None
        self._operation_playback_deadline = None
        self._operation_kind = None
        self._operation_thread = None
        self.simulator = None
        self.frame = None
        self._update_play_button()

    def shutdown(self) -> None:
        self.deactivate()

    def set_loading(self, progress: float, message: str) -> None:
        if not self._active:
            return
        self.loading_progress.stop()
        self.loading_progress.configure(mode="determinate")
        self.loading_title.configure(
            text="BUILDING PRINTER PREVIEW",
            foreground=self.TEXT,
        )
        self.loading_var.set(message)
        self.loading_progress["value"] = max(0.0, min(100.0, progress * 100.0))
        self.loading_panel.place(relx=0.5, rely=0.5, anchor="center")
        self._set_controls_enabled(False)

    def set_error(self, message: str) -> None:
        self._show_terminal_message("PREVIEW COULD NOT START", message, self.DANGER)

    def set_cancelled(self, message: str = "Printer preview was cancelled.") -> None:
        self._show_terminal_message("PREVIEW CANCELLED", message, self.MUTED)

    def _show_terminal_message(self, title: str, message: str, color: str) -> None:
        if not self._active:
            return
        was_heatmap = self._heatmap_requested or self._heatmap_autostart
        if was_heatmap:
            self._clear_lag_heatmap(cancel_operation=True)
            if self.on_heatmap_stopped is not None:
                self.on_heatmap_stopped()
        self.loading_progress.stop()
        self.loading_progress.configure(mode="determinate")
        self.loading_title.configure(text=title, foreground=color)
        self.loading_var.set(message)
        self.loading_progress["value"] = 0
        self.loading_panel.place(relx=0.5, rely=0.5, anchor="center")
        self._set_controls_enabled(False)

    def load_simulator(self, simulator: PrinterPreviewSimulator) -> None:
        if not self._active:
            return
        self._clear_animation()
        self.simulator = simulator
        self.frame = None
        self._playing = False
        self.loading_progress.stop()
        self.loading_progress.configure(mode="determinate")
        self.loading_panel.place_forget()
        self._set_controls_enabled(True)
        self._update_play_button()
        self.fit_machine(request_frame=False)
        self._request_snapshot()

    def _set_controls_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for button in (self.play_button, self.step_button, self.reset_button):
            button.configure(state=state)
        self.speed_menu.configure(state=state)
        self.heatmap_button.configure(
            state="normal" if self._heatmap_requested or enabled else "disabled"
        )

    def toggle_lag_heatmap(self) -> None:
        if self._heatmap_requested:
            self.stop_lag_heatmap()
        else:
            self.start_lag_heatmap()

    def start_lag_heatmap(self) -> None:
        if (
            self.simulator is None
            or not self._active
            or self._operation_thread is not None
            or self._animation_to_frame is not None
        ):
            return
        self._playing = False
        self._play_deadline = None
        self._update_play_button()
        self._cancel_play_timer()
        self._clear_animation()
        self._heatmap_requested = True
        self._heatmap = None
        self._heatmap_scores.clear()
        self._heatmap_deadline = None
        self._cancel_heatmap_timer()
        self.heatmap_button.configure(text="STOP HEATMAP")
        self.loading_title.configure(
            text="ANALYZING PRINTER ACTIVITY",
            foreground=self.YELLOW,
        )
        self.loading_var.set(
            "Building a non-destructive activity estimate. "
            "The heat map stays visible for 10 seconds."
        )
        self.loading_progress.configure(mode="indeterminate")
        self.loading_progress.start(12)
        self.loading_panel.place(relx=0.5, rely=0.5, anchor="center")
        self._set_controls_enabled(False)
        logical_period = max(
            1,
            int(getattr(self.simulator.plan, "logical_period", 1)),
        )
        sample_ticks = max(self.LAG_HEATMAP_TICKS, logical_period)
        self._start_operation("heatmap", sample_ticks)

    def stop_lag_heatmap(self) -> None:
        was_requested = self._heatmap_requested
        self._clear_lag_heatmap(cancel_operation=True)
        if self.simulator is not None:
            self.loading_progress.stop()
            self.loading_progress.configure(mode="determinate")
            self.loading_panel.place_forget()
            self._set_controls_enabled(
                self._operation_thread is None
                or self._operation_kind != "heatmap"
            )
        self._render_frame()
        self._update_stats()
        if was_requested and self.on_heatmap_stopped is not None:
            self.on_heatmap_stopped()

    def _clear_lag_heatmap(self, *, cancel_operation: bool) -> None:
        self._heatmap_autostart = False
        self._heatmap_requested = False
        self._heatmap = None
        self._heatmap_scores.clear()
        self._rendered_heatmap_scores.clear()
        self._rendered_heatmap_buckets.clear()
        self._rendered_heatmap_bucket_size = 1
        self._lag_heat_scale = None
        self._heatmap_deadline = None
        self._cancel_heatmap_timer()
        if hasattr(self, "canvas"):
            self.canvas.delete("lag-heatmap-hover")
        self.heatmap_status_var.set("HEATMAP: OFF")
        if hasattr(self, "heatmap_button"):
            self.heatmap_button.configure(text="HEATMAP: OFF")
        if (
            cancel_operation
            and self._operation_kind == "heatmap"
            and self._operation_cancel is not None
        ):
            self._operation_cancel.set()

    def _cancel_heatmap_timer(self) -> None:
        if self._heatmap_after_id is not None:
            try:
                self.after_cancel(self._heatmap_after_id)
            except tk.TclError:
                pass
            self._heatmap_after_id = None

    def _start_heatmap_expiry(self) -> None:
        self._heatmap_deadline = (
            time.monotonic() + self.LAG_HEATMAP_SECONDS
        )
        self._update_heatmap_countdown()

    def _update_heatmap_countdown(self) -> None:
        self._heatmap_after_id = None
        if (
            not self._active
            or not self._heatmap_requested
            or self._heatmap is None
            or self._heatmap_deadline is None
        ):
            return
        remaining = max(0.0, self._heatmap_deadline - time.monotonic())
        if remaining <= 0.0:
            self.stop_lag_heatmap()
            return
        seconds = max(1, math.ceil(remaining))
        label = f"STOP HEATMAP  ·  {seconds}s"
        self.heatmap_status_var.set(label)
        self.heatmap_button.configure(text=label)
        self._heatmap_after_id = self.after(
            self.LAG_HEATMAP_TIMER_MS,
            self._update_heatmap_countdown,
        )

    def toggle_play(self) -> None:
        if (
            self.simulator is None
            or not self._active
            or self._heatmap_requested
        ):
            return
        if (
            not self._playing
            and (
                self._operation_thread is not None
                or self._animation_to_frame is not None
            )
        ):
            return
        self._playing = not self._playing
        self._play_deadline = time.monotonic() if self._playing else None
        self._update_play_button()
        if (
            self._playing
            and self._operation_thread is None
            and self._animation_to_frame is None
        ):
            self._schedule_play(0)
        else:
            self._cancel_play_timer()

    def _update_play_button(self) -> None:
        self.play_button.configure(
            text="PAUSE  [SPACE]" if self._playing else "PLAY  [SPACE]"
        )

    def step(self) -> None:
        if (
            self.simulator is None
            or self._heatmap_requested
            or self._operation_thread is not None
            or self._animation_to_frame is not None
        ):
            return
        self._playing = False
        self._play_deadline = None
        self._update_play_button()
        self._cancel_play_timer()
        self._start_operation("step", 1)

    def reset(self) -> None:
        if (
            self.simulator is None
            or self._heatmap_requested
            or self._operation_thread is not None
            or self._animation_to_frame is not None
        ):
            return
        self._playing = False
        self._play_deadline = None
        self._update_play_button()
        self._cancel_play_timer()
        self._start_operation("reset")

    def _request_snapshot(self) -> None:
        if (
            self.simulator is None
            or self._operation_thread is not None
            or self._animation_to_frame is not None
        ):
            return
        self._start_operation("snapshot")

    def _schedule_play(self, delay_ms: int | None = None) -> None:
        self._cancel_play_timer()
        if (
            not self._active
            or not self._playing
            or self.simulator is None
            or self._animation_to_frame is not None
        ):
            return
        # Tick time is represented by the smooth transition itself. Starting
        # the next worker immediately after it finishes avoids accidentally
        # counting the selected delay twice.
        delay = 0 if delay_ms is None else delay_ms
        self._play_after_id = self.after(delay, self._play_tick)

    def _play_tick(self) -> None:
        self._play_after_id = None
        if not self._active or not self._playing or self.simulator is None:
            return
        if self._operation_thread is None and self._animation_to_frame is None:
            ticks, deadline = self._plan_play_step()
            self._start_operation(
                "step",
                ticks,
                playback_deadline=deadline,
            )
        else:
            self._schedule_play(20)

    def _speed_multiplier(self) -> float:
        """Return the selected playback multiplier, accepting old saved labels."""

        label = self.speed_var.get()
        mapped = self.SPEED_MULTIPLIERS.get(label)
        if mapped is not None:
            return mapped
        # Older 1.4.x builds exposed decimal fraction labels. Keeping this
        # fallback makes a live update resilient if Tk still owns an old value.
        legacy = {"0.125x": 0.125, "0.25x": 0.25, "0.5x": 0.5}
        multiplier = legacy.get(label)
        if multiplier is None:
            return 1.0
        return multiplier

    def _play_tick_batch(self) -> int:
        """Batch high-speed ticks so 16x/32x are not capped by Tk's frame rate."""

        return max(1, math.ceil(self._speed_multiplier() / 8.0))

    def _plan_play_step(self, now: float | None = None) -> tuple[int, float]:
        """Return a tick batch and absolute deadline on the playback clock.

        Worker, polling, and rendering time are part of the requested speed,
        not extra delay. If Tk briefly falls behind, the next batch grows just
        enough to catch up while preserving a small visible transition.
        """

        current_time = time.monotonic() if now is None else float(now)
        seconds_per_tick = (
            self.BASE_TICK_MS / 1000.0 / self._speed_multiplier()
        )
        ticks = self._play_tick_batch()
        deadline = self._play_deadline
        if deadline is None:
            deadline = current_time
        deadline += ticks * seconds_per_tick
        minimum_deadline = current_time + self.MIN_PLAY_ANIMATION_SECONDS
        if deadline < minimum_deadline:
            catch_up = math.ceil(
                (minimum_deadline - deadline) / seconds_per_tick
            )
            catch_up = min(
                catch_up,
                max(0, self.MAX_PLAY_BATCH_TICKS - ticks),
            )
            ticks += catch_up
            deadline += catch_up * seconds_per_tick
        self._play_deadline = deadline
        return ticks, deadline

    def _operation_poll_delay_ms(self) -> int:
        tick_ms = self.BASE_TICK_MS / self._speed_multiplier()
        return max(1, min(12, round(tick_ms / 4.0)))

    def _start_operation(
        self,
        kind: str,
        ticks: int = 0,
        *,
        playback_deadline: float | None = None,
    ) -> None:
        simulator = self.simulator
        if simulator is None or not self._active or self._operation_thread is not None:
            return
        session = self._session
        cancel_event = threading.Event()
        visible = self._simulation_visible_bounds()
        overview_bucket_size = self._last_overview_bucket_size
        self._operation_cancel = cancel_event
        self._operation_visible = visible
        self._operation_overview_bucket_size = overview_bucket_size
        self._operation_playback_deadline = playback_deadline
        self._operation_kind = kind
        self._set_busy(True)

        def worker() -> None:
            try:
                if kind == "step":
                    payload = simulator.step(
                        ticks,
                        visible=visible,
                        overview_bucket_size=overview_bucket_size,
                        cancel_event=cancel_event,
                    )
                elif kind == "reset":
                    payload = simulator.reset(
                        visible=visible,
                        overview_bucket_size=overview_bucket_size,
                        cancel_event=cancel_event,
                    )
                elif kind == "snapshot":
                    if cancel_event.is_set():
                        raise PreviewCancelled("Preview operation cancelled")
                    payload = simulator.snapshot(
                        visible,
                        overview_bucket_size=overview_bucket_size,
                    )
                elif kind == "heatmap":
                    plan = simulator.plan
                    sink_travel = max(
                        0,
                        int(getattr(plan, "sink_x", 0))
                        - int(getattr(plan, "output_start_x", 0)),
                    )
                    sample_start_tick = (
                        int(plan.first_complete_tick) + sink_travel
                    )
                    warmup_ticks = max(
                        0,
                        sample_start_tick - simulator.tick,
                    )
                    heatmap = simulator.analyze_lag(
                        ticks,
                        warmup_ticks=warmup_ticks,
                        max_buckets=self.LAG_HEATMAP_MAX_BUCKETS,
                        cancel_event=cancel_event,
                    )
                    payload = (
                        heatmap,
                        simulator.snapshot(
                            visible,
                            overview_bucket_size=overview_bucket_size,
                        ),
                    )
                else:
                    raise ValueError(f"Unknown preview operation: {kind}")
                self._operation_queue.put(_OperationResult(session, kind, payload))
            except PreviewCancelled:
                self._operation_queue.put(_OperationResult(session, "cancelled", None))
            except BaseException as error:
                self._operation_queue.put(_OperationResult(session, "error", error))

        self._operation_thread = threading.Thread(
            target=worker,
            name=f"CMMM preview {kind}",
            daemon=True,
        )
        self._operation_thread.start()
        self._poll_after_id = self.after(
            self._operation_poll_delay_ms(),
            self._poll_operation,
        )

    def _poll_operation(self) -> None:
        self._poll_after_id = None
        matched: _OperationResult | None = None
        while True:
            try:
                result = self._operation_queue.get_nowait()
            except queue.Empty:
                break
            if result.session == self._session:
                matched = result
        if matched is None:
            if self._operation_thread is not None and self._active:
                self._poll_after_id = self.after(
                    self._operation_poll_delay_ms(),
                    self._poll_operation,
                )
            return

        operation_visible = self._operation_visible
        operation_overview_bucket_size = self._operation_overview_bucket_size
        operation_playback_deadline = self._operation_playback_deadline
        operation_kind = self._operation_kind
        self._operation_thread = None
        self._operation_cancel = None
        self._operation_visible = None
        self._operation_overview_bucket_size = None
        self._operation_playback_deadline = None
        self._operation_kind = None
        if matched.kind in {"step", "reset", "snapshot"}:
            assert isinstance(matched.payload, PreviewFrame)
            if matched.kind == "step" and self.frame is not None:
                self._begin_animation(
                    matched.payload,
                    operation_visible,
                    operation_overview_bucket_size,
                    operation_playback_deadline,
                )
            else:
                self._set_busy(False)
                self.frame = matched.payload
                self._render_frame()
                self._update_stats()
                self._after_frame_committed(
                    operation_visible,
                    operation_overview_bucket_size,
                )
        elif matched.kind == "heatmap":
            heatmap, frame = matched.payload
            assert isinstance(heatmap, LagHeatmap)
            assert isinstance(frame, PreviewFrame)
            self.loading_progress.stop()
            self.loading_progress.configure(mode="determinate")
            self.loading_panel.place_forget()
            if self._heatmap_requested:
                self._heatmap = heatmap
                self._heatmap_scores = {
                    (point.x, point.y): self._point_workload(point)
                    for point in heatmap.points
                }
                self.frame = frame
                self._set_controls_enabled(False)
                self._start_heatmap_expiry()
                self._render_frame()
                self._update_stats()
                self._after_frame_committed(
                    operation_visible,
                    operation_overview_bucket_size,
                )
            else:
                self._set_controls_enabled(True)
        elif matched.kind == "error":
            self._set_busy(False)
            self._playing = False
            self._play_deadline = None
            self._update_play_button()
            if operation_kind == "heatmap":
                self._show_terminal_message(
                    "HEAT MAP COULD NOT FINISH",
                    str(matched.payload),
                    self.DANGER,
                )
            else:
                self.set_error(str(matched.payload))
        else:
            self._set_busy(False)
            if operation_kind == "heatmap":
                self.loading_progress.stop()
                self.loading_progress.configure(mode="determinate")
                self.loading_panel.place_forget()
                self._clear_lag_heatmap(cancel_operation=False)
                self._set_controls_enabled(True)

    def _begin_animation(
        self,
        target: PreviewFrame,
        operation_visible: Bounds | None,
        operation_overview_bucket_size: int | None,
        operation_playback_deadline: float | None,
    ) -> None:
        """Animate toward one exact simulator tick without mutating either frame."""

        source = self.frame
        if source is None:
            self._set_busy(False)
            self.frame = target
            self._render_frame()
            self._update_stats()
            self._after_frame_committed(
                operation_visible,
                operation_overview_bucket_size,
            )
            return

        self._cancel_animation_timer()
        self._animation_from_frame = source
        self._animation_to_frame = target
        now = time.monotonic()
        self._animation_progress = 0.0
        self._animation_last_time = now
        self._animation_visible = operation_visible
        self._animation_overview_bucket_size = operation_overview_bucket_size
        if operation_playback_deadline is not None:
            duration = self._animation_duration_seconds()
            remaining = max(0.0, operation_playback_deadline - now)
            self._animation_progress = max(
                0.0,
                min(1.0, 1.0 - remaining / duration),
            )
        # Render the clock-derived starting point first. Receiving a worker
        # result never visually snaps a cell beyond where playback time says it
        # should already be.
        self._render_frame()
        if self._animation_progress >= 1.0:
            self._finish_animation()
        else:
            self._schedule_animation_frame()

    def _schedule_animation_frame(self) -> None:
        if (
            not self._active
            or self._animation_to_frame is None
            or self._animation_after_id is not None
        ):
            return
        self._animation_after_id = self.after(
            self._animation_frame_delay_ms(),
            self._animation_frame,
        )

    def _animation_duration_seconds(self) -> float:
        source = self._animation_from_frame
        target = self._animation_to_frame
        tick_span = 1
        if source is not None and target is not None:
            tick_span = max(1, abs(target.tick - source.tick))
        return max(
            0.001,
            self.BASE_TICK_MS / 1000.0 * tick_span / self._speed_multiplier(),
        )

    def _animation_frame_delay_ms(self) -> int:
        remaining_ms = (
            self._animation_duration_seconds()
            * (1.0 - self._animation_progress)
            * 1000.0
        )
        return max(
            1,
            min(self.ANIMATION_FRAME_MS, round(remaining_ms / 4.0)),
        )

    def _animation_frame(self) -> None:
        self._animation_after_id = None
        if not self._active or self._animation_to_frame is None:
            return

        now = time.monotonic()
        last_time = self._animation_last_time
        self._animation_last_time = now
        elapsed = 0.0 if last_time is None else max(0.0, now - last_time)
        duration = self._animation_duration_seconds()
        self._animation_progress = min(
            1.0,
            self._animation_progress + elapsed / duration,
        )
        self._render_frame()
        if self._animation_progress >= 1.0:
            self._finish_animation()
        else:
            self._schedule_animation_frame()

    def _finish_animation(self) -> None:
        target = self._animation_to_frame
        operation_visible = self._animation_visible
        operation_overview_bucket_size = self._animation_overview_bucket_size
        if target is None:
            return
        self.frame = target
        self._clear_animation()
        self._set_busy(False)
        self._render_frame()
        self._update_stats()
        self._after_frame_committed(
            operation_visible,
            operation_overview_bucket_size,
        )

    def _after_frame_committed(
        self,
        operation_visible: Bounds | None,
        operation_overview_bucket_size: int | None,
    ) -> None:
        frame = self.frame
        simulator = self.simulator
        if frame is None or simulator is None or not self._active:
            return
        current_visible = self._simulation_visible_bounds()
        if (
            current_visible != operation_visible
            or self._last_overview_bucket_size
            != operation_overview_bucket_size
        ):
            self._request_snapshot()
        elif self._heatmap_autostart:
            self._heatmap_autostart = False
            self.start_lag_heatmap()
        elif self._playing:
            self._schedule_play(0)

    def _clear_animation(self) -> None:
        self._cancel_animation_timer()
        self._animation_from_frame = None
        self._animation_to_frame = None
        self._animation_progress = 0.0
        self._animation_last_time = None
        self._animation_visible = None
        self._animation_overview_bucket_size = None

    def _cancel_animation_timer(self) -> None:
        if self._animation_after_id is not None:
            try:
                self.after_cancel(self._animation_after_id)
            except tk.TclError:
                pass
            self._animation_after_id = None

    def _set_busy(self, busy: bool) -> None:
        if self.simulator is None:
            return
        state = "disabled" if busy or self._heatmap_requested else "normal"
        self.step_button.configure(state=state)
        self.reset_button.configure(state=state)

    def _cancel_scheduled(self) -> None:
        self._cancel_play_timer()
        for name in (
            "_poll_after_id",
            "_render_after_id",
            "_pan_refresh_after_id",
            "_heatmap_after_id",
        ):
            identifier = getattr(self, name)
            if identifier is not None:
                try:
                    self.after_cancel(identifier)
                except tk.TclError:
                    pass
                setattr(self, name, None)

    def _cancel_play_timer(self) -> None:
        if self._play_after_id is not None:
            try:
                self.after_cancel(self._play_after_id)
            except tk.TclError:
                pass
            self._play_after_id = None

    def fit_machine(self, *, request_frame: bool = True) -> None:
        if self.simulator is None:
            return
        self._fit_bounds(self.simulator.initial_machine_bounds)
        if request_frame:
            self._view_changed()

    def focus_output(self) -> None:
        if self.simulator is None:
            return
        self._fit_bounds(self.simulator.output_bounds)
        self._view_changed()

    def _fit_bounds(self, bounds: Bounds) -> None:
        self.update_idletasks()
        width = max(100, self.canvas.winfo_width())
        height = max(100, self.canvas.winfo_height())
        cells_w = max(1, bounds.width)
        cells_h = max(1, bounds.height)
        self._scale = max(
            self.MIN_ZOOM,
            min(self.MAX_ZOOM, (width - 80) / cells_w, (height - 80) / cells_h),
        )
        self._offset_x = (
            width / 2 - (bounds.min_x + bounds.max_x + 1) * self._scale / 2
        )
        self._offset_y = (
            height / 2 + (bounds.min_y + bounds.max_y + 1) * self._scale / 2
        )
        self._render_frame()

    def zoom_in(self) -> None:
        self._zoom_at(1.25, self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2)

    def zoom_out(self) -> None:
        self._zoom_at(0.8, self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2)

    def _zoom_at(self, factor: float, screen_x: float, screen_y: float) -> None:
        old_scale = self._scale
        new_scale = max(self.MIN_ZOOM, min(self.MAX_ZOOM, old_scale * factor))
        if math.isclose(new_scale, old_scale):
            return
        world_x = (screen_x - self._offset_x) / old_scale
        world_y = (self._offset_y - screen_y) / old_scale
        self._scale = new_scale
        self._offset_x = screen_x - world_x * new_scale
        self._offset_y = screen_y + world_y * new_scale
        self._view_changed()

    def _on_mousewheel(self, event: tk.Event) -> str:
        self._zoom_at(1.18 if event.delta > 0 else 1 / 1.18, event.x, event.y)
        return "break"

    def _pan_start(self, event: tk.Event) -> str:
        self.canvas.focus_set()
        self._pan_anchor = (event.x, event.y, self._offset_x, self._offset_y)
        return "break"

    def _pan_drag(self, event: tk.Event) -> str:
        if self._pan_anchor is None:
            return "break"
        x, y, offset_x, offset_y = self._pan_anchor
        self._offset_x = offset_x + event.x - x
        self._offset_y = offset_y + event.y - y
        self._render_frame()
        return "break"

    def _pan_end(self, _event: tk.Event) -> str:
        if self._pan_anchor is not None:
            self._pan_anchor = None
            self._view_changed()
        return "break"

    def pan_view(self, dx: float, dy: float, *, pixels: float) -> None:
        """Move the Preview camera smoothly using the app's held-key loop."""

        if not self._active or pixels <= 0:
            return
        self._offset_x -= float(dx) * pixels
        self._offset_y -= float(dy) * pixels
        self._simulation_visible_bounds()
        self._render_frame()
        if self._pan_refresh_after_id is None:
            self._pan_refresh_after_id = self.after(
                self.PAN_SNAPSHOT_DELAY_MS,
                self._refresh_panned_viewport,
            )

    def _refresh_panned_viewport(self) -> None:
        self._pan_refresh_after_id = None
        if self._active:
            self._view_changed()

    def finish_pan(self) -> None:
        """Commit the final held-key viewport after the last movement key."""

        if self._pan_refresh_after_id is not None:
            try:
                self.after_cancel(self._pan_refresh_after_id)
            except tk.TclError:
                pass
            self._pan_refresh_after_id = None
        if self._active:
            self._view_changed()

    def _on_canvas_configure(self, _event: tk.Event) -> None:
        if self._render_after_id is not None:
            try:
                self.after_cancel(self._render_after_id)
            except tk.TclError:
                pass
        self._render_after_id = self.after(40, self._finish_resize)

    def _finish_resize(self) -> None:
        self._render_after_id = None
        self._view_changed()

    def _view_changed(self) -> None:
        # Keep LOD state in sync immediately even while an exact step is being
        # animated. A fresh cropped simulator snapshot is requested once that
        # transition reaches its immutable target frame.
        self._simulation_visible_bounds()
        self._render_frame()
        if (
            self._operation_thread is None
            and self._animation_to_frame is None
        ):
            self._request_snapshot()

    def _visible_bounds(self) -> Bounds:
        width = max(1, self.canvas.winfo_width())
        height = max(1, self.canvas.winfo_height())
        margin = 2
        return Bounds(
            math.floor(-self._offset_x / self._scale) - margin,
            math.floor(
                (self._offset_y - height) / self._scale
            ) - margin,
            math.ceil((width - self._offset_x) / self._scale) + margin,
            math.ceil(self._offset_y / self._scale) + margin,
        )

    def _simulation_visible_bounds(self) -> Bounds:
        visible = self._visible_bounds()
        area = max(0, visible.width) * max(0, visible.height)
        self._lod_hidden = (
            self._scale < self.MIN_CELL_SCALE or area > self.MAX_DETAILED_AREA
        )
        self._last_visible = visible
        if self._lod_hidden:
            by_item_limit = math.ceil(
                math.sqrt(max(1.0, area / self.MAX_OVERVIEW_BUCKETS))
            )
            by_pixel_size = math.ceil(
                self.MIN_OVERVIEW_BUCKET_PIXELS / max(self._scale, self.MIN_ZOOM)
            )
            self._last_overview_bucket_size = max(
                1,
                by_item_limit,
                by_pixel_size,
            )
        else:
            self._last_overview_bucket_size = None
        return visible

    def _world_to_screen(self, x: float, y: float) -> tuple[float, float]:
        return self._offset_x + x * self._scale, self._offset_y - y * self._scale

    def _render_frame(self) -> None:
        if not self.winfo_exists():
            return
        self.canvas.delete("lag-heatmap-hover")
        self.canvas.delete("world")
        self._draw_grid()
        simulator = self.simulator
        if simulator is None:
            return
        self._draw_bounds(simulator.initial_machine_bounds, self.CYAN, "Machine")
        self._draw_bounds(
            simulator.drawing_output_bounds,
            self.YELLOW,
            "Drawing output",
        )
        if simulator.reset_output_bounds is not None:
            self._draw_bounds(
                simulator.reset_output_bounds,
                self.GREEN,
                "Reset blocks",
            )

        frame = self.frame
        animation_from = self._animation_from_frame
        animation_to = self._animation_to_frame
        if animation_from is not None and animation_to is not None:
            rendered_cells: tuple[PreviewCell | _RenderedCell, ...] = _interpolate_cells(
                animation_from,
                animation_to,
                self._animation_progress,
            )
            overview_frame = (
                animation_from
                if self._animation_progress < 0.5
                else animation_to
            )
        elif frame is not None:
            rendered_cells = frame.cells
            overview_frame = frame
        else:
            rendered_cells = ()
            overview_frame = None

        if self._heatmap_requested and self._heatmap is not None:
            self._draw_lag_heatmap()
        else:
            self._rendered_heatmap_scores.clear()
            self._rendered_heatmap_buckets.clear()
            self._rendered_heatmap_bucket_size = 1
            self._lag_heat_scale = None

        if self._lod_hidden:
            overview_buckets = (
                overview_frame.overview_buckets
                if overview_frame is not None
                else ()
            )
            if not overview_buckets and rendered_cells:
                overview_buckets = self._bucket_rendered_cells(rendered_cells)
            self._draw_overview_buckets(overview_buckets)
            self.canvas.create_text(
                self.canvas.winfo_width() / 2,
                24,
                text="Overview mode - zoom in to see individual cells",
                fill=self.YELLOW,
                font=("Segoe UI Semibold", 10),
                tags="world",
            )
        elif rendered_cells and self._oriented_sprites:
            for cell in rendered_cells:
                self._draw_cell(cell)
        elif rendered_cells:
            self.canvas.create_text(
                self.canvas.winfo_width() / 2,
                self.canvas.winfo_height() / 2,
                text=(
                    "The actual CMMM icons are not installed yet.\n"
                    "Launch Cell Machine Mystic Mod once, then reopen Preview."
                ),
                fill=self.YELLOW,
                justify="center",
                font=("Segoe UI Semibold", 11),
                tags="world",
            )
        elif overview_frame is not None and overview_frame.overview_buckets:
            # A detailed snapshot may still be in flight immediately after
            # zooming back in. Keep the overview visible during that handoff.
            self._draw_overview_buckets(overview_frame.overview_buckets)
        self.canvas.tag_lower("grid")
        if self.canvas.find_withtag("lag-heatmap-fill"):
            if self.canvas.find_withtag("grid"):
                self.canvas.tag_raise("lag-heatmap-fill", "grid")
            if self._lod_hidden and self.canvas.find_withtag("overview-cell"):
                self.canvas.tag_raise("lag-heatmap-fill", "overview-cell")
            elif self.canvas.find_withtag("cell-sprite"):
                self.canvas.tag_raise("cell-sprite", "lag-heatmap-fill")
        self.canvas.tag_raise("lag-heatmap-outline")
        self.canvas.tag_raise("guide")
        self.canvas.tag_raise("lag-heatmap-legend")

    @staticmethod
    def _point_workload(point: object) -> int:
        """Read weighted workload while remaining compatible with old profiles."""

        raw = getattr(point, "workload", getattr(point, "activity", 0))
        try:
            return max(0, int(round(float(raw))))
        except (TypeError, ValueError, OverflowError):
            return max(0, int(getattr(point, "activity", 0)))

    def _point_peak_workload(self, point: object) -> int:
        raw = getattr(point, "peak_tick_workload", None)
        if raw is None:
            return self._point_workload(point)
        try:
            return max(0, int(round(float(raw))))
        except (TypeError, ValueError, OverflowError):
            return self._point_workload(point)

    def _point_average_workload(self, point: object) -> float:
        raw = getattr(point, "average_tick_workload", None)
        if raw is None:
            ticks = max(1, int(getattr(self._heatmap, "ticks", 1)))
            return self._point_workload(point) / ticks
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError, OverflowError):
            ticks = max(1, int(getattr(self._heatmap, "ticks", 1)))
            return self._point_workload(point) / ticks

    @staticmethod
    def _percentile(values: tuple[int, ...], fraction: float) -> float:
        if not values:
            return 0.0
        position = (len(values) - 1) * max(0.0, min(1.0, fraction))
        lower = math.floor(position)
        upper = math.ceil(position)
        if lower == upper:
            return float(values[lower])
        weight = position - lower
        return values[lower] * (1.0 - weight) + values[upper] * weight

    @classmethod
    def _build_lag_heat_scale(cls, workloads: list[int]) -> _LagHeatScale:
        """Build a robust scale whose middle band represents normal activity.

        The previous scale clamped at the 95th percentile, which made a flat
        machine look uniformly red.  Median absolute deviation keeps isolated
        outliers useful without allowing them to wash out the rest of the map.
        """

        ordered = tuple(sorted(max(0, int(value)) for value in workloads))
        if not ordered:
            return _LagHeatScale((0, 0, 0, 0))
        if ordered[0] == ordered[-1]:
            typical = ordered[0]
            padding = max(1, math.ceil(max(1, typical) * 0.25))
            return _LagHeatScale(
                (
                    max(0, typical - padding * 2),
                    max(0, typical - padding),
                    typical,
                    typical + padding * 2,
                )
            )

        median = cls._percentile(ordered, 0.5)
        deviations = tuple(sorted(round(abs(value - median)) for value in ordered))
        mad = cls._percentile(deviations, 0.5)
        q25 = cls._percentile(ordered, 0.25)
        q75 = cls._percentile(ordered, 0.75)
        q90 = cls._percentile(ordered, 0.90)
        spread = max(
            1.0,
            1.4826 * mad,
            (q75 - q25) / 1.349,
            median * 0.20,
        )
        raw_bounds = (
            math.floor(max(0.0, median - 1.5 * spread)),
            math.floor(max(0.0, median - 0.35 * spread)),
            math.ceil(median + 0.5 * spread),
            math.ceil(max(q90, median + 1.5 * spread)),
        )
        # Zero-width bands are valid near zero.  Keeping bounds non-decreasing
        # makes the legend honest instead of inventing workloads that cannot
        # occur merely to force all five colours to appear.
        normalized: list[int] = []
        for bound in raw_bounds:
            normalized.append(max(normalized[-1] if normalized else 0, int(bound)))
        return _LagHeatScale(tuple(normalized))  # type: ignore[arg-type]

    @classmethod
    def _dominant_cause(cls, bucket: _RenderedHeatBucket) -> str:
        if any(bucket.cause_workloads):
            index = max(
                range(len(bucket.cause_workloads)),
                key=bucket.cause_workloads.__getitem__,
            )
            return cls.LAG_COUNTER_FIELDS[index][1]
        if bucket.dominant_hint:
            aliases = {
                "generator_updates": "Generators",
                "generator": "Generators",
                "rotator_updates": "Rotators",
                "rotator": "Rotators",
                "mover_updates": "Movers",
                "mover": "Movers",
                "push_visits": "Push checks",
                "push": "Push checks",
                "spawns": "Spawns",
                "spawn": "Spawns",
                "deletes": "Deletes",
                "delete": "Deletes",
                "moves": "Moves",
                "move": "Moves",
            }
            key = bucket.dominant_hint.strip().lower().replace(" ", "_")
            return aliases.get(key, bucket.dominant_hint.replace("_", " ").title())
        counters = tuple(
            (int(getattr(bucket, field)), label)
            for field, label in cls.LAG_COUNTER_FIELDS
        )
        amount, label = max(counters, default=(0, "No recorded cause"))
        return label if amount > 0 else "No recorded cause"

    def _aggregate_lag_heatmap(
        self,
        size: int,
    ) -> dict[tuple[int, int], _RenderedHeatBucket]:
        """Aggregate all profile points before viewport culling.

        Aggregating first prevents a region on a viewport edge from changing
        workload simply because half of its source points are just off-screen.
        """

        heatmap = self._heatmap
        if heatmap is None:
            return {}
        size = max(max(1, heatmap.bucket_size), int(size))
        totals: dict[tuple[int, int], list[int]] = {}
        peak_totals: dict[tuple[int, int], int] = {}
        average_totals: dict[tuple[int, int], float] = {}
        weighted_totals: dict[tuple[int, int], list[int]] = {}
        hint_votes: dict[tuple[int, int], dict[str, int]] = {}
        for point in heatmap.points:
            key = (
                math.floor(point.x / size) * size,
                math.floor(point.y / size) * size,
            )
            values = totals.setdefault(key, [0] * 10)
            workload = self._point_workload(point)
            values[0] += workload
            peak_totals[key] = (
                peak_totals.get(key, 0) + self._point_peak_workload(point)
            )
            average_totals[key] = (
                average_totals.get(key, 0.0)
                + self._point_average_workload(point)
            )
            point_events = getattr(point, "total_events", None)
            if point_events is None:
                point_events = sum(
                    int(getattr(point, field, 0))
                    for field, _label in self.LAG_COUNTER_FIELDS
                )
            values[1] += int(point_events)
            for index, (field, _label) in enumerate(
                self.LAG_COUNTER_FIELDS,
                start=2,
            ):
                values[index] += int(getattr(point, field, 0))
            values[9] += 1
            weighted = weighted_totals.setdefault(key, [0] * 7)
            breakdown = dict(getattr(point, "workload_breakdown", ()) or ())
            for index, cause in enumerate(self.LAG_CAUSE_NAMES):
                weighted[index] += int(breakdown.get(cause, 0))
            hint = str(getattr(point, "dominant_cause", "") or "").strip()
            if hint:
                votes = hint_votes.setdefault(key, {})
                votes[hint] = votes.get(hint, 0) + max(1, workload)

        result: dict[tuple[int, int], _RenderedHeatBucket] = {}
        for key, values in totals.items():
            votes = hint_votes.get(key, {})
            dominant_hint = (
                max(votes.items(), key=lambda item: (item[1], item[0]))[0]
                if votes
                else ""
            )
            result[key] = _RenderedHeatBucket(
                workload=values[0],
                peak_tick_workload=peak_totals[key],
                average_tick_workload=average_totals[key],
                total_events=values[1],
                generator_updates=values[2],
                rotator_updates=values[3],
                mover_updates=values[4],
                push_visits=values[5],
                spawns=values[6],
                deletes=values[7],
                moves=values[8],
                cause_workloads=tuple(weighted_totals[key]),  # type: ignore[arg-type]
                source_regions=values[9],
                dominant_hint=dominant_hint,
            )
        return result

    @staticmethod
    def _visible_heat_buckets(
        buckets: dict[tuple[int, int], _RenderedHeatBucket],
        visible: Bounds,
        size: int,
    ) -> dict[tuple[int, int], _RenderedHeatBucket]:
        return {
            (x, y): bucket
            for (x, y), bucket in buckets.items()
            if not (
                x + size <= visible.min_x
                or x > visible.max_x
                or y + size <= visible.min_y
                or y > visible.max_y
            )
        }

    def _draw_lag_heatmap(self) -> None:
        # This method is also called directly by zoom/pan refreshes.  Remove
        # only its own transient items so repeated draws stay bounded.
        self.canvas.delete("lag-heatmap")
        self.canvas.delete("lag-heatmap-hover")
        heatmap = self._heatmap
        if heatmap is None or not heatmap.points:
            self._rendered_heatmap_scores.clear()
            self._rendered_heatmap_buckets.clear()
            self._rendered_heatmap_bucket_size = 1
            self._lag_heat_scale = None
            return
        visible = self._last_visible or self._visible_bounds()
        base_size = max(1, heatmap.bucket_size)
        render_size = base_size
        if self._lod_hidden and self._last_overview_bucket_size is not None:
            render_size = max(render_size, self._last_overview_bucket_size)
        render_size = math.ceil(render_size / base_size) * base_size
        all_buckets = self._aggregate_lag_heatmap(render_size)
        buckets = self._visible_heat_buckets(all_buckets, visible, render_size)
        while len(all_buckets) > self.MAX_RENDERED_HEAT_BUCKETS:
            growth = max(
                2,
                math.ceil(
                    math.sqrt(
                        len(all_buckets) / self.MAX_RENDERED_HEAT_BUCKETS
                    )
                ),
            )
            render_size = math.ceil(
                (render_size * growth) / base_size
            ) * base_size
            all_buckets = self._aggregate_lag_heatmap(render_size)
            buckets = self._visible_heat_buckets(all_buckets, visible, render_size)

        # Normalize against the entire printer at this LOD, not the viewport.
        # A region therefore keeps its colour while the camera pans.
        scale = self._build_lag_heat_scale(
            [bucket.heat_score for bucket in all_buckets.values()]
        )
        self._lag_heat_scale = scale
        self._rendered_heatmap_buckets = buckets
        self._rendered_heatmap_scores = {
            key: bucket.heat_score for key, bucket in buckets.items()
        }
        self._rendered_heatmap_bucket_size = render_size
        outline_width = 2 if self._scale * render_size >= 8.0 else 1
        for (x, y), bucket in sorted(
            buckets.items(),
            key=lambda item: (item[0][1], item[0][0]),
        ):
            band = scale.band(bucket.heat_score)
            color = self.LAG_HEAT_COLORS[band]
            x1, y1 = self._world_to_screen(x, y)
            x2, y2 = self._world_to_screen(
                x + render_size,
                y + render_size,
            )
            left, right = sorted((x1, x2))
            top, bottom = sorted((y1, y2))
            # The tint is below CMMM sprites.  A separate outline is raised
            # above them later, so icons stay fully readable at every zoom.
            self.canvas.create_rectangle(
                left,
                top,
                right,
                bottom,
                fill=color,
                outline="",
                tags=("world", "lag-heatmap", "lag-heatmap-fill"),
            )
            self.canvas.create_rectangle(
                left,
                top,
                right,
                bottom,
                fill="",
                outline=color,
                width=outline_width,
                tags=("world", "lag-heatmap", "lag-heatmap-outline"),
            )
        self._draw_lag_heatmap_legend(scale)

    def _draw_lag_heatmap_legend(self, scale: _LagHeatScale) -> None:
        approximate = bool(getattr(self._heatmap, "approximate", False))
        title = (
            "APPROXIMATE  -  PEAK WORK / TICK  -  FULL PRINTER SCALE"
            if approximate
            else "PREDICTED PEAK WORK / TICK  -  FULL PRINTER SCALE"
        )
        self.canvas.create_rectangle(
            14,
            12,
            624,
            72,
            fill="#121820",
            outline="#394656",
            width=1,
            tags=("world", "lag-heatmap", "lag-heatmap-legend"),
        )
        self.canvas.create_text(
            26,
            24,
            anchor="w",
            text=title,
            fill=self.YELLOW if approximate else self.TEXT,
            font=("Segoe UI Semibold", 9),
            tags=("world", "lag-heatmap", "lag-heatmap-legend"),
        )
        x = 26
        for band, (color, label) in enumerate(
            zip(self.LAG_HEAT_COLORS, self.LAG_HEAT_LABELS, strict=True)
        ):
            self.canvas.create_rectangle(
                x,
                43,
                x + 13,
                58,
                fill=color,
                outline="",
                tags=("world", "lag-heatmap", "lag-heatmap-legend"),
            )
            self.canvas.create_text(
                x + 18,
                50,
                anchor="w",
                text=f"{label}  {scale.range_text(band)}",
                fill=self.MUTED,
                font=("Segoe UI", 8),
                tags=("world", "lag-heatmap", "lag-heatmap-legend"),
            )
            x += 118

    def _bucket_rendered_cells(
        self,
        cells: tuple[PreviewCell | _RenderedCell, ...],
    ) -> tuple[PreviewOverviewBucket, ...]:
        """Create a temporary overview from the last detailed frame."""

        size = self._last_overview_bucket_size or 1
        counts: dict[tuple[int, int], list[int]] = {}
        for cell in cells:
            bucket_x = math.floor(cell.x / size) * size
            bucket_y = math.floor(cell.y / size) * size
            count = counts.setdefault((bucket_x, bucket_y), [0, 0])
            count[0] += 1
            count[1] += int(cell.cell_type == 3)
        return tuple(
            PreviewOverviewBucket(x, y, size, count, movers)
            for (x, y), (count, movers) in sorted(
                counts.items(),
                key=lambda item: (item[0][1], item[0][0]),
            )
        )

    def _draw_overview_buckets(
        self,
        buckets: tuple[PreviewOverviewBucket, ...],
    ) -> None:
        """Render a bounded low-detail silhouette without creating cell sprites."""

        for bucket in buckets:
            x1, y1 = self._world_to_screen(bucket.min_x, bucket.min_y)
            x2, y2 = self._world_to_screen(
                bucket.min_x + bucket.size,
                bucket.min_y + bucket.size,
            )
            left, right = sorted((x1, x2))
            top, bottom = sorted((y1, y2))
            occupancy = min(
                1.0,
                bucket.cell_count / max(1, bucket.size * bucket.size),
            )
            if bucket.mover_count:
                fill = self.CYAN if occupancy >= 0.35 else "#3596B8"
            else:
                fill = "#A4B7C7" if occupancy >= 0.35 else "#60798C"
            self.canvas.create_rectangle(
                left,
                top,
                right,
                bottom,
                fill=fill,
                outline="",
                tags=("world", "overview-cell"),
            )

    def _draw_grid(self) -> None:
        if self._scale < 5:
            return
        visible = self._visible_bounds()
        if visible.width > 320 or visible.height > 320:
            return
        for x in range(visible.min_x, visible.max_x + 2):
            sx, _ = self._world_to_screen(x, 0)
            self.canvas.create_line(
                sx,
                0,
                sx,
                self.canvas.winfo_height(),
                fill=self.GRID,
                tags=("world", "grid"),
            )
        for y in range(visible.min_y, visible.max_y + 2):
            _, sy = self._world_to_screen(0, y)
            self.canvas.create_line(
                0,
                sy,
                self.canvas.winfo_width(),
                sy,
                fill=self.GRID,
                tags=("world", "grid"),
            )

    def _draw_bounds(self, bounds: Bounds, color: str, label: str) -> None:
        x1, y1 = self._world_to_screen(bounds.min_x, bounds.min_y)
        x2, y2 = self._world_to_screen(bounds.max_x + 1, bounds.max_y + 1)
        left, right = sorted((x1, x2))
        top, bottom = sorted((y1, y2))
        self.canvas.create_rectangle(
            left,
            top,
            right,
            bottom,
            outline=color,
            width=3,
            tags=("world", "guide"),
        )
        if self._scale >= 2:
            self.canvas.create_text(
                left + 5,
                top - 6,
                text=label,
                anchor="sw",
                fill=color,
                font=("Segoe UI Semibold", 9),
                tags=("world", "guide"),
            )

    def _draw_cell(self, cell: PreviewCell | _RenderedCell) -> None:
        sprite = self._scaled_sprite(cell.cell_type, cell.direction)
        if sprite is None:
            return
        center_x, center_y = self._world_to_screen(
            cell.x + 0.5,
            cell.y + 0.5,
        )
        self.canvas.create_image(
            center_x,
            center_y,
            image=sprite,
            tags=("world", "cell-sprite", f"cell-type-{cell.cell_type}"),
        )

    def _update_stats(self) -> None:
        frame = self.frame
        simulator = self.simulator
        if frame is None or simulator is None:
            return
        if self._heatmap_requested and self._heatmap is not None:
            heatmap = self._heatmap
            sample_kind = (
                "Quick structural estimate"
                if getattr(heatmap, "approximate", False)
                else "Simulated sample"
            )
            self.tick_var.set(
                f"{sample_kind}: ticks "
                f"{frame.tick + getattr(heatmap, 'warmup_ticks', 0) + 1:,}-"
                f"{frame.tick + getattr(heatmap, 'warmup_ticks', 0) + heatmap.ticks:,}"
            )
            self.progress_var.set(
                "Predicted work per tick - not measured FPS"
            )
            region_word = "cells" if heatmap.bucket_size == 1 else "regions"
            hottest_region = max(
                (
                    self._point_peak_workload(point)
                    for point in heatmap.points
                ),
                default=0,
            )
            self.stats_var.set(
                f"{heatmap.workload:,} predicted work units   •   "
                f"average {heatmap.average_tick_workload:,.1f}/tick   •   "
                f"hottest region {hottest_region:,}/tick   •   "
                f"{len(heatmap.points):,} active {region_word}   •   "
                f"Zoom {self._scale:.2f}px/cell"
            )
            return
        self.tick_var.set(
            f"Tick {frame.tick:,} / {simulator.plan.first_complete_tick:,}"
        )
        complete = simulator.plan.first_complete_tick
        progress = 100 if complete <= 0 else min(100, round(frame.tick / complete * 100))
        self.progress_var.set(f"Output progress: {progress}%")
        shown = len(frame.cells)
        detail = "overview" if self._lod_hidden else f"{shown:,} visible"
        self.stats_var.set(
            f"{frame.live_cell_count:,} live cells   •   "
            f"{frame.mover_count:,} movers   •   {detail}   •   "
            f"Zoom {self._scale:.2f}px/cell"
        )

    def _draw_heatmap_hover(
        self,
        screen_x: int,
        screen_y: int,
        bucket: _RenderedHeatBucket,
        size: int,
    ) -> None:
        scale = self._lag_heat_scale
        if scale is None:
            return
        band = scale.band(bucket.heat_score)
        label = self.LAG_HEAT_LABELS[band]
        color = self.LAG_HEAT_COLORS[band]
        dominant = self._dominant_cause(bucket)
        region = "1 cell" if size == 1 else f"{size}x{size} region"
        summary = (
            f"{label}  |  Peak/tick {bucket.peak_tick_workload:,}  |  "
            f"Average/tick {bucket.average_tick_workload:,.1f}  |  "
            f"Dominant: {dominant}  |  {region}"
        )
        breakdown = (
            f"Generators {bucket.generator_updates:,}    "
            f"Rotators {bucket.rotator_updates:,}    "
            f"Movers {bucket.mover_updates:,}    "
            f"Push checks {bucket.push_visits:,}\n"
            f"Spawns {bucket.spawns:,}    Deletes {bucket.deletes:,}    "
            f"Moves {bucket.moves:,}    Raw events {bucket.total_events:,}    "
            f"Total work {bucket.workload:,}"
        )
        width = 500
        height = 78
        x = screen_x + 16
        y = screen_y + 16
        canvas_width = max(1, self.canvas.winfo_width())
        canvas_height = max(1, self.canvas.winfo_height())
        if x + width > canvas_width - 8:
            x = max(8, screen_x - width - 16)
        if y + height > canvas_height - 8:
            y = max(8, screen_y - height - 16)
        self.canvas.create_rectangle(
            x,
            y,
            x + width,
            y + height,
            fill="#121820",
            outline=color,
            width=2,
            tags=("lag-heatmap-hover",),
        )
        self.canvas.create_text(
            x + 10,
            y + 9,
            anchor="nw",
            text=summary,
            fill=self.TEXT,
            font=("Segoe UI Semibold", 9),
            tags=("lag-heatmap-hover",),
        )
        self.canvas.create_text(
            x + 10,
            y + 33,
            anchor="nw",
            text=breakdown,
            fill=self.MUTED,
            font=("Consolas", 8),
            tags=("lag-heatmap-hover",),
        )
        self.canvas.tag_raise("lag-heatmap-hover")

    def _on_motion(self, event: tk.Event) -> None:
        self.canvas.delete("lag-heatmap-hover")
        world_x = math.floor((event.x - self._offset_x) / self._scale)
        world_y = math.floor((self._offset_y - event.y) / self._scale)
        heatmap = self._heatmap
        if self._heatmap_requested and heatmap is not None:
            size = max(1, self._rendered_heatmap_bucket_size)
            bucket = (
                math.floor(world_x / size) * size,
                math.floor(world_y / size) * size,
            )
            rendered = self._rendered_heatmap_buckets.get(bucket)
            workload = rendered.workload if rendered is not None else 0
            region = "" if size == 1 else f"  |  {size}x{size} region"
            if rendered is not None:
                dominant = self._dominant_cause(rendered)
                self.cursor_var.set(
                    f"Cell {world_x:,}, {world_y:,}{region}  |  "
                    f"peak {rendered.peak_tick_workload:,}/tick  |  "
                    f"avg {rendered.average_tick_workload:,.1f}/tick  |  "
                    f"total {workload:,}  |  {dominant}"
                )
                self._draw_heatmap_hover(event.x, event.y, rendered, size)
            else:
                self.cursor_var.set(
                    f"Cell {world_x:,}, {world_y:,}{region}  |  no workload"
                )
        else:
            self.cursor_var.set(f"Cell {world_x:,}, {world_y:,}")
