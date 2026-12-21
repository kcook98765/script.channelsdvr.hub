# Changelog

## 0.5.1 Alpha (private candidate)

- Build the default Guide from exact channel and source rows delivered for the visible time window. Group by number for display and keep programme details and actions tied to the original airing.
- Save verified native subsets and recheck sparse upcoming half-hours on a bounded schedule. Keep earlier saved listings through refresh failures.
- Keep explicit Source views and independent channel inventory available under the existing verification rules.

## 0.5.0 Alpha (private candidate)

- Browse large saved Guides in a bounded channel window. Saved Guide search also finds offscreen listings.
- Reuse programme metadata across saved half-hours and preserve completed listings when a later refresh fails. A storage-constrained background fill waits for writable capacity before fetching again.
- Show verified saved half-hours and an estimated capacity based on recent writes. A listing can remain browseable when its delivery proof exceeds the cache limit.
- Saved Guide entries are browse-only. Watch verifies the selected channel and source, and recording requires fresh provider verification.
- Add confirmed **Clear Guide Cache** and **Clear All Hub Caches** actions. Upgrades rebuild incompatible caches and keep Hub settings and favourites.

## 0.4.11 Alpha

- Show validated listings when Guide sync reaches its time budget. The Guide marks these listings as an incomplete preview. Watch remains available when Hub can verify the exact channel and source. Recording actions require a fresh, verified Guide and jobs read.
- Add **Guide sync report** under **Settings → Connection**, with a redacted export of listing timings, retry outcomes, and skipped requests.

## 0.4.10 Alpha

- Fill the saved Guide in half-hour slots while Hub is open. Keep completed slots across restarts and retry eligible gaps on a paced schedule. Guide progress can be hidden while coverage warnings remain visible.
- Keep **Watch** available on saved or incomplete Guide pages when the exact channel and source can be checked. Choose a source when several carry the channel. Use **Refresh listings** to restore recording actions once current listings and jobs are verified.
- Set a per-profile saved Guide storage target. Hub keeps usable saved listings when the target is reduced.
- Open Kodi’s native Player settings from the Guide programme menu. **Watch** starts the normal live playback flow, with a separate No-first review when Developer Tools is enabled.

## 0.4.9 Alpha

- Refresh an empty cached Now slot from the DVR and distinguish pending, missing, and empty Guide listings.
- Allow Watch on an explicitly selected source even when no programme is listed. Unrelated malformed channel entries no longer block checks for the intended channel.
- Improve large-lineup tuner inventory handling and report redacted diagnostics for Guide coverage, tuner inventory, and each stage of starting playback.
- Keep Original (MPEG-TS) with Kodi's standard player as the default. HLS can use InputStream Adaptive (when available) or Kodi's standard player. Optional local MPEG-TS timeshift uses FFmpeg Direct. Buffer and seek behavior vary by stream and device.

## 0.4.8 Alpha

- In the Guide, **Guide source → All sources** and **Collection → All channels** group listings by exact channel number and keep each airing tied to its source. Choose **By source** or a specific Guide source for source-specific actions.
- Improve **Watch** checks for large lineups and distinguish missing or partial Guide coverage. Display usable stationless listings for browsing.
- Add **Set up recordings folder…** under **Playback** to select and check a mounted folder or a compatible Kodi Videos source. **Direct file** remains opt-in.

## 0.4.7 Alpha

- Guide listings use a 12 MiB response limit by default. Choose Low memory (4 MiB) or Large lineup (16 MiB) under **Settings → Add-on preferences → Guide**.
- Guide reports oversized responses and keeps previous verified listings available for browsing. Connection status and diagnostics show the selected preset and size evidence from the rejected read.

## 0.4.6 Alpha

- Keep the Guide usable when the DVR sends conflicting entries. The Hub leaves out only the affected channel identities and reports the conflicts in Connection diagnostics.
- Show verified recordings from partial reads, browse larger libraries in pages, and offer a separate whole-library title search that builds a local metadata index on demand.
- Show listing sync progress by default, with an option to hide it in Add-on preferences. Incomplete and stale-data notices still appear.
- Reduce work when scrolling dense Guides by reusing verified overlapping half-hour listings. Cached previews are for browsing; tuning and scheduling still require fresh verification.

