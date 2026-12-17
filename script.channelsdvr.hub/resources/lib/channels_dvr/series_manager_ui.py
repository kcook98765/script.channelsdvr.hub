"""Owner-only injected dialogs; frozen DTOs cross from the Series worker."""

from __future__ import annotations

import json
import hashlib
import re
from dataclasses import dataclass
from collections.abc import Callable

from .dvr_catalog import STATUS_MESSAGES
from .series_manager_worker import SeriesManagerWorker
from .series_manager_models import ManagerView, RuleRow, ScopedCreatePlan
from .series_models import pass_family
from .pass_studio import PassForm
from .ui_menu import command
from .pass_write_permissions import CREATE, SERIES_WRITES, pass_allowed
from .ui_text import text
from .pass_browser import utc, display_text
from .series_manager_presentation import (rule_label, rule_details, episode_label, episode_details,
                                        text_pages, RowPages, MAX_READER_BYTES)

ACTION_KEYS = {'create': 'series_create', 'adopt': 'series_adopt', 'rename': 'series_rename', 'padding': 'pass_draft_padding', 'scope': 'series_scope_edit',
    'pause': 'series_pause', 'resume': 'series_resume', 'remove': 'series_remove',
    'refresh_consent': 'series_reconfirm'}


@dataclass(frozen=True)
class DvrReview:
    row: RuleRow | None
    current: Callable[[], bool]
    finished: Callable[[ManagerView], None]
    source_current: Callable[[], bool]
    edit: bool = False


