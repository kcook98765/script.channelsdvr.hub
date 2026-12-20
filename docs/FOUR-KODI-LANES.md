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

## Live playback candidate

Standard Kodi playback with Original (MPEG-TS) is the alpha default. The
`e02a73b` checkpoint passed all eight standard-playback decode cases across
Kodi 19–22. Those runs used Kodi’s standard player for both formats.

### Live HLS players

For either HLS player, Hub reads the selected source’s official M3U export
with `format=hls&codec=copy` and qualifies the advertised HLS master for that
source. Watch rechecks the export and provider scope before tuning. Enabling
Developer Tools adds a review with the source scope and selected player and
defaults to No. Kodi gets a single
handoff with MIME `application/vnd.apple.mpegurl` and `setContentLookup(False)`.
[Channels export documentation](https://getchannels.com/docs/channels-dvr-server/how-to/export-channels/)

**Playback → HLS player** defaults to **InputStream Adaptive**. Watch shows
the setup and explicit playback choices when Adaptive is unavailable.
**Kodi standard player** is the compatibility choice for the same HLS
export and needs no inputstream add-on. Pause and seek on standard HLS depend
on Kodi and the export. [Playback choices and add-on setup](USERGUIDE.md#choose-a-live-tv-playback-mode)

In Adaptive mode, Hub sets `inputstream=inputstream.adaptive`. It reads the
Kodi application major with `Application.GetProperties` and sets
`inputstream.adaptive.manifest_type=hls` on Kodi 19 and 20. Adaptive deprecated
the property on Kodi 21 and removed it on 22. The standard player path sets
no inputstream properties and makes no add-on or Kodi version query during
Watch. [Adaptive integration guide](https://github.com/xbmc/inputstream.adaptive/wiki/Integration)

Channels documents a server-side live buffer for Stream mode in its own
apps. The documented third-party export does not specify a rewind window.
Adaptive can use history the export exposes. Hub uses Adaptive’s default
near-live start unless **Playback → Start at oldest available HLS segment**
is enabled. This opt-in sets `inputstream.adaptive.play_timeshift_buffer=true`
on live HLS items and asks Adaptive to start at the oldest available segment.
The server playlist determines the available window. [Channels streaming documentation](https://getchannels.com/docs/apps/usage/streaming/) · [Adaptive start position](https://github.com/xbmc/inputstream.adaptive/wiki/Integration#inputstreamadaptiveplay_timeshift_buffer)

### Local live timeshift

The optional local buffer uses FFmpeg Direct for MPEG-TS. With FFmpeg Direct
enabled, Hub sets `inputstream=inputstream.ffmpegdirect`,
`inputstream.ffmpegdirect.is_realtime_stream=true` and
`inputstream.ffmpegdirect.stream_mode=timeshift`. If FFmpeg Direct
is unavailable for MPEG-TS, a separate confirmation offers standard Kodi
playback for that Watch. Any failed or ambiguous send ends the attempt.

From **Hub Settings → Maintenance → Set up FFmpeg Direct…**, open its own
**Timeshift** settings to choose the buffer directory and a duration such as
15, 30 or 60 minutes. Omega uses 15-minute increments and defaults to 60
minutes. Use a dedicated writable directory. FFmpeg Direct clears nonhidden
`.idx` and `.seg` files there, including cleanup on Kodi startup. Omega’s
old-segment removal is gated on playback being unpaused and having moved
past the oldest segment. Pausing can retain older files while new data
arrives, so the duration setting provides no hard storage or pause limit.
[Omega settings](https://github.com/xbmc/inputstream.ffmpegdirect/blob/Omega/inputstream.ffmpegdirect/resources/settings.xml) · [Omega README](https://github.com/xbmc/inputstream.ffmpegdirect/blob/Omega/README.md#timeshift) · [Omega segment removal](https://github.com/xbmc/inputstream.ffmpegdirect/blob/Omega/src/stream/TimeshiftBuffer.cpp)

Estimate payload storage as average total bitrate × elapsed seconds ÷ 8.
These figures are decimal GB. Allow extra space for bitrate variation,
buffer overhead and additional time spent paused.

| Average total bitrate | 15 minutes | 30 minutes | 60 minutes |
| ---: | ---: | ---: | ---: |
| 5 Mb/s | 0.56 GB | 1.13 GB | 2.25 GB |
| 10 Mb/s | 1.13 GB | 2.25 GB | 4.50 GB |
| 20 Mb/s | 2.25 GB | 4.50 GB | 9.00 GB |
| 40 Mb/s | 4.50 GB | 9.00 GB | 18.00 GB |

### Native evidence and remaining checks

| Environment | Observed |
| --- | --- |
| Exact review candidate, isolated Linux Kodi 19.5, 20.5, 21.3 and 22 RC2 | Explicit standard HLS passed all four; separate Kodi 21.3 sliding HLS, defaults, missing Adaptive, recording and oldest-position checks also passed. Exact live Adaptive default/oldest passed on Kodi 20.5 and 21.3. The fixture exposed 2-second sequences 3–14; Adaptive default started with sequence 7 and oldest with sequence 3. No production DVR or physical device was tuned. |
| Hub `e02a73b`, Kodi 19–22 | 8/8 standard-playback decode cases passed across MPEG-TS and HLS. |
| Prior exact Hub inputstreams candidate, stock Kodi 21.3 Omega on Linux with official Adaptive 21.5.16 | 4/4 fixture checks passed. Adaptive HLS qualified the exact source, default native MPEG-TS played and stopped, absent Adaptive blocked HLS, and Recordings played through its existing path. |
| Standalone official Ubuntu Kodi 21.3 Omega, FFmpeg Direct 21.3.8 | HLS with FFmpeg Direct timeshift crashed on Stop in three runs, with and without seek. Standard HLS opened and stopped on the same fixture. MPEG-TS with FFmpeg Direct passed pause, resume, seek and Stop. |
| Standalone Kodi 21.3 Omega, officially signed InputStream Adaptive 21.5.16 | Synthetic sliding HLS opened and stopped cleanly. A seek fetched older segments exposed by the playlist. |

Offline tests exercise Guide Watch with a fake native player, including the
HLS player choice, Kodi 19/20 and 21/22 Adaptive property sets, fresh exact-source
checks after No-first consent, explicit setup, and refusal on changes to the
selected player, applicable settings, add-on state or version. The native
results above apply to the named earlier candidates or standalone fixtures.

Most physical targets and real Channels export retention remain unqualified.
Candidate runtime checks should cover the settings controls, exact-source
Watch with each HLS player, initial HLS position with an advancing playlist,
and pause, seek and Stop on an actual Channels export. Local MPEG-TS checks
still include disk growth and retention across configured duration, a long
pause, low-disk behavior, and cleanup after Stop and restart.
