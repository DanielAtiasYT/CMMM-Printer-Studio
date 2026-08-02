from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from tkinter import messagebox, ttk

from .settings import (
    PRINTER_OPTIMIZATION_OPTIONS,
    PRINTER_OPTIMIZATION_FULL,
    SELECTION_CLEAR,
    SELECTION_KEEP_HIDDEN,
    SUPPORTED_OUTPUT_FORMATS,
    AppSettings,
)
from .text_tools import (
    FONT_NAMES,
    RenderedText,
    TextRenderError,
    UnsupportedCharacterError,
    font_id_from_name,
    get_font,
    render_text,
)


BG = "#171C24"
PANEL = "#252D38"
TEXT = "#E8EDF3"
MUTED = "#98A6B5"
CYAN = "#54D8FF"
YELLOW = "#FFD84A"
GREEN = "#79E39B"
PRINTER_OPTIMIZATION_LABELS = dict(PRINTER_OPTIMIZATION_OPTIONS)
PRINTER_OPTIMIZATION_IDS = {
    label: mode for mode, label in PRINTER_OPTIMIZATION_OPTIONS
}


class SettingsDialog(tk.Toplevel):
    """All persistent Printer Studio settings, including the Text section."""

    def __init__(
        self,
        master: tk.Misc,
        settings: AppSettings,
        *,
        initial_tab: str = "general",
        return_to_text: bool = False,
    ) -> None:
        super().__init__(master)
        self.result: AppSettings | None = None
        self.returned_to_text = False
        self._return_to_text_enabled = return_to_text
        self.title("CMMM Printer Studio Settings")
        self.configure(background=BG)
        self.geometry("680x570")
        self.minsize(620, 520)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        current = settings.validated()
        self.printer_design = current.printer_design
        self.output_format_var = tk.StringVar(value=current.output_format)
        self.printer_optimization_var = tk.StringVar(
            value=PRINTER_OPTIMIZATION_LABELS[
                current.printer_optimization
            ]
        )
        self.merge_empty_structure_gaps_var = tk.BooleanVar(
            value=current.merge_empty_structure_gaps
        )
        self.selection_var = tk.StringVar(value=current.selection_when_pen)
        self.pan_pixels_var = tk.StringVar(value=str(current.pan_pixels))
        self.fast_multiplier_var = tk.StringVar(
            value=str(current.fast_pan_multiplier)
        )
        self.text_font_var = tk.StringVar(
            value=get_font(current.text_font_id).name
        )
        self.letter_spacing_var = tk.StringVar(
            value=str(current.text_letter_spacing)
        )
        self.word_spacing_var = tk.StringVar(
            value=str(current.text_word_spacing)
        )
        self.line_spacing_var = tk.StringVar(
            value=str(current.text_line_spacing)
        )

        outer = tk.Frame(self, background=BG, padx=22, pady=18)
        outer.pack(fill="both", expand=True)
        outer.grid_columnconfigure(0, weight=1)
        outer.grid_rowconfigure(1, weight=1)
        header = tk.Frame(outer, background=BG)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        tk.Label(
            header,
            text="SETTINGS",
            background=BG,
            foreground=CYAN,
            font=("Segoe UI Semibold", 16),
        ).pack(side="left")
        if return_to_text:
            tk.Label(
                header,
                text="Ctrl+Z: back to Text",
                background=BG,
                foreground=YELLOW,
                font=("Segoe UI Semibold", 9),
            ).pack(side="right")

        self.notebook = ttk.Notebook(outer)
        self.notebook.grid(row=1, column=0, sticky="nsew")
        self.general_tab = tk.Frame(
            self.notebook,
            background=BG,
        )
        self.general_canvas = tk.Canvas(
            self.general_tab,
            background=BG,
            borderwidth=0,
            highlightthickness=0,
            takefocus=True,
        )
        self.general_scrollbar = ttk.Scrollbar(
            self.general_tab,
            orient="vertical",
            command=self.general_canvas.yview,
        )
        self.general_canvas.configure(
            yscrollcommand=self.general_scrollbar.set
        )
        self.general_scrollbar.pack(side="right", fill="y")
        self.general_canvas.pack(side="left", fill="both", expand=True)
        self.general_page = tk.Frame(
            self.general_canvas,
            background=BG,
            padx=18,
            pady=12,
        )
        self._general_canvas_window = self.general_canvas.create_window(
            (0, 0),
            window=self.general_page,
            anchor="nw",
        )
        self.general_page.bind(
            "<Configure>",
            self._sync_general_scrollregion,
        )
        self.general_canvas.bind(
            "<Configure>",
            self._resize_general_page,
        )
        self.text_page = tk.Frame(
            self.notebook,
            background=BG,
            padx=18,
            pady=12,
        )
        self.notebook.add(self.general_tab, text="General")
        self.notebook.add(self.text_page, text="Text")
        self._build_general_page()
        self._bind_general_mousewheel()
        self._build_text_page()
        self.notebook.select(
            self.text_page if initial_tab == "text" else self.general_tab
        )

        buttons = tk.Frame(outer, background=BG)
        buttons.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        self.cancel_button = tk.Button(
            buttons,
            text="Cancel",
            command=self.destroy,
            background="#303A47",
            foreground="#FFFFFF",
            activebackground="#3B4858",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=20,
            pady=9,
            font=("Segoe UI Semibold", 10),
        )
        self.cancel_button.pack(side="left")
        self.save_button = tk.Button(
            buttons,
            text="Save settings",
            command=self._accept,
            background=YELLOW,
            foreground="#17130A",
            activebackground="#FFE36F",
            activeforeground="#17130A",
            relief="flat",
            padx=20,
            pady=9,
            font=("Segoe UI Semibold", 10),
        )
        self.save_button.pack(side="right")

        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Return>", lambda _event: self._accept())
        if return_to_text:
            self._bind_return_shortcut()
        self.grab_set()
        self.update_idletasks()
        self._center_over(master)
        self.focus_force()

    def _build_general_page(self) -> None:
        body = self.general_page
        self._label(body, "CMMM output format")
        self.format_box = ttk.Combobox(
            body,
            textvariable=self.output_format_var,
            values=SUPPORTED_OUTPUT_FORMATS,
            state="readonly",
            width=22,
        )
        self.format_box.pack(fill="x", pady=(4, 3))
        self._help(
            body,
            "V3 is the proven printer level format and remains the default.",
        )

        self._label(body, "Printer optimization")
        self.printer_optimization_box = ttk.Combobox(
            body,
            textvariable=self.printer_optimization_var,
            values=tuple(PRINTER_OPTIMIZATION_IDS),
            state="readonly",
            width=32,
        )
        self.printer_optimization_box.pack(fill="x", pady=(4, 3))
        self.printer_optimization_box.bind(
            "<<ComboboxSelected>>",
            self._sync_gap_option_state,
        )
        self._help(
            body,
            "Full optimizations compacts the selected printer design and "
            "removes whole empty structures. Legacy keeps unoptimized "
            "storage sizing.",
        )
        self.merge_empty_structure_gaps_check = tk.Checkbutton(
            body,
            text="Merge empty structure gaps (recommended)",
            variable=self.merge_empty_structure_gaps_var,
            anchor="w",
            background=BG,
            foreground=TEXT,
            activebackground=BG,
            activeforeground="#FFFFFF",
            disabledforeground=MUTED,
            selectcolor=PANEL,
            font=("Segoe UI", 10),
        )
        self.merge_empty_structure_gaps_check.pack(fill="x", pady=(6, 1))
        self._help(
            body,
            "Full mode closes empty gaps inside the printer paths while "
            "keeping every blank row in the printed image.",
        )
        self._sync_gap_option_state()

        self._label(body, "When switching from Selector to Pen")
        for value, label in (
            (SELECTION_CLEAR, "Clear the selection box and menu (default)"),
            (
                SELECTION_KEEP_HIDDEN,
                "Keep the selection hidden until I return to Selector",
            ),
        ):
            tk.Radiobutton(
                body,
                text=label,
                variable=self.selection_var,
                value=value,
                anchor="w",
                background=BG,
                foreground=TEXT,
                activebackground=BG,
                activeforeground="#FFFFFF",
                selectcolor=PANEL,
                font=("Segoe UI", 10),
            ).pack(fill="x", pady=2)

        self._label(body, "WASD movement")
        movement = tk.Frame(body, background=BG)
        movement.pack(fill="x", pady=(4, 3))
        tk.Label(
            movement,
            text="Normal pixels",
            background=BG,
            foreground="#C6D0DC",
            font=("Segoe UI", 10),
        ).pack(side="left")
        self.pan_pixels_spinbox = tk.Spinbox(
            movement,
            from_=12,
            to=240,
            textvariable=self.pan_pixels_var,
            width=6,
            justify="right",
        )
        self.pan_pixels_spinbox.pack(side="left", padx=(8, 24))
        tk.Label(
            movement,
            text="Ctrl multiplier",
            background=BG,
            foreground="#C6D0DC",
            font=("Segoe UI", 10),
        ).pack(side="left")
        self.fast_multiplier_spinbox = tk.Spinbox(
            movement,
            from_=2,
            to=10,
            textvariable=self.fast_multiplier_var,
            width=5,
            justify="right",
        )
        self.fast_multiplier_spinbox.pack(side="left", padx=(8, 0))

    def _build_text_page(self) -> None:
        body = self.text_page
        self._label(body, "Block font")
        self.font_box = ttk.Combobox(
            body,
            textvariable=self.text_font_var,
            values=FONT_NAMES,
            state="readonly",
            width=30,
        )
        self.font_box.pack(fill="x", pady=(4, 3))
        self._help(
            body,
            "Original Printer 5×6 keeps the verified old lettering exactly and "
            "adds a complete A–Z, a–z, and 0–9 set in the same style. It is "
            "the default.",
        )

        self._label(body, "Spacing in blank blocks")
        grid = tk.Frame(body, background=BG)
        grid.pack(fill="x", pady=(6, 2))
        rows = (
            (
                "Between letters",
                self.letter_spacing_var,
                0,
                20,
                "The blank blocks inserted between neighboring characters.",
            ),
            (
                "For each typed space",
                self.word_spacing_var,
                1,
                40,
                "The horizontal width of one normal space character.",
            ),
            (
                "Between lines",
                self.line_spacing_var,
                0,
                20,
                "The blank rows inserted between multiline text rows.",
            ),
        )
        self.text_spacing_spinboxes: list[tk.Spinbox] = []
        for row, (label, variable, minimum, maximum, help_text) in enumerate(
            rows
        ):
            tk.Label(
                grid,
                text=label,
                anchor="w",
                background=BG,
                foreground=TEXT,
                font=("Segoe UI", 10),
            ).grid(row=row * 2, column=0, sticky="w", pady=(5, 0))
            spinbox = tk.Spinbox(
                grid,
                from_=minimum,
                to=maximum,
                textvariable=variable,
                width=7,
                justify="right",
            )
            spinbox.grid(
                row=row * 2,
                column=1,
                sticky="e",
                padx=(16, 0),
                pady=(5, 0),
            )
            self.text_spacing_spinboxes.append(spinbox)
            tk.Label(
                grid,
                text=help_text,
                anchor="w",
                justify="left",
                background=BG,
                foreground=MUTED,
                font=("Segoe UI", 9),
            ).grid(
                row=row * 2 + 1,
                column=0,
                columnspan=2,
                sticky="ew",
            )
        grid.columnconfigure(0, weight=1)

    @staticmethod
    def _label(parent: tk.Misc, text: str) -> None:
        tk.Label(
            parent,
            text=text.upper(),
            anchor="w",
            background=BG,
            foreground=GREEN,
            font=("Segoe UI Semibold", 9),
        ).pack(fill="x", pady=(12, 0))

    @staticmethod
    def _help(parent: tk.Misc, text: str) -> None:
        tk.Label(
            parent,
            text=text,
            anchor="w",
            justify="left",
            wraplength=560,
            background=BG,
            foreground=MUTED,
            font=("Segoe UI", 9),
        ).pack(fill="x")

    def _sync_general_scrollregion(
        self,
        _event: tk.Event | None = None,
    ) -> None:
        bounds = self.general_canvas.bbox("all")
        if bounds is not None:
            self.general_canvas.configure(scrollregion=bounds)

    def _resize_general_page(self, event: tk.Event) -> None:
        self.general_canvas.itemconfigure(
            self._general_canvas_window,
            width=max(1, event.width),
        )

    def _bind_general_mousewheel(self) -> None:
        pending: list[tk.Misc] = [self.general_canvas, self.general_page]
        while pending:
            widget = pending.pop()
            widget.bind("<MouseWheel>", self._scroll_general, add="+")
            pending.extend(widget.winfo_children())

    def _scroll_general(self, event: tk.Event) -> str | None:
        if self.notebook.select() != str(self.general_tab):
            return None
        if event.delta:
            self.general_canvas.yview_scroll(
                -1 if event.delta > 0 else 1,
                "units",
            )
        return "break"

    def _sync_gap_option_state(
        self,
        _event: tk.Event | None = None,
    ) -> None:
        full_label = PRINTER_OPTIMIZATION_LABELS[
            PRINTER_OPTIMIZATION_FULL
        ]
        state = (
            "normal"
            if self.printer_optimization_var.get() == full_label
            else "disabled"
        )
        self.merge_empty_structure_gaps_check.configure(state=state)

    def _center_over(self, master: tk.Misc) -> None:
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
        y = master.winfo_rooty() + (
            master.winfo_height() - self.winfo_height()
        ) // 2
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _bind_return_shortcut(self) -> None:
        pending: list[tk.Misc] = [self]
        while pending:
            widget = pending.pop()
            widget.bind("<Control-z>", self._return_to_text)
            widget.bind("<Control-Z>", self._return_to_text)
            pending.extend(widget.winfo_children())

    def _return_to_text(self, _event: tk.Event | None = None) -> str:
        if not self._return_to_text_enabled:
            return "break"
        self.returned_to_text = True
        self.destroy()
        return "break"

    def _accept(self) -> None:
        try:
            settings = AppSettings(
                output_format=self.output_format_var.get(),
                printer_design=self.printer_design,
                printer_optimization=PRINTER_OPTIMIZATION_IDS[
                    self.printer_optimization_var.get()
                ],
                merge_empty_structure_gaps=(
                    self.merge_empty_structure_gaps_var.get()
                ),
                selection_when_pen=self.selection_var.get(),
                pan_pixels=int(self.pan_pixels_var.get()),
                fast_pan_multiplier=int(self.fast_multiplier_var.get()),
                text_font_id=font_id_from_name(self.text_font_var.get()),
                text_letter_spacing=int(self.letter_spacing_var.get()),
                text_word_spacing=int(self.word_spacing_var.get()),
                text_line_spacing=int(self.line_spacing_var.get()),
            ).validated()
        except (KeyError, TypeError, ValueError, TextRenderError):
            messagebox.showerror(
                "Invalid settings",
                "Movement and text spacing values must be whole numbers.",
                parent=self,
            )
            return
        self.result = settings
        self.destroy()

    @classmethod
    def ask(
        cls,
        master: tk.Misc,
        settings: AppSettings,
        *,
        initial_tab: str = "general",
        return_to_text: bool = False,
    ) -> AppSettings | None:
        dialog = cls(
            master,
            settings,
            initial_tab=initial_tab,
            return_to_text=return_to_text,
        )
        master.wait_window(dialog)
        return dialog.result


