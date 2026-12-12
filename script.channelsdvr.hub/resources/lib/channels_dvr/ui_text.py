"""Pure, stable English catalog and immutable owner-captured text.

Capture once after the real Addon is assigned. Only strings cross to workers;
neither the provider nor a window is retained. Language changes apply on reopen.
Provider data is a format VALUE, never a message key or a template.
"""
from string import Formatter
from types import MappingProxyType
from collections.abc import Callable, Mapping
from .ui_operations_catalog import ROWS as OPERATION_ROWS
from .ui_final_catalog import ROWS as FINAL_ROWS
from .ui_build_catalog import ROWS as BUILD_ROWS
from .ui_build_catalog import RESERVED_IDS as BUILD_RESERVED_IDS
from .ui_artwork_catalog import ROWS as ARTWORK_ROWS
from .ui_artwork_catalog import RESERVED_IDS as ARTWORK_RESERVED_IDS
from .storage_catalog import ROWS as STORAGE_ROWS
from .series_manager_catalog import ROWS as SERIES_ROWS
from .playback_catalog import ROWS as PLAYBACK_ROWS
from .dashboard_catalog import ROWS as DASHBOARD_ROWS
from .dvr_catalog import ROWS as DVR_ROWS
from .recordings_catalog import ROWS as RECORDINGS_ROWS

