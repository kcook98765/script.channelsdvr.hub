"""Original Hub alpha artwork from solid colours and rectangles; no image inputs.

SPDX-License-Identifier: MIT
Run with --check to compare, or --write to update this checkout's PNGs and theme layouts.
This tool never reads historical packages or downloads third-party assets.
"""
import argparse
import re
from pathlib import Path
import struct
import zlib


ROOT = Path(__file__).resolve().parents[1] / 'script.channelsdvr.hub'
BACKGROUND = (15, 20, 31)
CELL = (38, 49, 68)
GAP = (24, 33, 49)
SELECTED = (30, 78, 150)
NAV_SURFACE = (23, 31, 47)
NAV_FOCUS = (37, 78, 146)
NAV_ACTIVE = (112, 193, 255)
CONTRAST = {
    'background': (5, 6, 8),
    'cell': (28, 31, 37),
    'gap': (14, 16, 20),
    'selected': (18, 104, 205),
    'nav-surface': (9, 11, 17),
    'nav-focus': (50, 38, 9),
    'nav-active': (145, 218, 255),
    'now': (120, 226, 255),
}

# Each generated theme shares layout, control IDs and actions with Default.
THEMES = {
    'contrast': ('ChannelsDvrContrast.xml', CONTRAST, (255, 224, 98),
                 ('FFE9F7FF', 'FFF2FAFF', 'FFFFFF98')),
    'purple': ('ChannelsDvrPurple.xml', {
        'background': (20, 12, 30), 'cell': (39, 27, 56), 'gap': (27, 18, 43),
        'selected': (128, 89, 182), 'nav-surface': (33, 22, 50),
        'nav-focus': (54, 33, 79), 'nav-active': (214, 185, 255), 'now': (225, 187, 255),
    }, (202, 150, 255), ('FFE8DFF5', 'FFF1E8FC', 'FFF0CDFF')),
    'teal': ('ChannelsDvrTeal.xml', {
        'background': (6, 23, 26), 'cell': (15, 36, 40), 'gap': (9, 30, 34),
        'selected': (9, 124, 110), 'nav-surface': (10, 34, 39),
        'nav-focus': (18, 57, 61), 'nav-active': (137, 241, 217), 'now': (117, 241, 211),
    }, (106, 223, 204), ('FFD7F1EC', 'FFEAFAF8', 'FFB7FBE9')),
    'amber': ('ChannelsDvrAmber.xml', {
        'background': (24, 17, 12), 'cell': (43, 31, 18), 'gap': (34, 24, 15),
        'selected': (149, 102, 26), 'nav-surface': (35, 25, 15),
        'nav-focus': (56, 36, 14), 'nav-active': (249, 198, 104), 'now': (252, 211, 133),
    }, (251, 194, 91), ('FFF4E1C7', 'FFFFEFDB', 'FFFBDC9F')),
    'forest': ('ChannelsDvrForest.xml', {
        'background': (12, 24, 17), 'cell': (20, 36, 26), 'gap': (14, 29, 20),
        'selected': (45, 126, 66), 'nav-surface': (16, 32, 23),
        'nav-focus': (27, 52, 34), 'nav-active': (157, 226, 145), 'now': (174, 239, 155),
    }, (143, 221, 142), ('FFDDEEDC', 'FFEDF9EA', 'FFDBF6BC')),
    'rose': ('ChannelsDvrRose.xml', {
        'background': (29, 14, 22), 'cell': (44, 24, 35), 'gap': (34, 18, 28),
        'selected': (164, 86, 111), 'nav-surface': (38, 20, 32),
        'nav-focus': (62, 33, 50), 'nav-active': (255, 173, 192), 'now': (255, 185, 205),
    }, (255, 170, 198), ('FFF3DCE4', 'FFFAEAF0', 'FFFFD9B9')),
}


def chunk(kind, data):
    return (struct.pack('>I', len(data)) + kind + data
            + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff))


