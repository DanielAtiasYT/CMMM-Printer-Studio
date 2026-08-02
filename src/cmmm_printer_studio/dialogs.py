from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from . import __version__
from .printer import GeneratedLevel, PrinterPlan
from .settings import (
    PRINTER_DESIGN_OPTIONS,
    PRINTER_OPTIMIZATION_OPTIONS,
    SELECTION_CLEAR,
    SELECTION_KEEP_HIDDEN,
    SUPPORTED_OUTPUT_FORMATS,
    AppSettings,
)
from .text_dialogs import SettingsDialog, TextEntryDialog


class OversizeDialog(tk.Toplevel):
    def __init__(self, master: tk.Misc, plan: PrinterPlan) -> None:
        super().__init__(master)
        self.result = False
        self.title("This printer is larger than 1000 x 1000")
        self.configure(background="#171C24")
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._smaller)

        body = tk.Frame(self, background="#171C24", padx=28, pady=24)
        body.pack(fill="both", expand=True)

        tk.Label(
            body,
            text="THE PRINTER OUTGREW THE RECOMMENDED MAP",
            background="#171C24",
            foreground="#FFD84A",
            font=("Segoe UI Semibold", 15),
        ).pack(anchor="w")
        tk.Label(
            body,
            text=(
                f"Generated world:  {plan.world_width:,} × "
                f"{plan.world_height:,}\n"
                f"Occupied machine cells:  {plan.total_machine_cells:,}\n"
                f"Storage piles / pillars:  {plan.pile_count:,}"
            ),
            justify="left",
            background="#171C24",
            foreground="#F3F6FA",
            font=("Segoe UI", 11),
            pady=14,
        ).pack(anchor="w")
        tk.Label(
            body,
            text=(
                "CMMM may load slowly, reject the level, run out of memory, "
                "or crash when importing very large dimensions. The app will "
                "not shrink or clamp your design unless you choose to go back."
            ),
            justify="left",
            wraplength=560,
            background="#252C37",
            foreground="#C6D0DC",
            font=("Segoe UI", 10),
            padx=14,
            pady=12,
        ).pack(fill="x", pady=(0, 20))

        buttons = tk.Frame(body, background="#171C24")
        buttons.pack(fill="x")
        tk.Button(
            buttons,
            text="Try something smaller?",
            command=self._smaller,
            background="#303A47",
            foreground="#FFFFFF",
            activebackground="#3B4858",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=18,
            pady=10,
            font=("Segoe UI Semibold", 10),
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            buttons,
            text="I paid for the entire map!",
            command=self._entire_map,
            background="#FFD84A",
            foreground="#17130A",
            activebackground="#FFE36F",
            activeforeground="#17130A",
            relief="flat",
            padx=18,
            pady=10,
            font=("Segoe UI Semibold", 10),
            cursor="hand2",
        ).pack(side="right")

        self.bind("<Escape>", lambda _event: self._smaller())
        self.bind("<Return>", lambda _event: self._smaller())
        self.grab_set()
        self.update_idletasks()
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
        y = master.winfo_rooty() + (master.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.focus_force()

    def _smaller(self) -> None:
        self.result = False
        self.destroy()

    def _entire_map(self) -> None:
        self.result = True
        self.destroy()

    @classmethod
    def ask(cls, master: tk.Misc, plan: PrinterPlan) -> bool:
        dialog = cls(master, plan)
        master.wait_window(dialog)
        return dialog.result


class _LegacySettingsDialog(tk.Toplevel):
    def __init__(self, master: tk.Misc, settings: AppSettings) -> None:
        super().__init__(master)
        self.result: AppSettings | None = None
        self.title("CMMM Printer Studio Settings")
        self.configure(background="#171C24")
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        current = settings.validated()
        self.printer_design = current.printer_design
        self.output_format_var = tk.StringVar(value=current.output_format)
        self.selection_var = tk.StringVar(value=current.selection_when_pen)
        self.pan_pixels_var = tk.StringVar(value=str(current.pan_pixels))
        self.fast_multiplier_var = tk.StringVar(
            value=str(current.fast_pan_multiplier)
        )

        body = tk.Frame(self, background="#171C24", padx=28, pady=22)
        body.pack(fill="both", expand=True)
        tk.Label(
            body,
            text="SETTINGS",
            background="#171C24",
            foreground="#54D8FF",
            font=("Segoe UI Semibold", 16),
        ).pack(anchor="w", pady=(0, 14))

        self._label(body, "CMMM output format")
        format_box = ttk.Combobox(
            body,
            textvariable=self.output_format_var,
            values=SUPPORTED_OUTPUT_FORMATS,
            state="readonly",
            width=22,
        )
        format_box.pack(fill="x", pady=(4, 3))
        self._help(
            body,
            "V3 is the currently proven printer level format and remains the default.",
        )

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
                background="#171C24",
                foreground="#E8EDF3",
                activebackground="#171C24",
                activeforeground="#FFFFFF",
                selectcolor="#252D38",
                font=("Segoe UI", 10),
            ).pack(fill="x", pady=2)

        self._label(body, "WASD movement")
        movement = tk.Frame(body, background="#171C24")
        movement.pack(fill="x", pady=(4, 3))
        tk.Label(
            movement,
            text="Normal pixels",
            background="#171C24",
            foreground="#C6D0DC",
            font=("Segoe UI", 10),
        ).pack(side="left")
        tk.Spinbox(
            movement,
            from_=12,
            to=240,
            textvariable=self.pan_pixels_var,
            width=6,
            justify="right",
        ).pack(side="left", padx=(8, 24))
        tk.Label(
            movement,
            text="Ctrl multiplier",
            background="#171C24",
            foreground="#C6D0DC",
            font=("Segoe UI", 10),
        ).pack(side="left")
        tk.Spinbox(
            movement,
            from_=2,
            to=10,
            textvariable=self.fast_multiplier_var,
            width=5,
            justify="right",
        ).pack(side="left", padx=(8, 0))

        buttons = tk.Frame(body, background="#171C24")
        buttons.pack(fill="x", pady=(20, 0))
        tk.Button(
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
        ).pack(side="left")
        tk.Button(
            buttons,
            text="Save settings",
            command=self._accept,
            background="#FFD84A",
            foreground="#17130A",
            activebackground="#FFE36F",
            activeforeground="#17130A",
            relief="flat",
            padx=20,
            pady=9,
            font=("Segoe UI Semibold", 10),
        ).pack(side="right")

        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Return>", lambda _event: self._accept())
        self.grab_set()
        self.update_idletasks()
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
        y = master.winfo_rooty() + (master.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.focus_force()

    @staticmethod
    def _label(parent: tk.Misc, text: str) -> None:
        tk.Label(
            parent,
            text=text.upper(),
            anchor="w",
            background="#171C24",
            foreground="#79E39B",
            font=("Segoe UI Semibold", 9),
        ).pack(fill="x", pady=(14, 0))

    @staticmethod
    def _help(parent: tk.Misc, text: str) -> None:
        tk.Label(
            parent,
            text=text,
            anchor="w",
            justify="left",
            wraplength=500,
            background="#171C24",
            foreground="#98A6B5",
            font=("Segoe UI", 9),
        ).pack(fill="x")

    def _accept(self) -> None:
        try:
            settings = AppSettings(
                output_format=self.output_format_var.get(),
                printer_design=self.printer_design,
                selection_when_pen=self.selection_var.get(),
                pan_pixels=int(self.pan_pixels_var.get()),
                fast_pan_multiplier=int(self.fast_multiplier_var.get()),
            ).validated()
        except (TypeError, ValueError):
            messagebox.showerror(
                "Invalid settings",
                "Movement values must be whole numbers.",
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
    ) -> AppSettings | None:
        dialog = cls(master, settings)
        master.wait_window(dialog)
        return dialog.result


class NerdInfoDialog(tk.Toplevel):
    PAGE_SIZE = 100

    def __init__(
        self,
        master: tk.Misc,
        plan: PrinterPlan | None,
        generated: GeneratedLevel | None,
    ) -> None:
        super().__init__(master)
        self.title("Information for nerds.")
        self.configure(background="#171C24")
        self.geometry("860x560")
        self.minsize(720, 460)
        self.transient(master)
        self._plan: PrinterPlan | None = None
        self._generated: GeneratedLevel | None = None
        self._page = 0

        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True, padx=14, pady=(14, 8))

        overview_page = tk.Frame(notebook, background="#171C24")
        piles_page = tk.Frame(notebook, background="#171C24")
        code_page = tk.Frame(notebook, background="#171C24")
        notebook.add(overview_page, text="Overview")
        notebook.add(piles_page, text="Per-pile storage")
        notebook.add(code_page, text="Generated code")

        self.overview = tk.Text(
            overview_page,
            background="#10151C",
            foreground="#E9F0F6",
            insertbackground="#FFFFFF",
            relief="flat",
            wrap="none",
            font=("Consolas", 10),
            padx=14,
            pady=12,
        )
        self.overview.pack(fill="both", expand=True)

        columns = ("pile", "source", "left", "right", "loaded", "slots")
        self.pile_tree = ttk.Treeview(
            piles_page,
            columns=columns,
            show="headings",
            height=14,
            style="Studio.Treeview",
        )
        headings = {
            "pile": ("Pile", 65),
            "source": ("Source row", 90),
            "left": ("Left loaded", 95),
            "right": ("Right loaded", 95),
            "loaded": ("Total loaded", 100),
            "slots": ("Total slots", 90),
        }
        for column, (label, width) in headings.items():
            self.pile_tree.heading(column, text=label)
            self.pile_tree.column(
                column,
                width=width,
                minwidth=55,
                anchor="center",
                stretch=True,
            )
        pile_scroll = ttk.Scrollbar(
            piles_page,
            orient="vertical",
            command=self.pile_tree.yview,
        )
        self.pile_tree.configure(yscrollcommand=pile_scroll.set)
        self.pile_tree.pack(
            side="left",
            fill="both",
            expand=True,
            padx=(10, 0),
            pady=(10, 48),
        )
        pile_scroll.pack(side="right", fill="y", padx=(0, 10), pady=(10, 48))

        nav = tk.Frame(piles_page, background="#171C24")
        nav.place(relx=0.5, rely=1.0, anchor="s", y=-9)
        self.first_button = tk.Button(
            nav,
            text="First",
            command=lambda: self._set_page(0),
        )
        self.first_button.pack(side="left", padx=3)
        self.prev_button = tk.Button(
            nav,
            text="Previous",
            command=lambda: self._change_page(-1),
        )
        self.prev_button.pack(side="left", padx=3)
        self.page_var = tk.StringVar(value="No piles")
        tk.Label(
            nav,
            textvariable=self.page_var,
            background="#171C24",
            foreground="#E8EDF3",
            font=("Segoe UI", 9),
            width=24,
        ).pack(side="left", padx=4)
        self.next_button = tk.Button(
            nav,
            text="Next",
            command=lambda: self._change_page(1),
        )
        self.next_button.pack(side="left", padx=3)
        self.last_button = tk.Button(
            nav,
            text="Last",
            command=self._last_page,
        )
        self.last_button.pack(side="left", padx=3)
        self.go_to_pile_var = tk.StringVar()
        tk.Entry(
            nav,
            textvariable=self.go_to_pile_var,
            width=8,
            justify="right",
        ).pack(side="left", padx=(10, 3))
        tk.Button(
            nav,
            text="Go to pile",
            command=self._go_to_pile,
        ).pack(side="left", padx=3)

        self.code_info = tk.Text(
            code_page,
            background="#10151C",
            foreground="#E9F0F6",
            relief="flat",
            wrap="word",
            font=("Consolas", 10),
            padx=14,
            pady=12,
        )
        self.code_info.pack(fill="both", expand=True)

        tk.Button(
            self,
            text="Close",
            command=self.destroy,
            background="#FFD84A",
            foreground="#17130A",
            relief="flat",
            padx=24,
            pady=7,
            font=("Segoe UI Semibold", 10),
        ).pack(pady=(0, 10))
        self.bind("<Escape>", lambda _event: self.destroy())
        self.update_data(plan, generated)

    @staticmethod
    def _set_text(widget: tk.Text, value: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")

    def update_data(
        self,
        plan: PrinterPlan | None,
        generated: GeneratedLevel | None,
    ) -> None:
        previous_fingerprint = (
            self._plan.fingerprint if self._plan is not None else None
        )
        self._plan = plan
        self._generated = generated
        current_fingerprint = plan.fingerprint if plan is not None else None
        if current_fingerprint != previous_fingerprint:
            self._page = 0
        if plan is None:
            self._set_text(
                self.overview,
                "No printer plan yet.\n\nDraw at least one block and enter a valid reset value.",
            )
            self._set_text(
                self.code_info,
                "No generated code yet.",
            )
        else:
            self._set_text(self.overview, self._overview_text(plan))
            if generated is None:
                code = (
                    "Status                  Not generated\n"
                    "Generate the printer to calculate its exact code size and hash."
                )
            else:
                code = (
                    "Status                  Ready\n"
                    f"Code characters         {generated.code_characters:,}\n"
                    f"Occupied cells          {generated.occupied_cells:,}\n"
                    f"SHA-256                 {generated.sha256}\n"
                    f"Plan fingerprint        {generated.plan_fingerprint}"
                )
            self._set_text(self.code_info, code)
        self._render_piles()

    @staticmethod
    def _overview_text(plan: PrinterPlan) -> str:
        snapshot = plan.snapshot
        design_names = dict(PRINTER_DESIGN_OPTIONS)
        optimization_names = dict(PRINTER_OPTIMIZATION_OPTIONS)
        lines = (
            ("Drawing size", f"{plan.drawing_width:,} × {plan.drawing_height:,}"),
            ("Drawn pixels", f"{snapshot.pixel_count:,}"),
            ("Reset blocks", f"{plan.reset_blocks:,}"),
            ("Printer design", design_names[plan.printer_design]),
            (
                "Optimization",
                optimization_names[plan.optimization_mode],
            ),
            ("Logical period", f"{plan.logical_period:,}"),
            ("Storage period", f"{plan.storage_period:,}"),
            ("Storage copies", f"{plan.storage_copies:,}"),
            ("Capacity per side", f"{plan.side_capacity:,}"),
            ("Active piles", f"{plan.pile_count:,}"),
            ("Pillars", f"{plan.pillar_count:,}"),
            (
                "Skipped empty structures",
                f"{plan.skipped_structure_count:,}",
            ),
            (
                "Merge empty gaps",
                "On" if plan.compacts_structure_gaps else "Off",
            ),
            (
                "Merged structure gaps",
                f"{plan.merged_structure_gap_count:,}",
            ),
            ("Physical route rows", f"{plan.route_row_count:,}"),
            (
                "Alignment stages saved",
                f"{plan.saved_alignment_stages:,}",
            ),
            (
                "World space saved",
                f"{plan.saved_world_columns:,} columns, "
                f"{plan.saved_world_rows:,} rows",
            ),
            ("Alignment stages", f"{plan.decoder_stages:,}"),
            ("Generated level", f"{plan.world_width:,} × {plan.world_height:,}"),
            (
                "Machine footprint",
                f"{plan.machine_bounds_width:,} × {plan.machine_bounds_height:,}",
            ),
            ("Fixed machine cells", f"{plan.fixed_machine_cells:,}"),
            ("Loaded storage cells", f"{plan.loaded_storage_blocks:,}"),
            ("Total machine cells", f"{plan.total_machine_cells:,}"),
            ("First complete tick", f"{plan.first_complete_tick:,}"),
            ("Repeat interval", f"{plan.logical_period:,} ticks"),
            ("Tape X", f"{plan.tape_x:,}"),
            ("Bottom Y", f"{plan.bottom_y:,}"),
            ("Output start X", f"{plan.output_start_x:,}"),
            ("Output first Y", f"{plan.output_first_y:,}"),
            ("Sink X", f"{plan.sink_x:,}"),
            ("Plan fingerprint", plan.fingerprint),
        )
        return "\n".join(f"{label:<24}{value}" for label, value in lines)

    def _change_page(self, delta: int) -> None:
        plan = self._plan
        if plan is None:
            return
        page_count = max(1, (len(plan.piles) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self._page = min(page_count - 1, max(0, self._page + delta))
        self._render_piles()

    def _set_page(self, page: int) -> None:
        self._page = max(0, page)
        self._render_piles()

    def _last_page(self) -> None:
        plan = self._plan
        if plan is None:
            return
        self._page = max(
            0,
            (len(plan.piles) + self.PAGE_SIZE - 1) // self.PAGE_SIZE - 1,
        )
        self._render_piles()

    def _go_to_pile(self) -> None:
        plan = self._plan
        if plan is None:
            return
        try:
            pile_number = int(self.go_to_pile_var.get().replace(",", ""))
        except ValueError:
            return
        pile_number = min(len(plan.piles), max(1, pile_number))
        self._page = (pile_number - 1) // self.PAGE_SIZE
        self._render_piles()
        children = self.pile_tree.get_children()
        row = (pile_number - 1) % self.PAGE_SIZE
        if row < len(children):
            target = children[row]
            self.pile_tree.selection_set(target)
            self.pile_tree.see(target)

    def _render_piles(self) -> None:
        self.pile_tree.delete(*self.pile_tree.get_children())
        plan = self._plan
        if plan is None or not plan.piles:
            self.page_var.set("No piles")
            self.first_button.configure(state="disabled")
            self.prev_button.configure(state="disabled")
            self.next_button.configure(state="disabled")
            self.last_button.configure(state="disabled")
            return
        page_count = (len(plan.piles) + self.PAGE_SIZE - 1) // self.PAGE_SIZE
        self._page = min(page_count - 1, max(0, self._page))
        start = self._page * self.PAGE_SIZE
        for pile in plan.piles[start : start + self.PAGE_SIZE]:
            self.pile_tree.insert(
                "",
                "end",
                values=(
                    pile.pile_number,
                    pile.source_row,
                    f"{pile.left_loaded}/{pile.left_capacity}",
                    f"{pile.right_loaded}/{pile.right_capacity}",
                    pile.total_loaded,
                    pile.total_capacity,
                ),
            )
        self.page_var.set(
            f"Page {self._page + 1:,} of {page_count:,}  •  "
            f"{len(plan.piles):,} piles"
        )
        self.prev_button.configure(
            state="normal" if self._page > 0 else "disabled"
        )
        self.first_button.configure(
            state="normal" if self._page > 0 else "disabled"
        )
        self.next_button.configure(
            state="normal" if self._page + 1 < page_count else "disabled"
        )
        self.last_button.configure(
            state="normal" if self._page + 1 < page_count else "disabled"
        )


class AboutDialog(tk.Toplevel):
    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master)
        self.title("About CMMM Printer Studio")
        self.configure(background="#171C24")
        self.resizable(False, False)
        self.transient(master)
        body = tk.Frame(self, background="#171C24", padx=34, pady=28)
        body.pack()
        tk.Label(
            body,
            text="CMMM PRINTER STUDIO",
            background="#171C24",
            foreground="#54D8FF",
            font=("Segoe UI Semibold", 18),
        ).pack()
        tk.Label(
            body,
            text=f"Version {__version__}\n\nCreated by DanielAtias.",
            justify="center",
            background="#171C24",
            foreground="#E8EDF3",
            font=("Segoe UI", 11),
            pady=14,
        ).pack()
        tk.Button(
            body,
            text="Close",
            command=self.destroy,
            background="#FFD84A",
            foreground="#17130A",
            relief="flat",
            padx=24,
            pady=8,
            font=("Segoe UI Semibold", 10),
        ).pack(pady=(6, 0))
        self.bind("<Escape>", lambda _event: self.destroy())
        self.grab_set()
