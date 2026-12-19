# Kodi compatibility and test scope

The 0.3.18 Alpha package was tested with disposable Linux Kodi profiles and a
synthetic DVR on Kodi 19.5 Matrix (Estuary), 20.5 Nexus, 21.3 Omega and 22.0
Piers RC2. The controlled runs covered clean install, Guide navigation and Back,
Library and DVR rows, Settings and loaded Guide preview. Each lane completed one
test schedule and cancellation with readback. A changed airing blocked scheduling
and a job that gained a pass association blocked cancellation. The provider does
not expose an atomic compare-and-schedule API.

Matrix uses its legacy metadata interface and a No-first prompt for supported
actions. Matrix Guide cancellation is limited to an eligible job verified by the
current worker for the selected airing, not active, ambiguous or pass-owned jobs,
or jobs with unverified origin. The Scheduled list is outside this grant.

These are exact-version tests, not a guarantee for every skin or platform. Real
DVR recording, pass changes, tuner/live playback, audible playback and seek,
interruption recovery and Shield were not qualified by these runs. See the
kCook Lab repository for current catalog availability.

## Repeat the standalone checks

From the repository root on Python 3.12:

    python3 -B tools/test_offline.py --quiet
    PYTHONPATH=tests python3 -B -m unittest test_packager_provenance -v
    python3 -B tools/package.py

From a Python 3.8 environment, run:

    python3.8 -B tools/test_python38.py

The packager checks tracked runtime files against the commit and emits the
archive, checksum and provenance locally. Unit checks do not launch Kodi or
qualify the real DVR. Use separately isolated Kodi profiles and a fake backend
to reproduce runtime tests; do not reuse a household profile or DVR.

## Local live timeshift

Hub passes the selected live URL and its existing MIME to Kodi. With local
timeshift enabled and FFmpeg Direct available, Hub also sets `inputstream` to
`inputstream.ffmpegdirect`, `inputstream.ffmpegdirect.is_realtime_stream` to
`true`, and `inputstream.ffmpegdirect.stream_mode` to `timeshift`. The Watch
confirmation binds the format, source scope and playback mode. If FFmpeg Direct
is unavailable, the separate standard-playback choice applies to that Watch
only. A failed or ambiguous player send ends the attempt. [Omega FFmpeg Direct
README](https://github.com/xbmc/inputstream.ffmpegdirect/blob/Omega/README.md)

FFmpeg Direct owns the buffer. Omega enables a one-hour limit by default,
with a range of 0.25 to 24 hours in 0.25-hour steps. The default directory
is `addon_data/inputstream.ffmpegdirect/timeshift` under Kodi userdata. Use a
dedicated writable local directory with enough free space. The duration limit
ages out old data as the live edge moves and requires enough space to reach the
configured length. FFmpeg Direct documents clearing timeshift files on Kodi
startup. Hub leaves the path, duration, free-space handling and cleanup to
FFmpeg Direct. [Omega settings.xml](https://github.com/xbmc/inputstream.ffmpegdirect/blob/Omega/inputstream.ffmpegdirect/resources/settings.xml)

Estimate payload storage as average stream bitrate × elapsed seconds ÷ 8.
These examples use decimal GB. Allow extra space for bitrate variation, buffer
overhead and the filesystem.

| Average total bitrate | 15 minutes | 60 minutes |
| ---: | ---: | ---: |
| 5 Mb/s | 0.56 GB | 2.25 GB |
| 10 Mb/s | 1.13 GB | 4.50 GB |
| 20 Mb/s | 2.25 GB | 9.00 GB |
| 40 Mb/s | 4.50 GB | 18.00 GB |

The Phase 1 comparison at `e02a73b` passed eight native decode cases across
Kodi 19–22. For this candidate, offline checks exercised the Guide Watch
action through the fake native player and checked the exact source URL, MIME,
ListItem properties, single send, consent changes and user-only setup actions.
The Omega Phase 1 harness staged both formats into fresh profiles with generated
46-second and 9-second assets. These were dry runs. The worker had no Kodi or
packaged FFmpeg Direct on its host, Docker access was denied, and the escalation
request for the local image inspection failed. No FFmpeg Direct native playback,
buffer behavior or real device is qualified by this candidate’s tests.

Run the following on a disposable Omega 21.3 profile first, then on each real
device and Kodi version under review. Record the Kodi build, actual FFmpeg Direct
package version, platform and architecture, buffer filesystem and start time.
Use the existing native harness’s isolated profile, source-selection checks
and player readbacks with a matching FFmpeg Direct package. Keep the synthetic
origin on loopback and retain only redacted diagnostics and timing evidence.

| Check | What to observe |
| --- | --- |
| Setup and control | With FFmpeg Direct absent and then disabled, cancel setup and confirm there is no install or enable. Exercise the explicit standard-playback choice, then the ordinary Watch confirmation. With the add-on enabled, open its native Timeshift settings from Hub Maintenance and verify the saved Hub preference is unchanged. Confirm the default-off path and direct-file recording/EDL playback each use their ordinary player path. |
| MPEG-TS buffering | Feed a paced MPEG-TS stream with a visible or audible time marker and no source range/history. Verify FFmpeg Direct loads and its private buffer grows. After about a minute, pause for 10 seconds, verify the player clock is stationary while the buffer advances, and resume at the paused marker. Seek to a known marker about 25 seconds behind live and then back toward the live edge. Record actual positions and seek tolerance. |
| HLS buffering | Use a rolling live media playlist with no ENDLIST and a source window shorter than the tested rewind. Repeat pause, resume and the same seek checkpoints. Confirm rewind to a marker that expired from the source playlist and observe growth in the FFmpeg Direct directory. |
| Buffer exhaustion | For each format, set 0.25 hours in the isolated FFmpeg Direct profile. Run beyond 15 elapsed minutes plus segment turnover. Compare the oldest available marker, disk growth and seek behavior before and after turnover. Try seeking before the oldest retained marker and record whether Kodi clamps or refuses the request. Test the default one-hour rotation only in a separate disposable run with sufficient disk space. |
| Low disk and recovery | Use a small dedicated filesystem or quota for the buffer alone. Capture how Kodi behaves when the path is unwritable and when space is exhausted during playback. Verify the rest of the fixture remains writable, Kodi can stop, and Hub never starts a second stream automatically. Restore the writable path or space and explicitly Watch again. Repeat with a forced synthetic source interruption. |
| Cleanup | Compare the dedicated directory before Watch, after Stop, after a channel change, and after Kodi restarts following an interrupted session. Confirm a new Watch starts a fresh buffer. Verify that stop and cleanup release fixture disk space and leave files elsewhere untouched. |

The setup and short control checks take seconds to a few minutes. A 15-minute
cap needs actual elapsed playback beyond 15 minutes, and a one-hour cap needs
actual elapsed playback beyond 60 minutes. Generating media faster or pointing
the player at a finite Phase 1 asset cannot establish rolling buffer behavior.
