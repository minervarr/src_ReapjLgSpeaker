from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from .. import commands  # noqa: E402


class SettingsPage(Adw.PreferencesPage):
    def __init__(self, window):
        super().__init__()
        self._window = window
        self._dev = bool(getattr(window, "dev", False))
        self._groups = []

        if self._dev:
            note = Adw.PreferencesGroup()
            note.set_title("Settings channel")
            row = Adw.ActionRow()
            row.set_title("Write-only settings")
            row.set_subtitle(
                "The speaker does not report most of these values. A switch "
                "shows the value that will be sent, not the device's current "
                "state.")
            note.add(row)
            self.add(note)

        groups: dict[str, Adw.PreferencesGroup] = {}
        for definition in commands.SETTINGS:
            if not self._dev and definition.group == "Unresolved":
                continue
            group = groups.get(definition.group)
            if group is None:
                group = Adw.PreferencesGroup()
                group.set_title(definition.group)
                groups[definition.group] = group
                self.add(group)
                self._groups.append(group)
            self._add_setting(group, definition)

        self.sleep_group = Adw.PreferencesGroup()
        self.sleep_group.set_title("Sleep timer")
        if self._dev:
            self.sleep_group.set_description(
                "Fixed major 0x0D. The speaker accepted both frames silently "
                "in the 2026-10-24 hardware test; the effect was not "
                "verified.")
        else:
            self.sleep_group.set_description(
                "Turns the speaker off after the selected time.")
        self.sleep_row = Adw.SpinRow.new_with_range(1, 255, 1)
        self.sleep_row.set_title("Minutes")
        self.sleep_row.set_value(30)
        self.sleep_group.add(self.sleep_row)
        set_button = Gtk.Button(label="Set timer")
        set_button.add_css_class("suggested-action")
        set_button.connect("clicked", lambda _button: self._set_sleep())
        off_button = Gtk.Button(label="Turn off")
        off_button.connect("clicked", lambda _button: self._off_sleep())
        sleep_actions = Adw.ActionRow()
        sleep_actions.set_title("Actions")
        sleep_actions.add_suffix(off_button)
        sleep_actions.add_suffix(set_button)
        self.sleep_group.add(sleep_actions)
        self.add(self.sleep_group)
        self._groups.append(self.sleep_group)

    # -- construction --------------------------------------------------

    def _add_setting(self, group: Adw.PreferencesGroup,
                     definition: commands.SettingDef) -> None:
        row = Adw.ActionRow()
        row.set_title(definition.name)
        row.set_subtitle(
            f"{definition.description} Write-only; state is not reported."
            if self._dev else definition.description)

        if definition.kind == "toggle":
            control = Gtk.Switch()
            control.set_valign(Gtk.Align.CENTER)
            factory = (lambda d=definition, c=control:
                       commands.settings_toggle(d.cmd, c.get_active()))
        elif definition.kind == "enum":
            labels = [label for _value, label in definition.options]
            control = Gtk.DropDown.new_from_strings(labels)
            control.set_selected(0)
            values = [value for value, _label in definition.options]

            def enum_factory(d=definition, c=control, v=values):
                index = c.get_selected()
                if not 0 <= index < len(v):
                    index = 0
                return commands.settings_enum(d.cmd, v[index])
            factory = enum_factory
        else:
            control = Gtk.SpinButton.new_with_range(
                definition.minimum, definition.maximum, 1)
            control.set_value(definition.minimum)
            factory = (lambda d=definition, c=control:
                       commands.settings_number(d.cmd, int(c.get_value())))

        control.set_valign(Gtk.Align.CENTER)
        send = Gtk.Button(label="Send")
        send.connect("clicked", self._on_send, definition, factory)
        row.add_suffix(control)
        row.add_suffix(send)
        group.add(row)

    # -- state ---------------------------------------------------------

    def set_connected(self, connected: bool) -> None:
        for group in self._groups:
            group.set_sensitive(connected)

    # -- actions -------------------------------------------------------

    def _on_send(self, _button, definition, factory) -> None:
        try:
            actions = factory()
        except (ValueError, TypeError) as exc:
            self._window.show_toast(str(exc))
            return
        self._window.send_actions(actions)
        self._window.show_toast(f"Sent {definition.name}")

    def _set_sleep(self) -> None:
        minutes = int(self.sleep_row.get_value())
        self._window.send_actions(commands.sleep_timer(minutes))

    def _off_sleep(self) -> None:
        self._window.send_actions(commands.sleep_timer(0))
