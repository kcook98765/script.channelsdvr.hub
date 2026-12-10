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

THEME_LABELS = {'purple': 'hub_theme_purple', 'default': 'hub_theme_default',
                'high-contrast': 'hub_theme_contrast', 'teal': 'hub_theme_teal',
                'amber': 'hub_theme_amber', 'forest': 'hub_theme_forest', 'rose': 'hub_theme_rose'}
THEME_CONTROL_IDS = dict(zip(range(200, 207), THEME_CHOICES))


def select_theme(value):
    return THEME_CHOICES.get(value, DEFAULT) if type(value) is str else DEFAULT
