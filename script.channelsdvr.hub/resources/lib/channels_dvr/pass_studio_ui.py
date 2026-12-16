"""Kodi-only form. Its sole output is a proposed draft, never a DVR action."""
from threading import Event
from time import monotonic

import xbmc
import xbmcgui

from .pass_browser import display_text
from .pass_studio import MAX_PICKER_CHANNELS, MAX_PREVIEW_ROWS, PAGE_SIZE, LoadedGuide, PassForm
from .ui_menu import command
from .hub_theme import HIGH_CONTRAST
from .kodi_compat import confirm_discard, default_no_button
from .ui_modal import modal_call

RULES = (100, 101, 102, 103)
REVIEW, CANCEL, PREVIEW = 110, 111, 120
TITLE, SUBTITLE, RULE_HEADING, PREVIEW_HEADING = 200, 201, 202, 203
FIXED, STATUS, COVERAGE, NOTICE, PREVIEW_NOTICE, FEEDBACK = 204, 205, 206, 207, 208, 209
PREVIEW_ROWS = ((210, 211), (212, 213), (214, 215), (216, 217))


class PassStudioDialog(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, form, guide, timestamp, translate, strings, dialog, default_no):
        super().__init__(*args)
        self.initial = self.form = form
        self.guide, self.timestamp, self.t, self.strings = guide, timestamp, translate, strings
        self.dialog, self.default_no = dialog, default_no
        self.picker = guide.picker()
        self.fields = dict(zip(RULES, form.fields))
        self.page = 0
        self.preview = None
        self.result = None
        self.initialized = self.finished = self.failed = self.busy = False

    def _safe(self, value, limit=80):
        return display_text(value, limit, self.strings) or self.t('unavailable')

    def _label(self, control, value):
        self.getControl(control).setLabel(value)

    def _studio(self, key, **values):
        return self.t('pass_studio_' + key, **values)

    def _channel_label(self, number):
        if not number:
            return self.t('series_scope_any')
        channel = self.picker.get(number)
        return self._studio('channel_label', number=number, name=self._safe(channel.name, 42)) if channel else number

    def _field_label(self, field):
        return self.t({'name': 'pass_draft_name', 'episodes': 'pass_draft_episodes',
                       'channel': 'pass_draft_channel', 'match': ('pass_draft_team_id' if self.form.family == 'team'
                                                               else 'pass_studio_match_title')}[field])

    def _episodes(self):
        return self.t('pass_draft_new' if self.form.new_only else 'series_scope_all')

    def _rule(self, field, value):
        return self._studio('rule', label=self._field_label(field), value=value)

    def _paint_rules(self):
        values = {'name': self.form.effective_name, 'match': self.form.match}
        for control, field in self.fields.items():
            if field == 'episodes':
                value = self._episodes()
            elif field == 'channel':
                value = self._channel_label(self.form.channel)
            else:
                value = self._safe(values[field], 57) if values[field] else self._studio('edit_value')
            self._label(control, self._rule(field, value))
        if self.form.mode == 'edit' and self.form.family == 'advanced':
            fixed = self._rule('episodes', self._episodes()) + '\n' + self._rule('channel', self._channel_label(self.form.channel))
        elif self.form.team_locked:
            fixed = self._safe(self.form.team_name)
        else:
            fixed = ''
        self.getControl(FIXED).setText(fixed)
        key = ('trial_notice' if self.form.mode == 'trial' else 'review_notice' if self.form.ready(self.initial)
               else self.form.mode + '_notice')
        self._label(FEEDBACK, self._studio(key))

    def _paint_preview(self):
        preview = self.preview
        state = preview.state
        if state == 'ready':
            key = {0: 'guide_zero', 1: 'guide_one'}.get(preview.total, 'guide_count')
        elif state == 'partial':
            key = {0: 'guide_partial_empty', 1: 'guide_partial_one'}.get(preview.total, 'guide_partial')
        else:
            key = {'loading': 'guide_loading', 'unavailable': 'guide_unavailable', 'needs_match': 'guide_match_needed',
                   'facts_unknown': 'guide_facts', 'channel_unknown': 'guide_channel'}[state]
        # Status stays at the top even when there are zero visible rows.
        self.getControl(STATUS).setText(self._studio(key, count=preview.total))
        start = self.page * PAGE_SIZE
        rows = preview.rows[start:start + PAGE_SIZE]
        for index, (title_id, time_id) in enumerate(PREVIEW_ROWS):
            title, detail = '', ''
            if index < len(rows):
                event, channel = rows[index].event, rows[index].channel
                title = self._safe(event.title, 79)
                if event.episode_title:
                    title = self._studio('episode_label', title=title, episode=self._safe(event.episode_title, 55))
                station = self._studio('channel_label', number=self._safe(channel.number, 16),
                                       name=self._safe(channel.name, 43))
                detail = self.timestamp.stamp(event.start) + '   •   ' + station
            for control_id, value in ((title_id, title), (time_id, detail)):
                self.getControl(control_id).setVisible(bool(value))
                self._label(control_id, value)
        pages = (len(preview.rows) + PAGE_SIZE - 1) // PAGE_SIZE
        self._label(PREVIEW, self._studio('guide_more', page=self.page + 1, pages=pages)
                    if pages > 1 else self._studio('guide_about'))

    def _refresh(self):
        # At most 4096 immutable airings, four painted rows, no IPC or I/O.
        # Update immediately on an actual scope change, never for arrows or name edits.
        self.preview = self.guide.preview(self.form, self.picker)
        self.page = 0
        self._paint_preview()

    def onInit(self):
        if self.finished:
            return
        try:
            self._label(TITLE, self._studio(self.form.mode))
            family = self.t('pass_draft_' + self.form.family)
            name = self.form.team_name or (self.form.name if self.form.mode == 'edit' else '')
            self._label(SUBTITLE, self._studio('scope', family=family, name=self._safe(name)) if name else family)
            self._label(RULE_HEADING, self._studio('rules'))
            self._label(PREVIEW_HEADING, self._studio('preview'))
            self._label(REVIEW, self._studio('review'))
            self._label(CANCEL, self._studio('cancel'))
            self.getControl(REVIEW).setVisible(self.form.mode != 'trial')
            self.getControl(NOTICE).setText(self._studio('readonly'))
            self._label(PREVIEW_NOTICE, self._studio('guide_hint'))
            coverage = self._studio('guide_range', range=self.timestamp.range(*self.guide.horizon)) if self.guide.horizon else ''
            self._label(COVERAGE, coverage)
            for control in RULES:
                self.getControl(control).setVisible(control in self.fields)
            self._paint_rules()
            self._refresh()
            if not self.initialized:
                self.setFocusId(101 if self.form.team_locked else 100)
            self.initialized = True
        except Exception:
            self._fail()

    def _entry(self, label, default):
        value = self.dialog.input(label, defaultt=default)
        return value.strip() if type(value) is str and value.isprintable() else ''

    def _channel(self):
        options = [('', self._channel_label('')), (None, self._studio('channel_manual'))]
        numbers = list(self.picker)[:MAX_PICKER_CHANNELS]
        if self.form.channel in self.picker and self.form.channel not in numbers:
            numbers.append(self.form.channel)
        options.extend((number, self._channel_label(number)) for number in numbers)
        keys = [key for key, _ in options]
        answer = self.dialog.select(self.t('pass_draft_channel'), [label for _, label in options],
                                    preselect=keys.index(self.form.channel) if self.form.channel in keys else 1)
        if type(answer) is not int or not 0 <= answer < len(options):
            return None
        value = command(options, answer)
        if value is None:
            return self._entry(self.t('series_scope_number'), self.form.channel) or None
        return value

    def _change(self, field):
        old = self.form
        if field == 'episodes':
            value = not old.new_only
        elif field == 'channel':
            value = self._channel()
        else:
            value = self._entry(self._field_label(field), old.effective_name if field == 'name' else old.match) or None
        if value is None or self.finished:
            return
        self.form = old.change(field, value)
        self._paint_rules()
        if self.form == old:
            existing = getattr(old, {'episodes': 'new_only', 'name': 'effective_name'}.get(field, field))
            if value != existing:
                self._label(FEEDBACK, self._studio('bad_value'))
        elif field != 'name':
            self._refresh()

    def _cancel(self):
        if self.form == self.initial or confirm_discard(
                self.dialog, self.default_no, self._studio('discard'), self._studio('discard_text'),
                self.t('no'), self.t('yes')):
            self.close()

    def onClick(self, control_id):
        if not self.initialized or self.finished or self.busy:
            return
        self.busy = True
        try:
            if control_id in self.fields:
                self._change(self.fields[control_id])
            elif control_id == PREVIEW:
                pages = (len(self.preview.rows) + PAGE_SIZE - 1) // PAGE_SIZE
                if pages > 1:
                    self.page = (self.page + 1) % pages
                    self._paint_preview()
                else:
                    self.dialog.ok(self._studio('preview'), self._studio('guide_details', limit=MAX_PREVIEW_ROWS))
            elif control_id == CANCEL:
                self._cancel()
            elif control_id == REVIEW and self.initial.accepts(self.form):
                self.result = self.form
                self.close()
        except Exception:
            self._fail()
        finally:
            self.busy = False

    def onAction(self, action):
        if action.getId() in (xbmcgui.ACTION_PREVIOUS_MENU, xbmcgui.ACTION_NAV_BACK):
            self.onClick(CANCEL)

    def _fail(self):
        self.failed = True
        self.result = None
        self.close()

    def close(self):
        if not self.finished:
            self.finished = True
            super().close()


