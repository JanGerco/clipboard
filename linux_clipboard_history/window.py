"""The popup window: search bar, scrollable cards, keyboard navigation."""

from __future__ import annotations

import time
from datetime import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango  # noqa: E402

from .store import Item  # noqa: E402


def _relative_time(timestamp: float) -> str:
    delta = max(0.0, time.time() - timestamp)
    if delta < 45:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)} min ago"
    if delta < 86400:
        return f"{int(delta // 3600)} h ago"
    if delta < 172800:
        return "yesterday"
    if delta < 604800:
        return f"{int(delta // 86400)} d ago"
    return datetime.fromtimestamp(timestamp).strftime("%d %b")


def _human_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


class PopupWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app)
        self.app = app
        self._items: list[Item] = []
        self._rows: list[Gtk.ListBoxRow] = []
        self._shown_at = 0.0
        self._search_source = 0

        self.set_title("Clipboard History")
        self.set_decorated(False)
        self.set_resizable(True)
        self.set_default_size(460, 600)
        self.add_css_class("clipboard-popup")

        self._build_ui()

        self.connect("close-request", self._on_close_request)
        self.connect("notify::is-active", self._on_active_changed)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key_pressed)
        self.add_controller(keys)

    # --------------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        shell.add_css_class("popup-shell")
        self.set_content(shell)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("popup-header")

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Search clipboard\u2026")
        self.search.set_hexpand(True)
        self.search.set_max_width_chars(40)
        self.search.connect("search-changed", self._on_search_changed)
        header.append(self.search)

        self.pause_label = Gtk.Label(label="Paused")
        self.pause_label.add_css_class("pause-badge")
        self.pause_label.set_visible(False)
        header.append(self.pause_label)

        self.pause_button = Gtk.Button(
            icon_name="media-playback-pause-symbolic",
            tooltip_text="Pause clipboard capture",
        )
        self.pause_button.add_css_class("flat")
        self.pause_button.connect("clicked", lambda *_: self.app.toggle_paused())
        header.append(self.pause_button)

        self.clear_button = Gtk.Button(
            icon_name="edit-clear-all-symbolic",
            tooltip_text="Clear unpinned items",
        )
        self.clear_button.add_css_class("flat")
        self.clear_button.connect("clicked", lambda *_: self.app.clear_history())
        header.append(self.clear_button)

        shell.append(header)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        shell.append(self.stack)

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_vexpand(True)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_activate_on_single_click(True)
        self.listbox.add_css_class("history-list")
        self.listbox.connect("row-activated", self._on_row_activated)
        self.scroller.set_child(self.listbox)
        self.stack.add_named(self.scroller, "list")

        empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        empty.set_valign(Gtk.Align.CENTER)
        empty.set_halign(Gtk.Align.CENTER)
        empty.add_css_class("empty-state")
        icon = Gtk.Image.new_from_icon_name("edit-paste-symbolic")
        icon.set_pixel_size(44)
        icon.set_opacity(0.45)
        empty.append(icon)
        self.empty_label = Gtk.Label(label="Nothing copied yet")
        self.empty_label.add_css_class("empty-title")
        empty.append(self.empty_label)
        hint = Gtk.Label(label="Copy some text or an image to get started")
        hint.add_css_class("dim-label")
        hint.add_css_class("caption")
        empty.append(hint)
        self.stack.add_named(empty, "empty")
        self.stack.set_visible_child_name("empty")

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer.add_css_class("popup-footer")
        self.count_label = Gtk.Label(label="")
        self.count_label.set_xalign(0.0)
        self.count_label.set_hexpand(True)
        self.count_label.add_css_class("dim-label")
        self.count_label.add_css_class("caption")
        footer.append(self.count_label)
        shortcuts = Gtk.Label(
            label="\u2191\u2193 select \u00b7 Enter paste \u00b7 Del delete \u00b7 Esc close"
        )
        shortcuts.add_css_class("dim-label")
        shortcuts.add_css_class("caption")
        footer.append(shortcuts)
        shell.append(footer)

    # -------------------------------------------------------------- lifecycle

    def show_popup(self) -> None:
        self.search.set_text("")
        # set_text() schedules a debounced reload; we reload synchronously and
        # cancel it so it cannot reset a selection the user just made.
        if self._search_source:
            GLib.source_remove(self._search_source)
            self._search_source = 0
        self.reload()
        self._shown_at = time.monotonic()
        self.present()
        self.search.grab_focus()
        if self._rows:
            self.listbox.select_row(self._rows[0])
            self.scroller.get_vadjustment().set_value(0)
        GLib.timeout_add(90, self._ensure_focus)

    def hide_popup(self) -> None:
        if self.get_visible():
            self.set_visible(False)

    def toggle(self) -> None:
        if self.get_visible():
            self.hide_popup()
        else:
            self.show_popup()

    def _ensure_focus(self) -> bool:
        if self.get_visible() and not self.is_active():
            self.present()
            self.search.grab_focus()
        return False

    def _on_close_request(self, *_args) -> bool:
        self.hide_popup()
        return True

    def _on_active_changed(self, *_args) -> None:
        if not self.get_visible() or self.is_active():
            return
        if not self.app.config.get("close_on_focus_loss", True):
            return
        if time.monotonic() - self._shown_at < 0.35:
            return
        self.hide_popup()

    # ------------------------------------------------------------------ model

    def reload(self, preserve_id: int | None = None) -> None:
        query = self.search.get_text().strip()
        self._items = self.app.store.items(query)

        while (child := self.listbox.get_first_child()) is not None:
            self.listbox.remove(child)

        self._rows = []
        for item in self._items:
            row = self._make_row(item)
            self.listbox.append(row)
            self._rows.append(row)

        has_items = bool(self._items)
        self.stack.set_visible_child_name("list" if has_items else "empty")
        if not has_items:
            self.empty_label.set_text("No matches" if query else "Nothing copied yet")

        if has_items:
            index = 0
            if preserve_id is not None:
                for i, item in enumerate(self._items):
                    if item.id == preserve_id:
                        index = i
                        break
            self.listbox.select_row(self._rows[index])
            if preserve_id is None:
                self.scroller.get_vadjustment().set_value(0)
        else:
            self.listbox.unselect_all()

        pinned = sum(1 for item in self._items if item.pinned)
        if not has_items:
            self.count_label.set_text("")
        elif pinned:
            self.count_label.set_text(
                f"{len(self._items)} items \u00b7 {pinned} pinned"
            )
        else:
            self.count_label.set_text(f"{len(self._items)} items")

    def _make_row(self, item: Item) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.item = item  # type: ignore[attr-defined]
        row.set_activatable(True)
        row.set_selectable(True)

        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        card.add_css_class("item-card")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        content.set_hexpand(True)

        if item.is_image:
            image_path = item.thumb_path or item.image_path
            if image_path:
                picture = Gtk.Picture.new_for_filename(image_path)
                picture.set_content_fit(Gtk.ContentFit.CONTAIN)
                picture.set_can_shrink(True)
                picture.set_size_request(-1, 104)
                picture.add_css_class("thumb")
                content.append(picture)
            meta_text = f"Image \u00b7 {_human_size(item.size_bytes)} \u00b7 {_relative_time(item.created_at)}"
        else:
            label = Gtk.Label(label=item.preview_text())
            label.set_wrap(True)
            label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            label.set_lines(4)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_xalign(0.0)
            label.set_valign(Gtk.Align.START)
            label.add_css_class("preview")
            content.append(label)
            meta_text = _relative_time(item.created_at)

        meta = Gtk.Label(label=meta_text)
        meta.set_xalign(0.0)
        meta.add_css_class("meta")
        meta.add_css_class("dim-label")
        content.append(meta)
        card.append(content)

        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        actions.set_valign(Gtk.Align.START)

        pin = Gtk.ToggleButton()
        pin.set_active(item.pinned)
        pin.set_icon_name("starred-symbolic" if item.pinned else "non-starred-symbolic")
        pin.set_tooltip_text("Unpin" if item.pinned else "Pin (keep when clearing)")
        pin.add_css_class("flat")
        pin.add_css_class("pin-button")
        pin.connect("toggled", self._on_pin_toggled, item)
        actions.append(pin)

        copy_button = Gtk.Button()
        copy_button.add_css_class("flat")
        copy_button.add_css_class("copy-button")
        copy_button.set_tooltip_text("Copy to clipboard and keep this list open")
        copy_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        copy_icon = Gtk.Image.new_from_icon_name("edit-copy-symbolic")
        copy_label = Gtk.Label(label="Copy")
        copy_content.append(copy_icon)
        copy_content.append(copy_label)
        copy_button.set_child(copy_content)
        copy_button.connect("clicked", self._on_copy_clicked, item)
        copy_button.icon_widget = copy_icon  # type: ignore[attr-defined]
        copy_button.label_widget = copy_label  # type: ignore[attr-defined]
        actions.append(copy_button)
        row.copy_button = copy_button  # type: ignore[attr-defined]

        delete = Gtk.Button(
            icon_name="user-trash-symbolic", tooltip_text="Delete item"
        )
        delete.add_css_class("flat")
        delete.add_css_class("delete-button")
        delete.connect("clicked", self._on_delete_clicked, item)
        actions.append(delete)

        card.append(actions)
        row.set_child(card)
        return row

    # ----------------------------------------------------------------- events

    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        if self._search_source:
            GLib.source_remove(self._search_source)
        self._search_source = GLib.timeout_add(110, self._search_now)

    def _search_now(self) -> bool:
        self._search_source = 0
        self.reload()
        if self._rows:
            self.listbox.select_row(self._rows[0])
        return False

    def _on_row_activated(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        item = getattr(row, "item", None)
        if item is not None:
            self.app.activate_item(item)

    def _on_copy_clicked(self, _button: Gtk.Button, item: Item) -> None:
        if not self.app.copy_item(item):
            return
        # The item is now the most recent row; select it and show the top.
        self.reload(preserve_id=item.id)
        if self._rows:
            top = self._rows[0]
            self.listbox.select_row(top)
            self.scroller.get_vadjustment().set_value(0)
            self._flash_copied(top)

    def _flash_copied(self, row: Gtk.ListBoxRow) -> None:
        button = getattr(row, "copy_button", None)
        if button is None:
            return
        label = getattr(button, "label_widget", None)
        icon = getattr(button, "icon_widget", None)
        if label is not None:
            label.set_text("Copied")
        if icon is not None:
            icon.set_from_icon_name("object-select-symbolic")
        button.add_css_class("copied")

        def restore() -> bool:
            # A reload may have replaced the row in the meantime; updating the
            # old widgets is harmless.
            if label is not None:
                label.set_text("Copy")
            if icon is not None:
                icon.set_from_icon_name("edit-copy-symbolic")
            button.remove_css_class("copied")
            return False

        GLib.timeout_add(1100, restore)

    def _on_pin_toggled(self, button: Gtk.ToggleButton, item: Item) -> None:
        self.app.store.set_pinned(item.id, button.get_active())
        GLib.idle_add(self._reload_idle, item.id)

    def _reload_idle(self, item_id: int | None = None) -> bool:
        self.reload(preserve_id=item_id)
        return False

    def _on_delete_clicked(self, _button: Gtk.Button, item: Item) -> None:
        self.app.delete_item(item.id)
        GLib.idle_add(self._reload_idle, None)

    def _on_key_pressed(self, _controller, keyval, _keycode, state) -> bool:
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)

        if keyval == Gdk.KEY_Escape:
            self.hide_popup()
            return True
        if keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up):
            self._move_selection(-1)
            return True
        if keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
            self._move_selection(1)
            return True
        if keyval == Gdk.KEY_Page_Up:
            self._move_selection(-5)
            return True
        if keyval == Gdk.KEY_Page_Down:
            self._move_selection(5)
            return True
        if ctrl and keyval in (Gdk.KEY_p, Gdk.KEY_P):
            self._toggle_pin_selected()
            return True
        if keyval == Gdk.KEY_Delete:
            self._delete_selected()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._activate_selected()
            return True
        return False

    def _selected_item(self) -> Item | None:
        row = self.listbox.get_selected_row()
        return getattr(row, "item", None) if row is not None else None

    def _move_selection(self, delta: int) -> None:
        if not self._rows:
            return
        selected = self.listbox.get_selected_row()
        index = self._rows.index(selected) if selected in self._rows else 0
        index = max(0, min(len(self._rows) - 1, index + delta))
        row = self._rows[index]
        self.listbox.select_row(row)
        self._scroll_to_row(row)

    def _scroll_to_row(self, row: Gtk.ListBoxRow) -> None:
        try:
            ok, rect = row.compute_bounds(self.listbox)
            if not ok:
                return
            top = rect.origin.y
            bottom = top + rect.size.height
            adjustment = self.scroller.get_vadjustment()
            value = adjustment.get_value()
            page = adjustment.get_page_size()
            if top < value:
                adjustment.set_value(top)
            elif bottom > value + page:
                adjustment.set_value(bottom - page + 6)
        except Exception:
            pass

    def _activate_selected(self) -> None:
        item = self._selected_item()
        if item is None and self._items:
            item = self._items[0]
        if item is not None:
            self.app.activate_item(item)

    def _delete_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        index = self._items.index(item)
        self.app.delete_item(item.id)
        self.reload()
        if self._rows:
            self.listbox.select_row(self._rows[min(index, len(self._rows) - 1)])

    def _toggle_pin_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        self.app.store.set_pinned(item.id, not item.pinned)
        self.reload(preserve_id=item.id)

    # --------------------------------------------------------------- captions

    def update_pause_state(self, paused: bool) -> None:
        self.pause_label.set_visible(paused)
        self.pause_button.set_icon_name(
            "media-playback-start-symbolic" if paused else "media-playback-pause-symbolic"
        )
        self.pause_button.set_tooltip_text(
            "Resume clipboard capture" if paused else "Pause clipboard capture"
        )
