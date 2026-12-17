"""A single Kodi workspace; only existing qualified exact-title proposals can leave it."""
from collections import deque
from threading import Lock
from time import monotonic

from .kodi_compat import confirm_discard, default_no_button
from .pass_browser import display_text
from .pass_editor_draft import FIELDS, KEEP_COUNTS, LIMITS, OPS, PADDING, PassDraft, operator_label_key
from .pass_studio import LoadedGuide, PassForm
from .pass_write_permissions import CHANGE, CREATE, pass_allowed
from .series_models import SeriesContractError

ROWS = tuple(range(100, 107))
RULES, OPTIONS, MATCH, RESULTS, SAVE, CANCEL = 130, 131, 120, 180, 110, 111
FIELDS_PAGE = 6
SIGNED_PADDING = tuple(-n for n in reversed(PADDING) if n) + PADDING
SLIDERS = {140: ('PaddingStart', SIGNED_PADDING), 141: ('PaddingEnd', SIGNED_PADDING), 142: ('Limit', LIMITS)}
RERECORD = 143
_INPUT_LIMIT = 16
_PREVIEW_DELAY = .25
DRAFT_ONLY_OPTIONS = ('PaddingStart', 'PaddingEnd', 'KeepOnly', 'KeepNum', 'Limit', 'Rerecord')


