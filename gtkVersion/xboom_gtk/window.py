from __future__ import annotations

import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from . import config, ffi, profile
from .client import Client, ClientError
from .pages.about import AboutPage
from .pages.commands import CommandsPage
from .pages.connection import ConnectionPage
from .pages.equalizer import EqualizerPage
from .pages.lighting import LightingPage
from .pages.monitor import MonitorPage
from .pages.overview import OverviewPage
from .pages.settings import SettingsPage
from .pages.volume import VolumePage
from .state import Snapshot


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.profile = profile.active()
        self.dev = self.profile.developer_ui

        self.set_title("XBOOM Control")
        self.set_default_size(1120, 760)

        self.client: Client | None = None
        self.snapshot = Snapshot()
        self.connected = False
        self._connecting = False
        self._close_pending = False
        self._closed_event = False
        self._pump_id = 0
        self._pump_tick = 0
        self._sidebar_rows = {}

        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self.connect("destroy", self._on_destroy)
        self._pump_id = GLib.timeout_add(100, self._pump)

    # -- layout --------------------------------------------------------

    def _build_ui(self) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        subtitle = "LG XBOOM SPP" if self.dev else "LG XBOOM · Bluetooth"
        title = Adw.WindowTitle.new("XBOOM Control", subtitle)
        header.set_title_widget(title)

        self.status_label = Gtk.Label(label="Disconnected")
        self.status_label.add_css_class("dim-label")
        header.pack_end(self.status_label)

        self.disconnect_button = Gtk.Button(label="Disconnect")
        self.disconnect_button.set_sensitive(False)
        self.disconnect_button.connect(
            "clicked", lambda _button: self.disconnect_speaker())
        header.pack_end(self.disconnect_button)
        toolbar.add_top_bar(header)

        self.banner = Adw.Banner()
        self.banner.set_revealed(False)
        toolbar.add_top_bar(self.banner)

        self.connection_page = ConnectionPage(self)
        self.overview_page = OverviewPage(self)
        self.monitor_page = MonitorPage(self) if self.dev else None
        self.volume_page = VolumePage(self)
        self.lighting_page = LightingPage(self)
        self.equalizer_page = EqualizerPage(self)
        self.settings_page = SettingsPage(self)
        self.commands_page = CommandsPage(self) if self.dev else None
        self.about_page = AboutPage(self)

        pages = [
            ("connection", "Connection", self.connection_page),
            ("overview", "Overview", self.overview_page),
        ]
        if self.monitor_page is not None:
            pages.append(("monitor", "Monitor", self.monitor_page))
        pages += [
            ("volume", "Volume", self.volume_page),
            ("lighting", "Lighting", self.lighting_page),
            ("equalizer", "Equalizer", self.equalizer_page),
            ("settings", "Settings", self.settings_page),
        ]
        if self.commands_page is not None:
            pages.append(("commands", "Commands", self.commands_page))
        pages.append(("about", "About", self.about_page))
        self._pages = pages

        sidebar = Gtk.ListBox()
        sidebar.add_css_class("navigation-sidebar")
        sidebar.set_selection_mode(Gtk.SelectionMode.SINGLE)
        sidebar.set_size_request(190, -1)
        sidebar.connect("row-selected", self._on_sidebar_selected)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)

        for name, label, page in pages:
            self.stack.add_named(page, name)
            row = Gtk.ListBoxRow()
            text = Gtk.Label(label=label, xalign=0)
            text.set_margin_top(10)
            text.set_margin_bottom(10)
            text.set_margin_start(12)
            text.set_margin_end(12)
            row.set_child(text)
            self._sidebar_rows[row] = name
            sidebar.append(row)

        sidebar_scroll = Gtk.ScrolledWindow()
        sidebar_scroll.set_policy(Gtk.PolicyType.NEVER,
                                  Gtk.PolicyType.AUTOMATIC)
        sidebar_scroll.set_child(sidebar)
        sidebar_scroll.set_size_request(190, -1)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        body.append(sidebar_scroll)
        body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        body.append(self.stack)
        toolbar.set_content(body)

        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(toolbar)
        self.set_content(self.toast_overlay)

        first = sidebar.get_row_at_index(0)
        if first is not None:
            sidebar.select_row(first)

        self._set_connected(False)

    def _on_sidebar_selected(self, _listbox, row) -> None:
        name = self._sidebar_rows.get(row)
        if name:
            self.stack.set_visible_child_name(name)

    # -- status --------------------------------------------------------

    def _set_status(self, text: str, css: str | None = None) -> None:
        self.status_label.set_text(text)
        for name in ("success", "warning", "error", "dim-label"):
            self.status_label.remove_css_class(name)
        self.status_label.add_css_class(css or "dim-label")

    def show_banner(self, message: str) -> None:
        self.banner.set_title(message)
        self.banner.set_revealed(True)

    def hide_banner(self) -> None:
        self.banner.set_revealed(False)

    def show_toast(self, message: str) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(4)
        self.toast_overlay.add_toast(toast)

    def _set_connected(self, connected: bool) -> None:
        self.connected = connected
        self.disconnect_button.set_sensitive(connected)
        for _name, _label, page in self._pages:
            setter = getattr(page, "set_connected", None)
            if setter is not None:
                setter(connected)

    # -- connection ----------------------------------------------------

    def connect_speaker(self, **values) -> None:
        if self._connecting:
            return
        if self.client is not None and self.client.connected():
            self.show_toast("Already connected")
            return
        self._connecting = True
        self.connection_page.set_connecting(True)
        self._set_status("Connecting…", "warning")
        self.hide_banner()
        worker = threading.Thread(target=self._connect_worker,
                                  args=(dict(values),), daemon=True)
        worker.start()

    def _connect_worker(self, values: dict) -> None:
        address = values.pop("address")
        client = None
        try:
            client = Client()
            client.connect(address, **values)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            if client is not None:
                client.close()
            GLib.idle_add(self._on_connect_failed, str(exc))
            return
        GLib.idle_add(self._on_connect_succeeded, client, address)

    def _on_connect_succeeded(self, client: Client, address: str) -> bool:
        self._connecting = False
        self.connection_page.set_connecting(False)
        if self._close_pending:
            client.close()
            self.destroy()
            return False

        self.client = client
        self._set_connected(True)
        self.hide_banner()
        if self.dev:
            self._set_status(f"Connected · channel {client.channel}",
                             "success")
            self.connection_page.set_link_text(
                f"Connected on RFCOMM channel {client.channel}")
        else:
            self._set_status("Connected", "success")
            self.connection_page.set_link_text("Connected")
        try:
            config.save_last_address(address)
        except OSError as exc:
            self.show_toast(f"Could not save the address: {exc}")
        try:
            self.snapshot = client.snapshot()
        except Exception as exc:  # noqa: BLE001 - never strand the UI
            self._disconnect_client()
            self._set_connected(False)
            self.show_banner(f"Could not read session state: {exc}")
            return False
        self._apply_snapshot()
        return False

    def _on_connect_failed(self, message: str) -> bool:
        self._connecting = False
        self.connection_page.set_connecting(False)
        self.connection_page.set_link_text("Disconnected")
        self._set_status("Disconnected")
        self.show_banner(f"Connection failed: {message}")
        if self._close_pending:
            self.destroy()
        return False

    def disconnect_speaker(self) -> None:
        self._disconnect_client()
        self._set_connected(False)
        self._set_status("Disconnected")
        self.connection_page.set_link_text("Disconnected")
        self.hide_banner()

    def _disconnect_client(self) -> None:
        client, self.client = self.client, None
        if client is None:
            return
        try:
            client.disconnect()
        finally:
            client.close()

    # -- event pump ----------------------------------------------------

    def _pump(self) -> bool:
        if self.client is None:
            return True
        try:
            events = self.client.poll_events()
        except Exception as exc:  # noqa: BLE001 - never crash the main loop
            self.show_banner(f"Could not read events: {exc}")
            self._disconnect_client()
            self._set_connected(False)
            return True
        self._closed_event = False
        for event in events:
            if self.monitor_page is not None:
                self.monitor_page.add_event(event)
            if event.kind == ffi.XB_EVENT_CLOSED:
                self._closed_event = True
                self._set_status("Link closed", "error")
                self.show_banner("The speaker closed the link.")
            elif (event.kind == ffi.XB_EVENT_ERROR
                  and event.io_status == ffi.XB_IO_CLOSED):
                self._closed_event = True
                self._set_status("Link closed", "error")
                self.show_banner("The speaker closed the link.")
            elif event.kind == ffi.XB_EVENT_ERROR:
                self.show_banner(
                    f"Transport error (errno {event.system_error})")

        if self._closed_event:
            self._disconnect_client()
            self._set_connected(False)
            self.connection_page.set_link_text("Link closed")

        self._pump_tick += 1
        if self.client is not None and self._pump_tick % 3 == 0:
            try:
                self.snapshot = self.client.snapshot()
                dropped = self.client.dropped_events()
            except Exception as exc:  # noqa: BLE001
                self.show_banner(f"Could not read session state: {exc}")
                self._disconnect_client()
                self._set_connected(False)
                return True
            self._apply_snapshot()
            if self.monitor_page is not None:
                self.monitor_page.set_dropped(dropped)
        return True

    def _apply_snapshot(self) -> None:
        for _name, _label, page in self._pages:
            refresh = getattr(page, "refresh", None)
            if refresh is not None:
                refresh(self.snapshot)

    # -- sends ---------------------------------------------------------

    def _send(self, operation, description: str) -> None:
        if self.client is None or not self.connected:
            self.show_toast("Not connected")
            return
        try:
            operation()
        except ClientError as exc:
            self.show_banner(f"{description}: {exc}")
            self.show_toast(f"{description} failed")
        except ValueError as exc:
            self.show_toast(str(exc))
        except Exception as exc:  # noqa: BLE001 - never crash the UI thread
            self.show_banner(f"{description}: {exc}")
            self.show_toast(f"{description} failed")

    def send_actions(self, actions, description: str = "Send") -> None:
        if self.client is None:
            self.show_toast("Not connected")
            return
        self._send(lambda: self.client.send_actions(actions), description)

    def send_volume(self, level: int) -> None:
        if self.client is None:
            self.show_toast("Not connected")
            return
        self._send(lambda: self.client.send_volume(level), "Set volume")

    def send_command(self, cmd: int, payload: bytes,
                     fixed_major: int | None = None) -> None:
        if self.client is None:
            self.show_toast("Not connected")
            return
        self._send(
            lambda: self.client.send_command(cmd, payload, fixed_major),
            f"Send 0x{cmd:02x}")

    def send_full_query(self) -> None:
        if self.client is None:
            self.show_toast("Not connected")
            return
        self._send(self.client.send_full_query, "Query")

    # -- shutdown ------------------------------------------------------

    def _on_close_request(self, *_args) -> bool:
        if self._connecting:
            self._close_pending = True
            self.show_banner(
                "Waiting for the connection attempt to finish…")
            return True
        self._shutdown()
        return False

    def _on_destroy(self, *_args) -> None:
        self._shutdown()

    def _shutdown(self) -> None:
        if self._pump_id:
            GLib.source_remove(self._pump_id)
            self._pump_id = 0
        self._disconnect_client()
