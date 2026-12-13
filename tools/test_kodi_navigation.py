"""Drive Kodi's Hub via the isolated synthetic Pass Studio fixture launcher.

Pass this file as the driver argument to a copy of the native template's
launch.sh. The launcher supplies explore.py, rpc.py and a fresh Kodi profile.
"""

import ipaddress
from pathlib import Path
import socket
from time import monotonic, sleep
from xml.etree import ElementTree as ET


ADDON = 'script.channelsdvr.hub'
HUB = 13000


def require_fixture():
    home = Path.home()
    if home != Path('/home/kodi') or not Path('/fixture/server.py').is_file() or not Path('fixture.log').is_file():
        raise RuntimeError('Run in the isolated synthetic Kodi harness.')
    settings = home / '.kodi' / 'userdata' / 'addon_data' / ADDON / 'settings.xml'
    origin = ET.parse(settings).findtext("./setting[@id='server_origin']")
    address = ipaddress.IPv4Address(socket.gethostbyname(socket.gethostname()))
    if origin != f'http://{address}:8089' or address.is_global:
        raise RuntimeError('The add-on must point at the same container’s synthetic server.')


def main():
    require_fixture()
    from explore import go, key, ui
    from rpc import rpc

    def wait(predicate, description):
        deadline = monotonic() + 15
        while monotonic() < deadline:
            if predicate():
                return
            sleep(.15)
        raise AssertionError((description, ui(), label(112)))

    def label(ident):
        name = f'Control.GetLabel({ident})'
        return rpc('XBMC.GetInfoLabels', labels=[name])[name]

    def flag(kind, ident):
        name = f'Control.{kind}({ident})'
        return rpc('XBMC.GetInfoBooleans', booleans=[name])[name]

    def focus(ident, direction='Right'):
        for _ in range(8):
            if flag('HasFocus', ident):
                return
            key(direction)
        raise AssertionError((f'Focus on {ident}', ui()))

    def select_named(name):
        for _ in range(14):
            if name.casefold() in (ui()['currentcontrol'].get('label') or '').casefold():
                key('Select')
                return
            key('Down')
        raise AssertionError((f'Menu item {name}', ui()))

    def hub_focus(ident):
        wait(lambda: ui()['currentwindow']['id'] == HUB and flag('HasFocus', ident), f'Hub focus {ident}')

    def modal():
        wait(lambda: ui()['currentwindow']['id'] != HUB, 'Native modal')

    def search_for(term):
        key('Select')
        modal()
        if ui()['currentwindow']['id'] != 10103:
            select_named('Enter search')
        wait(lambda: ui()['currentwindow']['id'] == 10103, 'Search keyboard')
        rpc('Input.SendText', text=term, done=True)
        hub_focus(100)

    def focus_reveal():
        for _ in range(36):
            if not flag('HasFocus', 100):
                focus(302)
                return
            rpc('Input.ExecuteAction', action='pagedown')
            key('Down')
        raise AssertionError(('Search result action rail', ui()))

    rpc('Addons.SetAddonEnabled', addonid=ADDON, enabled=True)

    go('Guide')
    wait(lambda: bool(label(150)) and 'Preparing guide' not in label(150), 'Guide listings')
    hub_focus(100)
    airing = label(150), label(151)
    key('Select')
    focus(304)
    key('Select')
    modal()
    select_named('Search programmes')
    hub_focus(306)
    assert label(221).startswith('> '), label(221)
    search_for(airing[0])
    query = label(112)
    focus_reveal()
    key('Select')
    hub_focus(100)
    key('Back')
    hub_focus(201)
    key('Back')
    hub_focus(302)
    assert label(112) == query, label(112)
    key('Back')
    hub_focus(304)
    assert (label(150), label(151)) == airing
    key('Back')
    hub_focus(100)
    assert (label(150), label(151)) == airing
    key('Back')
    hub_focus(201)
    print('Guide Search and result Back restored the query and original airing.', flush=True)

    go('Recordings')
    wait(lambda: 'TV Shows' in label(221), 'Library tabs')
    assert not flag('IsVisible', 224)
    key('Down')  # Leave the primary Library tab before crossing local tabs.
    focus(222)
    key('Select')
    key('Down')
    key('Down')
    library_row = label(331)
    assert library_row
    focus(320)
    focus(303)
    key('Select')
    wait(lambda: label(222).startswith('> '), 'Recordings Search filter')
    key('Back')
    hub_focus(303)
    assert label(222).startswith('> ') and label(331) == library_row
    print('Library Search Back restored the selected Movies row and Search button.', flush=True)

    mutations = ('"POST /dvr/rules/new', '"PUT ', '"DELETE ', '"POST /dvr/jobs')
    assert not any(marker in Path('fixture.log').read_text() for marker in mutations)
    assert not rpc('Player.GetActivePlayers')


if __name__ == '__main__':
    main()
