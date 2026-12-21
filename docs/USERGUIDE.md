# Channels DVR Hub user guide

This guide describes Channels DVR Hub 0.4.8 Alpha behavior. See the README for
published packages and the compatibility notes for the scope of testing.

## Configuration and entry

The DVR address starts **blank**. In **Settings > DVR IP address** or
**Hub Settings → Connection → DVR address**, enter the approved DVR's numeric IP address
(for example `192.0.2.10`). Both accept the same formats: a bare IP,
`192.0.2.10:8089`, `http://192.0.2.10`, or `http://192.0.2.10:8089`, with an
optional trailing `/` on the HTTP address. HTTP port **8089** is used when omitted.
IPv6 literals are accepted; use brackets in HTTP addresses, for example
`http://[2001:db8::10]:8089`. Hostnames, HTTPS, other ports, credentials and paths
are not supported. The project supplies no default server address.

Save the address, then choose **Hub Settings → Connection → Connect**. This also turns on
**Connect automatically when Hub opens** for future opens. Saving an address
alone does not enable a disconnected Hub. Turning the automatic connection
setting off disconnects Hub. Reading a saved address normalizes it in memory
without rewriting the saved value or legacy version setting.
The minimum valid backend build is `2026.08.07.0346` or newer. A newer version
passing the floor does not establish compatibility with every future API change.

Once installed, the intended entry is **Add-ons → Program add-ons → Channels DVR
Hub**. The Program script opens a Dashboard with Guide, Recordings, DVR, Search
and Settings navigation. It is not a native PVR replacement.

Dashboard cards are read-only summaries. Reported totals and accepted loaded
listings can differ. Unknown / unavailable is not zero or No, and a reported tuner
count is not a count of free tuners.

If the first Guide read is incomplete, Recordings can still show a complete
file scan verified for that DVR build. Guide waits for complete listings. Open
**Settings → Connection → Connection status** or **Settings → Maintenance →
Detailed connection diagnostics** to see the latest redacted channel, event, recording
and job read outcomes.

### Remote navigation

Use **Left** and **Right** to move through the top destinations or the bottom
actions. The underline marks the screen that is open; the filled highlight
shows what **OK** will activate. **Down** moves into the current screen or its
actions, and **Up** moves back toward the top. Pressing Up at the top or Down
at the bottom stays at that edge. In the Guide grid, Left and Right move in time
and Up and Down move between stations. **Back** from a top-level screen returns
to its Dashboard shortcut; Back from an item or dialog returns to its parent.
See [Hub navigation](NAVIGATION-CLEANUP.md) for the Settings tile order and Back landings.

### Open Hub from Kodi Favourites

To add a direct shortcut, open **Hub Settings → Appearance & Defaults → Kodi
shortcuts** and choose **Guide** or **Recordings**. Open it from Kodi's
**Favourites** screen. Adding the same shortcut twice does not duplicate or
remove it. To remove a shortcut, open its context menu in Kodi Favourites and
choose **Remove**.

A shortcut opens the selected screen without changing your normal Hub startup
preference. If the DVR is disconnected, you can still open the screen, but the
Hub shows **Not connected** and does not start playback. In the full-screen
Guide, Back first reveals the Hub tabs, then returns to Dashboard.

### Dashboard statistics

Statistics are read immediately when Dashboard first becomes eligible on the
explicitly connected source. **Refresh statistics** requests another read; repeated
clicks during a read use the same in-flight cycle. Displayed values stay in place
while it runs. This does not refresh guide or recording listings.

In add-on settings → **Dashboard → Automatic statistics refresh**, choose **1, 2,
5 (default), 10, 15 or 30 minutes**, or **Disabled**. Disabled stops periodic reads,
not the initial or manual read. Invalid/missing saved choices safely use 5 minutes.
The interval runs from the previous cycle's completion, including a failed cycle.
Reads pause away from Dashboard; returning, including Back, refreshes if due.
Selecting the already active Dashboard does not restart the interval. These
settings do not enable a connection or change any recording/pass permissions.

