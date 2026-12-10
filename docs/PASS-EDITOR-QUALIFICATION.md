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
| Edit existing | Preserve full rule, modify conditions and settings | Qualified Series name editing, pause/resume and owned removal; basic permissions are off by default |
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

### Candidate rollout

1. Qualify the exact serialized values using disposable fixtures and Channels'
   readback on the selected build. Compare the complete before/after rule; only
   intended fields plus server revision/job-count changes may differ.
2. Add New/All, channel, padding and retention to Series first. Keep creation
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
