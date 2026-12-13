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
