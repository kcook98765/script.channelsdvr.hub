"""Static package/offline boundary checks. Never import an entry point or Kodi."""

import ast
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET


ADDON = Path(__file__).resolve().parents[1] / "script.channelsdvr.hub"
LIB = ADDON / "resources/lib/channels_dvr"
SKIN = ADDON / "resources/skins/Default"
THEME_NAMES = ('purple', 'default', 'high-contrast', 'teal', 'amber', 'forest', 'rose')
THEME_STILLS = {SKIN / 'media' / f'theme-preview-{name}.jpg' for name in THEME_NAMES}
BOOKMARK_STORAGE = LIB / "bookmark_storage.py"
BOOKMARK_WRITES = {
    "os.mkdir": "os.mkdir(self._directory, mode=448)",  # 0o700
    "tempfile.NamedTemporaryFile": ("tempfile.NamedTemporaryFile(mode='wb', dir=self._directory, "
                                    "prefix='.bookmark-', suffix='.tmp', delete=False)"),
    "stream.write": "stream.write(payload)",
    "stream.flush": "stream.flush()",
    "os.fsync": "os.fsync(stream.fileno())",
    "os.replace": "os.replace(temp_path, self._path)",
    "os.unlink": "os.unlink(temp_path)",
}


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return ""


def statement_tree(source):
    return ast.dump(ast.parse(source).body[0])


def expression_tree(source):
    return ast.dump(ast.parse(source, mode='eval').body)


