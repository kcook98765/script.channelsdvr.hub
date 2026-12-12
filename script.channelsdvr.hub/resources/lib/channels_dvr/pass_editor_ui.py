"""Remote-friendly local Pass drafts. No HTTP, storage or server Save action."""
from .pass_editor_draft import FIELDS, KEEP_COUNTS, LIMITS, PassDraft, operator_label_key
from .series_models import SeriesContractError
from .pass_browser import display_text
from .ui_menu import command
from .ui_modal import dialog_for


def edit_draft(t, strings, dialog, *, initial=None, valid=lambda: True):
    def select(heading, options):
        result = dialog.select(t(heading), [caption for _, caption in options])
        return command(tuple(options), result) if valid() else None

    def ask(heading, default=''):
        result = dialog.input(t(heading), defaultt=default)
        return result.strip() if valid() and type(result) is str and result.strip() else None

    family = None
    if initial is None:
        family = select('pass_draft_family', [('series', t('pass_draft_series')),
                        ('team', t('pass_draft_team')), ('advanced', t('pass_draft_advanced'))])
        if family is None:
            return
        initial = dict(Name=t('pass_draft_advanced'), EQ={}, PaddingStart=0,
                       PaddingEnd=0, KeepOnly='', KeepNum=0, Limit=0, Rerecord=False)
        if family != 'advanced':
            ident = ask('pass_draft_team_id' if family == 'team' else 'pass_draft_series_id')
            if ident is None:
                return
            initial['Name'] = t('pass_draft_team' if family == 'team' else 'pass_draft_series')
            initial['EQ'] = {'TeamIDs' if family == 'team' else 'SeriesID': ident, 'Tags': 'New'}
    try:
        draft = PassDraft.read(initial)
    except (ValueError, TypeError, SeriesContractError):
        # The draft must never display unbounded or non-JSON provider content.
        dialog.ok(t('pass_draft'), t('pass_draft_bad'))
        return

    def safe(value, maximum=80):
        return display_text(str(value), maximum, strings) or ''

    entries = [('review', t('pass_draft_review')), ('name', t('pass_draft_name')),
               ('episodes', t('pass_draft_episodes')), ('channel', t('pass_draft_channel')),
               ('padding', t('pass_draft_padding')), ('retention', t('pass_draft_retention')),
               ('limit', t('pass_draft_limit')), ('rerecord', t('pass_draft_rerecord')),
               ('condition', t('pass_draft_condition')), ('close', t('close'))]
    while valid():
        raw = draft.payload()
        choice = select('pass_draft', entries)
        if choice in (None, 'close'):
            return
        try:
            if choice == 'review':
                parts = [t('pass_draft_notice'), safe(raw.get('Name', ''), 128),
                         t('pass_draft_padding') + ': ' + safe(raw.get('PaddingStart')) + ' / ' + safe(raw.get('PaddingEnd')),
                         t('pass_draft_retention') + ': ' + safe(raw.get('KeepOnly')) + ' / ' + safe(raw.get('KeepNum')),
                         t('pass_draft_limit') + ': ' + safe(raw.get('Limit')),
                         t('pass_draft_rerecord') + ': ' + t('yes' if raw.get('Rerecord') is True else 'no')]
                for operator in ('EQ','NE','IN','NI','LT','GT'):
                    cells = raw.get(operator)
                    if type(cells) is dict:
                        parts.extend(f'{name} {t(operator_label_key(name, operator))} {safe(value, 160)}' for name, value in cells.items()
                                     if operator in FIELDS.get(name, ()))
                if not draft.has_condition():
                    parts.append(t('pass_draft_empty'))
                if not draft.has_positive_condition():
                    parts.append(t('pass_rule_positive_required'))
                dialog.textviewer(t('pass_draft_review'), '\n'.join(parts))
            elif choice == 'name':
                value = ask('pass_draft_name', safe(raw.get('Name', ''), 128))
                if value is not None:
                    draft = draft.options(Name=value)
            elif choice == 'episodes':
                mode = select('pass_draft_episodes', [('new', t('pass_draft_new')), ('all', t('pass_draft_all'))])
                if mode is not None:
                    draft = draft.condition('EQ', 'Tags', 'New' if mode == 'new' else None)
            elif choice == 'channel':
                channel_choice = select('pass_draft_channel', [('set', t('pass_draft_channel')), ('clear', t('pass_draft_any_channel'))])
                if channel_choice == 'clear':
                    draft = draft.condition('EQ', 'Channel', None)
                elif channel_choice == 'set':
                    value = ask('pass_draft_channel')
                    if value is not None:
                        draft = draft.condition('EQ', 'Channel', value)
            elif choice == 'padding':
                key = select('pass_draft_padding', [('PaddingStart', t('pass_draft_padding_start')),
                                                   ('PaddingEnd', t('pass_draft_padding_end'))])
                if key is not None:
                    value = ask('pass_draft_signed_seconds', safe(raw.get(key, 0)))
                    if value is not None:
                        draft = draft.options(**{key: int(value)})
            elif choice == 'retention':
                mode = select('pass_draft_retention', [('all', t('pass_draft_all')), ('unwatched', t('pass_draft_unwatched')),
                                                      ('last', t('pass_draft_last'))])
                if mode is not None:
                    counts = (0, *KEEP_COUNTS) if mode == 'unwatched' else KEEP_COUNTS
                    count = 0 if mode == 'all' else select('pass_draft_keep_count', [(n, str(n)) for n in counts])
                    if count is not None:
                        draft = draft.options(KeepOnly='' if mode == 'all' else mode, KeepNum=count)
            elif choice == 'limit':
                value = select('pass_draft_limit', [(n, str(n)) for n in LIMITS])
                if value is not None:
                    draft = draft.options(Limit=value)
            elif choice == 'rerecord':
                value = select('pass_draft_rerecord', [('yes', t('yes')), ('no', t('no'))])
                if value is not None:
                    draft = draft.options(Rerecord=value == 'yes')
            elif choice == 'condition':
                field = select('pass_draft_condition', [(name, name) for name in FIELDS])
                if field is None:
                    continue
                op = select('pass_draft_operator', [(name, t(operator_label_key(field, name))) for name in FIELDS[field]])
                if op is None:
                    continue
                mode = select('pass_draft_condition', [('set', t('pass_draft_condition')), ('clear', t('pass_draft_remove_condition'))])
                if mode == 'clear':
                    draft = draft.condition(op, field, None)
                elif mode == 'set':
                    value = ask('pass_draft_lists' if op in ('IN', 'NI') else 'pass_draft_value')
                    if value is None:
                        continue
                    if op in ('IN', 'NI'):
                        value = value.split(';')
                    elif field in ('SeasonNumber', 'EpisodeNumber'):
                        value = int(value)
                    draft = draft.condition(op, field, value)
        except (ValueError, TypeError, SeriesContractError):
            if valid():
                dialog.ok(t('pass_draft'), t('pass_draft_bad'))


def open_draft(w, gui):
    w._dispatcher.assert_owner()
    route = w._route
    edit_draft(w.t, w.strings, dialog_for(w, gui), valid=lambda: w._owns_input() and w._route is route)
