from __future__ import annotations

import queue
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_support import SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio import __version__
from cmmm_printer_studio.app import APP_NAME, PrinterStudioApp
from cmmm_printer_studio.canvas_view import SelectionClipboard
from cmmm_printer_studio.dialogs import (
    AboutDialog,
    NerdInfoDialog,
    OversizeDialog,
)
from cmmm_printer_studio.model import Bounds, PixelCommand
from cmmm_printer_studio.printer import (
    PRINTER_DESIGN_LESS_LAGGY_LARGER,
    PRINTER_DESIGN_SMALLER_LAGGIER,
    PRINTER_OPTIMIZATION_FULL,
    PRINTER_OPTIMIZATION_LEGACY,
    create_plan,
    generate_level,
)
from cmmm_printer_studio.schematic_dialogs import (
    SchematicNameDialog,
    SchematicsDialog,
)
from cmmm_printer_studio.schematics import Schematic, SchematicValidationError
from cmmm_printer_studio.settings import (
    SELECTION_KEEP_HIDDEN,
    AppSettings,
)

from test_printer import snapshot_from_rows


def descendants(widget: tk.Misc):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def box_relative_to(
    widget: tk.Misc,
    ancestor: tk.Misc,
) -> tuple[int, int, int, int]:
    x = 0
    y = 0
    current = widget
    while current is not ancestor:
        x += current.winfo_x()
        y += current.winfo_y()
        current = current.master
        if current is None:
            raise AssertionError("widget is not a descendant of ancestor")
    return x, y, widget.winfo_width(), widget.winfo_height()


class TkSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.root.withdraw()

    def tearDown(self) -> None:
        root = getattr(self, "root", None)
        if root is not None:
            try:
                pending = root.tk.splitlist(root.tk.call("after", "info"))
                for identifier in pending:
                    root.after_cancel(identifier)
                root.update_idletasks()
                root.destroy()
            except tk.TclError:
                pass

    def make_app(
        self,
        settings: AppSettings | None = None,
    ) -> PrinterStudioApp:
        with patch(
            "cmmm_printer_studio.app.load_settings",
            return_value=settings or AppSettings(),
        ):
            return PrinterStudioApp(self.root)

    @staticmethod
    def add_pixels(
        app: PrinterStudioApp,
        pixels: set[tuple[int, int]],
        *,
        label: str = "test draw",
    ) -> None:
        before = {pixel: app.bitmap.has(*pixel) for pixel in pixels}
        for x, y in pixels:
            app.bitmap.set(x, y, True)
        app._on_canvas_command(
            PixelCommand(
                label=label,
                before=before,
                after={pixel: True for pixel in pixels},
            )
        )

    def test_main_window_builds_and_live_plan_updates(self) -> None:
        app = self.make_app()
        self.root.update_idletasks()
        self.assertEqual(APP_NAME, f"CMMM Printer Studio {__version__}")
        self.assertIn(APP_NAME, self.root.title())
        self.assertEqual(app.tool_var.get(), "draw")
        self.assertEqual(app.canvas.tool, "draw")
        self.assertEqual(str(app.generate_button["state"]), "disabled")
        self.assertEqual(str(app.copy_button["state"]), "disabled")

        self.add_pixels(app, {(-2, 4), (1, 6)}, label="smoke draw")
        app._refresh_plan()
        self.root.update_idletasks()
        self.assertIsNotNone(app.current_plan)
        assert app.current_plan is not None
        self.assertEqual(
            (app.current_plan.drawing_width, app.current_plan.drawing_height),
            (4, 3),
        )
        self.assertEqual(
            app.stat_printer_size.get(),
            (
                f"{app.current_plan.world_width:,} × "
                f"{app.current_plan.world_height:,} blocks"
            ),
        )
        self.assertEqual(str(app.generate_button["state"]), "normal")
        self.assertFalse(hasattr(app, "pile_tree"))
        self.assertEqual(str(app.copy_button["state"]), "disabled")

        app.select_tool("select")
        self.assertEqual(app.canvas.tool, "select")
        app.select_tool("draw")
        self.assertEqual(app.canvas.tool, "draw")

    def test_about_dialog_shows_exact_beta_version(self) -> None:
        dialog = AboutDialog(self.root)
        try:
            labels = [
                str(widget["text"])
                for widget in descendants(dialog)
                if isinstance(widget, tk.Label)
            ]
            self.assertIn(
                f"Version {__version__}\n\nCreated by DanielAtias.",
                labels,
            )
        finally:
            dialog.destroy()

    def test_primary_actions_fit_at_minimum_window_size(self) -> None:
        app = self.make_app()
        self.root.geometry("1080x680")
        self.add_pixels(app, {(0, 0)})
        app._refresh_plan()
        self.root.deiconify()
        self.root.update()

        self.assertEqual(self.root.minsize(), (1080, 680))
        buttons = {
            str(widget["text"]): widget
            for widget in descendants(self.root)
            if isinstance(widget, tk.Button)
        }
        expected_labels = {
            "Pen  [1]",
            "Selector  [2]",
            "Fit  [F]",
            "−",
            "+",
            "GENERATE PRINTER CODE",
            "COPY CMMM CODE",
            "Save Code .txt",
            "SAVE EDITABLE PROJECT (.CMMMPS)",
            "Smaller, Laggier",
            "PREVIEW PRINTER",
            "LAG HEAT MAP  (10s)",
            "SCHEMATICS",
            "Settings",
            "Information for nerds.",
        }
        self.assertTrue(expected_labels.issubset(buttons))
        self.assertEqual(str(app.generate_button["state"]), "normal")

        for label in expected_labels:
            with self.subTest(label=label):
                button = buttons[label]
                x, y, width, height = box_relative_to(button, self.root)
                self.assertGreater(width, 1)
                self.assertGreater(height, 1)
                if button is app.printer_design_button:
                    self.assertGreaterEqual(height, button.winfo_reqheight())
                self.assertGreaterEqual(x, 0)
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(x + width, self.root.winfo_width())
                self.assertLessEqual(y + height, self.root.winfo_height())

    def test_sidebar_has_only_compact_printer_size_stat_and_no_limit_warning(
        self,
    ) -> None:
        app = self.make_app()
        sidebar = app.generate_button.master.master
        self.root.update_idletasks()

        literal_text = "\n".join(
            str(widget["text"])
            for widget in descendants(sidebar)
            if isinstance(widget, (tk.Button, tk.Label))
        )
        self.assertIn("PRINTER SIZE", literal_text)
        self.assertIn("PRINTER DESIGN", literal_text)
        self.assertIn("Smaller, Laggier", literal_text)
        self.assertNotIn("Less laggy, Larger", literal_text)
        self.assertNotIn("1000", literal_text)
        self.assertNotIn("WORLD SIZE", literal_text)
        self.assertNotIn("MACHINE CELLS", literal_text)
        self.assertNotIn("DRAWN PIXELS", literal_text)
        self.assertEqual(
            sorted(name for name in vars(app) if name.startswith("stat_")),
            ["stat_printer_size"],
        )

    def test_schematic_save_gate_requires_selector_and_nonempty_clipboard(
        self,
    ) -> None:
        app = self.make_app()
        with (
            patch("cmmm_printer_studio.app.load_schematics", return_value=()),
            patch.object(SchematicsDialog, "show") as show,
        ):
            app.show_schematics()
            self.assertFalse(show.call_args.kwargs["can_save"])

            app.select_tool("select")
            app.show_schematics()
            self.assertFalse(show.call_args.kwargs["can_save"])

            app.canvas.selection = Bounds(0, 0, 3, 2)
            app.show_schematics()
            self.assertFalse(show.call_args.kwargs["can_save"])

            self.add_pixels(app, {(1, 1)})
            app.canvas.copy_selection()
            app.show_schematics()
            self.assertTrue(show.call_args.kwargs["can_save"])
            self.assertEqual(
                show.call_args.kwargs["clipboard"],
                SelectionClipboard(4, 3, ((1, 1),)),
            )

            app.select_tool("draw")
            app.show_schematics()
            self.assertFalse(show.call_args.kwargs["can_save"])

            app.select_tool("select")
            app.show_schematics()
            self.assertTrue(show.call_args.kwargs["can_save"])

    def test_corrupt_schematic_library_never_opens_as_writable_empty(
        self,
    ) -> None:
        app = self.make_app()
        with (
            patch(
                "cmmm_printer_studio.app.load_schematics",
                side_effect=SchematicValidationError("damaged library"),
            ),
            patch.object(SchematicsDialog, "show") as show,
            patch("cmmm_printer_studio.app.messagebox.showerror") as error,
        ):
            app.show_schematics()
        show.assert_not_called()
        error.assert_called_once()
        self.assertIn("damaged library", str(error.call_args))

    def test_saving_schematic_preserves_exact_clipboard_and_project_state(
        self,
    ) -> None:
        app = self.make_app()
        self.add_pixels(app, {(20, 20)}, label="existing drawing")
        app._mark_saved()
        app.select_tool("select")
        clipboard = SelectionClipboard(
            width=5,
            height=4,
            pixels=((1, 1), (4, 3)),
        )
        app.canvas.load_selection_clipboard(
            clipboard.width,
            clipboard.height,
            clipboard.pixels,
        )
        before_pixels = set(app.bitmap.iter_pixels())
        before_undo = app.history.can_undo
        before_dirty = app.dirty

        with patch(
            "cmmm_printer_studio.app.update_schematic_library",
            side_effect=lambda schematic, **_kwargs: (schematic,),
        ) as save:
            result = app._save_schematic_clipboard(
                "  Half Adder  ",
                clipboard,
                replace_existing=False,
            )

        self.assertEqual(
            result,
            (
                Schematic(
                    "Half Adder",
                    5,
                    4,
                    ((1, 1), (4, 3)),
                ),
            ),
        )
        save.assert_called_once_with(
            result[0],
            replace_existing=False,
        )
        self.assertEqual(set(app.bitmap.iter_pixels()), before_pixels)
        self.assertEqual(app.history.can_undo, before_undo)
        self.assertEqual(app.dirty, before_dirty)

    def test_pen_mode_cannot_save_an_existing_selection_clipboard(self) -> None:
        app = self.make_app()
        app.canvas.load_selection_clipboard(2, 2, ((1, 1),))
        clipboard = app.canvas.selection_clipboard
        self.assertIsNotNone(clipboard)
        with patch(
            "cmmm_printer_studio.app.update_schematic_library"
        ) as save:
            result = app._save_schematic_clipboard(
                "Blocked",
                clipboard,
                replace_existing=False,
            )
        self.assertIsNone(result)
        save.assert_not_called()

    def test_copying_schematic_restores_clipboard_without_placing_it(self) -> None:
        app = self.make_app()
        self.add_pixels(app, {(7, 9)}, label="existing drawing")
        app._mark_saved()
        app.select_tool("select")
        app.canvas.load_selection_clipboard(1, 1, ((0, 0),))
        self.assertTrue(app.canvas.begin_paste())
        before_pixels = set(app.bitmap.iter_pixels())
        before_undo = app.history.can_undo
        before_dirty = app.dirty
        schematic = Schematic(
            "Wide frame",
            6,
            4,
            ((1, 0), (5, 3)),
        )

        app._copy_schematic_to_clipboard(schematic)

        self.assertEqual(app.canvas.tool, "select")
        self.assertEqual(
            app.canvas.selection_clipboard,
            SelectionClipboard(6, 4, ((1, 0), (5, 3))),
        )
        self.assertIsNone(app.canvas.placement_mode)
        self.assertEqual(set(app.bitmap.iter_pixels()), before_pixels)
        self.assertEqual(app.history.can_undo, before_undo)
        self.assertEqual(app.dirty, before_dirty)
        self.assertIn("press Paste", app.state_var.get())

    def test_schematics_dialog_scrolls_saves_and_copies_selected_row(
        self,
    ) -> None:
        self.root.deiconify()
        self.root.update_idletasks()
        initial = tuple(
            Schematic(f"Build {index:03d}", 3, 2, ((index % 3, 1),))
            for index in range(75)
        )
        copied: list[Schematic] = []
        saved: list[tuple[str, bool]] = []

        def on_save(name: str, replace_existing: bool) -> tuple[Schematic, ...]:
            saved.append((name, replace_existing))
            return initial + (Schematic(name, 4, 3, ((3, 2),)),)

        dialog = SchematicsDialog(
            self.root,
            initial,
            clipboard=SelectionClipboard(4, 3, ((3, 2),)),
            can_save=True,
            on_save=on_save,
            on_copy=copied.append,
        )
        try:
            dialog.geometry("560x470")
            dialog.update()
            self.assertEqual(len(dialog.schematic_tree.get_children()), 75)
            self.assertEqual(
                str(dialog.save_clipboard_button["state"]),
                "normal",
            )
            self.assertTrue(dialog.schematic_tree.bind("<Return>"))
            for button in (dialog.close_button, dialog.copy_button):
                x, y, width, height = box_relative_to(button, dialog)
                self.assertGreater(width, 1)
                self.assertGreater(height, 1)
                self.assertGreaterEqual(height, button.winfo_reqheight())
                self.assertGreaterEqual(x, 0)
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(x + width, dialog.winfo_width())
                self.assertLessEqual(y + height, dialog.winfo_height())
            dialog.schematic_tree.yview_moveto(1.0)
            last = dialog.schematic_tree.get_children()[-1]
            dialog.schematic_tree.selection_set(last)
            dialog.schematic_tree.focus(last)
            dialog.schematic_tree.see(last)
            dialog._selection_changed()
            self.assertEqual(str(dialog.copy_button["state"]), "normal")

            with patch.object(SchematicNameDialog, "ask", return_value="Carry Bit"):
                dialog._save_current()
            self.assertEqual(saved, [("Carry Bit", False)])
            self.assertEqual(len(dialog.schematic_tree.get_children()), 76)
            selected = dialog.schematic_tree.selection()
            self.assertTrue(selected)
            self.assertEqual(
                dialog.schematic_tree.item(selected[0], "values")[0],
                "Carry Bit",
            )

            dialog._copy_selected()
            self.assertEqual(copied[-1].name, "Carry Bit")
            self.assertFalse(dialog.winfo_exists())
        finally:
            if dialog.winfo_exists():
                dialog.destroy()

    def test_schematics_dialog_disables_save_with_clipboard_in_pen_mode(
        self,
    ) -> None:
        dialog = SchematicsDialog(
            self.root,
            (),
            clipboard=SelectionClipboard(2, 2, ((0, 0),)),
            can_save=False,
            on_save=lambda _name, _replace: (),
            on_copy=lambda _schematic: None,
        )
        try:
            self.assertEqual(
                str(dialog.save_clipboard_button["state"]),
                "disabled",
            )
            self.assertNotEqual(
                str(dialog.save_clipboard_button["background"]).lower(),
                "#ffd84a",
            )
            self.assertIn("Selector", dialog.save_hint_var.get())
        finally:
            dialog.destroy()

    def test_printer_design_toggle_persists_rebuilds_and_stays_saved(self) -> None:
        app = self.make_app()
        for x, y in {(0, 0), (2, 0), (2, 1), (0, 2), (1, 2), (2, 2)}:
            app.bitmap.set(x, y, True)
        app._refresh_plan()
        assert app.current_plan is not None
        smaller_plan = app.current_plan
        smaller_size = (
            smaller_plan.world_width,
            smaller_plan.world_height,
        )
        smaller_size_text = app.stat_printer_size.get()
        app.generated = generate_level(smaller_plan)
        app._update_action_states()

        self.assertEqual(
            smaller_plan.printer_design,
            PRINTER_DESIGN_SMALLER_LAGGIER,
        )
        self.assertEqual(
            str(app.printer_design_button["text"]),
            "Smaller, Laggier",
        )
        self.assertFalse(app.dirty)
        self.assertEqual(app.dirty_var.get(), "Saved")
        self.assertEqual(str(app.copy_button["state"]), "normal")

        with patch(
            "cmmm_printer_studio.app.save_settings",
            side_effect=lambda settings: settings,
        ) as save:
            app.printer_design_button.invoke()

            save.assert_called_once()
            saved_settings = save.call_args.args[0]
            self.assertEqual(
                saved_settings.printer_design,
                PRINTER_DESIGN_LESS_LAGGY_LARGER,
            )
            self.assertEqual(
                app.settings.printer_design,
                PRINTER_DESIGN_LESS_LAGGY_LARGER,
            )
            self.assertEqual(
                str(app.printer_design_button["text"]),
                "Less laggy, Larger",
            )
            assert app.current_plan is not None
            larger_plan = app.current_plan
            self.assertEqual(
                larger_plan.printer_design,
                PRINTER_DESIGN_LESS_LAGGY_LARGER,
            )
            self.assertNotEqual(
                larger_plan.fingerprint,
                smaller_plan.fingerprint,
            )
            self.assertNotEqual(
                (larger_plan.world_width, larger_plan.world_height),
                smaller_size,
            )
            self.assertGreaterEqual(larger_plan.world_width, smaller_size[0])
            self.assertGreaterEqual(larger_plan.world_height, smaller_size[1])
            self.assertEqual(
                app.stat_printer_size.get(),
                (
                    f"{larger_plan.world_width:,} × "
                    f"{larger_plan.world_height:,} blocks"
                ),
            )
            self.assertIsNone(app.generated)
            self.assertEqual(str(app.copy_button["state"]), "disabled")
            self.assertFalse(app.dirty)
            self.assertEqual(app.dirty_var.get(), "Saved")

            app.printer_design_button.invoke()

        self.assertEqual(save.call_count, 2)
        self.assertEqual(
            app.settings.printer_design,
            PRINTER_DESIGN_SMALLER_LAGGIER,
        )
        self.assertEqual(
            str(app.printer_design_button["text"]),
            "Smaller, Laggier",
        )
        assert app.current_plan is not None
        self.assertEqual(app.current_plan.fingerprint, smaller_plan.fingerprint)
        self.assertEqual(
            (app.current_plan.world_width, app.current_plan.world_height),
            smaller_size,
        )
        self.assertEqual(app.stat_printer_size.get(), smaller_size_text)
        self.assertFalse(app.dirty)
        self.assertEqual(app.dirty_var.get(), "Saved")

    def test_printer_design_toggle_is_disabled_during_generation(self) -> None:
        app = self.make_app()
        app._generation_thread = SimpleNamespace(is_alive=lambda: True)
        app._update_action_states()

        self.assertEqual(
            str(app.printer_design_button["state"]),
            "disabled",
        )
        with patch("cmmm_printer_studio.app.save_settings") as save:
            app.printer_design_button.invoke()
        save.assert_not_called()
        self.assertEqual(
            app.settings.printer_design,
            PRINTER_DESIGN_SMALLER_LAGGIER,
        )
        app._generation_thread = None

    def test_boundary_lines_are_solid_yellow_and_green(self) -> None:
        app = self.make_app()
        self.add_pixels(app, {(0, 0), (2, 0)})
        app._refresh_plan()
        app.canvas.render()

        drawing_items = app.canvas.find_withtag("drawing-boundary")
        reset_items = app.canvas.find_withtag("reset-boundary")
        self.assertEqual(len(drawing_items), 1)
        self.assertEqual(len(reset_items), 1)
        for item, expected_color in (
            (drawing_items[0], app.canvas.YELLOW),
            (reset_items[0], app.canvas.RESET_GREEN),
        ):
            with self.subTest(expected_color=expected_color):
                self.assertEqual(app.canvas.type(item), "rectangle")
                self.assertEqual(app.canvas.itemcget(item, "outline"), expected_color)
                self.assertEqual(app.canvas.itemcget(item, "dash"), "")
                self.assertEqual(app.canvas.itemcget(item, "stipple"), "")
                self.assertGreaterEqual(
                    float(app.canvas.itemcget(item, "width")),
                    3.0,
                )

    def test_editor_and_held_placement_render_right_facing_mover_sprites(
        self,
    ) -> None:
        app = self.make_app()
        source = tk.PhotoImage(master=app.canvas, width=16, height=16)
        source.put("#16448f", to=(0, 0, 16, 16))
        source.put("#ffffff", to=(15, 8))
        source.put("#ff0000", to=(0, 8))
        app.canvas._mover_sprite_source = source
        app.canvas._mover_sprite_cache.clear()
        # Smoke tests keep the root withdrawn, so its canvas is only 1x1.
        # Put the origin inside that tiny viewport before asserting item tags.
        app.canvas.pan_x = 0.0
        app.canvas.pan_y = 0.0

        self.add_pixels(app, {(0, 0), (2, 0)})
        app.canvas.render()
        drawn = app.canvas.find_withtag("drawing-pixel")
        self.assertEqual(len(drawn), 2)
        self.assertTrue(
            all(app.canvas.type(item) == "image" for item in drawn)
        )
        self.assertTrue(
            all("mover-sprite" in app.canvas.gettags(item) for item in drawn)
        )

        # Nearest-neighbour scaling preserves the source's right-facing
        # orientation; it does not rotate or mirror the editor texture.
        app.canvas.zoom = 32.0
        app.canvas._mover_sprite_cache.clear()
        scaled = app.canvas._scaled_mover_sprite()
        self.assertIsNotNone(scaled)
        assert scaled is not None
        self.assertEqual(scaled.get(31, 16), (255, 255, 255))
        self.assertEqual(scaled.get(0, 16), (255, 0, 0))

        app.canvas.load_selection_clipboard(2, 1, ((0, 0), (1, 0)))
        self.assertTrue(app.canvas.begin_paste())
        app.canvas._placement_target = (0, 1)
        app.canvas.render()
        held = app.canvas.find_withtag("placement-mover")
        self.assertEqual(len(held), 2)
        self.assertTrue(
            all(app.canvas.type(item) == "image" for item in held)
        )

        app.canvas._cancel_placement()
        app.canvas.selection = Bounds(0, 0, 2, 0)
        self.assertTrue(app.canvas.begin_move())
        app.canvas._placement_target = (0, 1)
        app.canvas.render()
        moving = app.canvas.find_withtag("placement-mover")
        self.assertEqual(len(moving), 2)
        self.assertFalse(app.canvas.find_withtag("drawing-pixel"))

    def test_editor_mover_fallback_and_scaled_cache_stay_bounded(self) -> None:
        app = self.make_app()
        app.canvas.pan_x = 0.0
        app.canvas.pan_y = 0.0
        app.canvas._mover_sprite_source = None
        app.canvas._mover_sprite_cache.clear()

        self.add_pixels(app, {(0, 0)})
        app.canvas.render()
        drawn = app.canvas.find_withtag("drawing-pixel")
        self.assertEqual(len(drawn), 1)
        self.assertEqual(app.canvas.type(drawn[0]), "rectangle")
        self.assertIn("mover-fallback", app.canvas.gettags(drawn[0]))

        source = tk.PhotoImage(master=app.canvas, width=16, height=16)
        source.put("#16448f", to=(0, 0, 16, 16))
        app.canvas._mover_sprite_source = source
        for size in range(3, 43):
            app.canvas.zoom = float(size)
            self.assertIsNotNone(app.canvas._scaled_mover_sprite())

        cache = app.canvas._mover_sprite_cache
        self.assertEqual(
            len(cache),
            app.canvas.MAX_MOVER_SPRITE_CACHE_ITEMS,
        )
        self.assertNotIn(3, cache)
        self.assertIn(42, cache)
        newest = app.canvas._scaled_mover_sprite()
        self.assertIs(newest, cache[42])

    def test_editor_starts_with_blue_fallback_when_icon_pack_is_unavailable(
        self,
    ) -> None:
        with patch(
            "cmmm_printer_studio.canvas_view.load_exact_cmmm_sprite_pack",
            side_effect=OSError("CMMM pack unavailable"),
        ):
            app = self.make_app()
        self.assertIsNone(app.canvas._mover_sprite_source)
        self.assertEqual(app.canvas._mover_sprite_cache, {})

    def test_editor_lod_masks_moves_and_caps_detailed_sprite_items(self) -> None:
        app = self.make_app()
        app.canvas.pan_x = 0.0
        app.canvas.pan_y = 0.0
        source = tk.PhotoImage(master=app.canvas, width=16, height=16)
        source.put("#16448f", to=(0, 0, 16, 16))
        app.canvas._mover_sprite_source = source
        app.canvas._mover_sprite_cache.clear()
        app.canvas.MAX_DETAILED_CELL_ITEMS = 2

        self.add_pixels(app, {(0, 0), (1, 0), (2, 0)})
        app.canvas.render()
        self.assertFalse(app.canvas.find_withtag("mover-sprite"))
        self.assertTrue(app.canvas.find_withtag("drawing-lod"))

        app.canvas.selection = Bounds(0, 0, 2, 0)
        self.assertTrue(app.canvas.begin_move())
        app.canvas.zoom = 2.0
        app.canvas._placement_target = (0, 1)
        app.canvas.render()
        self.assertFalse(app.canvas.find_withtag("drawing-lod"))
        self.assertTrue(app.canvas.find_withtag("placement-preview"))

    def test_missing_pack_held_preview_is_visible_at_four_pixel_zoom(self) -> None:
        app = self.make_app()
        app.canvas.pan_x = 0.0
        app.canvas.pan_y = 0.0
        app.canvas.zoom = 4.0
        app.canvas._mover_sprite_source = None
        app.canvas._mover_sprite_cache.clear()
        app.canvas.load_selection_clipboard(1, 1, ((0, 0),))
        self.assertTrue(app.canvas.begin_paste())
        app.canvas._placement_target = (0, 0)
        app.canvas.render()

        held = app.canvas.find_withtag("placement-mover")
        self.assertEqual(len(held), 1)
        left, top, right, bottom = app.canvas.coords(held[0])
        self.assertGreater(right - left, 0)
        self.assertGreater(bottom - top, 0)

    def test_pen_selector_keys_and_selection_visibility_policy(self) -> None:
        app = self.make_app()
        self.add_pixels(app, {(0, 0)})
        self.assertEqual(app.tool_var.get(), "draw")
        self.assertTrue(self.root.bind_all("<KeyPress-1>"))
        self.assertTrue(self.root.bind_all("<KeyPress-2>"))

        app._tool_shortcut(SimpleNamespace(), "select")
        self.assertEqual(app.canvas.tool, "select")
        app.canvas.selection = Bounds(0, 0, 0, 0)
        app.canvas.copy_selection()
        app._refresh_selection_toolbar()
        self.root.update_idletasks()
        self.assertEqual(app.selection_toolbar.winfo_manager(), "place")

        app._tool_shortcut(SimpleNamespace(), "draw")
        self.root.update_idletasks()
        self.assertEqual(app.canvas.tool, "draw")
        self.assertIsNone(app.canvas.selection)
        self.assertTrue(app.canvas.clipboard_available)
        self.assertEqual(app.selection_toolbar.winfo_manager(), "")

        app.settings = AppSettings(selection_when_pen=SELECTION_KEEP_HIDDEN)
        app.select_tool("select")
        app.canvas.selection = Bounds(0, 0, 0, 0)
        app._refresh_selection_toolbar()
        app.select_tool("draw")
        self.assertEqual(app.canvas.selection, Bounds(0, 0, 0, 0))
        self.assertFalse(app.canvas.selection_visible)
        self.assertEqual(app.selection_toolbar.winfo_manager(), "")

        app.select_tool("select")
        self.root.update_idletasks()
        self.assertTrue(app.canvas.selection_visible)
        self.assertEqual(app.selection_toolbar.winfo_manager(), "place")

    def test_wasd_pan_is_smooth_and_ctrl_changes_speed_mid_hold(self) -> None:
        app = self.make_app(
            AppSettings(
                pan_pixels=40,
                fast_pan_multiplier=3,
            )
        )
        start_x = app.canvas.pan_x
        start_y = app.canvas.pan_y

        self.assertEqual(
            app._pan_key_press(SimpleNamespace(state=0), "d"),
            "break",
        )
        # Pressing a key arms the animation loop instead of snapping the view.
        self.assertEqual(app.canvas.pan_x, start_x)
        self.assertEqual(app.canvas.pan_y, start_y)
        app._stop_pan_loop()

        app._advance_pan(0.1)
        self.assertAlmostEqual(app.canvas.pan_x, start_x - 40)

        # Ctrl changes the speed of a key that is already held. The movement
        # key remains active, so no release or second D press is required.
        app._pan_control_press(SimpleNamespace(state=0))
        self.assertEqual(app._pan_keys, {"d"})
        app._advance_pan(0.1)
        self.assertAlmostEqual(app.canvas.pan_x, start_x - 160)

        app._pan_control_release(SimpleNamespace(state=0x0004))
        self.assertEqual(app._pan_keys, {"d"})
        app._advance_pan(0.05)
        self.assertAlmostEqual(app.canvas.pan_x, start_x - 180)
        self.assertEqual(
            app._pan_key_release(SimpleNamespace(state=0), "d"),
            "break",
        )
        app._advance_pan(1.0)
        self.assertAlmostEqual(app.canvas.pan_x, start_x - 180)

        self.assertTrue(self.root.bind_all("<KeyRelease-w>"))
        self.assertTrue(self.root.bind_all("<KeyPress-Control_L>"))
        self.assertTrue(self.root.bind_all("<KeyRelease-Control_L>"))

        with (
            patch.object(self.root, "focus_get", return_value=app.canvas),
            patch.object(app, "save") as save,
        ):
            self.assertEqual(
                app._save_or_fast_pan(SimpleNamespace(state=0x0004)),
                "break",
            )
        save.assert_not_called()
        self.assertEqual(app._pan_keys, {"s"})
        app._stop_pan_loop()
        app._advance_pan(0.1)
        self.assertAlmostEqual(app.canvas.pan_y, start_y - 120)

    def test_wasd_pan_normalizes_diagonals_and_stops_on_focus_loss(self) -> None:
        app = self.make_app(
            AppSettings(
                pan_pixels=40,
                fast_pan_multiplier=3,
            )
        )
        start_x = app.canvas.pan_x
        start_y = app.canvas.pan_y

        app._pan_key_press(SimpleNamespace(state=0), "w")
        app._pan_key_press(SimpleNamespace(state=0), "d")
        app._stop_pan_loop()
        app._advance_pan(0.1)
        component = 40 / (2 ** 0.5)
        self.assertAlmostEqual(app.canvas.pan_x, start_x - component)
        self.assertAlmostEqual(app.canvas.pan_y, start_y + component)

        app._pan_ctrl_down = True
        app._ensure_pan_loop()
        self.assertIsNotNone(app._pan_after_id)
        app._pan_focus_out(SimpleNamespace())
        self.assertEqual(app._pan_keys, set())
        self.assertFalse(app._pan_ctrl_down)
        self.assertIsNone(app._pan_after_id)
        stopped = (app.canvas.pan_x, app.canvas.pan_y)
        app._advance_pan(1.0)
        self.assertEqual((app.canvas.pan_x, app.canvas.pan_y), stopped)

    def test_wasd_animation_tick_is_time_based_and_caps_long_frames(self) -> None:
        app = self.make_app(AppSettings(pan_pixels=40))
        start_x = app.canvas.pan_x
        app._pan_keys = {"d"}
        app._pan_last_time = 10.0
        app._pan_after_id = "completed-frame"

        with (
            patch(
                "cmmm_printer_studio.app.time.perf_counter",
                return_value=10.2,
            ),
            patch.object(
                self.root,
                "after",
                return_value="next-frame",
            ) as schedule,
        ):
            app._pan_tick()

        # The 200 ms stall is capped to 50 ms, preventing a visible camera
        # teleport after the window or machine briefly hangs.
        self.assertAlmostEqual(app.canvas.pan_x, start_x - 20)
        schedule.assert_called_once_with(app.PAN_FRAME_MS, app._pan_tick)
        self.assertEqual(app._pan_after_id, "next-frame")

    def test_selection_copy_paste_move_delete_and_undo_with_overlap(self) -> None:
        app = self.make_app()
        for x in (0, 1):
            app.bitmap.set(x, 0, True)
        app.select_tool("select")
        app.canvas.selection = Bounds(0, 0, 1, 0)

        app.copy_selection()
        self.assertTrue(app.canvas.clipboard_available)
        app.paste_selection()
        self.assertEqual(app.canvas.placement_mode, "paste")
        app.canvas._commit_placement((1, 0))
        self.assertEqual(set(app.bitmap.iter_pixels()), {(0, 0), (1, 0), (2, 0)})
        self.assertEqual(app.history.undo_label, "Paste selection")

        app.undo()
        self.assertEqual(set(app.bitmap.iter_pixels()), {(0, 0), (1, 0)})
        self.assertIsNone(app.canvas.selection)
        app.redo()
        self.assertEqual(set(app.bitmap.iter_pixels()), {(0, 0), (1, 0), (2, 0)})

        app.select_tool("select")
        app.canvas.selection = Bounds(1, 0, 2, 0)
        app.move_selection()
        self.assertEqual(app.canvas.placement_mode, "move")
        app.canvas._commit_placement((2, 0))
        self.assertEqual(set(app.bitmap.iter_pixels()), {(0, 0), (2, 0), (3, 0)})
        self.assertEqual(app.history.undo_label, "Move selection")

        app.undo()
        self.assertEqual(set(app.bitmap.iter_pixels()), {(0, 0), (1, 0), (2, 0)})
        self.assertIsNone(app.canvas.selection)
        app.redo()
        self.assertEqual(set(app.bitmap.iter_pixels()), {(0, 0), (2, 0), (3, 0)})

        app.select_tool("select")
        app.canvas.selection = Bounds(2, 0, 3, 0)
        app.delete_selection()
        self.assertEqual(set(app.bitmap.iter_pixels()), {(0, 0)})
        self.assertEqual(app.history.undo_label, "Delete selection")
        app.undo()
        self.assertEqual(set(app.bitmap.iter_pixels()), {(0, 0), (2, 0), (3, 0)})

    def test_active_selection_transforms_preserve_frame_and_undo_once(
        self,
    ) -> None:
        app = self.make_app()
        original_selection = Bounds(10, 20, 13, 22)
        selected_pixels = {(11, 20), (12, 21)}
        outside_pixel = (90, -40)
        original_pixels = selected_pixels | {outside_pixel}
        self.add_pixels(app, original_pixels, label="original drawing")
        app.select_tool("select")
        original_history_count = len(app.history._undo)

        expected = {
            "rotate_left": (
                Bounds(10, 20, 12, 23),
                {(10, 22), (11, 21), outside_pixel},
            ),
            "rotate_right": (
                Bounds(10, 20, 12, 23),
                {(12, 21), (11, 22), outside_pixel},
            ),
            # Flips hinge on the outer grid boundary.  The complete 4-cell-wide
            # frame moves to the chosen side even though its pixels occupy only
            # the two middle columns.
            "flip_left": (
                Bounds(6, 20, 9, 22),
                {(8, 20), (7, 21), outside_pixel},
            ),
            "flip_right": (
                Bounds(14, 20, 17, 22),
                {(16, 20), (15, 21), outside_pixel},
            ),
        }

        for operation, (expected_bounds, expected_pixels) in expected.items():
            with self.subTest(operation=operation):
                app.canvas.selection = original_selection
                self.assertTrue(app.canvas.transform_selection(operation))

                self.assertEqual(app.canvas.selection, expected_bounds)
                self.assertEqual(set(app.bitmap.iter_pixels()), expected_pixels)
                self.assertEqual(
                    len(app.history._undo),
                    original_history_count + 1,
                )

                app.undo()
                self.assertEqual(set(app.bitmap.iter_pixels()), original_pixels)
                self.assertEqual(len(app.history._undo), original_history_count)
                self.assertIsNone(app.canvas.selection)

    def test_armed_paste_transforms_only_held_preview_and_enter_uses_it(
        self,
    ) -> None:
        app = self.make_app()
        outside_pixel = (80, -5)
        app.bitmap.set(*outside_pixel, True)
        app._mark_saved()
        original_payload = SelectionClipboard(
            width=4,
            height=3,
            pixels=((1, 0), (2, 1)),
        )
        app.canvas.load_selection_clipboard(
            original_payload.width,
            original_payload.height,
            original_payload.pixels,
        )
        stored_payload = app.canvas.selection_clipboard
        self.assertEqual(stored_payload, original_payload)
        app.canvas.keyboard_cursor = (30, 40)
        self.assertTrue(app.canvas.begin_paste())
        before_pixels = set(app.bitmap.iter_pixels())
        before_history_count = len(app.history._undo)
        before_dirty = app.dirty

        self.assertTrue(app.canvas.transform_selection("rotate_right"))
        rotated = SelectionClipboard(
            width=3,
            height=4,
            pixels=((1, 2), (2, 1)),
        )
        self.assertEqual(app.canvas._placement_payload, rotated)
        self.assertIs(app.canvas.selection_clipboard, stored_payload)
        self.assertEqual(app.canvas._placement_target, (30, 40))
        self.assertEqual(set(app.bitmap.iter_pixels()), before_pixels)
        self.assertEqual(len(app.history._undo), before_history_count)
        self.assertEqual(app.dirty, before_dirty)

        # Cancelling discards the transformed held preview. A later Paste
        # starts from the untouched stored clipboard.
        app.canvas._cancel_placement()
        self.assertTrue(app.canvas.begin_paste())
        self.assertIs(app.canvas._placement_payload, stored_payload)

        self.assertTrue(app.canvas.transform_selection("flip_right"))
        flipped = SelectionClipboard(
            width=4,
            height=3,
            pixels=((1, 1), (2, 0)),
        )
        self.assertEqual(app.canvas._placement_payload, flipped)
        self.assertIs(app.canvas.selection_clipboard, stored_payload)
        self.assertEqual(app.canvas._placement_target, (34, 40))

        # The right-edge hinge adds a +4 target offset. Keyboard movement
        # must preserve that offset, and Enter must commit where the preview
        # is shown instead of snapping back to the raw keyboard cursor.
        self.assertEqual(app.canvas._move_keyboard(1, 0), "break")
        self.assertEqual(app.canvas.keyboard_cursor, (31, 40))
        self.assertEqual(app.canvas._placement_target, (35, 40))
        self.assertEqual(set(app.bitmap.iter_pixels()), before_pixels)
        self.assertEqual(len(app.history._undo), before_history_count)
        self.assertEqual(app.dirty, before_dirty)

        self.assertEqual(
            app.canvas._keyboard_apply(SimpleNamespace()),
            "break",
        )
        self.assertEqual(
            set(app.bitmap.iter_pixels()),
            {outside_pixel, (36, 41), (37, 40)},
        )
        self.assertEqual(
            app.canvas.selection,
            Bounds(35, 40, 38, 42),
        )
        self.assertEqual(len(app.history._undo), before_history_count + 1)
        self.assertEqual(app.history.undo_label, "Paste selection")
        self.assertTrue(app.dirty)

        app.undo()
        self.assertEqual(set(app.bitmap.iter_pixels()), before_pixels)

    def test_armed_move_transform_preserves_clipboard_until_one_commit(
        self,
    ) -> None:
        app = self.make_app()
        original_selection = Bounds(10, 20, 13, 22)
        selected_pixels = {(11, 20), (12, 21)}
        outside_pixel = (90, -40)
        original_pixels = selected_pixels | {outside_pixel}
        self.add_pixels(app, original_pixels, label="original drawing")
        app.select_tool("select")
        app.canvas.selection = original_selection
        app.copy_selection()
        original_clipboard = app.canvas.selection_clipboard
        app.move_selection()
        before_history_count = len(app.history._undo)
        before_dirty = app.dirty

        screen_x, screen_y = app.canvas.world_to_screen(30.5, 40.5)
        app.canvas._on_motion(SimpleNamespace(x=screen_x, y=screen_y))
        self.assertEqual(app.canvas._placement_target, (30, 40))
        self.assertTrue(app.canvas.transform_selection("rotate_left"))
        self.assertEqual(
            app.canvas._placement_payload,
            SelectionClipboard(
                width=3,
                height=4,
                pixels=((0, 2), (1, 1)),
            ),
        )
        self.assertIs(app.canvas.selection_clipboard, original_clipboard)
        self.assertEqual(app.canvas._placement_target, (30, 40))
        self.assertEqual(set(app.bitmap.iter_pixels()), original_pixels)
        self.assertEqual(len(app.history._undo), before_history_count)
        self.assertEqual(app.dirty, before_dirty)

        # A click at the displayed preview target performs exactly one
        # overlap-safe Move command.
        app.canvas._on_left_press(
            SimpleNamespace(x=screen_x, y=screen_y)
        )
        expected_pixels = {outside_pixel, (30, 42), (31, 41)}
        self.assertEqual(set(app.bitmap.iter_pixels()), expected_pixels)
        self.assertEqual(
            app.canvas.selection,
            Bounds(30, 40, 32, 43),
        )
        self.assertEqual(len(app.history._undo), before_history_count + 1)
        self.assertEqual(app.history.undo_label, "Move selection")

        app.undo()
        self.assertEqual(set(app.bitmap.iter_pixels()), original_pixels)

    def test_selection_transform_shortcuts_dispatch_and_are_safely_blocked(
        self,
    ) -> None:
        app = self.make_app()
        app.select_tool("select")
        self.assertTrue(self.root.bind_all("<KeyPress-q>"))
        self.assertTrue(self.root.bind_all("<KeyPress-Q>"))
        self.assertTrue(self.root.bind_all("<KeyPress-e>"))
        self.assertTrue(self.root.bind_all("<KeyPress-E>"))
        self.assertTrue(self.root.bind_all("<KeyPress>"))

        with patch.object(
            app.canvas,
            "transform_selection",
            return_value=True,
        ) as transform:
            for direction, state, operation in (
                ("left", 0, "rotate_left"),
                ("right", 0, "rotate_right"),
                ("left", 0x0001, "flip_left"),
                ("right", 0x0001, "flip_right"),
                # Windows/Tk reports Num Lock in 0x0008.
                ("left", 0x0008, "rotate_left"),
                ("right", 0x0009, "flip_right"),
            ):
                with self.subTest(
                    direction=direction,
                    state=state,
                    operation=operation,
                ):
                    transform.reset_mock()
                    self.assertEqual(
                        app._selection_transform_shortcut(
                            SimpleNamespace(state=state),
                            direction,
                        ),
                        "break",
                    )
                    transform.assert_called_once_with(operation)

            entry = tk.Entry(self.root)
            text = tk.Text(self.root)
            for widget in (entry, text):
                with (
                    self.subTest(widget=widget.winfo_class()),
                    patch.object(self.root, "focus_get", return_value=widget),
                ):
                    transform.reset_mock()
                    self.assertIsNone(
                        app._selection_transform_shortcut(
                            SimpleNamespace(state=0),
                            "left",
                        )
                    )
                    transform.assert_not_called()

            for state in (0x0004, 0x20000, 0x20008):
                with self.subTest(modifier_state=state):
                    transform.reset_mock()
                    self.assertIsNone(
                        app._selection_transform_shortcut(
                            SimpleNamespace(state=state),
                            "right",
                        )
                    )
                    transform.assert_not_called()

            modal = tk.Toplevel(self.root)
            modal.grab_set()
            with patch.object(self.root, "focus_get", return_value=app.canvas):
                transform.reset_mock()
                self.assertIsNone(
                    app._selection_transform_shortcut(
                        SimpleNamespace(state=0),
                        "left",
                    )
                )
                transform.assert_not_called()
            modal.destroy()

            app.select_tool("draw")
            transform.reset_mock()
            self.assertIsNone(
                app._selection_transform_shortcut(
                    SimpleNamespace(state=0),
                    "right",
                )
            )
            transform.assert_not_called()

    def test_transform_direction_accepts_symbols_chars_and_physical_keycodes(
        self,
    ) -> None:
        app = self.make_app()
        cases = (
            (SimpleNamespace(keysym="q", char="", keycode=0), "left"),
            (SimpleNamespace(keysym="E", char="", keycode=0), "right"),
            (SimpleNamespace(keysym="slash", char="q", keycode=0), "left"),
            # Simulate non-Latin symbols produced by the physical Q/E keys.
            (SimpleNamespace(keysym="slash", char="/", keycode=0x51), "left"),
            (
                SimpleNamespace(keysym="Cyrillic_u", char="у", keycode=0x45),
                "right",
            ),
            (SimpleNamespace(keysym="x", char="x", keycode=0x58), None),
        )
        for event, expected in cases:
            with self.subTest(event=event, expected=expected):
                self.assertEqual(
                    app._transform_direction_from_event(event),
                    expected,
                )

    def test_physical_qe_keycodes_work_with_non_latin_symbol_and_button_focus(
        self,
    ) -> None:
        app = self.make_app()
        self.root.deiconify()
        app.select_tool("select")
        app.bitmap.set(1, 0, True)
        app.canvas.selection = Bounds(0, 0, 2, 1)
        app._refresh_selection_toolbar()
        self.root.update()
        app.selection_copy_button.focus_force()
        self.root.update()
        self.assertIs(self.root.focus_get(), app.selection_copy_button)

        app.selection_copy_button.event_generate(
            "<KeyPress>",
            keysym="slash",
            keycode=0x51,
            state=0x0008,
        )
        self.root.update()
        self.assertEqual(set(app.bitmap.iter_pixels()), {(0, 1)})
        self.assertEqual(app.canvas.selection, Bounds(0, 0, 1, 2))
        self.assertEqual(
            app.state_var.get(),
            "Selection rotated 90° left",
        )

        app.bitmap.clear()
        app.bitmap.set(1, 0, True)
        app.canvas.selection = Bounds(0, 0, 2, 1)
        app.selection_copy_button.event_generate(
            "<KeyPress>",
            keysym="slash",
            keycode=0x45,
            state=0x0009,
        )
        self.root.update()
        self.assertEqual(set(app.bitmap.iter_pixels()), {(4, 0)})
        self.assertEqual(app.canvas.selection, Bounds(3, 0, 5, 1))
        self.assertEqual(
            app.state_var.get(),
            "Selection flipped to the right",
        )

    def test_selection_transform_shortcuts_use_real_tk_key_events(self) -> None:
        app = self.make_app()
        self.root.deiconify()
        app.select_tool("select")
        self.root.update()
        app.canvas.focus_force()
        self.root.update()
        self.assertIs(self.root.focus_get(), app.canvas)

        cases = (
            (
                "<KeyPress-q>",
                0x0008,
                {(0, 1)},
                Bounds(0, 0, 1, 2),
                "Selection rotated 90° left",
            ),
            (
                "<KeyPress-e>",
                0x0008,
                {(1, 1)},
                Bounds(0, 0, 1, 2),
                "Selection rotated 90° right",
            ),
            (
                "<KeyPress-Q>",
                0x0009,
                {(-2, 0)},
                Bounds(-3, 0, -1, 1),
                "Selection flipped to the left",
            ),
            (
                "<KeyPress-E>",
                0x0009,
                {(4, 0)},
                Bounds(3, 0, 5, 1),
                "Selection flipped to the right",
            ),
        )
        for sequence, state, expected_pixels, expected_bounds, status in cases:
            with self.subTest(sequence=sequence):
                app.bitmap.clear()
                app.bitmap.set(1, 0, True)
                app.history.clear()
                app.canvas.selection = Bounds(0, 0, 2, 1)
                app.canvas.selection_visible = True

                app.canvas.event_generate(sequence, state=state)
                self.root.update()

                self.assertEqual(set(app.bitmap.iter_pixels()), expected_pixels)
                self.assertEqual(app.canvas.selection, expected_bounds)
                self.assertEqual(app.state_var.get(), status)
                self.assertTrue(app.history.can_undo)

    def test_real_qe_events_transform_held_paste_and_move_previews(
        self,
    ) -> None:
        app = self.make_app()
        self.root.deiconify()
        app.select_tool("select")
        self.root.update()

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
        stored_clipboard = app.canvas.selection_clipboard
        self.assertEqual(stored_clipboard, clipboard)
        self.assertTrue(app.canvas.begin_paste())
        self.root.update()
        app.canvas.focus_force()
        self.root.update()
        self.assertIs(self.root.focus_get(), app.canvas)

        app.canvas.event_generate(
            "<KeyPress>",
            keysym="slash",
            keycode=0x51,
            state=0x0008,
        )
        self.root.update()
        self.assertEqual(
            app.canvas._placement_payload,
            SelectionClipboard(
                width=3,
                height=4,
                pixels=((0, 2), (1, 1)),
            ),
        )
        self.assertIs(app.canvas.selection_clipboard, stored_clipboard)
        self.assertEqual(app.canvas.placement_dimensions, (3, 4))
        self.assertIn("PASTE 3 × 4", app.selection_status_var.get())
        self.assertTrue(app.canvas.find_withtag("placement-preview"))

        app.canvas.event_generate(
            "<KeyPress>",
            keysym="slash",
            keycode=0x45,
            state=0x0009,
        )
        self.root.update()
        self.assertEqual(
            app.canvas._placement_payload,
            SelectionClipboard(
                width=3,
                height=4,
                pixels=((1, 1), (2, 2)),
            ),
        )
        self.assertEqual(app.canvas.placement_target, (3, 0))
        self.assertIs(app.canvas.selection_clipboard, stored_clipboard)

        app.canvas._cancel_placement()
        app.bitmap.clear()
        app.bitmap.set(11, 20, True)
        app.bitmap.set(12, 21, True)
        app.canvas.selection = Bounds(10, 20, 13, 22)
        app.copy_selection()
        move_clipboard = app.canvas.selection_clipboard
        self.assertTrue(app.canvas.begin_move())

        app.canvas.event_generate(
            "<KeyPress>",
            keysym="slash",
            keycode=0x45,
            state=0x0008,
        )
        self.root.update()
        self.assertEqual(
            app.canvas._placement_payload,
            SelectionClipboard(
                width=3,
                height=4,
                pixels=((1, 2), (2, 1)),
            ),
        )
        self.assertIs(app.canvas.selection_clipboard, move_clipboard)
        self.assertIn("MOVE 3 × 4", app.selection_status_var.get())

        app.canvas.event_generate("<KeyPress-Q>", state=0x0009)
        self.root.update()
        self.assertEqual(
            app.canvas._placement_payload,
            SelectionClipboard(
                width=3,
                height=4,
                pixels=((0, 1), (1, 2)),
            ),
        )
        self.assertEqual(app.canvas.placement_target, (7, 20))
        self.assertIs(app.canvas.selection_clipboard, move_clipboard)

        app.canvas.event_generate("<KeyPress-Return>")
        self.root.update()
        self.assertEqual(set(app.bitmap.iter_pixels()), {(7, 21), (8, 22)})
        self.assertEqual(app.canvas.selection, Bounds(7, 20, 9, 23))
        self.assertIsNone(app.canvas.placement_mode)
        self.assertEqual(app.history.undo_label, "Move selection")

    def test_space_and_middle_pan_preserve_armed_move_and_paste(self) -> None:
        app = self.make_app()
        self.add_pixels(app, {(0, 0), (1, 0)})
        app.select_tool("select")
        app.canvas.selection = Bounds(0, 0, 1, 0)
        app.copy_selection()
        original_pixels = set(app.bitmap.iter_pixels())

        def arm(mode: str) -> None:
            if mode == "move":
                app.move_selection()
            else:
                app.paste_selection()
            self.assertEqual(app.canvas.placement_mode, mode)

        for mode in ("move", "paste"):
            for pan_method in ("space", "middle"):
                with self.subTest(mode=mode, pan_method=pan_method):
                    arm(mode)
                    start_pan = (app.canvas.pan_x, app.canvas.pan_y)
                    start = SimpleNamespace(x=80, y=70)
                    end = SimpleNamespace(x=113, y=92)

                    if pan_method == "space":
                        app.canvas._on_space_press(SimpleNamespace())
                        app.canvas._on_left_press(start)
                        app.canvas._on_left_drag(end)
                        app.canvas._on_left_release(end)
                        app.canvas._on_space_release(SimpleNamespace())
                    else:
                        app.canvas._on_middle_press(start)
                        app.canvas._on_middle_drag(end)
                        app.canvas._on_middle_release(end)

                    self.assertEqual(app.canvas.placement_mode, mode)
                    self.assertEqual(set(app.bitmap.iter_pixels()), original_pixels)
                    self.assertEqual(
                        (app.canvas.pan_x, app.canvas.pan_y),
                        (start_pan[0] + 33, start_pan[1] + 22),
                    )
                    app.canvas._cancel_placement()

    def test_delete_and_backspace_do_nothing_while_placement_is_armed(
        self,
    ) -> None:
        app = self.make_app()
        self.add_pixels(app, {(0, 0), (1, 0)})
        app.select_tool("select")
        app.canvas.selection = Bounds(0, 0, 1, 0)
        app.copy_selection()
        original_pixels = set(app.bitmap.iter_pixels())
        original_undo_label = app.history.undo_label

        def arm(mode: str) -> None:
            if mode == "move":
                app.move_selection()
            else:
                app.paste_selection()
            self.assertEqual(app.canvas.placement_mode, mode)

        for mode in ("move", "paste"):
            for key in ("Delete", "BackSpace"):
                with self.subTest(mode=mode, key=key):
                    arm(mode)
                    result = app.canvas._keyboard_erase(
                        SimpleNamespace(keysym=key)
                    )

                    self.assertEqual(result, "break")
                    self.assertEqual(app.canvas.placement_mode, mode)
                    self.assertEqual(set(app.bitmap.iter_pixels()), original_pixels)
                    self.assertEqual(app.history.undo_label, original_undo_label)
                    app.canvas._cancel_placement()

    def test_cancelling_transient_stroke_reverts_uncommitted_pixels(self) -> None:
        app = self.make_app()
        self.add_pixels(app, {(0, 0)}, label="committed pixel")
        screen_x, screen_y = app.canvas.world_to_screen(1.5, 0.5)
        app.canvas._begin_stroke(
            SimpleNamespace(x=screen_x, y=screen_y),
            True,
        )
        self.assertTrue(app.bitmap.has(1, 0))

        app.undo()

        self.assertEqual(set(app.bitmap.iter_pixels()), set())
        self.assertFalse(app.history.can_undo)

    def test_global_tool_and_movement_keys_ignore_spinboxes(self) -> None:
        app = self.make_app()
        app.bitmap.set(0, 0, True)
        app.select_tool("select")
        app.canvas.selection = Bounds(0, 0, 0, 0)
        spinbox = tk.Spinbox(self.root)
        start_x = app.canvas.pan_x

        with patch.object(self.root, "focus_get", return_value=spinbox):
            self.assertIsNone(
                app._tool_shortcut(SimpleNamespace(state=0), "draw")
            )
            self.assertIsNone(
                app._pan_shortcut(SimpleNamespace(state=0), 1, 0)
            )
            self.assertIsNone(
                app._save_or_fast_pan(SimpleNamespace(state=0x0004))
            )

        self.assertEqual(app.canvas.tool, "select")
        self.assertEqual(app.canvas.selection, Bounds(0, 0, 0, 0))
        self.assertEqual(app.canvas.pan_x, start_x)

        modal = tk.Toplevel(self.root)
        modal.grab_set()
        with patch.object(self.root, "focus_get", return_value=app.canvas):
            self.assertIsNone(
                app._tool_shortcut(SimpleNamespace(state=0), "draw")
            )
        self.assertEqual(app.canvas.tool, "select")
        modal.destroy()

    def test_invalid_reset_immediately_clears_stale_plan_and_code(self) -> None:
        app = self.make_app()
        self.add_pixels(app, {(0, 0)})
        app._refresh_plan()
        assert app.current_plan is not None
        app.generated = generate_level(app.current_plan)
        app.code_characters_var.set(
            f"Code characters: {app.generated.code_characters:,}"
        )
        app._update_action_states()
        self.assertEqual(str(app.copy_button["state"]), "normal")

        app.reset_var.set("not a number")

        self.assertIsNone(app.current_plan)
        self.assertIsNone(app.generated)
        self.assertEqual(app.stat_printer_size.get(), "Invalid reset")
        self.assertEqual(str(app.generate_button["state"]), "disabled")
        self.assertEqual(str(app.copy_button["state"]), "disabled")
        self.assertIn("whole number", app.state_var.get())
        self.assertEqual(app.code_characters_var.get(), "Code characters: —")
        app.fit()

        app.reset_var.set("3")
        app._refresh_plan()
        self.assertIsNotNone(app.current_plan)
        self.assertNotIn("whole number", app.state_var.get())

    def test_printer_optimization_setting_changes_the_live_plan(self) -> None:
        app = self.make_app(
            AppSettings(
                printer_optimization=PRINTER_OPTIMIZATION_LEGACY,
            )
        )
        self.add_pixels(app, {(0, 0), (0, 2)})
        app._refresh_plan()
        assert app.current_plan is not None
        legacy_fingerprint = app.current_plan.fingerprint
        self.assertEqual(
            app.current_plan.optimization_mode,
            PRINTER_OPTIMIZATION_LEGACY,
        )
        self.assertEqual(app.current_plan.pile_count, 3)

        app.settings = AppSettings(
            printer_optimization=PRINTER_OPTIMIZATION_FULL,
        )
        app._refresh_plan()
        assert app.current_plan is not None
        self.assertEqual(
            app.current_plan.optimization_mode,
            PRINTER_OPTIMIZATION_FULL,
        )
        self.assertEqual(app.current_plan.structure_rows, (0, 2))
        self.assertEqual(app.current_plan.pile_count, 2)
        self.assertNotEqual(app.current_plan.fingerprint, legacy_fingerprint)

    def test_saving_optimization_immediately_invalidates_old_code(self) -> None:
        legacy = AppSettings(
            printer_optimization=PRINTER_OPTIMIZATION_LEGACY,
        )
        app = self.make_app(legacy)
        self.add_pixels(app, {(0, 0), (0, 2)})
        app._refresh_plan()
        assert app.current_plan is not None
        app.generated = generate_level(app.current_plan)
        app._update_action_states()
        self.assertEqual(str(app.copy_button["state"]), "normal")

        full = AppSettings(
            printer_optimization=PRINTER_OPTIMIZATION_FULL,
        )
        with (
            patch(
                "cmmm_printer_studio.app.SettingsDialog.ask",
                return_value=full,
            ),
            patch(
                "cmmm_printer_studio.app.save_settings",
                return_value=full,
            ),
        ):
            app.show_settings()

        self.assertIsNone(app.generated)
        assert app.current_plan is not None
        self.assertEqual(
            app.current_plan.optimization_mode,
            PRINTER_OPTIMIZATION_FULL,
        )
        self.assertEqual(app.current_plan.structure_rows, (0, 2))
        self.assertEqual(str(app.copy_button["state"]), "disabled")
        self.assertEqual(str(app.generate_button["state"]), "normal")
        self.assertIn("plan updated", app.state_var.get())

    def test_saving_gap_merge_immediately_rebuilds_the_full_plan(self) -> None:
        spaced_settings = AppSettings(
            printer_optimization=PRINTER_OPTIMIZATION_FULL,
            merge_empty_structure_gaps=False,
        )
        app = self.make_app(spaced_settings)
        self.add_pixels(app, {(0, 0), (0, 20)})
        app._refresh_plan()
        assert app.current_plan is not None
        spaced_width = app.current_plan.world_width
        spaced_fingerprint = app.current_plan.fingerprint
        app.generated = generate_level(app.current_plan)
        app._update_action_states()
        self.assertEqual(str(app.copy_button["state"]), "normal")

        merged_settings = AppSettings(
            printer_optimization=PRINTER_OPTIMIZATION_FULL,
            merge_empty_structure_gaps=True,
        )
        with (
            patch(
                "cmmm_printer_studio.app.SettingsDialog.ask",
                return_value=merged_settings,
            ),
            patch(
                "cmmm_printer_studio.app.save_settings",
                return_value=merged_settings,
            ),
        ):
            app.show_settings()

        self.assertIsNone(app.generated)
        assert app.current_plan is not None
        self.assertTrue(app.current_plan.compacts_structure_gaps)
        self.assertEqual(app.current_plan.route_row_count, 2)
        self.assertEqual(app.current_plan.merged_structure_gap_count, 19)
        self.assertLess(app.current_plan.world_width, spaced_width)
        self.assertNotEqual(
            app.current_plan.fingerprint,
            spaced_fingerprint,
        )
        self.assertEqual(str(app.copy_button["state"]), "disabled")
        self.assertEqual(str(app.generate_button["state"]), "normal")
        self.assertIn("plan updated", app.state_var.get())

    def test_oversize_warning_is_deferred_until_generate(self) -> None:
        app = self.make_app()
        self.add_pixels(app, {(0, 0), (483, 0)})
        with patch.object(OversizeDialog, "ask", return_value=False) as ask:
            app._refresh_plan()
            self.assertIsNotNone(app.current_plan)
            assert app.current_plan is not None
            self.assertTrue(app.current_plan.oversized)
            ask.assert_not_called()
            self.assertNotIn("1000", app.stat_printer_size.get())

            app.generate()
            ask.assert_called_once_with(self.root, app.current_plan)
            self.assertIsNone(app._generation_thread)

    def test_character_count_display_tracks_current_generated_code(self) -> None:
        app = self.make_app()
        self.add_pixels(app, {(0, 0), (2, 1)})
        app._refresh_plan()
        assert app.current_plan is not None
        generated = generate_level(app.current_plan)

        app._generation_queue = queue.Queue()
        app._generation_queue.put(("result", generated))
        app._poll_generation()
        self.assertIs(app.generated, generated)
        self.assertEqual(
            app.code_characters_var.get(),
            f"Code characters: {len(generated.code):,}",
        )
        self.assertEqual(str(app.copy_button["state"]), "normal")

        self.add_pixels(app, {(4, 0)}, label="change current plan")
        app._refresh_plan()
        self.assertIsNone(app.generated)
        self.assertEqual(str(app.copy_button["state"]), "disabled")
        self.assertNotIn(f"{len(generated.code):,}", app.code_characters_var.get())

    def test_copy_code_confirmation_only_says_copied(self) -> None:
        app = self.make_app()
        self.add_pixels(app, {(0, 0)})
        app._refresh_plan()
        assert app.current_plan is not None
        generated = generate_level(app.current_plan)
        app.generated = generated

        with (
            patch.object(self.root, "clipboard_clear") as clipboard_clear,
            patch.object(self.root, "clipboard_append") as clipboard_append,
            patch.object(self.root, "update") as update,
        ):
            app.copy_code()

        clipboard_clear.assert_called_once_with()
        clipboard_append.assert_called_once_with(generated.code)
        update.assert_called_once_with()
        self.assertEqual(app.code_message_var.get(), "COPIED")
        self.assertNotIn("Ctrl+V", app.code_message_var.get())

    def test_nerd_info_dialog_reports_and_clears_detailed_data(self) -> None:
        plan = create_plan(
            snapshot_from_rows(["10101", "01010", "11100"]),
            2,
        )
        generated = generate_level(plan)
        dialog = NerdInfoDialog(self.root, plan, generated)
        self.root.update_idletasks()

        self.assertEqual(dialog.title(), "Information for nerds.")
        self.assertIsNone(dialog.grab_current())
        overview = dialog.overview.get("1.0", "end-1c")
        code_info = dialog.code_info.get("1.0", "end-1c")
        self.assertIn("Drawing size", overview)
        self.assertIn("Printer design", overview)
        self.assertIn("Smaller, Laggier", overview)
        self.assertIn("Full optimizations", overview)
        self.assertIn("Skipped empty structures", overview)
        self.assertIn("Merge empty gaps", overview)
        self.assertIn("Physical route rows", overview)
        self.assertIn("Alignment stages saved", overview)
        self.assertIn(f"{plan.world_width:,}", overview)
        self.assertIn("Plan fingerprint", overview)
        self.assertIn(f"{generated.code_characters:,}", code_info)
        self.assertIn(generated.sha256, code_info)
        self.assertEqual(len(dialog.pile_tree.get_children()), 3)

        larger_plan = create_plan(
            snapshot_from_rows(["10101", "01010", "11100"]),
            2,
            printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
        )
        dialog.update_data(larger_plan, None)
        self.assertIn(
            "Less laggy, Larger",
            dialog.overview.get("1.0", "end-1c"),
        )

        dialog.update_data(None, None)
        self.assertIn(
            "No printer plan yet",
            dialog.overview.get("1.0", "end-1c"),
        )
        self.assertIn(
            "No generated code yet",
            dialog.code_info.get("1.0", "end-1c"),
        )
        self.assertEqual(dialog.pile_tree.get_children(), ())
        dialog.destroy()

    def test_information_button_reuses_one_modeless_dialog(self) -> None:
        app = self.make_app()
        app.show_nerd_info()
        first = app._nerd_dialog
        self.assertIsNotNone(first)
        app.show_nerd_info()
        self.assertIs(app._nerd_dialog, first)
        assert first is not None
        first.destroy()

    def test_oversize_dialog_has_exact_requested_buttons(self) -> None:
        plan = create_plan(
            snapshot_from_rows(["1" + "0" * 483]),
            0,
        )
        self.assertTrue(plan.oversized)
        dialog = OversizeDialog(self.root, plan)
        self.root.update_idletasks()

        labels = {
            str(widget["text"])
            for widget in descendants(dialog)
            if isinstance(widget, tk.Button)
        }
        self.assertIn("Try something smaller?", labels)
        self.assertIn("I paid for the entire map!", labels)
        dialog._smaller()
        self.assertFalse(dialog.result)


if __name__ == "__main__":
    unittest.main()
