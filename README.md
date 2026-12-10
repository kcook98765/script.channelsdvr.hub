# Channels DVR Hub for Kodi

**0.3.0 ALPHA · Kodi 21 Omega only · Unofficial Program add-on**

Channels DVR Hub connects Kodi to your existing Channels DVR. It provides a
Dashboard, a full-screen Guide, recording browsing, scheduling and pass
management, Search, and Settings. Managed Omega qualification was partial.
Use a secondary Channels DVR for testing where practical and check DVR changes
in the server before relying on them.

[Changelog](CHANGELOG.md) · [Known limitations](docs/LIMITATIONS.md) ·
[User guide](docs/USERGUIDE.md) · [Report a reproducible issue](https://github.com/kcook98765/script.channelsdvr.hub/issues)

**Kodi Forum:** [Project discussion](https://forum.kodi.tv/showthread.php?tid=389839) for community questions and feedback.

## Install or update from kcook-lab-repo

On Kodi 21 Omega, open **Settings → Add-ons → Install from repository →
kcook-lab-repo → Program add-ons → Channels DVR Hub**. Choose **Install** for a
new installation or check the add-on's **Update** menu for the catalog version. If Kodi still
shows an earlier version, open the repository's information screen and choose **Check for
updates**, then reopen the Hub entry.

If you need the repository installer, add
`https://kcook98765.github.io/kcook-lab-repo/` in **Settings → File manager →
Add source**. In **Settings → Add-ons → Install from zip file**, select the
source and install the current `repository.ai.kodi` ZIP. Kodi may prompt you to
review and enable **Unknown sources**. Launch Hub from **Add-ons → Program
add-ons** after installation. The distribution repository tracks which build
is available through the public catalog.

[Repository installer and instructions](https://github.com/kcook98765/kcook-lab-repo)

For the standalone 0.3.0 package, download the add-on ZIP from
[GitHub Releases](https://github.com/kcook98765/script.channelsdvr.hub/releases)
and use **Install from zip file**. Do not install GitHub’s automatic source archive.

## What's new in 0.3.0 Alpha

- A tidier Guide, clearer remote focus and Back behaviour, and a link to an exact
  local Kodi library match from Programme details.
- Seven themes with live previews, Purple for new profiles, and a configurable
  12-hour, 24-hour or Kodi regional clock.
- More programme details and recording thumbnails when the DVR supplies them,
  plus step-by-step read-only DVR health checks.
- Separate, off-by-default permissions for recording and Pass actions.
  Timed recordings and expanded Pass edits were qualified on DVR build
  `2026.10.24.0621`. Preview matches before saving and find teams by name using
  the connected guide. No retention or completed-recording deletion controls.

## Screenshots

Captured in Kodi 21.3 Omega at 1080p using fictional channels, programmes and
Passes. No personal DVR or library data is shown.

**Guide:** Remote focus, source names, and the focused programme's art and
details in the lower panel.

![Channels DVR Hub Guide with programme details](script.channelsdvr.hub/resources/screenshots/guide.png)

**Theme preview:** Move the highlight to preview a theme, then press OK to
save or Back to keep the current theme.

![Forest theme preview in Channels DVR Hub](script.channelsdvr.hub/resources/screenshots/theme-preview.png)

**DVR Passes:** Browse Series, Team and Advanced Passes and their status.
Changes require a separately enabled permission and confirmation.

![Channels DVR Hub DVR screen with example Passes](script.channelsdvr.hub/resources/screenshots/passes.png)

[See the Dashboard screenshot](script.channelsdvr.hub/resources/screenshots/dashboard.png).

## Configure your DVR

The DVR address starts blank. In Hub **Settings → Configure DVR address**, enter
an authorized DVR's numeric IP address and select **Connect**. HTTP port 8089 is
used when omitted. The backend version floor is `2026.08.07.0346`; future builds
may change response behavior. Use an authorized server and content with the
necessary subscriptions. Keep the DVR on your trusted network.

## Development and licensing

The release package is built from committed runtime files. Developers can use
`python3 -B tools/package.py` for a local Omega build and provenance. The GitHub
auto-generated source archive is for source inspection. See the [development
notes](docs/DEVELOPMENT.md), [profile identity](docs/IDENTITY.md), [material
origins](docs/MATERIALS.md), and [OpenCode distribution
integration](docs/OPENCODE-DISTRIBUTION.md).

Source is licensed under the [MIT license](LICENSE). This independent project
has no affiliation with or endorsement from Channels or Fancy Bits, LLC.
Provider authorization for all API operations and content rights remain
unverified. See [known limitations](docs/LIMITATIONS.md).

### Kodi Favourites shortcuts

In Hub, open **Settings → Add shortcut to Kodi Favourites** and choose
**Guide** or **Recordings**. The shortcut opens that screen directly from
Kodi Favourites. Back returns through the Hub Dashboard as usual. Choose
each shortcut separately. Selecting it again leaves it in place. Rename
or remove it from Kodi Favourites. Shortcuts belong to the current Kodi
profile and store no server address or credentials.

### Resume a recording from Channels

Select a recording and choose **More → Resume from Channels position**.
Hub rechecks the exact recording and uses the latest position reported by
Channels when that position is valid. If Channels has no usable position,
nothing starts. Choose **Play** to start from the beginning instead.
Hub does not send Kodi viewing progress or watched changes back to Channels.

### Guide remote navigation

The top bar stays visible across the Hub. **Home** opens the dashboard.
**Library** opens recordings. In the Guide, Left/Right changes time and
Up/Down changes channel. Press Up from the first channel to reach the top
bar, or Down from the last channel to reach Guide actions. Moving focus to
either bar doesn't change the selected programme. From deeper in the Guide,
choose **More → Go to top tabs** to move focus there without scrolling the
lineup. Press Down to return to the same programme. Back returns to Home.

The reserved panel below the grid shows the focused programme's airtime,
episode, summary, poster and ratings when Channels supplies them. The
content rating is not an audience score. Missing art or ratings are left
blank rather than reused from another programme. No separate ratings
account is required.

### Inspect sources and channels

Choose **Sources & channels** in **Settings** or from the connected Guide's
**More** menu. The Hub lists channels from its current or retained Guide
snapshot by the source name reported by Channels, with Guide station mapping
status. If no clear name is available, Hub uses a label like **Source 1**.
Long lineups let you choose a numbered range of channels. Back returns one
level at a time and keeps your place. DVR-hidden channels count toward the reported total but are not listed. This
view does not scan tuners or alter the DVR. The Guide also shows channel logos
when Channels supplies artwork Kodi can load. The channel number and name
remain visible without a logo. To maintain the server lineup,
use **Settings → Sources** in your Channels DVR web admin.
