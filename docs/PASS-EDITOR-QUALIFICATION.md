# Pass editor parity qualification

Try the local draft from Hub **Settings → Draft pass options**, or from a
pass opened through **Series passes**. Closing it discards the draft.
Planning and offline draft validation only. The add-on does not yet submit
arbitrary Advanced/Team Pass changes. Do not treat a draft or browser observation
as permission to call the DVR.

## Current Channels web editor vs Hub

| Area | Channels web editor | Current Hub |
| --- | --- | --- |
| Series and Team | Seed from selected series or team; New or All, optional channel, padding and retention | Guide-based programme and basic Series creation; no Team editor |
| Advanced | Start with empty conditions; add name, condition maps, limit and re-record options | Raw inspection only |
| Edit existing | Preserve full rule, modify conditions and settings | Series Name editing, signed padding, pause/resume and owned removal; permissions are off by default |
| Priority | Separate reorder action affecting multiple passes | Keep separate; do not write priority as a shortcut |
| Save/test | Preview and exact readback; neither proves a capture | Use calendar and pass status only for qualification |

### Observed condition shapes

- Title, EpisodeTitle, EventTitle, SeriesID, TeamIDs, Tags, Categories, Genres,
  Directors, Summary and Cast: equal, not equal, include, exclude.
- Time: include or exclude; the web example is a string such as Friday 8:00pm.
- Duration, OriginalDate and EpisodeNumber: equal, not equal, less/greater than.
- Channel and SeasonNumber also support all six operators.
- Include/exclude may be a string or a list of strings. Season and episode
  number comparisons are numeric; Duration and OriginalDate comparisons in the
  web form are serialized as strings.
- Padding is signed seconds. The signs can trim as well as pad. Retention is
  All, Unwatched Only, Unwatched plus a number of watched, or Last N only.
  Advanced Limit and re-record are distinct from retention.

### Save supported Series padding

On a connected DVR, enable **Allow changing passes**. In **DVR → Passes**,
select a supported Series pass and open **Series actions**. An existing unmanaged
pass needs explicit management consent first. Reopen the managed pass and choose
**Padding (seconds)**; choose Start or End and enter a whole number from
−18000 to 18000 seconds. Negative start padding starts later; negative end padding stops earlier. The summary shows the old and proposed value; confirmation defaults
to No. The full existing backend rule is preserved except this field and the
server revision. Fresh status, current ownership, no active or unknown linked
jobs, and a durable receipt are required. Unknown outcomes are not retried.

**Episodes and channel** supports New/All and either Any channel or a single
lineup channel on build 2026.10.24.0621. Hub previews the exact conditions and
shows the count before a No-default confirmation. The preview token binds the
rule revision and chosen conditions. A missing or ambiguous channel or stale rule
stops the save. Existing settings outside the condition fields are preserved;
Channels can recalculate future jobs and their count.

On that same build, a simple managed Team pass can change its New/All and channel
settings without changing its team ID. A managed Advanced pass with an exact
Title (and optional Channel and New tag) can change only that Title. Both require
**Keep all** already set and use the same preview, confirmation and exact readback.
The DVR Passes More menu also offers creation of these exact forms with a
separate creation permission. Creation starts with Keep all, zero padding,
no limit, and re-record off; it validates an optional channel and requires an
exact preview, default-No confirmation and readback. Broader condition
operators and retention changes remain unavailable. Team lookup uses guide search
on the configured DVR, retains only explicitly identified team groups, and
rechecks the chosen ID and label before preview and Save. The manual ID option
remains for teams not listed in that guide. Retention settings are never written by this
operation. This does not qualify capture or completed recording playback.

### Candidate rollout

1. Qualify the exact serialized values using disposable fixtures and Channels'
   readback on the selected build. Compare the complete before/after rule; only
   intended fields plus server revision/job-count changes may differ.
2. Qualify retention separately before adding it to Series. Keep creation
   and changes separately gated; every write requires its own confirmation,
   provider/rule binding, durable receipt and exact status readback.
3. Add the Advanced condition editor and Team family after test coverage
   includes null/absent/default preservation, unknown fields, DST-sensitive times,
   empty conditions, cancelled preview, and rule-scoped generated jobs.
4. Any future real qualification must use far-future or no-match fixtures, avoid
   actual recordings, and remove only newly created, positively owned test rules.
   Do not broaden an existing pass just to test it.
   Retention can remove recorded media and needs a separate destructive-action
   permission before Hub ever offers it as a write.

Reference: the pinned Channels web interface and the
[Channels developer’s Time matcher examples](https://community.getchannels.com/t/manual-recording-feature/40571/23).