One small **Last updated** label above the cards shows the local absolute
date/time (including UTC offset) of the last successful coherent statistics cycle,
or **Never**. Kodi's regional date/time order is used when available, with a local
`YYYY-MM-DD HH:MM:SS ±HHMM` fallback. All routes must be accepted and no older
values retained for the timestamp to advance. A fresh unreported optional field
is Unknown, not a failed read. Failed routes or actual retention of earlier field
values are marked partial/stale and do not advance the successful timestamp.
One separate consolidated warning indicates partial, failed or stale statistics.
Retrying does not hide that warning; a healthy statistics read clears the relevant
condition. There is no routine Refreshing/Complete status or elapsed server runtime.

A changed source or accepted backend-version scope cannot reuse earlier
statistics as fresh values. Complete statistics become stale after the selected
interval (5 minutes when automatic refresh is disabled), measured monotonically
from acceptance rather than by wall-clock changes. This is presentation only,
not a recording/pass eligibility or action-safety check.

**Independently loaded listings (cache)** describes accepted listing scans, not
the statistics request. Counts and the guide window can differ from server totals.
Counts have no individual status or age labels. Independent listing expiry does not
show a statistics warning or repaint Dashboard. Statistics success does not renew
listing caches or change their cadence. The timestamp does not date these listings.
Dashboard has
no rolling clock or age repaint; a freshness-boundary warning changes only once.
Other views keep their own status, refresh and safety behavior.

An on-time automatic statistics read does not briefly show a stale warning while
running. This presentation grace allows one second of dispatch jitter and lasts
at most the read's 25-second budget. Partial/failed results, delayed reads, late
return to Dashboard and stale statistics with automatic refresh disabled still warn.

## Clear local caches

Open **Settings → Maintenance** and confirm one of these actions.

- **Clear Guide Cache** clears saved listings, coverage and retry state, and this session’s Guide sync history. Hub rebuilds the Guide as you browse and idle sync runs.
- **Clear All Hub Caches** also clears the whole-library recordings-search index. Hub rebuilds that index when you next use whole-library search.

Both choices preserve the DVR connection, favourites, playback preferences, bookmarks, operation history and exported reports. Scheduling, passes and recordings stay on the DVR.

Hub uses a current-format cache across ordinary restarts. It discards incompatible or damaged cache files on use and rebuilds from the configured DVR. If Kodi closes during a reset, Hub retries the same scope on its next launch. If a cache is busy or cleanup is blocked, close other Hub windows, check storage and retry the same action. When Guide cache validation is blocked, Hub pauses Guide listings requests and withholds recording actions from Guide data until it can validate the cache and verify fresh listings.


## Browsing and playback

- Press **OK** on a Guide listing to expand its actions. Hub focuses **Watch**
  when it is available. **Left/Right** selects an action. **Up**, **Down**, or **Back**
  collapses the pane and returns to the same listing. Back from the grid
  reveals the Hub tabs. Choosing Guide again returns to Now on the last
  live channel that started playing in Hub, or the first visible channel if
  no previous channel is available in the current lineup. Left at the Now
  edge does not reload the Guide.
- Choose the programme's **Info** button or press the remote's **Info** key.
  If a local copy is verified, press **Right** for **Kodi library copies…**
  to view or explicitly play the match. TV episodes never fall back to a
  same-title movie. **Episodes** opens the Kodi series list if the show is
  matched. A small blue plus marks a Kodi match; a red minus marks no match.
  The short **Library** button opens the verified copy’s Kodi information
  without playing it. Inapplicable buttons are hidden. Library copies are
  separate from DVR recordings and live TV.
- Browse recordings by show, season and episode, Recent or Movies, or search
  loaded data locally. DVR, Imported and Unknown provenance stay distinct.
- **OK opens details by default in the Library.** An explicit Play action can
  hand an eligible completed DVR recording or advertised live channel to Kodi's
  native player after fresh checks. Imported or unknown-provenance entries are
  not automatically eligible for DVR playback.
- **Watch** requests the selected channel live now, even when the highlighted
  programme is past or future. Hub checks the exact channel and route twice
  before sending one request to Kodi. Channels DVR decides whether the stream
  can start and picks the source for routes that allow any source. Hub leaves
  existing DVR streams and recordings alone and never retries automatically.