## 0.4.5 Alpha

- Keep a verified first Recordings scan if Guide is incomplete. Show separate redacted read outcomes in Connection diagnostics. The exact cause of the forum reporter's Guide failure is unknown.
- Add opt-in Direct file playback for eligible finished recordings on a Linux POSIX mount. Streaming remains the default, and Kodi handles any adjacent `.edl` file.
- Explain unavailable Pass Studio review, reject duplicate conditions, and restore the originating Passes control after a verified result when it still applies. Matrix Passes remains read-only.
- Restore the matching Play or Watch action on return from fullscreen playback.

## 0.4.4 Alpha

- Keep verified Continue Watching entries when unrelated metadata is malformed, show saved time in poster layouts, and withdraw expired entries. Resume verifies that the selected recording and programme still match.
- Stop attributing live playback to Hub when another item replaces it, including a replacement at the same URL where Kodi can distinguish it. No new shared-player controls.
- Distinguish explicit failed recordings from unknown status, without guessing tuner conflicts.
- Refresh Pass Studio previews after draft edits, reject stale clicks, and make Back and discard behavior more predictable.
- Restore the nearest surviving Library view when returning from Search after the previous selection disappears.

## 0.4.3 Alpha

- Add **Library → Continue Watching** for finished DVR recordings with a verified Channels saved position. Choose Resume or From start; opening the tab never starts playback.
- Refreshing listings updates the saved time, without losing focus on the same recording.
- Increase the complete recording scan limit from 400 to 1,000 without replacing verified results with an incomplete scan.

## 0.4.2 Alpha

- Dashboard shows storage usage when the DVR reports valid counters with reserved space. Missing or invalid counters display Unknown.
- Scheduled labels a recording Failed only if Channels DVR explicitly reports failure. It does not infer the cause or a tuner conflict.
- Pass Studio and Advanced Pass Workspace honor the Hub's High Contrast theme.
- The user guide now explains Kodi shortcuts for Guide and Recordings and resuming recordings from the Channels position.

## 0.4.1 Alpha

- Step through short Guide listings that share a half-hour column or would be skipped by a 30-minute move. The timeline stays still for these focus moves and continues in 30-minute steps otherwise.

## 0.4.0 Alpha

- Each Left or Right press in the live Guide advances the timeline by one 30-minute slot, stopping at Now or the configured end. The timeline moves without waiting for uncached listings, which are filled in the background without replaying input.
- Start nearby cache work before the edge and keep the existing preview while the same airing remains focused.

## 0.3.26 Alpha

- Keep recording and Scheduled artwork with their own accepted DVR listings, so a failed unrelated feed no longer strips their artwork.
- Show available unsigned poster references for the focused saved Guide listing. Older cached listings keep working and gain references as they refresh. No bulk image downloads.

## 0.3.25 Alpha (private candidate)

- Remove the connection banner from Library recordings and give the selected recording more space for details. Connection status remains available in Settings.

## 0.3.24 Alpha (private candidate)

- Move Add-on preferences to the main Settings grid and restore focus to that tile when closing Kodi’s native settings.

## 0.3.23 Alpha (private candidate)

- Remove the DVR-wide busy veto from Watch. Channels DVR decides whether to start the requested live stream, after explicit confirmation and channel revalidation. Hub does not evict other activity or automatically retry.

## 0.3.22 Alpha (private candidate)

- Use the persistent cache for normal Guide browsing. Days ahead defaults to 3 and can be set from 2 through 14.
- Open on a small live window. Browsing beyond it uses saved listings or fetches missing cache blocks; it does not fall back to the previous large live Guide load.
- Date & time can jump within the configured range. Pressing OK on a cached listing still deliberately refreshes live metadata before any DVR actions.

## 0.3.21 Alpha (private candidate)

