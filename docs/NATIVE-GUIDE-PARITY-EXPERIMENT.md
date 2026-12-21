# Native Guide parity experiment

This local branch starts at released Hub 0.5.0, `21e48e514ac36dac6dca1d3c95558e0d0e13cf79`. It changes exact half-hour cache coverage, retry behavior and refresh scheduling. The default grid still uses the public lineup and needs a separate display change before it can match the native roster.

## How the released grid works

- The public channel response supplies the Guide catalog and source and collection choices. The default Guide groups eligible public rows by number. Schedules overlay those rows, so a public channel can occupy a row without a matching Guide listing. By Source, saved Source, local channel preferences and channel-order settings operate on the catalog. Live TV and its source choices have an independent inventory path.
- The foreground Guide loader joins listings to full `(namespace, source, channel)` identities and keeps delivery evidence for each requested interval. A normal live refresh may replace the installed index. Explicit Refresh submits the existing live request at the current horizon and preserves the intended focus. It has separate guards from the background writer. The cached Now-gap refresh remains on its existing cadence and criteria.
- The saved grid can read an older six-hour block, exact half-hour records, or a bounded read-only preview. On dense pages, saved rows are loaded for the current group of visible exact keys. A single airing can intersect multiple windows. The page deduplicates those same-identity observations into one schedule. The delivery ledger stores exact channel coverage independently of the deduplicated programmes.
- Focus follows the exact selected channel and airing when eligible. Grouped focus may fall back to an eligible member of the same number row. The same group membership also participates in ambiguity checks. A display roster cannot drop a duplicate and let the remaining member acquire recording or pass authority. Saved airings remain display-only, and the separate channel-only Watch path still uses the admitted public lineup and its existing source resolution.

## Exact half-hour cache policy

One bounded all-source read can produce a successful saved observation with omissions. The normalizer and existing preflight and post-read identity checks must pass. At least one visible full key must be matched, and a quarantined identity, unmatched or malformed row, suppressed or conflicting airing, or unknown duration cannot establish this outcome. A legitimate delivered row with an empty `Airings` list provides positive row evidence. An unseen key supplies no information about its programmes. A literal empty reply has no matched-key evidence. It cannot replace a prior positive observation, including a saved explicit empty row. A hidden-only reply cannot establish visible delivery.

The cache commits the returned rows, exact delivery ledger and outcome in the same transaction. A later clean subset replaces the prior exact slot, so omitted keys lose their old rows in that slot. Analysis and search coverage that require complete delivery keep their existing rules. Connection status counts successfully saved windows and separately identifies windows with native omissions. The sync report gives the measured number of matched and omitted visible full keys and records the save result separately.

A committed subset is eligible for the regular refresh interval, including an interval disabled by user settings and the existing age-based cache maintenance. Its omissions alone do not queue repair. True read and normalization failures keep their retry classifications. Preflight, cancellation and save errors retain the existing worker behavior. A failed replacement preserves the previous committed rows and can report retained coverage alongside a failed attempt. Over-budget delivery proof aborts a subset save. No database schema, cache version or settings migration is needed.

Older saved partial attempts keep their recorded outcome. They lack the evidence needed to decide retrospectively whether a response was clean. A subsequent admitted read can record a new outcome under the existing scheduling and retention rules.

## Rechecking sparse future programmes

With automatic refresh enabled, the current UTC half-hour and its next three slots are eligible for an early recheck. At least one hour must have elapsed since the last successful attempt on that slot. Eligibility covers an empty reply, a clean window with omissions, an explicit empty programme row, or a gap in the remaining portion of a saved full-lineup window. The full-lineup gap check uses actual airing intervals, so programmes that touch at a boundary count as continuous coverage. A persistent gap can qualify for at most two early checks while its slot is in the four-slot lookahead. Farther ahead, the existing 6-, 12- or 24-hour setting determines when a saved window becomes due. Off disables early and ordinary refresh while preserving first fill, age-based cache maintenance and genuine-failure repair.

