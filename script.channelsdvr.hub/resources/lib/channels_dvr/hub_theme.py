"""Closed presentation choices. Saved setting values never become paths."""
from dataclasses import dataclass


@dataclass(frozen=True)
class HubTheme:
    layout: str
    prefix: str
    now_texture: str

    def texture(self, name):
        return self.prefix + name


DEFAULT = HubTheme('ChannelsDvr.xml', '', 'nav-active.png')
HIGH_CONTRAST = HubTheme('ChannelsDvrContrast.xml', 'contrast-', 'contrast-now.png')

PURPLE = HubTheme('ChannelsDvrPurple.xml', 'purple-', 'purple-now.png')
TEAL = HubTheme('ChannelsDvrTeal.xml', 'teal-', 'teal-now.png')
THEME_CHOICES = {'high-contrast': HIGH_CONTRAST, 'purple': PURPLE, 'teal': TEAL}


def select_theme(value):
    return THEME_CHOICES.get(value, DEFAULT) if type(value) is str else DEFAULT