- Open **… → Kodi Player settings** in the Guide programme pane to open
  Kodi’s native Player settings. Press **Back** to return to the Guide.
  Hub’s stream format and playback preferences are under **Settings →
  Add-on preferences → Playback**.
- In Kodi's add-on settings under **Playback**, **Start video in background**
  requests windowed playback on the next admitted start. It is off by default
  (fullscreen requested). Kodi still handles playback and Stop.
- Hub ignores saved values for the retired Guide OK settings. Opening the
  programme pane or highlighting **Watch** leaves playback idle.

### Show developer tools

**Settings → Add-on preferences → Connection → Show developer tools** is
off by default. With it off, pressing **Watch** supplies approval for regular
live playback. With it on, a short review shows the channel, source scope,
stream format and player, with **No** selected. Both paths perform the same
metadata checks. Source choices, optional-player setup and fallback prompts,
and DVR recording and pass approvals still apply.

The setting exposes **Settings → Maintenance → Developer**:

- **Open demo guide** starts a temporary synthetic session. Its tools include
  demo data-status scenarios, stress fixtures, large and dense Guide loads,
  timed navigation exercises, and long traversal. **Close demo guide** or
  switching Developer Tools off closes the demo. Enabling the setting alone
  keeps the current data source.
- The Developer menu also exposes Guide index status, timing and exercise
  metrics, and connection debug details such as read counts and warnings.
- **Connection status**, **DVR health**, and the normal **Connection
  diagnostics** in Maintenance remain available with the setting off. An
  existing DVR build status observation is tied to the settings at the time
  of its read. Toggling Developer Tools can leave the reported build pending
  until the next matching refresh.

### Choose a Live TV playback mode

Start with **Live TV stream format → Original (MPEG-TS)** and leave
**Local live timeshift (MPEG-TS only)** off. This is the simplest option and
does not need an InputStream add-on or a local buffer directory.

- **If a channel fails to start:** try **HLS**. If Adaptive is missing, or
  Watch opens and closes without picture, set **HLS player → Kodi standard
  player** and try the same channel and source again. That can fix playback
  without making Pause or Rewind available.
- **If pause and rewind matter more than starting quickly:** try **Original
  (MPEG-TS)** with **Local live timeshift (MPEG-TS only)** enabled. Start with
  15 minutes in FFmpeg Direct’s settings and check actual disk usage before
  increasing it, particularly on streaming sticks.
- **If you want to use the DVR's HLS history instead of a local buffer:** try
  **HLS → InputStream Adaptive**. If it plays but there is little to rewind,
  that export may supply little history. **Start at oldest available HLS
  segment** changes where a tune begins, not how far back you can go.
- **If both stream formats fail:** check the same channel and source in
  Channels itself. If it works there, note your Kodi version, device,
  source type, chosen format and HLS player, and Hub’s error or diagnostics
  stage. Do not share stream URLs, credentials, or unredacted logs.

| Symptom or goal | What to choose in Playback |
| --- | --- |
| Start with the default or return to basic playback | **Original (MPEG-TS)** with **Local live timeshift (MPEG-TS only)** off uses the Kodi standard player. |
| Use the selected source’s HLS export | Choose **HLS** and keep **HLS player → InputStream Adaptive**, the HLS default. Install and enable the official InputStream Adaptive add-on. The default start is near live. |
| Adaptive is unavailable, disabled or has playback problems | Explicitly choose **HLS player → Kodi standard player** to try the same source’s HLS export, or choose **Original (MPEG-TS)** with local timeshift off. Pause and seek on standard HLS depend on the device, player and stream. |
| Pause or seek using a local MPEG-TS buffer | Choose **Original (MPEG-TS)**, enable the official FFmpeg Direct add-on, then turn on **Local live timeshift (MPEG-TS only)**. Its own **Timeshift** settings control duration and the writable buffer directory. It uses local disk and duration gives no hard disk cap. If FFmpeg Direct is disabled or absent, set it up, turn the Hub option off, or explicitly choose standard playback for that Watch. |
| Start farther behind live with Adaptive | Turn on **Start at oldest available HLS segment**. Adaptive asks for the oldest segment already in the playlist. An earlier start depends on the available segments. The setting adds no catch-up, programme restart or additional history. |