Unchecked near slots go first. An eligible early check can run before farther first-fill work. The other worker ticks remain available for first fill. Once first fill and due repairs have been handled, ordinary refresh rotates through the oldest eligible receipts. Scheduled checks share a persisted minimum 60-second spacing per cache scope. First-fill claims and permitted repairs keep their existing minimum 10-second spacing. With continuous eligible idle time, the scheduled lane can issue at most 60 half-hour Guide reads per hour per scope, plus the existing status and lineup checks for each read. This is a cap. The worker can wait up to five minutes when it finds no work, and normal UI and storage guards can defer it further.

The scheduler reads the existing horizon-limited receipt list and an indexed pace row. It does not scan programme tables while choosing work. The pace row is committed at claim time, so reopening or interrupting the worker cannot reset the cooldown or invalidate the saved observations. No schema or settings migration is involved. A clean literal empty recheck advances the attempt timestamp while preserving the previous positive delivery and its original observation time. It queues no repair. A malformed reply or timeout retains the earlier data under the existing fault policy. A clean reply containing explicit empty rows can replace listings when it still provides the relevant exact channel identities.

All rechecks use the existing all-source acquisition path. The latest positive response supplies its own exact delivered keys. The new timing policy grants no display or action authority and does not trigger a redraw of an already installed page. Existing page adoption and explicit Refresh still apply. The separate display phase described below is still needed to keep the default grid roster and cross-window programme rendering aligned with those delivered keys.

## Synthetic evidence

The fixture has 549 public visible full keys and 500 Guide JSON rows, including two provider-hidden rows. It returns 498 visible full keys and omits 51. Grouping by number for comparison gives 471 represented numbers out of 495 public numbers, with 24 numbers absent. Returned alternates retain both full identities. The count of 500 is fixture data. A later normal refresh exercises 499 matched keys, and an explicit-empty fixture exercises a one-key subset.

Offline checks cover adjacent UTC half-hours, exact programme boundaries, explicit empty rows, omissions returning on normal refresh and disappearing again, cancelled or failed publication, restart and reset, storage bounds, and maintained action eligibility. The synthetic foreground path retains the public inventory and updates its response delivery. Existing suites cover the GUI refresh route, grouped Watch checks, schedule and pass confirmations, and search and read behavior.

| Offline runner | Result |
| --- | --- |
| Python 3.12.3, `tools/test_offline.py --quiet` | 1,288 passed, including eight new cases. The pinned baseline passed 1,280. |
| Python 3.8.20, `tools/test_python38.py` | 244 passed. All 183 packaged Python runtime files compiled and imported. |

Neither final run recorded a blocked network or process operation. Two earlier Python 3.12 runs hit a temporary-directory cleanup error in the existing recent-search test. That test passed in both final runs of the Python 3.12 suite.

The recheck follow-up adds eight fake-clock cases for near and far eligibility, retained empty replies, programmes arriving late, contiguous airing boundaries, true failure repair, restart cooldown, clock rollback, large-lineup first-fill fairness, and the storage and receipt-query bounds. The final guarded runs passed 1,296 tests on Python 3.12.3 and 252 on Python 3.8.20, with no blocked operations.

## Remaining display and device verification

The default roster still includes inventory placeholders. Its cached channel-only Watch path and cached Now-gap refresh are still governed by the released rules. Replacing an exact slot removes old rows from that slot on disk. The grid can still display an overlapping observation from an adjacent slot or a preferred legacy block. Full native display parity requires a time-aware view over verified response windows.

The display phase should derive the default rows from delivered full keys for the visible interval before grouping by number. At a window boundary, a continuing programme should draw only where that response supports it. An omitted interval should have no cell hit, action offer or omission-driven request. Keep the exact airing times and full source identities for selection, details, confirmations and Watch resolution. An omitted focus target should move predictably to a still-eligible row at the same time, or to the existing empty-grid controls when none remains. Preserve the explicit Source view and independent inventory paths. Test saved viewport keys and scroll prefetch with the new roster before relying on that view.

Fresh stock Kodi 19, 20, 21 and 22 testing still needs to exercise cold and saved entry, normal and explicit Refresh, reload and reset, remote and pointer focus, source selection, duplicate numbers, boundary airings, and the existing Watch and DVR confirmation paths. Physical verification still needs representative endpoint and device behavior, including the Shield performance case. This local experiment has no device, Lab or deployment run.