_ROWS = (
    ('manual_timer_confirm', 31252, 'Schedule this timed recording on Channels DVR?'),
    ('manual_timer_saved', 31253, 'Scheduled and verified in the Channels DVR calendar.'),
    ('manual_timer_unsupported', 31254, 'This Channels DVR build has not been verified for timed recordings. Nothing was sent.'),
    ('manual_timer_minutes', 31250, '{minutes} minutes'),
    ('manual_timer_custom', 31251, 'Enter another value…'),
    ('manual_timer_draft', 31243, 'Set up a timed recording'),
    ('manual_timer_heading', 31244, 'Timed recording'),
    ('manual_timer_start', 31245, 'Start in how many minutes? (31–2880)'),
    ('manual_timer_length', 31246, 'Record for how many minutes? (1–240)'),
    ('manual_timer_default', 31247, 'Manual recording'),
    ('manual_timer_bad', 31248, 'This channel or timer value could not be verified.'),
    ('manual_timer_review', 31249, 'Channel: {channel}\nStart: {start}\nEnd: {end}\nLength: {minutes} minutes'),
    ('pass_draft', 31210, 'Draft pass options (no DVR changes)'),
    ('pass_draft_family', 31211, 'Pass type'),
    ('pass_draft_series', 31212, 'Series pass'),
    ('pass_draft_team', 31213, 'Team pass'),
    ('pass_draft_advanced', 31214, 'Advanced pass'),
    ('pass_draft_series_id', 31215, 'Channels series ID'),
    ('pass_draft_team_id', 31216, 'Channels team ID'),
    ('pass_draft_bad', 31217, 'That draft value is not supported. No change was made.'),
    ('pass_draft_review', 31218, 'Review draft'),
    ('pass_draft_name', 31219, 'Pass name'),
    ('pass_draft_episodes', 31220, 'Episodes'),
    ('pass_draft_channel', 31221, 'Channel'),
    ('pass_draft_padding', 31222, 'Padding (seconds)'),
    ('pass_draft_retention', 31223, 'Keep recordings'),
    ('pass_draft_limit', 31224, 'Recording limit (0 = no limit)'),
    ('pass_draft_rerecord', 31225, 'Re-record'),
    ('pass_draft_condition', 31226, 'Edit condition'),
    ('pass_draft_notice', 31227, 'Draft only. Back discards it. Nothing is sent to the DVR.'),
    ('pass_draft_empty', 31228, 'Add at least one matching condition.'),
    ('pass_draft_new', 31229, 'New episodes only'),
    ('pass_draft_all', 31230, 'All'),
    ('pass_draft_any_channel', 31231, 'Any channel'),
    ('pass_draft_padding_start', 31232, 'Start padding'),
    ('pass_draft_padding_end', 31233, 'End padding'),
    ('pass_draft_signed_seconds', 31234, 'Signed seconds'),
    ('pass_draft_unwatched', 31235, 'Keep unwatched plus a count of watched'),
    ('pass_draft_last', 31236, 'Keep the most recent'),
    ('pass_draft_keep_count', 31237, 'How many to keep'),
    ('pass_draft_operator', 31238, 'Operator'),
    ('pass_draft_remove_condition', 31239, 'Remove this condition'),
    ('pass_draft_lists', 31240, 'Values (separate with semicolons)'),
    ('pass_draft_value', 31241, 'Condition value'),
    ('dvr_health', 31180, 'Run DVR health checks'),
    ('dvr_health_working', 31181, 'Checking the connected DVR without making changes…'),
    ('dvr_health_server', 31182, 'Server connection and supported build'),
    ('dvr_health_dvr', 31183, 'Storage telemetry available'),
    ('dvr_health_activity', 31184, 'DVR activity readable'),
    ('dvr_health_sources', 31185, 'Source inventory readable'),
    ('dvr_health_passes', 31186, 'Saved passes readable'),
    ('dvr_health_lineup', 31187, 'Channel lineup readable'),
    ('dvr_health_guide', 31188, 'Current Guide sample'),
    ('dvr_health_jobs', 31189, 'Recording calendar readable'),
    ('dvr_health_reception', 31190, 'Tuner reception or recording capture'),
    ('dvr_health_external', 31191, 'Remote access, provider sign-in and log submission'),
    ('dvr_health_pass', 31192, 'PASS'),
    ('dvr_health_fail', 31193, 'FAIL'),
    ('dvr_health_skip', 31194, 'NOT TESTED'),
    ('dvr_health_row', 31195, '{result} · {label}'),
    ('dvr_health_limit', 31196, 'These are metadata checks, not the Channels web troubleshooting suite. Readable data does not prove a tuner is free or a recording will work.'),
    ('dvr_health_timeout', 31197, 'The DVR health check timed out. No DVR changes were made.'),
    ('airing_fact_year', 31201, 'Release year: {value}'),
    ('airing_fact_genres', 31202, 'Genres: {value}'),
    ('airing_fact_cast', 31203, 'Cast: {value}'),
    ('airing_fact_directors', 31204, 'Directed by: {value}'),
    ('airing_fact_episode', 31205, 'S{season:02d}E{episode:02d}'),
    ('dvr_write_settings', 31172, 'DVR permissions'),
    ('dvr_allow_record_create', 31173, 'Allow scheduling recordings'),
    ('dvr_allow_record_cancel', 31174, 'Allow cancelling scheduled recordings'),
    ('dvr_allow_pass_create', 31175, 'Allow creating passes'),
    ('dvr_allow_pass_changes', 31176, 'Allow changing passes'),
    ('dvr_allow_pass_remove', 31177, 'Allow removing passes'),
    ('dvr_write_help', 31178, 'Off by default. Enabling an action still requires confirmation for each DVR change.'),
    ('dvr_operation_disabled', 31179, 'This action is off. Enable it under Add-on settings → DVR permissions.'),
    ('appearance', 31120, 'Appearance'),
    ('guide_local_library_match', 31141, 'Guide: check Kodi library'),
    ('guide_local_library_help', 31142, 'After you pause on a listing, check the current Kodi video library for a title match. Does not contact Channels or open media.'),
    ('local_match_movie', 31143, 'Kodi library: movie title match'),
    ('local_match_show', 31144, 'Kodi library: show title match (episode not confirmed)'),
    ('local_match_episode', 31145, 'Kodi library: show and episode title match'),
    ('local_match_none', 31146, 'Kodi library: no title match'),
    ('local_match_ambiguous', 31147, 'Kodi library: multiple possible matches'),
    ('local_match_unavailable', 31148, 'Kodi library: check unavailable'),
    ('hub_time_format', 31131, 'Time format'),
    ('hub_time_regional', 31132, 'Kodi regional settings'),
    ('hub_time_12h', 31133, '12-hour (AM/PM)'),
    ('hub_time_24h', 31134, '24-hour'),
    ('hub_time_offset', 31135, 'UTC offset'),
    ('hub_time_offset_always', 31136, 'Always show'),
    ('source_duplicate_name', 31140, '{name} ({fallback})'),
    ('hub_time_offset_needed', 31137, 'Show for repeated local times'),
    ('hub_time_help', 31138, 'Changes times throughout Hub. Dates follow Kodi regional settings. Close and reopen Hub to apply.'),
    ('hub_time_offset_help', 31139, 'Show the time zone offset for every time, or only when a local clock time repeats after a clock change. Close and reopen Hub to apply.'),
    ('hub_theme', 31121, 'Hub theme'),
    ('theme_preview_title', 31165, 'Guide preview'),
    ('theme_preview_saved', 31166, 'Saved theme: {theme}'),
    ('theme_preview_keys', 31167, 'Up/Down: preview   •   OK: save for next time Hub opens   •   Back: cancel'),
    ('theme_preview_sample', 31168, 'Evening Movie'),
    ('theme_preview_next', 31169, 'Coming up: Local News'),
    ('theme_preview_note', 31170, 'Sample programme • TV-PG'),
    ('theme_preview_failed', 31171, 'Could not save the theme. Your preview was not applied.'),
    ('hub_theme_purple', 31125, 'Purple'),
    ('hub_theme_teal', 31126, 'Teal'),
    ('hub_theme_default', 31122, 'Classic Blue'),
    ('hub_theme_amber', 31162, 'Amber'),
    ('hub_theme_forest', 31163, 'Forest'),
    ('hub_theme_rose', 31164, 'Rose'),
    ('hub_theme_contrast', 31123, 'High contrast'),
    ('hub_theme_help', 31124, 'Changes text and surfaces in Hub. Close and reopen Hub to apply. Does not change the Kodi skin.'),
    ('hub_channel_prefs', 31060, 'Hub channel preferences'),
    ('hub_channel_prefs_for', 31061, 'Hub channel preferences: {channel}'),
    ('hub_channel_favourite', 31062, 'Add to Hub Favourites'),
    ('hub_channel_unfavourite', 31063, 'Remove from Hub Favourites'),
    ('hub_channel_hide', 31064, 'Hide this channel in Hub'),
    ('hub_channel_unhide', 31065, 'Unhide this channel in Hub'),
    ('hub_channel_show_hidden', 31066, 'Show channels hidden in Hub'),
    ('hub_channel_show_favourites', 31067, 'Show Hub Favourites'),
    ('hub_channel_show_all', 31068, 'Show all non-hidden channels'),
    ('hub_channel_favourites', 31069, 'Hub Favourites'),
    ('hub_channel_hidden', 31081, 'Hidden in Hub'),
    ('hub_channel_prefs_failed', 31082, 'Could not save or read Hub-only channel preferences. No DVR settings were changed.'),
    ('guide_source', 31255, 'Guide source'),
    ('guide_source_group', 31256, '{group} · {source}'),
    ('guide_source_missing', 31257, 'The saved Guide source is no longer in the DVR channel catalog. Showing All sources.'),
    ('guide_source_save_failed', 31258, 'Could not save the Guide source preference.'),
    ('guide_source_no_listed_channels', 31259, 'Selected source (no listed channels)'),
    ('guide_listings', 31260, 'TV Listings'),
    ('guide_airing_end', 31261, 'Ends {end}'),
    ('guide_actions_button', 31263, 'Actions'),
    ('guide_pane_keys', 31262, 'OK: Focus Details  ·  Pane: Left/Right for actions, Up/Down/Back for listings  ·  Info: Details'),
    ('sources_channels', 31040, 'Sources & channels'),
    ('sources_unavailable', 31041, 'No DVR channel list is available. Connect or refresh listings first.'),
    ('sources_counts', 31042, 'Sources represented: {sources} | Listed channels: {channels} | Hidden reported: {hidden}'),
    ('sources_retained', 31043, 'Last loaded channel list; it may be out of date.'),
    ('sources_loaded', 31044, 'From the last completed channel listing read.'),
    ('sources_scope', 31045, 'Read-only. Source numbers are assigned by Hub, not DVR device names. Hidden channels are counted, not listed. Sources without listed channels may not appear. Tuner availability is unknown.'),
    ('sources_empty', 31046, 'No channels are listed.'),
    ('sources_overview', 31047, 'Overview and coverage'),
    ('sources_row', 31048, '{source} | {count} listed'),
    ('sources_limit', 31049, 'Showing up to {count} sources.'),
    ('sources_changed', 31050, 'The channel list changed. Reopen Sources & channels to see the current list.'),
    ('sources_guide_mapped', 31051, 'Guide station assigned'),
    ('sources_guide_missing', 31052, 'No guide station assigned'),
    ('sources_guide_unknown', 31053, 'Guide station unknown'),
    ('sources_channel_row', 31054, '{number}  {name}  ·  {mapping}'),
    ('sources_channel_limit', 31055, 'Showing {count} of {total} channels from this source.'),
    ('sources_channel_range', 31090, 'Channels {first}–{last} of {total}'),
    ('sources_manage_hint', 31056, 'Manage on Channels DVR: open your usual web admin address and choose Settings > Sources.'),
    ('guide_quality_rating', 31026, 'Quality: {rating}'),
    ('favourite_menu', 31020, 'Add shortcut to Kodi Favourites'),
    ('favourite_exists', 31021, 'This shortcut is already in Kodi Favourites.'),
    ('favourite_added', 31022, 'Shortcut added. Find it in Kodi Favourites.'),
    ('favourite_unavailable', 31023, 'Could not confirm the shortcut. Check Kodi Favourites.'),
    ('connection', 30000, 'Connection'),
    ('address', 30001, 'DVR IP address'),
    ('address_help', 30002, 'Enter a numeric DVR IP (e.g. 192.0.2.10) or http://IP:8089. Uses HTTP port 8089. Hostnames, HTTPS, other ports, credentials and paths are unsupported.'),
    ('build', 30003, 'Minimum supported DVR version'),
    ('build_help', 30004, 'DVR versions 2026.08.07.0346 and newer are accepted. The minimum is fixed by this add-on; the saved legacy build value is retained but does not change it. API changes require manual testing and an add-on update if needed. Development DVR only; no account or production-server access.'),
    ('connect_on_open', 30005, 'Connect automatically when Hub opens'),
    ('connect_help', 30006, 'Load listings from the configured DVR when Hub opens. Connection > Connect also turns this on. Turning this off leaves Hub disconnected. Scheduling and pass changes always need separate confirmation; existing DVR rules keep running.'),
    ('developer', 30100, 'Developer tools'),
    ('show_developer', 30101, 'Show developer tools'),
    ('developer_help', 30102, 'Show demo listings and fixed diagnostic tools. Does not change connection permissions or recording safeguards. Demo listings open only when you choose Open demo guide.'),
    ('guide', 30106, 'Guide'),
    ('recordings', 30107, 'Recordings'),
    ('scheduled', 30108, 'Scheduled'),
    ('search_programmes', 30109, 'Search programmes'),
    ('recording_tools', 30110, 'Recording tools'),
    ('collection', 30111, 'Collection'),
    ('now', 30112, 'Now'),
    ('date_time', 30113, 'Date and time'),
    ('previous_hour', 30114, 'Previous hour'),
    ('next_hour', 30115, 'Next hour'),
    ('schedule', 30116, 'Schedule selected programme'),
    ('recording_status', 30117, 'Recording status'),
    ('programme_tools', 30118, 'Programme pass tools'),
    ('settings', 30119, 'Settings'),
    ('exit', 30120, 'Exit'),
    ('configure', 30121, 'Configure DVR address'),
    ('connect', 30122, 'Connect'),
    ('refresh', 30123, 'Refresh listings'),
    ('connection_status', 30124, 'Connection status'),
    ('disconnect', 30125, 'Disconnect'),
    ('connection_settings', 30126, 'Kodi add-on preferences'),
    ('connect_first', 30127, 'Connect to your DVR first.'),
    ('configure_first', 30128, 'In Settings or Connection > Configure DVR address, set a numeric IP, then Connect. Uses HTTP port 8089; no hostnames.'),
    ('not_connected', 30129, 'Not connected'),
    ('connection_prompt', 30130, 'Connect to your DVR to load listings. Use Settings or Configure to enter an approved DVR address, then choose Connect.'),
    ('disconnect_help', 30131, 'Disconnecting this guide does not stop DVR recordings or remove saved passes.'),
    ('header', 30132, 'Channels DVR Hub | {view}'),
    ('demo_guide', 30133, 'Demo guide'),
    ('listings_footer', 30135, 'DVR listings • [?] End time unknown'),
    ('demo_footer', 30136, 'Sample listings — not your DVR'),
    ('no_listings', 30137, 'No listings loaded'),
    ('preparing_guide', 30138, 'Preparing guide…'),
    ('guide_unavailable', 30139, 'Guide unavailable'),
    ('empty_update', 30140, 'No listings in the last successful update'),
    ('empty_view', 30141, '{view}: {status}'),
    ('refresh_hint', 30142, 'Settings > Refresh listings.'),
    ('demo_hint', 30143, 'Developer tools > Demo data status > Recover. OK explains this Demo state.'),
    ('search', 30144, 'Search'),
    ('recent', 30145, 'Recent recordings'),
    ('movies', 30146, 'Movies'),
    ('open_demo', 30147, 'Open demo guide'),
    ('close_demo', 30148, 'Close demo guide'),
    ('demo_status', 30149, 'Demo data status'),
    ('demo_stress', 30150, 'Demo guide stress test / restore'),
    ('demo_exercise', 30151, 'Fixed UI exercises'),
    ('index_status', 30152, 'Guide index status'),
    ('timing', 30153, 'UI timing diagnostics'),
    ('connection_diagnostics', 30154, 'Detailed connection diagnostics'),
    ('demo_first', 30155, 'Open a demo guide from Developer tools to use sample scenarios and exercises.'),
    ('all_channels', 30156, 'All channels'),
    ('visible_channels', 30157, 'Visible channels'),
    ('favourites', 30158, 'Favourites'),
    ('station_unavailable', 30159, 'Station details unavailable'),
    ('station_blank', 30160, 'Station details blank'),
    ('general', 30161, 'General'),
    ('empty_collection', 30162, 'Empty demo collection'),
    ('connection_counts', 30163, 'Channels: {channels}; programmes: {events}\nRecordings: {recordings}; scheduled items: {jobs}'),
    ('partial_read', 30164, 'Listings were read in parts and may have changed during loading.'),
    ('search_enter', 30165, 'Enter search text…'),
    ('search_clear', 30167, 'Clear search'),
    ('search_input', 30168, 'Search (up to 128 characters)'),
    ('search_limit', 30169, 'Use up to 128 characters.'),
    ('choose_date', 30170, 'Choose date and hour'),
    ('earliest', 30171, 'Earliest listing time'),
    ('latest', 30172, 'Latest listing time'),
    ('date_offset', 30173, 'Choose a time'),
    ('preview', 30174, 'Preview matching airings'),
    ('saved_series', 30175, 'Saved passes for this series (read only)'),
    ('prepare_pass', 30176, 'Prepare programme pass'),
    ('pass_status', 30177, 'Programme pass status'),
    ('operation_history', 30178, 'Saved operation history (read only)'),
    ('history_warning', 30179, "Saved local history, not the DVR's current state. It does not prove ownership or allow changes. Archived records cannot Save or Remove. No automatic changes or retries."),
    ('history_local', 30180, "This view uses the worker's last saved copy. Reopening it does not read the DVR or reload history from disk."),
    ('archived', 30181, 'Archived'),
    ('current_record', 30182, 'Current saved record'),
    ('unavailable', 30183, 'Unavailable'),
    ('not_recorded', 30184, 'Not recorded'),
    ('history_row', 30185, '#{sequence} {location} | Saved status: {state} | {title}'),
    ('history_details', 30186, 'Operation #{sequence} — {location}\nSaved status: {state}\nSelected programme: {title}\nStart: {start}\nEnd: {end}\nProgramme-only identifiers: EQ.SeriesID + EQ.ProgramID (private values not shown)\nDVR returned an identifier: {returned}\nSaved removal check: {proof}; not a current absence check.\n\n{local}\n\n{warning}'),
    ('history_empty', 30187, 'No local history is present in this saved copy. This does not prove that the DVR has no rules.'),
    ('time_unavailable', 30188, 'Time unavailable (outside the supported range)'),
    ('state_create_unknown', 30189, 'Creation not confirmed'),
    ('state_owned', 30190, 'Verified at the saved observation'),
    ('state_remove_unknown', 30191, 'Removal not confirmed'),
    ('state_removed', 30192, 'Removal saved'),
    ('yes', 30193, 'Yes'),
    ('no', 30194, 'No'),
    ('guide_day', 30980, 'Listing day'),
    ('guide_no_channels', 30981, 'No channels here'),
    ('guide_top_navigation', 31070, 'Go to top tabs'),
    ('guide_dense_notice', 30984, 'Some listings hidden. Use arrows or change time.'),
    ('search_category_guide', 30995, 'Guide programmes'),
    ('search_category_scheduled', 30988, 'Scheduled recordings'),
    ('search_coverage', 30989, 'Coverage'),
    ('search_local', 30990, 'Local listings only'),
    ('search_partial', 30991, 'Partial'),
    ('search_capped', 30992, 'Input capped'),
    ('search_show_dvr', 30993, 'Show in DVR'),
    ('search_open_recording', 30994, 'Open recording'),
    ('startup_view', 30996, 'Startup view'),
    ('startup_last', 30997, 'Last primary view'),
    ('guide_library_copies', 31151, 'Kodi library copies…'),
    ('library_copy_matches', 31152, 'Possible Kodi library matches'),
    ('library_copy_none', 31153, 'No matching title in the Kodi library.'),
    ('library_copy_show_only', 31154, 'Kodi has the show, but no matching episode was found.'),
    ('library_copy_too_many', 31155, 'Too many matching copies to list here. Search in Kodi Videos.'),
    ('library_copy_numbered', 31156, '{title} (copy {number})'),
    ('library_copy_view', 31157, 'View Kodi copy details'),
    ('library_copy_play', 31158, 'Play Kodi copy'),
    ('library_copy_changed', 31159, 'Could not recheck this Kodi copy. Open Programme details again.'),
    ('library_copy_play_failed', 31160, 'Kodi could not open this copy for playback.'),
    ('scope_copy_footer', 31161, '{close} | Up/Down: scroll | Right: Kodi library | Back: close'),
    ('guide_programme_actions', 31149, 'Programme actions'),
) + OPERATION_ROWS + FINAL_ROWS + BUILD_ROWS + ARTWORK_ROWS + STORAGE_ROWS + SERIES_ROWS + PLAYBACK_ROWS + DASHBOARD_ROWS + DVR_ROWS + RECORDINGS_ROWS
IDS = MappingProxyType({key: number for key, number, _ in _ROWS})
FALLBACK = MappingProxyType({key: value for key, _, value in _ROWS})
RESERVED_IDS = BUILD_RESERVED_IDS | ARTWORK_RESERVED_IDS | frozenset((
    30103, 30104, 30105, 30134, 30166, 30461, 30473, 30498, 30527, 30703, 30710))
