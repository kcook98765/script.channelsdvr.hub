"""Closed presentation choices. Saved setting values never become paths."""
from dataclasses import dataclass


@dataclass(frozen=True)
class HubTheme:
    layout: str
    prefix: str
    now_texture: str

    def texture(self, name):
        return self.prefix + name


CLASSIC = HubTheme('ChannelsDvr.xml', '', 'nav-active.png')
HIGH_CONTRAST = HubTheme('ChannelsDvrContrast.xml', 'contrast-', 'contrast-now.png')

PURPLE = HubTheme('ChannelsDvrPurple.xml', 'purple-', 'purple-now.png')
TEAL = HubTheme('ChannelsDvrTeal.xml', 'teal-', 'teal-now.png')
AMBER = HubTheme('ChannelsDvrAmber.xml', 'amber-', 'amber-now.png')
FOREST = HubTheme('ChannelsDvrForest.xml', 'forest-', 'forest-now.png')
ROSE = HubTheme('ChannelsDvrRose.xml', 'rose-', 'rose-now.png')
DEFAULT = PURPLE
THEME_CHOICES = {'purple': PURPLE, 'default': CLASSIC, 'high-contrast': HIGH_CONTRAST, 'teal': TEAL,
                 'amber': AMBER, 'forest': FOREST, 'rose': ROSE}


def select_theme(value):
    return THEME_CHOICES.get(value, DEFAULT) if type(value) is str else DEFAULT
