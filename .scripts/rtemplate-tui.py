#!/usr/bin/env python3
"""TUI manager for the rtemplate text templates (Textual).

Lists templates from the same folder as rtemplate.py, previews the selected
one, and supports creating, editing, renaming, duplicating, deleting, and
copying the rendered template to the clipboard.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    Static,
    TextArea,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rtemplate import (  # noqa: E402
    DEFAULT_TEMPLATES_DIR,
    SETTINGS_FILE,
    VARIABLE,
    notify,
    read_template,
    render_template,
    templates_directory,
)

DEFAULT_DIR = DEFAULT_TEMPLATES_DIR


def resolve_template_path(directory: Path, raw: str) -> Path:
    """Resolve a user-entered relative template path safely under directory."""
    name = raw.strip()
    if not name:
        raise ValueError("Name cannot be empty.")
    if name.startswith("/") or "\\" in name or "\0" in name:
        raise ValueError("Use a relative path without backslashes.")
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." or part.startswith(".") for part in parts):
        raise ValueError("Invalid name.")
    root = directory.resolve()
    path = root.joinpath(*parts).resolve()
    if root not in path.parents:
        raise ValueError("Name escapes the templates folder.")
    return path


def relative_name(directory: Path, path: Path) -> str:
    return str(path.relative_to(directory.resolve()))


def display_path(path: Path) -> str:
    """Show paths under the home folder as ~/... instead of the user name."""
    home = Path.home().resolve()
    resolved = path.expanduser().resolve()
    if resolved == home:
        return "~"
    try:
        return "~/" + str(resolved.relative_to(home))
    except ValueError:
        return str(resolved)


def stored_path(path: Path) -> str:
    """Serialize paths under home as ~/... so settings contain no user name."""
    return display_path(path)


def read_text_preserving(path: Path) -> tuple[str, bool]:
    """(content, uses_crlf) for an editable template file."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        content = stream.read()
    return content, "\r\n" in content