if set(IDS.values()) & RESERVED_IDS:
    raise ValueError('Retired localization IDs must never be reused')


def _fields(template: str) -> frozenset[str]:
    fields = []
    for _, field, spec, conversion in Formatter().parse(template):
        if field is not None:
            if not field.isidentifier() or spec or conversion:
                raise ValueError('only named value placeholders are supported')
            fields.append(field)
    return frozenset(fields)


def capture(getter: Callable[[int], str] | None = None, *, keys=None) -> Mapping[str, str]:
    """Owner calls the supplied Kodi Addon getter once per ID, no lazy callback."""
    values = {}
    required = tuple(FALLBACK) if keys is None else tuple(dict.fromkeys(keys))
    for key in required:
        english = FALLBACK[key]
        value = english
        if getter is not None:
            try:
                translated = getter(IDS[key])
                if (type(translated) is str and translated.strip()
                        and translated.strip() not in (str(IDS[key]), '#' + str(IDS[key]))
                        and _fields(translated) == _fields(english)):
                    value = translated
            except Exception:
                pass  # SDK failure or bad translation: deterministic English.
        values[key] = value
    return MappingProxyType(values)


def text(strings: Mapping[str, str], key: str, **values: object) -> str:
    english = FALLBACK[key]
    template = strings.get(key, english)
    try:
        return template.format(**values)
    except (ValueError, KeyError, AttributeError, IndexError, TypeError):
        return english.format(**values)
