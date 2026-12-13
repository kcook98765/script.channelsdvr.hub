# Hub theme presentation

The seven choices in Settings → Appearance & Defaults → Hub theme display
bundled stills while focused. The captures use the actual Hub Guide in a
disposable Kodi 21.3 profile with a synthetic DVR, sample schedules and
original fixture artwork. No household listing, address or viewing data is
included. The screenshots are intentionally not updated from the live DVR.
Moving the highlight cannot save or apply a theme. OK saves for the next Hub
launch. Back and Close keep the saved theme and return to the same tile.

The soft, original backdrops stay in the outer margins; text rests against
dark surfaces. High Contrast keeps a solid background. Kodi nine-slice
textures keep the small corner radius on the Guide details panel, picker
frame and focused buttons. The Guide grid and its click targets stay square;
this does not change layout, input handling or load remote artwork.

For refreshed previews, capture the Guide at 1280×720 using the same
synthetic fixture for all seven themes. Save the PNGs as purple, default,
high-contrast, teal, amber, forest and rose, then run
`python3 tools/import_theme_captures.py DIRECTORY`. The output is seven
local 960×540 JPEGs with stripped metadata and an 80 KiB cap per file. Pillow
is a development dependency only. The package tool permits only those seven
JPEG paths. Regenerate original frame and background textures and XML with
`python3 tools/generate_artwork.py --write`.
