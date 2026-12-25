from __future__ import annotations

import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from .. import config  # noqa: E402
from .. import devices as bluez  # noqa: E402


class ConnectionPage(Adw.PreferencesPage):
    def __init__(self, window):
        super().__init__()
        self._window = window
        self._dev = bool(getattr(window, "dev", False))
        self._adapter = None
        self._devices: list[bluez.Device] = []
        self._combo_devices: list[bluez.Device] = []
        self._discovering = False
        self._mapped = False
        self._disposed = False
        self._updating = False
        self._connecting = False
        self._config_address = config.load_last_address()

        group = Adw.PreferencesGroup()
        group.set_title("Speaker")
        if self._dev:
            group.set_description(
                "BlueZ is queried for known devices. Pair the speaker with "
                "bluetoothctl or Blueman first; this app never pairs or "
                "trusts. A device marked connected has a Bluetooth profile "
                "up; the SPP link is created only by Connect.")
        else:
            group.set_description(
                "Pair the speaker in your Bluetooth settings first. This app "
                "never pairs on its own, and it connects only when you press "
                "Connect.")

        self.device_row = Adw.ComboRow()
        self.device_row.set_title("Detected speaker")
        self.device_row.set_subtitle("Reading Bluetooth devices…")
        self.device_row.connect("notify::selected",
                                self._on_device_selected)
        group.add(self.device_row)

        self.device_status = Adw.ActionRow()
        self.device_status.set_title("Bluetooth")
        self.device_status.set_subtitle("Not scanned yet")
        group.add(self.device_status)

        self.refresh_button = Gtk.Button(label="Refresh")
        self.refresh_button.set_tooltip_text(
            "Re-read known devices from BlueZ")
        self.refresh_button.connect(
            "clicked", lambda _button: self.refresh_devices(scan=False))
        self.scan_button = Gtk.Button(label="Scan 8 s")
        self.scan_button.set_tooltip_text(
            "Classic discovery; does not pair or connect")
        self.scan_button.connect(
            "clicked", lambda _button: self.refresh_devices(scan=True))
        self.spinner = Gtk.Spinner()
        self.spinner.set_visible(False)

        buttons = Adw.ActionRow()
        buttons.set_title("Devices")
        buttons.add_suffix(self.spinner)
        buttons.add_suffix(self.refresh_button)
        buttons.add_suffix(self.scan_button)
        group.add(buttons)

        self.only_targets_row = Adw.SwitchRow()
        self.only_targets_row.set_title("Only LG / XBOOM devices")
        self.only_targets_row.set_subtitle(
            "Filter by the app's name prefixes: LG, A501, xboom"
            if self._dev else "Hide other Bluetooth devices")
        self.only_targets_row.set_active(True)
        self.only_targets_row.connect("notify::active",
                                      self._on_filter_changed)
        group.add(self.only_targets_row)

        self.address_row = Adw.EntryRow()
        self.address_row.set_title("Address (auto-filled)")
        self.address_row.set_text(self._config_address)

        self.last_used_row = Adw.ActionRow()
        self.last_used_row.set_title("Last used")
        self.last_used_row.set_subtitle(self._config_address or "none")

        self.channel_row = Adw.SpinRow.new_with_range(0, 30, 1)
        self.channel_row.set_title("RFCOMM channel")
        self.channel_row.set_subtitle("0 probes channels 1, 2, 4, 13")

        self.scan_row = Adw.SwitchRow()
        self.scan_row.set_title("Scan all RFCOMM channels 1..30")
        self.scan_row.set_subtitle(
            "Slower; tries the preferred channels first, then the rest")

        if self._dev:
            group.add(self.address_row)
            group.add(self.last_used_row)
            group.add(self.channel_row)
            group.add(self.scan_row)
        else:
            group.add(self.last_used_row)

        advanced = Adw.ExpanderRow()
        advanced.set_title("Advanced session settings" if self._dev
                           else "Advanced")
        advanced.set_subtitle(
            "Defaults match the PL7; change only if needed" if self._dev
            else "Usually not needed")
        if not self._dev:
            advanced.add_row(self.address_row)
            advanced.add_row(self.channel_row)
            advanced.add_row(self.scan_row)
        self.model_row = Adw.SpinRow.new_with_range(0, 255, 1)
        self.model_row.set_title("Model byte")
        self.model_row.set_value(7)
        advanced.add_row(self.model_row)
        self.state_row = Adw.EntryRow()
        self.state_row.set_title("Volume state byte")
        self.state_row.set_text("0x1e")
        advanced.add_row(self.state_row)
        self.volume_max_row = Adw.SpinRow.new_with_range(1, 255, 1)
        self.volume_max_row.set_title("Volume maximum")
        self.volume_max_row.set_value(30)
        advanced.add_row(self.volume_max_row)
        self.connect_timeout_row = Adw.SpinRow.new_with_range(1, 30, 1)
        self.connect_timeout_row.set_title("Connect timeout (s)")
        self.connect_timeout_row.set_value(3)
        advanced.add_row(self.connect_timeout_row)
        self.probe_timeout_row = Adw.SpinRow.new_with_range(1, 5, 1)
        self.probe_timeout_row.set_title("Probe timeout (s)")
        self.probe_timeout_row.set_value(2)
        advanced.add_row(self.probe_timeout_row)
        self.keepalive_row = Adw.SpinRow.new_with_range(500, 10000, 500)
        self.keepalive_row.set_title("Keepalive interval (ms)")
        self.keepalive_row.set_value(3000)
        advanced.add_row(self.keepalive_row)
        group.add(advanced)

        self.connect_button = Gtk.Button(label="Connect")
        self.connect_button.add_css_class("suggested-action")
        self.connect_button.connect("clicked", self._on_connect)
        self.disconnect_button = Gtk.Button(label="Disconnect")
        self.disconnect_button.set_sensitive(False)
        self.disconnect_button.connect(
            "clicked", lambda _button: self._window.disconnect_speaker())

        link_row = Adw.ActionRow()
        link_row.set_title("Link" if self._dev else "Connection")
        link_row.add_suffix(self.connect_button)
        link_row.add_suffix(self.disconnect_button)
        group.add(link_row)

        self.status_row = Adw.ActionRow()
        self.status_row.set_title("Status")
        self.status_row.set_subtitle("Disconnected")
        group.add(self.status_row)

        self.add(group)

        self._lockable = [
            self.device_row, self.only_targets_row, self.address_row,
            self.channel_row, self.scan_row, self.refresh_button,
            self.scan_button, advanced,
        ]

        self.connect("map", self._on_map)
        self.connect("destroy", self._on_destroy)

    # -- discovery -----------------------------------------------------

    def _on_map(self, *_args) -> None:
        if self._mapped or self._disposed:
            return
        self._mapped = True
        self.refresh_devices(scan=False)

    def _on_destroy(self, *_args) -> None:
        self._disposed = True

    def refresh_devices(self, scan: bool = False) -> None:
        if self._discovering or self._disposed or self._connecting:
            return
        if self._window.connected:
            self._window.show_toast("Disconnect before scanning for devices")
            return
        self._discovering = True
        self._set_discovery_busy(True, scan)
        worker = threading.Thread(target=self._discovery_worker,
                                  args=(bool(scan),), daemon=True)
        worker.start()

    def _discovery_worker(self, scan: bool) -> None:
        try:
            adapter, found = bluez.discover(scan_first=scan)
        except Exception as exc:  # noqa: BLE001 - reported in the UI
            GLib.idle_add(self._on_discovered, None, [], str(exc))
            return
        GLib.idle_add(self._on_discovered, adapter, found, None)

    def _set_discovery_busy(self, busy: bool, scan: bool) -> None:
        self.spinner.set_visible(busy)
        if busy:
            self.spinner.start()
            self.refresh_button.set_sensitive(False)
            self.scan_button.set_sensitive(False)
            if self._dev:
                self.device_row.set_subtitle(
                    "Scanning for Bluetooth devices…" if scan
                    else "Reading Bluetooth devices…")
            else:
                self.device_row.set_subtitle(
                    "Searching for speakers…" if scan
                    else "Reading paired devices…")
        else:
            self.spinner.stop()
            enabled = not (self._window.connected or self._connecting)
            self.refresh_button.set_sensitive(enabled)
            self.scan_button.set_sensitive(enabled)

    def _on_discovered(self, adapter, found, error) -> bool:
        if self._disposed:
            return False
        self._discovering = False
        self._set_discovery_busy(False, False)
        if error is not None:
            self._adapter = None
            self._devices = []
            self.device_status.set_subtitle(f"Bluetooth unavailable: {error}")
            self.device_row.set_subtitle("No devices")
            self._updating = True
            self.device_row.set_model(Gtk.StringList.new([]))
            self.device_row.set_selected(Gtk.INVALID_LIST_POSITION)
            self._updating = False
            self._window.show_toast(str(error))
            return False

        self._adapter = adapter
        self._devices = found
        if adapter is None:
            self.device_status.set_subtitle("Adapter unavailable")
        else:
            state = "powered" if adapter.powered else "off"
            text = (f"{adapter.name or 'adapter'} ({adapter.addr}) — {state}")
            if not adapter.powered:
                text += "; power it on with bluetoothctl power on"
            self.device_status.set_subtitle(text)
        self._rebuild_device_combo()
        return False

    def _on_filter_changed(self, _row=None, _parameter=None) -> None:
        if self._updating:
            return
        self._rebuild_device_combo()

    def _rebuild_device_combo(self) -> None:
        only_targets = self.only_targets_row.get_active()
        rows = [device for device in self._devices
                if not only_targets or device.is_target]
        rows = bluez.rank(rows)
        self._combo_devices = rows

        labels = []
        last = bluez.normalise_mac(self._config_address)
        for device in rows:
            label = device.descriptor
            if last and device.addr == last:
                label += "  · last used"
            labels.append(label)
        self._updating = True
        self.device_row.set_model(Gtk.StringList.new(labels))

        current = bluez.normalise_mac(self.address_row.get_text())
        configured = bluez.normalise_mac(self._config_address)
        auto = not current or current == configured
        index = -1
        for position, device in enumerate(rows):
            if device.addr == current:
                index = position
                break
        if index < 0 and auto:
            pick = bluez.recommended(rows, current or self._config_address)
            if pick is None and rows and not current:
                pick = rows[0]
            if pick is not None:
                index = rows.index(pick)
                self.address_row.set_text(pick.addr)

        if index >= 0:
            self.device_row.set_selected(index)
        else:
            self.device_row.set_selected(Gtk.INVALID_LIST_POSITION)
        self._updating = False

        if last:
            known = next((device for device in self._devices
                          if device.addr == last), None)
            self.last_used_row.set_subtitle(
                f"{known.label} ({known.addr})" if known else last)
        else:
            self.last_used_row.set_subtitle("none")

        if rows:
            self.device_row.set_subtitle(
                f"{len(rows)} device(s); recommended is preselected"
                if self._dev else "Choose your speaker")
        else:
            self.device_row.set_subtitle(
                "No matching devices; pair the speaker or add an address"
                if self._dev else
                "No speakers found. Pair yours in Bluetooth settings, then "
                "Refresh")

    def _on_device_selected(self, _row=None, _parameter=None) -> None:
        if self._updating:
            return
        index = self.device_row.get_selected()
        if not 0 <= index < len(self._combo_devices):
            return
        device = self._combo_devices[index]
        self.address_row.set_text(device.addr)
        self.device_status.set_subtitle(
            f"Selected {device.label} ({device.addr})")

    # -- state ---------------------------------------------------------

    def set_connected(self, connected: bool) -> None:
        self.connect_button.set_sensitive(not connected)
        self.disconnect_button.set_sensitive(connected)
        for widget in self._lockable:
            widget.set_sensitive(not connected)
        if not connected:
            self.status_row.set_subtitle("Disconnected")

    def set_connecting(self, connecting: bool) -> None:
        self._connecting = connecting
        self.connect_button.set_sensitive(not connecting)
        self.connect_button.set_label(
            "Connecting…" if connecting else "Connect")
        self.disconnect_button.set_sensitive(False)
        for widget in self._lockable:
            widget.set_sensitive(not connecting)
        self.status_row.set_subtitle(
            "Connecting…" if connecting else "Disconnected")

    def set_link_text(self, text: str) -> None:
        self.status_row.set_subtitle(text)

    # -- values --------------------------------------------------------

    def _selected_device(self) -> bluez.Device | None:
        index = self.device_row.get_selected()
        if 0 <= index < len(self._combo_devices):
            return self._combo_devices[index]
        return None

    def values(self) -> dict:
        address = self.address_row.get_text().strip()
        if not address:
            device = self._selected_device()
            if device is not None:
                address = device.addr
        if not address:
            raise ValueError(
                "Select a speaker or pair one in BlueZ, then Refresh."
                if self._dev else
                "Select a speaker, or pair one in your Bluetooth settings.")

        mac = bluez.normalise_mac(address)
        if not mac:
            matches = bluez.find(self._devices, address)
            if len(matches) == 1:
                mac = matches[0].addr
            elif len(matches) > 1:
                raise ValueError(
                    f"{address!r} matches several devices; use a MAC.")
            else:
                raise ValueError(
                    "Address must be AA:BB:CC:DD:EE:FF or a known name.")

        raw_state = self.state_row.get_text().strip() or "0x1e"
        try:
            volume_state = int(raw_state, 0)
        except ValueError as exc:
            raise ValueError("Volume state must be a hex byte.") from exc
        if not 0 <= volume_state <= 255:
            raise ValueError("Volume state must be a hex byte.")

        return {
            "address": mac,
            "channel": int(self.channel_row.get_value()),
            "scan_all": bool(self.scan_row.get_active()),
            "connect_timeout": float(self.connect_timeout_row.get_value()),
            "probe_timeout": float(self.probe_timeout_row.get_value()),
            "model": int(self.model_row.get_value()),
            "volume_state": volume_state,
            "volume_max": int(self.volume_max_row.get_value()),
            "keepalive": float(self.keepalive_row.get_value()) / 1000.0,
        }

    def _on_connect(self, _button) -> None:
        try:
            values = self.values()
        except ValueError as exc:
            self._window.show_toast(str(exc))
            return
        device = self._selected_device()
        if device is not None and not device.paired:
            self._window.show_toast(
                "Device is not paired; pair it in BlueZ first if the link "
                "fails")
        self._window.connect_speaker(**values)
