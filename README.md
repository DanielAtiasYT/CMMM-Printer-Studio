# CMMM Printer Studio

CMMM Printer Studio turns pixel drawings into complete, importable Cell Machine
Mystic Mod printer levels. Draw on an effectively unlimited grid, choose the
blank reset spacing, inspect the exact printer plan, and copy the generated CMMM
level code.

Created by DanielAtias.

> **Beta / work in progress:** the app is usable now, but large-printer
> performance, import reliability, and interface details are still being
> improved.

## Download

Download the newest ready-to-run Windows package from
[GitHub Releases](../../releases/latest). Extract the ZIP, then launch
`CMMM Printer Studio.exe`. The complete source code is available in this
repository for anyone who wants to inspect or build it.

## Highlights

- Effectively unlimited sparse drawing canvas with smooth pan and zoom
- Pen and rectangular Selector tools with Copy, Paste, Move, and Delete
- Live held-piece rotation with `Q` / `E` and edge-hinged flips with
  `Shift+Q` / `Shift+E`, including armed Move, Paste, and text previews without
  rewriting the stored selection clipboard
- `Ctrl+T` multiline text tool with live block preview and instant Selector paste
- Four deterministic block fonts: Original Printer 5×6 with verified historical
  glyphs plus explicit A–Z, a–z, and 0–9 additions,
  Classic 5×7, Compact 3×5, and Bold 5×7
- WASD movement with faster Ctrl+WASD movement
- Solid yellow drawing outline and solid green reset outline
- Compact normal sidebar showing only the printer size
- Optional **Information for nerds.** window with exact planning and pile data
- Project save/load using the `.cmmmps` format
- Background generation with progress and cancellation
- One-click clipboard copy and level-code export
- A clear warning when a machine exceeds the recommended `1000 × 1000` map
  size, with the exact choices:
  - **Try something smaller?**
  - **I paid for the entire map!**

The large-map choice does not silently shrink or clamp the drawing. Extremely
large levels can still be slow or impossible for CMMM to import, depending on
the generated dimensions and the available memory.

## Start from source

Python 3.11 or newer with Tkinter is required. On Windows, double-click:

`RUN CMMM PRINTER STUDIO.bat`

The launcher uses `.venv\Scripts\pythonw.exe` when a local virtual environment
exists. Otherwise, it uses `pythonw.exe` or the Windows Python launcher already
installed on the computer.

To create a local virtual environment:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

The app has no required third-party runtime packages.

## Basic workflow

1. Select **Pen** with `1` and paint the desired pixels, or press `Ctrl+T` to
   prepare block text.
2. Set **Blank reset blocks** in the right panel.
3. Check the yellow drawing outline and green reset outline.
4. Select **Generate printer** or press `Ctrl+Enter`.
5. If the machine exceeds `1000 × 1000`, choose whether to revise it or
   deliberately continue at full size.
6. Select **Copy code**, then import it through CMMM's level-import screen.
7. Save the drawing as a `.cmmmps` project if it should remain editable.

Generated code becomes unavailable after the drawing or reset setting changes,
preventing an older machine from being copied by mistake. Generate again to
refresh it.

## Canvas controls

| Action | Control |
| --- | --- |
| Pen / Selector | `1` / `2` |
| Draw with Pen | Left-drag |
| Erase with Pen | Right-drag |
| Select an area | Drag with Selector |
| Copy / Paste / Move / Delete | Selection toolbar |
| Rotate selected or currently held piece 90° left / right | `Q` / `E` |
| Flip selected or currently held piece around its left / right edge | `Shift+Q` / `Shift+E` |
| Type block text | `Ctrl+T` |
| Move view | `W` / `A` / `S` / `D` |
| Move view faster | `Ctrl` + `W` / `A` / `S` / `D` |
| Pan | Middle-drag or hold `Space` |
| Zoom beneath pointer | Mouse wheel |
| Move keyboard cursor | Arrow keys |
| Draw at keyboard cursor | `Enter` |
| Erase at keyboard cursor | `Delete` or `Backspace` |
| Fit drawing | `F` |
| Undo / Redo | `Ctrl+Z` / `Ctrl+Y` |
| New / Open | `Ctrl+N` / `Ctrl+O` |
| Save editable project | **Save Project** button |
| Zoom in / out | `Ctrl++` / `Ctrl+-` |
| Generate printer | `Ctrl+Enter` |

`Ctrl+S` is the fast downward movement command from Ctrl+WASD. Use the
always-visible **Save Project** button to save.

## Settings

- **Output format:** `V3` is the proven default.
- **Switching to Pen:** clear the selection by default, or preserve it invisibly
  until returning to Selector.
- **Movement:** adjust the normal WASD distance and Ctrl speed multiplier.
- **Text:** choose Original Printer 5×6 (the default, with verified historical
  glyphs and complete A–Z, a–z, and 0–9 support), Classic 5×7, Compact 3×5, or
  Bold 5×7, plus the blank-block spacing between letters, typed spaces, and
  lines.

## Text workflow

1. Press `Ctrl+T` and type one or more lines.
2. The preview shows the exact block dimensions and block count.
3. Use **Text Settings…** to open the Text tab in Settings. If this Settings
   window was opened from Text, `Ctrl+Z` returns to the same preserved draft.
   Normal Settings does not use that special navigation.
4. Select **Copy to Selector & Place**. The app switches to Selector and arms
   the text as an internal paste preview.
5. While the text is held, use `Q` / `E` or `Shift+Q` / `Shift+E` to transform
   that live preview without changing the stored clipboard.
6. Click a destination on the canvas. Only this placement changes the drawing
   and adds a normal, undoable **Paste selection** command.

Font and spacing controls live only in Settings. Cancelling the Text window
does not replace the current selection clipboard or change the drawing.

## Files

- `.cmmmps` — editable drawing, reset setting, and saved view
- `.cmmmprinter` — older editable project format that can still be opened
- `.txt` — generated CMMM level code

Project saves are written atomically to reduce the chance of a partial file.
Generated level code is intentionally regenerated from the current drawing
rather than treated as project source data.

## Build the Windows application

PyInstaller and Pillow are build-time tools only. Install them in the local
virtual environment, generate the icon, and build the supplied specification:

```powershell
.\.venv\Scripts\python.exe -m pip install PyInstaller Pillow
.\.venv\Scripts\python.exe .\tools\generate_icon.py
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean ".\CMMM Printer Studio.spec"
```

The packaged application will be created at:

`dist\CMMM Printer Studio\CMMM Printer Studio.exe`

The build uses a windowed one-directory layout for predictable startup and
straightforward troubleshooting. The executable includes the application icon
and Windows version information.

## Run the tests

From the project directory:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The tests cover the drawing model, printer generation, project files, settings,
text tools, selection behavior, and UI smoke paths.

## Troubleshooting

- If the launcher says Python is missing, install Python 3.11 or newer and
  enable the option that adds Python to `PATH`.
- If Tkinter is missing from a custom Python distribution, install a standard
  Windows Python build that includes Tcl/Tk.
- If CMMM rejects a generated level, reduce the drawing dimensions or reset
  spacing and generate again.
- If an enormous design takes too long to generate, cancel it from the app;
  the drawing remains intact.

## License and disclaimer

CMMM Printer Studio is open-source software released under the
[MIT License](LICENSE).

This is an independent community tool. It is not affiliated with or endorsed
by Cell Machine Mystic Mod or its developers. CMMM and related names belong to
their respective owners.

## Creator

Created by DanielAtias.
