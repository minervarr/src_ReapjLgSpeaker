from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from ..widgets import VolumeSliderRow  # noqa: E402


class VolumePage(Adw.PreferencesPage):
    def __init__(self, window):
        super().__init__()
        self._window = window
        self._dev = bool(getattr(window, "dev", False))
        self._snapshot = None
        self._device_level = None
        self._initialized = False

        self.group = Adw.PreferencesGroup()
        self.group.set_title("Speaker volume")
        self.group.set_description(
            "The speaker reports a level in 0x02/0x03 replies; readback can "
            "lag behind the write." if self._dev else
            "Move the slider, then press Set volume.")
        self.slider = VolumeSliderRow("Level", 0, 30)
        self.group.add(self.slider)

        self.apply_button = Gtk.Button(label="Set volume")
        self.apply_button.add_css_class("suggested-action")
        self.apply_button.connect("clicked", lambda _button: self._apply())
        self.down_button = Gtk.Button.new_from_icon_name(
            "list-remove-symbolic")
        self.down_button.set_tooltip_text("One step down")
        self.down_button.connect("clicked", lambda _button: self._step(-1))
        self.up_button = Gtk.Button.new_from_icon_name("list-add-symbolic")
        self.up_button.set_tooltip_text("One step up")
        self.up_button.connect("clicked", lambda _button: self._step(1))

        controls = Adw.ActionRow()
        controls.set_title("Apply")
        controls.add_suffix(self.down_button)
        controls.add_suffix(self.up_button)
        controls.add_suffix(self.apply_button)
        self.group.add(controls)

        self.state_row = self._row("State byte")
        self.max_row = self._row("Maximum")
        self.reported_row = self._row("Reported by speaker")
        self.last_row = self._row("Last sent")
        self.add(self.group)

    def _row(self, title: str) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(title)
        row.set_subtitle("unknown")
        if self._dev:
            self.group.add(row)
        return row

    def set_connected(self, connected: bool) -> None:
        self.group.set_sensitive(connected)

    def refresh(self, snapshot) -> None:
        self._snapshot = snapshot
        self.slider.set_range(snapshot.volume_max)
        self.state_row.set_subtitle(f"0x{snapshot.volume_state:02x}")
        self.max_row.set_subtitle(str(snapshot.volume_max))
        self.reported_row.set_subtitle(
            str(snapshot.reported_volume)
            if snapshot.reported_volume is not None else "unknown")
        self.last_row.set_subtitle(
            str(snapshot.last_volume)
            if snapshot.last_volume is not None else "unknown")

        device_level = snapshot.reported_volume
        if device_level is None:
            device_level = snapshot.last_volume
        if device_level is not None:
            if (not self._initialized or self._device_level is None
                    or abs(self.slider.get_value() - self._device_level)
                    <= 0.5):
                self.slider.set_value(device_level)
            self._device_level = device_level
        self._initialized = True

    def _apply(self) -> None:
        if not self._window.connected:
            self._window.show_toast("Not connected")
            return
        self._window.send_volume(self.slider.get_value())

    def _step(self, delta: int) -> None:
        if not self._window.connected:
            self._window.show_toast("Not connected")
            return
        snapshot = self._snapshot
        if snapshot is None:
            self._window.show_toast("No session state yet")
            return
        base = snapshot.reported_volume
        if base is None:
            base = snapshot.last_volume
        if base is None:
            self._window.show_toast(
                "The speaker has not reported a volume level yet")
            return
        target = max(0, min(snapshot.volume_max, base + delta))
        self.slider.set_value(target)
        self._window.send_volume(target)
