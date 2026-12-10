"""Closed presentation choices. Saved setting values never become paths."""
from dataclasses import dataclass


@dataclass(frozen=True)
class HubTheme:
    layout: str
    prefix: str
    active_text: str
    now_texture: str

    def texture(self, name):
        return self.prefix + name


DEFAULT = HubTheme('ChannelsDvr.xml', '', 'FFDEB560', 'selected.png')
HIGH_CONTRAST = HubTheme('ChannelsDvrContrast.xml', 'contrast-', 'FFFFFF98', 'contrast-now.png')


def select_theme(value):
    return HIGH_CONTRAST if type(value) is str and value == 'high-contrast' else DEFAULT
