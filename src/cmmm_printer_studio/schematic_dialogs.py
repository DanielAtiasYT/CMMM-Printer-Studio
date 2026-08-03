from __future__ import annotations

import tkinter as tk
from collections.abc import Callable, Sequence
from tkinter import messagebox, ttk

from .canvas_view import SelectionClipboard
from .schematics import (
    Schematic,
    SchematicValidationError,
    normalize_schematic_name,
)


BG = "#171C24"
PANEL = "#252D38"
TEXT = "#E8EDF3"
MUTED = "#98A6B5"
CYAN = "#54D8FF"
YELLOW = "#FFD84A"
GREEN = "#79E39B"

SaveCallback = Callable[[str, bool], tuple[Schematic, ...] | None]
CopyCallback = Callable[[Schematic], None]


def _center_over(dialog: tk.Toplevel, master: tk.Misc) -> None:
    dialog.update_idletasks()
    width = dialog.winfo_width()
    height = dialog.winfo_height()
    master.update_idletasks()
    left = master.winfo_rootx() + max(0, (master.winfo_width() - width) // 2)
    top = master.winfo_rooty() + max(0, (master.winfo_height() - height) // 2)
    dialog.geometry(f"+{left}+{top}")


class SchematicNameDialog(tk.Toplevel):
    """Small styled prompt used when naming a saved selection clipboard."""

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master)
        self.result: str | None = None
        self.title("Name schematic")
        self.configure(background=BG)
        self.geometry("460x205")
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        body = tk.Frame(self, background=BG, padx=24, pady=20)
        body.pack(fill="both", expand=True)
        tk.Label(
            body,
            text="NAME THIS SCHEMATIC",
            background=BG,
            foreground=CYAN,
            font=("Segoe UI Semibold", 14),
        ).pack(anchor="w")
        tk.Label(
            body,
            text="Use a name that will be easy to find later.",
            background=BG,
            foreground=MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(3, 10))

        self.name_var = tk.StringVar()
        self.name_entry = tk.Entry(
            body,
            textvariable=self.name_var,
            background="#0E141B",
            foreground=TEXT,
            insertbackground="#FFFFFF",
            selectbackground="#34566B",
            relief="flat",
            font=("Segoe UI", 11),
        )
        self.name_entry.pack(fill="x", ipady=7)

        buttons = tk.Frame(body, background=BG)
        buttons.pack(fill="x", pady=(16, 0))
        tk.Button(
            buttons,
            text="Cancel",
            command=self.destroy,
            background="#303A47",
            foreground="#FFFFFF",
            activebackground="#3B4858",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=18,
            pady=7,
            font=("Segoe UI Semibold", 9),
        ).pack(side="left")
        tk.Button(
            buttons,
            text="SAVE SCHEMATIC",
            command=self._accept,
            background=YELLOW,
            foreground="#17130A",
            activebackground="#FFE36F",
            activeforeground="#17130A",
            relief="flat",
            padx=18,
            pady=7,
            font=("Segoe UI Semibold", 9),
        ).pack(side="right")

        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Return>", lambda _event: self._accept())
        self.grab_set()
        _center_over(self, master)
        self.name_entry.focus_set()

    def _accept(self) -> None:
        try:
            self.result = normalize_schematic_name(self.name_var.get())
        except SchematicValidationError as error:
            messagebox.showerror("Invalid schematic name", str(error), parent=self)
            self.name_entry.focus_set()
            return
        self.destroy()

    @classmethod
    def ask(cls, master: tk.Misc) -> str | None:
        dialog = cls(master)
        master.wait_window(dialog)
        return dialog.result


class SchematicsDialog(tk.Toplevel):
    """Scrollable global library for saving and restoring selection clips."""

    def __init__(
        self,
        master: tk.Misc,
        schematics: Sequence[Schematic],
        *,
        clipboard: SelectionClipboard | None,
        can_save: bool,
        on_save: SaveCallback,
        on_copy: CopyCallback,
    ) -> None:
        super().__init__(master)
        self.title("Schematics — CMMM Printer Studio")
        self.configure(background=BG)
        self.geometry("680x540")
        self.minsize(560, 470)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self._schematics: tuple[Schematic, ...] = ()
        self._row_schematics: dict[str, Schematic] = {}
        self._on_save = on_save
        self._on_copy = on_copy

        outer = tk.Frame(self, background=BG, padx=20, pady=16)
        outer.pack(fill="both", expand=True)
        tk.Label(
            outer,
            text="SCHEMATICS",
            background=BG,
            foreground=CYAN,
            font=("Segoe UI Semibold", 16),
        ).pack(anchor="w")
        tk.Label(
            outer,
            text="Save reusable selections here, then copy them back whenever you need them.",
            background=BG,
            foreground=MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(2, 12))

        clipboard_card = tk.Frame(
            outer,
            background=PANEL,
            padx=14,
            pady=11,
        )
        clipboard_card.pack(fill="x")
        clipboard_info = tk.Frame(clipboard_card, background=PANEL)
        clipboard_info.pack(side="left", fill="x", expand=True)
        tk.Label(
            clipboard_info,
            text="CURRENT SELECTION CLIPBOARD",
            background=PANEL,
            foreground=MUTED,
            font=("Segoe UI Semibold", 8),
        ).pack(anchor="w")
        if clipboard is None or not clipboard.pixels:
            clipboard_summary = "No copied blocks"
        else:
            clipboard_summary = (
                f"{clipboard.width:,} × {clipboard.height:,}  •  "
                f"{len(clipboard.pixels):,} blocks"
            )
        tk.Label(
            clipboard_info,
            text=clipboard_summary,
            background=PANEL,
            foreground=TEXT,
            font=("Segoe UI Semibold", 11),
        ).pack(anchor="w", pady=(2, 0))

        save_button_background = YELLOW if can_save else "#303A47"
        self.save_clipboard_button = tk.Button(
            clipboard_card,
            text="SAVE CURRENT CLIPBOARD",
            command=self._save_current,
            background=save_button_background,
            foreground="#17130A",
            activebackground="#FFE36F",
            activeforeground="#17130A",
            disabledforeground="#98A6B5",
            relief="flat",
            borderwidth=0,
            padx=14,
            pady=8,
            font=("Segoe UI Semibold", 9),
            state="normal" if can_save else "disabled",
        )
        self.save_clipboard_button.pack(side="right", padx=(12, 0))

        if can_save:
            save_hint = "Ready to save this clipboard."
        elif clipboard is not None and clipboard.pixels:
            save_hint = "Switch to Selector [2] to save the clipboard."
        else:
            save_hint = "In Selector [2], copy a nonempty selection before saving."
        self.save_hint_var = tk.StringVar(value=save_hint)
        tk.Label(
            outer,
            textvariable=self.save_hint_var,
            background=BG,
            foreground=GREEN if can_save else MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(5, 11))

        library_header = tk.Frame(outer, background=BG)
        library_header.pack(fill="x", pady=(0, 5))
        tk.Label(
            library_header,
            text="SAVED SCHEMATICS",
            background=BG,
            foreground=CYAN,
            font=("Segoe UI Semibold", 10),
        ).pack(side="left")
        self.library_count_var = tk.StringVar()
        tk.Label(
            library_header,
            textvariable=self.library_count_var,
            background=BG,
            foreground=MUTED,
            font=("Segoe UI", 9),
        ).pack(side="right")

        library_frame = tk.Frame(outer, background=PANEL)
        library_frame.pack(fill="both", expand=True)
        columns = ("name", "size", "blocks")
        self.schematic_tree = ttk.Treeview(
            library_frame,
            columns=columns,
            show="headings",
            selectmode="browse",
            style="Studio.Treeview",
            height=6,
        )
        self.schematic_tree.heading("name", text="Name")
        self.schematic_tree.heading("size", text="Size")
        self.schematic_tree.heading("blocks", text="Blocks")
        self.schematic_tree.column("name", width=300, minwidth=160, stretch=True)
        self.schematic_tree.column("size", width=120, minwidth=90, anchor="center")
        self.schematic_tree.column(
            "blocks", width=100, minwidth=75, anchor="e", stretch=False
        )
        self.schematic_scrollbar = ttk.Scrollbar(
            library_frame,
            orient="vertical",
            command=self.schematic_tree.yview,
        )
        self.schematic_tree.configure(
            yscrollcommand=self.schematic_scrollbar.set
        )
        self.schematic_tree.pack(side="left", fill="both", expand=True)
        self.schematic_scrollbar.pack(side="right", fill="y")
        self.schematic_tree.bind("<<TreeviewSelect>>", self._selection_changed)
        self.schematic_tree.bind("<Double-1>", self._copy_selected_event)
        self.schematic_tree.bind("<Return>", self._copy_selected_event)
        self.schematic_tree.bind("<KP_Enter>", self._copy_selected_event)

        self.empty_var = tk.StringVar()
        tk.Label(
            outer,
            textvariable=self.empty_var,
            background=BG,
            foreground=MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(5, 0))

        buttons = tk.Frame(outer, background=BG)
        buttons.pack(fill="x", pady=(12, 0))
        self.close_button = tk.Button(
            buttons,
            text="Close",
            command=self.destroy,
            background="#303A47",
            foreground="#FFFFFF",
            activebackground="#3B4858",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=20,
            pady=8,
            font=("Segoe UI Semibold", 9),
        )
        self.close_button.pack(side="left")
        self.copy_button = tk.Button(
            buttons,
            text="COPY TO CLIPBOARD",
            command=self._copy_selected,
            background=CYAN,
            foreground="#10212A",
            activebackground="#72E3FF",
            activeforeground="#10212A",
            disabledforeground="#687582",
            relief="flat",
            padx=20,
            pady=8,
            font=("Segoe UI Semibold", 9),
            state="disabled",
        )
        self.copy_button.pack(side="right")

        self.set_schematics(schematics)
        self.bind("<Escape>", lambda _event: self.destroy())
        self.grab_set()
        _center_over(self, master)
        self.schematic_tree.focus_set()

    @property
    def schematics(self) -> tuple[Schematic, ...]:
        return self._schematics

    def set_schematics(
        self,
        schematics: Sequence[Schematic],
        *,
        select_name: str | None = None,
    ) -> None:
        self._schematics = tuple(
            sorted(schematics, key=lambda item: (item.name.casefold(), item.name))
        )
        self._row_schematics.clear()
        for item in self.schematic_tree.get_children():
            self.schematic_tree.delete(item)
        selected_row: str | None = None
        for index, schematic in enumerate(self._schematics):
            row = f"schematic-{index}"
            self._row_schematics[row] = schematic
            self.schematic_tree.insert(
                "",
                "end",
                iid=row,
                values=(
                    schematic.name,
                    f"{schematic.width:,} × {schematic.height:,}",
                    f"{schematic.block_count:,}",
                ),
            )
            if select_name is not None and schematic.name.casefold() == select_name.casefold():
                selected_row = row

        count = len(self._schematics)
        self.library_count_var.set(
            f"{count:,} saved" if count != 1 else "1 saved"
        )
        self.empty_var.set(
            "No schematics saved yet."
            if not self._schematics
            else "Double-click a row or use Copy to clipboard."
        )
        if selected_row is not None:
            self.schematic_tree.selection_set(selected_row)
            self.schematic_tree.focus(selected_row)
            self.schematic_tree.see(selected_row)
        self._selection_changed()

    def _save_current(self) -> None:
        try:
            if self.grab_current() is self:
                self.grab_release()
        except tk.TclError:
            pass
        try:
            name = SchematicNameDialog.ask(self)
        finally:
            if self.winfo_exists():
                self.grab_set()
                self.lift()
        if name is None or not self.winfo_exists():
            return

        matching = next(
            (
                item
                for item in self._schematics
                if item.name.casefold() == name.casefold()
            ),
            None,
        )
        replace_existing = False
        if matching is not None:
            replace_existing = messagebox.askyesno(
                "Replace saved schematic?",
                f'A schematic named "{matching.name}" already exists.\n\nReplace it?',
                parent=self,
            )
            if not replace_existing:
                return

        updated = self._on_save(name, replace_existing)
        if updated is None or not self.winfo_exists():
            return
        self.set_schematics(updated, select_name=name)
        self.save_hint_var.set(f'Saved "{name}".')

    def _selection_changed(self, _event: tk.Event | None = None) -> None:
        selected = self.schematic_tree.selection()
        self.copy_button.configure(
            state="normal" if selected and selected[0] in self._row_schematics else "disabled"
        )

    def _copy_selected_event(self, _event: tk.Event) -> str | None:
        if not self.schematic_tree.selection():
            return None
        self._copy_selected()
        return "break"

    def _copy_selected(self) -> None:
        selected = self.schematic_tree.selection()
        if not selected:
            return
        schematic = self._row_schematics.get(selected[0])
        if schematic is None:
            return
        self._on_copy(schematic)
        if self.winfo_exists():
            self.destroy()

    @classmethod
    def show(
        cls,
        master: tk.Misc,
        schematics: Sequence[Schematic],
        *,
        clipboard: SelectionClipboard | None,
        can_save: bool,
        on_save: SaveCallback,
        on_copy: CopyCallback,
    ) -> None:
        dialog = cls(
            master,
            schematics,
            clipboard=clipboard,
            can_save=can_save,
            on_save=on_save,
            on_copy=on_copy,
        )
        master.wait_window(dialog)


__all__ = ["SchematicNameDialog", "SchematicsDialog"]