class PackageTests(unittest.TestCase):
    def assert_statement(self, node, source):
        self.assertEqual(ast.dump(node), statement_tree(source))

    def assert_expression(self, node, source):
        self.assertEqual(ast.dump(node), expression_tree(source))

    def assert_exact_file(self, relative):
        """Check each path component's spelling even on case-insensitive mounts."""
        current = ADDON
        for component in Path(relative).parts:
            self.assertNotIn(component, ("..", "."), relative)
            self.assertIn(component, [p.name for p in current.iterdir()],
                          f"Missing or incorrectly cased package path: {relative}")
            current = current / component
        self.assertTrue(current.is_file(), f"Not a package file: {relative}")

    def python_sources(self):
        for path in sorted(ADDON.rglob("*.py")):
            yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    def test_manifest_identity_python_dependency_and_entry_paths(self):
        root = ET.parse(ADDON / "addon.xml").getroot()
        self.assertEqual(root.tag, "addon")
        self.assertEqual(root.get("id"), "script.channelsdvr.hub")
        self.assertEqual(root.get("version"), "0.5.1")
        self.assertIn("0.5.1 Alpha", root.findtext("extension/news"))
        self.assertEqual([(n.get("addon"), n.get("version")) for n in root.findall("requires/import")],
                         [("xbmc.python", "3.0.0")])
        entries = {n.get("point"): n for n in root.findall("extension")}
        self.assertEqual(set(entries), {"xbmc.python.script", "xbmc.addon.metadata"})
        for point, filename in (("xbmc.python.script", "default.py"),):
            self.assertEqual(entries[point].get("library"), filename)
            self.assert_exact_file(filename)
        self.assertIsNone(entries['xbmc.python.script'].find('provides'))

    def test_manifest_asset_paths_exist_with_exact_case(self):
        root = ET.parse(ADDON / "addon.xml").getroot()
        assets = root.findall("extension/assets/*")
        self.assertTrue(assets)
        for node in assets:
            with self.subTest(asset=node.text):
                self.assert_exact_file(node.text)

    def test_gallery_manifest_and_readme_use_the_same_bounded_hd_captures(self):
        root = ET.parse(ADDON / "addon.xml").getroot()
        gallery = {node.text for node in root.findall("extension/assets/screenshot")}
        names = {'guide', 'dashboard', 'theme-preview', 'passes'}
        self.assertEqual(gallery, {'resources/screenshots/' + name + '.png' for name in names})
        self.assertEqual({str(x.relative_to(ADDON)) for x in (ADDON / 'resources/screenshots').iterdir()}, gallery)
        intro = (ADDON.parent / 'README.md').read_text()
        total = 0
        for name in gallery:
            raw = (ADDON / name).read_bytes()
            self.assertEqual(raw[:8], bytes.fromhex('89504e470d0a1a0a'))
            self.assertEqual(raw[12:16], b'IHDR')
            expected_resolution = (1280, 720) if name.endswith(('/guide.png', '/theme-preview.png')) else (1920, 1080)
            self.assertEqual((int.from_bytes(raw[16:20], 'big'), int.from_bytes(raw[20:24], 'big')),
                             expected_resolution)
            self.assertIn('script.channelsdvr.hub/' + name, intro)
            total += len(raw)
        self.assertLess(total, 768 * 1024)

    def assert_library_row_texture(self, root):
        # Dynamic textures are still confined to exact Details/Poster row
        # controls and the same local no-cover fallback in both states.
        expected = {'$INFO[ListItem.Art(thumb)]'}
        nodes = [n for n in root.iter('texture') if n.text in expected]
        allowed = []
        for ident in ('330', '350'):
            container = root.find(f".//control[@id='{ident}']")
            for state in ('itemlayout', 'focusedlayout'):
                art = [n for n in container.find(state).iter('texture') if n.text in expected]
                self.assertEqual(len(art), 1)
                allowed.extend(art)
        self.assertEqual(nodes, allowed)
        for node in nodes:
            self.assertEqual(node.get('fallback'), 'settings-dvr.png')
            self.assert_exact_file('resources/skins/Default/media/' + node.get('fallback'))
        return expected

    def test_recording_details_use_the_banner_space_in_all_themes(self):
        for path in (SKIN / "1080i").glob('ChannelsDvr*.xml'):
            with self.subTest(theme=path.name):
                root = ET.parse(path)
                def bounds(ident):
                    node = root.find(f".//control[@id='{ident}']")
                    top, height = (int(node.findtext(part)) for part in ('top', 'height'))
                    return top, top + height
                panel, title, details = (bounds(ident) for ident in (333, 331, 332))
                self.assertEqual(panel, (821, 1040))
                self.assertLessEqual(bounds(330)[1], panel[0])
                self.assertLessEqual(bounds(350)[1], panel[0])
                self.assertTrue(panel[0] < title[0] < details[0] < details[1] < panel[1])
                self.assertGreaterEqual(details[1] - details[0], 150)

    def test_poster_selection_outlines_all_four_edges_in_all_themes(self):
        for path in (SKIN / "1080i").glob('ChannelsDvr*.xml'):
            poster = ET.parse(path).find(".//control[@id='350']")
            for state in ('itemlayout', 'focusedlayout'):
                with self.subTest(theme=path.name, state=state):
                    borders = [n for n in poster.find(state).findall('control')
                               if n.findtext('visible') == 'String.IsEqual(ListItem.Property(HubSelected),1)']
                    self.assertEqual({tuple(int(n.findtext(part)) for part in ('left', 'top', 'width', 'height'))
                                      for n in borders}, {(0, 0, 282, 6), (0, 469, 282, 6),
                                                           (0, 6, 6, 463), (276, 6, 6, 463)})
                    self.assertEqual(len(borders), 4)
                    self.assertTrue(all(n.findtext('texture').endswith('nav-active.png') for n in borders))

    def test_window_xml_path_and_texture_references_exist_with_exact_case(self):
        self.assert_exact_file("resources/skins/Default/1080i/ChannelsDvr.xml")
        root = ET.parse(SKIN / "1080i/ChannelsDvr.xml").getroot()
        textures = {n.text for tag in ("texture", "texturefocus", "texturenofocus")
                    for n in root.iter(tag) if n.text}
        # Dynamic texture names are read from the adapter's actual AST too.
        ui = ast.parse((LIB / "kodi_ui.py").read_text(encoding="utf-8"))
        for node in ast.walk(ui):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value.endswith(".png"):
                    textures.add(node.value)
        self.assertTrue(textures)
        for texture in sorted(textures - self.assert_library_row_texture(root)):
            with self.subTest(texture=texture):
                self.assert_exact_file(f"resources/skins/Default/media/{texture}")

    def test_settings_grid_glyphs_cover_exact_commands(self):
        from channels_dvr.settings_grid import ICONS
        from channels_dvr.ui_menu import SETTINGS_ROOT, SETTINGS_TOOLS
        self.assertEqual(set(ICONS), dict(SETTINGS_ROOT).keys() | SETTINGS_TOOLS.keys())
        self.assertEqual(len({ICONS[group] for group, _ in SETTINGS_ROOT}), len(SETTINGS_ROOT))
        for name in ICONS.values():
            self.assert_exact_file(f'resources/skins/Default/media/settings-{name}.png')

    def test_themes_are_closed_exact_layout_variants(self):
        import runpy
        from channels_dvr.hub_theme import CLASSIC, DEFAULT, PURPLE, THEME_CHOICES, select_theme
        for unknown in ('', 'High Contrast', None, [], 'file:///tmp/else.xml', '../bad'):
            self.assertIs(select_theme(unknown), DEFAULT)
        generator = runpy.run_path(str(ADDON.parent / 'tools/generate_artwork.py'))
        settings = ET.parse(ADDON / 'resources/settings.xml')
        options = settings.findall(".//setting[@id='hub_theme']//option")
        self.assertEqual([n.text for n in options], list(THEME_CHOICES))
        self.assertEqual(settings.findtext(".//setting[@id='hub_theme']/default"), 'purple')
        self.assertIs(DEFAULT, PURPLE)
        self.assertIs(select_theme('default'), CLASSIC)
        layout = SKIN / '1080i'
        primary_file = layout / CLASSIC.layout
        primary = ET.parse(primary_file)
        for name, content in generator['artwork']().items():
            self.assertEqual((ADDON / name).read_bytes(), content)
        for value, theme in THEME_CHOICES.items():
            with self.subTest(theme=value):
                self.assertIs(select_theme(value), theme)
                if theme is CLASSIC:
                    continue
                palette = theme.prefix.rstrip('-')
                alternate = layout / theme.layout
                self.assertEqual(generator['theme_layout'](primary_file.read_bytes(), palette),
                                 alternate.read_bytes())
                variant = ET.parse(alternate)
                for tag in ('onleft', 'onright', 'onup', 'ondown', 'onclick', 'left', 'top', 'width', 'height'):
                    self.assertEqual([n.text for n in primary.iter(tag)], [n.text for n in variant.iter(tag)])
                native_art = self.assert_library_row_texture(variant.getroot())
                for tag in ('texture', 'texturefocus', 'texturenofocus'):
                    for n in variant.iter(tag):
                        if n.text not in native_art:
                            self.assert_exact_file(f'resources/skins/Default/media/{n.text}')
                self.assertIn(theme.texture('nav-focus.png'), {n.text for n in variant.iter('texturefocus')})
                self.assert_exact_file(f'resources/skins/Default/media/{theme.now_texture}')

    def test_dvr_permissions_are_five_separate_default_off_switches(self):
        from channels_dvr.dvr_write_controls import WRITE_KEYS, DvrWritePolicy
        settings = ET.parse(ADDON / 'resources/settings.xml')
        for key in WRITE_KEYS:
            self.assertEqual(settings.findtext(f".//category[@id='dvr_permissions']//setting[@id='{key}']/default"), 'false')
        policy = DvrWritePolicy()
        self.assertFalse(any(policy.allows(k) for k in WRITE_KEYS))
        policy.refresh(lambda k: True if k == WRITE_KEYS[0] else 'true')
        self.assertEqual([k for k in WRITE_KEYS if policy.allows(k)], [WRITE_KEYS[0]])
        self.assertFalse(policy.allows('unknown'))
        policy.revoke()
        self.assertFalse(policy.allows(WRITE_KEYS[0]))

    def test_matrix_review_is_confined_to_audited_owner_calls(self):
        calls = []
        for path, tree in self.python_sources():
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and dotted(node.func) == 'guarded_confirmation':
                    calls.append(path.name)
                if isinstance(node, ast.Attribute) and node.attr == 'DLG_YESNO_NO_BTN':
                    self.assertIsInstance(node.ctx, ast.Load, str(path))
                if isinstance(node, ast.FunctionDef):
                    self.assertNotEqual(node.name, 'DLG_YESNO_NO_BTN', str(path))
        self.assertCountEqual(calls, ['manual_timer_ui.py', 'playback_ui.py', 'recording_ui.py', 'cache_maintenance_ui.py'])
        root = ET.parse(SKIN / '1080i' / 'MatrixConfirmation.xml')
        self.assertEqual(root.findtext('defaultcontrol'), '100')
        for button_id in ('100', '101'):
            button = root.find(f".//control[@id='{button_id}']")
            self.assertEqual(button.get('type'), 'button')
            self.assertIsNone(button.find('onclick'))
            self.assertEqual([button.findtext(tag) for tag in ('onleft', 'onright', 'onup', 'ondown')],
                             [button_id] * 4)
        self.assertEqual(root.findtext(".//control[@id='201']/pagecontrol"), '202')

    def test_recording_permission_stops_write_before_transport(self):
        from unittest.mock import Mock
        from channels_dvr.dvr_write_controls import DvrWritePolicy, RECORD_CREATE
        from channels_dvr.recording_commands import RecordingError
        from channels_dvr.recording_worker import RecordingWorker, _SessionClient
        policy = DvrWritePolicy()
        worker = RecordingWorker(None, '/unused', write_allowed=policy.allows)
        worker._storage = Mock(side_effect=AssertionError('must not touch storage'))
        for operation in ('schedule', 'cancel'):
            with self.assertRaises(RecordingError) as blocked:
                worker._execute(operation, None, 0, True)
            self.assertEqual(blocked.exception.code, 'write_disabled')
        client = Mock(server_binding_sha256='a' * 64)
        session = _SessionClient(worker, client)
        policy.refresh(lambda key: key == RECORD_CREATE)
        session.create_job('plan', confirmed=True)
        client.create_job.assert_called_once_with('plan', confirmed=True)
        policy.revoke()
        with self.assertRaises(RecordingError):
            session.create_job('plan', confirmed=True)
        self.assertEqual(client.create_job.call_count, 1)

    def test_theme_preview_maps_all_seven_focus_targets_to_shipped_palettes(self):
        import runpy
        from channels_dvr.hub_theme import THEME_CHOICES, THEME_CONTROL_IDS, THEME_LABELS
        generator = runpy.run_path(str(ADDON.parent / 'tools/generate_artwork.py'))
        xml = SKIN / '1080i/ThemePicker.xml'
        self.assertEqual(xml.read_bytes(), generator['preview_layout']())
        root = ET.parse(xml)
        self.assertEqual(tuple(THEME_LABELS), tuple(THEME_CHOICES))
        self.assertEqual(tuple(THEME_CONTROL_IDS.values()), tuple(THEME_CHOICES))
        panes = root.findall(".//control[@type='group']")
        captures = set()
        self.assertEqual(len(panes)-1, len(THEME_CONTROL_IDS))
        for (ident, value), pane in zip(THEME_CONTROL_IDS.items(), panes[:-1]):
            self.assertEqual(pane.findtext('visible'), f'Control.HasFocus({ident})')
            image = pane.find("control[@type='image']")
            name = f'theme-preview-{value}.jpg'
            self.assertEqual(image.findtext('texture'), name)
            self.assertEqual(int(image.findtext('width')) * 9, int(image.findtext('height')) * 16)
            relative = f'resources/skins/Default/media/{name}'
            self.assert_exact_file(relative)
            data = (ADDON / relative).read_bytes()
            self.assertTrue(data.startswith(b'\xff\xd8') and data.endswith(b'\xff\xd9'))
            self.assertLess(len(data), 80 * 1024)
            captures.add(data)
        policy = runpy.run_path(str(ADDON.parent / 'tools/package.py'))
        self.assertEqual(policy['THEME_STILLS'],
                         {f'resources/skins/Default/media/theme-preview-{value}.jpg' for value in THEME_CHOICES})
        for path in policy['THEME_STILLS']:
            self.assertTrue(policy['allowed_runtime_type'](path, '.jpg'))
        self.assertFalse(policy['allowed_runtime_type']('resources/secret.jpg', '.jpg'))
        self.assertEqual(len(captures), len(THEME_CHOICES))
        self.assertEqual(panes[-1].findtext('visible'), 'Control.HasFocus(207)')
        self.assertIsNone(panes[-1].find("control[@type='image']"))

    def test_hub_owned_theme_text_contrast(self):
        import runpy
        palettes = runpy.run_path(str(ADDON.parent / 'tools/generate_artwork.py'))
        def luminance(rgb):
            return sum(weight * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4)
                       for weight, v in zip((0.2126, 0.7152, 0.0722), (c / 255 for c in rgb)))
        def ratio(a, b):
            low, high = sorted(map(luminance, (a, b)))
            return (high + 0.05) / (low + 0.05)
        base_colours = ('FFB6C8DB', 'FFD7E4F2', 'FFFFE5A3')
        base_palette = {key.lower().replace('_', '-'): palettes[key]
                        for key in ('BACKGROUND', 'CELL', 'GAP', 'SELECTED', 'NAV_SURFACE', 'NAV_FOCUS', 'NAV_ACTIVE')}
        themes = {'default': ('ChannelsDvr.xml', base_palette, palettes['NAV_ACTIVE'], base_colours),
                  **palettes['THEMES']}
        for theme, (filename, backgrounds, outline, foregrounds) in themes.items():
            with self.subTest(theme=theme):
                white = (255, 255, 255)
                layout = ET.parse(SKIN / '1080i' / filename)
                for btn in layout.findall(".//control[@type='button']"):
                    if int(btn.get('id', '0')) >= 200:
                        self.assertEqual(btn.findtext('textcolor'), 'FFFFFFFF')
                        self.assertEqual(btn.findtext('focusedcolor'), 'FFFFFFFF')
                for bg, colour in backgrounds.items():
                    if bg not in ('nav-active', 'now'):
                        self.assertGreaterEqual(ratio(white, colour), 4.5, bg)
                light = 0 if theme == 'contrast' else .095
                ceiling = tuple(round(a + (b - a) * light)
                                for a, b in zip(backgrounds['background'], backgrounds['nav-active']))
                for fg in (*foregrounds, 'FFFFFFFF'):
                    self.assertGreaterEqual(ratio(bytes.fromhex(fg[2:]), ceiling), 4.5)
                for fg in foregrounds:
                    for bg in ('background', 'cell', 'gap'):
                        self.assertGreaterEqual(ratio(bytes.fromhex(fg[2:]), backgrounds[bg]), 4.5,
                                                (fg, bg))
                if outline:
                    self.assertGreaterEqual(ratio(outline, backgrounds['nav-focus']), 3)
                if theme != 'default':
                    self.assertGreaterEqual(ratio(backgrounds['selected'], backgrounds['cell']), 3)

    def test_xml_control_ids_unique_and_adapter_labels_exist(self):
        root = ET.parse(SKIN / "1080i/ChannelsDvr.xml").getroot()
        controls = root.findall(".//control[@id]")
        ids = [int(n.get("id")) for n in controls]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(ids), {100, 109, 110, 112, 113, 114, 115, 116, 117, 118, *range(120, 132), *range(140, 144),
                                    *range(150, 165), *range(200, 212), *range(220, 225), 230, 231,
                                    *range(300, 314), *range(320, 322), *range(330, 334), *range(340, 345), 350, *range(400, 406), 420,
                                    *range(450, 456), *range(460, 472)})
        self.assertTrue(all(n.get('type') == 'button' for n in controls
                            if 200 <= int(n.get('id')) <= 321 and not 206 <= int(n.get('id')) <= 211))
        self.assertTrue(all(n.get('type') == 'textbox' for n in controls
                            if 400 <= int(n.get('id')) <= 405))
        for nav_id in range(200, 206):
            tab = root.find(f".//control[@id='{nav_id}']")
            marker = root.find(f".//control[@id='{nav_id+6}']")
            self.assertEqual(marker.get('type'), 'image')
            self.assertEqual(marker.findtext('left'), tab.findtext('left'))
            self.assertEqual(marker.findtext('width'), tab.findtext('width'))
        self.assertEqual(root.find(".//control[@id='420']").get('type'), 'group')

    def test_dvr_tab_visibility_is_owner_managed_and_geometry_scales(self):
        root = ET.parse(SKIN / '1080i/ChannelsDvr.xml').getroot()
        def bounds(ident):
            node = root.find(f'.//control[@id="{ident}"]')
            return node, tuple(int(node.findtext(key)) / 3 for key in ('left', 'top', 'width', 'height'))

        nav, (_, nav_y, _, nav_h) = bounds(203)
        previous_right = 0
        for ident in (230, 231):
            node, (x, y, width, height) = bounds(ident)
            self.assertIsNone(node.find('visible'))
            self.assertIsNone(nav.find('visible'))
            self.assertTrue(all(node.findtext(key) == str(ident) for key in ('onleft', 'onright', 'onup', 'ondown')))
            self.assertLess(previous_right, x)
            self.assertLessEqual(nav_y + nav_h, y)
            self.assertLess(y + height, 250/3)  # row hits start at y=250 in the source grid
            self.assertLess(x + width, 640)
            previous_right = x + width

    def test_guide_skin_positions_share_the_presenter_coordinates(self):
        from channels_dvr.guide_render import AXIS_INSET, AXIS_TOP, GRID_LEFT, GRID_WIDTH, ROW_PITCH, ROW_STATION_NAME_Y, ROW_STATION_SOURCE_Y, ROW_TOP
        root = ET.parse(SKIN / '1080i/ChannelsDvr.xml').getroot()
        controls = {int(n.get('id')): n for n in root.findall('.//control[@id]')}
        self.assertEqual(controls[152].get('type'), 'textbox')
        self.assertEqual(controls[154].get('type'), 'image')
        self.assertEqual(controls[155].get('type'), 'image')
        # Static cap ends exactly where the foreground owner-drawn line begins.
        self.assertEqual(int(controls[154].findtext('top')) + int(controls[154].findtext('height')), ROW_TOP)
        for tick in range(4):
            self.assertEqual(int(controls[140 + tick].findtext('left')), GRID_LEFT + tick * GRID_WIDTH // 4 + AXIS_INSET)
            self.assertEqual(int(controls[140 + tick].findtext('top')), AXIS_TOP)
        for row in range(6):
            self.assertEqual(int(controls[120 + row].findtext('top')), ROW_TOP + row * ROW_PITCH + ROW_STATION_NAME_Y)
            self.assertEqual(int(controls[126 + row].findtext('top')), ROW_TOP + row * ROW_PITCH + ROW_STATION_SOURCE_Y)

    def test_guide_group_contains_the_grid_chrome_and_persistent_info_pane(self):
        from channels_dvr.guide_render import (GRID_LEFT, GRID_WIDTH, GUIDE_ACTION_HEIGHT, GUIDE_ACTION_LEFT,
                                               GUIDE_ACTION_RIGHT, GUIDE_ACTION_TOP, GUIDE_PANEL_BOTTOM, GUIDE_POSTER,
                                               ROW_PITCH, ROW_TOP, guide_poster)
        from channels_dvr.guide_screen import EPISODE, GUIDE_SURFACE, METADATA, STATION, TITLE
        root = ET.parse(SKIN / '1080i/ChannelsDvr.xml').getroot()
        group = root.find(f"./controls/control[@id='{GUIDE_SURFACE}']")
        self.assertEqual(group.get('type'), 'group')

        def rect(ident):
            node = group.find(f"./control[@id='{ident}']")
            return tuple(int(node.findtext(key)) for key in ('left', 'top', 'width', 'height'))

        left, top, width, height = rect(155)
        self.assertGreater(top, ROW_TOP + 6 * ROW_PITCH)
        self.assertEqual(left + width, GRID_LEFT + GRID_WIDTH)
        self.assertEqual(rect(156), GUIDE_POSTER)
        poster_left, _, poster_width, _ = GUIDE_POSTER
        for ident in (TITLE, EPISODE, 152):
            x, y, w, h = rect(ident)
            self.assertGreater(x, poster_left + poster_width)
            self.assertLess(x + w, rect(STATION)[0])
            self.assertLess(y + h, GUIDE_ACTION_TOP)
        self.assertEqual(rect(STATION)[0], rect(METADATA)[0])
        self.assertEqual(GUIDE_ACTION_LEFT, poster_left)
        for region in ('grid', 'pane', 'tabs'):
            _, poster_top, poster_w, poster_h = guide_poster(region)
            self.assertEqual(poster_w * 3, poster_h * 2)
            self.assertLessEqual(poster_top + poster_h, GUIDE_ACTION_TOP if region == 'pane'
                                 else GUIDE_PANEL_BOTTOM - 20)
        self.assertLessEqual(GUIDE_ACTION_RIGHT, left + width)
        self.assertLessEqual(GUIDE_ACTION_TOP + GUIDE_ACTION_HEIGHT, top + height)

    def test_every_theme_keeps_taller_station_rows_and_panel_aligned(self):
        from channels_dvr.guide_render import (GUIDE_PANEL_BOTTOM, GUIDE_PANEL_TOP, GUIDE_ROWS,
                                               ROW_PITCH, ROW_STATION_HEIGHT, ROW_TOP)
        paths = sorted((SKIN / '1080i').glob('ChannelsDvr*.xml'))
        self.assertEqual(len(paths), 7)
        for path in paths:
            with self.subTest(theme=path.name):
                group = ET.parse(path).find("./controls/control[@id='450']")
                def value(ident, tag):
                    return int(group.find(f"./control[@id='{ident}']").findtext(tag))
                for row in range(GUIDE_ROWS):
                    y = ROW_TOP + row * ROW_PITCH
                    self.assertEqual(value(460 + row * 2, 'top'), y)
                    self.assertEqual(value(460 + row * 2, 'height'), ROW_STATION_HEIGHT)
                    self.assertEqual(value(461 + row * 2, 'top'), y + ROW_STATION_HEIGHT)
                self.assertEqual(value(155, 'top'), GUIDE_PANEL_TOP)
                self.assertEqual(value(155, 'top') + value(155, 'height'), GUIDE_PANEL_BOTTOM)

    def test_server_setting_defaults_blank(self):
        root = ET.parse(ADDON / "resources/settings.xml").getroot()
        settings = root.findall(".//setting[@id='server_origin']")
        self.assertEqual(len(settings), 1)
        self.assertEqual(settings[0].get("type"), "string")
        default = settings[0].find("default")
        self.assertIsNotNone(default)
        self.assertEqual((default.text or "").strip(), "")
        # Kodi21 CSettingString rejects an empty default unless explicitly
        # permitted; an unregistered setting then raises Invalid setting type.
        self.assertEqual(settings[0].findtext("constraints/allowempty"), "true")

    def test_hub_choices_are_closed_and_safe_by_default(self):
        from channels_dvr.ui_text import IDS
        root = ET.parse(ADDON / 'resources/settings.xml').getroot()
        node = root.find(".//category[@id='hub']//setting[@id='hub_startup_view']")
        self.assertIsNotNone(node)
        self.assertEqual(node.get('type'), 'string')
        self.assertEqual(node.findtext('default'), 'Dashboard')
        self.assertEqual(node.findtext('level'), '0')
        values = (('dashboard', 'Dashboard'), ('guide', 'Guide'), ('recordings', 'Recordings'),
                  ('dvr_view', 'DVR'), ('startup_last', 'Last'))
        self.assertEqual([(n.get('label'), n.text) for n in node.findall('constraints/options/option')],
                         [(str(IDS[label]), value) for label, value in values])
        for retired in ('hub_guide_ok', 'guide_ok_watch_live'):
            self.assertIsNone(root.find(f".//setting[@id='{retired}']"))

    def test_development_metadata_optin_is_false_and_build_pin_is_explicit(self):
        root = ET.parse(ADDON / "resources/settings.xml").getroot()
        enabled = root.find(".//setting[@id='development_metadata_enabled']")
        self.assertIsNotNone(enabled)
        self.assertEqual(enabled.get("type"), "boolean")
        self.assertEqual(enabled.findtext("default"), "false")
        version = root.find(".//setting[@id='server_expected_version']")
        self.assertEqual(version.findtext("default"), "2026.08.07.0346")
        self.assertEqual(root.findtext(".//setting[@id='development_metadata_enabled']/default"), "false")

    def test_playback_settings_are_visible_and_safe_by_default(self):
        from channels_dvr.ui_text import IDS
        root = ET.parse(ADDON / 'resources/settings.xml').getroot()
        category = root.find(".//category[@id='playback']")
        self.assertEqual(category.get('label'), str(IDS['playback']))
        settings = {s.get('id'): s for s in category.findall('./group/setting')}
        self.assertEqual(set(settings), {'playback_start_windowed', 'recording_playback_method',
                                         'recordings_root', 'recordings_setup', 'live_stream_format',
                                         'live_timeshift', 'live_hls_start_oldest', 'live_hls_player'})
        for setting in settings.values():
            self.assertEqual(setting.get('label'), str(IDS[setting.get('id')]))
            self.assertEqual(setting.findtext('level'), '0')
        windowed = settings['playback_start_windowed']
        self.assertEqual(windowed.get('type'), 'boolean')
        self.assertEqual(windowed.findtext('default'), 'false')
        self.assertEqual(windowed.find('control').get('type'), 'toggle')
        live_format = settings['live_stream_format']
        self.assertEqual(live_format.get('type'), 'string')
        self.assertEqual(live_format.findtext('default'), 'ts')
        self.assertEqual(live_format.find('control').attrib, {'type': 'spinner', 'format': 'string'})
        self.assertEqual([(n.get('label'), n.text)
                          for n in live_format.findall('constraints/options/option')],
                         [(str(IDS['live_format_ts']), 'ts'), (str(IDS['live_format_hls']), 'hls')])
        hls_player = settings['live_hls_player']
        self.assertEqual(hls_player.get('type'), 'string')
        self.assertEqual(hls_player.findtext('default'), 'adaptive')
        self.assertEqual(hls_player.find('control').attrib, {'type': 'spinner', 'format': 'string'})
        self.assertEqual([(n.get('label'), n.text)
                          for n in hls_player.findall('constraints/options/option')],
                         [(str(IDS['hls_player_adaptive']), 'adaptive'), (str(IDS['timeshift_standard']), 'standard')])
        self.assertEqual([(n.get('type'), n.get('setting'), n.text)
                          for n in hls_player.findall('dependencies/dependency')],
                         [('visible', 'live_stream_format', 'hls'), ('enable', 'live_stream_format', 'hls')])
        timeshift = settings['live_timeshift']
        self.assertEqual(timeshift.get('type'), 'boolean')
        self.assertEqual(timeshift.findtext('default'), 'false')
        self.assertEqual(timeshift.find('control').get('type'), 'toggle')
        oldest = settings['live_hls_start_oldest']
        self.assertEqual(oldest.attrib, {'id': 'live_hls_start_oldest', 'type': 'boolean',
                                       'label': str(IDS['live_hls_start_oldest']),
                                       'help': str(IDS['live_hls_start_oldest_help'])})
        self.assertEqual(oldest.findtext('default'), 'false')
        self.assertEqual(oldest.find('control').get('type'), 'toggle')
        self.assertEqual([(n.get('type'), n.get('setting'), n.text)
                          for n in oldest.findall('dependencies/dependency')],
                         [('visible', 'live_stream_format', 'hls'), ('enable', 'live_hls_player', 'adaptive')])
        dependencies = {dep.get('addon') for dep in ET.parse(ADDON / 'addon.xml').findall('./requires/import')}
        self.assertTrue(dependencies.isdisjoint({'inputstream.ffmpegdirect', 'inputstream.adaptive'}))
        method = settings['recording_playback_method']
        self.assertEqual(method.get('type'), 'string')
        self.assertEqual(method.findtext('default'), 'streaming')
        self.assertEqual([(n.get('label'), n.text) for n in method.findall('constraints/options/option')],
                         [(str(IDS['recording_streaming']), 'streaming'),
                          (str(IDS['recording_direct_file']), 'direct_file')])
        root_setting = settings['recordings_root']
        self.assertEqual(root_setting.get('type'), 'string')
        self.assertEqual(root_setting.findtext('default'), '')
        self.assertEqual(root_setting.findtext('constraints/allowempty'), 'true')
        self.assertEqual(root_setting.find('control').attrib, {'type': 'edit', 'format': 'string'})
        setup = settings['recordings_setup']
        self.assertEqual(setup.get('type'), 'action')
        self.assertEqual(setup.findtext('data'), 'RunScript($ID,setup-recordings)')
        self.assertEqual(setup.find('control').attrib, {'type': 'button', 'format': 'action'})
        self.assertIsNone(setup.find('control/close'))

    def test_combined_english_catalog_matches_all_active_localization_ids(self):
        from channels_dvr.ui_text import FALLBACK, IDS
        entries = {}
        context, message, field = '', '', None
        path = ADDON / 'resources/language/resource.language.en_gb/strings.po'
        for line in path.read_text(encoding='utf-8').splitlines():
            if line.startswith('msgctxt '):
                context = ast.literal_eval(line.split(' ', 1)[1])
                message, field = '', 'context'
            elif line.startswith('msgid '):
                message = ast.literal_eval(line.split(' ', 1)[1])
                field = 'message'
            elif line.startswith('msgstr '):
                if context:
                    self.assertNotIn(context, entries, 'Duplicate localization ID')
                    entries[context] = message
                context, field = '', None
            elif line.startswith('"'):
                if field == 'context':
                    context += ast.literal_eval(line)
                elif field == 'message':
                    message += ast.literal_eval(line)
        self.assertEqual(len(IDS), len(set(IDS.values())), 'Duplicate active catalog ID')
        for key, ident in IDS.items():
            with self.subTest(key=key, ident=ident):
                self.assertEqual(entries.get('#' + str(ident)), FALLBACK[key])

    def test_ast_network_imports_confined_to_named_metadata_transport(self):
        forbidden = {"requests", "http", "httpx", "aiohttp", "urllib", "urllib3",
                     "socket", "ssl", "ftplib", "websocket", "websockets"}
        for path, tree in self.python_sources():
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    imports = [node.module or ""]
                else:
                    continue
                for module in imports:
                    with self.subTest(file=str(path.relative_to(ADDON)), line=node.lineno, module=module):
                        if module.split(".")[0] in forbidden:
                            if path == LIB / 'artwork_refs.py':
                                # Parsing only; no artwork network transport remains.
                                self.assertIsInstance(node, ast.ImportFrom)
                                self.assertEqual(module, 'urllib.parse')
                                self.assertEqual({a.name for a in node.names}, {'unquote', 'urljoin', 'urlsplit'})
                                continue
                            if path == LIB / 'playback_descriptors.py':
                                self.assertIsInstance(node, ast.ImportFrom)
                                self.assertEqual(module, 'urllib.parse')
                                self.assertEqual({a.name for a in node.names}, {'quote','unquote','urljoin','urlsplit'})
                                continue
                            self.assertIsInstance(node, ast.ImportFrom)
                            if path == LIB / "metadata_http.py":
                                permitted = {
                                    "socket": {"timeout"},
                                    "urllib.error": {"HTTPError", "URLError"},
                                    "urllib.parse": {"urlencode", "urlsplit"},
                                    "urllib.request": {"HTTPRedirectHandler", "ProxyHandler", "Request", "build_opener"},
                                }
                                self.assertIn(module, permitted)
                                self.assertLessEqual({a.name for a in node.names}, permitted[module])
                            elif path in {LIB / 'playback_http.py', LIB / 'recording_thumbnail.py'}:
                                permitted = {'urllib.error': {'HTTPError'},
                                             'urllib.request': {'ProxyHandler','Request','build_opener'}}
                                if path == LIB / 'playback_http.py':
                                    # Exception types only, including Python 3.8's socket timeout.
                                    permitted['urllib.error'].add('URLError')
                                    permitted['socket'] = {'timeout'}
                                self.assertIn(module, permitted)
                                self.assertEqual({a.name for a in node.names}, permitted[module])
                            elif path == LIB / "programme_pass_http.py":
                                permitted = {
                                    "urllib.error": {"HTTPError"},
                                    "urllib.parse": {"quote", "urlencode"},
                                    "urllib.request": {"ProxyHandler", "Request", "build_opener"},
                                }
                                self.assertIn(module, permitted)
                                self.assertLessEqual({a.name for a in node.names}, permitted[module])
                            elif path in {LIB / "recording_http.py", LIB / "pass_http.py", LIB / "pass_mutation_http.py", LIB / "series_http.py", LIB / "dashboard_http.py"}:
                                permitted = {
                                    "urllib.error": {"HTTPError"},
                                    "urllib.parse": {"urlencode"} if path.name in {"pass_http.py", "series_http.py"} else {"quote"},
                                    "urllib.request": {"ProxyHandler", "Request", "build_opener"},
                                }
                                self.assertIn(module, permitted)
                                self.assertLessEqual({a.name for a in node.names}, permitted[module])
                            else:
                                self.assertEqual(path, ADDON / "plugin.py")
                                self.assertEqual(module, "urllib.parse")
                                self.assertLessEqual({a.name for a in node.names}, {"parse_qs", "urlencode"})

    def test_ast_kodi_imports_confined_to_adapter_and_entry_points(self):
        allowed = {ADDON / "default.py", ADDON / "plugin.py", LIB / "kodi_ui.py"}
        for path, tree in self.python_sources():
            for node in ast.walk(tree):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                for name in names:
                    if name.split(".")[0] in {"xbmc", "xbmcgui", "xbmcplugin", "xbmcaddon", "xbmcvfs"}:
                        with self.subTest(file=str(path.relative_to(ADDON)), line=node.lineno):
                            if path == LIB / 'pass_studio_ui.py' and name == 'xbmc':
                                self.assertIsInstance(node, ast.Import)
                                continue
                            if path == LIB / "guide_origin_labels.py":
                                self.assertIsInstance(node, ast.Import)
                                self.assertEqual(name, "xbmcvfs")
                                continue
                            if path == LIB / 'playback_native.py':
                                self.assertIsInstance(node, ast.Import)
                                self.assertIn(name, {'xbmc','xbmcgui'})
                                continue
                            if path in {LIB / "recording_ui.py", LIB / "storage_ui.py", LIB / "pass_ui.py", LIB / "programme_scope_ui.py", LIB / "theme_picker.py", LIB / "list_layout_picker.py", LIB / "pass_studio_ui.py", LIB / "matrix_confirmation_ui.py"}:
                                self.assertIsInstance(node, ast.Import)
                                self.assertIn(name, {"xbmcgui", "xbmcvfs"} if path.name in {"recording_ui.py","storage_ui.py"} else {"xbmcgui"})
                                continue
                            self.assertIn(path, allowed)
                            if name == "xbmcvfs":
                                self.assertEqual(path, ADDON / "default.py")
                                self.assertIsInstance(node, ast.ImportFrom)
                                self.assertEqual([a.name for a in node.names], ["translatePath"])

    def test_pass_transport_routes_are_closed_and_preview_helpers_cannot_import_recording_writes(self):
        tree = ast.parse((LIB / "pass_http.py").read_text())
        request = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_request")
        routes = next(n.value for n in request.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == "routes" for t in n.targets))
        self.assertEqual(ast.literal_eval(routes), {
            "verify_status": "/status", "public_channels": "/api/v1/channels",
            "guide_window": "/devices/ANY/guide", "rules": "/dvr/rules",
            "jobs": "/dvr/jobs", "preview": "/dvr/rules/test"})
        for filename in ("pass_http.py", "pass_preview.py", "pass_ui.py"):
            tree = ast.parse((LIB / filename).read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn(node.module, {"recording_http", "recording_commands",
                                                   "recording_journal", "recording_worker"})

    def test_gui_settings_protocol_and_callbacks_are_closed_boundaries(self):
        tree = ast.parse((LIB / "kodi_ui.py").read_text(encoding="utf-8"))
        protocol = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                        and node.name == "SettingsProtocol")
        self.assertEqual({node.name for node in protocol.body if isinstance(node, ast.FunctionDef)},
                          {"getSettingString", "getSettingBool", "setSettingString",
                           "setSettingBool", "openSettings", "getAddonInfo"})
        window = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                      and node.name == "ChannelsWindow")
        for method in window.body:
            if isinstance(method, ast.FunctionDef) and method.name == 'onFocus':
                self.assertEqual(len(method.body), 1)
                self.assert_statement(method.body[0],
                    'if not self._chrome.capture_grid_focus(control_id):\n    self._dispatcher.leave_guide_grid()')
            if isinstance(method, ast.FunctionDef) and method.name in ("onInit", "onAction", "onClick"):
                if method.name == 'onAction':
                    read_id, raw_activation, enqueue = method.body
                    self.assert_statement(read_id, 'ident = action.getId()')
                    self.assert_expression(raw_activation.test,
                                     'ident in (xbmcgui.ACTION_MOUSE_LEFT_CLICK, xbmcgui.ACTION_SELECT_ITEM) '
                                     'and self._large_exercise is None')
                    self.assertEqual([ast.dump(node) for node in raw_activation.body],
                                     [statement_tree(s) for s in ('self._dispatcher.note_raw_activation()', 'return')])
                    self.assertEqual(raw_activation.orelse, [])
                    self.assert_statement(enqueue,
                                     "self._dispatcher.post(('action', self._chrome.capture_action(ident)))")
                else:
                    self.assertEqual(len(method.body), 1)
                calls = {dotted(node.func) for node in ast.walk(method) if isinstance(node, ast.Call)}
                self.assertLessEqual(calls, {"self._dispatcher.post", "action.getId", "self._chrome.capture",
                                             "self._chrome.capture_action",
                                             "self._dispatcher.note_raw_activation"})
                self.assertIn("self._dispatcher.post", calls)
        self.assertLess((LIB / "kodi_ui.py").stat().st_size, 51 * 1024)
        for file in ADDON.rglob('*'):
            if file.is_file():
                # Full-HD gallery captures are bounded separately; no broader asset exception.
                screenshots = {ADDON / 'resources/screenshots' / (name + '.png')
                               for name in ('guide', 'dashboard', 'theme-preview', 'passes')}
                # The English catalog includes diagnostics, Guide storage and inputstream setup prompts.
                special = {ADDON / 'resources/language/resource.language.en_gb/strings.po': 100 * 1024,
                           LIB / 'kodi_ui.py': 51 * 1024,
                           LIB / 'live_loader.py': 50 * 1024,
                           LIB / 'guide_runtime.py': 51 * 1024,
                           **dict.fromkeys(screenshots, 256 * 1024),
                           **dict.fromkeys(THEME_STILLS, 80 * 1024)}
                limit = special.get(file, 49152)
                self.assertLess(file.stat().st_size, limit, str(file.relative_to(ADDON)))

    def test_ast_no_playback_resolver_external_execution_or_persistent_writes(self):
        forbidden_calls = {
            "Player", "play", "playselected", "setResolvedUrl", "resolve", "executeJSONRPC",
            "executebuiltin", "executescript", "exec", "eval", "__import__", "import_module",
            "urlopen", "urlretrieve", "connect", "create_connection", "system", "popen",
            "Popen", "run", "call", "check_call", "check_output", "write", "writelines",
            "write_text", "write_bytes", "mkdir", "makedirs", "unlink", "remove", "rmdir",
            "rename", "replace", "copy", "copyfile", "copytree", "rmtree", "setSetting",
            "setSettingString", "setSettingBool", "setSettingInt", "setSettingNumber",
            "NamedTemporaryFile", "TemporaryFile", "TemporaryDirectory", "mkstemp", "mkdtemp",
            "fsync", "flush",
        }
        # Path.resolve and dataclasses.replace are pure operations, not I/O writes.
        for path, tree in self.python_sources():
            aliases = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    aliases.update({a.asname or a.name: a.name for a in node.names})
                elif isinstance(node, ast.ImportFrom):
                    aliases.update({a.asname or a.name: f"{node.module}.{a.name}" for a in node.names})
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = dotted(node.func)
                root, _, suffix = name.partition(".")
                qualified = aliases.get(root, root) + ("." + suffix if suffix else "")
                leaf = qualified.rsplit(".", 1)[-1]
                with self.subTest(file=str(path.relative_to(ADDON)), line=node.lineno, call=qualified):
                    owned_write = (path == LIB / "kodi_ui.py" and qualified in
                                   {"self._addon.setSettingString", "self._addon.setSettingBool"})
                    if owned_write:
                        self.assertTrue(node.args)
                        self.assertIsInstance(node.args[0], ast.Constant)
                        allowed = ({"server_origin", "server_expected_version", "hub_channel_preferences",
                                    "hub_theme", "hub_guide_source", "hub_guide_origin_labels", "hub_startup_view"}
                                   if leaf == "setSettingString" else {"development_metadata_enabled"})
                        self.assertIn(node.args[0].value, allowed)
                    elif path == LIB / 'list_layouts.py' and qualified == 'addon.setSettingString':
                        self.assert_expression(node, "addon.setSettingString('hub_list_layouts', value)")
                    elif path == LIB / 'recordings_setup.py' and qualified == 'addon.setSettingString':
                        self.assert_expression(node, "addon.setSettingString('recordings_root', path)")
                    elif path == LIB / 'kodi_ui.py' and qualified == 'xbmc.executebuiltin':
                        self.assert_expression(node, "xbmc.executebuiltin('ActivateWindow(playersettings)', True)")
                        self.assertEqual(sum(isinstance(n, ast.Call) and dotted(n.func) == 'xbmc.executebuiltin'
                                             for n in ast.walk(tree)), 1)
                    elif path == LIB / 'playback_native.py' and qualified == 'player.play':
                        # Exactly the reviewed direct script adapter, not a global
                        # exemption for Player/play/resolvers/builtins elsewhere.
                        self.assert_expression(node, 'player.play(descriptor.url, item, windowed=windowed is True)')
                        self.assertEqual(sum(isinstance(n,ast.Call) and dotted(n.func) == 'player.play'
                                             for n in ast.walk(tree)),1)
                    elif path == LIB / 'playback_native.py' and qualified.startswith(('player.', 'self._player.')):
                        self.assertIn(qualified, {'player.isPlaying', 'player.isPlayingVideo',
                                                  'player.isPlayingAudio', 'player.isExternalPlayer',
                                                  'player.getPlayingFile', 'self._player.getPlayingFile'})
                    elif path == LIB / "operation_storage.py" and qualified in {"os.makedirs", "sqlite3.connect"}:
                        if qualified == "os.makedirs":
                            self.assert_expression(node, "os.makedirs(self._profile, exist_ok=True)")
                        else:
                            self.assertIn(ast.dump(node.args[0]),
                                          {expression_tree(s) for s in ("os.path.join(self._profile, DB_NAME)", "uri")})
                            self.assertEqual(next(ast.literal_eval(k.value) for k in node.keywords
                                                  if k.arg == 'isolation_level'), None)
                    elif path == LIB / 'guide_disk_cache.py' and qualified in {
                        'p.parent.mkdir', 'operation_storage.sqlite3.connect'
                    }:
                        self.assert_expression(node, {
                            'p.parent.mkdir': 'p.parent.mkdir(parents=True, exist_ok=True)',
                            'operation_storage.sqlite3.connect': 'sqlite3.connect(uri, uri=True, timeout=0.1)',
                        }[qualified])
                    elif path == LIB / 'recording_search_store.py' and qualified in {
                        'p.parent.mkdir', 'operation_storage.sqlite3.connect', 'db.executescript'
                    }:
                        # Only the private metadata index store owns these native writes.
                        self.assert_expression(node, {
                            'p.parent.mkdir': 'p.parent.mkdir(parents=True, exist_ok=True)',
                            'operation_storage.sqlite3.connect':
                                "sqlite3.connect(path.as_uri() + '?mode=rwc', uri=True, timeout=0.1)",
                            'db.executescript': 'db.executescript(SCHEMA)',
                        }[qualified])
                    elif path == LIB / 'cache_lifecycle.py' and qualified in {
                        'os.open', 'path.unlink', 'os.unlink', 'os.fsync', 'path.mkdir',
                        'path.resolve', 'path.parent.resolve', '.replace', 'operation_storage.sqlite3.connect',
                    }:
                        allowed = {
                            'os.open': ("os.open(str(path), flags | getattr(os, 'O_NOFOLLOW', 0) | "
                                        "getattr(os, 'O_BINARY', 0), 0o600)",
                                        "os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | "
                                        "getattr(os, 'O_NOFOLLOW', 0))"),
                            'path.unlink': ('path.unlink()',),
                            'os.unlink': ('os.unlink(path.name, dir_fd=directory)',),
                            'os.fsync': ('os.fsync(fd)',),
                            'path.mkdir': ('path.mkdir(mode=0o700, parents=True, exist_ok=True)',),
                            'path.resolve': ('path.resolve()',),
                            'path.parent.resolve': ('path.parent.resolve()',),
                            '.replace': ("' '.join(statement.split()).replace(' IF NOT EXISTS ', ' ', 1)",),
                            'operation_storage.sqlite3.connect': (
                                "sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.1)",
                                "sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=0.1)",
                            ),
                        }
                        self.assertIn(ast.dump(node), {expression_tree(expr) for expr in allowed[qualified]})
                        continue
                    elif path == BOOKMARK_STORAGE and qualified in BOOKMARK_WRITES:
                        self.assert_expression(node, BOOKMARK_WRITES[qualified])
                    elif path == LIB / 'guide_sync_report.py' and qualified in {
                        'directory.mkdir', 'tempfile.NamedTemporaryFile', 'stream.write', 'os.replace', 'os.unlink'
                    }:
                        self.assert_expression(node, {
                            'directory.mkdir': 'directory.mkdir(parents=True, exist_ok=True)',
                            'tempfile.NamedTemporaryFile': "tempfile.NamedTemporaryFile(mode='wb', dir=directory, delete=False)",
                            'stream.write': "stream.write((self.text() + '\\n').encode('utf-8'))",
                            'os.replace': 'os.replace(staged, destination)',
                            'os.unlink': 'os.unlink(staged)',
                        }[qualified])
                    elif path == LIB / 'recording_thumbnail.py' and qualified in {
                        'tempfile.NamedTemporaryFile', 'stream.write', 'os.unlink'
                    }:
                        self.assert_expression(node, {
                            'tempfile.NamedTemporaryFile': ("tempfile.NamedTemporaryFile(mode='wb', "
                                "prefix='channels-preview-', suffix='.jpg', delete=False)"),
                            'stream.write': 'stream.write(jpeg)',
                            'os.unlink': 'unlink(name)',
                        }[qualified])
                    elif qualified != "dataclasses.replace":
                        self.assertNotIn(leaf, forbidden_calls)
                    if leaf in {"open", "File"}:
                        modes = [k.value for k in node.keywords if k.arg == "mode"]
                        if len(node.args) > 1:
                            modes.append(node.args[1])
                        for mode in modes:
                            self.assertIsInstance(mode, ast.Constant)
                            self.assertIsInstance(mode.value, str)
                            self.assertFalse(set(mode.value) & set("wax+"))
                    if leaf == "setProperty" and node.args:
                        if isinstance(node.args[0], ast.Constant) and node.args[0].value == "IsPlayable":
                            self.assertIsInstance(node.args[1], ast.Constant)
                            self.assertEqual(node.args[1].value, "false")

    def test_bookmark_storage_paths_and_file_calls_are_closed(self):
        tree = ast.parse(BOOKMARK_STORAGE.read_text(encoding='utf-8'))
        expected_bindings = [
            ("BOOKMARK_DIRECTORY", "'hub-bookmarks'"),
            ("self._profile", "normalize_profile(profile)"),
            ("self._directory", "os.path.join(self._profile, BOOKMARK_DIRECTORY)"),
            ("self._path", "os.path.join(self._directory, source.server_key + '.json')"),
            ("payload", "encode_bookmarks(bookmarks)"),
            ("temp_path", "stream.name"),
            ("temp_path", "None"),  # cleared after replace, never redirected
            ("temp_path", "None"),  # initial sentinel
        ]
        names = {name for name, _ in expected_bindings}
        bindings = [(dotted(target), ast.dump(n.value)) for n in ast.walk(tree)
                    if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None
                    for target in (n.targets if isinstance(n, ast.Assign) else [n.target])
                    if dotted(target) in names]
        self.assertCountEqual(bindings, [(name, expression_tree(code)) for name, code in expected_bindings])
        calls = [ast.dump(n) for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and (dotted(n.func) == 'open' or dotted(n.func).startswith(('os.', 'tempfile.', 'stream.')))]
        self.assertCountEqual(calls, [expression_tree(code) for code in [
            *BOOKMARK_WRITES.values(),
            "os.path.join(self._profile, BOOKMARK_DIRECTORY)",
            "os.path.join(self._directory, source.server_key + '.json')",
            "os.lstat(path)", "os.lstat(self._path)",
            "open(self._path, 'rb')", "os.fstat(stream.fileno())",
            "stream.read(MAX_BOOKMARK_BYTES + 1)", "stream.fileno()", "stream.fileno()",
        ]])

    def test_private_journal_paths_and_profile_access_are_narrow(self):
        tree = ast.parse((LIB / "operation_storage.py").read_text())
        filenames = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                     and isinstance(n.value, str) and n.value.startswith("recording-owned.")}
        self.assertEqual(filenames, {"recording-owned.json", "recording-owned.tmp"})
        opens = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and dotted(n.func) == "os.open"]
        self.assertEqual(len(opens), 0)
        self.assertIn("DB_NAME = 'operation-history.sqlite3'", (LIB / 'operation_storage.py').read_text())
        # SQLite access stays confined to the one owned adapter, not UI/domain code.
        for path, source in self.python_sources():
            for node in ast.walk(source):
                if isinstance(node, ast.Import) and any(a.name == 'sqlite3' for a in node.names):
                    self.assertEqual(path, LIB / 'operation_storage.py')
        for path, tree in self.python_sources():
            for n in ast.walk(tree):
                if isinstance(n, ast.Call) and dotted(n.func).endswith("getAddonInfo"):
                    if path in {LIB / "recording_ui.py", LIB / "storage_ui.py"}:
                        self.assertEqual(ast.literal_eval(n.args[0]), "profile")
                    else:
                        self.assertIn(path, {ADDON / "default.py", ADDON / "plugin.py"})

    def test_retired_plugin_file_is_documentation_only(self):
        tree = ast.parse((ADDON / "plugin.py").read_text(encoding="utf-8"))
        self.assertEqual(len(tree.body), 1)
        self.assertIsInstance(tree.body[0], ast.Expr)
        self.assertIsInstance(tree.body[0].value, ast.Constant)


if __name__ == "__main__":
    unittest.main()
