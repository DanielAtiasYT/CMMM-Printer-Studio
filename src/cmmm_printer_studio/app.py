from __future__ import annotations

import ctypes
import math
import queue
import sys
import threading
import time
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .canvas_view import InfiniteCanvas, SelectionClipboard
from .dialogs import (
    AboutDialog,
    NerdInfoDialog,
    OversizeDialog,
)
from .model import PixelCommand, SparseBitmap, UndoHistory
from .printer import (
    GeneratedLevel,
    GenerationCancelled,
    PRINTER_DESIGN_LESS_LAGGY_LARGER,
    PRINTER_DESIGN_SMALLER_LAGGIER,
    PrinterPlan,
    create_plan,
    generate_level,
)
from .printer_preview import PreviewCancelled, PrinterPreviewSimulator
from .preview_view import PrinterPreviewView
from .project_io import (
    LEGACY_PROJECT_EXTENSION,
    PROJECT_EXTENSION,
    ProjectData,
    load_project,
    save_project,
)
from .schematic_dialogs import SchematicsDialog
from .schematics import (
    DuplicateSchematicNameError,
    Schematic,
    SchematicValidationError,
    load_schematics,
    update_schematic_library,
)
from .settings import (
    PRINTER_DESIGN_OPTIONS,
    SELECTION_CLEAR,
    AppSettings,
    load_settings,
    save_settings,
)
from .text_dialogs import SettingsDialog, TextEntryDialog


APP_NAME = f"CMMM Printer Studio {__version__}"
OPEN_PROJECT_FILE_TYPES = [
    ("CMMM Printer Studio project", f"*{PROJECT_EXTENSION}"),
    ("Older Printer Studio project", f"*{LEGACY_PROJECT_EXTENSION}"),
    ("All files", "*.*"),
]
SAVE_PROJECT_FILE_TYPES = [
    ("CMMM Printer Studio project", f"*{PROJECT_EXTENSION}"),
    ("All files", "*.*"),
]
PRINTER_DESIGN_LABELS = dict(PRINTER_DESIGN_OPTIONS)


