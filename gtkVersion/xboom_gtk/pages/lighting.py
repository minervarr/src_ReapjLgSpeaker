from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from .. import commands, format  # noqa: E402

_ALL_THEMES = [int(theme) for theme in commands.LightingTheme]
_ALL_COLORS = [int(color) for color in commands.JellybeanColor]
_SPEEDS = [
    (int(commands.JellybeanSpeed.MODERATE), "Moderate"),
    (int(commands.JellybeanSpeed.SLOW), "Slow"),
    (int(commands.JellybeanSpeed.FAST), "Fast"),
]


class LightingPage(Adw.PreferencesPage):
    def __init__(self, window):
        super().__init__()
        self._window = window
        self._dev = bool(getattr(window, "dev", False))
        self._theme_signature = object()
        self._color_signature = object()
        self._theme_values: list[int] = []
        self._color_values: list[int] = []

        self.theme_group = Adw.PreferencesGroup()
        self.theme_group.set_title("LED theme")
        self.theme_group.set_description(
            "Only themes advertised by the speaker are listed when the "
            "capability query has replied." if self._dev else
            "Pick a light pattern for the speaker.")

        self.theme_row = Adw.ComboRow()
        self.theme_row.set_title("Theme")
        self.theme_group.add(self.theme_row)

        self.current_theme_row = Adw.ActionRow()
        self.current_theme_row.set_title("Current theme")
        self.current_theme_row.set_subtitle("unknown")
        self.theme_group.add(self.current_theme_row)

        self.theme_note = Adw.ActionRow()
        self.theme_note.set_title("Capability reply")
        self.theme_note.set_subtitle("not received")
        if self._dev:
            self.theme_group.add(self.theme_note)

        apply_theme = Gtk.Button(label="Apply theme")
        apply_theme.add_css_class("suggested-action")
        apply_theme.connect("clicked", lambda _button: self._apply_theme())
        refresh = Gtk.Button(label="Refresh capabilities" if self._dev
                             else "Refresh themes")
        refresh.connect("clicked", lambda _button: self._refresh())
        theme_buttons = Adw.ActionRow()
        theme_buttons.set_title("Actions")
        theme_buttons.add_suffix(refresh)
        theme_buttons.add_suffix(apply_theme)
        self.theme_group.add(theme_buttons)

        self.beat_switch = Adw.SwitchRow()
        self.beat_switch.set_title("Beat / flicker")
        self.beat_switch.set_subtitle(
            "Sends 0x49 [3, on] separately; the app uses touch-down/up"
            if self._dev else "Flash the lights with the music")
        beat_send = Gtk.Button(label="Send")
        beat_send.connect("clicked", lambda _button: self._send_beat())
        self.beat_switch.add_suffix(beat_send)
        self.theme_group.add(self.beat_switch)
        self.add(self.theme_group)

        self.jelly_group = Adw.PreferencesGroup()
        self.jelly_group.set_title("Jellybean")
        self.jelly_group.set_description(
            "Theme 26. The PL7 advertises colours 20..25." if self._dev
            else "A colour that bounces with the music.")

        self.color_row = Adw.ComboRow()
        self.color_row.set_title("Colour")
        self.jelly_group.add(self.color_row)

        self.speed_row = Adw.ComboRow()
        self.speed_row.set_title("Speed")
        self.speed_row.set_model(
            Gtk.StringList.new([label for _value, label in _SPEEDS]))
        self.speed_row.set_selected(0)
        self.jelly_group.add(self.speed_row)

        self.jelly_beat = Adw.SwitchRow()
        self.jelly_beat.set_title("Beat")
        self.jelly_group.add(self.jelly_beat)

        self.current_jelly_row = Adw.ActionRow()
        self.current_jelly_row.set_title("Current Jellybean state")
        self.current_jelly_row.set_subtitle("unknown")
        self.jelly_group.add(self.current_jelly_row)

        apply_jelly = Gtk.Button(label="Apply Jellybean")
        apply_jelly.add_css_class("suggested-action")
        apply_jelly.connect("clicked", lambda _button: self._apply_jellybean())
        jelly_buttons = Adw.ActionRow()
        jelly_buttons.set_title("Actions")
        jelly_buttons.add_suffix(apply_jelly)
        self.jelly_group.add(jelly_buttons)
        self.add(self.jelly_group)

        self.mood_group = Adw.PreferencesGroup()
        self.mood_group.set_title("Mood lighting")
        self.mood_row = Adw.ActionRow()
        self.mood_row.set_title("Mood controls")
        self.mood_row.set_subtitle("not probed")
        self.mood_group.add(self.mood_row)
        mood_note = Adw.ActionRow()
        mood_note.set_title("Not implemented in this build")
        mood_note.set_subtitle(
            "Mood colour/brightness/party-strobe/candle writes are not "
            "exposed by this GUI.")
        self.mood_group.add(mood_note)
        if self._dev:
            self.add(self.mood_group)

    # -- state ---------------------------------------------------------

    def set_connected(self, connected: bool) -> None:
        for group in (self.theme_group, self.jelly_group):
            group.set_sensitive(connected)

    def refresh(self, snapshot) -> None:
        supported = snapshot.lighting_supported
        theme_signature = (
            tuple(sorted(supported)) if supported is not None else "all")
        if theme_signature != self._theme_signature:
            self._theme_signature = theme_signature
            values = (list(supported) if supported is not None
                      else list(_ALL_THEMES))
            self._populate_combo(self.theme_row, values, self._theme_name,
                                 snapshot.lighting_theme)
            self._theme_values = values
            if supported is None:
                self.theme_note.set_subtitle(
                    "not received; all known themes are listed")
            else:
                self.theme_note.set_subtitle(
                    ", ".join(str(value) for value in supported) or "empty")

        if snapshot.lighting_theme is not None:
            theme = snapshot.lighting_theme
            if self._dev:
                self.current_theme_row.set_subtitle(
                    f"{theme} ({format.lighting_theme_name(theme)})")
            else:
                self.current_theme_row.set_subtitle(
                    format.friendly_name(format.lighting_theme_name(theme),
                                         theme, "LED theme"))
        else:
            self.current_theme_row.set_subtitle(
                "unknown" if self._dev else "Not reported")

        colors = snapshot.lighting_colors.get(int(commands.LightingTheme.JELLYBEAN))
        color_signature = (tuple(sorted(colors)) if colors is not None
                           else "all")
        if color_signature != self._color_signature:
            self._color_signature = color_signature
            values = list(colors) if colors is not None else list(_ALL_COLORS)
            current_color = (snapshot.jellybean.color
                             if snapshot.jellybean is not None else None)
            self._populate_combo(self.color_row, values, self._color_name,
                                 current_color, prefix="Colour")
            self._color_values = values

        if snapshot.jellybean is None:
            self.current_jelly_row.set_subtitle(
                "unknown" if self._dev else "Not reported")
        else:
            jellybean = snapshot.jellybean
            speed_label = next(
                (label for value, label in _SPEEDS
                 if value == jellybean.speed), str(jellybean.speed))
            if self._dev:
                self.current_jelly_row.set_subtitle(
                    f"speed {speed_label}, "
                    f"beat {'on' if jellybean.beat else 'off'}, "
                    f"{jellybean.color} "
                    f"({format.jellybean_color_name(jellybean.color)})")
            else:
                colour = format.friendly_name(
                    format.jellybean_color_name(jellybean.color),
                    jellybean.color, "Colour")
                self.current_jelly_row.set_subtitle(
                    f"{colour} · {speed_label}, "
                    f"beat {'on' if jellybean.beat else 'off'}")

        if snapshot.mood_supported is None:
            self.mood_row.set_subtitle("not probed")
        elif snapshot.mood_supported:
            self.mood_row.set_subtitle("advertised by the speaker")
        else:
            self.mood_row.set_subtitle(
                "not advertised by this speaker; mood writes are refused")

    # -- helpers -------------------------------------------------------

    def _populate_combo(self, row: Adw.ComboRow, values: list[int],
                        namer, current: int | None = None,
                        prefix: str = "Theme") -> None:
        if self._dev:
            labels = [f"{value}  {namer(value)}" for value in values]
        else:
            labels = [format.friendly_name(namer(value), value, prefix)
                      for value in values]
        row.set_model(Gtk.StringList.new(labels))
        if current is not None and current in values:
            row.set_selected(values.index(current))
        elif values:
            row.set_selected(0)

    @staticmethod
    def _theme_name(value: int) -> str:
        return format.lighting_theme_name(value)

    @staticmethod
    def _color_name(value: int) -> str:
        return format.jellybean_color_name(value)

    def _selected_value(self, row: Adw.ComboRow,
                        values: list[int]) -> int | None:
        index = row.get_selected()
        if not 0 <= index < len(values):
            return None
        return values[index]

    # -- actions -------------------------------------------------------

    def _apply_theme(self) -> None:
        theme = self._selected_value(self.theme_row, self._theme_values)
        if theme is None:
            self._window.show_toast("No theme selected")
            return
        self._window.send_actions(commands.lighting_theme(theme))

    def _send_beat(self) -> None:
        self._window.send_actions(
            commands.party_beat(self.beat_switch.get_active()))

    def _apply_jellybean(self) -> None:
        color = self._selected_value(self.color_row, self._color_values)
        if color is None:
            self._window.show_toast("No Jellybean colour selected")
            return
        speed_index = self.speed_row.get_selected()
        speed = (_SPEEDS[speed_index][0] if 0 <= speed_index < len(_SPEEDS)
                 else 0)
        self._window.send_actions(
            commands.jellybean(color, speed, self.jelly_beat.get_active()))

    def _refresh(self) -> None:
        self._window.send_actions(commands.lighting_refresh())
