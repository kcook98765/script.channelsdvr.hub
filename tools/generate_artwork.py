"""Original Hub alpha artwork from solid colours and rectangles; no image inputs.

SPDX-License-Identifier: MIT
Run with --check to compare, or --write to update this checkout's PNGs and contrast layout.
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


def chunk(kind, data):
    return (struct.pack('>I', len(data)) + kind + data
            + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff))


def png(width, height, pixels):
    if len(pixels) != width * height * 3:
        raise ValueError('Expected RGB pixels')
    rows = b''.join(b'\0' + pixels[y * width * 3:(y + 1) * width * 3]
                    for y in range(height))
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', zlib.compress(rows, 9)) + chunk(b'IEND', b''))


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
    for name, colour in CONTRAST.items():
        if name == 'nav-focus':
            # Kodi nine-slice keeps the bright outline finite on widescreen.
            edge = bytes((255, 224, 98))
            interior = bytes(colour)
            pixels = b''.join(edge if min(x,y,23-x,23-y) < 3 else interior
                              for y in range(24) for x in range(24))
            blob = png(24, 24, pixels)
        else:
            blob = png(8, 8, bytes(colour) * 64)
        output[f'resources/skins/Default/media/contrast-{name}.png'] = blob
    return output


def contrast_layout(primary):
    # Same geometry, actions, text labels and focus IDs as the primary XML.
    # Match only literal owned textures; do not change any arbitrary XML node.
    text = primary.decode('utf-8')
    names = '|'.join(sorted(CONTRAST.keys() - {'now'}))
    pattern = rf'<(texture|texturefocus|texturenofocus)>(?P<name>{names})\.png</\1>'
    def transform(match):
        tag, name = match.group(1, 'name')
        if tag == 'texturefocus':
            # The transparent synthetic focus target must remain unaltered
            # except for its dark texture; only actual buttons gain an outline.
            if name in ('nav-focus', 'selected'):
                return f'<texturefocus border="8">contrast-nav-focus.png</texturefocus>'
        return f'<{tag}>contrast-{name}.png</{tag}>'
    text = re.sub(pattern, transform, text)
    text = text.replace('<textcolor>FFB6C8DB</textcolor>', '<textcolor>FFE9F7FF</textcolor>')
    text = text.replace('<textcolor>FFD7E4F2</textcolor>', '<textcolor>FFF2FAFF</textcolor>')
    text = text.replace('<textcolor>FFDEB560</textcolor>', '<textcolor>FFFFFF98</textcolor>')
    return text.encode('utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check', action='store_true')
    action.add_argument('--write', action='store_true')
    args = parser.parse_args()
    outputs = artwork()
    skin = 'resources/skins/Default/1080i/'
    outputs[skin + 'ChannelsDvrContrast.xml'] = contrast_layout((ROOT / (skin + 'ChannelsDvr.xml')).read_bytes())
    for name, data in outputs.items():
        path = ROOT / name
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError('Linked artwork path forbidden: ' + name)
        if args.write:
            path.write_bytes(data)
        elif path.read_bytes() != data:
            raise ValueError('Generated artwork differs: ' + name)
    print('Original artwork and synchronized contrast layout ' + ('written' if args.write else 'verified'))


if __name__ == '__main__':
    main()