class PrinterStudioApp:
    BG = "#0D1117"
    PANEL = "#171D25"
    PANEL_ALT = "#202833"
    TEXT = "#EDF3F8"
    MUTED = "#9BA9B7"
    CYAN = "#54D8FF"
    YELLOW = "#FFD84A"
    DANGER = "#FF6B72"
    PAN_FRAME_MS = 16
    PAN_SPEED_SCALE = 10.0
    PAN_MAX_FRAME_SECONDS = 0.05
    PAN_DIRECTIONS = {
        "w": (0, -1),
        "a": (-1, 0),
        "s": (0, 1),
        "d": (1, 0),
    }

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("1460x900")
        self.root.minsize(1080, 680)
        self.root.configure(background=self.BG)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self.bitmap = SparseBitmap()
        self.history = UndoHistory(limit=120)
        self.current_file: Path | None = None
        self.dirty = False
        self.current_plan: PrinterPlan | None = None
        self.generated: GeneratedLevel | None = None
        self.oversize_override_fingerprint: str | None = None
        self._plan_after_id: str | None = None
        self._suspend_reset_trace = False
        self._last_valid_reset = 2
        self._generation_queue: queue.Queue[tuple[str, object]] | None = None
        self._generation_cancel: threading.Event | None = None
        self._generation_thread: threading.Thread | None = None
        self.settings: AppSettings = load_settings()
        self._nerd_dialog: NerdInfoDialog | None = None
        self._last_placement_mode: str | None = None
        self.active_view = "editor"
        self.preview_view = None
        self._preview_session_id = 0
        self._preview_queue: queue.Queue[tuple[str, object]] | None = None
        self._preview_cancel: threading.Event | None = None
        self._preview_thread: threading.Thread | None = None
        self._preview_after_id: str | None = None
        self._preview_restore_focus: tk.Misc | None = None
        self._preview_start_heatmap = False
        self._pan_keys: set[str] = set()
        self._pan_ctrl_down = False
        self._pan_after_id: str | None = None
        self._pan_last_time: float | None = None

        self.reset_var = tk.StringVar(value="2")
        self.tool_var = tk.StringVar(value="draw")
        self.cursor_var = tk.StringVar(value="Cell 0, 0")
        self.view_var = tk.StringVar(value="Zoom 100%")
        self.state_var = tk.StringVar(value="Ready — draw something to begin")
        self.dirty_var = tk.StringVar(value="Saved")
        self.code_message_var = tk.StringVar(
            value="Generate, then copy the code into CMMM."
        )
        self.code_characters_var = tk.StringVar(value="Code characters: —")
        self.stat_printer_size = tk.StringVar(value="—")
        self.selection_status_var = tk.StringVar(value="No selection")

        self._configure_styles()
        self._build_menu()
        self._build_layout()
        self._bind_shortcuts()
        self.reset_var.trace_add("write", self._on_reset_changed)
        self._update_title()
        self._update_action_states()
        self._schedule_plan_refresh()

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Studio.Treeview",
            background=self.PANEL_ALT,
            fieldbackground=self.PANEL_ALT,
            foreground=self.TEXT,
            rowheight=25,
            borderwidth=0,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Studio.Treeview.Heading",
            background="#2B3542",
            foreground="#DCE5EE",
            relief="flat",
            font=("Segoe UI Semibold", 9),
        )
        style.map(
            "Studio.Treeview",
            background=[("selected", "#31566A")],
            foreground=[("selected", "#FFFFFF")],
        )
        style.configure(
            "Studio.Horizontal.TProgressbar",
            troughcolor="#242D38",
            background=self.CYAN,
            lightcolor=self.CYAN,
            darkcolor=self.CYAN,
            bordercolor="#242D38",
        )

    def _build_menu(self) -> None:
        menu = tk.Menu(self.root, tearoff=False)
        file_menu = tk.Menu(menu, tearoff=False)
        file_menu.add_command(label="New", accelerator="Ctrl+N", command=self.new)
        file_menu.add_command(label="Open…", accelerator="Ctrl+O", command=self.open)
        file_menu.add_command(
            label=f"Save editable project ({PROJECT_EXTENSION})",
            command=self.save,
        )
        file_menu.add_command(
            label=f"Save editable project as…",
            accelerator="Ctrl+Shift+S",
            command=self.save_as,
        )
        file_menu.add_separator()
        file_menu.add_command(
            label="Save generated CMMM code (.txt)…",
            command=self.save_code,
        )
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.close)
        menu.add_cascade(label="File", menu=file_menu)

        edit_menu = tk.Menu(menu, tearoff=False)
        edit_menu.add_command(label="Undo", accelerator="Ctrl+Z", command=self.undo)
        edit_menu.add_command(label="Redo", accelerator="Ctrl+Y", command=self.redo)
        edit_menu.add_separator()
        edit_menu.add_command(
            label="Add text…",
            accelerator="Ctrl+T",
            command=self.show_text,
        )
        edit_menu.add_separator()
        edit_menu.add_command(label="Clear drawing…", command=self.clear_drawing)
        menu.add_cascade(label="Edit", menu=edit_menu)

        view_menu = tk.Menu(menu, tearoff=False)
        view_menu.add_command(label="Fit drawing", accelerator="F", command=self.fit)
        view_menu.add_command(label="Zoom in", accelerator="Ctrl++", command=self.zoom_in)
        view_menu.add_command(label="Zoom out", accelerator="Ctrl+-", command=self.zoom_out)
        menu.add_cascade(label="View", menu=view_menu)

        settings_menu = tk.Menu(menu, tearoff=False)
        settings_menu.add_command(label="Settings…", command=self.show_settings)
        menu.add_cascade(label="Settings", menu=settings_menu)

        help_menu = tk.Menu(menu, tearoff=False)
        help_menu.add_command(label="Controls", command=self.show_controls)
        help_menu.add_command(label="About", command=lambda: AboutDialog(self.root))
        menu.add_cascade(label="Help", menu=help_menu)
        self.main_menu = menu
        self.root.configure(menu=menu)

    def _button(
        self,
        parent: tk.Misc,
        text: str,
        command,
        *,
        accent: str | None = None,
        width: int | None = None,
        padx: int = 13,
        pady: int = 8,
    ) -> tk.Button:
        background = accent or "#2B3541"
        foreground = "#17130A" if accent == self.YELLOW else "#FFFFFF"
        active = (
            "#FFE36F"
            if accent == self.YELLOW
            else "#72E3FF"
            if accent == self.CYAN
            else "#394656"
        )
        button = tk.Button(
            parent,
            text=text,
            command=command,
            background=background,
            foreground=foreground,
            activebackground=active,
            activeforeground="#17130A" if accent else "#FFFFFF",
            disabledforeground="#687582",
            relief="flat",
            borderwidth=0,
            padx=padx,
            pady=pady,
            width=width,
            cursor="hand2",
            font=("Segoe UI Semibold", 9),
            takefocus=True,
        )
        return button

    def _build_layout(self) -> None:
        self.editor_view = tk.Frame(self.root, background=self.BG)
        self.editor_view.pack(fill="both", expand=True)

        header = tk.Frame(self.editor_view, background="#121820", height=68)
        header.pack(fill="x")
        header.pack_propagate(False)

        brand = tk.Frame(header, background="#121820")
        brand.pack(side="left", padx=(14, 12), pady=10)
        tk.Label(
            brand,
            text="CMMM",
            background="#121820",
            foreground=self.CYAN,
            font=("Segoe UI Black", 17),
        ).pack(side="left")
        tk.Label(
            brand,
            text="  PRINTER STUDIO",
            background="#121820",
            foreground=self.TEXT,
            font=("Segoe UI Semibold", 15),
        ).pack(side="left")
        files = tk.Frame(header, background="#121820")
        files.pack(side="left", pady=12)
        self._button(files, "New", self.new).pack(side="left", padx=3)
        self._button(files, "Open", self.open).pack(side="left", padx=3)
        self._button(files, "Save Project", self.save).pack(side="left", padx=3)
        self.undo_button = self._button(files, "Undo", self.undo)
        self.undo_button.pack(side="left", padx=(14, 3))
        self.redo_button = self._button(files, "Redo", self.redo)
        self.redo_button.pack(side="left", padx=3)

        tools = tk.Frame(header, background="#121820")
        tools.pack(side="right", padx=8, pady=12)
        self.tool_buttons: dict[str, tk.Button] = {}
        for value, label in (
            ("draw", "Pen  [1]"),
            ("select", "Selector  [2]"),
        ):
            button = self._button(
                tools, label, lambda selected=value: self.select_tool(selected)
            )
            button.pack(side="left", padx=3)
            self.tool_buttons[value] = button
        self._button(tools, "Fit  [F]", self.fit).pack(side="left", padx=(12, 3))
        self._button(tools, "−", self.zoom_out, width=2).pack(side="left", padx=3)
        self._button(tools, "+", self.zoom_in, width=2).pack(side="left", padx=3)
        self._update_tool_buttons()

        body = tk.PanedWindow(
            self.editor_view,
            orient="horizontal",
            background=self.BG,
            sashwidth=5,
            sashrelief="flat",
            borderwidth=0,
        )
        body.pack(fill="both", expand=True, padx=10, pady=(10, 6))

        canvas_frame = tk.Frame(body, background=self.BG)
        body.add(canvas_frame, stretch="always", minsize=650)
        self.canvas = InfiniteCanvas(
            canvas_frame,
            self.bitmap,
            reset_blocks=self._parsed_reset,
            on_command=self._on_canvas_command,
            on_cursor=self._on_canvas_cursor,
            on_view_changed=self._on_view_changed,
            on_selection_changed=self._on_selection_changed,
        )
        # A direct canvas route makes Q/E dependable while a Move, Paste, or
        # text placement is held. The global bindings below remain available
        # when another non-typing control has focus.
        self.canvas.bind("<KeyPress>", self._canvas_keypress, add="+")
        self.canvas.pack(fill="both", expand=True)

        self.selection_toolbar = tk.Frame(
            canvas_frame,
            background="#252D38",
            highlightbackground="#FF8CE8",
            highlightthickness=1,
            padx=8,
            pady=7,
        )
        tk.Label(
            self.selection_toolbar,
            textvariable=self.selection_status_var,
            background="#252D38",
            foreground="#FFFFFF",
            font=("Segoe UI Semibold", 9),
        ).pack(side="left", padx=(2, 8))
        self.selection_copy_button = self._button(
            self.selection_toolbar, "Copy", self.copy_selection, pady=5, padx=9
        )
        self.selection_copy_button.pack(side="left", padx=2)
        self.selection_paste_button = self._button(
            self.selection_toolbar, "Paste", self.paste_selection, pady=5, padx=9
        )
        self.selection_paste_button.pack(side="left", padx=2)
        self.selection_move_button = self._button(
            self.selection_toolbar, "Move", self.move_selection, pady=5, padx=9
        )
        self.selection_move_button.pack(side="left", padx=2)
        self.selection_delete_button = self._button(
            self.selection_toolbar, "Delete", self.delete_selection, pady=5, padx=9
        )
        self.selection_delete_button.pack(side="left", padx=2)
        self._button(
            self.selection_toolbar,
            "×",
            self.clear_selection,
            pady=5,
            padx=9,
        ).pack(side="left", padx=(5, 1))
        self.selection_toolbar.place_forget()

        side = tk.Frame(body, background=self.PANEL, width=390)
        side.pack_propagate(False)
        body.add(side, stretch="never", minsize=350, width=390)
        self._build_side_panel(side)

        status = tk.Frame(self.editor_view, background="#121820", height=34)
        status.pack(fill="x", side="bottom")
        status.pack_propagate(False)
        tk.Label(
            status,
            textvariable=self.state_var,
            anchor="w",
            background="#121820",
            foreground="#C7D1DB",
            font=("Segoe UI", 9),
        ).pack(side="left", fill="x", expand=True, padx=14)
        tk.Label(
            status,
            textvariable=self.cursor_var,
            background="#121820",
            foreground=self.MUTED,
            font=("Consolas", 9),
        ).pack(side="right", padx=12)
        tk.Label(
            status,
            textvariable=self.view_var,
            background="#121820",
            foreground=self.MUTED,
            font=("Segoe UI", 9),
        ).pack(side="right", padx=12)
        tk.Label(
            status,
            textvariable=self.dirty_var,
            background="#121820",
            foreground=self.YELLOW,
            font=("Segoe UI Semibold", 9),
        ).pack(side="right", padx=12)

    def _section_title(self, parent: tk.Misc, text: str) -> None:
        tk.Label(
            parent,
            text=text.upper(),
            anchor="w",
            background=self.PANEL,
            foreground=self.CYAN,
            font=("Segoe UI Semibold", 10),
        ).pack(fill="x", pady=(8, 5))

    def _build_side_panel(self, side: tk.Frame) -> None:
        actions = tk.Frame(side, background=self.PANEL, padx=16, pady=10)
        actions.pack(side="bottom", fill="x")
        self._section_title(actions, "Create and save")

        self.generate_button = self._button(
            actions,
            "GENERATE PRINTER CODE",
            self.generate,
            accent=self.YELLOW,
            pady=11,
        )
        self.generate_button.pack(fill="x", pady=(0, 6))
        self.progress = ttk.Progressbar(
            actions,
            orient="horizontal",
            mode="determinate",
            maximum=100,
            style="Studio.Horizontal.TProgressbar",
        )
        self.progress.pack(fill="x", pady=(0, 7))
        self.code_banner = tk.Label(
            actions,
            textvariable=self.code_message_var,
            justify="left",
            wraplength=340,
            anchor="w",
            background="#121820",
            foreground="#C9D3DD",
            font=("Consolas", 9),
            padx=10,
            pady=9,
        )
        self.code_banner.pack(fill="x")
        tk.Label(
            actions,
            textvariable=self.code_characters_var,
            anchor="w",
            background=self.PANEL,
            foreground=self.CYAN,
            font=("Segoe UI Semibold", 9),
        ).pack(fill="x", pady=(5, 5))

        self.cancel_button = self._button(
            actions,
            "Cancel generation",
            self.cancel_generation,
            pady=6,
        )
        self.output_buttons = tk.Frame(actions, background=self.PANEL)
        self.output_buttons.pack(fill="x")
        self.copy_button = self._button(
            self.output_buttons,
            "COPY CMMM CODE",
            self.copy_code,
            accent=self.CYAN,
            pady=10,
        )
        self.copy_button.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.save_code_button = self._button(
            self.output_buttons,
            "Save Code .txt",
            self.save_code,
            pady=10,
        )
        self.save_code_button.pack(side="right", padx=(4, 0))

        self._button(
            actions,
            f"SAVE EDITABLE PROJECT ({PROJECT_EXTENSION.upper()})",
            self.save,
            pady=9,
        ).pack(fill="x", pady=(7, 0))
        extra_buttons = tk.Frame(actions, background=self.PANEL)
        extra_buttons.pack(fill="x", pady=(6, 0))
        self._button(
            extra_buttons,
            "Settings",
            self.show_settings,
            pady=7,
        ).pack(side="left", fill="x", expand=True, padx=(0, 3))
        self._button(
            extra_buttons,
            "Information for nerds.",
            self.show_nerd_info,
            pady=7,
        ).pack(side="right", fill="x", expand=True, padx=(3, 0))

        content = tk.Frame(side, background=self.PANEL, padx=16, pady=8)
        content.pack(side="top", fill="both", expand=True)
        printer_header = tk.Frame(content, background=self.PANEL)
        printer_header.pack(fill="x", pady=(8, 5))
        tk.Label(
            printer_header,
            text="PRINTER",
            anchor="w",
            background=self.PANEL,
            foreground=self.CYAN,
            font=("Segoe UI Semibold", 10),
        ).pack(side="left")
        self.schematics_button = self._button(
            printer_header,
            "SCHEMATICS",
            self.show_schematics,
            padx=10,
            pady=4,
        )
        self.schematics_button.pack(side="right")
        setting_row = tk.Frame(content, background=self.PANEL)
        setting_row.pack(fill="x")
        tk.Label(
            setting_row,
            text="Blank reset blocks",
            background=self.PANEL,
            foreground=self.TEXT,
            font=("Segoe UI", 10),
        ).pack(side="left")
        reset_entry = tk.Entry(
            setting_row,
            textvariable=self.reset_var,
            width=10,
            justify="right",
            background="#0E141B",
            foreground="#79E39B",
            insertbackground="#FFFFFF",
            selectbackground="#34566B",
            relief="flat",
            font=("Consolas", 11),
        )
        reset_entry.pack(side="right", ipady=6)

        tk.Label(
            content,
            text="Yellow outline: drawing   •   Green outline: reset blocks",
            justify="left",
            wraplength=340,
            background=self.PANEL,
            foreground=self.MUTED,
            font=("Segoe UI", 9),
        ).pack(fill="x", pady=(7, 10))

        size_card = tk.Frame(content, background=self.PANEL_ALT, padx=12, pady=4)
        size_card.pack(fill="x")
        size_info = tk.Frame(size_card, background=self.PANEL_ALT)
        size_info.pack(side="left", fill="x", expand=True)
        tk.Label(
            size_info,
            text="PRINTER SIZE",
            background=self.PANEL_ALT,
            foreground=self.MUTED,
            font=("Segoe UI Semibold", 9),
        ).pack(anchor="w")
        tk.Label(
            size_info,
            textvariable=self.stat_printer_size,
            background=self.PANEL_ALT,
            foreground=self.TEXT,
            font=("Segoe UI Semibold", 16),
        ).pack(anchor="w", pady=(2, 0))

        design_control = tk.Frame(size_card, background=self.PANEL_ALT)
        design_control.pack(side="right", padx=(8, 0))
        tk.Label(
            design_control,
            text="PRINTER DESIGN",
            background=self.PANEL_ALT,
            foreground=self.MUTED,
            font=("Segoe UI Semibold", 8),
        ).pack(anchor="w", pady=(0, 3))
        self.printer_design_button = self._button(
            design_control,
            "Smaller, Laggier",
            self.toggle_printer_design,
            padx=7,
            pady=5,
        )
        self.printer_design_button.pack(fill="x")
        self._sync_printer_design_button()

        self.preview_tools = tk.Frame(content, background=self.PANEL)
        self.preview_tools.pack(fill="x", pady=(10, 0))
        self.preview_button = self._button(
            self.preview_tools,
            "PREVIEW PRINTER",
            self.show_printer_preview,
            accent=self.CYAN,
            pady=9,
        )
        self.preview_button.pack(
            side="left",
            fill="x",
            expand=True,
            padx=(0, 3),
        )

        self.heatmap_button = self._button(
            self.preview_tools,
            "LAG HEAT MAP  (10s)",
            self.show_lag_heatmap,
            accent=self.YELLOW,
            pady=9,
        )
        self.heatmap_button.pack(
            side="right",
            fill="x",
            expand=True,
            padx=(3, 0),
        )

    def _bind_shortcuts(self) -> None:
        self.root.bind_all(
            "<Control-n>", lambda event: self._command_shortcut(event, self.new)
        )
        self.root.bind_all(
            "<Control-o>", lambda event: self._command_shortcut(event, self.open)
        )
        self.root.bind_all("<Control-s>", self._save_or_fast_pan)
        self.root.bind_all("<Control-S>", self._save_or_fast_pan)
        self.root.bind_all(
            "<Control-Shift-S>",
            lambda event: self._command_shortcut(event, self.save_as),
        )
        self.root.bind_all(
            "<Control-z>", lambda event: self._command_shortcut(event, self.undo)
        )
        self.root.bind_all(
            "<Control-y>", lambda event: self._command_shortcut(event, self.redo)
        )
        self.root.bind_all("<Control-t>", self._text_shortcut)
        self.root.bind_all("<Control-T>", self._text_shortcut)
        self.root.bind_all(
            "<Control-Return>",
            lambda event: self._command_shortcut(event, self.generate),
        )
        self.root.bind_all(
            "<Control-plus>",
            lambda event: self._command_shortcut(event, self.zoom_in),
        )
        self.root.bind_all(
            "<Control-equal>",
            lambda event: self._command_shortcut(event, self.zoom_in),
        )
        self.root.bind_all(
            "<Control-minus>",
            lambda event: self._command_shortcut(event, self.zoom_out),
        )
        self.root.bind_all(
            "<KeyPress-1>", lambda event: self._tool_shortcut(event, "draw")
        )
        self.root.bind_all(
            "<KeyPress-2>", lambda event: self._tool_shortcut(event, "select")
        )
        self.root.bind_all("<KeyPress-f>", lambda event: self._fit_shortcut(event))
        for key, direction in (("q", "left"), ("e", "right")):
            self.root.bind_all(
                f"<KeyPress-{key}>",
                lambda event, side=direction: self._selection_transform_shortcut(
                    event,
                    side,
                ),
            )
            self.root.bind_all(
                f"<KeyPress-{key.upper()}>",
                lambda event, side=direction: self._selection_transform_shortcut(
                    event,
                    side,
                ),
            )
        # Windows can remember a different keyboard layout per app window.
        # The generic route below also recognizes the physical Q/E virtual-key
        # codes, so transforms do not depend on the layout's produced symbol.
        self.root.bind_all("<KeyPress>", self._global_keypress, add="+")
        self.root.bind_all("<KeyRelease>", self._global_keyrelease, add="+")
        for key in self.PAN_DIRECTIONS:
            self.root.bind_all(
                f"<KeyPress-{key}>",
                lambda event, name=key: self._pan_key_press(event, name),
            )
            self.root.bind_all(
                f"<KeyPress-{key.upper()}>",
                lambda event, name=key: self._pan_key_press(event, name),
            )
            self.root.bind_all(
                f"<KeyRelease-{key}>",
                lambda event, name=key: self._pan_key_release(event, name),
            )
            self.root.bind_all(
                f"<KeyRelease-{key.upper()}>",
                lambda event, name=key: self._pan_key_release(event, name),
            )
        for key in ("Control_L", "Control_R"):
            self.root.bind_all(
                f"<KeyPress-{key}>",
                self._pan_control_press,
                add="+",
            )
            self.root.bind_all(
                f"<KeyRelease-{key}>",
                self._pan_control_release,
                add="+",
            )
        self.root.bind_all("<FocusOut>", self._pan_focus_out, add="+")
        self.root.bind_all(
            "<KeyPress-Escape>",
            self._preview_escape_shortcut,
            add="+",
        )

    @staticmethod
    def _typing_widget(widget: tk.Misc | None) -> bool:
        return isinstance(
            widget,
            (
                tk.Entry,
                tk.Text,
                tk.Spinbox,
                ttk.Entry,
                ttk.Combobox,
                ttk.Spinbox,
            ),
        )

    def _command_shortcut(self, _event: tk.Event, command) -> str | None:
        if self._shortcuts_blocked():
            return None
        command()
        return "break"

    def _tool_shortcut(self, _event: tk.Event, tool: str) -> str | None:
        if not self._shortcuts_blocked():
            self.select_tool(tool)
            return "break"
        return None

    def _text_shortcut(self, _event: tk.Event) -> str | None:
        if self.active_view != "editor":
            return None
        grab = self.root.grab_current()
        if grab is not None and grab is not self.root:
            return None
        self.show_text()
        return "break"

    def _fit_shortcut(self, _event: tk.Event) -> None:
        if not self._shortcuts_blocked():
            self.fit()

    def _selection_transform_shortcut(
        self,
        event: tk.Event,
        direction: str,
    ) -> str | None:
        if direction not in {"left", "right"}:
            raise ValueError(f"Unknown transform direction: {direction}")
        if (
            self._shortcuts_blocked()
            or (
                self.canvas.tool != "select"
                and self.canvas.placement_mode is None
            )
            or self._transform_modifier_is_blocked(event.state)
        ):
            return None
        held_piece = self.canvas.placement_mode is not None
        shifted = bool(event.state & 0x0001)
        operation = (
            f"flip_{direction}" if shifted else f"rotate_{direction}"
        )
        if not self.canvas.transform_selection(operation):
            self.state_var.set(
                "Nothing to transform — select blocks or hold Move/Paste"
            )
            return "break"
        if shifted:
            action = f"flipped to the {direction}"
        else:
            action = f"rotated 90° {direction}"
        if held_piece:
            description = f"Held piece {action} — stored clipboard unchanged"
        else:
            description = f"Selection {action}"
        self.state_var.set(description)
        self._refresh_selection_toolbar()
        return "break"

    @staticmethod
    def _transform_modifier_is_blocked(state: int) -> bool:
        # Control is stable at 0x0004. On Windows/Tk, however, 0x0008 is
        # Num Lock rather than Alt; real Alt is reported in the 0x20000 bit
        # (often together with 0x0008). Treating 0x0008 as Alt made every
        # transform silently fail whenever Num Lock was on.
        if state & 0x0004:
            return True
        if sys.platform == "win32":
            return bool(state & 0x20000)
        return bool(state & 0x0008)

    @staticmethod
    def _transform_direction_from_event(event: tk.Event) -> str | None:
        for value in (
            getattr(event, "keysym", ""),
            getattr(event, "char", ""),
        ):
            key = str(value).casefold()
            if key == "q":
                return "left"
            if key == "e":
                return "right"

        # Tk exposes the Windows virtual-key value as keycode. These values
        # identify the physical Q/E keys even under a non-Latin layout.
        try:
            keycode = int(getattr(event, "keycode", -1))
        except (TypeError, ValueError):
            return None
        return {0x51: "left", 0x45: "right"}.get(keycode)

    def _canvas_keypress(self, event: tk.Event) -> str | None:
        direction = self._transform_direction_from_event(event)
        if direction is None:
            return None
        return self._selection_transform_shortcut(event, direction)

    def _global_keypress(self, event: tk.Event) -> str | None:
        if self.active_view == "preview" and self.preview_view is not None:
            handled = self.preview_view._preview_key_press(event)
            if handled is not None:
                return handled
        direction = self._transform_direction_from_event(event)
        if direction is None:
            return None
        return self._selection_transform_shortcut(event, direction)

    def _global_keyrelease(self, event: tk.Event) -> str | None:
        if self.active_view != "preview" or self.preview_view is None:
            return None
        return self.preview_view._preview_key_release(event)

    def _shortcuts_blocked(self) -> bool:
        if self.active_view != "editor":
            return True
        grab = self.root.grab_current()
        modal_active = grab is not None and grab is not self.root
        return modal_active or self._typing_widget(self.root.focus_get())

    def _pan_shortcuts_blocked(self) -> bool:
        """Return whether held-key camera movement should be ignored.

        Editing shortcuts intentionally remain editor-only, but the same
        smooth WASD controller is shared by the editor and Printer Preview.
        Keeping this check separate prevents Preview from accidentally
        enabling drawing, selection, or history shortcuts.
        """

        if self.active_view not in {"editor", "preview"}:
            return True
        grab = self.root.grab_current()
        modal_active = grab is not None and grab is not self.root
        return modal_active or self._typing_widget(self.root.focus_get())

    def _pan_shortcut(
        self,
        event: tk.Event,
        dx: int,
        dy: int,
    ) -> str | None:
        """Compatibility route for callers that provide a direction vector."""
        try:
            key = next(
                name
                for name, direction in self.PAN_DIRECTIONS.items()
                if direction == (dx, dy)
            )
        except StopIteration as error:
            raise ValueError(f"Unknown pan direction: {(dx, dy)}") from error
        return self._pan_key_press(event, key)

    def _pan_key_press(
        self,
        event: tk.Event,
        key: str,
    ) -> str | None:
        if self._pan_shortcuts_blocked():
            return None
        key = key.casefold()
        if key not in self.PAN_DIRECTIONS:
            raise ValueError(f"Unknown pan key: {key}")
        self._pan_keys.add(key)
        if int(getattr(event, "state", 0)) & 0x0004:
            self._pan_ctrl_down = True
        self._ensure_pan_loop()
        return "break"

    def _pan_key_release(
        self,
        _event: tk.Event,
        key: str,
    ) -> str | None:
        key = key.casefold()
        was_held = key in self._pan_keys
        self._pan_keys.discard(key)
        if not self._pan_keys:
            self._stop_pan_loop()
            if self.active_view == "preview" and self.preview_view is not None:
                self.preview_view.finish_pan()
        return "break" if was_held else None

    def _pan_control_press(self, _event: tk.Event) -> None:
        if self._pan_shortcuts_blocked():
            return
        self._pan_ctrl_down = True

    def _pan_control_release(self, _event: tk.Event) -> None:
        self._pan_ctrl_down = False

    def _pan_focus_out(self, _event: tk.Event) -> None:
        self._stop_pan_loop(clear_keys=True)
        if self.active_view == "preview" and self.preview_view is not None:
            self.preview_view._clear_speed_keys()
            self.preview_view.finish_pan()

    def _ensure_pan_loop(self) -> None:
        if self._pan_after_id is not None or not self._pan_keys:
            return
        self._pan_last_time = time.perf_counter()
        self._pan_after_id = self.root.after(
            self.PAN_FRAME_MS,
            self._pan_tick,
        )

    def _stop_pan_loop(self, *, clear_keys: bool = False) -> None:
        if self._pan_after_id is not None:
            try:
                self.root.after_cancel(self._pan_after_id)
            except tk.TclError:
                pass
        self._pan_after_id = None
        self._pan_last_time = None
        if clear_keys:
            self._pan_keys.clear()
            self._pan_ctrl_down = False

    def _pan_tick(self) -> None:
        self._pan_after_id = None
        if not self._pan_keys or self._pan_shortcuts_blocked():
            self._stop_pan_loop(clear_keys=True)
            return

        now = time.perf_counter()
        previous = self._pan_last_time
        self._pan_last_time = now
        if previous is not None:
            elapsed = min(
                max(0.0, now - previous),
                self.PAN_MAX_FRAME_SECONDS,
            )
            self._advance_pan(elapsed)

        if self._pan_keys:
            self._pan_after_id = self.root.after(
                self.PAN_FRAME_MS,
                self._pan_tick,
            )

    def _advance_pan(self, elapsed_seconds: float) -> None:
        """Advance held-key movement by a deterministic amount of time."""
        if elapsed_seconds <= 0 or not self._pan_keys:
            return
        dx = int("d" in self._pan_keys) - int("a" in self._pan_keys)
        dy = int("s" in self._pan_keys) - int("w" in self._pan_keys)
        if dx == 0 and dy == 0:
            return
        magnitude = math.hypot(dx, dy)
        speed = self.settings.pan_pixels * self.PAN_SPEED_SCALE
        if self._pan_ctrl_down:
            speed *= self.settings.fast_pan_multiplier
        distance = speed * elapsed_seconds
        normalized_x = dx / magnitude
        normalized_y = dy / magnitude
        if self.active_view == "preview" and self.preview_view is not None:
            self.preview_view.pan_view(
                normalized_x,
                normalized_y,
                pixels=distance,
            )
        else:
            self.canvas.pan_view(
                normalized_x,
                normalized_y,
                pixels=distance,
            )

    def _save_or_fast_pan(self, event: tk.Event) -> str | None:
        return self._pan_key_press(event, "s")

    def _sync_printer_design_button(self) -> None:
        design = self.settings.printer_design
        alternate = design == PRINTER_DESIGN_LESS_LAGGY_LARGER
        self.printer_design_button.configure(
            text=PRINTER_DESIGN_LABELS[design],
            background=self.CYAN if alternate else "#2B3541",
            foreground="#10212A" if alternate else "#FFFFFF",
            activebackground="#72E3FF" if alternate else "#394656",
            activeforeground="#10212A" if alternate else "#FFFFFF",
        )

    def toggle_printer_design(self) -> None:
        if self._generation_thread is not None:
            return
        current = self.settings.printer_design
        chosen = (
            PRINTER_DESIGN_LESS_LAGGY_LARGER
            if current == PRINTER_DESIGN_SMALLER_LAGGIER
            else PRINTER_DESIGN_SMALLER_LAGGIER
        )
        try:
            self.settings = save_settings(
                replace(self.settings, printer_design=chosen)
            )
        except OSError as error:
            messagebox.showerror(
                "Could not save printer design",
                str(error),
                parent=self.root,
            )
            return
        self._sync_printer_design_button()
        if self._plan_after_id is not None:
            self.root.after_cancel(self._plan_after_id)
            self._plan_after_id = None
        self._refresh_plan()
        self.state_var.set(
            f"Printer design: {PRINTER_DESIGN_LABELS[chosen]}"
        )

    def _parsed_reset(self) -> int:
        text = self.reset_var.get().strip().replace(",", "")
        if not text:
            raise ValueError("Enter a reset-block count.")
        value = int(text)
        if value < 0:
            raise ValueError("Reset blocks cannot be negative.")
        return value

    def _on_reset_changed(self, *_args) -> None:
        if self._suspend_reset_trace:
            return
        try:
            value = self._parsed_reset()
        except (TypeError, ValueError):
            self.current_plan = None
            self.state_var.set("Reset blocks must be a whole number of 0 or more.")
            self._clear_plan_display(invalid=True)
            self._invalidate_generated()
            self._update_action_states()
            self._sync_nerd_info()
            self.canvas.schedule_render()
            return
        if value != self._last_valid_reset:
            self._last_valid_reset = value
            self._mark_dirty()
        self.state_var.set(f"Reset blocks set to {value:,}")
        self._schedule_plan_refresh()
        self.canvas.schedule_render()

    def _schedule_plan_refresh(self) -> None:
        if self._plan_after_id is not None:
            self.root.after_cancel(self._plan_after_id)
        self._plan_after_id = self.root.after(120, self._refresh_plan)

    def _refresh_plan(self) -> None:
        self._plan_after_id = None
        snapshot = self.bitmap.snapshot()
        if snapshot is None:
            self.current_plan = None
            self._clear_plan_display()
            self._invalidate_generated()
            self._update_action_states()
            return
        try:
            reset = self._parsed_reset()
            plan = create_plan(
                snapshot,
                reset,
                printer_design=self.settings.printer_design,
                optimization_mode=self.settings.printer_optimization,
                merge_empty_structure_gaps=(
                    self.settings.merge_empty_structure_gaps
                ),
            )
        except (TypeError, ValueError) as error:
            self.current_plan = None
            self._clear_plan_display(invalid=True)
            self.state_var.set(str(error))
            self._invalidate_generated()
            self._update_action_states()
            return

        previous_fingerprint = (
            self.current_plan.fingerprint if self.current_plan is not None else None
        )
        self.current_plan = plan
        if previous_fingerprint != plan.fingerprint:
            self._invalidate_generated(keep_override=False)
        self._update_plan_display(plan)
        self._update_action_states()

    def _clear_plan_display(self, invalid: bool = False) -> None:
        self.stat_printer_size.set("Invalid reset" if invalid else "—")
        self._sync_nerd_info()

    def _update_plan_display(self, plan: PrinterPlan) -> None:
        self.stat_printer_size.set(
            f"{plan.world_width:,} × {plan.world_height:,} blocks"
        )
        self._sync_nerd_info()

    def _on_canvas_command(self, command: PixelCommand) -> None:
        self.history.push(command)
        self._mark_dirty()
        self._schedule_plan_refresh()
        self._update_action_states()
        if command.label in {"Move selection", "Paste selection"}:
            self.state_var.set(f"{command.label} complete")
        self._refresh_selection_toolbar()

    def _on_selection_changed(self) -> None:
        placement = self.canvas.placement_mode
        previous = self._last_placement_mode
        if (
            previous is not None
            and placement is None
            and self.state_var.get().startswith(f"{previous.title()} armed")
        ):
            self.state_var.set(f"{previous.title()} cancelled")
        self._last_placement_mode = placement
        self._refresh_selection_toolbar()

    def _on_canvas_cursor(self, x: int, y: int) -> None:
        self.cursor_var.set(f"Cell {x:,}, {y:,}")

    def _on_view_changed(self) -> None:
        self.view_var.set(f"Zoom {self.canvas.zoom / 24 * 100:.0f}%")

    def _mark_dirty(self) -> None:
        self.dirty = True
        self.dirty_var.set("Unsaved")
        self._update_title()

    def _mark_saved(self) -> None:
        self.dirty = False
        self.dirty_var.set("Saved")
        self._update_title()

    def _update_title(self) -> None:
        name = self.current_file.name if self.current_file else "Untitled"
        marker = " *" if self.dirty else ""
        self.root.title(f"{name}{marker} — {APP_NAME}")

    def _invalidate_generated(self, keep_override: bool = False) -> None:
        self.generated = None
        self.code_message_var.set("Generate, then copy the code into CMMM.")
        self.code_characters_var.set("Code characters: —")
        if not keep_override:
            self.oversize_override_fingerprint = None
        self.progress["value"] = 0
        self._update_action_states()
        self._sync_nerd_info()

    def _update_action_states(self) -> None:
        normal = "normal"
        disabled = "disabled"
        generating = (
            self._generation_thread is not None
            and self._generation_thread.is_alive()
        )
        self.undo_button.configure(state=normal if self.history.can_undo else disabled)
        self.redo_button.configure(state=normal if self.history.can_redo else disabled)
        self.generate_button.configure(
            state=normal if self.current_plan is not None and not generating else disabled
        )
        self.cancel_button.configure(state=normal if generating else disabled)
        self.preview_button.configure(
            state=(
                normal
                if self.current_plan is not None
                and not generating
                and self.active_view == "editor"
                else disabled
            )
        )
        self.heatmap_button.configure(
            state=(
                normal
                if self.current_plan is not None
                and not generating
                and self.active_view == "editor"
                else disabled
            )
        )
        self._sync_generation_action_slot(generating)
        self.printer_design_button.configure(
            state=disabled if generating else normal
        )
        ready = self.generated is not None and not generating
        self.copy_button.configure(state=normal if ready else disabled)
        self.save_code_button.configure(state=normal if ready else disabled)

    def _sync_generation_action_slot(self, generating: bool) -> None:
        """Share the minimum-height sidebar between Preview and Cancel."""

        if generating:
            self.preview_tools.pack_forget()
            if not self.cancel_button.winfo_manager():
                self.cancel_button.pack(
                    fill="x",
                    pady=(0, 6),
                    before=self.output_buttons,
                )
            return
        self.cancel_button.pack_forget()
        if not self.preview_tools.winfo_manager():
            self.preview_tools.pack(fill="x", pady=(10, 0))

    def show_printer_preview(self) -> None:
        self._show_printer_preview(start_heatmap=False)

    def show_lag_heatmap(self) -> None:
        self._show_printer_preview(start_heatmap=True)

    def _show_printer_preview(self, *, start_heatmap: bool) -> None:
        """Replace the editor with a non-destructive, exact machine preview."""

        if self.active_view != "editor":
            return
        generating = (
            self._generation_thread is not None
            and self._generation_thread.is_alive()
        )
        if generating:
            self.state_var.set(
                "Finish or cancel code generation before opening Preview."
            )
            return

        # A drawing edit can leave the cheap plan refresh queued for 120 ms.
        # Finish that refresh now so Preview always receives the visible plan,
        # without cancelling an armed Move/Paste or changing editor state.
        if self._plan_after_id is not None:
            try:
                self.root.after_cancel(self._plan_after_id)
            except tk.TclError:
                pass
            self._plan_after_id = None
            self._refresh_plan()
        plan = self.current_plan
        if plan is None:
            self.state_var.set("Draw something before previewing a printer.")
            return

        generated = self.generated
        if (
            generated is not None
            and generated.plan_fingerprint != plan.fingerprint
        ):
            generated = None

        self._stop_pan_loop(clear_keys=True)
        try:
            self._preview_restore_focus = self.root.focus_get()
        except tk.TclError:
            self._preview_restore_focus = None

        if self.preview_view is None:
            self.preview_view = PrinterPreviewView(
                self.root,
                on_back=self.hide_printer_preview,
                on_heatmap_stopped=self._on_lag_heatmap_stopped,
            )

        self._preview_session_id += 1
        self._preview_start_heatmap = start_heatmap
        session_id = self._preview_session_id
        cancel_event = threading.Event()
        work_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._preview_cancel = cancel_event
        self._preview_queue = work_queue

        self.active_view = "preview"
        self.editor_view.pack_forget()
        self.root.configure(menu="")
        self.preview_view.pack(fill="both", expand=True)
        self.preview_view.activate(start_heatmap=start_heatmap)
        self.preview_view.set_loading(
            0.0,
            (
                "Building the printer before its 10-second workload test..."
                if start_heatmap
                else "Building an exact preview of the printer..."
            ),
        )
        self.root.title(
            f"{'Lag Heat Map' if start_heatmap else 'Printer Preview'} - "
            f"{APP_NAME}"
        )
        self._update_action_states()

        def progress(fraction: float, message: str) -> None:
            work_queue.put(("progress", (float(fraction), str(message))))

        def worker() -> None:
            try:
                simulator = PrinterPreviewSimulator.from_plan(
                    plan,
                    generated_level=generated,
                    cancel_event=cancel_event,
                    progress=progress,
                )
                work_queue.put(("result", simulator))
            except PreviewCancelled:
                work_queue.put(("cancelled", None))
            except BaseException as error:
                work_queue.put(("error", error))

        self._preview_thread = threading.Thread(
            target=worker,
            name="CMMM printer preview builder",
            daemon=True,
        )
        self._preview_thread.start()
        self._preview_after_id = self.root.after(
            40,
            lambda: self._poll_printer_preview(session_id, work_queue),
        )

    def _poll_printer_preview(
        self,
        session_id: int,
        work_queue: queue.Queue[tuple[str, object]],
    ) -> None:
        self._preview_after_id = None
        if (
            session_id != self._preview_session_id
            or self.active_view != "preview"
            or self.preview_view is None
            or work_queue is not self._preview_queue
        ):
            return

        terminal = False
        while True:
            try:
                kind, payload = work_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                fraction, message = payload
                self.preview_view.set_loading(float(fraction), str(message))
            elif kind == "result":
                simulator = payload
                assert isinstance(simulator, PrinterPreviewSimulator)
                self.preview_view.load_simulator(simulator)
                terminal = True
            elif kind == "cancelled":
                self.preview_view.set_cancelled(
                    "Printer preview construction was cancelled."
                )
                terminal = True
            elif kind == "error":
                self.preview_view.set_error(str(payload))
                terminal = True

        if terminal:
            self._preview_thread = None
            self._preview_cancel = None
            self._preview_queue = None
            return
        self._preview_after_id = self.root.after(
            40,
            lambda: self._poll_printer_preview(session_id, work_queue),
        )

    def hide_printer_preview(self) -> None:
        """Return to the still-live editor without changing its state."""

        if self.active_view != "preview":
            return
        was_heatmap = self._preview_start_heatmap
        self._preview_start_heatmap = False
        self._stop_pan_loop(clear_keys=True)
        self._preview_session_id += 1
        if self._preview_cancel is not None:
            self._preview_cancel.set()
        self._preview_cancel = None
        self._preview_queue = None
        self._preview_thread = None
        if self._preview_after_id is not None:
            try:
                self.root.after_cancel(self._preview_after_id)
            except tk.TclError:
                pass
            self._preview_after_id = None

        assert self.preview_view is not None
        self.preview_view.deactivate()
        self.preview_view.pack_forget()
        self.active_view = "editor"
        self.root.configure(menu=self.main_menu)
        self.editor_view.pack(fill="both", expand=True)
        self._update_title()
        self._update_action_states()
        if was_heatmap:
            self.state_var.set(
                "Lag heat map closed - the drawing and printer were unchanged."
            )

        restore_focus = self._preview_restore_focus
        self._preview_restore_focus = None

        def restore_editor_focus() -> None:
            target = restore_focus or self.canvas
            try:
                if target.winfo_exists():
                    target.focus_set()
                    return
            except tk.TclError:
                pass
            try:
                self.canvas.focus_set()
            except tk.TclError:
                pass

        self.root.after_idle(restore_editor_focus)

    def _on_lag_heatmap_stopped(self) -> None:
        self._preview_start_heatmap = False
        if self.active_view == "preview":
            self.root.title(f"Printer Preview - {APP_NAME}")

    def _preview_escape_shortcut(self, _event: tk.Event) -> str | None:
        if self.active_view != "preview":
            return None
        self.hide_printer_preview()
        return "break"

    def _update_tool_buttons(self) -> None:
        selected = self.tool_var.get()
        for tool, button in self.tool_buttons.items():
            active = tool == selected
            button.configure(
                background=self.CYAN if active else "#2B3541",
                foreground="#10212A" if active else "#FFFFFF",
            )

    def select_tool(self, tool: str) -> None:
        if tool not in {"draw", "select"}:
            raise ValueError(f"Unknown tool: {tool}")
        self.tool_var.set(tool)
        self.canvas.set_tool(tool)
        if tool == "draw":
            if self.settings.selection_when_pen == SELECTION_CLEAR:
                self.canvas.clear_selection(clear_clipboard=False)
            else:
                self.canvas.set_selection_visible(False)
        else:
            self.canvas.set_selection_visible(True)
        self._update_tool_buttons()
        self.state_var.set(
            {
                "draw": "Pen — left-drag to draw; right-drag erases",
                "select": "Selector — drag a box, then Copy, Paste, Move, or Delete",
            }[tool]
        )
        self._refresh_selection_toolbar()

    def _refresh_selection_toolbar(self) -> None:
        if not hasattr(self, "selection_toolbar") or not hasattr(self, "canvas"):
            return
        selection = self.canvas.selection
        selected_count = self.canvas.selection_pixel_count()
        placement = self.canvas.placement_mode
        selector_active = self.canvas.tool == "select"
        should_show = selector_active and (
            selection is not None
            or self.canvas.clipboard_available
            or placement is not None
        )
        if not should_show:
            self.selection_toolbar.place_forget()
            return

        if placement is not None:
            dimensions = self.canvas.placement_dimensions
            size = (
                f" {dimensions[0]:,} × {dimensions[1]:,}"
                if dimensions is not None
                else ""
            )
            self.selection_status_var.set(
                f"{placement.upper()}{size} — Q/E rotate; "
                "Shift+Q/E flip; click to place"
            )
        elif selection is not None:
            self.selection_status_var.set(
                f"Selected {selection.width:,} × {selection.height:,}"
                f"  •  {selected_count:,} blocks"
            )
        else:
            self.selection_status_var.set("Copied blocks ready to paste")

        has_pixels = selection is not None and selected_count > 0
        self.selection_copy_button.configure(
            state="normal" if has_pixels else "disabled"
        )
        self.selection_move_button.configure(
            state="normal" if has_pixels and placement is None else "disabled"
        )
        self.selection_delete_button.configure(
            state="normal" if has_pixels and placement is None else "disabled"
        )
        self.selection_paste_button.configure(
            state=(
                "normal"
                if self.canvas.clipboard_available and placement is None
                else "disabled"
            )
        )
        self.selection_toolbar.place(x=12, y=12, anchor="nw")
        self.selection_toolbar.lift()

    def copy_selection(self) -> None:
        count = self.canvas.copy_selection()
        if count:
            self.state_var.set(f"Copied {count:,} selected blocks")
        self._refresh_selection_toolbar()

    def paste_selection(self) -> None:
        if self.canvas.begin_paste():
            self.state_var.set("Paste armed — click its destination; Esc cancels")
        self._refresh_selection_toolbar()

    def move_selection(self) -> None:
        if self.canvas.begin_move():
            self.state_var.set("Move armed — click its destination; Esc cancels")
        self._refresh_selection_toolbar()

    def delete_selection(self) -> None:
        count = self.canvas.delete_selection()
        if count:
            self.state_var.set(f"Deleted {count:,} selected blocks")
        self._refresh_selection_toolbar()

    def clear_selection(self) -> None:
        self.canvas.clear_selection(clear_clipboard=True)
        self.state_var.set("Selection cleared")
        self._refresh_selection_toolbar()

    def show_settings(self) -> None:
        self._open_settings(
            self.root,
            initial_tab="general",
            return_to_text=False,
        )

    def _open_settings(
        self,
        master: tk.Misc,
        *,
        initial_tab: str,
        return_to_text: bool,
    ) -> AppSettings:
        chosen = SettingsDialog.ask(
            master,
            self.settings,
            initial_tab=initial_tab,
            return_to_text=return_to_text,
        )
        if chosen is None:
            return self.settings
        previous_plan_settings = (
            self.settings.printer_design,
            self.settings.printer_optimization,
            self.settings.merge_empty_structure_gaps,
        )
        try:
            self.settings = save_settings(chosen)
        except OSError as error:
            messagebox.showerror(
                "Could not save settings",
                str(error),
                parent=master,
            )
            return self.settings
        self._sync_printer_design_button()
        if self.canvas.tool == "draw":
            if self.settings.selection_when_pen == SELECTION_CLEAR:
                self.canvas.clear_selection(clear_clipboard=False)
            else:
                self.canvas.set_selection_visible(False)
        current_plan_settings = (
            self.settings.printer_design,
            self.settings.printer_optimization,
            self.settings.merge_empty_structure_gaps,
        )
        if current_plan_settings != previous_plan_settings:
            if self._plan_after_id is not None:
                self.root.after_cancel(self._plan_after_id)
                self._plan_after_id = None
            self._refresh_plan()
            self.state_var.set("Settings saved — printer plan updated")
        else:
            self.state_var.set("Settings saved")
        return self.settings

    def _open_text_settings(self, master: tk.Misc) -> AppSettings:
        return self._open_settings(
            master,
            initial_tab="text",
            return_to_text=True,
        )

    def show_text(self) -> None:
        rendered = TextEntryDialog.ask(
            self.root,
            self.settings,
            self._open_text_settings,
        )
        if rendered is None:
            return
        self.select_tool("select")
        count = self.canvas.load_selection_clipboard(
            rendered.width,
            rendered.height,
            rendered.pixels,
        )
        if count <= 0 or not self.canvas.begin_paste():
            messagebox.showerror(
                "Text could not be prepared",
                "The rendered text did not contain any visible blocks.",
                parent=self.root,
            )
            return
        self.state_var.set(
            f"Text ready — {rendered.width:,} × {rendered.height:,}, "
            f"{count:,} blocks; click its destination"
        )
        self._refresh_selection_toolbar()

    def show_schematics(self) -> None:
        """Open the global library without changing the current project."""

        if self.active_view != "editor":
            return
        clipboard = self.canvas.selection_clipboard
        can_save = self.canvas.tool == "select" and self.canvas.clipboard_available

        def save_clipboard(
            name: str,
            replace_existing: bool,
        ) -> tuple[Schematic, ...] | None:
            return self._save_schematic_clipboard(
                name,
                clipboard,
                replace_existing=replace_existing,
            )

        try:
            schematics = load_schematics()
        except (OSError, SchematicValidationError) as error:
            messagebox.showerror(
                "Could not open schematics",
                str(error),
                parent=self.root,
            )
            return
        SchematicsDialog.show(
            self.root,
            schematics,
            clipboard=clipboard,
            can_save=can_save,
            on_save=save_clipboard,
            on_copy=self._copy_schematic_to_clipboard,
        )

    def _save_schematic_clipboard(
        self,
        name: str,
        clipboard: SelectionClipboard | None,
        *,
        replace_existing: bool,
    ) -> tuple[Schematic, ...] | None:
        if (
            self.canvas.tool != "select"
            or clipboard is None
            or not clipboard.pixels
        ):
            self.state_var.set(
                "Use Selector [2] and copy a nonempty selection before saving."
            )
            return None
        try:
            schematic = Schematic(
                name=name,
                width=clipboard.width,
                height=clipboard.height,
                pixels=clipboard.pixels,
            )
            saved = update_schematic_library(
                schematic,
                replace_existing=replace_existing,
            )
        except DuplicateSchematicNameError as error:
            messagebox.showerror(
                "Schematic name already exists",
                str(error),
                parent=self.root,
            )
            return None
        except (OSError, SchematicValidationError) as error:
            messagebox.showerror(
                "Could not save schematic",
                str(error),
                parent=self.root,
            )
            return None
        self.state_var.set(
            f'Saved schematic "{schematic.name}" — '
            f"{schematic.width:,} × {schematic.height:,}, "
            f"{schematic.block_count:,} blocks"
        )
        return saved

    def _copy_schematic_to_clipboard(self, schematic: Schematic) -> None:
        self.select_tool("select")
        count = self.canvas.load_selection_clipboard(
            schematic.width,
            schematic.height,
            schematic.pixels,
        )
        self.state_var.set(
            f'Schematic "{schematic.name}" copied — '
            f"{schematic.width:,} × {schematic.height:,}, "
            f"{count:,} blocks; press Paste"
        )
        self._refresh_selection_toolbar()
        self.root.after_idle(self.canvas.focus_set)

    def show_nerd_info(self) -> None:
        dialog = self._nerd_dialog
        if dialog is not None and dialog.winfo_exists():
            dialog.update_data(self.current_plan, self.generated)
            dialog.deiconify()
            dialog.lift()
            dialog.focus_force()
            return
        self._nerd_dialog = NerdInfoDialog(
            self.root,
            self.current_plan,
            self.generated,
        )

    def _sync_nerd_info(self) -> None:
        dialog = self._nerd_dialog
        if dialog is not None and dialog.winfo_exists():
            dialog.update_data(self.current_plan, self.generated)

    def undo(self) -> None:
        self.canvas.cancel_transient()
        if self.history.undo(self.bitmap) is None:
            return
        self.canvas.clear_selection(clear_clipboard=False)
        self._mark_dirty()
        self.canvas.schedule_render()
        self._schedule_plan_refresh()
        self._update_action_states()
        self._refresh_selection_toolbar()

    def redo(self) -> None:
        self.canvas.cancel_transient()
        if self.history.redo(self.bitmap) is None:
            return
        self.canvas.clear_selection(clear_clipboard=False)
        self._mark_dirty()
        self.canvas.schedule_render()
        self._schedule_plan_refresh()
        self._update_action_states()
        self._refresh_selection_toolbar()

    def clear_drawing(self) -> None:
        if not self.bitmap:
            return
        if not messagebox.askyesno(
            "Clear drawing",
            "Remove every drawn block? You can undo this afterward.",
            parent=self.root,
        ):
            return
        before = {(x, y): True for x, y in self.bitmap.iter_pixels()}
        after = {coordinate: False for coordinate in before}
        self.canvas.cancel_transient()
        self.bitmap.clear()
        self.history.push(PixelCommand("Clear drawing", before, after))
        self.canvas.clear_selection(clear_clipboard=False)
        self._mark_dirty()
        self.canvas.schedule_render()
        self._schedule_plan_refresh()
        self._update_action_states()

    def zoom_in(self) -> None:
        self.canvas.zoom_in()

    def zoom_out(self) -> None:
        self.canvas.zoom_out()

    def fit(self) -> None:
        self.canvas.fit_drawing()

    def _confirm_discard(self) -> bool:
        if not self.dirty:
            return True
        result = messagebox.askyesnocancel(
            "Unsaved drawing",
            "Save your changes before continuing?",
            parent=self.root,
        )
        if result is None:
            return False
        if result:
            return self.save()
        return True

    def new(self) -> None:
        if not self._confirm_discard():
            return
        self.bitmap = SparseBitmap()
        self.canvas.set_bitmap(self.bitmap)
        self.select_tool("draw")
        self.history.clear()
        self.current_file = None
        self._suspend_reset_trace = True
        self.reset_var.set("2")
        self._last_valid_reset = 2
        self._suspend_reset_trace = False
        self.dirty = False
        self._mark_saved()
        self._invalidate_generated()
        self.canvas.fit_drawing()
        self._schedule_plan_refresh()
        self.state_var.set("New drawing")
        self._update_action_states()

    def open(self) -> None:
        if not self._confirm_discard():
            return
        chosen = filedialog.askopenfilename(
            parent=self.root,
            title="Open CMMM Printer Studio project",
            filetypes=OPEN_PROJECT_FILE_TYPES,
        )
        if not chosen:
            return
        try:
            project = load_project(Path(chosen))
        except Exception as error:
            messagebox.showerror(
                "Could not open project",
                str(error),
                parent=self.root,
            )
            return
        self.bitmap = project.bitmap
        self.canvas.set_bitmap(self.bitmap)
        self.select_tool("draw")
        self.canvas.pan_x = project.pan_x
        self.canvas.pan_y = project.pan_y
        self.canvas.zoom = project.zoom
        self.history.clear()
        self.current_file = Path(chosen)
        self._suspend_reset_trace = True
        self.reset_var.set(str(project.reset_blocks))
        self._last_valid_reset = project.reset_blocks
        self._suspend_reset_trace = False
        self._invalidate_generated()
        self._mark_saved()
        self.canvas.schedule_render()
        self._schedule_plan_refresh()
        if self.current_file.suffix.lower() == LEGACY_PROJECT_EXTENSION:
            self.state_var.set(
                f"Opened {self.current_file.name} — Save Project converts it "
                f"to {PROJECT_EXTENSION}"
            )
        else:
            self.state_var.set(f"Opened {self.current_file.name}")
        self._update_action_states()

    def save(self) -> bool:
        if (
            self.current_file is None
            or self.current_file.suffix.lower() == LEGACY_PROJECT_EXTENSION
        ):
            return self.save_as()
        return self._save_to(self.current_file)

    def save_as(self) -> bool:
        chosen = filedialog.asksaveasfilename(
            parent=self.root,
            title="Save CMMM Printer Studio project",
            defaultextension=PROJECT_EXTENSION,
            filetypes=SAVE_PROJECT_FILE_TYPES,
            initialfile=(
                self.current_file.with_suffix(PROJECT_EXTENSION).name
                if self.current_file is not None
                else f"My Printer{PROJECT_EXTENSION}"
            ),
        )
        if not chosen:
            return False
        return self._save_to(Path(chosen))

    def _save_to(self, path: Path) -> bool:
        self.canvas.cancel_transient()
        if path.suffix.lower() != PROJECT_EXTENSION:
            path = path.with_suffix(PROJECT_EXTENSION)
        try:
            reset = self._parsed_reset()
            save_project(
                path,
                ProjectData(
                    bitmap=self.bitmap,
                    reset_blocks=reset,
                    pan_x=self.canvas.pan_x,
                    pan_y=self.canvas.pan_y,
                    zoom=self.canvas.zoom,
                ),
            )
        except Exception as error:
            messagebox.showerror(
                "Could not save project",
                str(error),
                parent=self.root,
            )
            return False
        self.current_file = path
        self._mark_saved()
        self.state_var.set(f"Saved {path.name}")
        return True

    def generate(self) -> None:
        self.canvas.cancel_transient()
        plan = self.current_plan
        if plan is None:
            self.state_var.set("Draw something before generating a printer.")
            return
        if self._generation_thread is not None and self._generation_thread.is_alive():
            return
        if (
            plan.oversized
            and self.oversize_override_fingerprint != plan.fingerprint
        ):
            if not OversizeDialog.ask(self.root, plan):
                self.state_var.set(
                    "Generation cancelled — the drawing and settings were kept."
                )
                return
            self.oversize_override_fingerprint = plan.fingerprint

        self.generated = None
        self._generation_cancel = threading.Event()
        self._generation_queue = queue.Queue()
        self.progress["value"] = 1
        self.code_message_var.set("Building the printer…")
        self.code_characters_var.set("Code characters: calculating…")
        self.state_var.set("Generating CMMM printer code")
        self._update_action_states()

        def progress(fraction: float, message: str) -> None:
            if self._generation_queue is not None:
                self._generation_queue.put(
                    ("progress", (fraction, message))
                )

        def worker() -> None:
            try:
                result = generate_level(
                    plan,
                    cancel_event=self._generation_cancel,
                    progress=progress,
                )
                assert self._generation_queue is not None
                self._generation_queue.put(("result", result))
            except GenerationCancelled:
                assert self._generation_queue is not None
                self._generation_queue.put(("cancelled", None))
            except BaseException as error:
                assert self._generation_queue is not None
                self._generation_queue.put(("error", error))

        self._generation_thread = threading.Thread(
            target=worker,
            name="CMMM printer generator",
            daemon=True,
        )
        self._generation_thread.start()
        self.root.after(40, self._poll_generation)

    def cancel_generation(self) -> None:
        if self._generation_cancel is None:
            return
        self._generation_cancel.set()
        self.cancel_button.configure(state="disabled")
        self.state_var.set("Cancelling printer generation…")

    def _poll_generation(self) -> None:
        if self._generation_queue is None:
            return
        terminal = False
        while True:
            try:
                kind, payload = self._generation_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                fraction, message = payload
                self.progress["value"] = float(fraction) * 100
                self.state_var.set(str(message))
            elif kind == "result":
                terminal = True
                result = payload
                assert isinstance(result, GeneratedLevel)
                if (
                    self.current_plan is None
                    or result.plan_fingerprint != self.current_plan.fingerprint
                ):
                    self.state_var.set(
                        "The drawing changed; the stale generated code was discarded."
                    )
                    self.generated = None
                    self.code_message_var.set(
                        "Drawing changed — generate the printer again."
                    )
                    self.code_characters_var.set("Code characters: —")
                    self.progress["value"] = 0
                else:
                    self.generated = result
                    self.progress["value"] = 100
                    self.code_message_var.set("READY — copy the code into CMMM.")
                    self.code_characters_var.set(
                        f"Code characters: {result.code_characters:,}"
                    )
                    self.state_var.set(
                        "Printer ready — click COPY CMMM CODE"
                    )
            elif kind == "cancelled":
                terminal = True
                self.state_var.set("Printer generation cancelled")
                self.code_message_var.set("Generation cancelled.")
                self.code_characters_var.set("Code characters: —")
                self.progress["value"] = 0
            elif kind == "error":
                terminal = True
                error = payload
                self.state_var.set("Printer generation failed")
                self.code_message_var.set("Generation failed.")
                self.code_characters_var.set("Code characters: —")
                messagebox.showerror(
                    "Could not generate printer",
                    str(error),
                    parent=self.root,
                )

        if terminal:
            self._generation_thread = None
            self._generation_cancel = None
            self._generation_queue = None
            self._update_action_states()
            self._sync_nerd_info()
        elif self._generation_thread is not None:
            self.root.after(40, self._poll_generation)

    def copy_code(self) -> None:
        if self.generated is None:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.generated.code)
            self.root.update()
        except tk.TclError as error:
            messagebox.showerror(
                "Could not copy code",
                str(error),
                parent=self.root,
            )
            return
        self.state_var.set(
            f"Copied {self.generated.code_characters:,} CMMM code characters"
        )
        self.code_message_var.set(
            "COPIED — paste into CMMM with Ctrl+V."
        )
        self.code_characters_var.set(
            f"Code characters: {self.generated.code_characters:,}"
        )

    def save_code(self) -> None:
        if self.generated is None:
            return
        chosen = filedialog.asksaveasfilename(
            parent=self.root,
            title="Save CMMM level code",
            defaultextension=".txt",
            filetypes=[("Text file", "*.txt"), ("All files", "*.*")],
            initialfile="CMMM PRINTER - LEVEL CODE.txt",
        )
        if not chosen:
            return
        try:
            Path(chosen).write_text(self.generated.code, encoding="utf-8")
        except Exception as error:
            messagebox.showerror(
                "Could not save level code",
                str(error),
                parent=self.root,
            )
            return
        self.state_var.set(f"Saved level code to {Path(chosen).name}")

    def show_controls(self) -> None:
        messagebox.showinfo(
            "Canvas controls",
            (
                "1: Pen (default)\n"
                "2: Selector\n"
                "Pen left-drag: draw\n"
                "Pen right-drag: erase\n"
                "Selector drag: select an area\n"
                "Selection menu: Copy, Paste, Move, Delete\n"
                "Q / E: rotate the selected or currently held piece 90°\n"
                "Shift+Q / Shift+E: flip the selected or held piece around "
                "its left / right edge\n"
                "Held Move, Paste, and text previews transform live without "
                "changing the stored clipboard\n"
                "Hold WASD: smoothly move the view\n"
                "Hold or release Ctrl while moving: change speed instantly\n"
                "Middle-drag or hold Space: move the view\n"
                "Mouse wheel: zoom beneath the pointer\n"
                "Arrow keys: move the keyboard cursor\n"
                "Delete: delete the selection in Selector\n\n"
                "Ctrl+T: type text and prepare it for Selector paste\n"
                "Text Settings: font plus letter, space, and line gaps\n"
                "Printer Design: switch between Smaller, Laggier and "
                "Less laggy, Larger in the side panel\n"
                "Printer Settings: full optimization is the default and "
                "legacy mode stays available\n"
                "Ctrl+Z in Text-opened Settings: return to the text draft\n"
                "F: Fit drawing\n"
                "Preview Printer: watch the exact printer run tick by tick\n"
                "Lag Heat Map: show weighted workload hotspots for 10 seconds\n"
                "Colors rank the busiest regions and hover explains the cause\n"
                "The heat map predicts relative work, not measured game FPS\n"
                "GO BACK or Esc: return from Printer Preview\n"
                "Ctrl+Enter: Generate printer code\n"
                f"Save Project: save editable {PROJECT_EXTENSION} project\n"
                "Ctrl+S is fast movement down as part of Ctrl+WASD."
            ),
            parent=self.root,
        )

    def close(self) -> None:
        self._stop_pan_loop(clear_keys=True)
        if self._generation_cancel is not None:
            self._generation_cancel.set()
        if not self._confirm_discard():
            return
        if self._preview_cancel is not None:
            self._preview_cancel.set()
        if self._preview_after_id is not None:
            try:
                self.root.after_cancel(self._preview_after_id)
            except tk.TclError:
                pass
            self._preview_after_id = None
        if self.preview_view is not None:
            self.preview_view.shutdown()
        self.canvas.cancel_transient()
        self.root.destroy()


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def _resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    return base / relative


def main() -> None:
    _enable_windows_dpi_awareness()
    root = tk.Tk()
    icon_path = _resource_path("assets/cmmm_printer_studio.ico")
    if icon_path.exists():
        try:
            root.iconbitmap(default=str(icon_path))
        except tk.TclError:
            pass
    app = PrinterStudioApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