class SeriesManagerUI:
    def __init__(self, *, assert_owner, dialog, profile, config, selection, viewer,
                 strings, default_no, source_scope, worker_factory=SeriesManagerWorker,
                 presentation_scope=lambda: None, status_finished=lambda result: None, timestamp=utc,
                 write_allowed=None, editor=None):
        self._owner, self._dialog, self._profile, self._config = assert_owner, dialog, profile, config
        self._selection, self._viewer, self.strings = selection, viewer, strings
        self._editor = editor
        self._timestamp = timestamp
        self._factory = worker_factory
        self._write_allowed = write_allowed
        self._context = source_scope
        self._scope = None
        self._pending = False
        self._reviewing = False
        self._default_no = default_no  # Supplied Kodi DLG_YESNO_NO_BTN, never a guessed ID.
        self.worker: SeriesManagerWorker | None = None
        self._binding = None
        self._event = None
        self._generation = 0
        self._readers = {}
        self._presentation_scope = presentation_scope
        self._status_finished = status_finished
        self._presentation = None
        self._dvr: DvrReview | None = None
        self._confirmed: str | None = None

    def t(self, key, **values):
        return text(self.strings, key, **values)

    def close(self):
        self._generation += 1
        if self.worker is not None:
            self.worker.close()
        self.worker, self._binding, self._event = None, None, None
        self._scope, self._pending = None, False
        self._dvr = None
        self._confirmed = None
        self._readers.clear()

    def _valid(self, generation):
        self._owner()
        return (generation == self._generation and self.worker is not None
                and self._binding is not None and self._config() == self._binding
                and self._scope == self._context()
                and (self._event is None or self._selection() == self._event))

    def _modal(self, generation, method, *args, **kwargs):
        if not self._review_current(generation):
            self.close()
            return None
        answer = getattr(self._dialog(), method)(*args, **kwargs)
        if not self._review_current(generation):
            self.close()
            return None
        return answer

    def _review_current(self, generation):
        return (self._valid(generation) and self._presentation is self._presentation_scope()
                and (self._dvr is None or self._dvr.current()))

    def _show(self, generation, body):
        if not self._review_current(generation):
            self.close()
            return False
        try:
            digest = hashlib.sha256(body.encode('utf-8')).hexdigest()
            if digest not in self._readers:
                pages = text_pages(body)
                # Ephemeral reader bookmarks only, never durable receipt/history eviction.
                if len(self._readers) >= 8 or sum(sum(len(p.encode('utf-8')) for p in row[0]) for row in self._readers.values()) + len(body.encode('utf-8')) > MAX_READER_BYTES:
                    self._readers.clear()
                self._readers[digest] = (pages, 0)
            pages, page = self._readers[digest]
            while self._review_current(generation):
                heading = self.t('series_manager') + (f' {page+1}/{len(pages)}' if len(pages) > 1 else '')
                shown = self._viewer(heading, pages[page]) is True
                if not shown or not self._review_current(generation):
                    self.close()
                    return False
                if len(pages) == 1:
                    return True
                entries: tuple[tuple[str, str], ...] = ((('previous', 'previous_page'),) if page else ())
                entries += ((('next', 'next_page'),) if page+1 < len(pages) else ())
                entries += (('close', 'close'),)
                action = command(entries, self._modal(generation, 'select', heading, [self.t(key) for _, key in entries], preselect=len(entries)-1))
                if not self._review_current(generation):
                    self.close()
                    return False
                if action not in {'next', 'previous'}:
                    return True
                page += 1 if action == 'next' else -1
                self._readers[digest] = (pages, page)
        except Exception:
            self.close()
            return False
        self.close()
        return False

    def _queue(self, generation, operation, **values):
        if not self._review_current(generation):
            self.close()
            return False
        assert self.worker is not None
        key = SERIES_WRITES.get(operation)
        if key is not None and not pass_allowed(self._write_allowed, key):
            self.worker.submit('abort')
            self._modal(generation, 'ok', self.t('series_manager'), self.t('dvr_operation_disabled'))
            return False
        if not self.worker.submit(operation, **values):
            self._modal(generation, 'ok', self.t('series_manager'), self.t('pending_operation'))
            return False
        self._pending = True
        self._confirmed = operation if operation in ACTION_KEYS and values.get('confirmed') is True else None
        self._presentation = self._presentation_scope()
        return True

    def _begin(self):
        self._owner()
        if self._reviewing:
            return
        config = self._config()
        if config is None:
            self._dialog().ok(self.t('series_manager'), self.t('connect_first'))
            return
        if self._pending and self._confirmed and self._dvr is not None and self._dvr.source_current():
            self._dialog().ok(self.t('series_manager'), self.t('pending_operation'))
            return
        if self.worker is not None and (self._binding != config or self._scope != self._context()):
            self.close()
        if self.worker is not None and self._pending:
            self._dialog().ok(self.t('series_manager'), self.t('pending_operation'))
            return
        if self.worker is None:
            try:
                self.worker = self._factory(config, self._profile())
                self._binding = config
                self._scope = self._context()
            except Exception:
                self.close()
                self._dialog().ok(self.t('series_manager'), self.t('profile_blocked'))
                return
        self._event = None
        self._dvr = None
        self._presentation = self._presentation_scope()
        return self._generation

    def request(self, *, create_only=False):
        generation = self._begin()
        if generation is None:
            return
        event_at_open = self._selection()
        entries = (('list', 'series_manager'),)
        if pass_allowed(self._write_allowed, CREATE):
            entries += (('create', 'series_create'),)
        entries += (('status', 'status_read'),)
        if create_only:
            if not pass_allowed(self._write_allowed, CREATE):
                return
            selected = 'create'
        else:
            selected = command(entries, self._modal(generation, 'select', self.t('series_manager'),
                                                    [self.t(k) for _, k in entries]))
        if selected == 'list':
            self._queue(generation, 'list')
        elif selected == 'status':
            self._queue(generation, 'status')
        elif selected == 'create':
            event = self._selection()
            if event is None or event != event_at_open:
                self._modal(generation, 'ok', self.t('series_manager'), self.t('pass_selection_unavailable'))
                return
            self._event = event
            self._queue(generation, 'prepare', event=event)

    def new_scoped(self, *, dvr=None):
        generation = self._begin()
        if generation is None or not pass_allowed(self._write_allowed, CREATE):
            return False

        self._dvr = dvr
        choice = self._new_choice(generation, 'pass_draft_family', ('pass_draft_team', 'pass_draft_advanced'))
        if choice is None:
            return False
        if choice == 0:
            mode = self._new_choice(generation, 'pass_draft_team',
                                    ('series_find_team', 'pass_draft_team_id'))
            if mode is None:
                return False
            if mode == 0:
                from .team_picker import search_term
                query = self._new_entry(generation, 'series_find_team')
                if not query:
                    return False
                try:
                    search_term(query)
                except ValueError:
                    self._modal(generation, 'ok', self.t('series_new'), self.t('pass_draft_bad'))
                    return False
                return self._queue(generation, 'team_search', query=query)
        return self._new_form(generation, 'team' if choice == 0 else 'advanced')

    def _new_choice(self, generation, heading, keys):
        result = self._modal(generation, 'select', self.t(heading), [self.t(k) for k in keys])
        return result if type(result) is int and 0 <= result < len(keys) else None

    def _new_entry(self, generation, label, default=''):
        result = self._modal(generation, 'input', self.t(label), defaultt=default)
        if type(result) is str and result.isprintable() and 0 < len(result.strip()) <= 128:
            return result.strip()
        return None

    def _pick_team(self, generation, result):
        if not result.teams:
            self._modal(generation, 'ok', self.t('series_find_team'), self.t('series_team_empty'))
            self._queue(generation, 'abort')
            return
        labels = [display_text(name, 128, self.strings) + ' · ' + team for team, name in result.teams]
        index = self._modal(generation, 'select', self.t('series_find_team'), labels)
        if type(index) is int and 0 <= index < len(labels):
            team, name = result.teams[index]
            self._new_form(generation, 'team', team=(team, name), team_token=result.token)
        else:
            self._queue(generation, 'abort')

    def _new_form(self, generation, family, *, team=None, team_token=None):
        initial = PassForm(family, 'create')
        if team is not None:
            team_id, team_name = team
            name = display_text(team_name, 110, self.strings) or ''
            initial = PassForm(family, 'create', name, team_id, team_name=team_name, team_locked=True)
        form = self._edit_form(generation, initial, CREATE)
        if form is None:
            if team_token is not None and self._review_current(generation):
                self._queue(generation, 'abort')
            return False
        try:
            plan = ScopedCreatePlan(family, form.effective_name, form.match, form.new_only, form.channel)
        except Exception:
            self._modal(generation, 'ok', self.t('series_new'), self.t('pass_draft_bad'))
            return False
        return self._queue(generation, 'prepare_scoped', family=plan.family, name=plan.name, match=plan.match,
                           new_only=plan.new_only, channel=plan.channel, team_token=team_token)

    def _edit_form(self, generation, initial, permission):
        if not self._review_current(generation):
            self.close()
            return None
        if not pass_allowed(self._write_allowed, permission):
            self._modal(generation, 'ok', self.t('series_manager'), self.t('dvr_operation_disabled'))
            return None
        try:
            proposed = self._editor(initial)
        except Exception:
            self._modal(generation, 'ok', self.t('series_manager'), self.t('pass_studio_error'))
            return None
        if not self._review_current(generation):
            self.close()
            return None
        if not pass_allowed(self._write_allowed, permission):
            self._modal(generation, 'ok', self.t('series_manager'), self.t('dvr_operation_disabled'))
            return None
        if proposed is not None and not initial.accepts(proposed):
            self._modal(generation, 'ok', self.t('series_manager'), self.t('pass_studio_error'))
            return None
        return proposed

    def request_dvr(self, row, current, finished, *, source_current, edit=False):
        self._owner()
        if not current() or (row is not None and not row.supported):
            return False
        generation = self._begin()
        if generation is None:
            return False
        self._dvr = DvrReview(row, current, finished, source_current, edit)
        if row is None:
            return self._queue(generation, 'status')
        return self._queue(generation, 'details', key=row.key)

    def _browse(self, generation, rows, provenances=()):
        # Typed key lookup against captured immutable rows, never parse display text.
        if not rows:
            self._show(generation, self.t('live_empty_message'))
            return
        page = 0
        kinds = dict(provenances)
        pager = RowPages(rows, lambda row: rule_label(row, kinds.get(row.key), self.strings), self.t('saved_details_title'))
        while self._valid(generation):
            start, stop, labels = pager.page(page)
            selected_rows = rows[start:stop]
            entries = tuple(('row', row) for row in selected_rows)
            if page:
                entries += (('previous', None),)
            if stop < len(rows):
                entries += (('next', None),)
            labels = list(labels) + [self.t('series_'+kind) for kind, row in entries if kind != 'row']
            answer = self._modal(generation, 'select', self.t('series_manager'), labels)
            if type(answer) is not int or not 0 <= answer < len(entries):
                return
            kind, row = entries[answer]
            if kind == 'row':
                self._queue(generation, 'details', key=row.key)
                return
            page += 1 if kind == 'next' else -1

    def _preview(self, generation, result):
        if not result.matches:
            return self._show(generation, self.t('preview_empty', count=0))
        page = 0
        pager = RowPages(result.matches, lambda row: episode_label(row, self.strings, self._timestamp), self.t('preview_details'))
        while self._valid(generation):
            start, stop, labels = pager.page(page)
            rows = result.matches[start:stop]
            entries = tuple(('row', row) for row in rows)
            if page:
                entries += (('previous', None),)
            if stop < len(result.matches):
                entries += (('next', None),)
            labels = list(labels) + [self.t('series_'+kind) for kind, row in entries if kind != 'row']
            answer = self._modal(generation, 'select', self.t('preview_details'), labels)
            if type(answer) is not int or not 0 <= answer < len(entries):
                return self._valid(generation)
            kind, row = entries[answer]
            if kind != 'row':
                page += 1 if kind == 'next' else -1
                continue
            if not self._show(generation, episode_details(row, result.observed_at, self.strings, self._timestamp)):
                return False
            raw = self._modal(generation, 'select', self.t('preview_details'), [self.t('series_raw')])
            if type(raw) is int and raw == 0:
                if not self._show(generation, row.raw):
                    return False
        return False

    def poll(self):
        self._owner()
        if self._reviewing:
            return
        self._reviewing = True
        try:
            self._poll()
        finally:
            self._reviewing = False

    def _poll(self):
        self._owner()
        if self.worker is None:
            return
        generation = self._generation
        confirmed, dvr = self._confirmed, self._dvr
        if not (dvr.source_current() if confirmed and dvr is not None else self._valid(generation)):
            self.close()
            return
        result = self.worker.poll()
        if type(result) is not ManagerView:
            return
        self._pending, self._confirmed = False, None
        scoped_review = (confirmed is None and result.error is None
                         and result.operation in {'team_search', 'prepare_scoped'})
        if dvr is not None and not scoped_review:
            if confirmed is not None:
                if result.operation != confirmed:
                    result = ManagerView(confirmed, error='pending')
                # The result is from an already confirmed, exact command. Keep
                # source-wide status/readback, but never open over a different row.
                if self._review_current(generation):
                    self._show(generation, self.t(self._error_key(result.error) if result.error else 'dvr_series_verified'))
                if dvr.source_current():
                    dvr.finished(result)
                self._dvr = None
            else:
                self._dvr_result(generation, result, dvr)
            return
        if result.operation == 'status' and self._valid(generation):
            # Status is source-wide, but dialogs and the follow-up list are not.
            self._status_finished(result)
        if self._presentation is not self._presentation_scope():
            if result.operation in {'prepare', 'prepare_scoped'}:
                self.close()  # Drop the unconfirmed review without cross-route activation.
            return
        if result.error is not None:
            self._show(generation, self.t(self._error_key(result.error)))
            return
        if result.operation == 'list':
            self._browse(generation, result.rows, result.provenances)
        elif result.operation == 'team_search':
            self._pick_team(generation, result)
        elif result.operation == 'prepare_scoped' and type(result.plan) is ScopedCreatePlan:
            if not pass_allowed(self._write_allowed, CREATE):
                self._queue(generation, 'abort')
                self._modal(generation, 'ok', self.t('series_manager'), self.t('dvr_operation_disabled'))
                return
            plan = result.plan
            lines = [self.t('pass_draft_team' if plan.family == 'team' else 'pass_draft_advanced'),
                     display_text(plan.name, 128, self.strings),
                     self.t('pass_draft_team_id' if plan.family == 'team' else 'series_scope_title') + ': ' +
                        display_text(plan.match, 128, self.strings),
                     self.t('pass_draft_new' if plan.new_only else 'series_scope_all'),
                     self.t('pass_draft_channel') + ': ' + (plan.channel or self.t('series_scope_any')),
                     self.t('series_new_summary', count=result.preview)]
            answer = self._modal(generation, 'yesno', self.t('series_new'), '\n'.join(lines),
                                 defaultbutton=self._default_no)
            self._queue(generation, 'create' if answer is True else 'abort',
                        **dict(token=result.token, confirmed=True) if answer is True else {})
        elif result.operation == 'prepare':
            if result.plan is None or result.preview is None:
                self.close()
                return
            body = self.t('series_scope', title=result.plan.title,
                details=json.dumps(result.plan.body(), ensure_ascii=False, indent=2))
            if not self._show(generation, body):
                return
            if not self._preview(generation, result):
                return
            # Viewer Close/Back is NOT consent. Always a separate default-No YesNo.
            if not pass_allowed(self._write_allowed, CREATE):
                self._queue(generation, 'abort')
                self._modal(generation, 'ok', self.t('series_manager'), self.t('dvr_operation_disabled'))
                self._event = None
                return
            answer = self._modal(generation, 'yesno', self.t('series_create'), self.t('series_consent'), defaultbutton=self._default_no)
            self._queue(generation, 'create' if answer is True else 'abort',
                        **dict(token=result.token, confirmed=True) if answer is True else {})
            self._event = None
        elif result.operation == 'scope_preview':
            self._scope_preview(generation, result)
        elif result.operation == 'details':
            self._details(generation, result)
        elif result.operation == 'status':
            key = STATUS_MESSAGES.get(result.status_outcome) if result.status_outcome else None
            if key is None or self._show(generation, self.t(key)):
                self._queue(generation, 'list')
        elif result.operation != 'abort':
            self._queue(generation, 'list')

    @staticmethod
    def _error_key(error):
        return {'pending': 'dvr_series_pending', 'storage': 'profile_blocked', 'activity': 'series_activity',
                'capacity': 'series_capacity', 'expired': 'error_expired',
                'stale': 'dvr_pass_changed', 'source': 'dvr_pass_review_refresh',
                'network': 'dvr_pass_review_refresh', 'unsupported': 'series_edit_unsupported',
                'unchanged': 'series_name_unchanged',
                'dvr_operation_disabled': 'dvr_operation_disabled'}.get(error, 'series_stopped')

    def _dvr_result(self, generation, result, review):
        status = review.row is None and result.operation == 'status'
        if status:
            if not review.source_current():
                self.close()
                return
            review.finished(result)  # Same-source status survives leaving Passes.
        if self._presentation is not self._presentation_scope() or not review.current():
            self.close()  # Already-completed transport outcomes remain journaled.
            return
        if result.error is not None:
            self._show(generation, self.t(self._error_key(result.error)))
        elif result.operation == 'scope_preview':
            if review.row is None or result.row != review.row:
                self.close()
                return
            self._scope_preview(generation, result)
            return
        elif result.operation == 'details':
            if review.row is None or result.row != review.row:
                self._show(generation, self.t('dvr_pass_changed'))
                if review.current():
                    review.finished(ManagerView('details', error='stale'))
                self.close()
                return
            if result.control_blocked:
                self._show(generation, self.t('dvr_series_pending'))
                result = ManagerView('details', error='pending')
            else:
                self._details(generation, result)
                return
        elif result.operation == 'status':
            key = STATUS_MESSAGES.get(result.status_outcome) if result.status_outcome else None
            if key is not None:
                self._show(generation, self.t(key))
        elif result.operation != 'abort':
            self._show(generation, self.t('dvr_series_verified'))
        if not status and result.operation != 'abort' and review.current():
            review.finished(result)
        self._dvr = None

    def _scope_preview(self, generation, result):
        if result.scope is None or result.row is None:
            self.close()
            return
        if not pass_allowed(self._write_allowed, SERIES_WRITES['scope']):
            self._queue(generation, 'abort')
            self._modal(generation, 'ok', self.t('series_manager'), self.t('dvr_operation_disabled'))
            return
        before = result.row.payload()['EQ']
        heading = self.t('series_scope_edit')
        if len(result.scope) == 2:
            title, count = result.scope
            heading = self.t('series_scope_title')
            message = self.t('series_title_confirm', before=display_text(before['Title'], 128, self.strings),
                             after=display_text(title, 128, self.strings), count=count)
        else:
            new_only, channel, count = result.scope
            names = {True: self.t('pass_draft_new'), False: self.t('series_scope_all')}
            any_channel = self.t('series_scope_any')
            message = self.t('series_scope_confirm', old_mode=names[before.get('Tags') == 'New'],
                new_mode=names[new_only], old_channel=before.get('Channel') or any_channel,
                new_channel=channel or any_channel, count=count)
        answer = self._modal(generation, 'yesno', heading, message,
                             defaultbutton=self._default_no)
        if answer is True:
            self._queue(generation, 'scope', token=result.token, confirmed=True)
        else:
            self._queue(generation, 'abort')

    def _details(self, generation, result):
        if result.row is None:
            self.close()
            return
        actions = tuple(action for action in result.actions if action in SERIES_WRITES
                        and pass_allowed(self._write_allowed, SERIES_WRITES[action]))
        body = rule_details(result.row, result.provenance, actions, self.strings)
        if result.activity_blocked:
            body += '\n\n' + self.t('series_activity')
        raw = result.row.payload()
        family = pass_family(raw) if result.row.supported else None
        if family == 'series':
            body = self.t('series_scope', title='', details=body)
        editable_scope = 'scope' in actions and family in ('series', 'team', 'advanced') and type(result.token) is str
        if self._dvr is not None and self._dvr.edit:
            if editable_scope:
                self._edit_scope(generation, result, family, raw)
            else:
                self._show(generation, body)
                self._queue(generation, 'abort')
            return
        if not editable_scope and not self._show(generation, body):
            return
        entries = (('details', 'saved_details_title'),) if editable_scope else ()
        if editable_scope and self._dvr is None:
            entries = (('scope', 'pass_studio_edit'), *entries)
        entries += tuple((action, ACTION_KEYS[action]) for action in actions
                         if action in ACTION_KEYS and action not in ('create', 'scope') and type(result.token) is str)
        entries += (('raw', 'series_raw'), ('draft', 'pass_draft'))
        action = None
        while self._review_current(generation):
            action = command(entries, self._modal(generation, 'select', self.t('series_manager'), [self.t(k) for _, k in entries]))
            if action not in ('raw', 'details'):
                break
            if not self._show(generation, result.row.raw if action == 'raw' else body):
                return
        if action == 'draft':
            from .pass_editor_ui import edit_draft

            class ReviewDialog:
                def __getattr__(_, method):
                    return lambda *args, **kwargs: self._modal(generation, method, *args, **kwargs)

            edit_draft(self.t, self.strings, ReviewDialog(), initial=result.row.payload(),
                       valid=lambda: self._review_current(generation))
            if self._review_current(generation):
                self._queue(generation, 'abort')
            return
        if action is None or not pass_allowed(self._write_allowed, SERIES_WRITES[action]):
            self._queue(generation, 'abort')
            return
        values = dict(token=result.token, confirmed=True)
        if action == 'scope':
            self._edit_scope(generation, result, family, raw)
            return
        if action == 'padding':
            snapshot = result.row.payload()
            keys = (('PaddingStart', 'pass_draft_padding_start'), ('PaddingEnd', 'pass_draft_padding_end'))
            field = command(keys, self._modal(generation, 'select', self.t('pass_draft_padding'),
                                               [self.t(label) for _, label in keys]))
            if field is None or not self._review_current(generation):
                self._queue(generation, 'abort')
                return
            previous = snapshot[field]
            value = self._modal(generation, 'input', self.t(dict(keys)[field]) + ' (−18000 to 18000 s)',
                                defaultt=str(previous))
            if not (type(value) is str and re.fullmatch(r'-?[0-9]{1,5}', value)
                    and -18000 <= int(value) <= 18000 and int(value) != previous):
                if value:
                    self._modal(generation, 'ok', self.t('pass_draft_padding'), self.t('series_padding_invalid'))
                self._queue(generation, 'abort')
                return
            values['padding'] = {field: int(value)}
            heading = self.t(dict(keys)[field])
            message = self.t('series_padding_confirm', field=heading, before=previous, after=int(value))
            hint = 'series_padding_later' if field == 'PaddingStart' else 'series_padding_earlier'
            if int(value) < 0:
                message += '\n\n' + self.t(hint)
            answer = self._modal(generation, 'yesno', heading, message, defaultbutton=self._default_no)
            self._queue(generation, action if answer is True else 'abort', **values if answer is True else {})
            return
        if action == 'rename':
            old_name = result.row.payload()['Name']
            name = self._modal(generation, 'input', self.t('series_rename'), defaultt=old_name)
            if type(name) is not str or not name.strip():
                self._queue(generation, 'abort')
                return
            if name == old_name:
                self._modal(generation, 'ok', self.t('series_rename'), self.t('series_name_unchanged'))
                self._queue(generation, 'abort')
                return
            values['name'] = name
            if not self._show(generation, name):
                return
        answer = self._modal(generation, 'yesno', self.t(ACTION_KEYS[action]), self.t('series_consent'), defaultbutton=self._default_no)
        self._queue(generation, action if answer is True else 'abort', **values if answer is True else {})

    def _edit_scope(self, generation, result, family, raw):
        form = self._edit_form(generation, PassForm.scope(family, raw), SERIES_WRITES['scope'])
        if form is None:
            if self._review_current(generation):
                self._queue(generation, 'abort')
        elif family == 'advanced':
            self._queue(generation, 'scope_preview', token=result.token, title=form.match)
        else:
            self._queue(generation, 'scope_preview', token=result.token, new_only=form.new_only, channel=form.channel)
