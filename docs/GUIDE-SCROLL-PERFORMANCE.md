# Guide scrolling: small redraw changes

The Guide previously created and removed its native pointer controls one at a time when a row or time scroll changed the viewport. It now batches those operations when the Kodi methods are available. Targets still use fresh control IDs and the same exact airing identity, scope, and activation fences. A partial failure withdraws the controls rather than accepting a stale target. Other screens keep the existing per-control behavior.

Unobstructed Guide cells keep stable pool positions when focus moves. Intersecting rectangles still paint the selected cell on top. No Guide layout, cache, prefetch, direction queue, or timing setting changed.

## Verification

- Disposable Linux Kodi 21.3, High Contrast at 1280×720 on MS-A2. Compare the current branch against its parent with a 14-channel synthetic DVR, using the same read-only fixture and scripted native directions. The Android Shield and production DVR were not used.
- Moving Down/Up across the visible row boundary (42 measured taps): the parent took roughly 0.5 seconds at p95 from an input request to observing changed Guide labels. The candidate took roughly 0.10–0.14 seconds across two runs. Add-on renderer/API update p95 fell from roughly 0.41 seconds to 0.03 seconds. Median input-to-label time stayed near 0.09 seconds; the gain is avoiding stalls, not speeding every tap.
- Stable cell positions reduced counted label/image writes by roughly two thirds when alternating focus within the same viewport. Without batching, this did not fix the row-boundary stall.
- Nine successive Right presses included time-axis movement: measured input-to-label p95 was 525 ms on the parent and 140 ms on the candidate. With only nine presses, p95 is the slowest observed sample. Back during a 35-direction burst landed on the Hub tabs; Left at Now caused no redraw. A physical mouse click after scrolling opened the targeted airing and Back restored it.
- All 896 offline tests passed, including the overlapping-cell, stale-target and partial-native-batch regression cases. No playback or DVR writes occurred in native qualification.