class PassWorkspace:
    def __init__(self, window, w, gui, config, current, form=None, guide=None, *, clock=monotonic):
        self.window, self.w, self.gui, self.t = window, w, gui, w.t
        self.config, self.current, self.form = config, current, form
        self.result = None
        self.guide = guide if guide is not None else LoadedGuide()
        eq = {}
        if form is not None:
            if form.match:
                eq['Title'] = form.match
            if form.new_only:
                eq['Tags'] = 'New'
            if form.channel:
                eq['Channel'] = form.channel
        self.initial = self.draft = PassDraft.read({
            'Name': self.t('pass_draft_advanced') if form is None else form.name,
            'EQ': eq, 'PaddingStart': 0, 'PaddingEnd': 0, 'KeepOnly': '', 'KeepNum': 0,
            'Limit': 0, 'Rerecord': False})
        self.section, self.fields_page = 'rules', 0
        self.field, self.op = 'Title', 'IN' if form is None else 'EQ'
        self.value = form.match if form is not None else ''
        # The value row edits the existing Title immediately on entry.
        self.chosen = next((i for i, (field, op, _) in enumerate(self.active_rule())
                            if field == 'Title' and op == 'EQ'), -1)
        self._pending_rule = False
        self._queue = deque()
        self._input_lock = Lock()
        self._layout = object()
        self._frame = None
        self._overflow = False
        self._clock = clock
        self._preview_due = None
        self.finished = self.initialized = False
        self.matches = ()
        self._painted_matches = None
        self.status = self.t('pass_workspace_prompt')
        self.notice = ''

    def label(self, control, value):
        self.window.getControl(control).setLabel(str(value))

    def text(self, control, value):
        self.window.getControl(control).setText(str(value))

    def safe(self, value, maximum=75):
        return display_text(str(value), maximum, self.w.strings) or ''

    def set_notice(self, key=None):
        self.notice = self.t(key) if key else ''
        self.label(209, self.notice or self.t(self._save_hint()))

    def _options_changed(self, raw):
        initial = self.initial.payload()
        return any(raw[k] != initial[k] for k in DRAFT_ONLY_OPTIONS)

    def _save_hint(self):
        if self.form is None:
            return 'pass_workspace_draft_only'
        if not self.current():
            return 'dvr_pass_review_refresh'
        if not self._write_allowed():
            return 'dvr_operation_disabled'
        if self._pending_rule:
            return 'pass_workspace_apply_first'
        if self.proposal() is not None:
            return 'pass_studio_review_notice'
        raw = self.draft.payload()
        if self._options_changed(raw):
            return 'pass_workspace_restore_options'
        if self.form.mode == 'edit' and self.draft == self.initial:
            return 'pass_workspace_change_title'
        return 'pass_workspace_not_qualified'

    def initialize(self):
        if self.initialized:
            return
        self.initialized = True
        for control, key in ((200,'pass_draft_advanced'), (201,'pass_workspace_draft_title'),
                             (203,'pass_workspace_upcoming'), (MATCH,'pass_workspace_preview_local'),
                             (SAVE,'pass_workspace_save_locked'), (CANCEL,'pass_studio_cancel')):
            self.label(control, self.t(key))
        self.paint()
        self.window.setFocusId(100 if self.form is None else 103)
        if self.form is not None and self.form.match:
            self._schedule_preview()
            self.paint_preview()

    def active_rule(self):
        raw = self.draft.payload()
        return [(field, op, value) for op in OPS for field, value in (raw.get(op) or {}).items()]

    def _write_allowed(self):
        return pass_allowed(self.w.dvr_write_allowed, CREATE if self.form.mode == 'create' else CHANGE)

    def proposal(self):
        """Project only the existing PassForm contract, never send a draft as a write."""
        base = self.form
        if (base is None or self._pending_rule or self.section != 'rules'
                or not self.current() or not self._write_allowed()):
            return None
        raw = self.draft.payload()
        if self._options_changed(raw):
            return None
        try:
            conditions = self.draft.preview_conditions()
        except (ValueError, SeriesContractError):
            return None
        if any(cells for op, cells in conditions.items() if op != 'EQ'):
            return None
        eq = conditions.get('EQ')
        if (type(eq) is not dict or not eq.get('Title') or eq.keys() - {'Title','Tags','Channel'}
                or eq.get('Tags') not in (None, 'New')):
            return None
        wanted = {'match': eq['Title'], 'episodes': eq.get('Tags') == 'New',
                  'channel': eq.get('Channel', ''), 'name': raw['Name']}
        candidate = base
        for key, value in wanted.items():
            if key in base.fields:
                if key != 'name' or value:
                    candidate = candidate.change(key, value)
            else:
                original = getattr(base, 'new_only' if key == 'episodes' else key)
                if original != value:
                    return None
        actual = (candidate.match, candidate.new_only, candidate.channel, candidate.name)
        if actual != (wanted['match'], wanted['episodes'], wanted['channel'], wanted['name']):
            return None
        return candidate if base.accepts(candidate) else None

    def paint(self):
        self._frame = None
        rules = self.active_rule()
        raw = self.draft.payload()
        self.label(RULES, ('› ' if self.section != 'options' else '') + self.t('pass_studio_rules'))
        self.label(OPTIONS, ('› ' if self.section == 'options' else '') + self.t('pass_workspace_options'))
        rule = lambda name, val: self.t('pass_studio_rule', label=self.t(name), value=val)
        if self.section == 'options' and self.form is not None and self.form.mode == 'edit':
            labels = [self.t('pass_workspace_preserve_options')]
            heading = 'pass_workspace_options'
        elif self.section == 'options':
            retain = {'': 'pass_draft_all','unwatched':'pass_draft_unwatched',
                      'last':'pass_draft_last'}[raw['KeepOnly']]
            labels = [rule('pass_draft_name', self.safe(raw['Name'])),
                      rule('pass_draft_padding_start', raw['PaddingStart']),
                      rule('pass_draft_padding_end', raw['PaddingEnd']),
                      rule('pass_draft_retention', self.t(retain)),
                      rule('pass_draft_keep_count', raw['KeepNum']),
                      rule('pass_draft_limit', raw['Limit']),
                      rule('pass_draft_rerecord', self.t('yes' if raw['Rerecord'] else 'no'))]
            heading = 'pass_workspace_options'
        elif self.section == 'fields':
            fields = tuple(FIELDS)[self.fields_page * FIELDS_PAGE:(self.fields_page + 1) * FIELDS_PAGE]
            labels = [*fields, *([''] * (FIELDS_PAGE - len(fields))), self.t('pass_workspace_more_fields')]
            heading = 'pass_workspace_choose_field'
        else:
            if 0 <= self.chosen < len(rules):
                field, op, value = rules[self.chosen]
                selected = f'{self.chosen + 1}/{len(rules)}  {field} {self.t(operator_label_key(field, op))} {self.safe(value, 40)}'
            else:
                selected = self.t('pass_workspace_new_rule', count=len(rules))
            labels = [rule('pass_workspace_added', selected), rule('pass_workspace_choose_field', self.field),
                      rule('pass_draft_operator', self.t(operator_label_key(self.field, self.op))),
                      rule('pass_draft_value', self.safe(self.value, 58) or self.t('pass_studio_edit_value')),
                      self.t('pass_workspace_apply'), self.t('pass_draft_remove_condition'), self.t('pass_workspace_new')]
            heading = 'pass_studio_rules'
        self.label(202, self.t(heading))
        for ident, label in zip(ROWS, labels):
            self.label(ident, label)
            self.window.getControl(ident).setVisible(bool(label))
        self.label(SAVE, self.t('pass_workspace_save_locked' if self.form is None else 'pass_studio_review'))
        proposed = self.proposal()
        self.window.getControl(SAVE).setEnabled(proposed is not None)
        self.set_notice()
        self.paint_controls(raw)
        self.paint_preview()
        visible = {RULES, OPTIONS, CANCEL, MATCH}
        visible.update(ident for ident, label in zip(ROWS, labels) if label)
        if proposed is not None:
            visible.add(SAVE)
        self._frame = (self._layout, frozenset(visible), proposed)

    def paint_preview(self):
        self.text(205, self.status)
        if self.matches != self._painted_matches:
            results = self.window.getControl(RESULTS)
            if not self.matches and self.window.getFocusId() == RESULTS:
                self.window.setFocusId(MATCH)
            results.reset()
            if self.matches:
                results.addItems([self.gui.ListItem(label=title, label2=detail, offscreen=True)
                                  for title, detail in self.matches])
            results.setVisible(bool(self.matches))
            self._painted_matches = self.matches

    def _options_visible(self):
        return self.section == 'options' and (self.form is None or self.form.mode != 'edit')

    def paint_controls(self, raw):
        visible = self._options_visible()
        for ident in (*SLIDERS, RERECORD):
            control = self.window.getControl(ident)
            control.setVisible(visible)
            if visible and ident in SLIDERS:
                key, values = SLIDERS[ident]
                control.setInt(values.index(raw[key]), 0, 1, len(values) - 1)
        if visible:
            self.window.getControl(RERECORD).setSelected(raw['Rerecord'])

    def _sync_options(self):
        if not self._options_visible():
            return True
        options = {}
        for ident, (key, values) in SLIDERS.items():
            index = self.window.getControl(ident).getInt()
            if type(index) is not int or not 0 <= index < len(values):
                return False
            options[key] = values[index]
        rerecord = self.window.getControl(RERECORD).isSelected()
        if type(rerecord) is not bool:
            return False
        draft = self.draft.options(**options, Rerecord=rerecord)
        if draft != self.draft:
            self._change_draft(draft)
            self.paint()
        return True

    def _suspend_input(self):
        with self._input_lock:
            self._frame = None
            self._queue.clear()
            self._layout = object()

    def edit_text(self, label, initial):
        self._suspend_input()
        answer = self.gui.Dialog().input(self.t(label), defaultt=initial)
        return answer if isinstance(answer, str) and answer.strip() else initial

    def _cycle(self, choices, old):
        return choices[(choices.index(old) + 1) % len(choices)] if old in choices else choices[0]

    def _switch(self, section, focus=100):
        self._suspend_input()
        self.section = section
        self.paint()
        self.window.setFocusId(focus)

    def _change_draft(self, draft):
        if draft == self.draft:
            return
        changed_rules = tuple(draft.payload().get(op) for op in OPS) != tuple(self.draft.payload().get(op) for op in OPS)
        self.draft = draft
        if changed_rules:
            self._schedule_preview()

    def _schedule_preview(self):
        self.matches = ()
        self.status = self.t('pass_workspace_refresh')
        self._preview_due = self._clock() + _PREVIEW_DELAY

    def _rules(self, n):
        if n == 0:
            rows = self.active_rule()
            if rows:
                self.chosen = (self.chosen + 1) % len(rows)
                self.field, self.op, current = rows[self.chosen]
                self.value = '; '.join(current) if type(current) is list else str(current)
                self._pending_rule = False
        elif n == 1:
            self.fields_page = tuple(FIELDS).index(self.field) // FIELDS_PAGE
            self._switch('fields')
            return
        elif n == 2:
            op = self._cycle(FIELDS[self.field], self.op)
            self._pending_rule |= op != self.op
            self.op = op
        elif n == 3:
            prompt = 'pass_draft_lists' if self.op in ('IN','NI') else 'pass_draft_value'
            value = self.edit_text(prompt, self.value)
            self._pending_rule |= value != self.value
            self.value = value
        elif n == 4:
            rows = self.active_rule()
            if any(i != self.chosen and (field, op) == (self.field, self.op)
                   for i, (field, op, _) in enumerate(rows)):
                self.set_notice('pass_workspace_duplicate')
                return
            raw = self.value.strip()
            value = raw.split(';') if self.op in ('IN','NI') else (
                    int(raw) if self.field in ('SeasonNumber','EpisodeNumber') else raw)
            draft = self.draft
            if 0 <= self.chosen < len(rows):
                old_field, old_op, _ = rows[self.chosen]
                if (old_field, old_op) != (self.field, self.op):
                    draft = draft.condition(old_op, old_field, None)
            self._change_draft(draft.condition(self.op, self.field, value))
            self._pending_rule = False
            self.chosen = next((i for i, (f, op, _) in enumerate(self.active_rule())
                                if (f, op) == (self.field, self.op)), -1)
        elif n == 5:
            rows = self.active_rule()
            if 0 <= self.chosen < len(rows):
                field, op, _ = rows[self.chosen]
                self._change_draft(self.draft.condition(op, field, None))
                self.chosen = -1
                self._pending_rule = False
        else:
            self.chosen, self.field, self.op, self.value = -1, 'Title', 'IN' if self.form is None else 'EQ', ''
            self._pending_rule = False
        self.paint()

    def _options(self, n):
        if self.form is not None and self.form.mode == 'edit':
            return
        raw = self.draft.payload()
        if n == 0:
            change = {'Name': self.edit_text('pass_draft_name', raw['Name'])}
        elif n in (1, 2):
            key = 'PaddingStart' if n == 1 else 'PaddingEnd'
            change = {key: self._cycle(SIGNED_PADDING, raw[key])}
        elif n == 3:
            mode = self._cycle(('', 'unwatched', 'last'), raw['KeepOnly'])
            change = {'KeepOnly': mode, 'KeepNum': KEEP_COUNTS[0] if mode == 'last' else 0}
        elif n == 4:
            mode = raw['KeepOnly']
            choices = (0,) if not mode else ((0, *KEEP_COUNTS) if mode == 'unwatched' else KEEP_COUNTS)
            change = {'KeepOnly': mode, 'KeepNum': self._cycle(choices, raw['KeepNum'])}
        elif n == 5:
            change = {'Limit': self._cycle(LIMITS, raw['Limit'])}
        else:
            change = {'Rerecord': not raw['Rerecord']}
        self._change_draft(self.draft.options(**change))
        self.paint()

    def preview(self):
        self._preview_due = None
        self.matches = ()
        if self.config is None:
            self.status = self.t('connect_first')
        elif not self.current():
            self.status = self.t('pass_draft_preview_stale')
        else:
            try:
                rule = self.draft.preview_conditions()
            except (ValueError, SeriesContractError):
                self.status = self.t('pass_draft_preview_invalid')
            else:
                self._preview_loaded(rule)
        self.paint_preview()

    def _preview_loaded(self, rule):
        eq, contains = rule.get('EQ') or {}, rule.get('IN') or {}
        title = eq.get('Title')
        literal = contains.get('Title')
        if type(literal) is list and len(literal) == 1:
            literal = literal[0]
        if (eq.keys() - {'Title', 'Tags', 'Channel'} or contains.keys() - {'Title'}
                or any(rule.get(op) for op in ('NE', 'GT', 'LT', 'NI'))
                or eq.get('Tags') not in (None, 'New')
                or bool(title) == bool(literal) or (literal is not None and type(literal) is not str)):
            self.status = self.t('pass_workspace_local_unsupported')
            return
        # Approximation only. The channels and airings were captured from the
        # current Guide; this code cannot make a DVR request.
        form = PassForm('advanced', 'trial', match=literal or title,
                        new_only=eq.get('Tags') == 'New', channel=eq.get('Channel', ''))
        result = self.guide.preview(form, self.guide.picker(), title_contains=bool(literal))
        if not self.current():
            self.status = self.t('pass_draft_preview_stale')
            return
        if result.state == 'ready':
            key = {0:'guide_zero', 1:'guide_one'}.get(result.total, 'guide_count')
        elif result.state == 'partial':
            key = {0:'guide_partial_empty', 1:'guide_partial_one'}.get(result.total, 'guide_partial')
        else:
            key = {'loading':'guide_loading', 'unavailable':'guide_unavailable',
                   'needs_match':'guide_match_needed', 'facts_unknown':'guide_facts',
                   'channel_unknown':'guide_channel'}[result.state]
        self.status = self.w.t('pass_studio_' + key, count=result.total) + '\n' + self.t('pass_workspace_local_scope')
        self.matches = tuple((self.safe(row.event.title, 120),
                              self.w.time_display.stamp(row.event.start) + ' · ' +
                              self.safe(f'{row.channel.number} {row.channel.name}', 60))
                             for row in result.rows)

    def post(self, control):
        with self._input_lock:
            frame = self._frame
            if self.finished or frame is None or control not in frame[1]:
                return
            if control == CANCEL:
                self._queue.clear()
            elif self._overflow:
                return
            elif len(self._queue) >= _INPUT_LIMIT:
                self._queue.clear()
                self._overflow = True
                return
            self._queue.append((control, frame))

    def tick(self):
        if self.finished:
            return
        options_current = self._sync_options()
        with self._input_lock:
            action = self._queue.popleft() if self._queue else None
            overflow, self._overflow = self._overflow, False
        if overflow:
            self.set_notice('pass_workspace_input_retry')
        if action is not None:
            control, frame = action
            current_frame = self._frame
            if current_frame is not None and frame[0] is current_frame[0] and control in current_frame[1]:
                if (options_current or control == CANCEL) and (control != SAVE or frame is current_frame):
                    self.click(control, offer=frame[2])
        if self.finished:
            return
        if (self._frame is not None and self._frame[2] is not None
                and (not self.current() or not self._write_allowed())):
            self.paint()
        if self.config is not None and not self.current():
            self._preview_due = None
            stale = self.t('pass_draft_preview_stale')
            if self.matches or self.status != stale:
                self.matches = ()
                self.status = stale
                self.paint_preview()
        elif self._preview_due is not None and self._clock() >= self._preview_due:
            self.preview()

    def click(self, control, *, offer=None):
        if not self.initialized or self.finished:
            return
        try:
            if control == SAVE:
                proposed = self.proposal()
                if proposed is not None and proposed == offer:
                    self.result, self.finished = proposed, True
            elif control == CANCEL:
                self._suspend_input()
                if (self.draft == self.initial and not self._pending_rule) or confirm_discard(
                        self.gui.Dialog(), default_no_button(self.gui), self.t('pass_studio_discard'),
                        self.t('pass_studio_discard_text'), self.t('no'), self.t('yes')):
                    self.finished = True
                else:
                    self.paint()
            elif control == RULES:
                self._switch('rules', RULES)
            elif control == OPTIONS:
                self._switch('options', OPTIONS)
            elif control == MATCH:
                self.preview()
            elif control in ROWS:
                n = ROWS.index(control)
                if self.section == 'fields':
                    if n == FIELDS_PAGE:
                        self._suspend_input()
                        self.fields_page = (self.fields_page + 1) % ((len(FIELDS)+FIELDS_PAGE-1)//FIELDS_PAGE)
                        self.paint()
                        self.window.setFocusId(100)
                    else:
                        i = self.fields_page * FIELDS_PAGE + n
                        if i < len(FIELDS):
                            self.field = tuple(FIELDS)[i]
                            self.op = 'IN' if 'IN' in FIELDS[self.field] else FIELDS[self.field][0]
                            self.value = ''
                            self._pending_rule = True
                            self._switch('rules', 101)
                elif self.section == 'options':
                    self._options(n)
                else:
                    self._rules(n)
        except (TypeError, ValueError, SeriesContractError):
            if self._frame is None:
                self.paint()
            self.set_notice('pass_draft_bad')
