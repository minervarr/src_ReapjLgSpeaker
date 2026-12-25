from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from .. import format  # noqa: E402
from ..widgets import monospace_label  # noqa: E402


class FrameRow(GObject.Object):
    __gtype_name__ = "XboomFrameRow"

    def __init__(self, event, stamp: float):
        super().__init__()
        self.event = event
        self.stamp = stamp
        self.time_text = (
            time.strftime("%H:%M:%S", time.localtime(stamp))
            + f".{int(stamp * 1000) % 1000:03d}"
        )
        if event.is_frame:
            self.direction_text = format.direction_name(event.direction)
            self.cmd_text = f"{event.model:02x}/{event.cmd:02x}"
            self.label_text = event.label or format.frame_kind_name(
                event.frame_kind)
            self.payload_text = format.hex_bytes(event.payload)
        else:
            self.direction_text = ""
            self.cmd_text = ""
            self.label_text = (
                "link closed" if event.kind == 1 else "transport error")
            self.payload_text = (
                f"errno {event.system_error}"
                if event.kind == 2 and event.system_error else "")
        self.search_text = " ".join((
            self.time_text, self.direction_text, self.cmd_text,
            self.label_text, self.payload_text,
        )).lower()


class MonitorPage(Gtk.Box):
    LIMIT = 2000

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._window = window
        self._dropped = 0

        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        toolbar.set_margin_top(8)
        toolbar.set_margin_bottom(8)
        toolbar.set_margin_start(12)
        toolbar.set_margin_end(12)
        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Filter frames")
        self.search.set_hexpand(True)
        self.search.connect("search-changed", self._on_search)
        toolbar.append(self.search)

        self.follow = Gtk.CheckButton(label="Follow")
        self.follow.set_active(True)
        toolbar.append(self.follow)

        clear = Gtk.Button.new_from_icon_name("edit-clear-symbolic")
        clear.set_tooltip_text("Clear the frame log")
        clear.connect("clicked", lambda _button: self.clear())
        toolbar.append(clear)

        self.count_label = Gtk.Label(label="0 frames")
        self.count_label.add_css_class("dim-label")
        toolbar.append(self.count_label)
        self.append(toolbar)

        self.store = Gio.ListStore.new(FrameRow)
        self.custom_filter = Gtk.CustomFilter.new(self._match)
        self.filter_model = Gtk.FilterListModel(model=self.store,
                                                filter=self.custom_filter)
        self.selection = Gtk.SingleSelection(model=self.filter_model)
        self.selection.set_autoselect(False)
        self.selection.set_can_unselect(True)
        self.selection.connect("selection-changed", self._on_selection)

        self.column_view = Gtk.ColumnView()
        self.column_view.set_show_row_separators(True)
        self.column_view.set_show_column_separators(True)
        self.column_view.set_model(self.selection)
        self.column_view.append_column(
            self._column("Time", lambda row: row.time_text, width=100))
        self.column_view.append_column(
            self._column("Dir", lambda row: row.direction_text, width=48))
        self.column_view.append_column(
            self._column("Cmd", lambda row: row.cmd_text, width=80))
        self.column_view.append_column(
            self._column("Label", lambda row: row.label_text, width=150))
        self.column_view.append_column(
            self._column("Payload", lambda row: row.payload_text, expand=True,
                         monospace=True))

        self.scrolled = Gtk.ScrolledWindow()
        self.scrolled.set_policy(Gtk.PolicyType.AUTOMATIC,
                                 Gtk.PolicyType.AUTOMATIC)
        self.scrolled.set_child(self.column_view)
        self.scrolled.set_vexpand(True)
        self.append(self.scrolled)

        detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        detail.add_css_class("card")
        detail.set_margin_top(8)
        detail.set_margin_bottom(8)
        detail.set_margin_start(12)
        detail.set_margin_end(12)
        self.meta_label = Gtk.Label(label="Select a frame", xalign=0)
        self.meta_label.set_selectable(True)
        detail.append(self.meta_label)
        self.payload_label = monospace_label("")
        detail.append(self.payload_label)
        self.raw_label = monospace_label("")
        detail.append(self.raw_label)
        detail_scroll = Gtk.ScrolledWindow()
        detail_scroll.set_policy(Gtk.PolicyType.NEVER,
                                 Gtk.PolicyType.AUTOMATIC)
        detail_scroll.set_child(detail)
        detail_scroll.set_size_request(-1, 130)
        self.append(detail_scroll)

    # -- construction --------------------------------------------------

    def _column(self, title: str, getter, width: int = 0,
                expand: bool = False, monospace: bool = False):
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup_label, monospace)
        factory.connect("bind", lambda _factory, item: self._bind_label(
            item, getter))
        column = Gtk.ColumnViewColumn(title=title, factory=factory)
        column.set_resizable(True)
        if width:
            column.set_fixed_width(width)
        column.set_expand(expand)
        return column

    @staticmethod
    def _setup_label(_factory, item, monospace: bool) -> None:
        label = Gtk.Label(xalign=0)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        if monospace:
            label.add_css_class("monospace")
        item.set_child(label)

    @staticmethod
    def _bind_label(item, getter) -> None:
        row = item.get_item()
        label = item.get_child()
        label.set_text(getter(row) or "")

    # -- data ----------------------------------------------------------

    def add_event(self, event) -> None:
        self.store.append(FrameRow(event, time.time()))
        while self.store.get_n_items() > self.LIMIT:
            self.store.remove(0)
        self._update_count()
        if self.follow.get_active():
            self._scroll_bottom()

    def clear(self) -> None:
        self.store.remove_all()
        self._update_count()
        self._reset_detail()

    def set_dropped(self, count: int) -> None:
        self._dropped = count
        self._update_count()

    def _update_count(self) -> None:
        total = self.store.get_n_items()
        visible = self.selection.get_n_items()
        text = f"{visible} / {total} frames"
        if self._dropped:
            text += f" · {self._dropped} dropped"
        self.count_label.set_text(text)

    def _scroll_bottom(self) -> None:
        adjustment = self.scrolled.get_vadjustment()
        GLib.idle_add(self._set_adjustment_bottom, adjustment)

    @staticmethod
    def _set_adjustment_bottom(adjustment):
        adjustment.set_value(
            max(0.0, adjustment.get_upper() - adjustment.get_page_size()))
        return False

    # -- filtering / selection ----------------------------------------

    def _match(self, item) -> bool:
        query = self.search.get_text().strip().lower()
        if not query:
            return True
        return query in item.search_text

    def _on_search(self, _entry) -> None:
        self.custom_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._update_count()

    def _on_selection(self, _selection, _position, _n_items) -> None:
        row = self.selection.get_selected_item()
        if row is None:
            self._reset_detail()
            return
        event = row.event
        parts = [f"{row.time_text}  {row.direction_text}  {row.cmd_text}  "
                 f"{row.label_text}"]
        if event.is_frame:
            parts.append(
                f"kind {format.frame_kind_name(event.frame_kind)}"
                + (f", subtype {event.subtype}"
                   if event.subtype is not None else "")
                + f", checksum {'ok' if event.checksum_ok else 'bad'}")
        elif event.kind == 2:
            parts.append(f"I/O status {event.io_status}, "
                         f"errno {event.system_error}")
        self.meta_label.set_text("\n".join(parts))
        self.payload_label.set_text(
            f"payload: {format.hex_bytes(event.payload) or '(empty)'}")
        self.raw_label.set_text(
            f"raw: {format.hex_bytes(event.raw) or '(none)'}")

    def _reset_detail(self) -> None:
        self.meta_label.set_text("Select a frame")
        self.payload_label.set_text("")
        self.raw_label.set_text("")