class TextEntryDialog(tk.Toplevel):
    """Type and preview text before handing it to the Selector clipboard."""

    PREVIEW_PIXEL_LIMIT = 6_000
    PREVIEW_CHARACTER_LIMIT = 2_000

    def __init__(
        self,
        master: tk.Misc,
        settings: AppSettings,
        open_text_settings: Callable[[tk.Misc], AppSettings],
    ) -> None:
        super().__init__(master)
        self.result: RenderedText | None = None
        self.current_settings = settings.validated()
        self._open_text_settings_callback = open_text_settings
        self._preview_after_id: str | None = None
        self.preview_result: RenderedText | None = None
        self.title("Text — CMMM Printer Studio")
        self.configure(background=BG)
        self.geometry("760x590")
        self.minsize(680, 520)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        body = tk.Frame(self, background=BG, padx=20, pady=16)
        body.pack(fill="both", expand=True)
        tk.Label(
            body,
            text="TEXT",
            background=BG,
            foreground=CYAN,
            font=("Segoe UI Semibold", 17),
        ).pack(anchor="w")
        tk.Label(
            body,
            text=(
                "Type one or more lines below. Original keeps the verified old "
                "lettering and supports every A–Z, a–z, and 0–9 character. "
                "The drawing changes only when you place the preview."
            ),
            background=BG,
            foreground=MUTED,
            justify="left",
            wraplength=700,
            font=("Segoe UI", 9),
        ).pack(fill="x", pady=(2, 9))

        editor_frame = tk.Frame(body, background=PANEL)
        editor_frame.pack(fill="x")
        self.text_widget = tk.Text(
            editor_frame,
            height=7,
            wrap="none",
            undo=True,
            autoseparators=True,
            maxundo=-1,
            background="#10151C",
            foreground=TEXT,
            insertbackground="#FFFFFF",
            selectbackground="#31566A",
            relief="flat",
            padx=10,
            pady=8,
            font=("Consolas", 11),
        )
        editor_y = ttk.Scrollbar(
            editor_frame,
            orient="vertical",
            command=self.text_widget.yview,
        )
        editor_x = ttk.Scrollbar(
            editor_frame,
            orient="horizontal",
            command=self.text_widget.xview,
        )
        self.text_widget.configure(
            yscrollcommand=editor_y.set,
            xscrollcommand=editor_x.set,
        )
        self.text_widget.grid(row=0, column=0, sticky="nsew")
        editor_y.grid(row=0, column=1, sticky="ns")
        editor_x.grid(row=1, column=0, sticky="ew")
        editor_frame.columnconfigure(0, weight=1)
        editor_frame.rowconfigure(0, weight=1)

        settings_bar = tk.Frame(body, background=PANEL, padx=10, pady=8)
        settings_bar.pack(fill="x", pady=(10, 8))
        self.settings_summary_var = tk.StringVar()
        tk.Label(
            settings_bar,
            textvariable=self.settings_summary_var,
            background=PANEL,
            foreground=TEXT,
            justify="left",
            anchor="w",
            font=("Segoe UI", 9),
        ).pack(side="left", fill="x", expand=True)
        self.text_settings_button = tk.Button(
            settings_bar,
            text="Text Settings…",
            command=self._open_text_settings,
            background="#303A47",
            foreground="#FFFFFF",
            activebackground="#3B4858",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=7,
            font=("Segoe UI Semibold", 9),
        )
        self.text_settings_button.pack(side="right", padx=(10, 0))

        preview_frame = tk.Frame(body, background=PANEL)
        preview_frame.pack(fill="both", expand=True)
        self.preview = tk.Canvas(
            preview_frame,
            background="#10151C",
            highlightthickness=1,
            highlightbackground="#344252",
            height=190,
        )
        self.preview.pack(fill="both", expand=True)
        self.preview_status_var = tk.StringVar(value="Type text to preview it.")
        tk.Label(
            body,
            textvariable=self.preview_status_var,
            background=BG,
            foreground=MUTED,
            anchor="w",
            font=("Segoe UI", 9),
        ).pack(fill="x", pady=(5, 0))

        buttons = tk.Frame(body, background=BG)
        buttons.pack(fill="x", pady=(10, 0))
        self.cancel_button = tk.Button(
            buttons,
            text="Cancel",
            command=self._cancel,
            background="#303A47",
            foreground="#FFFFFF",
            activebackground="#3B4858",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=20,
            pady=9,
            font=("Segoe UI Semibold", 10),
        )
        self.cancel_button.pack(side="left")
        self.prepare_button = tk.Button(
            buttons,
            text="COPY TO SELECTOR & PLACE",
            command=self._accept,
            background=YELLOW,
            foreground="#17130A",
            activebackground="#FFE36F",
            activeforeground="#17130A",
            relief="flat",
            padx=20,
            pady=9,
            font=("Segoe UI Semibold", 10),
        )
        self.prepare_button.pack(side="right")

        self.text_widget.bind("<<Modified>>", self._on_text_modified)
        self.preview.bind("<Configure>", lambda _event: self._schedule_preview())
        self.bind("<Escape>", lambda _event: self._cancel())
        self.bind("<Control-Return>", self._accept_event)
        self.bind("<Control-KP_Enter>", self._accept_event)
        self.grab_set()
        self.update_idletasks()
        self._center_over(master)
        self._update_settings_summary()
        self.text_widget.edit_modified(False)
        self._refresh_preview()
        self.text_widget.focus_set()

    def _center_over(self, master: tk.Misc) -> None:
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
        y = master.winfo_rooty() + (
            master.winfo_height() - self.winfo_height()
        ) // 2
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _text(self) -> str:
        return self.text_widget.get("1.0", "end-1c")

    def _render(self) -> RenderedText:
        settings = self.current_settings
        return render_text(
            self._text(),
            font_id=settings.text_font_id,
            letter_spacing=settings.text_letter_spacing,
            word_spacing=settings.text_word_spacing,
            line_spacing=settings.text_line_spacing,
        )

    @staticmethod
    def _describe_error(error: TextRenderError) -> str:
        message = str(error)
        if isinstance(error, UnsupportedCharacterError):
            message += (
                "\nUse Text Settings → Classic Block 5×7 for additional symbols."
            )
        return message

    def _update_settings_summary(self) -> None:
        settings = self.current_settings
        font = get_font(settings.text_font_id)
        self.settings_summary_var.set(
            f"{font.name}\n"
            f"Letter {settings.text_letter_spacing}  •  "
            f"Space {settings.text_word_spacing}  •  "
            f"Line {settings.text_line_spacing}"
        )

    def _on_text_modified(self, _event: tk.Event) -> None:
        if not self.text_widget.edit_modified():
            return
        self.text_widget.edit_modified(False)
        self._schedule_preview()

    def _schedule_preview(self) -> None:
        if self._preview_after_id is not None:
            try:
                self.after_cancel(self._preview_after_id)
            except tk.TclError:
                pass
        self._preview_after_id = self.after(80, self._refresh_preview)

    def _refresh_preview(self) -> None:
        self._preview_after_id = None
        self.preview.delete("all")
        text = self._text()
        if len(text) > self.PREVIEW_CHARACTER_LIMIT:
            self.preview_result = None
            self.preview_status_var.set(
                f"Live preview paused for this {len(text):,}-character draft."
            )
            self.preview.create_text(
                self.preview.winfo_width() / 2,
                self.preview.winfo_height() / 2,
                text=(
                    "LIVE PREVIEW PAUSED\n"
                    "Large drafts are rendered once when you prepare the paste."
                ),
                fill=MUTED,
                justify="center",
                font=("Segoe UI Semibold", 10),
            )
            return
        try:
            rendered = self._render()
        except TextRenderError as error:
            message = self._describe_error(error)
            self.preview_result = None
            self.preview_status_var.set(message)
            self.preview.create_text(
                max(10, self.preview.winfo_width() / 2),
                max(10, self.preview.winfo_height() / 2),
                text=message,
                fill="#FF8D93",
                width=max(200, self.preview.winfo_width() - 40),
                justify="center",
                font=("Segoe UI", 10),
            )
            return
        self.preview_result = rendered
        if rendered.empty:
            self.preview_status_var.set("Type visible text to prepare a paste.")
            self.preview.create_text(
                max(10, self.preview.winfo_width() / 2),
                max(10, self.preview.winfo_height() / 2),
                text="TEXT PREVIEW",
                fill="#586675",
                font=("Segoe UI Semibold", 13),
            )
            return

        self.preview_status_var.set(
            f"{rendered.width:,} × {rendered.height:,} blocks  •  "
            f"{rendered.pixel_count:,} placed blocks  •  "
            f"{rendered.metrics.font_name}"
        )
        available_width = max(1, self.preview.winfo_width() - 24)
        available_height = max(1, self.preview.winfo_height() - 24)
        scale = min(
            12.0,
            available_width / rendered.width,
            available_height / rendered.height,
        )
        if (
            rendered.pixel_count > self.PREVIEW_PIXEL_LIMIT
            or scale < 0.9
        ):
            self.preview.create_text(
                self.preview.winfo_width() / 2,
                self.preview.winfo_height() / 2,
                text=(
                    "Preview hidden for this large text.\n"
                    "The complete block text is still ready to prepare."
                ),
                fill=MUTED,
                justify="center",
                font=("Segoe UI", 10),
            )
            return
        left = (self.preview.winfo_width() - rendered.width * scale) / 2
        top = (self.preview.winfo_height() - rendered.height * scale) / 2
        for x, y in rendered.pixels:
            self.preview.create_rectangle(
                left + x * scale,
                top + y * scale,
                left + (x + 1) * scale,
                top + (y + 1) * scale,
                fill=CYAN,
                outline="#A7EEFF" if scale >= 4 else CYAN,
                width=1,
            )

    def _open_text_settings(self) -> None:
        try:
            if self.grab_current() is self:
                self.grab_release()
        except tk.TclError:
            pass
        try:
            self.current_settings = self._open_text_settings_callback(
                self
            ).validated()
        finally:
            if self.winfo_exists():
                self.grab_set()
                self.lift()
                self._update_settings_summary()
                self._refresh_preview()
                self.text_widget.focus_set()

    def _accept_event(self, _event: tk.Event) -> str:
        self._accept()
        return "break"

    def _accept(self) -> None:
        original_text = str(self.prepare_button["text"])
        self.prepare_button.configure(
            state="disabled",
            text="PREPARING TEXT…",
        )
        self.update_idletasks()
        try:
            rendered = self._render()
        except TextRenderError as error:
            self.prepare_button.configure(
                state="normal",
                text=original_text,
            )
            messagebox.showerror(
                "Text cannot be prepared",
                self._describe_error(error),
                parent=self,
            )
            return
        except MemoryError:
            self.prepare_button.configure(
                state="normal",
                text=original_text,
            )
            messagebox.showerror(
                "Text is too large for available memory",
                "Try fewer characters or a more compact font.",
                parent=self,
            )
            return
        if rendered.empty:
            self.prepare_button.configure(
                state="normal",
                text=original_text,
            )
            messagebox.showwarning(
                "Type some visible text",
                "The text needs at least one visible character before it can be pasted.",
                parent=self,
            )
            return
        self.result = rendered
        self._destroy_safely()

    def _cancel(self) -> None:
        self._destroy_safely()

    def _destroy_safely(self) -> None:
        if self._preview_after_id is not None:
            try:
                self.after_cancel(self._preview_after_id)
            except tk.TclError:
                pass
            self._preview_after_id = None
        self.destroy()

    @classmethod
    def ask(
        cls,
        master: tk.Misc,
        settings: AppSettings,
        open_text_settings: Callable[[tk.Misc], AppSettings],
    ) -> RenderedText | None:
        dialog = cls(master, settings, open_text_settings)
        master.wait_window(dialog)
        return dialog.result


__all__ = ["SettingsDialog", "TextEntryDialog"]