- Add opt-in persistent Guide caching: the initial live listings load first, and Hub fills up to two weeks while open and idle.
- Browse cached future listings without Guide requests. OK refreshes live metadata; cached rows cannot tune or schedule.
- Preserve saved listings across Hub restarts, prune expired data and refresh schedules daily by default.
- Search the saved Guide and find other times for the same programme ID and title. These results are browse-only and report cache coverage.

## 0.3.20 Alpha

- Add the numeric Guide channel shortlist and preserve the time window without tuning.
- Make Guide rows taller without losing a visible row.
- Match common title spelling and punctuation variants conservatively.
- Show stored Rotten Tomatoes critics scores for confirmed Kodi movie matches.

## 0.3.19 Alpha

- Exact-build compatibility for manual timers and existing scoped pass operations on Channels DVR 2026.12.10.1340. The October build stays supported and unlisted builds remain blocked for these operations.

## 0.3.18 Alpha

- Run one package on Kodi 19.5 Matrix, 20.5 Nexus, 21.3 Omega and 22.0 Piers RC2, preserving modern Kodi metadata support and using the compatible setter on Matrix.
- Revalidate the exact airing and channel after confirming a Guide recording. Refuse stale selections or failed reads before requesting a recording.
- Add No-first confirmation on Matrix 19.5 Estuary for supported Watch, timed recording and exact Guide actions. Matrix cancellation is scoped to eligible jobs verified for the exact Guide airing.

## 0.3.14 ALPHA for Kodi 21 Omega

- Advanced Pass Preview now uses loaded Guide data only and sends no draft criteria to the DVR. Clear old results on connection change and keep the draft open if Apply exceeds its limits.

## 0.3.13 ALPHA for Kodi 21 Omega

- Simpler Dashboard and grouped Settings, one shared Search that starts in the appropriate category, and Back that restores the previous airing, row or tile.
- Fewer pauses when Guide scrolling crosses the visible rows or time window. Compact airtimes, a larger station logo, and matched Kodi info opens in front of the Guide.
- All seven themes show bundled Kodi Guide screenshots with sample listings. Stronger focus outlines, subtle backdrops and lightly rounded detail panels improve readability.
- Library poster rows show available artwork and series names. Eligible passes open into a single editor with rules, options and an upcoming-match preview. Advanced matching is preview-only where saving is not qualified.

## 0.3.12 ALPHA for Kodi 21 Omega

- The Guide opens at Now on the last played channel, or the first visible channel. Warmed listings and ahead-of-view loading reduce pauses when navigating right. The Guide advances at half-hour boundaries when you are following Now, without interrupting browsing ahead.
- An unfinished Guide preload no longer jumps ahead if you reverse course. Oversized day loads fall back to short requests. The Library keeps the warning when some results are missing.
- Small icons show scheduled recordings (red dot) and explicitly skipped airings (amber slashed circle) when the DVR confirms the exact airing. Yellow indicates a possible Kodi series match, not a verified local episode.
- Other Times can recover results from large DVR guide exports through bounded, read-only fallback requests. Custom lineups can show original source names when a unique channel match is available; those names never change tuning or scheduling.
- Library, Scheduled and Passes now use Kodi-native lists with fewer steps. Library offers an optional poster row; Scheduled and Passes offer a compact layout. Settings uses a labeled tile grid, and Hub headers can show the time and Kodi temperature.
- Adds a fixture-tested custom-channel playback preflight. Shield playback, including channel 716, remains unverified. The experimental two-week Guide cache is not included.

## 0.3.11 ALPHA for Kodi 21 Omega

- Added compact Kodi-library status, a verified Library shortcut, and optional display-only original source labels. Separated series-pass checks from single-recording cancellation.

## 0.3.7 ALPHA for Kodi 21 Omega

- Keep Guide Info, focused metadata and local playback scoped to the correct media type. A TV entry cannot link to an unrelated same-title movie.

## 0.3.6 private qualification build

- Other Times can widen its search through the Channels DVR XMLTV guide export, with explicit time, byte, and result limits. Export rows are read-only.

