# Pass editor fixture

**DVR → Passes → Create pass** opens the editor after
the existing type and team selection. **DVR → Passes → Edit pass** opens it directly after
checking the selected Series, Team or Advanced pass. Editability depends on the
verified rule and profile ownership. The existing worker verifies the build, permissions,
ownership and fresh rule, then seals the proposal for a separate default-No
confirmation. It owns dispatch, readback and receipts.

**Settings → Maintenance → Try pass editor** opens the local advanced
workspace. Guide-based Series creation still starts from the Guide Record
button. Use **Pass actions** on the selected pass to review signed padding.

## Read-only run in disposable Kodi

Point `server_origin` at your disposable DVR fixture, set
`development_metadata_enabled=true` and `server_expected_version=2026.10.24.0621`.
Leave both `dvr_allow_pass_create` and `dvr_allow_pass_changes` off for the local
trial. In Estuary at 720p, choose **High Contrast** under Hub appearance and
reopen Hub. Connect, open **Guide**, wait for the listings, then open **Settings → Maintenance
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
Opening the editor requires a supported rule and verified profile ownership or explicit adoption.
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

## Single-window advanced Pass workspace

The **Try pass editor** Settings tile opens the advanced workspace. The left pane
switches between **Recording rules** and **Recording options**. Select a field
and comparison, enter its value, and apply the condition without leaving the
window. The options pane uses native stepped sliders for start padding, end
padding and the recording limit, and a native switch for re-recording. The
right pane shows the DVR's read-only match results in a scrollable Kodi list.
Edits that change the conditions clear the previous preview as stale.

Advanced exact-title creation and editing use this same workspace. **Review
save** is enabled only for the existing, qualified exact-title rule scope. The
parent workflow still requires its existing permission, native review,
default-No confirmation, and verified read-back. Additional comparisons and
recording options remain draft-only; they do not expand the write contract.
In Settings, Save is disabled for the entire draft.

## Release preview scope

The Advanced workspace in the 0.3.14 release candidate only estimates matches
from already-loaded Guide data. One exact or literal-contains title, optional
channel and New-only condition are supported. Other rules are not evaluated;
use the Channels web editor to preview them. A stale connection drops local
results. The workspace makes no DVR match request and does not claim parity.

## DVR match preview for arbitrary drafts (development research only)

With a simulated, connected DVR and all pass write permissions disabled, open
**Settings → Maintenance → Try pass editor**. Choose **Advanced
pass**, add one or more filters under **Edit condition**, then choose **Preview
matches on DVR**. The draft is bound to the connection active when it opens.
After a connection change, reopen the draft to preview against the new DVR.
Back dismisses the loading dialog or the results and returns to the draft.

The fake backend should observe `GET /status` followed by one `POST
/dvr/rules/test` for a valid explicit preview. The POST carries every condition
from `EQ`, `NE`, `GT`, `LT`, `IN`, and `NI` with its original value shape. The
test rejects unsupported fields, operator combinations, and values before
sending a request. Name, recording options, and pass identity stay local.
Return `[]` for zero matches or an array of simulated airings with `Title`,
`Time`, `Duration`, `Channels` and/or `Channel`, and `OriginalDate` where
available. Airtimes use the Hub's time format. Channel identifiers and
original air dates come from the DVR reply.

The result shows the earliest 24 returned airings and up to 16 channel
identifiers per airing. The view flags these display caps and missing end
times or channel details. The response limits are 4 MiB and 1,000 airings.
Malformed replies and failed reads produce an error without a match count.
The loading dialog is cancellable and stops waiting after 12 seconds. A request
already dispatched can finish on its worker, and Hub discards the late result.
Counts describe only the DVR's reply for those conditions. Options such as
recording limits and retention are outside the match test.

The offline suite exercises the Settings route through simulated Kodi controls
and HTTP responses. It checks exact mixed comparisons, scalar and list shapes,
unchanged drafts, timeout and size bounds, malformed results, cancellation during
status, and stale results after a connection change. It also exercises the
existing live-scope code with simulated backends.

A disposable Kodi 21.3 check also entered the Settings draft, applied
**Title Contains Copper**, and showed the fixture's matches in Kodi's native
viewer. Back returned to the intact draft. The isolated backend accepted exactly
one matcher POST and no pass writes. This verifies the native interaction,
not the matcher on a production DVR.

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
| All native condition fields and combined conditions | The advanced draft uses native comparison labels and previews the entire validated condition set together. Smart Rule shorthand and persistence remain pending. |
| Upcoming matches | Common rules use the bounded local Guide preview. The Settings draft calls the DVR's non-mutating matcher on request. |
| Pause, resume, priority and Delete | Keep the existing separate actions and confirmations. Priority and deletion are not editable side effects of saving a rule. |

## Next parity checks before opening any new write scope

The checklist below is for future qualification. The current offline suite
covers native matcher transport and existing qualified workflows. The observed
web controls are the starting reference for each remaining check.

| Capability | Evidence required before enabling it |
| --- | --- |
| Padding | Capture the native start/end preset lists, sign conventions and units. Check zero, negative trimming, positive padding, extremes and reset independently at both ends. Compare the exact saved and read-back values and verify the expected planned start/end changes. Keep the existing signed Series padding tests as regression coverage. |
| Series and Team options | Capture native Series and Team ID selection and the payloads for New and All, specific and Any channel, and re-record on and off. Test mixed options, clearing each setting, ambiguous or missing Team/Series IDs and channel identities, and round-tripping the complete native rule. Keep the existing Guide Series and managed Team scope routes under regression coverage. |
| Limits | Capture the web choices and verify what `Limit` counts. Test every draft choice (`0`, `3`, `5`, `10`, `20`, `50`, `100`), absence versus zero, the effect of reaching a cap, and combinations with re-record and retention. Verify the complete saved/read-back rule and the native scheduling effect independently of the matcher. |
| Smart Rule shorthand | Capture the actual web grammar and the exact parsed maps on the verified build. Test quoting and delimiters, multi-value and mixed operators, repeated fields, mixed shorthand and form edits, malformed input and literal punctuation such as `^` and `$`. Require a full round trip to the same native conditions or an explicit rejection. |
| Retention, separate proposed permission | Verify native `KeepOnly`/`KeepNum` transitions among All, Unwatched plus a count of watched, and Most recent, including zero, reductions and increases. Qualify which associated recordings can move to Trash, when that happens, and the readback and recovery behavior. Require a dedicated opt-in permission and a separate default-No confirmation describing the specific retention change and Trash impact. Recheck permission, ownership, rule and affected recordings at dispatch. Block the write if those effects cannot be qualified. |
| Full native Save eligibility | Capture the native name, positive Is/Contains, family-specific and field/value requirements, including the behavior of a valid rule with zero matches. For new writes qualify create and update separately, preserve all fields including unknown, null, and absent values, and block unsupported payloads. Bind a fresh review to the exact proposed full rule, DVR and current predecessor. Exercise the existing ownership, permission, default-No confirmation, stale/revoked authority, readback and receipt gates. Test duplicate or ambiguous outcomes and reconciliation without repeating Save. The Settings preview cannot authorize any write. |
