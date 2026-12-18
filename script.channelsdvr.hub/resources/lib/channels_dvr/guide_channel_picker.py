"""Bounded channel-number picker; selection moves only the Guide cursor."""

from .pass_browser import display_text
from .ui_chrome import BACK, CONTENT, LEFT, NAV_BACK
from .ui_modal import modal_call

DIGIT_START = 58  # Kodi REMOTE_0 through REMOTE_9
MAX_DIGITS, ROW_LIMIT, LOGO_LIMIT = 3, 48, 12
PICKER_LIST, PICKER_CLOSE = 110, 111


def digit(action_id):
    return str(action_id - DIGIT_START) if type(action_id) is int and DIGIT_START <= action_id < DIGIT_START + 10 else None


def next_prefix(prefix, value):
    return prefix + value if len(prefix) < MAX_DIGITS else value


def prefix_matches(channels, prefix):
    if not prefix:
        return (), 0
    exact, others, total = [], [], 0
    for c in channels:
        if c.number.startswith(prefix):
            total += 1
            part = exact if c.number == prefix else others
            if len(part) < ROW_LIMIT:
                part.append(c)
    return tuple((exact + others)[:ROW_LIMIT]), total


def choose(w, gui, channels, initial):
    logo_for = w._artwork_ui.guide_channel_logo_resolver()

    class Picker(gui.WindowXMLDialog):
        def __init__(self, *args):
            super().__init__(*args)
            self.prefix, self.result = initial, None
            self.matches = ()
            self.ready = self.finished = False
            self.rows = None

        def onInit(self):
            try:
                self.rows = self.getControl(PICKER_LIST)
                self.getControl(100).setLabel(w.t('guide_channel_picker'))
                self.getControl(103).setLabel(w.t('guide_channel_picker_keys'))
                self.getControl(PICKER_CLOSE).setLabel(w.t('close'))
                self.ready = True
                self.refresh()
            except (AttributeError, RuntimeError, TypeError, ValueError):
                self.close()

        def refresh(self):
            self.matches, total = prefix_matches(channels, self.prefix)
            self.getControl(101).setLabel(w.t('guide_channel_picker_prefix', digits=self.prefix or '…'))
            key = ('guide_channel_picker_limited' if total > len(self.matches) else
                   'guide_channel_picker_count' if total else
                   'guide_channel_picker_none' if self.prefix else 'guide_channel_picker_enter')
            label = (w.t(key, shown=len(self.matches), count=total) if total else w.t(key))
            self.getControl(102).setLabel(label)
            self.rows.reset()
            rows = []
            for index, c in enumerate(self.matches):
                source = (w.t('guide_multiple_sources') if len(w.guide.members(c.key)) > 1 else c.source_name)
                item = gui.ListItem(
                    label=' '.join(x for x in (display_text(c.number, 24, w.strings),
                                              display_text(c.name, 72, w.strings)) if x),
                    label2=display_text(source, 60, w.strings))
                if index < LOGO_LIMIT and (logo := logo_for(c.key)):
                    item.setArt({'thumb': logo})
                rows.append(item)
            if rows:
                self.rows.addItems(rows)
                self.rows.selectItem(0)
            self.setFocusId(PICKER_LIST if rows else PICKER_CLOSE)

        def onAction(self, action):
            ident = action.getId()
            if ident in (BACK, NAV_BACK):
                self.close()
            elif self.ready and not self.finished:
                value = digit(ident)
                if value is not None:
                    self.prefix = next_prefix(self.prefix, value)
                    self.refresh()
                elif ident == LEFT:
                    self.prefix = self.prefix[:-1]
                    self.refresh()

        def onClick(self, ident):
            if not self.ready or self.finished or self.getFocusId() != ident:
                return
            if ident == PICKER_LIST:
                index = self.rows.getSelectedPosition()
                if not 0 <= index < len(self.matches):
                    return
                self.result = self.matches[index].key
                self.close()
            elif ident == PICKER_CLOSE:
                self.close()

        def close(self):
            if not self.finished:
                self.finished = True
                super().close()

    view = Picker('GuideChannelPicker.xml', w.path, 'Default', '1080i')
    try:
        modal_call(w, view.doModal)
        return view.result
    finally:
        view.close()


class ChannelPickerFlow:
    def __init__(self, w, gui):
        self.w, self.gui = w, gui
        self.pending = ''
        self.origin = None

    def _scope(self):
        w = self.w
        if (w.view != 'Guide' or w._chrome.guide_region != 'grid' or w._chrome.focus() != CONTENT
                or w._large_exercise is not None or w._development_blocked is not None
                or not w._guide_runtime.ready or not w.guide.channels or not w._owns_playback_foreground()):
            return None
        return (w._route, w._chrome.layout, id(w.guide), w._guide_runtime.revision,
                id(w.guide.channels), w.guide.group, w.guide.source_filter)

    def capture(self, action_id):
        value = digit(action_id)
        if value is None:
            if self.pending and action_id in (BACK, NAV_BACK):
                self.pending, self.origin = '', None
                return True
            return bool(self.pending)
        scope = self._scope()
        if scope is None:
            return False
        if self.origin != scope:
            self.pending = ''
        self.origin = scope
        self.pending = next_prefix(self.pending, value)
        return True

    def open_pending(self):
        if not self.pending:
            return
        w = self.w
        initial, origin = self.pending, self.origin
        self.pending, self.origin = '', None
        if origin is None or self._scope() != origin:
            return
        w._playback_ui.cancel()
        try:
            channel = choose(w, self.gui, w.guide.channels, initial)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return
        if channel is not None and self._scope() == origin and w.guide.focus_channel(channel):
            w._guide_input.hold_preview()
            w.render()
