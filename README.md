# Channels DVR Hub for Kodi

**0.5.1 Alpha · Unofficial Kodi Program add-on**

Channels DVR Hub connects Kodi to your existing Channels DVR. It provides a
Dashboard, a full-screen Guide, recordings, scheduling and passes, Search,
and Settings. The supported test lanes are Kodi 19.5 Matrix, 20.5 Nexus,
21.3 Omega, and 22.0 Piers RC2. See below for the latest changes. Use a
secondary DVR where practical.

[Changelog](CHANGELOG.md) · [Known limitations](docs/LIMITATIONS.md) ·
[User guide](docs/USERGUIDE.md) · [Report a reproducible issue](https://github.com/kcook98765/script.channelsdvr.hub/issues)

**Kodi Forum:** [Project discussion](https://forum.kodi.tv/showthread.php?tid=389839) for community questions and feedback.

## Install Channels DVR Hub

[0.5.1 Alpha](https://github.com/kcook98765/script.channelsdvr.hub/releases/tag/v0.5.1-alpha)
is available in all four [kcook-lab-repo catalogs](https://kcook98765.github.io/kcook-lab-repo/)
and as a GitHub prerelease ZIP.

| Kodi release lane | In kcook-lab-repo | Manual ZIP |
| --- | --- | --- |
| 19.5 Matrix | 0.5.1 Alpha | 0.5.1 Alpha |
| 20.5 Nexus | 0.5.1 Alpha | 0.5.1 Alpha |
| 21.3 Omega | 0.5.1 Alpha | 0.5.1 Alpha |
| 22.0 Piers RC2 | 0.5.1 Alpha | 0.5.1 Alpha |

### Recommended: install from kcook-lab-repo

If the repository is not already installed, follow the
[kcook-lab-repo installer instructions](https://github.com/kcook98765/kcook-lab-repo).
In Kodi, open **Settings → Add-ons → Install from repository → kcook-lab-repo →
Program add-ons → Channels DVR Hub**. Install or update from that entry. If an
expected update does not appear, choose **Check for updates** on the
repository's information screen. The Kodi repository supplies future updates
once your Kodi version is listed.

### Alternative: install the 0.5.1 Alpha ZIP from GitHub

Download [script.channelsdvr.hub-0.5.1.zip](https://github.com/kcook98765/script.channelsdvr.hub/releases/download/v0.5.1-alpha/script.channelsdvr.hub-0.5.1.zip)
and leave it zipped. Do not use GitHub's automatic
**Source code** archive. In Kodi, choose **Settings → Add-ons → Install from
zip file**, then select the downloaded ZIP. Kodi may ask you to enable
**Unknown sources**. Open Channels DVR Hub from **Add-ons → Program add-ons**.
For another manual update, repeat with the newer add-on ZIP.

## What's new in 0.5.1 Alpha

- The default **All sources / All channels** Guide shows channels the DVR returned for the selected time window, closer to the Channels web Guide. An omitted channel may appear in another time window. Use **By source** or select an individual source to browse source-specific lineups.
- When a valid Guide response omits channels, Hub saves the listings it received without marking the whole time window for retry. Failed requests still retry and keep previously saved listings where possible.
- When automatic **Guide refresh** is enabled, Hub revisits sparse near-term windows as airtime approaches. This helps sources that publish their schedules only a short time in advance.
- **Watch** still checks the exact channel and source. Cached or ambiguous listings do not enable recording or pass actions without fresh verification.

The exact release ZIP passed fresh-profile and saved-cache Guide checks on
Kodi 19.5 Matrix, 20.5 Nexus, 21.3 Omega, and 22 Piers RC2 with replayed DVR
responses. The 0.5.0 cache-upgrade check also passed. This build was not
tested on physical devices or on the originally reported DVR setup.

## What's new in 0.5.0 Alpha

- Large saved Guides load the channels around the current viewport. Search still includes offscreen saved listings within the requested Guide window.
- Saved half-hours reuse programme metadata. An incomplete refresh keeps the previous completed observation within its normal freshness window.
- Connection status shows verified saved coverage and a separate estimate based on recent listings and available storage. The estimate can change as programme density and disk space change.
- Incompatible or damaged cache files are cleared and rebuilt on use. Current-format caches persist across ordinary restarts. **Settings → Maintenance** offers **Clear Guide Cache** and **Clear All Hub Caches**. Both keep your connection, favourites and playback settings.

## What's new in 0.4.10 Alpha

- The saved Guide fills in half-hour slots, keeps completed slots across restarts, and retries eligible gaps while Hub is open. Guide settings include a per-profile storage target.
- **Watch** can open from saved or incomplete listings after exact channel and source checks. **Refresh listings** rechecks current Guide data and jobs before recording actions can return.
- **Watch** starts live playback without a confirmation by default. If **Show developer tools** is enabled, Hub asks for confirmation with **No** selected. The programme menu’s **Kodi Player settings** shortcut works either way.

## What's new in 0.4.9 Alpha

- Refresh an empty cached Now slot from the DVR and distinguish pending, missing, and empty Guide listings.
- Allow Watch on an explicitly selected source even when no programme is listed. Unrelated malformed channel entries no longer block checks for the intended channel.
- Improve large-lineup tuner inventory handling and report redacted diagnostics for Guide coverage, tuner inventory, and each stage of starting playback.
- Keep Original (MPEG-TS) with Kodi's standard player as the default. HLS can use InputStream Adaptive (when available) or Kodi's standard player. Optional local MPEG-TS timeshift uses FFmpeg Direct. Buffer and seek behavior vary by stream and device.

## What's new in 0.4.8 Alpha

- With **Guide source → All sources** and **Collection → All channels**, the Guide groups listings by exact channel number. **By source** and individual Guide sources still show separate rows.
- The Guide distinguishes missing and partial listings, and **Watch** handles larger lineups during its playback checks.
- **Settings → Add-on preferences → Playback → Set up recordings folder…** selects and checks an OS-mounted folder or a compatible Kodi Videos source. **Streaming** is the default.

## What's new in 0.4.7 Alpha

- Guide listings use a 12 MiB response limit by default. In **Settings → Add-on preferences → Guide**, choose Low memory (4 MiB) or Large lineup (16 MiB).
- The Guide explains when the response is too large. Connection status and diagnostics show the effective preset and size evidence. Previous verified listings can still be browsed.

## What's new in 0.4.6 Alpha

- Keep the Guide usable when the DVR sends conflicting entries. The Hub leaves out only the affected channel identities and reports the conflicts in Connection diagnostics.
- Show verified recordings from partial reads, browse larger libraries in pages, and offer a separate whole-library title search that builds a local metadata index on demand.
- Show listing sync progress by default, with an option to hide it in Add-on preferences. Incomplete and stale-data notices still appear.
- Reduce work when scrolling dense Guides by reusing verified overlapping half-hour listings. Cached previews are for browsing; tuning and scheduling still require fresh verification.

## What's new in 0.4.5 Alpha

- On first connection, Recordings can show a verified file scan while Guide listings are incomplete. Connection diagnostics show redacted outcomes for each listing read. Guide still requires complete listings.
- Streaming remains the default, even with a recordings root set. Opt in to **Direct file** on a Linux Kodi device with an OS-mounted recordings directory so Kodi can use a recording's adjacent `.edl` file.
- Pass Studio explains why Save review is unavailable, rejects duplicate conditions and restores focus after a verified result where the selection still matches. Passes stays read-only on Matrix.
- Returning from fullscreen playback restores Play or Watch focus when the same selection and action are still current.

## What's new in 0.4.4 Alpha

- Keep verified Continue Watching entries when unrelated metadata is malformed, show saved time in poster layouts, and withdraw expired entries. Resume verifies that the selected recording and programme still match.
- Stop attributing live playback to Hub when another item replaces it, including a replacement at the same URL where Kodi can distinguish it. No new shared-player controls.
- Distinguish explicit failed recordings from unknown status, without guessing tuner conflicts.
- Refresh Pass Studio previews after draft edits, reject stale clicks, and make Back and discard behavior more predictable.
- Restore the nearest surviving Library view when returning from Search after the previous selection disappears.

## What's new in 0.4.3 Alpha

- **Library → Continue Watching** lists finished recordings with a confirmed Channels position. Resume rechecks the selected recording before playing; From start starts at the beginning. Hub does not write playback progress to the DVR.
- Refreshing listings updates the displayed saved position and retains the selected recording when it is still available.
- Hub now checks up to 1,000 recordings per complete scan. An incomplete scan does not replace the last verified listing.

## What's new in 0.4.2 Alpha

- Dashboard shows storage usage when the DVR reports valid counters with reserved space. Missing or invalid counters display Unknown.
- Scheduled labels a recording Failed only if Channels DVR explicitly reports failure. It does not infer the cause or a tuner conflict.
- Pass Studio and Advanced Pass Workspace honor the Hub's High Contrast theme.
- The user guide now explains Kodi shortcuts for Guide and Recordings and resuming recordings from the Channels position.

## What's new in 0.4.1 Alpha

- Left and Right visit short programmes before moving past their half-hour column. The timeline still moves in 30-minute steps when there is no intervening listing to select.

## What's new in 0.4.0 Alpha

- Each Left or Right press moves the Guide by exactly 30 minutes within the available time range.
- The clock moves while uncached listings load. Reversing direction skips stale movement, and the preview stays steady while you remain on the same airing.

## What's new in 0.3.26 Alpha

- The Guide keeps a rolling local cache with **Days ahead** settable from 2 to 14 (default 3). Near-term listings open first; future listings fill in the background.
- Watch still confirms the selected channel, but Channels DVR now decides whether it can start the stream.
- **Add-on preferences** is on the main Settings grid. Recordings has a taller details pane and no connection banner.
- Recording and Scheduled artwork no longer depends on the other feed succeeding; eligible saved Guide artwork loads for the focused programme only.

## What's new in 0.3.20 Alpha

- Type up to three digits while browsing the Guide to shortlist channels in the current lineup. Select a result to jump without tuning or changing the time window.
- Six taller Guide rows leave less unused space in the info pane.
- Kodi matching handles common title variations such as ampersands, Oxford commas, and typographic apostrophes without treating ambiguous movies as verified.
- The Guide can show a stored Rotten Tomatoes critics percentage for a confirmed Kodi movie match. No external ratings lookup or TMDb Helper dependency was added.

## What's new in 0.3.19 Alpha

- Manual timed recording and supported pass operations also recognize Channels DVR build `2026.12.10.1340`. The existing October build remains supported. Other untested builds remain blocked for those actions.
- The same add-on ZIP is available from the Matrix, Nexus, Omega and Piers catalogs. Matrix supports eligible recording actions in Estuary but does not offer pass editing.

## What's new in 0.3.18 Alpha

- One ZIP for Kodi 19.5 Matrix, 20.5 Nexus, 21.3 Omega and 22.0 Piers RC2.
- Guide scheduling checks the airing and channel again after you confirm. If either changed or cannot be verified, no recording is scheduled. Cancellation checks the job again and refuses if it is no longer eligible.
- On Kodi 19.5 with Estuary, eligible Guide and timed-recording actions use a No-first confirmation. Matrix Guide cancellation is limited to jobs the add-on has verified for the exact airing. This does not extend to the Scheduled list or pass-owned jobs.
- Write permissions remain off by default. See the [compatibility and test scope](docs/FOUR-KODI-LANES.md) for limits.

## What's new in 0.3.14 Alpha

- Advanced Pass Preview estimates supported title rules from loaded Guide data only. Other conditions can be previewed in Channels itself. Over-limit edits stay open for correction.

## What's new in 0.3.13 Alpha

0.3.13 was a GitHub-only prerelease. Its experimental direct DVR draft preview was superseded by 0.3.14.

- Simpler Dashboard and grouped Settings, one shared Search that starts in the appropriate category, and Back that restores the previous airing, row or tile.
- Fewer pauses when Guide scrolling crosses the visible rows or time window. Compact airtimes, a larger station logo, and matched Kodi info opens in front of the Guide.
- All seven themes show bundled Kodi Guide screenshots with sample listings. Stronger focus outlines, subtle backdrops and lightly rounded detail panels improve readability.
- Library poster rows show available artwork and series names. Eligible passes open into a single editor with rules, options and an upcoming-match preview. Advanced matching is preview-only where saving is not qualified.

## What's new in 0.3.12 Alpha

- The Guide opens at Now on the last played channel, or the first visible channel. Warmed listings and ahead-of-view loading reduce pauses when navigating right. The Guide advances at half-hour boundaries when you are following Now, without interrupting browsing ahead.
- An unfinished Guide preload no longer jumps ahead if you reverse course. Oversized day loads fall back to short requests. The Library keeps the warning when some results are missing.
- Small icons show scheduled recordings (red dot) and explicitly skipped airings (amber slashed circle) when the DVR confirms the exact airing. Yellow indicates a possible Kodi series match, not a verified local episode.
- Other Times can recover results from large DVR guide exports through bounded, read-only fallback requests. Custom lineups can show original source names when a unique channel match is available; those names never change tuning or scheduling.
- Library, Scheduled and Passes now use Kodi-native lists with fewer steps. Library offers an optional poster row; Scheduled and Passes offer a compact layout. Settings uses a labeled tile grid, and Hub headers can show the time and Kodi temperature.
- Adds a fixture-tested custom-channel playback preflight. Shield playback, including channel 716, remains unverified. The experimental two-week Guide cache is not included.

## What's new in 0.3.7 Alpha

- Faster rapid scrolling and more reliable local library matches.
- Full-screen listings leave room for programme art and details. Press OK to
  reveal the action strip with Watch focused; press Back to return to the same
  listing. Press Back again to reveal the Hub tabs.
- Other Times checks loaded listings and can optionally search the DVR's
  bounded, read-only guide export. Export results can have gaps.
- Programme information shows guide ratings and genres when present, and
  supplements them with verified Kodi information. A matched series can open
  Kodi's episode listing even when the selected episode is not available locally.
- For eligible series airings, Record offers This episode and Series pass.
  Use the Channels DVR Schedule to skip one episode associated with a pass.

The Shield and live provider recording/pass changes were not
qualified for this release. The add-on is unofficial and Omega-only.

## What's new in 0.3.1 Alpha

- Redesigned full-screen TV Listings with larger artwork and programme information.
- OK or click focuses Details. Left/Right moves between pane buttons;
  Up/Down/Back returns to the same listing.
- **Guide source** can remember a single source per DVR, without changing DVR jobs,
  passes or source configuration. **All sources** is the default.

## Screenshots

Captured in Kodi 21.3 Omega at 720p or 1080p using fictional channels, programmes and
Passes. No personal DVR or library data is shown.

**Guide:** High contrast theme with the info pane focused.

While browsing TV Listings, type up to three remote digits to narrow the channel list. Use Up/Down and OK to jump within the current lineup without tuning; Back leaves the listing unchanged.

![Channels DVR Hub Guide with programme details](script.channelsdvr.hub/resources/screenshots/guide.png)

**Theme preview:** Move the highlight to see an actual Kodi Guide screenshot with
sample listings. Press OK to save or Back to keep your current theme.

![Forest theme preview in Channels DVR Hub](script.channelsdvr.hub/resources/screenshots/theme-preview.png)

In **Library**, choose **Search** above the list and enter a title or show name
in the **Recordings** category. Hub builds its local recording index in the
background on the first query so it can find older titles off the current page.
**Refresh index** checks for changes. Back restores your Library row and page.
The same top row holds available actions such as **Play**, **Source**, and
**Sort**. The lower pane follows the highlighted recording. Use your remote’s
**Back** button to leave a season or show.

**Hub header:** The clock is on by default and follows the Hub time format.
Turn **Show clock** or **Show temperature** on or off separately in the add-on
settings. Temperature appears only when Kodi Weather has a reading and uses
Kodi’s temperature units.

**DVR Passes:** Browse Series, Team and Advanced Passes and their status.
Changes require a separately enabled permission and confirmation.

![Channels DVR Hub DVR screen with example Passes](script.channelsdvr.hub/resources/screenshots/passes.png)

[See the Dashboard screenshot](script.channelsdvr.hub/resources/screenshots/dashboard.png).

## Configure your DVR

In **Settings → Appearance & Defaults**, choose a list layout. Library
offers **Details** or a horizontal **Poster row**. DVR's **Scheduled** and
**Passes** each offer **Details** or **Compact** and keep their choices
independently. Move to preview, press OK to save, or Back to cancel.

**Settings** groups tools in native tile grids. Use the arrow keys to move
between tiles and OK to open the highlighted group or tool.

The DVR address starts blank. In Hub **Settings → Connection → DVR address**, enter
an authorized DVR's numeric IP address and select **Connect**. HTTP port 8089 is
used when omitted. The backend version floor is `2026.08.07.0346`; future builds
may change response behavior. Use an authorized server and content with the
necessary subscriptions. Keep the DVR on your trusted network.

## Development and licensing

The release package is built from committed runtime files. Developers can use
`python3 -B tools/package.py` for one local build and provenance for all four lanes. The GitHub
auto-generated source archive is for source inspection. See the [development
notes](docs/DEVELOPMENT.md), [profile identity](docs/IDENTITY.md), [material
origins](docs/MATERIALS.md), and [OpenCode distribution
integration](docs/OPENCODE-DISTRIBUTION.md).

Source is licensed under the [MIT license](LICENSE). This independent project
has no affiliation with or endorsement from Channels or Fancy Bits, LLC.
Provider authorization for all API operations and content rights remain
unverified. See [known limitations](docs/LIMITATIONS.md).

### Kodi Favourites shortcuts

In Hub, open **Settings → Appearance & Defaults → Kodi shortcuts** and choose
**Guide** or **Recordings**. The shortcut opens that screen directly from
Kodi Favourites. Back returns through the Hub Dashboard as usual. Choose
each shortcut separately. Selecting it again leaves it in place. Rename
or remove it from Kodi Favourites. Shortcuts belong to the current Kodi
profile and store no server address or credentials.

### Browse upcoming recordings and passes

Open **DVR → Scheduled** or **Passes** to browse the DVR's lists. The selected row
shows a short preview below; **Details** opens the full read-only information.
Available actions appear beside the tabs at the top. Use the remote's Back
button to leave. Browsing does not change recording or pass permissions.

### Browse the Channels Library

The Library shows DVR recordings and imported media in a Kodi list, with
details and available artwork beside the selected row. Show and season rows
open folders; recording rows open details. Use the separate playback button
to play an eligible recording. Back returns to the previous folder and row.

### Resume a recording from Channels

Select a recording and choose **More → Resume from Channels position**.
Hub rechecks the exact recording and uses the latest position reported by
Channels when that position is valid. If Channels has no usable position,
nothing starts. Choose **Play** to start from the beginning instead.
Hub does not send Kodi viewing progress or watched changes back to Channels.

### Guide remote navigation

**TV Listings** opens with a clock, day and time axis, and a channel lineup
with logos and numbers. Its lower pane shows the selected programme's poster,
episode, synopsis, airtime, channel and available ratings. For a confirmed Kodi movie match, Hub can show the Rotten Tomatoes critics percentage if Kodi already stores it. Otherwise it keeps the usual Kodi or Guide rating. This does not require TMDb Helper or send lookups to a ratings service.

Use Left/Right to browse programmes and Up/Down to change channel. Page
Up/Down moves one screen of channels at a time. Press **Back** from the
listings to reveal the Hub tabs with **Guide** focused. Select **Guide** to
resume at the same listing and timeline position, or press **Back** again
to return to the previous Hub screen.

Press **OK** or click a listing to expand the pane over the last grid row
and focus **Watch** without tuning. **Left/Right** changes actions;
**Up**, **Down**, or **Back** returns to the same listing. **Other Times**
looks for more airings, and **…** opens less-used options.

Choose **Movie Info**, **Series Info** or **Other Info**, or press **Info**
directly from the guide. When a local copy is verified, press **Right** in
that details window to find **Kodi library copies…**. **Episodes** opens
the native Kodi series list when the series itself is matched. A TV listing
does not fall back to a movie of the same name. Press **Watch** to request live
playback after two checks, with no confirmation by default. If **Show developer tools**
is enabled, Hub asks for confirmation with **No** selected.
The programme pane’s **… → Kodi Player settings** opens Kodi’s native Player
settings. Hub ignores the retired `guide_ok_watch_live`
and `hub_guide_ok` settings.

Guide uses a dedicated XML control group in the existing full-screen Hub
window and scales the layout from 1080i coordinates. It uses the current
Hub theme and the artwork Channels supplies for the selected listing.

### Inspect sources and channels

In the connected Guide, open **Guide source** and pick a source such as
**Xfinity 98335**. The default is **All sources**, which you can select again
at any time. Hub keeps the selected **Collection** and shows channels
that match both choices. If two sources have the same name, Hub adds a source
number to distinguish them and matches channels by the exact DVR source ID.

Hub saves the filter locally in your Kodi profile for that DVR connection and
restores it when you reopen Hub. If a successful channel catalog refresh no
longer contains the saved source, Hub shows a notice and returns to **All
sources**. A temporary catalog error keeps the saved choice. The filter only
changes what Hub displays.

Choose **Settings → Sources & Channels → Source details**. The Hub lists channels from its current or retained Guide
snapshot by the source name reported by Channels, with Guide station mapping
status. If no clear name is available, Hub uses a label like **Source 1**.
Long lineups let you choose a numbered range of channels. Back returns one
level at a time and keeps your place. DVR-hidden channels count toward the reported total but are not listed. This
view does not scan tuners or alter the DVR. The Guide also shows channel logos
when Channels supplies artwork Kodi can load. The channel number and name
remain visible without a logo. To maintain the server lineup,
use **Settings → Sources** in your Channels DVR web admin.
