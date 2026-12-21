"""Compile and import the packaged runtime and run focused offline tests on Python 3.8."""
import importlib
from pathlib import Path
import runpy
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
# Python 3.8's stdlib may run uname during uuid's first import, before the guard.
import uuid  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / 'script.channelsdvr.hub'
LIB = ADDON / 'resources' / 'lib'
TESTS = (
    'test_guide_fill',
    'test_guide_slot_fill',
    'test_native_guide_omissions',
    'test_native_grid',
    'test_guide_rechecks',
    'test_guide_sync_report',
    'test_navigation.NavigationTests.test_small_cold_guide_report_and_export_with_progress_hidden',
    'test_navigation.NavigationTests.test_small_saved_guide_report_preserves_prior_slot_with_progress_hidden',
    'test_navigation.NavigationTests.test_small_clean_cold_guide_report_and_timeout_control',
    'test_kodi_compat',
    'test_matrix_guide_recording',
    'test_stock_guide_recording',
    'test_guide_library_actions',
    'test_guide_library_match',
    'test_guide_web',
    'test_metadata_repository.ListingAdmissionTests',
    'test_native_playback',
    'test_recordings_setup',
    'test_display_text',
    'test_navigation.NavigationTests.test_kodi_entry_keeps_cold_recordings_when_guide_is_incomplete',
    'test_navigation.NavigationTests.test_post_31_cold_preview_navigation_and_positive_recovery',
    'test_navigation.NavigationTests.test_incomplete_guide_watch_explicit_source_and_two_reads_with_review',
    'test_navigation.NavigationTests.test_incomplete_guide_watch_revokes_source_choice_on_changed_scope',
    'test_navigation.NavigationTests.test_incomplete_guide_watch_uses_single_explicit_source_filter',
    'test_navigation.NavigationTests.test_watch_retains_selected_channel_during_a_foreground_guide_refresh',
    'test_guide_day_cache.DailyGuideTests.test_staged_preload_holds_result_for_live_watch_then_resumes',
    'test_metadata_http.MetadataHttpTests.test_cache_cancellation_closes_in_flight_guide_body_before_more_reads_or_decode',
    'test_navigation.NavigationTests.test_direct_file_fallback_notifies_once_without_losing_fullscreen_return_focus',
    'test_navigation.NavigationTests.test_fullscreen_live_return_restores_watch_pane_on_same_airing',
    'test_navigation.NavigationTests.test_default_watch_does_not_need_confirmation_sdk_and_uses_fresh_attempt_once',
    'test_navigation.NavigationTests.test_live_watch_revokes_authority_on_second_read_input_or_developer_setting_change',
    'test_navigation.NavigationTests.test_matrix_watch_uses_exact_review_and_preserves_provider_and_dispatch_guards',
    'test_navigation.NavigationTests.test_guide_pane_player_settings_opens_fixed_native_window_and_restores_focus_on_back',
    'test_navigation.NavigationTests.test_grouped_guide_watch_rechecks_scoped_export_before_one_native_send',
    'test_navigation.NavigationTests.test_watch_validates_hls_player_only_for_hls',
    'test_navigation.NavigationTests.test_recording_play_ignores_live_player_and_oldest_preferences',
    'test_navigation.NavigationTests.test_live_inputstream_setup_requires_an_explicit_current_choice',
    'test_navigation.NavigationTests.test_dvr_toolbar_create_opens_studio_then_reviews_exact_worker_plan',
    'test_navigation.NavigationTests.test_grouped_guide_actions_and_search_reveal_return_to_exact_bookmark',
    'test_navigation.NavigationTests.test_grouped_guide_keeps_previous_rows_during_partial_refresh',
    'test_navigation.NavigationTests.test_cached_scroll_adoption_rejects_regression_and_keeps_the_live_session',
    'test_pass_studio',
    'test_playback_adapter',
    'test_ui_dispatch',
)


def import_runtime():
    # Only import-time bases and the add-on path are supplied. No SDK calls can
    # succeed beyond them, and run_path leaves the Kodi script entry points idle.
    fakes = {name: ModuleType(name) for name in ('xbmc', 'xbmcaddon', 'xbmcgui', 'xbmcvfs')}
    fakes['xbmcgui'].WindowXML = type('WindowXML', (), {})
    fakes['xbmcgui'].WindowXMLDialog = type('WindowXMLDialog', (), {})

    def addon(ident):
        if ident != ADDON.name:
            raise ValueError('unexpected add-on ID')
        return SimpleNamespace(getAddonInfo={'path': str(ADDON)}.__getitem__)

    fakes['xbmcaddon'].Addon = addon
    with patch.dict(sys.modules, fakes):
        for module in sorted((LIB / 'channels_dvr').glob('*.py')):
            name = 'channels_dvr' if module.stem == '__init__' else 'channels_dvr.' + module.stem
            importlib.import_module(name)
        sys.path.insert(0, str(ADDON))
        try:
            for script in sorted(ADDON.glob('*.py')):
                runpy.run_path(str(script))
        finally:
            sys.path.remove(str(ADDON))


def main():
    if sys.version_info[:2] != (3, 8):
        raise SystemExit('Run this gate with Python 3.8.')
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(LIB), str(ROOT / 'tests')]
    blocked = []

    def offline_guard(event, args):
        if event.startswith('socket.') or event in ('subprocess.Popen', 'os.system'):
            blocked.append(event)
            raise RuntimeError('Offline Python 3.8 gate blocked network/process operation')

    sys.addaudithook(offline_guard)
    sources = sorted(ADDON.rglob('*.py'))
    for path in sources:
        compile(path.read_bytes(), str(path.relative_to(ADDON)), 'exec', dont_inherit=True)
    import_runtime()
    print('Python {} compiled and imported {} runtime files.'.format(sys.version.split()[0], len(sources)),
          flush=True)
    suite = unittest.defaultTestLoader.loadTestsFromNames(TESTS)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if blocked:
        print('Blocked operations:', blocked, file=sys.stderr)
    return 0 if result.wasSuccessful() and not result.skipped and not blocked else 1


if __name__ == '__main__':
    raise SystemExit(main())
