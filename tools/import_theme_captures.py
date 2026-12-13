"""Encode the seven actual 1280×720 Kodi fixture captures as bounded stills.

Input must be the synthetic, isolated Guide capture session, never a household
profile. Uses Pillow on the development host only; the add-on just ships JPEGs.
"""
import argparse
from pathlib import Path
from io import BytesIO
from PIL import Image

THEMES = ('purple', 'default', 'high-contrast', 'teal', 'amber', 'forest', 'rose')
MEDIA = (Path(__file__).resolve().parents[1] /
         'script.channelsdvr.hub/resources/skins/Default/media')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fixture_captures', type=Path)
    source = parser.parse_args().fixture_captures
    pending = {}
    for name in THEMES:
        path = source / f'{name}.png'
        if path.is_symlink() or path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError(f'Invalid capture {path.name}')
        with Image.open(path, formats=('PNG',)) as image:
            if image.size != (1280, 720):
                raise ValueError(f'Unexpected screenshot geometry: {path.name}')
            thumb = image.convert('RGB').resize((960, 540), Image.Resampling.LANCZOS)
        for quality in range(90, 59, -5):
            target = BytesIO()
            thumb.save(target, 'JPEG', quality=quality, optimize=True)
            if len(target.getvalue()) < 80 * 1024:
                pending[name] = target.getvalue()
                break
        else:
            raise ValueError(f'Could not fit image budget: {path.name}')
    if len(set(pending.values())) != len(THEMES):
        raise ValueError('Capture variants must be distinct')
    for name, data in pending.items():
        (MEDIA / f'theme-preview-{name}.jpg').write_bytes(data)
        print(f'{name}: {len(data)} bytes')


if __name__ == '__main__':
    main()
