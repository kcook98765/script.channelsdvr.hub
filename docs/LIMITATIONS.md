# Limitations and acceptance status

## Large channel lineups

- Initial Guide acquisition, validation and indexing do more work as the
  channel count and programme density grow. Once the Guide is loaded, it
  renders a visible slice; it does not draw every channel on every move.
- The initial Guide uses short time windows. Wider reads may exceed the 4 MiB
  per-response limit or the separate 24,000-event day budget even though
  short windows work. The disk warmer uses measured short-window density to
  choose between a wider read and compact reads on very large lineups. If a
  wide disk block cannot be stored, a large lineup can still browse a short
  verified preview on a cache miss. That preview is browse-only; it is not
  stored or treated as proof for DVR actions. Filtering within Hub changes
  the local view, not how many rows the DVR returns.
- An accepted short preview can reuse overlapping half-hour slots for up to
  60 seconds from their original read, never from the time they were reused.
  Hub checks the current DVR build and lineup and fetches missing or old
  slots. It keeps only one accepted preview's overlap in memory; it does
  not replay remote actions or continually reload a fully covered stationary
  view. A slow in-flight request can still delay the newest page.
- The optional sync-progress display does not change what Hub downloads or
  verifies. Hiding active progress leaves coverage and failure warnings visible.

## Large recording libraries (local #55 candidate)

- Libraries reporting 5,000 recordings or fewer start with up to 1,600 validated
  entries. **Load older** can add up to 300 per press to this list. Larger
  libraries start with up to 300 newest entries and use **Browse recording
  pages**, with older/newer navigation and jumps to the newest or oldest
  window when available. Browsing beyond recording 5,000 does not retain the
  intervening windows. The provider request retains its existing one-million
  offset bound; the reported total may exceed that bound.
- Sorting, grouping and filters in the Recordings browser cover only the
  active window. The displayed range counts unfiltered entries.
  Guide and scheduled jobs are requested first. A foreground deadline can
  leave fewer rows, and an in-flight request can finish after the deadline.
- **Stop loading**, leaving Recordings, a refresh or changing servers makes an
  in-flight page result obsolete. Read-only pagination does not change any
  recordings on the DVR.
- A partial list says how many recordings were validated; the server total
  appears only when confirmed by the pages read. Play from beginning can
  use an eligible item on a partial page after fresh DVR verification of
  the exact file ID, programme and recording source. If the server does not
  supply that proof within the read limits, Hub does not start playback.
  Continue Watching, Resume, and DVR writes keep their existing rules.
  An incomplete refresh does not replace a previous complete list.
- Channels offset paging does not promise an atomic snapshot. Pagination
  rejects duplicate IDs in its reply or overlap, inconsistent totals, build
  changes or shifted head/tail anchors. It cannot detect every concurrent
  change in an unscanned range. Continue Watching does not perform a new
  progress join for each page; artwork is shown only when verified.
- Play on a partial page prefers a source-filtered show lookup where
  supported, or other bounded, specifically qualified recording metadata.
  A single show or a movie-only collection can still exceed the provider
  response limits if its exact item does not report the recording source.
- Dedicated **Recordings Search** uses a separate index. It keeps at most
  50,000 entries and displays at most 100 matches. Empty results with incomplete
  coverage do not mean the title is absent. A provider outage, changed offsets
  or read/storage limits can end a scan early. Hub never treats the entire DVR
  catalog as complete unless the observed pages support that claim.
- The title index is stored in the local add-on profile as
  `recording-search-v1.sqlite3`. It stores listing titles and their identifiers,
  not DVR credentials, recordings, file paths, media URLs, artwork, nor saved
  viewing positions. Indexing uses read-only requests, starts on demand, and
  uses the current DVR scope and build. The index is not an authorization
  source for playback, Resume or DVR writes.
- Search-index coverage does not change the Recordings browse window,
  Continue Watching, or the Guide cache. To discard the searchable metadata,
  close Hub and remove just the title-index database from the add-on profile.

## 0.4.5 Alpha

- A verified first recording-file scan can populate Recordings while Guide is
  incomplete. Guide still requires complete data and its existing checks for
  actions. The exact cause of the forum reporter's Guide failure is unknown.
- Direct file is opt-in and testing to date covers Linux with an OS-mounted
  POSIX root. Kodi VFS URLs such as `smb://` and `nfs://`, and Windows drive or
  UNC paths are unsupported. Streaming remains the default even with a root
  set. Kodi owns commercial handling and reads a supported adjacent `.edl` file.
- Passes stays read-only on Matrix. Supported Pass Studio writes on other lanes
  require fresh review, explicit consent and provider readback.
- Playback return focus is separate from playback completion. Background EOF,
  real tuner behavior, Shield and real DVR writes remain unqualified.

## Recordings folder setup

