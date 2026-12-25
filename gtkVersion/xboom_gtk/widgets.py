"""Small reusable widgets."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")

from gi.repository import Adw, Gtk, Pango  # noqa: E402

from . import format  # noqa: E402


def monospace_label(text: str = "") -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=0)
    label.add_css_class("monospace")
    label.set_selectable(True)
    label.set_wrap(True)
    label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    return label


class VolumeSliderRow(Adw.PreferencesRow):
    """A PreferencesRow with a scale and a spin button kept in sync."""

    def __init__(self, title: str = "Volume", minimum: int = 0,
                 maximum: int = 30):
        super().__init__()
        self._syncing = False
        self._maximum = maximum

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        self.title_label = Gtk.Label(label=title, xalign=0)
        self.title_label.add_css_class("heading")
        box.append(self.title_label)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,
                                              minimum, maximum, 1)
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.set_size_request(260, -1)
        self.spin = Gtk.SpinButton.new_with_range(minimum, maximum, 1)
        self.spin.set_numeric(True)
        controls.append(self.scale)
        controls.append(self.spin)
        box.append(controls)

        self.set_child(box)
        self.scale.connect("value-changed", self._on_scale)
        self.spin.connect("value-changed", self._on_spin)

    def _on_scale(self, scale):
        if self._syncing:
            return
        self._syncing = True
        self.spin.set_value(scale.get_value())
        self._syncing = False

    def _on_spin(self, spin):
        if self._syncing:
            return
        self._syncing = True
        self.scale.set_value(spin.get_value())
        self._syncing = False

    def get_value(self) -> int:
        return int(round(self.spin.get_value()))

    def set_value(self, value: int) -> None:
        self._syncing = True
        self.spin.set_value(value)
        self.scale.set_value(value)
        self._syncing = False

    def set_range(self, maximum: int) -> None:
        maximum = max(1, int(maximum))
        if maximum == self._maximum:
            return
        self._maximum = maximum
        self.scale.set_range(0, maximum)
        adjustment = self.spin.get_adjustment()
        adjustment.set_upper(maximum)


class BlockRow(Adw.PreferencesRow):
    """Read-only hex block with a title, used for unmapped replies."""

    def __init__(self, title: str):
        super().__init__()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        self.title_label = Gtk.Label(label=title, xalign=0)
        self.title_label.add_css_class("heading")
        self.value_label = monospace_label("not received")
        box.append(self.title_label)
        box.append(self.value_label)
        self.set_child(box)

    def set_data(self, data: bytes | None) -> None:
        if data is None:
            self.value_label.set_text("not received")
        else:
            self.value_label.set_text(
                f"{len(data)} bytes\n{format.hex_bytes(data)}")

    def set_text(self, text: str) -> None:
        self.value_label.set_text(text)
