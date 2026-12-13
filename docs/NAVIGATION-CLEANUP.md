# Hub navigation cleanup

Dashboard keeps status cards and the relevant setup or statistics controls. The
six primary tabs are Dashboard, Guide, Library, DVR, Search and Settings.
Guide’s **…** holds **Now**, **Date and time**, **Guide source**, **Collection**,
**Search programmes** and **Go to top tabs** as available. The programme pane
still owns Watch, Record and Info. Kodi’s Context menu reaches the timed
recording and programme pass tools.

## Settings tile order

| Group, left to right | Tiles, in reading order |
| --- | --- |
| Sources & Channels | Guide source, Collection, Channel preferences, Source labels, Source details |
| Appearance & Defaults | Hub theme, Startup view, Library layout, Scheduled layout, Passes layout, Kodi shortcuts |
| Add-on preferences | Opens Kodi’s native add-on settings directly |
| Connection | DVR address, Connect, Connection status, Disconnect |
| Maintenance | Refresh listings, Pass status, Recording status, DVR health check, Diagnostics, Operation storage, Try pass editor, Developer tools when enabled |

Guide and source choices come first, followed by everyday appearance and
startup preferences. Connection comes next, with infrequent refresh, recovery
and diagnostics tools last. Developer demo changes stay in Maintenance. The
Guide is available from its primary tab after demo listings are enabled.

## Expected Back landings

| Starting point | Back landing |
| --- | --- |
| Guide pane | Guide grid on the same airing. The next Back goes to the Guide tab in the Hub bar. |
| Shared Search opened from Guide, Library or DVR | The invoking Guide pane or grid, Library row and page, or DVR tab and row. The invoking control regains focus when available. |
| A Search result revealed in Guide or DVR | The original query, category, result selection and focus. Guide goes through its tab bar first. |
| Library show or season | Its selected parent row and page. |
| Settings tool | Its tile. The next Back returns to the selected group tile, then to the Settings tab on Dashboard. |
| Pass Editor or selected-row review | The invoking Passes action and row. |

DVR lists Scheduled and Passes. Create pass and Edit pass open the existing
editor workflows with the existing permission, ownership and confirmation
checks. Pass actions depend on a fresh review of the selected rule. Scheduled
shows Cancel Rec. for an eligible Hub-owned job whose verified ID and start
match the selected row. Maintenance’s Recording status can recheck ownership
after reopening the Hub. Cancelling then requires a fresh status check and
default-No confirmation. No skip action is offered.

## Verification

- The offline suite passed **891 tests** with zero failures, errors, skips
  or blocked operations. Fake-GUI coverage includes Guide Back, contextual
  Search and reveal Back, page restoration, Settings tools and permissions,
  and selected-row recording and pass review.
- Native, disposable Kodi 21.3 on MS-A2 with synthetic Channels listings:
  Guide pane Back restored the same airing, and the next Back restored the
  Guide tab; opening Search from the Guide and going Back restored that
  airing as well. A separate Guide reveal returned to the exact search query.
  Library Search Back restored the selected movie, Movies tab and Search
  button. Scheduled Search revealed a different job, then Back restored
  the same query, result and focus, and a second Back restored the original
  Scheduled row. Pass Editor Back restored Create focus; direct Edit was
  also exercised on one pass created only in the synthetic fixture, with no
  edit sent when backing out.
- Settings Back from the theme picker restored its tile, then the Appearance
  & Defaults group tile, then Dashboard with Settings focused. Both group
  names and focus were visually checked at 720p after widening the text area.
  The actual Shield and production DVR were not used for these checks.
- The [repeatable Guide and Library click-through driver](../tools/test_kodi_navigation.py)
  is intended for a copy of the synthetic template's `launch.sh`; it verifies
  that Kodi points at the container-local fixture before using Kodi RPC.