def png(width, height, pixels, *, alpha=False):
    stride = width * (4 if alpha else 3)
    if len(pixels) != stride * height:
        raise ValueError('Unexpected pixel count')
    rows = b''.join(b'\0' + pixels[y * stride:(y + 1) * stride]
                    for y in range(height))
    header = struct.pack('>IIBBBBB', width, height, 8, 6 if alpha else 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', zlib.compress(rows, 9)) + chunk(b'IEND', b''))


def guide_job_icons():
    # Render at 2x for filtering. The dark contour retains contrast on a focused cell.
    for filename, color, skip in (('guide-record-dot.png', (255, 101, 107), False),
                                  ('guide-skip-circle.png', (255, 211, 106), True)):
        pixels = bytearray()
        for y in range(-22, 22):
            for x in range(-22, 22):
                radius2 = (x + .5) ** 2 + (y + .5) ** 2
                if radius2 <= 19 ** 2:
                    colored = radius2 <= 15 ** 2 and (
                        not skip or radius2 >= 10 ** 2 or abs(x + y + 1) <= 4)
                    pixels.extend((*color, 255) if colored else (20, 17, 22, 255))
                else:
                    pixels.extend((0, 0, 0, 0))
        yield 'resources/skins/Default/media/' + filename, png(44, 44, pixels, alpha=True)


def artwork():
    pixels = bytearray(bytes((15, 24, 36)) * 512 * 512)

    def rectangle(left, top, right, bottom, colour):
        row = bytes(colour) * (right - left)
        for y in range(top, bottom):
            start = (y * 512 + left) * 3
            pixels[start:start + len(row)] = row

    # Independently specified geometry: a header and nine separate tiles.
    rectangle(80, 88, 432, 104, (20, 117, 171))
    for row, top in enumerate((144, 240, 336)):
        for col, left in enumerate((80, 208, 336)):
            colour = (32, 151, 190) if (row, col) == (0, 0) else (20, 117, 171)
            rectangle(left, top, left + 96, top + 64, colour)
    output = {'resources/icon.png': png(512, 512, pixels)}
    for name, colour in [('background', BACKGROUND), ('cell', CELL),
                         ('gap', GAP), ('selected', SELECTED),
                         ('nav-surface', NAV_SURFACE), ('nav-focus', NAV_FOCUS),
                         ('nav-active', NAV_ACTIVE)]:
        output[f'resources/skins/Default/media/{name}.png'] = png(
            8, 8, bytes(colour) * 64)
    for theme, (_, colours, focus_edge, _) in THEMES.items():
        for name, colour in colours.items():
            if name == 'nav-focus':
                # Kodi nine-slice keeps the bright outline finite on widescreen.
                edge = bytes(focus_edge)
                interior = bytes(colour)
                pixels = b''.join(edge if min(x,y,23-x,23-y) < 3 else interior
                                  for y in range(24) for x in range(24))
                blob = png(24, 24, pixels)
            else:
                blob = png(8, 8, bytes(colour) * 64)
            output[f'resources/skins/Default/media/{theme}-{name}.png'] = blob
    return output


def theme_layout(primary, theme):
    _, colours, _, text_colours = THEMES[theme]
    # Same geometry, actions, text labels and focus IDs as the primary XML.
    # Match only literal owned textures; do not change any arbitrary XML node.
    text = primary.decode('utf-8')
    names = '|'.join(sorted(colours.keys() - {'now'}))
    pattern = rf'<(texture|texturefocus|texturenofocus)>(?P<name>{names})\.png</\1>'
    def transform(match):
        tag, name = match.group(1, 'name')
        if tag == 'texturefocus':
            # The transparent synthetic focus target must remain unaltered
            # except for its dark texture; only actual buttons gain an outline.
            if name in ('nav-focus', 'selected'):
                return f'<texturefocus border="8">{theme}-nav-focus.png</texturefocus>'
        return f'<{tag}>{theme}-{name}.png</{tag}>'
    text = re.sub(pattern, transform, text)
    for base, alternative in zip(('FFB6C8DB', 'FFD7E4F2', 'FFFFE5A3'), text_colours):
        text = text.replace(f'<textcolor>{base}</textcolor>', f'<textcolor>{alternative}</textcolor>')
    return text.encode('utf-8')


def preview_layout():
    """Guide miniatures share the shipped textures and text palettes."""
    from xml.sax.saxutils import escape
    themes = ('purple', '', 'contrast', 'teal', 'amber', 'forest', 'rose')

    def geometry(left, top, width, height):
        return f'<left>{left}</left><top>{top}</top><width>{width}</width><height>{height}</height>'

    def label(content, x, y, w, h, *, ident=None, colour='FFFFFFFF', font='font13'):
        key = f' id="{ident}"' if ident is not None else ''
        return (f'<control type="label"{key}>' + geometry(x,y,w,h)
                + f'<font>{font}</font><textcolor>{colour}</textcolor><label>{escape(content)}</label></control>')

    def art(texture, x,y,w,h):
        return '<control type="image">' + geometry(x,y,w,h) + f'<texture>{texture}.png</texture></control>'

    def setting_label(i):
        return f'$ADDON[script.channelsdvr.hub {i}]'

    rows = ['<?xml version="1.0" encoding="UTF-8"?>',
            '<window><defaultcontrol always="true">200</defaultcontrol><controls>',
            art('background',0,0,1920,1080),
            label('',80,55,1700,75,ident=100),
            label('',80,130,1700,55,ident=101,colour='FFD7E4F2'),
            label('',80,960,1760,55,ident=102,colour='FFD7E4F2')]
    for i in range(8):
        ident = 200+i
        y = 232+81*i if i < 7 else 835
        rows.append(f'<control type="button" id="{ident}">' + geometry(80,y,510,67)
                    + '<textoffsetx>22</textoffsetx><font>font13</font><textcolor>FFFFFFFF</textcolor>'
                    + '<focusedcolor>FFFFFFFF</focusedcolor><label></label>'
                    + '<texturefocus border="8">contrast-nav-focus.png</texturefocus><texturenofocus>cell.png</texturenofocus>'
                    + f'<onup>{200+max(0,i-1)}</onup><ondown>{200+min(7,i+1)}</ondown>'
                    + f'<onleft>{ident}</onleft><onright>{ident}</onright></control>')
    for i, theme in enumerate(themes):
        prefix = f'{theme}-' if theme else ''
        muted, _, rating = THEMES[theme][3] if theme else ('FFB6C8DB', 'FFD7E4F2', 'FFFFE5A3')
        rows.extend([
            f'<control type="group"><visible>Control.HasFocus({200+i})</visible>',
            art(prefix+'background',650,226,1190,680),
            art(prefix+'nav-surface',666,244,1158,85),
            label(setting_label(31165),696,254,860,60),
            art(prefix+'nav-active',696,317,202,5),
            art(prefix+'gap',666,355,246,220),
            label('5.1',692,375,160,60,colour=muted),
            label('6.1',692,485,160,60,colour=muted),
            art(prefix+'selected',930,355,865,100),
            label(setting_label(31168),960,370,810,75),
            art(prefix+'cell',930,472,865,100),
            label(setting_label(31169),960,487,810,75),
            art(prefix+'cell',666,607,1158,270),
            label(setting_label(31168),696,633,1098,85),
            label(setting_label(31170),696,730,1098,67,colour=rating),
            '</control>',
        ])
    rows.append('</controls></window>')
    return ('\n'.join(rows)+'\n').encode('utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check', action='store_true')
    action.add_argument('--write', action='store_true')
    args = parser.parse_args()
    outputs = artwork()
    outputs.update(guide_job_icons())
    skin = 'resources/skins/Default/1080i/'
    primary = (ROOT / (skin + 'ChannelsDvr.xml')).read_bytes()
    outputs[skin + 'ThemePicker.xml'] = preview_layout()
    for theme, (filename, _, _, _) in THEMES.items():
        outputs[skin + filename] = theme_layout(primary, theme)
    for name, data in outputs.items():
        path = ROOT / name
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError('Linked artwork path forbidden: ' + name)
        if args.write:
            path.write_bytes(data)
        elif path.read_bytes() != data:
            raise ValueError('Generated artwork differs: ' + name)
    print('Original artwork and synchronized theme layouts ' + ('written' if args.write else 'verified'))


if __name__ == '__main__':
    main()