In **Hub Settings → Maintenance**, choose **Set up InputStream Adaptive…**
or **Set up FFmpeg Direct…**, then choose the install, enable or settings
action Kodi offers. After installation, revisit the setup item to enable or
configure the add-on as needed. You can also open Kodi’s **Add-ons** browser,
install each add-on from the official **Kodi Add-on repository** under
**VideoPlayer InputStream**, then find it under **My add-ons** to **Enable**
or **Configure** it. Availability depends on Kodi version, platform and device.
Use a dedicated writable folder for FFmpeg Direct’s buffer. The add-on deletes
nonhidden files ending in .idx and .seg there. Estimate space from the measured
total stream bitrate: bitrate × duration ÷ 8. For example, 10 Mb/s is about
1.1 GB for 15 minutes or 4.5 GB for an hour, before overhead. Check actual free
space and leave generous headroom. A long pause can use more disk than the
configured duration suggests; that setting is not a hard quota. Local buffering
on the Fire Stick has not been qualified. Standard playback or a verified HLS
history window does not need this local FFmpeg Direct buffer.
[Buffer sizing and test evidence](FOUR-KODI-LANES.md#local-live-timeshift)

Both formats request original video from the DVR’s advertised playlist.
Both HLS players require the exact selected source’s export. Hub rechecks the
source and playlist before tuning and keeps the selected player, format and
source for that Watch. HLS history depends on what the export exposes. Published Channels
documentation provides no rewind duration for third-party exports.
[Channels streaming documentation](https://getchannels.com/docs/apps/usage/streaming/) · [Channels export documentation](https://getchannels.com/docs/channels-dvr-server/how-to/export-channels/)

### Recording playback

- On an eligible DVR recording, **More → Resume from Channels position**
  tries the saved position reported by Channels. Choose **Play** to start from
  the beginning. If there is no usable position, Resume does not start playback.
  Hub reads the position but does not write it back to Channels.
- **Library → Continue Watching** lists finished DVR recordings with a
  confirmed in-range position and an explicit unwatched status. It shows the
  saved time. Choose **Resume** or **From start**; nothing plays automatically.
  The join uses the
  recording and programme IDs from the same DVR, not the title. Unavailable,
  stale, incomplete or ambiguous results are not used to offer Resume.
  Hub checks up to 1,000 recordings and stops as soon as it reaches the
  reported total. An incomplete scan (including a larger library) does not
  replace the last complete listing. On a fresh connection with no complete
  listing, Hub reports incomplete results rather than offering unverified
  recording actions. If just the separate progress feed fails, normal
  library browsing still works and Continue Watching shows that saved positions
  are unavailable. If individual entries cannot be verified, the tab shows
  confirmed positions with an incomplete-results message. Saved times appear
  in both the list and poster layouts.
- There is no autoplay. Closing the Guide or changing the connected source does
  not automatically stop playback. Use Kodi's playback controls to stop it.

Guide details can show the release year, genre and episode number supplied by
Channels. Open Programme details for cast and directors when present. Recording
details also include the supplied synopsis and credits. Missing fields are
omitted; they never change which airing is scheduled or played.

### Show one Guide row per channel number

With **Guide source → All sources** and **Collection → All channels** in the Guide's **More** menu,
Hub shows one row per exact DVR channel number in numeric channel order. For
example, `2.1` and `2.10` have separate rows. A row can show listings supplied by
different sources at different times. If two listings start at the same time,
Hub shows the first displayable one it received. The programme panel shows the
source of the selected listing.

Choose **Collection → By source** to display each source's rows, or pick
a specific device or provider in **Guide source**. Favourites, hidden channels
and other collections show their individual source rows. Search can find both
same-time listings when they are in the loaded Guide. **Show in Guide** opens
the exact source row when a result was displaced in **All channels**. Back
restores the previous collection and selection.

On a complete multi-source row, **Watch** uses an unambiguous, station-qualified
listing and a DVR playback URL scoped to its source. While Guide listings are
incomplete, **Watch** uses the connected DVR’s verified channel catalog. If
several sources carry that channel number, choose a source or cancel. On a saved
Guide page, press **OK** to open the pane when Watch is available, or use
**Refresh listings** to check the current schedule. Hub checks the exact channel
and source with the DVR before playback. Recording and pass actions require a
qualifying current Guide listing.

Hub keeps the visible channel lineup as listings arrive. A gap can mean the
DVR supplied no listing, omitted a channel row, supplied an unusable listing,
or delivered only part of the row's coverage. The DVR can omit channels from
an all-source Guide response even when it lists them in its channel inventory.

Kodi loads, decodes, scales and caches artwork. Missing artwork can leave text-only
presentation; the client does not provide a separate image-processing pipeline.

In **DVR → Scheduled**, **Failed** means Channels explicitly marked the job as
failed. A failed recording can still match a guide listing. Hub does not show
raw provider errors or guess that the failure was a tuner conflict.

### Set up Direct file for recordings

**Streaming** is the default when the playback method has never been set,
including on profiles with a manually entered **Recordings root**. Previously
saved playback methods and roots carry over.

1. On the Linux device running Kodi, mount the Channels recordings share in
   the operating system and give Kodi read access. Use the folder that contains
   the Channels subfolders (such as `TV` and `Movies`) with their original layout.
   Its path might be `/mnt/recordings`. Keep share credentials in the OS.
2. For a shortcut in Kodi, open **Videos → Files → Add videos…** and browse to or
   enter the mounted folder's absolute path. Give the source a name and choose
   **OK**. In **Set content**, leave **This directory contains** at **None** and
   decline a scan if prompted. Skip this step if the source already exists or
   you prefer to browse the mount directly. [Kodi's guide to adding video sources](https://kodi.wiki/view/Adding_video_sources)
3. In Hub, open **Settings → Add-on preferences → Playback → Set up recordings
   folder…**. Choose **Browse mounted folders** to find the folder under
   **Root filesystem** in Kodi's browser. Open the folder and choose **OK**.
   Or use **Choose a Kodi Videos source** and select its folder path. You can
   still edit **Recordings root** directly. Back from either picker returns
   to Playback settings without applying a selection.
4. The picker checks that Kodi can list the folder without opening any media.
   Before opting in, browse the mount or the source in **Videos → Files** and
   look for a finished recording under its usual Channels subfolder. This helps
   catch an empty mount point or the wrong folder. If the folder cannot be
   listed, check the mount and Kodi's permissions. Choose **Direct file** under
   **Recording playback method** when ready, then choose **OK** to save.

Use the recording's usual **Play** button. Direct file accepts regular `.mpg`,
`.mpeg` and `.ts` files with no symlinks below the root. A matching adjacent
`.edl` is optional. Kodi handles edits and commercial breaks using its own
settings. When the file fails Hub's checks before launch, Hub uses the verified
stream and shows a brief notice if a root was set. An empty root uses Streaming
silently. After handoff, Kodi handles any playback error. [Kodi edit decision lists](https://kodi.wiki/view/Edit_decision_list)

Kodi VFS URLs such as `smb://`, `nfs://`, `special://` and multi-folder sources
are unsupported. Windows mapped drives and UNC paths are also unsupported.
For a network share, the picker needs the folder's absolute POSIX path as
mounted by the operating system.

### Search recordings and local listings

Use the Hub's **Search** destination for **All**, **Guide programmes**,
**Recordings**, **Scheduled recordings** or **Passes**. In Guide, choose
**… → Search programmes**. In **Library** or **DVR**, use the **Search** button
above the list. Each opens the same Search screen in the corresponding category.
Back restores the invoking airing or the selected row, page and tab. On a blank
Search screen, **OK** opens the keyboard directly if there
are no recent terms or presets. Entering a term moves focus to its results
when available; cancelling or finding no results keeps focus on Search.
In unified Search, enter up to 128 characters. All groups results by
category and shows up to 100 across the groups; select a category to search it
separately if earlier groups fill the page.

In **Recordings → Search**, submit a title or show name to search across the
recordings index, not just the page you were browsing. The first search starts
a background build. Check the indexed count before assuming an older recording
is absent. **Refresh index** checks again for additions and removals. A result
list is limited to 100 matches; add another word to narrow the query. An indexed
recording opens its details first. Choose **Play** to start it from the
beginning only after Hub verifies the recording still matches on the DVR.

**All**, **Guide programmes**, **Scheduled recordings**, and **Passes** still
search only their accepted listings. **Coverage** shows their availability and
limits, including the accepted Guide time window and selected channel collection. An accepted empty listing is not the same as
an unavailable listing. Live passes are searchable only after an accepted
Passes browse from the current source. Older or incomplete listings can remain
visible with a warning and do not guarantee that a result can be opened.

Use **Info** for details, **Open recording** for recording details, or **Show
in Guide / DVR** to reveal the selected listing. Back from a reveal returns to
the original query and category, with focus and selection restored if the
result is still present. These actions do not start playback
or schedule, cancel or change anything on the DVR.
When an eligible programme result offers **Watch**, it is a separate live
channel action, not playback of the selected airing. Confirmation defaults to No.

## DVR health checks

Open **Settings → Maintenance → DVR health check** on a connected DVR to check the
server and build, reported storage, activity, sources, passes, lineup, a
current Guide sample and calendar. The checks run in order and report
**PASS**, **FAIL** or **NOT TESTED**. An empty Guide sample or missing
telemetry is not proof of a failure or healthy capture. This tool never
tunes, schedules, uploads logs or tests remote access/provider sign-in.

## Scheduling and passes

In **DVR → Scheduled**, the listing match describes the Guide association.
Job details show Failed only when the DVR explicitly reports failure. The
cause remains unknown. Other jobs show unknown recording status. An empty
schedule, a failed refresh and an incomplete response have separate statuses.

**DVR writes are off by default.** Open **Settings → Add-on preferences →
DVR permissions** and enable only what you want Hub to do:

- **Allow scheduling recordings** and **Allow cancelling scheduled recordings**
  are separate. Cancellation covers eligible future jobs owned by Hub, not
  recorded media.
- **Allow creating passes**, **Allow changing passes** (supported edits and
  pause/resume), and **Allow removing passes** are separate.

Calendar, pass status and preview remain available with every permission off.
Enabling a permission does not waive review, confirmation or ownership checks.
Hub schedules Guide airings. In Guide, open Kodi’s **Context menu** and choose
**Set up a timed recording** to schedule a channel and duration independently of an
airing on qualified Channels DVR builds. Pick a start delay and duration, then
review the exact start and end times. The default answer is **No**. With
scheduling disabled it is review-only. On confirmation Hub checks both DVR
calendar lists. For an eligible Hub-owned job, use **Settings → Maintenance →
Recording status** to verify ownership, then select the matching row in
**DVR → Scheduled** and choose **Cancel Rec.**. Hub rechecks the exact job
before asking for confirmation. **Settings → Maintenance → Try pass editor**
previews web-style conditions without saving them.
Arbitrary recording edits and media-file deletion are not offered.


Preparing a future recording or previewing a pass is separate from confirming a
save. Review the selected programme, time, scope and preview before confirmation.
Preview matches do not guarantee future coverage, and saved backend rules remain
on the DVR after Kodi exits.

Management is limited to supported, verified owned operations. Seeing a backend
item in a list does not itself establish authority to change it. Existing Series
passes require **explicit adoption** before supported management; matching names
or similar conditions do not establish ownership. Series management implements
create, adoption, Name editing, signed padding, pause/resume and removal.
For padding, open **DVR → Passes → Pass actions → Padding (seconds)** on a
managed Series pass. Select Start or End, enter a whole number from −18000 to 18000,
and confirm the old and new value. This can change future recording times.
Negative start values start later; negative end values stop earlier.

On the qualified Channels DVR build, choose **Edit pass** directly above the selected row in **DVR → Passes**. Managed Series and simple Team passes offer a one-press toggle
between **New episodes only** and **All episodes**, plus a picker for **Any
channel** or a single unambiguous channel number. For a managed Advanced pass
with an exact title rule, the editable field is the title. Simple Team and
Advanced edits require **Keep all**.

To create a simple Team or exact-title Advanced pass on a qualified DVR, enable
**Allow creating passes** and open **DVR → Passes → Create pass**. For Team, search by name and select a team from the DVR guide, or enter the
Channels team ID manually. The team selection supplies the suggested name.
For Advanced, the exact title supplies the default pass name. Creation starts
with **Keep all**, zero padding, and no limit.

The right pane estimates upcoming matches in the loaded Guide for eligible title, channel and new-episode rules. It does not send an Advanced draft to the DVR; preview more complex rules in the Channels web editor. Press Right to
reach it and Left to return to the rules. Press Up from the first rule to reach
**Review save**. The DVR checks the exact proposal before the separate
confirmation, which defaults to **No**. Saving can add or remove future
scheduled jobs. Back or **Cancel** offers to discard only if the draft changed.
**Settings → Maintenance → Try pass editor** is a local trial. [Pass editor fixture and coverage notes](PASS-EDITOR.md)

Keep confirmations and ownership checks intact. If a write has an uncertain
outcome, do not repeat it blindly or use a new profile to bypass the barrier.
Retain operation history and reconcile current backend state first. Unavailable
or unsafe storage can block writes rather than permit an untracked operation.

## Local state and readiness

Operation history uses standard-library SQLite in Hub's own Kodi profile and
inherits that profile's privacy. It is not an additional OS-level privacy or
durability guarantee. Keep secrets out of Git.

Former EPG settings and journals are not copied automatically. Before Hub writes,
reconcile unresolved old operations and establish an exclusive writer as described
in [Identity](IDENTITY.md). See [Limitations](LIMITATIONS.md) for native acceptance
gaps, especially Series CRUD/adoption, audio, seeking and broader platforms.


### Hub-only channel favourites and hiding

Open **Settings → Sources & Channels → Channel preferences** and select a
channel. Add or remove it from **Hub Favourites**,
or hide it from normal Hub Guide collections. **Hub Favourites** is separate
from any favourites reported by Channels. These preferences are stored in the
current Kodi profile for the configured DVR address and exact source/channel
pair. They do not change Channels or what any other client sees.

To undo a hide, open the same tool, select the channel, then choose
**Unhide this channel in Hub**. Choose
**Show all non-hidden channels** to return to the regular Guide. You can also
select **Hub Favourites** or **Hidden in Hub** from **Collection**.
This only applies to channels already listed by Channels; it cannot unhide
a channel the DVR itself omits.


### Appearance

Inside Hub, open **Settings → Appearance & Defaults → Hub theme**. Move **Up/Down** to see each
theme in a bundled Kodi screenshot with sample listings. Previewing does not load live TV data or change the saved theme. Press **OK** to save the highlighted theme
for the next time Hub opens, or **Back** to keep the current choice.
Kodi's add-on settings still offer a simple theme spinner under **Appearance**.
**Purple** is the default for new profiles. **Classic Blue** keeps the original
look, and existing saved choices are not rewritten. **Teal**, **Amber**,
**Forest** and **Rose** use distinct colours and bright text; **High contrast**
uses black surfaces and a strong focus outline. Close and reopen Hub to apply
the setting. It is per Kodi profile, needs no additional skin, and does not
change Kodi's own menus or dialogs.

### Date and time display

Under **Settings → Add-on preferences → Appearance**, choose
**Time format**: **Kodi regional settings**, **12-hour (AM/PM)**, or
**24-hour**. Dates follow Kodi's regional date format. Under **UTC offset**,
choose whether to show the offset always or only when local clock times repeat
as daylight saving time ends. Close and reopen Hub to apply the settings.

These settings change how Hub shows clock times. They do not change airing
times, deadlines, recording lengths, or DVR schedules.

### Guide cache and refresh

In **Settings → Add-on preferences → Guide**, **Guide response limit** controls how
much data Hub accepts per Guide listings response. Standard (12 MiB) is the default
for new and upgraded profiles. Choose Low memory (4 MiB) on a memory-constrained
device, or Large lineup (16 MiB) if Standard reports an oversized response.
Larger responses can use more memory while Hub reads and parses them. Resetting
settings restores Standard. Connection status and diagnostics show the preset and
how much size information the DVR supplied when Hub rejected a response.

When **Startup view** is set to **Guide**, Hub opens the Guide directly if a
DVR connection is configured. The Guide shows a loading state until data is
verified, rather than opening Home and switching views afterward.

Hub opens with a two-hour live window, then prepares saved preview pages in the background.
The Kodi library badge is blue for a confirmed movie or episode, yellow when
Hub finds the series but cannot confirm the episode, and red when no match is
found. A possible title match never opens or plays a library item by itself.

Moving through that window does not ask the server for each new time slot.
Right shifts the whole grid by 30 minutes when a selected programme continues
past the visible edge. It keeps that programme selected until its end is visible.
On the idle live grid, the timeline follows the clock at each half-hour boundary.
It stays on the same channel, keeps a still-visible selection, and does not pull
you away from a future time you have scrolled to.
**Search → Guide programmes** and the loaded part of **Other Times** use the same
window. This is not the DVR's entire multi-day schedule. Moving Right near the end preloads the next range before it is needed.
If that read is still pending, the current Guide stays in place and one
Right press at the boundary is remembered. If the DVR cannot supply the wider window within the
read limits, Hub falls back to its shorter Guide window.

In **Settings → Add-on preferences → Hub**, **Show sync progress** is on by
default. The status line reports active Guide, Recordings, or recording-index
work where it applies. Counts are shown when Hub can measure them. Turn the
setting off to hide active progress without hiding failures, stale results, or
incomplete coverage. It does not cancel syncing.

In Kodi's add-on settings under **Hub**, **Guide refresh** defaults to daily.
Automatic refresh runs while Hub is open and idle. It keeps the previous Guide
if the background read fails. **Refresh listings** remains available in Hub's
own Settings. The live window is held in memory. Hub can reopen saved preview
pages from the Kodi profile when they match the current DVR lineup and time range.

### Check the Kodi library from the Guide

Pause on a programme in the grid for about 2½ seconds. The bottom details
panel can show a **Kodi library** title match. A matching TV show alone
does not confirm that the listed episode is in your library. Hub shows the
more specific episode hint only when the episode title also matches.
A title match is a hint, not proof of the exact edition or episode.

Hub checks only the video library configured in the current Kodi profile.
It does not send titles to Channels or a web service, change your library,
or open media. The hint clears when you move away from the programme.
To turn it off, use **Settings → Add-on preferences → Appearance →
Guide: check Kodi library**.

### Show original providers in a custom Guide lineup

Open **Settings → Sources & Channels → Source labels**,
then choose **Import original source labels…** and select a JSON map.
Rows with exact lineup, channel ID and number matches show the imported
display name. Other rows still show the normal DVR source. The active Guide
filter, other Hub views and playback and recording routing are unchanged.
Choose **Clear imported source labels** in the same menu to remove the overrides.

For a selected custom M3U lineup, Hub also matches across the connected DVR’s
catalog by channel name, using identical artwork links to break some ties. A
unique match supplies the source name; unresolved rows keep the DVR’s original
lineup name. This needs no imported file and never changes tuning, recording,
or filtering. Turn it off under **Hub → Show matched source names in a custom
lineup**. Imported overrides, if any, take precedence.

A map contains only display data, for example:
```json
{"schema":1,"lineup":"M3U-Example","channels":[{"id":"alias101","number":"101","label":"HDHomeRun"}]}
```
Import it while connected to its DVR. The file must match that DVR's channel
catalog, and Hub will not show it on another server. If you rebuild or remap
the lineup, regenerate and reimport its labels. Do not add URLs or credentials.
