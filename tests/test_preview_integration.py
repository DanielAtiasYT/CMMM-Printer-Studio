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
from cmmm_printer_studio.preview_view import PrinterPreviewView
from cmmm_printer_studio.printer_preview import (
    PreviewCell,
    PreviewFrame,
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
        self.tick = 0
        self.snapshot_bounds: list[Bounds | None] = []
        self.step_bounds: list[Bounds | None] = []
        self._lock = threading.Lock()

    def _frame(self, visible: Bounds | None) -> PreviewFrame:
        all_cells = (
            PreviewCell(1, 3, 0, 1, 1),
            PreviewCell(2, 0, 1, 200, 200),
        )
        cells = (
            all_cells
            if visible is None
            else tuple(
                cell for cell in all_cells if visible.contains(cell.x, cell.y)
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
        )

    def snapshot(self, visible: Bounds | None = None) -> PreviewFrame:
        with self._lock:
            self.snapshot_bounds.append(visible)
            return self._frame(visible)

    def step(
        self,
        ticks: int = 1,
        *,
        visible: Bounds | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PreviewFrame:
        if cancel_event is not None and cancel_event.is_set():
            raise AssertionError("cancelled step should not mutate")
        with self._lock:
            self.step_bounds.append(visible)
            self.tick += ticks
            return self._frame(visible)

    def reset(
        self,
        *,
        visible: Bounds | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PreviewFrame:
        if cancel_event is not None and cancel_event.is_set():
            raise AssertionError("cancelled reset should not mutate")
        with self._lock:
            self.tick = 0
            return self._frame(visible)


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
        cancel_event: threading.Event | None = None,
    ) -> PreviewFrame:
        self.started.set()
        self.release.wait(timeout=2)
        return super().step(
            ticks,
            visible=visible,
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

    def test_editor_shortcut_routes_are_blocked_while_preview_is_active(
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
            self.assertIsNone(app._pan_key_press(event, "w"))
            show_text.assert_not_called()
            fit.assert_not_called()
            transform.assert_not_called()

        self.assertEqual(self._editor_state(app), state_before)
        self.assertEqual(app._pan_keys, set())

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
            lambda: view._operation_thread is None and view._poll_after_id is None,
            message="preview operation did not become idle",
        )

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
                and view.frame.tick == simulator.plan.first_complete_tick
                and not view._playing
                and view._operation_thread is None
            ),
            message="play did not stop at the first complete tick",
        )
        self.assertEqual(str(view.play_button["text"]), "PLAY  [SPACE]")

        view.reset()
        self.wait_idle(view)
        self.assertEqual(view.frame.tick, 0)
        self.assertEqual(simulator.tick, 0)

        view._scale = view.MIN_CELL_SCALE / 2
        view._request_snapshot()
        self.wait_idle(view)
        self.assertEqual(simulator.snapshot_bounds[-1], Bounds(-1, -1, -1, -1))
        self.assertEqual(view.frame.cells, ())
        self.assertTrue(view._lod_hidden)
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
        self.assertIsNone(view._render_after_id)


if __name__ == "__main__":
    unittest.main()