def _pass_layout(w, name):
    return name + ('Contrast.xml' if getattr(w, 'theme', None) == HIGH_CONTRAST else '.xml')


def open_editor(w, gui, form):
    w._dispatcher.assert_owner()
    if form.family == 'advanced' and form.mode in ('create', 'edit'):
        return open_workspace(w, gui, form)
    guide = LoadedGuide()
    if w._guide_runtime._mode is None and w._recording_ui._current_config() is not None:
        guide = w._live_session.pass_guide_snapshot(w.utc_now())
    dialog = PassStudioDialog(_pass_layout(w, 'PassStudio'), w.path, 'Default', '1080i', form=form,
                              guide=guide, timestamp=w.time_display,
                              translate=w.t, strings=w.strings, dialog=gui.Dialog(),
                              default_no=default_no_button(gui))
    try:
        modal_call(w, dialog.doModal)
        if dialog.failed or not dialog.initialized or not dialog.finished:
            raise RuntimeError('pass editor unavailable')
        return dialog.result
    finally:
        dialog.close()


def open_workspace(w, gui, form=None):
    from .pass_workspace_ui import CANCEL, PassWorkspace

    w._dispatcher.assert_owner()
    if not w.initialized or w._closed:
        return None
    route, session = w._route, w._live_session
    catalog = session._catalog_epoch if session is not None else None
    config = w._recording_ui._current_config()

    def current():
        return (not w._closed and w._route is route and w._live_session is session
                and (session is None or session._catalog_epoch is catalog)
                and w._recording_ui._current_config() == config)

    ready = Event()

    class DraftWindow(xbmcgui.WindowXMLDialog):
        def onInit(self):
            ready.set()

        def onClick(self, ident):
            self.model.post(ident)

        def onAction(self, action):
            if action.getId() in (xbmcgui.ACTION_PREVIOUS_MENU, xbmcgui.ACTION_NAV_BACK):
                self.model.post(CANCEL)

    def present():
        monitor = xbmc.Monitor()
        window = DraftWindow(_pass_layout(w, 'PassWorkspace'), w.path, 'Default', '1080i')
        guide = session.pass_guide_snapshot(w.utc_now()) if config is not None and current() else LoadedGuide()
        model = window.model = PassWorkspace(window, w, gui, config, current, form, guide)
        try:
            deadline = monotonic() + 3
            window.show()
            while not model.finished and not w._closed and not monitor.abortRequested():
                if ready.is_set():
                    if not model.initialized:
                        model.initialize()
                    model.tick()
                elif monotonic() >= deadline:
                    raise RuntimeError('pass workspace did not initialize')
                monitor.waitForAbort(.06)
            return model.result if current() and not monitor.abortRequested() else None
        finally:
            window.close()

    return modal_call(w, present)


def open_trial(w, gui):
    if w._owns_input() and w.view == 'Settings':
        try:
            open_workspace(w, gui)
        except Exception:
            if w._owns_input() and w.view == 'Settings':
                modal_call(w, gui.Dialog().ok, w.t('pass_studio_trial'), w.t('pass_studio_error'))