## 0.3.4 private design candidate for Kodi 21 Omega

- Open Guide directly in the listings with a taller programme pane. Back reveals
  the Hub tabs, and selecting Guide resumes the same channel, airing and scroll.
- Expand the pane over the last grid row on OK or click. Use the full-width
  action strip, including Kodi copy when a single local match has been verified.
- Show numeric time zone offsets when local clock times repeat by default.

## 0.3.2 local alpha candidate for Kodi 21 Omega

- Batch rapid Guide grid moves into one redraw per burst segment and discard stale directions. Back can interrupt a queued run.
- Update the focused listing text on each redraw. Show its poster, ratings, synopsis and optional Kodi library match after about 200 ms of quiet. Channel logos remain visible while scrolling.

## 0.3.1 ALPHA for Kodi 21 Omega

- Redesigned the full-screen Guide with a compact timeline and a larger programme pane.
- OK or a mouse click focuses Details without opening playback or a menu.
  Left/Right moves across pane buttons; Up/Down/Back returns to the exact listing.
- Added a saved per-DVR Guide source filter that combines with Channel collection.
- Existing DVR permissions and defaults are unchanged. Qualification remains partial.

## 0.3.0 ALPHA for Kodi 21 Omega

- Improved Guide actions, remote focus and Back behaviour. Programme details
  can open one exact local Kodi movie or episode match.
- Added a focus-following theme picker with seven previews, Purple default,
  and a selectable clock format for DVR times.
- Added programme genres and credits, optional recording thumbnails, and
  sequential read-only DVR health checks.
- Split DVR writes into independently disabled-by-default permissions. On DVR
  build `2026.10.24.0621`, added timed recordings, signed Series padding,
  episode and channel filters, scoped Team and exact-title Advanced Pass creation
  and editing, and guide-backed team lookup.
- Pass previews show upcoming matches and default to No. None of these new
  workflows changes retention or deletes completed recordings.

Qualification is partial. See [Known limitations](docs/LIMITATIONS.md).

## 0.2.1 ALPHA for Kodi 21 Omega

- Reshaped dashboard cards so long statistics and Guide timestamps fit at 720p.
- Added active-screen indicators separate from the remote focus highlight.
- Kept directional focus at the correct edges and restored the originating
  Dashboard shortcut when backing out of a main screen.
- Shortened the Recordings **Source** button label.

The navigation candidate was tested on native Kodi 21.3. Synthetic recording
playback, seek and Stop passed. Live tuning, real DVR playback and populated
scheduling remain outside this release’s new qualification.

## 0.2.0 ALPHA for Kodi 21 Omega

- Shared Dashboard, Guide, Recordings, DVR, Search and Settings navigation with
  contextual actions, logical Back and focus restoration.
- Recordings adds Recent, TV Shows, Movies, All and Search categories, with
  source filters, sorting and show → season → episode browsing.
- DVR brings Scheduled and Passes together with supported confirmation,
  ownership and readback safeguards.
- The full-screen Guide adds proportional programme cells, channel logos,
  time and group controls, artwork and programme details.
- Unified Search groups results across loaded guide, recordings, scheduled
  recordings and passes and shows where listing coverage is incomplete.
- Settings brings connection and diagnostic tools together with native Kodi
  preferences. Startup and browsing memory are configurable per DVR.
- Kodi playback defaults to full screen. Background browsing is optional.
  Programme selection opens details by default and optional live selection
  still requires explicit confirmation.

Managed Omega testing covered installation, upgrade, and representative
navigation, DVR and retained-recording workflows. Qualification remains partial.
See the [known limitations](docs/LIMITATIONS.md) before testing.

## 0.1.4 ALPHA for Kodi 21 Omega

The Dashboard uses one absolute Last updated timestamp and a single warning when
statistics are stale, partial or unavailable. Manual refresh and configurable
automatic refresh were retained.

[0.1.4 distribution release](https://github.com/kcook98765/kcook-lab-repo/releases/tag/channelsdvr-hub-0.1.4-alpha)
