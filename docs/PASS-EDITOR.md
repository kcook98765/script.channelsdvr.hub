# Pass editor fixture

**DVR → Passes → Create pass** opens the editor after
the existing type and team selection. **DVR → Passes → Series actions → Edit
pass** opens it for managed Series and Team episode/channel scope, or a managed
Advanced exact title. The existing worker verifies the build, permissions,
ownership and fresh rule, then seals the proposal for a separate default-No
confirmation. It owns dispatch, readback and receipts.

**Settings → Try pass editor** runs the same controls as a local exact-title
draft. The Settings More menu still offers the arbitrary draft tool. Guide
based Series creation and signed Series padding use their existing actions.
Retention and other options are read-only in this editor.

## Read-only run in disposable Kodi

Point `server_origin` at your disposable DVR fixture, set
`development_metadata_enabled=true` and `server_expected_version=2026.10.24.0621`.
Leave both `dvr_allow_pass_create` and `dvr_allow_pass_changes` off for the local
trial. In Estuary at 720p, choose **High Contrast** under Hub appearance and
reopen Hub. Connect, open **Guide**, wait for the listings, then open **Settings
→ Try pass editor**. For a loading or unavailable sample, enter the trial
before a Guide snapshot is accepted or with the fixture's Guide read failing.

Return these JSON shapes over HTTP 200 with `Content-Type: application/json`.

| GET route | Body |
| --- | --- |
| `/status` | `{"version":"2026.10.24.0621"}` |
| `/api/v1/channels` | `[{"id":"fixture-28","source_id":"fixture-ant","number":"28.1","name":"Fixture North","station_id":"epg-north","hidden":false},{"id":"fixture-29","source_id":"fixture-ant","number":"29.1","name":"Fixture South","station_id":"epg-south","hidden":false}]` |
| `/dvr/files` | `{"items":[],"total":0}` |
| `/api/v1/jobs`, `/dvr/jobs`, `/dvr/rules` | `[]` for an empty fixture |
| `/dvr/guide/search/groups?q=Fixture&limit=24` | `[{"ID":"TEAM-fixture-team","Name":"Fixture Team"}]` for Team lookup |

For **GET** `/devices/ANY/guide?time=…&duration=…&raw=false`, return an array of
station rows. Include airings that overlap the requested window. This is one row,
with `Time` set at fixture startup to 15 minutes after the current UTC epoch.

```json
{
  "Channel": {"DeviceID":"fixture-ant","ChannelID":"fixture-28","Station":"epg-north"},
  "Airings": [
    {"ProgramID":"fixture-new","Title":"Fixture Games","EpisodeTitle":"Opening game",
     "Time":2000000900,"Duration":1800,"SeriesID":"SH-FIXTURE","TeamIDs":["fixture-team"],"Tags":["New"]}
  ]
}
```

Add a second station row using `fixture-29` / `epg-south` and an airing
`fixture-repeat` with the same series, team and title, 35 minutes after startup,
and `"Tags":[]`. In Trial, enter **Fixture Games**. Expect two matches for All,
one for New, and zero for New on 29.1. Omit `Tags` from the 29.1 airing to
exercise unavailable match evidence for New. Check rapid toggling, Right/Left
between panes, the footer, then Back and both discard choices.

For the DVR routes, turn on only the applicable permissions in the disposable
profile. A fixture can allow the existing read-only **POST** `/dvr/rules/test`
with an array of matching airing objects or `[]` after **Review save**, then
reject mutation routes to exercise preparation and default No safely. Use a
disposable backend that implements those mutations and readback to qualify Save.
A rule needs profile ownership or explicit adoption before **Edit pass** appears.
For adoption, return a rule like this from **GET** `/dvr/rules/fixture-rule` and
include it in the list from **GET** `/dvr/rules`.

```json
{"ID":"fixture-rule","Name":"Fixture Games","EQ":{"SeriesID":"SH-FIXTURE"},
 "NE":null,"GT":null,"LT":null,"IN":null,"NI":null,"PaddingStart":0,"PaddingEnd":0,
 "KeepOnly":"","KeepNum":0,"Rerecord":false,"Limit":0,"Paused":false,
 "NumJobs":0,"Priority":0,"UpdatedAt":1}
```

Test staleness by changing a managed rule on the fixture while the editor is
open, and a timeout by delaying the review response.

The preview freezes the fresh, visible-channel Guide horizon when opened,
scans up to 4,096 loaded airings and displays up to the earliest 24 matches.
It recomputes immediately on scope changes with bounded local work, without a
timer or DVR call. The time range and match counts are estimates for the loaded
listings. Missing IDs or tags, ambiguous channels and partial coverage limit
what can be counted. Reopen the editor to see a new Guide snapshot.

## Native web editor parity

Reference: [Channels Passes documentation](https://getchannels.com/docs/channels-dvr-server/how-to/passes/).
The observed build was Channels DVR **2026.12.10.1340** on a development server.
The full native rule form offers field-specific comparisons: Is / Is not,
Contains / Excludes, Is any of / Is none of, Is over / Is under, and date
comparisons Is after / Is before. Its Smart Rule entry also supports a
structured shorthand; it is not a regular-expression editor. The observed
Title test returned three exact matches and six literal Contains matches,
but zero when the same title was wrapped in regex anchors. Do not implement
a separate Kodi regex matcher or invent a new endpoint.

| Native capability | Local implementation and next qualification boundary |
| --- | --- |
| Series, Team, exact Advanced creation and supported scope edits | Pass Studio consolidates the reviewed Team/Advanced create and managed scope flows. Guide-based Series creation still uses its verified existing path. |
| Name, padding, episode mode, channel, retention, limit, re-record | Preserve existing qualified writes. The advanced draft can stage native options. Keep transitions can move recordings to Trash and need their own explicitly authorized and verified write behavior. |
| All native condition fields, combined conditions and Smart Rule | Use only web-editor operator/field combinations. The advanced draft uses native comparison labels. Keep arbitrary rules local until exact provider preview and returned-rule preservation are qualified. |
| Upcoming matches | Common rules use the bounded local Guide preview. Before adding advanced saves, use Channels' existing non-mutating matcher for the exact draft, including missing fields, literal matching, list combinations and errors. |
| Pause, resume, priority and Delete | Keep the existing separate actions and confirmations. Priority and deletion are not editable side effects of saving a rule. |

Qualification for each new save must preserve the entire native rule, including
unknown and absent fields, bind the preview to the exact rule and DVR, refuse
stale changes, and verify the result on a disposable server without recording.