def write_text_template(path: Path, content: str, crlf: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if crlf:
        content = content.replace("\r\n", "\n").replace("\n", "\r\n")
    with path.open("w", encoding="utf-8", newline="") as stream:
        stream.write(content)


def highlight_variables(content: str) -> Text:
    result = Text()
    position = 0
    for match in VARIABLE.finditer(content):
        result.append(content[position:match.start()])
        result.append(match.group(0), style="bold #e0af68")
        position = match.end()
    result.append(content[position:])
    return result


class EditorScreen(ModalScreen[tuple[str, str] | None]):
    """Create a new template or edit an existing one."""

    BINDINGS = [
        Binding("ctrl+s", "save", "Save"),
        Binding("escape", "cancel", "Cancel"),
        Binding("alt+d", "insert_date", "$DATE", priority=True),
        Binding("alt+t", "insert_time", "$TIME", priority=True),
        Binding("alt+n", "insert_datetime", "$DATETIME", priority=True),
        Binding("alt+c", "insert_clipboard", "$CLIPBOARD", priority=True),
    ]

    def __init__(
        self,
        directory: Path,
        path: Path | None,
        content: str = "",
        crlf: bool = False,
    ) -> None:
        super().__init__()
        self.directory = directory
        self.path = path
        self.original_crlf = crlf
        self.initial_content = content

    @property
    def editing(self) -> bool:
        return self.path is not None

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            title = (
                f"Edit {relative_name(self.directory, self.path)}"
                if self.editing
                else "New template"
            )
            yield Label(title, id="dialog-title")
            if not self.editing:
                yield Label("File name (subfolders with / are allowed)", classes="field-label")
                yield Input(placeholder="e.g. Inquiry", id="name-input")
            with Horizontal(id="var-row"):
                yield Label("Insert variable:", classes="field-label")
                yield Button("$DATE", id="var-date", classes="var-button", tooltip="Alt+D")
                yield Button("$TIME", id="var-time", classes="var-button", tooltip="Alt+T")
                yield Button("$DATETIME", id="var-datetime", classes="var-button", tooltip="Alt+N")
                yield Button("$CLIPBOARD", id="var-clipboard", classes="var-button", tooltip="Alt+C")
            yield TextArea(self.initial_content, id="content-area", show_line_numbers=True)
            yield Static(
                "Alt+D $DATE · Alt+T $TIME · Alt+N $DATETIME · Alt+C $CLIPBOARD",
                id="editor-hint",
            )
            yield Static("", id="dialog-error")
            with Horizontal(id="dialog-buttons"):
                yield Button("Save", variant="primary", id="save-button")
                yield Button("Cancel", id="cancel-button")

    def on_mount(self) -> None:
        if self.editing:
            self.query_one("#content-area", TextArea).focus()
        else:
            self.query_one("#name-input", Input).focus()

    def _error(self, message: str) -> None:
        self.query_one("#dialog-error", Static).update(message)

    def action_save(self) -> None:
        area = self.query_one("#content-area", TextArea)
        content = area.text
        if self.editing:
            assert self.path is not None
            try:
                write_text_template(self.path, content, self.original_crlf)
            except OSError as error:
                self._error(f"Could not save: {error}")
                return
            self.dismiss((relative_name(self.directory, self.path), content))
            return
        name_input = self.query_one("#name-input", Input)
        try:
            path = resolve_template_path(self.directory, name_input.value)
        except ValueError as error:
            self._error(str(error))
            return
        if path.exists():
            self._error("A template with that name already exists.")
            return
        try:
            write_text_template(path, content, False)
        except OSError as error:
            self._error(f"Could not save: {error}")
            return
        self.dismiss((relative_name(self.directory, path), content))

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _insert_variable(self, token: str) -> None:
        area = self.query_one("#content-area", TextArea)
        area.focus()
        area.insert(token)

    def action_insert_date(self) -> None:
        self._insert_variable("$DATE")

    def action_insert_time(self) -> None:
        self._insert_variable("$TIME")

    def action_insert_datetime(self) -> None:
        self._insert_variable("$DATETIME")

    def action_insert_clipboard(self) -> None:
        self._insert_variable("$CLIPBOARD")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save-button":
            self.action_save()
        elif event.button.id == "cancel-button":
            self.action_cancel()
        elif event.button.id == "var-date":
            self.action_insert_date()
        elif event.button.id == "var-time":
            self.action_insert_time()
        elif event.button.id == "var-datetime":
            self.action_insert_datetime()
        elif event.button.id == "var-clipboard":
            self.action_insert_clipboard()


class NamePromptScreen(ModalScreen[str | None]):
    """Ask for a new relative name (rename or duplicate)."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
    ]

    def __init__(
        self,
        title: str,
        label: str,
        value: str,
        directory: Path,
        allow_same: bool = False,
    ) -> None:
        super().__init__()
        self.modal_title = title
        self.field_label = label
        self.initial_value = value
        self.directory = directory
        self.allow_same = allow_same

    def compose(self) -> ComposeResult:
        with Vertical(id="small-dialog"):
            yield Label(self.modal_title, id="dialog-title")
            yield Label(self.field_label, classes="field-label")
            yield Input(value=self.initial_value, id="name-input")
            yield Static("", id="dialog-error")
            with Horizontal(id="dialog-buttons"):
                yield Button("OK", variant="primary", id="ok-button")
                yield Button("Cancel", id="cancel-button")

    def on_mount(self) -> None:
        entry = self.query_one("#name-input", Input)
        entry.focus()
        entry.action_select_all()

    def _submit(self) -> None:
        raw = self.query_one("#name-input", Input).value.strip()
        try:
            path = resolve_template_path(self.directory, raw)
        except ValueError as error:
            self.query_one("#dialog-error", Static).update(str(error))
            return
        name = relative_name(self.directory, path)
        if path.exists() and not (self.allow_same and name == self.initial_value.strip()):
            self.query_one("#dialog-error", Static).update(
                "A template with that name already exists."
            )
            return
        self.dismiss(name)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ok-button":
            self._submit()
        elif event.button.id == "cancel-button":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("y", "confirm", "Yes"),
        Binding("n,escape", "cancel", "No"),
    ]

    def __init__(self, title: str, message: str, confirm_label: str = "Delete") -> None:
        super().__init__()
        self.modal_title = title
        self.message = message
        self.confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(id="small-dialog"):
            yield Label(self.modal_title, id="dialog-title")
            yield Label(self.message, classes="field-label")
            with Horizontal(id="dialog-buttons"):
                yield Button(self.confirm_label, variant="error", id="confirm-button")
                yield Button("Cancel", id="cancel-button")

    def on_mount(self) -> None:
        self.query_one("#cancel-button", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "confirm-button":
            self.dismiss(True)
        elif event.button.id == "cancel-button":
            self.dismiss(False)

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class SettingsScreen(ModalScreen[Path | None]):
    """Change the templates folder (persisted in rtemplate settings)."""

    BINDINGS = [
        Binding("ctrl+s", "save", "Save"),
        Binding("escape", "cancel", "Cancel"),
    ]

    def __init__(self, current: Path) -> None:
        super().__init__()
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical(id="small-dialog"):
            yield Label("Settings", id="dialog-title")
            yield Label("Templates folder", classes="field-label")
            yield Input(value=display_path(self.current), id="dir-input")
            yield Label(
                f"Default: {display_path(DEFAULT_DIR)}",
                id="default-hint",
                classes="field-label",
            )
            yield Static("", id="dialog-error")
            with Horizontal(id="dialog-buttons"):
                yield Button("Save", variant="primary", id="save-button")
                yield Button("Use default", id="default-button")
                yield Button("Cancel", id="cancel-button")

    def on_mount(self) -> None:
        entry = self.query_one("#dir-input", Input)
        entry.focus()
        entry.action_select_all()

    def _error(self, message: str) -> None:
        self.query_one("#dialog-error", Static).update(message)

    def _save(self) -> None:
        raw = self.query_one("#dir-input", Input).value.strip()
        if not raw:
            raw = str(DEFAULT_DIR)
        path = Path(raw).expanduser()
        if not path.is_absolute():
            self._error("Use an absolute path (or ~/…).")
            return
        try:
            path = path.resolve()
            if path.exists() and not path.is_dir():
                self._error("That path is a file, not a folder.")
                return
            path.mkdir(parents=True, exist_ok=True)
            default_resolved = DEFAULT_DIR.expanduser().resolve()
            data = {
                "directory": None if path == default_resolved else stored_path(path)
            }
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_FILE.write_text(
                json.dumps(data, indent=2) + "\n", encoding="utf-8"
            )
        except OSError as error:
            self._error(f"Could not save settings: {error}")
            return
        self.dismiss(path)

    def action_save(self) -> None:
        self._save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save-button":
            self.action_save()
        elif event.button.id == "default-button":
            entry = self.query_one("#dir-input", Input)
            entry.value = display_path(DEFAULT_DIR)
            entry.focus()
            self._error("")
        elif event.button.id == "cancel-button":
            self.action_cancel()


class TemplateManager(App):
    """Manage text templates used by rtemplate."""

    TITLE = "rtemplate manager"
    SUB_TITLE = "Templates"
    CSS = """
    Screen { background: #171020; color: #ede3f5; }
    Header { background: #241a30; color: #ede3f5; }
    Footer { background: #241a30; color: #b4a3c4; }
    Footer > .footer--key { background: #362442; color: #cf5aff; }
    #body { height: 1fr; }
    #sidebar {
        width: 42%;
        height: 1fr;
        border: round #493455;
        background: #241a30;
        padding: 0;
    }
    #template-list { height: 1fr; background: #241a30; }
    #template-list > .datatable--header { background: #362442; color: #cf5aff; text-style: bold; }
    #template-list > .datatable--cursor { background: #4a2d5e; color: #ede3f5; }
    #template-list > .datatable--hover { background: #362442; }
    #empty-hint { height: auto; padding: 1 1; color: #b4a3c4; display: none; }
    #preview-pane {
        width: 1fr;
        height: 1fr;
        border: round #493455;
        background: #241a30;
    }
    #preview-title { height: auto; padding: 0 1; color: #cf5aff; text-style: bold; }
    #preview-meta { height: auto; padding: 0 1; color: #b4a3c4; }
    #preview-scroll { height: 1fr; background: #171020; margin: 1 0 0 0; }
    #preview-content { padding: 1 2; width: 1fr; height: auto; }
    #status { height: 1; padding: 0 1; color: #b4a3c4; background: #171020; }
    #status.error { color: #ff799d; }
    #status.success { color: #9ee3b0; }
    ModalScreen { align: center middle; background: #171020 70%; }
    #dialog {
        width: 82%;
        height: 88%;
        background: #241a30;
        border: round #cf5aff;
        padding: 1 2;
    }
    #small-dialog {
        width: 70%;
        height: auto;
        max-height: 70%;
        background: #241a30;
        border: round #cf5aff;
        padding: 1 2;
    }
    #default-hint { color: #776387; }
    #dialog-title { color: #cf5aff; text-style: bold; height: auto; padding: 0 0 1 0; }
    .field-label { color: #b4a3c4; height: auto; padding: 0 0 1 0; }
    #content-area { height: 1fr; margin: 0 0 1 0; background: #171020; border: round #493455; }
    #content-area:focus { border: round #cf5aff; }
    #var-row { height: auto; margin: 0 0 1 0; }
    #var-row .field-label { padding: 0 1 0 0; }
    .var-button {
        min-width: 0;
        height: 1;
        padding: 0 1;
        margin: 0 0 0 1;
        border: none;
        background: #362442;
        color: #e0af68;
    }
    .var-button:hover { background: #4a2d5e; color: #ede3f5; }
    #editor-hint { height: 1; color: #776387; }
    #dialog-error { height: 1; color: #ff799d; }
    #dialog-buttons { height: auto; align-horizontal: right; }
    #dialog-buttons Button { margin: 0 0 0 1; }
    Button { min-width: 12; }
    Input { background: #171020; color: #ede3f5; border: round #493455; }
    Input:focus { border: round #cf5aff; }
    """

    BINDINGS = [
        Binding("n", "new_template", "New"),
        Binding("e", "edit_template", "Edit"),
        Binding("enter", "edit_template", "Edit", show=False),
        Binding("r", "rename_template", "Rename"),
        Binding("d", "duplicate_template", "Duplicate"),
        Binding("x,delete", "delete_template", "Delete"),
        Binding("c", "copy_template", "Copy"),
        Binding("f5", "refresh_list", "Refresh"),
        Binding("s", "settings", "Settings"),
        Binding("q", "quit", "Quit"),
        Binding("j", "vim_down", show=False),
        Binding("k", "vim_up", show=False),
        Binding("g", "vim_top", show=False),
        Binding("G", "vim_bottom", show=False),
        Binding("ctrl+d", "vim_half_down", show=False),
        Binding("ctrl+u", "vim_half_up", show=False),
    ]

    def __init__(self, directory: Path) -> None:
        super().__init__()
        self.directory = directory
        self.templates: list[tuple[Path, str]] = []
        self.selected_name: str | None = None
        self.sub_title = display_path(directory)

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield DataTable(id="template-list", cursor_type="row")
                yield Static(
                    "No templates yet. Press n to create one.",
                    id="empty-hint",
                )
            with Vertical(id="preview-pane"):
                yield Static("", id="preview-title")
                yield Static("", id="preview-meta")
                with VerticalScroll(id="preview-scroll"):
                    yield Static("", id="preview-content")
        yield Static("", id="status")
        yield Footer()

    def get_system_commands(self, screen):
        # The Violet Night palette is fixed; drop Textual's "Theme" command.
        for command in super().get_system_commands(screen):
            if command.title != "Theme":
                yield command

    def on_mount(self) -> None:
        table = self.query_one("#template-list", DataTable)
        table.add_column("Template", key="name")
        table.add_column("Size", key="size")
        table.focus()
        self.load_templates()

    # ---- data / rendering ------------------------------------------------

    def load_templates(self, select: str | None = None) -> None:
        self.sub_title = display_path(self.directory)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            from rtemplate import list_templates

            self.templates = list_templates(self.directory)
        except OSError as error:
            self.templates = []
            self.show_status(f"Could not read templates: {error}", "error")
        table = self.query_one("#template-list", DataTable)
        table.clear()
        empty = self.query_one("#empty-hint", Static)
        if not self.templates:
            empty.display = True
            self.selected_name = None
            self.show_preview(None)
            return
        empty.display = False
        target = select if select is not None else self.selected_name
        selected_row = 0
        for index, (path, content) in enumerate(self.templates):
            name = relative_name(self.directory, path)
            size = f"{len(content.encode('utf-8'))} B"
            table.add_row(Text(name), Text(size, style="#b4a3c4"), key=name)
            if target == name:
                selected_row = index
        table.move_cursor(row=selected_row)
        self.selected_name = relative_name(self.directory, self.templates[selected_row][0])
        self.show_preview(self.selected_name)

    def selected_template(self) -> tuple[Path, str] | None:
        if self.selected_name is None:
            return None
        for path, content in self.templates:
            if relative_name(self.directory, path) == self.selected_name:
                return path, content
        return None

    def show_preview(self, name: str | None) -> None:
        title = self.query_one("#preview-title", Static)
        meta = self.query_one("#preview-meta", Static)
        content_view = self.query_one("#preview-content", Static)
        if name is None:
            title.update("No template selected")
            meta.update("")
            content_view.update(Text(""))
            return
        path = self.directory / name
        try:
            content = read_template(path)
        except (OSError, UnicodeError) as error:
            title.update(name)
            meta.update("")
            content_view.update(Text(f"Could not read template: {error}", style="#ff799d"))
            return
        lines = len(content.splitlines())
        size = len(content.encode("utf-8"))
        title.update(name)
        variables = sorted({m.group(0) for m in VARIABLE.finditer(content)})
        meta_text = f"{lines} line{'s' if lines != 1 else ''} · {size} B"
        if variables:
            meta_text += " · variables: " + " ".join(variables)
        meta.update(meta_text)
        if content:
            content_view.update(highlight_variables(content))
        else:
            content_view.update(Text("Empty template", style="italic #b4a3c4"))

    def show_status(self, message: str, kind: str = "") -> None:
        status = self.query_one("#status", Static)
        status.update(message)
        status.set_classes(kind)

    # ---- events ----------------------------------------------------------

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = event.row_key.value
        if key is None:
            return
        self.selected_name = str(key)
        self.show_preview(self.selected_name)

    # ---- actions ---------------------------------------------------------

    # ---- vim navigation in the template list ----------------------------

    def action_vim_down(self) -> None:
        self.query_one("#template-list", DataTable).action_cursor_down()

    def action_vim_up(self) -> None:
        self.query_one("#template-list", DataTable).action_cursor_up()

    def action_vim_top(self) -> None:
        if self.templates:
            self.query_one("#template-list", DataTable).move_cursor(row=0)

    def action_vim_bottom(self) -> None:
        if self.templates:
            self.query_one("#template-list", DataTable).move_cursor(
                row=len(self.templates) - 1
            )

    def action_vim_half_down(self) -> None:
        self.query_one("#template-list", DataTable).action_page_down()

    def action_vim_half_up(self) -> None:
        self.query_one("#template-list", DataTable).action_page_up()

    def action_settings(self) -> None:
        def finish(path: Path | None) -> None:
            if path is None:
                return
            self.directory = path
            self.selected_name = None
            self.load_templates()
            self.show_status(f"Templates folder: {display_path(path)}", "success")

        self.push_screen(SettingsScreen(self.directory), finish)

    def action_refresh_list(self) -> None:
        self.load_templates(select=self.selected_name)
        self.show_status("Refreshed.")

    def action_new_template(self) -> None:
        def finish(result: tuple[str, str] | None) -> None:
            if result is None:
                return
            name, _content = result
            self.load_templates(select=name)
            self.show_status(f"Created {name}.", "success")

        self.push_screen(EditorScreen(self.directory, None), finish)

    def action_edit_template(self) -> None:
        selected = self.selected_template()
        if selected is None:
            self.show_status("No template selected.", "error")
            return
        path, _content = selected
        try:
            content, crlf = read_text_preserving(path)
        except (OSError, UnicodeError) as error:
            self.show_status(f"Could not open template: {error}", "error")
            return
        name = relative_name(self.directory, path)

        def finish(result: tuple[str, str] | None) -> None:
            if result is None:
                return
            self.load_templates(select=name)
            self.show_status(f"Saved {name}.", "success")

        self.push_screen(EditorScreen(self.directory, path, content, crlf), finish)

    def action_rename_template(self) -> None:
        selected = self.selected_template()
        if selected is None:
            self.show_status("No template selected.", "error")
            return
        source = selected[0]
        current = relative_name(self.directory, source)

        def finish(raw: str | None) -> None:
            if raw is None or raw.strip() == current:
                return
            try:
                target = resolve_template_path(self.directory, raw)
                if target == source.resolve():
                    return
                if target.exists():
                    self.show_status(
                        f"Cannot rename: {relative_name(self.directory, target)} already exists.",
                        "error",
                    )
                    return
                source.rename(target)
            except (ValueError, OSError) as error:
                self.show_status(f"Rename failed: {error}", "error")
                return
            new_name = relative_name(self.directory, target)
            self.load_templates(select=new_name)
            self.show_status(f"Renamed to {new_name}.", "success")

        self.push_screen(
            NamePromptScreen(
                "Rename template",
                "New relative name",
                current,
                self.directory,
                allow_same=True,
            ),
            finish,
        )

    def action_duplicate_template(self) -> None:
        selected = self.selected_template()
        if selected is None:
            self.show_status("No template selected.", "error")
            return
        source = selected[0]
        current = relative_name(self.directory, source)
        source_rel = Path(current)
        suggested = f"{source_rel.stem} copy{source_rel.suffix}"
        if str(source_rel.parent) not in ("", "."):
            suggested = f"{source_rel.parent}/{suggested}"

        def finish(raw: str | None) -> None:
            if raw is None:
                return
            try:
                target = resolve_template_path(self.directory, raw)
                if target.exists():
                    self.show_status(
                        f"Cannot duplicate: {relative_name(self.directory, target)} already exists.",
                        "error",
                    )
                    return
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            except (ValueError, OSError) as error:
                self.show_status(f"Duplicate failed: {error}", "error")
                return
            new_name = relative_name(self.directory, target)
            self.load_templates(select=new_name)
            self.show_status(f"Duplicated as {new_name}.", "success")

        self.push_screen(
            NamePromptScreen(
                "Duplicate template", "New relative name", suggested, self.directory
            ),
            finish,
        )

    def action_delete_template(self) -> None:
        selected = self.selected_template()
        if selected is None:
            self.show_status("No template selected.", "error")
            return
        path = selected[0]
        name = relative_name(self.directory, path)

        def finish(confirmed: bool | None) -> None:
            if not confirmed:
                return
            try:
                path.unlink()
                parent = path.parent
                root = self.directory.resolve()
                while parent.resolve() != root and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
            except OSError as error:
                self.show_status(f"Delete failed: {error}", "error")
                return
            self.load_templates()
            self.show_status(f"Deleted {name}.", "success")

        self.push_screen(
            ConfirmScreen("Delete template", f"Delete “{name}” permanently?"),
            finish,
        )

    def action_copy_template(self) -> None:
        selected = self.selected_template()
        if selected is None:
            self.show_status("No template selected.", "error")
            return
        path, content = selected
        name = relative_name(self.directory, path)
        try:
            clipboard = subprocess.run(
                ["wl-paste", "--type", "text", "--no-newline"],
                capture_output=True,
                timeout=3,
                check=False,
            )
            snapshot = (
                clipboard.stdout.decode("utf-8", errors="replace")
                if clipboard.returncode == 0
                else ""
            )
            processed = render_template(content, snapshot)
            subprocess.run(
                ["wl-copy", "--type", "text/plain;charset=utf-8"],
                input=processed.encode(),
                timeout=5,
                check=True,
            )
            body = f"{name} · via system clipboard" if "$CLIPBOARD" in content else name
            try:
                notify("Template copied", body)
            except OSError:
                pass
        except (OSError, subprocess.SubprocessError) as error:
            self.show_status(f"Copy failed: {error}", "error")
            return
        self.show_status(f"Copied {name} to clipboard.", "success")


def main() -> None:
    parser = argparse.ArgumentParser(description="TUI manager for rtemplate templates.")
    parser.add_argument(
        "--dir",
        type=Path,
        default=None,
        help=f"templates folder for this run (default: saved setting, or {DEFAULT_DIR})",
    )
    args = parser.parse_args()
    directory = (
        args.dir.expanduser() if args.dir is not None else templates_directory()
    )
    TemplateManager(directory).run()


if __name__ == "__main__":
    main()
