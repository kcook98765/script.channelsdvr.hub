"""Run pure/fake-adapter tests with a process-local network/process tripwire.

This is defense in depth, not an OS sandbox. Never executes Kodi stubs.
"""

import io
import json
from pathlib import Path
import sys
import time
import unittest
import uuid  # Python 3.8 may probe uname during UUID import.

ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "test_cache_lifecycle",
    "test_guide_fill",
    "test_kodi_guide_fill_fixture",
    "test_guide_slot_fill",
    "test_native_guide_omissions",
    "test_native_grid",
    "test_guide_rechecks",
    "test_guide_sync_report",
    "test_guide_format_audit",
    "test_guide_scalability",
    "test_dedup",
    "test_coverage_status",
    "test_guide_channel_picker",
    "test_recording_coverage",
    "test_data", "test_guide", "test_guide_web", "test_guide_compact_archive", "test_guide_disk_cache", "test_display_text", "test_search", "test_recording_search_index", "test_library", "test_metrics",
    "test_ui_dispatch", "test_metadata_http", "test_metadata_models",
    "test_metadata_repository", "test_live_loader", "test_session",
    "test_package", "test_artwork_native", "test_native_playback", "test_recordings_setup",
    "test_series_manager", "test_bookmark_storage", "test_connection_config",
    "test_dashboard", "test_kodi_favourites", "test_navigation",
    "test_playback_adapter", "test_player_ownership", "test_time_display",
    "test_kodi_compat", "test_matrix_guide_recording", "test_stock_guide_recording",
    "test_guide_origin_labels", "test_guide_other_times", "test_guide_other_times_xmltv", "test_guide_local_facts", "test_guide_pass_review", "test_guide_xmltv_transport", "test_guide_xmltv_fallback", "test_guide_day_cache", "test_hub_header", "test_guide_programme", "test_guide_library_match", "test_guide_library_actions", "test_pass_editor_draft", "test_pass_studio", "test_recording_thumbnail", "test_manual_timer", "test_dvr_health",
)


def main() -> int:
    if any(argument != "--quiet" for argument in sys.argv[1:]):
        raise ValueError("only --quiet is supported")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "script.channelsdvr.hub" / "resources" / "lib"))
    sys.path.insert(0, str(ROOT / "tests"))
    blocked = []

    def offline_guard(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
            blocked.append(event)
            raise RuntimeError("Offline test guard blocked network/process operation")

    sys.addaudithook(offline_guard)
    suite = unittest.defaultTestLoader.loadTestsFromNames(MODULES)
    stream = io.StringIO()
    started = time.perf_counter()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    elapsed = time.perf_counter() - started
    text = stream.getvalue()
    evidence = ROOT / ".local" / "test-results"
    evidence.mkdir(parents=True, exist_ok=True)
    prefix = evidence / time.strftime("unit-%Y%m%dT%H%M%SZ", time.gmtime())
    prefix.with_suffix(".txt").write_text(text, encoding="utf-8")
    summary = {
        "tests": result.testsRun, "failures": len(result.failures),
        "errors": len(result.errors), "skipped": len(result.skipped),
        "blocked_operations": blocked,
        "passed": result.wasSuccessful() and not blocked,
        "scope": "Pure Python and explicit fake GUI; not Kodi runtime acceptance",
        "modules": list(MODULES),
        "seconds": round(elapsed, 3),
    }
    prefix.with_suffix(".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if "--quiet" in sys.argv[1:] and summary["passed"]:
        print(json.dumps({**summary, "full_output": str(prefix.with_suffix(".txt").relative_to(ROOT))}, indent=2))
    else:
        print(text, end="")
    return 0 if result.wasSuccessful() and not blocked else 1


if __name__ == "__main__":
    raise SystemExit(main())
