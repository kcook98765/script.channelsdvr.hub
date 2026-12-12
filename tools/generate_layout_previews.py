"""Draw local wireframe previews for the three choices. Pillow is build-time only."""
from pathlib import Path
from PIL import Image, ImageDraw

media = Path(__file__).resolve().parents[1] / 'script.channelsdvr.hub/resources/skins/Default/media'
for mode in ('details', 'posters', 'compact'):
    pic = Image.new('RGB', (550, 308), '#181226')
    d = ImageDraw.Draw(pic)
    d.rounded_rectangle((2, 2, 547, 305), 9, outline='#705589', width=2)
    d.rectangle((17, 16, 532, 37), fill='#29203a')
    for i in range(6):
        x = 25 + 82 * i
        d.rounded_rectangle((x, 22, x + 62, 29), 2, fill='#b7a4cd' if i == 2 else '#766887')
    if mode == 'posters':
        for i in range(5):
            x = 21 + 103 * i
            d.rounded_rectangle((x, 59, x + 94, 216), 4, fill='#443358' if i else '#70518c',
                                outline='#c29ee9' if not i else '#443358', width=2)
            d.ellipse((x + 50, 78, x + 75, 103), fill='#dbc190')
            d.polygon(((x + 8, 176), (x + 44, 102), (x + 85, 176)), fill='#8f73a6')
            d.rectangle((x + 10, 191, x + 73, 197), fill='#cebfe0')
    else:
        count, height, gap = (6, 21, 28) if mode == 'details' else (9, 14, 19)
        for i in range(count):
            y = 53 + gap * i
            d.rounded_rectangle((17, y, 532, y + height), 3, fill='#392b50' if i else '#70518c')
            d.rectangle((30, y + 5, 140 + (i % 3) * 31, y + 8), fill='#dac8eb')
            if mode == 'details':
                d.rectangle((30, y + 13, 105, y + 15), fill='#9e8bb3')
            else:
                d.rectangle((396, y + 5, 497, y + 8), fill='#9e8bb3')
    d.rounded_rectangle((17, 232, 532, 290), 4, fill='#29203a')
    d.rectangle((28, 240, 61, 281), fill='#70518c')
    for y, right in ((242, 204), (254, 376), (266, 319)):
        d.rectangle((77, y, right, y + 4), fill='#b7a4cd')
    pic.save(media / f'layout-{mode}.png', optimize=True)
