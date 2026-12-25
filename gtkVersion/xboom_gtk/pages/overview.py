from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from .. import format  # noqa: E402
from ..widgets import BlockRow  # noqa: E402


class OverviewPage(Adw.PreferencesPage):
    """Dashboard of the learned speaker state.

    The debug profile shows the raw counterpart of every value (model byte,
    state byte, counters, hex blocks). The release profile keeps only what a
    user can act on, with names instead of numeric ids.
    """

    def __init__(self, window):
        super().__init__()
        self._window = window
        self._dev = bool(getattr(window, "dev", False))
        self._snapshot = None
        self.blocks_group = None

        device = Adw.PreferencesGroup()
        device.set_title("Device" if self._dev else "Speaker")
        self.model_row = self._make_row("Model")
        self.firmware_row = self._make_row("Firmware")
        self.peer_row = self._make_row("Peer id")
        device.add(self.firmware_row)
        if self._dev:
            device.add(self.model_row)
            device.add(self.peer_row)
        self.add(device)

        volume = Adw.PreferencesGroup()
        volume.set_title("Volume")
        self.volume_state_row = self._make_row("State byte")
        self.volume_max_row = self._make_row("Maximum")
        self.last_volume_row = self._make_row("Last sent")
        self.reported_volume_row = self._make_row(
            "Reported" if self._dev else "Level")
        volume.add(self.reported_volume_row)
        if self._dev:
            volume.add(self.volume_state_row)
            volume.add(self.volume_max_row)
            volume.add(self.last_volume_row)
        self.add(volume)

        state = Adw.PreferencesGroup()
        state.set_title("Learned state" if self._dev else "Speaker state")
        self.theme_row = self._row(state, "Lighting theme")
        self.mood_row = self._row(state, "Lighting mood")
        self.jellybean_row = self._row(state, "Jellybean")
        self.eq_row = self._row(state, "EQ preset")
        self.add(state)

        session = Adw.PreferencesGroup()
        session.set_title("Session")
        self.counters_row = self._make_row("Frames")
        query_button = Gtk.Button(label="Query all" if self._dev
                                  else "Read device state")
        query_button.add_css_class("suggested-action")
        query_button.connect("clicked",
                             lambda _button: self._window.send_full_query())
        self.query_button = query_button
        query_row = Adw.ActionRow()
        query_row.set_title("Read device state")
        query_row.set_subtitle(
            "Sends the read-only controller/device/state/EQ/lighting queries"
            if self._dev else
            "Asks the speaker for its current settings")
        query_row.add_suffix(query_button)
        session.add(query_row)
        if self._dev:
            session.add(self.counters_row)
        self.add(session)

        if self._dev:
            blocks = Adw.PreferencesGroup()
            blocks.set_title("Received blocks")
            blocks.set_description(
                "Unknown fields stay raw. The 38-byte EQ block and capability "
                "blobs are not decoded.")
            self.state_block = BlockRow("State block (0x03)")
            self.eq_block = BlockRow("EQ block (0x67)")
            self.dual_play_block = BlockRow("Dual-play block (0x48)")
            self.lighting_supported = BlockRow("Supported LED themes "
                                               "(0x49 [02])")
            self.mood_list = BlockRow("Mood list (0x69 [02])")
            self.lighting_blocks = BlockRow("Lighting replies")
            for row in (self.state_block, self.eq_block, self.dual_play_block,
                        self.lighting_supported, self.mood_list,
                        self.lighting_blocks):
                blocks.add(row)
            self.blocks_group = blocks
            self.add(blocks)
        else:
            self.state_block = None
            self.eq_block = None
            self.dual_play_block = None
            self.lighting_supported = None
            self.mood_list = None
            self.lighting_blocks = None

    @staticmethod
    def _make_row(title: str) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(title)
        row.set_subtitle("unknown")
        return row

    @classmethod
    def _row(cls, group: Adw.PreferencesGroup, title: str) -> Adw.ActionRow:
        row = cls._make_row(title)
        group.add(row)
        return row

    def set_connected(self, connected: bool) -> None:
        self.query_button.set_sensitive(connected)

    def refresh(self, snapshot) -> None:
        self._snapshot = snapshot
        self.firmware_row.set_subtitle(snapshot.firmware_text)
        self.reported_volume_row.set_subtitle(snapshot.volume_text)

        if self._dev:
            self._refresh_debug(snapshot)
        else:
            self._refresh_friendly(snapshot)

    def _refresh_debug(self, snapshot) -> None:
        self.model_row.set_subtitle(f"0x{snapshot.model:02x}")
        self.peer_row.set_subtitle(
            f"0x{snapshot.peer_id:02x}" if snapshot.peer_id is not None
            else "unknown")
        self.volume_state_row.set_subtitle(f"0x{snapshot.volume_state:02x}")
        self.volume_max_row.set_subtitle(str(snapshot.volume_max))
        self.last_volume_row.set_subtitle(
            str(snapshot.last_volume) if snapshot.last_volume is not None
            else "unknown")
        self.theme_row.set_subtitle(
            f"{snapshot.lighting_theme} "
            f"({format.lighting_theme_name(snapshot.lighting_theme)})"
            if snapshot.lighting_theme is not None else "unknown")
        self.mood_row.set_subtitle(
            f"{snapshot.lighting_mood} "
            f"({format.lighting_mood_name(snapshot.lighting_mood)})"
            if snapshot.lighting_mood is not None else "unknown")
        if snapshot.jellybean is None:
            self.jellybean_row.set_subtitle("unknown")
        else:
            jellybean = snapshot.jellybean
            self.jellybean_row.set_subtitle(
                f"speed {jellybean.speed}, "
                f"beat {'on' if jellybean.beat else 'off'}, "
                f"{jellybean.color} "
                f"({format.jellybean_color_name(jellybean.color)})")
        self.eq_row.set_subtitle(
            f"0x{snapshot.eq_preset:02x}"
            if snapshot.eq_preset is not None else "unknown")
        self.counters_row.set_subtitle(
            f"rx {snapshot.rx_count} · tx {snapshot.tx_count}")

        self.state_block.set_data(snapshot.state_block)
        self.eq_block.set_data(snapshot.eq_block)
        self.dual_play_block.set_data(snapshot.dual_play_block)
        self.lighting_supported.set_data(
            bytes(snapshot.lighting_supported)
            if snapshot.lighting_supported is not None else None)
        self.mood_list.set_data(
            bytes(snapshot.mood_list)
            if snapshot.mood_list is not None else None)
        if snapshot.lighting_blocks:
            parts = [
                f"{key:02x}: {format.hex_bytes(block)}"
                for key, block in sorted(snapshot.lighting_blocks.items())
            ]
            self.lighting_blocks.set_text("\n".join(parts))
        else:
            self.lighting_blocks.set_text("not received")

    def _refresh_friendly(self, snapshot) -> None:
        self.theme_row.set_subtitle(
            format.friendly_name(
                format.lighting_theme_name(snapshot.lighting_theme),
                snapshot.lighting_theme, "LED theme")
            if snapshot.lighting_theme is not None else "Not reported")
        self.mood_row.set_subtitle(
            format.friendly_name(
                format.lighting_mood_name(snapshot.lighting_mood),
                snapshot.lighting_mood, "Mood")
            if snapshot.lighting_mood is not None else "Not reported")
        if snapshot.jellybean is None:
            self.jellybean_row.set_subtitle("Not reported")
        else:
            jellybean = snapshot.jellybean
            colour = format.friendly_name(
                format.jellybean_color_name(jellybean.color),
                jellybean.color, "Colour")
            self.jellybean_row.set_subtitle(
                f"{colour} · {format.jellybean_speed_name(jellybean.speed)}, "
                f"beat {'on' if jellybean.beat else 'off'}")
        self.eq_row.set_subtitle(
            format.eq_preset_name(snapshot.eq_preset)
            if snapshot.eq_preset is not None else "Not reported")