- Playback settings can use a Kodi Videos source whose path is a single absolute
  OS-mounted POSIX folder. The setup check lists the folder without opening media.
  An empty mount point can still be readable. Verify the expected Channels
  folder layout before opting in. See [Direct file setup](USERGUIDE.md#set-up-direct-file-for-recordings).
- Native SMB/NFS and other Kodi VFS URLs remain unsupported. The Kodi Python VFS
  API lacks a portable no-follow path walk and per-operation deadline. Future
  support would also need credential-safe handoff, reliable same-file checks and
  protocol-specific evidence for adjacent sidecars.

## 0.3.1 ALPHA acceptance

Kodi 21 Omega is the only supported distribution lane. Managed native tests
covered representative navigation at 720p. The reference is Kodi 21.3 with
the default Estuary skin. Other Kodi versions and skins are not qualified.
Qualification remains **PARTIAL**.

- Recording playback can intermittently stall on Kodi's loading spinner.
  Decoded full-screen playback, background browsing and Stop were observed on
  retained-recording checkpoints. Synthetic HLS seek and Stop passed in 0.2.1 testing. Audible output and
  seeking on real Channels streams remain unqualified.
- Live confirmation was tested and declined. Actual live playback and tuner
  release were observed for one bounded PBS reception test on the secondary DVR.
  General channel/source coverage and compact Now Playing controls remain incomplete. [Playback #17](https://github.com/kcook98765/script.channelsdvr.hub/issues/17)
- Some recording totals and storage statistics can be Unknown. A reported
  tuner count or idle activity cannot establish free tuner capacity. Dashboard
  cards no longer clipped in the 720p fixture; other skins and viewports
  were not qualified. [Statistics #6](https://github.com/kcook98765/script.channelsdvr.hub/issues/6) · [Clipping #9](https://github.com/kcook98765/script.channelsdvr.hub/issues/9)
- Native switching between two admitted DVRs and some interruption and recovery
  scenarios remain outside the observed coverage. Search uses
  bounded loaded listings and discloses partial coverage.

Testing against a secondary DVR is recommended where practical. This is an
independent integration. Use only an authorized DVR and permitted content.
Provider permission and content authorization for all operations remain
unverified. [Channels terms](https://getchannels.com/tos/) · [Server API](https://getchannels.com/docs/server-api/introduction/)

The playback diagnostic can observe a Hub handoff item when Kodi returns its
per-attempt property alongside an exact video locator. The observation is
passive. Matrix lacks playing-item readback and reports only an exact recording
locator match. Saving the last-played live channel requires the handoff item.
Compact Now Playing controls remain unavailable. Native HLS retention of the
property, audio, seek and tuner release need separate qualification.

## Backend compatibility and data

The backend version floor admits valid builds `2026.08.07.0346` or newer. It is not
a universal future-API compatibility guarantee. Changes to response shapes or
behavior can still cause guarded operations to refuse or require investigation.

Loaded data is bounded and may be stale or incomplete. Dashboard server-reported
totals, loaded listing counts, zero and Unknown have different meanings. Preview
matches do not guarantee future recording coverage. Reported tuners and empty
activity lists do not prove future free capacity or exclusive use of a source.

## Feature boundaries

- Hub is not a native PVR replacement or a DVR administration/update tool.
- The new timed recording and scoped Pass workflows were tested on DVR build
  `2026.10.24.0621`. Calendar and Pass readback were checked without letting new
  test jobs record. Some other backend builds can browse but cannot use these
  actions. Existing passes require explicit adoption before supported editing.
- Broad Advanced match rules, Team discovery outside the connected guide,
  retention editing and completed-recording deletion are unavailable. A preview
  match count is not proof that all future recordings will be made.
- DVR watched/resume synchronization is not provided.
- Playback requires an explicit action and fresh eligibility checks. Guide
  OK focuses the lower pane. **Watch** adds a No-first review when **Show
  developer tools** is enabled.
  There is no autoplay, and Guide exit does not automatically stop playback.
- Native Kodi handles artwork and media. The client does not guarantee artwork
  delivery, formats, cache behavior, audio, seeking or playback on every platform.

## Storage, ownership and uncertain outcomes

Standard-library SQLite uses Hub's own Kodi profile and inherits its privacy.
There is no additional OS ACL guarantee or universal physical-durability claim.
Unsupported or unsafe storage may disable writes.

Read visibility is not write ownership. Confirmations, explicit adoption and
operation history constrain supported mutations. Timeouts or ambiguous responses
can leave an uncertain outcome; they are not permission to retry blindly. Preserve
the history and reconcile before further writes.

Hub does not automatically discover, copy or migrate the old EPG profile. Separate
profiles do not make concurrent writers safe. Reconcile unresolved old operations
and establish an exclusive writer first; see [Identity](IDENTITY.md).

The public offline runner covers a subset of the regressions. Source and static
checks complement the scoped native evidence. See [Development](DEVELOPMENT.md).
