from __future__ import annotations

import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_support import SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.app import PrinterStudioApp
from cmmm_printer_studio.canvas_view import SelectionClipboard
from cmmm_printer_studio.model import Bounds, PixelCommand
from cmmm_printer_studio.printer import (
    PRINTER_DESIGN_LESS_LAGGY_LARGER,
    PRINTER_OPTIMIZATION_FULL,
    PRINTER_OPTIMIZATION_LEGACY,
)
from cmmm_printer_studio.settings import (
    PRINTER_OPTIMIZATION_OPTIONS,
    AppSettings,
)
from cmmm_printer_studio.text_dialogs import SettingsDialog, TextEntryDialog
from cmmm_printer_studio.text_tools import FONT_NAMES, render_text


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


class TextUiTests(unittest.TestCase):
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

    def assert_widget_inside(
        self,
        widget: tk.Misc,
        ancestor: tk.Misc,
    ) -> None:
        x, y, width, height = box_relative_to(widget, ancestor)
        self.assertGreater(width, 1)
        self.assertGreater(height, 1)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + width, ancestor.winfo_width())
        self.assertLessEqual(y + height, ancestor.winfo_height())

    def assert_toplevel_inside_root(self, dialog: tk.Toplevel) -> None:
        root_x = self.root.winfo_rootx()
        root_y = self.root.winfo_rooty()
        dialog_x = dialog.winfo_rootx()
        dialog_y = dialog.winfo_rooty()
        self.assertGreaterEqual(dialog_x, root_x)
        self.assertGreaterEqual(dialog_y, root_y)
        self.assertLessEqual(
            dialog_x + dialog.winfo_width(),
            root_x + self.root.winfo_width(),
        )
        self.assertLessEqual(
            dialog_y + dialog.winfo_height(),
            root_y + self.root.winfo_height(),
        )

    def test_settings_has_general_and_text_tabs_and_contextual_ctrl_z(
        self,
    ) -> None:
        dialog = SettingsDialog(
            self.root,
            AppSettings(),
            initial_tab="text",
            return_to_text=True,
        )
        self.root.update_idletasks()

        tab_names = tuple(
            dialog.notebook.tab(tab_id, "text")
            for tab_id in dialog.notebook.tabs()
        )
        self.assertEqual(tab_names, ("General", "Text"))
        self.assertEqual(
            dialog.notebook.tab(dialog.notebook.select(), "text"),
            "Text",
        )
        self.assertEqual(tuple(dialog.font_box["values"]), FONT_NAMES)
        optimization_names = dict(PRINTER_OPTIMIZATION_OPTIONS)
        self.assertEqual(
            tuple(dialog.printer_optimization_box["values"]),
            tuple(optimization_names.values()),
        )
        self.assertEqual(
            dialog.printer_optimization_var.get(),
            optimization_names[PRINTER_OPTIMIZATION_FULL],
        )
        self.assertTrue(dialog.merge_empty_structure_gaps_var.get())
        self.assertEqual(
            str(dialog.merge_empty_structure_gaps_check["state"]),
            "normal",
        )
        self.assertGreaterEqual(len(dialog.font_box["values"]), 3)
        self.assertEqual(len(dialog.text_spacing_spinboxes), 3)
        self.assertTrue(dialog.bind("<Control-z>"))
        self.assertTrue(dialog.bind("<Control-Z>"))

        self.assertEqual(dialog._return_to_text(), "break")
        self.assertTrue(dialog.returned_to_text)
        self.assertIsNone(dialog.result)
        self.assertFalse(dialog.winfo_exists())

        normal = SettingsDialog(
            self.root,
            AppSettings(
                printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
            ),
            initial_tab="general",
            return_to_text=False,
        )
        self.root.update_idletasks()
        self.assertEqual(normal.bind("<Control-z>"), "")
        self.assertEqual(normal.bind("<Control-Z>"), "")
        self.assertEqual(normal._return_to_text(), "break")
        self.assertFalse(normal.returned_to_text)
        self.assertTrue(normal.winfo_exists())
        normal.printer_optimization_var.set(
            optimization_names[PRINTER_OPTIMIZATION_LEGACY]
        )
        normal.merge_empty_structure_gaps_var.set(False)
        normal._sync_gap_option_state()
        self.assertEqual(
            str(normal.merge_empty_structure_gaps_check["state"]),
            "disabled",
        )
        normal._accept()
        assert normal.result is not None
        self.assertEqual(
            normal.result.printer_optimization,
            PRINTER_OPTIMIZATION_LEGACY,
        )
        self.assertFalse(normal.result.merge_empty_structure_gaps)
        self.assertEqual(
            normal.result.printer_design,
            PRINTER_DESIGN_LESS_LAGGY_LARGER,
        )

    def test_text_settings_callback_preserves_draft_and_restores_editor(
        self,
    ) -> None:
        draft = "First line\nSecond line!"
        changed = AppSettings(
            text_font_id="compact_3x5",
            text_letter_spacing=4,
            text_word_spacing=9,
            text_line_spacing=3,
        )
        observed: dict[str, object] = {}

        def open_text_settings(master: tk.Misc) -> AppSettings:
            observed["master"] = master
            observed["draft"] = master.text_widget.get("1.0", "end-1c")
            observed["grab_during_callback"] = master.grab_current()
            return changed

        dialog = TextEntryDialog(
            self.root,
            AppSettings(),
            open_text_settings,
        )
        dialog.text_widget.insert("1.0", draft)
        dialog.text_settings_button.focus_set()
        self.root.update_idletasks()

        with patch.object(dialog.text_widget, "focus_set") as focus_editor:
            dialog._open_text_settings()

        self.assertIs(observed["master"], dialog)
        self.assertEqual(observed["draft"], draft)
        self.assertIsNone(observed["grab_during_callback"])
        self.assertEqual(dialog.text_widget.get("1.0", "end-1c"), draft)
        self.assertEqual(dialog.current_settings, changed.validated())
        self.assertIs(dialog.grab_current(), dialog)
        focus_editor.assert_called_once_with()
        self.assertIn("Compact", dialog.settings_summary_var.get())
        dialog._cancel()

    def test_large_draft_pauses_preview_but_accept_renders_once(self) -> None:
        dialog = TextEntryDialog(
            self.root,
            AppSettings(),
            lambda _master: AppSettings(),
        )
        large_draft = "A" * (dialog.PREVIEW_CHARACTER_LIMIT + 1)
        dialog.text_widget.insert("1.0", large_draft)
        dialog.text_widget.edit_modified(False)
        if dialog._preview_after_id is not None:
            dialog.after_cancel(dialog._preview_after_id)
            dialog._preview_after_id = None

        with patch.object(
            dialog,
            "_render",
            wraps=dialog._render,
        ) as render:
            dialog._refresh_preview()

            render.assert_not_called()
            self.assertIsNone(dialog.preview_result)
            self.assertIn(
                "Live preview paused",
                dialog.preview_status_var.get(),
            )
            preview_labels = {
                dialog.preview.itemcget(item, "text")
                for item in dialog.preview.find_all()
                if dialog.preview.type(item) == "text"
            }
            self.assertTrue(
                any("LIVE PREVIEW PAUSED" in label for label in preview_labels)
            )

            dialog._accept()

        render.assert_called_once_with()
        self.assertIsNotNone(dialog.result)
        assert dialog.result is not None
        self.assertEqual(
            dialog.result.metrics.character_count,
            len(large_draft),
        )
        self.assertFalse(dialog.result.empty)
        self.assertFalse(dialog.winfo_exists())

    def test_ctrl_t_binding_and_edit_menu_entry(self) -> None:
        app = self.make_app()
        self.assertTrue(self.root.bind_all("<Control-t>"))
        self.assertTrue(self.root.bind_all("<Control-T>"))

        main_menu = self.root.nametowidget(str(self.root.cget("menu")))
        edit_menu = None
        for index in range(int(main_menu.index("end")) + 1):
            if (
                main_menu.type(index) == "cascade"
                and main_menu.entrycget(index, "label") == "Edit"
            ):
                edit_menu = main_menu.nametowidget(
                    main_menu.entrycget(index, "menu")
                )
                break
        self.assertIsNotNone(edit_menu)
        assert edit_menu is not None
        entries = {
            edit_menu.entrycget(index, "label"): edit_menu.entrycget(
                index,
                "accelerator",
            )
            for index in range(int(edit_menu.index("end")) + 1)
            if edit_menu.type(index) == "command"
        }
        self.assertEqual(entries.get("Add text…"), "Ctrl+T")

        with patch.object(app, "show_text") as show_text:
            self.assertEqual(
                app._text_shortcut(SimpleNamespace()),
                "break",
            )
        show_text.assert_called_once_with()

        modal = tk.Toplevel(self.root)
        modal.grab_set()
        with patch.object(app, "show_text") as show_text:
            self.assertIsNone(app._text_shortcut(SimpleNamespace()))
        show_text.assert_not_called()
        modal.destroy()

    def test_show_text_arms_exact_internal_paste_without_early_edit(
        self,
    ) -> None:
        app = self.make_app()
        existing_pixel = (90, -40)
        app.bitmap.set(*existing_pixel, True)
        app.history.push(
            PixelCommand(
                "existing drawing",
                {existing_pixel: False},
                {existing_pixel: True},
            )
        )
        app._mark_saved()
        rendered = render_text(
            "A\nB",
            font_id="classic_5x7",
            letter_spacing=2,
            word_spacing=5,
            line_spacing=2,
        )
        before_pixels = set(app.bitmap.iter_pixels())
        before_history_count = len(app.history._undo)
        before_history_label = app.history.undo_label
        before_dirty = app.dirty

        with patch(
            "cmmm_printer_studio.app.TextEntryDialog.ask",
            return_value=rendered,
        ) as ask:
            app.show_text()

        ask.assert_called_once()
        self.assertIs(ask.call_args.args[0], self.root)
        self.assertIs(ask.call_args.args[1], app.settings)
        self.assertTrue(callable(ask.call_args.args[2]))
        self.assertEqual(app.canvas.tool, "select")
        self.assertEqual(app.tool_var.get(), "select")
        self.assertEqual(
            app.canvas.selection_clipboard,
            SelectionClipboard(
                rendered.width,
                rendered.height,
                tuple(sorted(set(rendered.pixels))),
            ),
        )
        self.assertEqual(app.canvas.placement_mode, "paste")
        self.assertIsNone(app.canvas.selection)
        self.assertEqual(set(app.bitmap.iter_pixels()), before_pixels)
        self.assertEqual(len(app.history._undo), before_history_count)
        self.assertEqual(app.history.undo_label, before_history_label)
        self.assertEqual(app.dirty, before_dirty)
        self.root.update_idletasks()
        self.assertEqual(app.selection_toolbar.winfo_manager(), "place")
        self.assertIn("Text ready", app.state_var.get())

        target = (-30, 18)
        app.canvas._commit_placement(target)
        expected_text = {
            (target[0] + x, target[1] + y)
            for x, y in rendered.pixels
        }
        self.assertEqual(
            set(app.bitmap.iter_pixels()),
            before_pixels | expected_text,
        )
        self.assertEqual(len(app.history._undo), before_history_count + 1)
        self.assertEqual(app.history.undo_label, "Paste selection")
        self.assertTrue(app.dirty)
        self.assertEqual(
            app.canvas.selection,
            Bounds(
                target[0],
                target[1],
                target[0] + rendered.width - 1,
                target[1] + rendered.height - 1,
            ),
        )

    def test_cancelled_text_dialog_preserves_existing_armed_state(
        self,
    ) -> None:
        app = self.make_app()
        app.select_tool("select")
        app.canvas.load_selection_clipboard(
            3,
            2,
            ((0, 0), (2, 1)),
        )
        app.canvas.begin_paste()
        before_clipboard = app.canvas.selection_clipboard
        before_pixels = set(app.bitmap.iter_pixels())
        before_history_count = len(app.history._undo)
        before_state = app.state_var.get()
        before_dirty = app.dirty

        with patch(
            "cmmm_printer_studio.app.TextEntryDialog.ask",
            return_value=None,
        ):
            app.show_text()

        self.assertEqual(app.canvas.tool, "select")
        self.assertIs(app.canvas.selection_clipboard, before_clipboard)
        self.assertEqual(app.canvas.placement_mode, "paste")
        self.assertEqual(set(app.bitmap.iter_pixels()), before_pixels)
        self.assertEqual(len(app.history._undo), before_history_count)
        self.assertEqual(app.state_var.get(), before_state)
        self.assertEqual(app.dirty, before_dirty)

    def test_external_clipboard_api_normalizes_and_validates_atomically(
        self,
    ) -> None:
        app = self.make_app()
        count = app.canvas.load_selection_clipboard(
            3,
            2,
            ((2, 1), (0, 0), (2, 1)),
        )
        self.assertEqual(count, 2)
        self.assertEqual(
            app.canvas.selection_clipboard,
            SelectionClipboard(3, 2, ((0, 0), (2, 1))),
        )
        self.assertTrue(app.canvas.begin_paste())
        previous = app.canvas.selection_clipboard

        invalid_cases = (
            (0, 2, ((0, 0),)),
            (3, 0, ((0, 0),)),
            (3, 2, ((-1, 0),)),
            (3, 2, ((3, 0),)),
            (3, 2, ((0, 2),)),
        )
        for width, height, pixels in invalid_cases:
            with self.subTest(width=width, height=height, pixels=pixels):
                with self.assertRaises(ValueError):
                    app.canvas.load_selection_clipboard(
                        width,
                        height,
                        pixels,
                    )
                self.assertIs(app.canvas.selection_clipboard, previous)
                self.assertEqual(app.canvas.placement_mode, "paste")

        self.assertEqual(
            app.canvas.load_selection_clipboard(4, 4, ()),
            0,
        )
        self.assertIsNone(app.canvas.selection_clipboard)
        self.assertFalse(app.canvas.clipboard_available)
        self.assertIsNone(app.canvas.placement_mode)

    def test_text_and_settings_controls_fit_without_fullscreen(self) -> None:
        self.root.geometry("1080x680+30+30")
        self.root.deiconify()
        self.root.update()

        settings = SettingsDialog(
            self.root,
            AppSettings(),
            initial_tab="general",
        )
        self.root.update()
        self.assert_toplevel_inside_root(settings)
        self.assertLessEqual(settings.winfo_width(), self.root.winfo_width())
        self.assertLessEqual(settings.winfo_height(), self.root.winfo_height())
        self.assert_widget_inside(settings.pan_pixels_spinbox, settings)
        self.assert_widget_inside(settings.fast_multiplier_spinbox, settings)

        settings.notebook.select(settings.text_page)
        self.root.update()
        self.assert_widget_inside(settings.font_box, settings)
        for spinbox in settings.text_spacing_spinboxes:
            self.assert_widget_inside(spinbox, settings)
        visible_settings_buttons = [
            widget
            for widget in descendants(settings)
            if isinstance(widget, tk.Button)
            and str(widget["text"]) in {"Cancel", "Save settings"}
        ]
        self.assertEqual(len(visible_settings_buttons), 2)
        for button in visible_settings_buttons:
            self.assert_widget_inside(button, settings)
        settings.destroy()

        text_dialog = TextEntryDialog(
            self.root,
            AppSettings(),
            lambda _master: AppSettings(),
        )
        self.root.update()
        self.assert_toplevel_inside_root(text_dialog)
        self.assertLessEqual(text_dialog.winfo_width(), self.root.winfo_width())
        self.assertLessEqual(text_dialog.winfo_height(), self.root.winfo_height())
        for widget in (
            text_dialog.text_widget,
            text_dialog.text_settings_button,
            text_dialog.cancel_button,
            text_dialog.prepare_button,
        ):
            self.assert_widget_inside(widget, text_dialog)
        text_dialog._cancel()

    def test_general_settings_scroll_at_minimum_size_and_high_dpi(self) -> None:
        original_scaling = float(self.root.tk.call("tk", "scaling"))
        settings: SettingsDialog | None = None
        try:
            self.root.tk.call("tk", "scaling", 2.0)
            self.root.geometry("1080x680+30+30")
            self.root.deiconify()
            self.root.update()

            settings = SettingsDialog(
                self.root,
                AppSettings(),
                initial_tab="general",
            )
            settings.geometry("620x520")
            self.root.update()

            self.assertTrue(settings.cancel_button.winfo_ismapped())
            self.assertTrue(settings.save_button.winfo_ismapped())
            self.assert_widget_inside(settings.cancel_button, settings)
            self.assert_widget_inside(settings.save_button, settings)
            self.assertTrue(
                settings.merge_empty_structure_gaps_check.winfo_ismapped()
            )

            scroll_bounds = tuple(
                int(float(value))
                for value in str(
                    settings.general_canvas["scrollregion"]
                ).split()
            )
            self.assertEqual(len(scroll_bounds), 4)
            self.assertGreater(
                scroll_bounds[3] - scroll_bounds[1],
                settings.general_canvas.winfo_height(),
            )

            settings.general_canvas.yview_moveto(1.0)
            self.root.update()
            canvas_top = settings.general_canvas.winfo_rooty()
            canvas_bottom = canvas_top + settings.general_canvas.winfo_height()
            for spinbox in (
                settings.pan_pixels_spinbox,
                settings.fast_multiplier_spinbox,
            ):
                spinbox_top = spinbox.winfo_rooty()
                spinbox_bottom = spinbox_top + spinbox.winfo_height()
                self.assertGreater(spinbox_bottom, canvas_top)
                self.assertLess(spinbox_top, canvas_bottom)
        finally:
            if settings is not None and settings.winfo_exists():
                settings.destroy()
            self.root.tk.call("tk", "scaling", original_scaling)


if __name__ == "__main__":
    unittest.main()
