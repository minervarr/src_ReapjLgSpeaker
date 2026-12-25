from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Gtk, Pango  # noqa: E402

from .. import ffi, format, protocol  # noqa: E402

_CHANNELS = [
    ("Device (learned)", -1),
    ("0x00", 0x00),
    ("0x0D", 0x0D),
    ("0x0E", 0x0E),
    ("0x41", 0x41),
    ("0x0C", 0x0C),
]


class CommandsPage(Gtk.Paned):
    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._window = window
        self._selected = None
        self._rows = protocol.read_atlas()
        self._row_data = {}

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_margin_top(8)
        left.set_margin_bottom(8)
        left.set_margin_start(8)
        left.set_margin_end(8)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Filter by name, cmd or feature")
        self.search.connect("search-changed", self._on_search)
        left.append(self.search)

        self.listbox = Gtk.ListBox()
        self.listbox.set_filter_func(self._filter_row)
        self.listbox.connect("row-selected", self._on_row_selected)
        for data in self._rows:
            self._append_row(data)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC,
                            Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(self.listbox)
        scrolled.set_vexpand(True)
        left.append(scrolled)

        right_scrolled = Gtk.ScrolledWindow()
        right_scrolled.set_policy(Gtk.PolicyType.AUTOMATIC,
                                  Gtk.PolicyType.AUTOMATIC)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        right.set_margin_top(16)
        right.set_margin_bottom(16)
        right.set_margin_start(16)
        right.set_margin_end(16)

        self.title_label = Gtk.Label(label="Select a command", xalign=0)
        self.title_label.add_css_class("title-3")
        right.append(self.title_label)

        self.details_label = Gtk.Label(label="", xalign=0)
        self.details_label.set_selectable(True)
        self.details_label.set_wrap(True)
        self.details_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        right.append(self.details_label)

        right.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        payload_label = Gtk.Label(label="Payload (hex)", xalign=0)
        payload_label.add_css_class("heading")
        right.append(payload_label)
        self.payload_entry = Gtk.Entry()
        self.payload_entry.set_placeholder_text("e.g. 00 10")
        self.payload_entry.connect("changed", self._on_payload_changed)
        right.append(self.payload_entry)

        channel_label = Gtk.Label(label="Channel", xalign=0)
        channel_label.add_css_class("heading")
        right.append(channel_label)
        self.channel_dropdown = Gtk.DropDown.new_from_strings(
            [label for label, _value in _CHANNELS])
        self.channel_dropdown.set_selected(0)
        self.channel_dropdown.connect(
            "notify::selected", lambda *_args: self._update_preview())
        right.append(self.channel_dropdown)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        preview = Gtk.Button(label="Preview")
        preview.connect("clicked", lambda _button: self._update_preview())
        self.send_button = Gtk.Button(label="Send frame")
        self.send_button.add_css_class("suggested-action")
        self.send_button.connect("clicked", lambda _button: self._send())
        buttons.append(preview)
        buttons.append(self.send_button)
        right.append(buttons)

        self.preview_label = Gtk.Label(label="", xalign=0)
        self.preview_label.add_css_class("monospace")
        self.preview_label.set_selectable(True)
        self.preview_label.set_wrap(True)
        right.append(self.preview_label)

        self.risk_label = Gtk.Label(label="", xalign=0)
        self.risk_label.set_wrap(True)
        right.append(self.risk_label)

        note = Gtk.Label(xalign=0)
        note.set_wrap(True)
        note.add_css_class("dim-label")
        note.set_text(
            "Firmware transfer and factory/reset commands are refused by the "
            "native client even if this page is changed. Static rows are "
            "reconstructed, not hardware-verified.")
        right.append(note)

        right_scrolled.set_child(right)
        self.set_start_child(left)
        self.set_end_child(right_scrolled)
        self.set_position(380)
        self.set_resize_start_child(False)
        self.set_shrink_start_child(True)

        if self.listbox.get_row_at_index(0) is not None:
            self.listbox.select_row(self.listbox.get_row_at_index(0))
        self._update_send_state()

    # -- construction --------------------------------------------------

    def _append_row(self, data: protocol.AtlasRow) -> None:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(8)
        box.set_margin_end(8)
        title = Gtk.Label(label=data.title, xalign=0)
        title.add_css_class("heading")
        subtitle = Gtk.Label(label=data.subtitle, xalign=0)
        subtitle.add_css_class("dim-label")
        subtitle.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(title)
        box.append(subtitle)
        row.set_child(box)
        self._row_data[row] = data
        self.listbox.append(row)

    # -- filtering / selection ----------------------------------------

    def _filter_row(self, row) -> bool:
        data = self._row_data.get(row)
        if data is None:
            return False
        query = self.search.get_text().strip().lower()
        return not query or query in data.search_text

    def _on_search(self, _entry) -> None:
        self.listbox.invalidate_filter()

    def _on_row_selected(self, _listbox, row) -> None:
        data = self._row_data.get(row)
        if data is None:
            return
        self._selected = data
        self.title_label.set_text(data.title)
        self.details_label.set_text(data.details)
        target = data.fixed_major if data.major_policy == 1 else -1
        for index, (_label, value) in enumerate(_CHANNELS):
            if value == target:
                self.channel_dropdown.set_selected(index)
                break
        else:
            self.channel_dropdown.set_selected(0)
        self.payload_entry.set_text("")
        self._update_preview()

    # -- preview / send ------------------------------------------------

    def _fixed_major(self) -> int | None:
        index = self.channel_dropdown.get_selected()
        if not 0 <= index < len(_CHANNELS):
            return None
        value = _CHANNELS[index][1]
        return None if value < 0 else value

    def _payload(self) -> bytes:
        return format.parse_hex(self.payload_entry.get_text())

    def _update_preview(self) -> None:
        if self._selected is None:
            self._update_send_state(False)
            return
        try:
            payload = self._payload()
        except ValueError as exc:
            self.preview_label.set_text(f"Invalid payload: {exc}")
            self.risk_label.set_text("")
            self._update_send_state(False)
            return

        fixed_major = self._fixed_major()
        model = (fixed_major if fixed_major is not None
                 else self._window.snapshot.model)
        try:
            raw = protocol.build_frame(model, self._selected.cmd, payload)
            label, kind = protocol.classify_frame(raw)
        except ValueError as exc:
            self.preview_label.set_text(str(exc))
            self._update_send_state(False)
            return

        self.preview_label.set_text(
            f"{format.hex_bytes(raw)}\n"
            f"{label or 'unclassified'} · {format.frame_kind_name(kind)}")

        risky, reason = protocol.risk(self._selected.cmd, payload)
        self.risk_label.remove_css_class("error")
        if risky:
            self.risk_label.add_css_class("error")
            self.risk_label.set_text(f"Blocked: {reason}")
        else:
            self.risk_label.set_text("")
        self._update_send_state(not risky)

    def _update_send_state(self, safe: bool | None = None) -> None:
        if safe is None:
            try:
                payload = self._payload()
                risky, _reason = protocol.risk(self._selected.cmd, payload) \
                    if self._selected is not None else (True, "")
            except ValueError:
                safe = False
            else:
                safe = not risky
        self.send_button.set_sensitive(
            bool(self._window.connected and self._selected and safe))

    def _on_payload_changed(self, _entry) -> None:
        self._update_preview()

    def _send(self) -> None:
        if self._selected is None:
            return
        if not self._window.connected:
            self._window.show_toast("Not connected")
            return
        try:
            payload = self._payload()
        except ValueError as exc:
            self._window.show_toast(str(exc))
            return
        risky, reason = protocol.risk(self._selected.cmd, payload)
        if risky:
            self._window.show_toast(f"Blocked: {reason}")
            return
        self._window.send_command(self._selected.cmd, payload,
                                  self._fixed_major())

    # -- state ---------------------------------------------------------

    def set_connected(self, connected: bool) -> None:
        self._update_send_state()

    def refresh(self, snapshot) -> None:
        # Rebuild the preview because the learned model byte may have changed.
        if self._selected is not None:
            self._update_preview()
