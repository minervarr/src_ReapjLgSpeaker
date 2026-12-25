from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from .. import commands, format  # noqa: E402
from ..widgets import BlockRow  # noqa: E402

_KNOWN_PRESETS = [
    (int(commands.EqPreset.STANDARD), "Standard"),
    (int(commands.EqPreset.SOUND_BOOST), "Sound Boost"),
    (int(commands.EqPreset.CUSTOM), "Custom"),
]


class EqualizerPage(Adw.PreferencesPage):
    def __init__(self, window):
        super().__init__()
        self._window = window
        self._dev = bool(getattr(window, "dev", False))
        self._syncing = False

        self.preset_group = Adw.PreferencesGroup()
        self.preset_group.set_title("EQ preset")
        self.preset_group.set_description(
            "PL7 values: 0x02 Standard and 0x91 Custom were hardware-verified; "
            "0x88 Sound Boost comes from the app/CLI mapping." if self._dev
            else "Choose the sound profile the speaker should use.")

        self.known_row = Adw.ComboRow()
        self.known_row.set_title("Known preset")
        self.known_row.set_model(
            Gtk.StringList.new([label for _value, label in _KNOWN_PRESETS]))
        self.known_row.set_selected(0)
        self.known_row.connect("notify::selected", self._known_changed)
        self.preset_group.add(self.known_row)

        self.preset_row = Adw.SpinRow.new_with_range(0, 255, 1)
        self.preset_row.set_title("Preset ID")
        self.preset_row.set_value(_KNOWN_PRESETS[0][0])
        if self._dev:
            self.preset_group.add(self.preset_row)

        apply = Gtk.Button(label="Apply preset")
        apply.add_css_class("suggested-action")
        apply.connect("clicked", lambda _button: self._apply_preset())
        actions = Adw.ActionRow()
        actions.set_title("Actions")
        actions.add_suffix(apply)
        self.preset_group.add(actions)
        self.add(self.preset_group)

        self.status_group = Adw.PreferencesGroup()
        self.status_group.set_title("EQ state")
        if self._dev:
            self.status_group.set_description(
                "0x67 returns a 38-byte block whose fields are not mapped. It "
                "is shown raw.")
        self.current_row = Adw.ActionRow()
        self.current_row.set_title("Learned preset")
        self.current_row.set_subtitle("unknown")
        self.status_group.add(self.current_row)

        read = Gtk.Button(label="Read EQ status")
        read.connect("clicked", lambda _button: self._read_status())
        reset = Gtk.Button(label="Reset user EQ")
        reset.add_css_class("destructive-action")
        reset.connect("clicked", lambda _button: self._confirm_reset())
        buttons = Adw.ActionRow()
        buttons.set_title("Actions")
        buttons.add_suffix(read)
        buttons.add_suffix(reset)
        self.status_group.add(buttons)

        self.eq_block = BlockRow("EQ block (0x67)")
        if self._dev:
            self.status_group.add(self.eq_block)
        self.add(self.status_group)

    # -- state ---------------------------------------------------------

    def set_connected(self, connected: bool) -> None:
        self.preset_group.set_sensitive(connected)
        self.status_group.set_sensitive(connected)

    def refresh(self, snapshot) -> None:
        if snapshot.eq_preset is None:
            self.current_row.set_subtitle(
                "unknown" if self._dev else "Not reported")
        elif self._dev:
            self.current_row.set_subtitle(
                f"0x{snapshot.eq_preset:02x} "
                f"({format.eq_preset_name(snapshot.eq_preset)})")
        else:
            self.current_row.set_subtitle(
                format.eq_preset_name(snapshot.eq_preset).title())
        self.eq_block.set_data(snapshot.eq_block)

    # -- actions -------------------------------------------------------

    def _known_changed(self, row, _parameter) -> None:
        if self._syncing:
            return
        index = row.get_selected()
        if 0 <= index < len(_KNOWN_PRESETS):
            self._syncing = True
            self.preset_row.set_value(_KNOWN_PRESETS[index][0])
            self._syncing = False

    def _apply_preset(self) -> None:
        preset = int(self.preset_row.get_value())
        self._window.send_actions(commands.eq_preset(preset))

    def _read_status(self) -> None:
        self._window.send_actions(commands.eq_status())

    def _confirm_reset(self) -> None:
        body = (
            "This sends 0x6B [2]. The speaker may replace the stored user "
            "preset. This cannot be undone from this application."
            if self._dev else
            "The speaker may replace the stored user preset. This cannot be "
            "undone from this application.")
        dialog = Adw.AlertDialog(
            heading="Reset the user EQ preset?",
            body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("reset", "Reset")
        dialog.set_response_appearance(
            "reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_reset_response)
        dialog.present(self._window)

    def _on_reset_response(self, _dialog, response: str) -> None:
        if response == "reset":
            self._window.send_actions(commands.eq_reset())
