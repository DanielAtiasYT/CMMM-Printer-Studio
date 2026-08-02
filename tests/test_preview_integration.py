from __future__ import annotations

import threading
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_support import SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.app import PrinterStudioApp
from cmmm_printer_studio.canvas_view import SelectionClipboard
from cmmm_printer_studio.model import Bounds, PixelCommand
from cmmm_printer_studio.preview_view import (
    PrinterPreviewView,
    _interpolate_cells,
)
from cmmm_printer_studio.printer_preview import (
    PreviewCell,
    PreviewFrame,
    PreviewOverviewBucket,
    PrinterPreviewSimulator,
)
from cmmm_printer_studio.settings import AppSettings


def descendants(widget: tk.Misc):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def relative_box(
    widget: tk.Misc,
    ancestor: tk.Misc,
) -> tuple[int, int, int, int]:
    x = 0
    y = 0
    current: tk.Misc | None = widget
    while current is not ancestor:
        assert current is not None
        x += current.winfo_x()
        y += current.winfo_y()
        current = current.master
    return x, y, widget.winfo_width(), widget.winfo_height()


class _RecordingSimulator:
    """Small thread-safe simulator double for view scheduling tests."""

    def __init__(self, *, complete_tick: int = 3) -> None:
        self.plan = SimpleNamespace(first_complete_tick=complete_tick)
        self.initial_machine_bounds = Bounds(0, 0, 9, 7)
        self.output_bounds = Bounds(20, 1, 24, 4)
        self.drawing_output_bounds = Bounds(20, 1, 22, 4)
        self.reset_output_bounds = Bounds(23, 1, 24, 4)
        self.tick = 0
        self.snapshot_bounds: list[Bounds | None] = []
        self.step_bounds: list[Bounds | None] = []
        self.snapshot_bucket_sizes: list[int | None] = []
        self.step_bucket_sizes: list[int | None] = []
        self._lock = threading.Lock()

    def _frame(
        self,
        visible: Bounds | None,
        overview_bucket_size: int | None = None,
    ) -> PreviewFrame:
        all_cells = (
            PreviewCell(1, 3, 0, 1 + self.tick, 1),
            PreviewCell(2, 0, 1, 200, 200),
        )
        visible_cells = (
            all_cells
            if visible is None
            else tuple(
                cell for cell in all_cells if visible.contains(cell.x, cell.y)
            )
        )
        if overview_bucket_size is None:
            cells = visible_cells
            overview_buckets = ()
        else:
            counts: dict[tuple[int, int], list[int]] = {}
            for cell in visible_cells:
                min_x = (cell.x // overview_bucket_size) * overview_bucket_size
                min_y = (cell.y // overview_bucket_size) * overview_bucket_size
                count = counts.setdefault((min_x, min_y), [0, 0])
                count[0] += 1
                count[1] += int(cell.cell_type == 3)
            cells = ()
            overview_buckets = tuple(
                PreviewOverviewBucket(x, y, overview_bucket_size, count, movers)
                for (x, y), (count, movers) in sorted(
                    counts.items(),
                    key=lambda item: (item[0][1], item[0][0]),
                )
            )
        return PreviewFrame(
            tick=self.tick,
            world_width=300,
            world_height=300,
            playing=False,
            cells=cells,
            live_cell_count=len(all_cells),
            mover_count=1,
            overview_buckets=overview_buckets,
        )

    def snapshot(
        self,
        visible: Bounds | None = None,
        *,
        overview_bucket_size: int | None = None,
    ) -> PreviewFrame:
        with self._lock:
            self.snapshot_bounds.append(visible)
            self.snapshot_bucket_sizes.append(overview_bucket_size)
            return self._frame(visible, overview_bucket_size)

    def step(
        self,
        ticks: int = 1,
        *,
        visible: Bounds | None = None,
        overview_bucket_size: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PreviewFrame:
        if cancel_event is not None and cancel_event.is_set():
            raise AssertionError("cancelled step should not mutate")
        with self._lock:
            self.step_bounds.append(visible)
            self.step_bucket_sizes.append(overview_bucket_size)
            self.tick += ticks
            return self._frame(visible, overview_bucket_size)

    def reset(
        self,
        *,
        visible: Bounds | None = None,
        overview_bucket_size: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PreviewFrame:
        if cancel_event is not None and cancel_event.is_set():
            raise AssertionError("cancelled reset should not mutate")
        with self._lock:
            self.tick = 0
            return self._frame(visible, overview_bucket_size)


class _BlockingSimulator(_RecordingSimulator):
    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()

    def step(
        self,
        ticks: int = 1,
        *,
        visible: Bounds | None = None,
        overview_bucket_size: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PreviewFrame:
        self.started.set()
        self.release.wait(timeout=2)
        return super().step(
            ticks,
            visible=visible,
            overview_bucket_size=overview_bucket_size,
            cancel_event=None,
        )


class PreviewTkTestCase(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.root.withdraw()

    def tearDown(self) -> None:
        root = getattr(self, "root", None)
        if root is None:
            return
        try:
            pending = root.tk.splitlist(root.tk.call("after", "info"))
            for identifier in pending:
                root.after_cancel(identifier)
            root.update_idletasks()
            root.destroy()
        except tk.TclError:
            pass

    def pump_until(
        self,
        predicate,
        *,
        timeout: float = 4.0,
        message: str = "timed out waiting for Tk state",
    ) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return
            time.sleep(0.004)
        self.root.update()
        self.assertTrue(predicate(), message)

    def make_app(self) -> PrinterStudioApp:
        with patch(
            "cmmm_printer_studio.app.load_settings",
            return_value=AppSettings(),
        ):
            return PrinterStudioApp(self.root)

    @staticmethod
    def add_pixels(
        app: PrinterStudioApp,
        pixels: set[tuple[int, int]],
    ) -> None:
        before = {pixel: app.bitmap.has(*pixel) for pixel in pixels}
        for x, y in pixels:
            app.bitmap.set(x, y, True)
        app._on_canvas_command(
            PixelCommand(
                label="preview integration drawing",
                before=before,
                after={pixel: True for pixel in pixels},
            )
        )
        if app._plan_after_id is not None:
            try:
                app.root.after_cancel(app._plan_after_id)
            except tk.TclError:
                pass
            app._plan_after_id = None
        app._refresh_plan()

    def prepared_app(
        self,
        pixels: set[tuple[int, int]] | None = None,
    ) -> tuple[PrinterStudioApp, PrinterPreviewSimulator]:
        app = self.make_app()
        self.add_pixels(app, pixels or {(0, 0), (2, 1)})
        assert app.current_plan is not None
        simulator = PrinterPreviewSimulator.from_plan(app.current_plan)
        return app, simulator

    def open_with_simulator(
        self,
        app: PrinterStudioApp,
        simulator: PrinterPreviewSimulator,
    ) -> None:
        with patch.object(
            PrinterPreviewSimulator,
            "from_plan",
            return_value=simulator,
        ):
            app.show_printer_preview()
            self.pump_until(
                lambda: (
                    app.preview_view is not None
                    and app.preview_view.simulator is simulator
                    and app.preview_view.frame is not None
                ),
                message="preview builder or initial snapshot did not finish",
            )


class PrinterPreviewIntegrationTests(PreviewTkTestCase):
    def test_preview_is_same_root_full_window_and_back_is_top_right_only(
        self,
    ) -> None:
        app, simulator = self.prepared_app()
        self.root.geometry("1080x680")
        self.root.deiconify()
        self.root.update()

        editor_go_back = [
            widget
            for widget in descendants(self.root)
            if isinstance(widget, tk.Button)
            and str(widget["text"]) == "GO BACK  [ESC]"
            and widget.winfo_ismapped()
        ]
        self.assertEqual(editor_go_back, [])

        self.open_with_simulator(app, simulator)
        assert app.preview_view is not None
        self.root.update()

        self.assertEqual(app.active_view, "preview")
        self.assertIs(app.preview_view.master, self.root)
        self.assertFalse(app.editor_view.winfo_ismapped())
        self.assertTrue(app.preview_view.winfo_ismapped())
        self.assertFalse(
            any(isinstance(widget, tk.Toplevel) for widget in descendants(self.root))
        )
        self.assertEqual(str(self.root.cget("menu")), "")
        self.assertEqual(str(app.preview_view.back_button["text"]), "GO BACK  [ESC]")
        self.assertTrue(app.preview_view.back_button.winfo_ismapped())

        x, y, width, height = relative_box(
            app.preview_view.back_button,
            self.root,
        )
        self.assertGreater(x, self.root.winfo_width() // 2)
        self.assertLess(y, 80)
        self.assertGreaterEqual(width, app.preview_view.back_button.winfo_reqwidth())
        self.assertGreaterEqual(height, app.preview_view.back_button.winfo_reqheight())
        self.assertLessEqual(x + width, self.root.winfo_width())
        self.assertLessEqual(y + height, self.root.winfo_height())

        visible_controls = {
            str(widget["text"]): widget
            for widget in descendants(app.preview_view)
            if isinstance(widget, tk.Button) and widget.winfo_ismapped()
        }
        for label in (
            "GO BACK  [ESC]",
            "PLAY  [SPACE]",
            "STEP  [RIGHT]",
            "RESET  [R]",
            "FIT MACHINE  [F]",
            "FOCUS OUTPUT  [O]",
            "+",
        ):
            with self.subTest(control=label):
                self.assertIn(label, visible_controls)
                control = visible_controls[label]
                cx, cy, cw, ch = relative_box(control, self.root)
                self.assertGreater(cw, 1)
                self.assertGreater(ch, 1)
                self.assertGreaterEqual(cx, 0)
                self.assertGreaterEqual(cy, 0)
                self.assertLessEqual(cx + cw, self.root.winfo_width())
                self.assertLessEqual(cy + ch, self.root.winfo_height())

        app.preview_view.back_button.invoke()
        self.root.update()
        self.assertEqual(app.active_view, "editor")
        self.assertTrue(app.editor_view.winfo_ismapped())
        self.assertFalse(app.preview_view.winfo_ismapped())
        self.assertFalse(app.preview_view.back_button.winfo_ismapped())
        self.assertNotEqual(str(self.root.cget("menu")), "")

    def test_escape_restores_active_paste_and_all_editor_state(self) -> None:
        app, simulator = self.prepared_app({(0, 0), (2, 1), (9, 7)})
        self.root.geometry("1080x680")
        self.root.deiconify()
        self.root.update()
        app.select_tool("select")
        clipboard = SelectionClipboard(
            width=4,
            height=3,
            pixels=((1, 0), (2, 1)),
        )
        app.canvas.load_selection_clipboard(
            clipboard.width,
            clipboard.height,
            clipboard.pixels,
        )
        app.canvas.keyboard_cursor = (30, 40)
        self.assertTrue(app.canvas.begin_paste())
        self.assertTrue(app.canvas.transform_selection("rotate_right"))
        app.canvas.zoom = 17.5
        app.canvas.pan_x = 143.25
        app.canvas.pan_y = -88.75
        state_before = self._editor_state(app)

        self.open_with_simulator(app, simulator)
        assert app.preview_view is not None
        app.preview_view.canvas.focus_force()
        self.root.update()
        app.preview_view.canvas.event_generate("<KeyPress-Escape>")
        self.pump_until(lambda: app.active_view == "editor")

        self.assertEqual(self._editor_state(app), state_before)
        self.assertEqual(app.canvas.placement_mode, "paste")
        self.assertEqual(app.canvas._placement_payload.width, 3)
        self.assertEqual(app.canvas._placement_payload.height, 4)
        self.assertTrue(app.canvas.find_withtag("placement-preview"))

    def test_back_button_restores_active_move_without_committing_it(self) -> None:
        app, simulator = self.prepared_app({(10, 20), (11, 21), (80, -4)})
        self.root.geometry("1080x680")
        self.root.deiconify()
        self.root.update()
        app.select_tool("select")
        app.canvas.selection = Bounds(10, 20, 12, 22)
        app.copy_selection()
        self.assertTrue(app.canvas.begin_move())
        app.canvas._placement_target = (31, 42)
        app.canvas.zoom = 11.25
        app.canvas.pan_x = -320.5
        app.canvas.pan_y = 99.75
        state_before = self._editor_state(app)

        self.open_with_simulator(app, simulator)
        assert app.preview_view is not None
        app.preview_view.back_button.invoke()
        self.root.update()

        self.assertEqual(app.active_view, "editor")
        self.assertEqual(self._editor_state(app), state_before)
        self.assertEqual(app.canvas.placement_mode, "move")
        self.assertEqual(set(app.bitmap.iter_pixels()), {(10, 20), (11, 21), (80, -4)})

    @staticmethod
    def _editor_state(app: PrinterStudioApp) -> tuple[object, ...]:
        return (
            tuple(sorted(app.bitmap.iter_pixels())),
            app.dirty,
            tuple(app.history._undo),
            tuple(app.history._redo),
            app.canvas.tool,
            app.canvas.zoom,
            app.canvas.pan_x,
            app.canvas.pan_y,
            app.canvas.keyboard_cursor,
            app.canvas.selection,
            app.canvas.selection_visible,
            app.canvas.selection_clipboard,
            app.canvas.placement_mode,
            app.canvas._placement_payload,
            app.canvas.placement_target,
            app.canvas._placement_offset,
            app.canvas._move_source_pixels,
        )

    def test_editor_shortcuts_stay_blocked_but_preview_wasd_is_enabled(
        self,
    ) -> None:
        app, simulator = self.prepared_app({(0, 0), (1, 0)})
        app.select_tool("select")
        app.canvas.selection = Bounds(0, 0, 1, 0)
        app.copy_selection()
        self.assertTrue(app.canvas.begin_paste())
        state_before = self._editor_state(app)
        self.open_with_simulator(app, simulator)

        event = SimpleNamespace(state=0, keysym="q", char="q", keycode=0x51)
        with (
            patch.object(app, "show_text") as show_text,
            patch.object(app, "fit") as fit,
            patch.object(app.canvas, "transform_selection", wraps=app.canvas.transform_selection) as transform,
        ):
            self.assertIsNone(app._tool_shortcut(event, "draw"))
            self.assertIsNone(app._command_shortcut(event, app.undo))
            self.assertIsNone(app._text_shortcut(event))
            self.assertIsNone(app._fit_shortcut(event))
            self.assertIsNone(app._selection_transform_shortcut(event, "left"))
            self.assertEqual(app._pan_key_press(event, "w"), "break")
            show_text.assert_not_called()
            fit.assert_not_called()
            transform.assert_not_called()

        self.assertEqual(self._editor_state(app), state_before)
        self.assertEqual(app._pan_keys, {"w"})
        app._stop_pan_loop(clear_keys=True)

    def test_preview_wasd_reuses_smooth_camera_and_live_ctrl_speed(self) -> None:
        app, simulator = self.prepared_app({(0, 0), (1, 0)})
        self.open_with_simulator(app, simulator)
        assert app.preview_view is not None
        editor_pan = (app.canvas.pan_x, app.canvas.pan_y)

        event = SimpleNamespace(state=0)
        self.assertEqual(app._pan_key_press(event, "d"), "break")
        app._stop_pan_loop()
        with patch.object(app.preview_view, "pan_view") as preview_pan:
            app._advance_pan(0.1)
            normal_distance = app.settings.pan_pixels * app.PAN_SPEED_SCALE * 0.1
            preview_pan.assert_called_once_with(1.0, 0.0, pixels=normal_distance)

            app._pan_control_press(event)
            app._advance_pan(0.1)
            fast_distance = normal_distance * app.settings.fast_pan_multiplier
            self.assertEqual(preview_pan.call_args_list[-1].kwargs["pixels"], fast_distance)

        self.assertEqual((app.canvas.pan_x, app.canvas.pan_y), editor_pan)
        self.assertEqual(app._pan_key_release(event, "d"), "break")
        self.assertEqual(app._pan_keys, set())

        # Speed shortcuts are app-wide inside Preview, including when keyboard
        # focus is on one of the visible controls instead of the canvas.
        app.preview_view.speed_var.set("1x")
        app.preview_view.back_button.focus_force()
        self.root.update()
        speed_event = SimpleNamespace(keysym="period", char=".", keycode=0xBE)
        self.assertEqual(app._global_keypress(speed_event), "break")
        self.assertEqual(app.preview_view.speed_var.get(), "2x")
        self.assertEqual(app._global_keyrelease(speed_event), "break")

    def test_return_during_background_build_discards_stale_success(self) -> None:
        app, simulator = self.prepared_app()
        started = threading.Event()
        release = threading.Event()

        def late_success(*_args, **_kwargs):
            started.set()
            release.wait(timeout=2)
            return simulator

        with patch.object(
            PrinterPreviewSimulator,
            "from_plan",
            side_effect=late_success,
        ):
            app.show_printer_preview()
            self.assertTrue(started.wait(timeout=1), "preview worker did not start")
            old_session = app._preview_session_id
            old_queue = app._preview_queue
            self.assertIsNotNone(old_queue)
            app.hide_printer_preview()
            release.set()
            self.pump_until(
                lambda: old_queue is not None and not old_queue.empty(),
                message="late preview worker did not publish its result",
            )
            assert old_queue is not None
            app._poll_printer_preview(old_session, old_queue)

        self.assertEqual(app.active_view, "editor")
        self.assertTrue(app.editor_view.winfo_manager())
        self.assertIsNone(app.preview_view.simulator)
        self.assertIsNone(app._preview_queue)
        self.assertIsNone(app._preview_after_id)


class PrinterPreviewViewTests(PreviewTkTestCase):
    def make_view(self) -> PrinterPreviewView:
        view = PrinterPreviewView(self.root, on_back=lambda: None)
        view.pack(fill="both", expand=True)
        self.root.geometry("1080x680")
        self.root.deiconify()
        view.activate()
        self.root.update()
        return view

    def wait_idle(self, view: PrinterPreviewView) -> None:
        self.pump_until(
            lambda: (
                view._operation_thread is None
                and view._poll_after_id is None
                and view._animation_after_id is None
                and view._animation_to_frame is None
            ),
            message="preview operation did not become idle",
        )

    def test_world_y_is_rendered_upright_and_zoom_keeps_its_anchor(self) -> None:
        view = self.make_view()
        view._offset_x = 100.0
        view._offset_y = 240.0
        view._scale = 10.0

        self.assertEqual(view._world_to_screen(2, 3), (120.0, 210.0))
        self.assertLess(
            view._world_to_screen(2, 4)[1],
            view._world_to_screen(2, 3)[1],
            "higher CMMM world rows must be higher on screen",
        )

        anchor_x, anchor_y = 315.0, 275.0
        world_before = (
            (anchor_x - view._offset_x) / view._scale,
            (view._offset_y - anchor_y) / view._scale,
        )
        view._zoom_at(1.25, anchor_x, anchor_y)
        world_after = (
            (anchor_x - view._offset_x) / view._scale,
            (view._offset_y - anchor_y) / view._scale,
        )
        self.assertAlmostEqual(world_before[0], world_after[0])
        self.assertAlmostEqual(world_before[1], world_after[1])

    def test_preview_pan_is_continuous_and_refreshes_final_viewport(self) -> None:
        view = self.make_view()
        simulator = _RecordingSimulator()
        view.load_simulator(simulator)  # type: ignore[arg-type]
        self.wait_idle(view)
        start_x, start_y = view._offset_x, view._offset_y

        view.pan_view(0.6, -0.8, pixels=50.0)
        self.assertAlmostEqual(view._offset_x, start_x - 30.0)
        self.assertAlmostEqual(view._offset_y, start_y + 40.0)
        self.assertIsNotNone(view._pan_refresh_after_id)

        view.finish_pan()
        self.assertIsNone(view._pan_refresh_after_id)
        self.wait_idle(view)
        self.assertEqual(simulator.snapshot_bounds[-1], view._last_visible)

    def test_speed_menu_hotkeys_chord_and_high_speed_cadence(self) -> None:
        view = self.make_view()
        simulator = _RecordingSimulator()
        view.load_simulator(simulator)  # type: ignore[arg-type]
        self.wait_idle(view)

        menu = view.speed_menu["menu"]
        end = menu.index("end")
        assert end is not None
        labels = tuple(menu.entrycget(index, "label") for index in range(end + 1))
        self.assertEqual(labels, view.SPEEDS)

        faster = SimpleNamespace(keysym="period", char=".", keycode=0xBE)
        slower = SimpleNamespace(keysym="less", char="<", keycode=0xBC)
        self.assertEqual(view._preview_key_press(faster), "break")
        self.assertEqual(view.speed_var.get(), "2x")
        # OS auto-repeat must not skip through the speed ladder.
        view._preview_key_press(faster)
        self.assertEqual(view.speed_var.get(), "2x")
        view._preview_key_release(faster)

        view.speed_var.set("8x")
        view._preview_key_press(slower)
        self.assertEqual(view.speed_var.get(), "4x")
        view._preview_key_press(faster)
        self.assertEqual(view.speed_var.get(), "1x")
        view._preview_key_release(slower)
        view._preview_key_release(faster)

        physical_period = SimpleNamespace(keysym="NoSymbol", char="", keycode=0xBE)
        view._preview_key_press(physical_period)
        self.assertEqual(view.speed_var.get(), "2x")
        view._preview_focus_out(SimpleNamespace())
        self.assertEqual(view._speed_keys_down, set())

        view.speed_var.set("32x")
        self.assertEqual(view._play_tick_batch(), 4)
        self.assertEqual(view._operation_poll_delay_ms(), 1)
        view._animation_from_frame = simulator._frame(None)
        simulator.tick = 4
        view._animation_to_frame = simulator._frame(None)
        self.assertAlmostEqual(view._animation_duration_seconds(), 0.015)
        self.assertLess(view._animation_frame_delay_ms(), view.ANIMATION_FRAME_MS)
        view._clear_animation()

        view._playing = True
        with patch.object(view, "_start_operation") as start_operation:
            view._play_tick()
        start_operation.assert_called_once()
        self.assertEqual(start_operation.call_args.args, ("step", 4))
        self.assertIsInstance(
            start_operation.call_args.kwargs["playback_deadline"],
            float,
        )

        view._play_deadline = 10.0
        catch_up_ticks, catch_up_deadline = view._plan_play_step(now=10.1)
        self.assertGreater(catch_up_ticks, 4)
        self.assertGreaterEqual(
            catch_up_deadline,
            10.1 + view.MIN_PLAY_ANIMATION_SECONDS,
        )

    def test_exact_sprite_rotation_is_clockwise_without_mirroring(self) -> None:
        view = self.make_view()
        source = tk.PhotoImage(master=view, width=2, height=2)
        source.put("#ff0000", to=(0, 0))
        source.put("#00ff00", to=(1, 0))
        source.put("#0000ff", to=(0, 1))
        source.put("#ffffff", to=(1, 1))

        clockwise = view._rotate_photo_clockwise(source, 1)
        self.assertEqual(clockwise.get(1, 0), (255, 0, 0))
        self.assertEqual(clockwise.get(1, 1), (0, 255, 0))
        self.assertEqual(clockwise.get(0, 0), (0, 0, 255))
        self.assertEqual(clockwise.get(0, 1), (255, 255, 255))

    def test_preview_guides_use_yellow_drawing_and_green_reset_regions(self) -> None:
        view = self.make_view()
        simulator = _RecordingSimulator()
        view.load_simulator(simulator)  # type: ignore[arg-type]
        self.wait_idle(view)

        outlines = {
            view.canvas.itemcget(item, "outline")
            for item in view.canvas.find_withtag("world")
            if view.canvas.type(item) == "rectangle"
        }
        self.assertIn(view.YELLOW.lower(), {color.lower() for color in outlines})
        self.assertIn("#79e39b", {color.lower() for color in outlines})

        if not view._oriented_sprites:
            self.skipTest("original CMMM Default icon pack is not installed")
        self.assertTrue(view.canvas.find_withtag("cell-sprite"))
        cell_items = [
            item
            for item in view.canvas.find_withtag("world")
            if any(
                tag.startswith("cell-type-")
                for tag in view.canvas.gettags(item)
            )
        ]
        self.assertTrue(cell_items)
        self.assertTrue(
            all(view.canvas.type(item) == "image" for item in cell_items)
        )

    def test_interpolation_matches_stable_ids_at_fractional_positions(self) -> None:
        previous = PreviewFrame(
            tick=4,
            world_width=20,
            world_height=20,
            playing=False,
            cells=(
                PreviewCell(10, 3, 0, 2, 5),
                PreviewCell(11, 8, 0, 7, 5),
            ),
            live_cell_count=2,
            mover_count=1,
        )
        current = PreviewFrame(
            tick=5,
            world_width=20,
            world_height=20,
            playing=False,
            cells=(
                PreviewCell(10, 3, 0, 3, 5),
                PreviewCell(12, 3, 1, 9, 5),
            ),
            live_cell_count=2,
            mover_count=2,
        )

        quarter = {
            cell.cell_id: cell
            for cell in _interpolate_cells(previous, current, 0.25)
        }
        self.assertEqual(quarter[10].x, 2.25)
        self.assertEqual(quarter[10].y, 5.0)
        self.assertEqual(quarter[11].x, 7.0)
        self.assertEqual(quarter[12].x, 9.0)

        finished = {
            cell.cell_id: cell
            for cell in _interpolate_cells(previous, current, 1.0)
        }
        self.assertEqual(finished[10].x, 3.0)
        self.assertNotIn(11, finished)

    def test_manual_step_renders_intermediate_positions_before_exact_tick(self) -> None:
        view = self.make_view()
        simulator = _RecordingSimulator(complete_tick=5)
        view.load_simulator(simulator)  # type: ignore[arg-type]
        self.wait_idle(view)

        drawn_x: list[float] = []
        original_draw = view._draw_cell

        def recording_draw(cell):
            if cell.cell_id == 1:
                drawn_x.append(float(cell.x))
            original_draw(cell)

        view._draw_cell = recording_draw  # type: ignore[method-assign]
        view.step()
        self.pump_until(
            lambda: any(1.0 < x < 2.0 for x in drawn_x),
            message="step snapped without a fractional render position",
        )
        # The immutable exact frame is committed only after its visual motion.
        self.assertEqual(view.frame.tick, 0)
        self.wait_idle(view)
        self.assertEqual(view.frame.tick, 1)
        self.assertAlmostEqual(drawn_x[-1], 2.0)
        self.assertGreaterEqual(
            len({round(x, 3) for x in drawn_x if 1.0 <= x <= 2.0}),
            3,
        )

    def test_speed_change_applies_during_current_smooth_transition(self) -> None:
        view = self.make_view()
        simulator = _RecordingSimulator(complete_tick=5)
        view.load_simulator(simulator)  # type: ignore[arg-type]
        self.wait_idle(view)

        view.speed_var.set("1/4x")
        view.step()
        self.pump_until(
            lambda: 0.02 < view._animation_progress < 0.5,
            message="slow transition did not begin",
        )
        progress_before = view._animation_progress
        view.speed_var.set("8x")
        self.wait_idle(view)
        self.assertGreater(progress_before, 0.0)
        self.assertEqual(view.frame.tick, 1)

    def test_pause_finishes_current_motion_then_stops_on_exact_tick(self) -> None:
        view = self.make_view()
        simulator = _RecordingSimulator(complete_tick=5)
        view.load_simulator(simulator)  # type: ignore[arg-type]
        self.wait_idle(view)

        view.speed_var.set("1/2x")
        view.toggle_play()
        self.pump_until(
            lambda: 0.02 < view._animation_progress < 0.8,
            message="playback transition did not begin",
        )
        view.toggle_play()
        self.assertFalse(view._playing)
        self.assertIsNotNone(view._animation_to_frame)

        # Pausing never snaps a cell halfway between grid states. It completes
        # the already-started smooth tick, then launches no further workers.
        self.wait_idle(view)
        self.assertEqual(view.frame.tick, 1)
        time.sleep(0.08)
        self.root.update()
        self.assertEqual(view.frame.tick, 1)
        self.assertIsNone(view._operation_thread)

    def test_async_snapshot_step_play_reset_and_viewport_culling(self) -> None:
        view = self.make_view()
        simulator = _RecordingSimulator(complete_tick=3)
        view.load_simulator(simulator)  # type: ignore[arg-type]
        self.wait_idle(view)

        self.assertIsNotNone(view.frame)
        self.assertTrue(simulator.snapshot_bounds)
        initial_visible = simulator.snapshot_bounds[-1]
        self.assertIsInstance(initial_visible, Bounds)
        assert isinstance(initial_visible, Bounds)
        self.assertLess(initial_visible.width * initial_visible.height, view.MAX_DETAILED_AREA)
        self.assertLess(len(view.frame.cells), view.frame.live_cell_count)

        view.step()
        self.wait_idle(view)
        self.assertEqual(view.frame.tick, 1)
        self.assertEqual(simulator.step_bounds[-1], view._last_visible)

        view.speed_var.set("8x")
        view.toggle_play()
        self.pump_until(
            lambda: (
                view.frame is not None
                and view.frame.tick >= simulator.plan.first_complete_tick + 2
                and view._playing
            ),
            message="play did not continue beyond the first complete tick",
        )
        self.assertEqual(str(view.play_button["text"]), "PAUSE  [SPACE]")
        view.toggle_play()
        self.wait_idle(view)
        paused_tick = view.frame.tick
        self.assertEqual(str(view.play_button["text"]), "PLAY  [SPACE]")

        view.toggle_play()
        self.pump_until(
            lambda: view.frame is not None and view.frame.tick >= paused_tick + 2,
            message="resumed play fell back to one-step mode",
        )
        self.assertTrue(view._playing)
        view.toggle_play()
        self.wait_idle(view)

        view.reset()
        self.wait_idle(view)
        self.assertEqual(view.frame.tick, 0)
        self.assertEqual(simulator.tick, 0)

        view._scale = view.MIN_CELL_SCALE / 2
        view._view_changed()
        self.wait_idle(view)
        self.assertEqual(simulator.snapshot_bounds[-1], view._last_visible)
        self.assertNotEqual(simulator.snapshot_bounds[-1], Bounds(-1, -1, -1, -1))
        self.assertEqual(view.frame.cells, ())
        self.assertTrue(view.frame.overview_buckets)
        self.assertTrue(view._lod_hidden)
        self.assertIsNotNone(simulator.snapshot_bucket_sizes[-1])
        overview_items = view.canvas.find_withtag("overview-cell")
        self.assertTrue(overview_items)
        self.assertLessEqual(len(overview_items), view.MAX_OVERVIEW_BUCKETS)
        overview_labels = [
            view.canvas.itemcget(item, "text")
            for item in view.canvas.find_withtag("world")
            if view.canvas.type(item) == "text"
        ]
        self.assertTrue(any("Overview mode" in text for text in overview_labels))

    def test_deactivate_cancels_pending_work_and_ignores_late_frame(self) -> None:
        view = self.make_view()
        simulator = _BlockingSimulator()
        view.load_simulator(simulator)  # type: ignore[arg-type]
        self.wait_idle(view)
        initial_frame = view.frame
        self.assertIsNotNone(initial_frame)

        view.step()
        self.assertTrue(simulator.started.wait(timeout=1), "step worker did not start")
        cancel_event = view._operation_cancel
        self.assertIsNotNone(cancel_event)
        view.deactivate()
        assert cancel_event is not None
        self.assertTrue(cancel_event.is_set())
        simulator.release.set()
        self.pump_until(
            lambda: not view._operation_queue.empty(),
            message="late step result was not produced",
        )
        self.root.update()

        self.assertFalse(view._active)
        self.assertIsNone(view.simulator)
        self.assertIsNone(view.frame)
        self.assertIsNone(view._poll_after_id)
        self.assertIsNone(view._play_after_id)
        self.assertIsNone(view._animation_after_id)
        self.assertIsNone(view._animation_to_frame)
        self.assertIsNone(view._render_after_id)


if __name__ == "__main__":
    unittest.main()
