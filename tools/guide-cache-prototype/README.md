# Experimental multi-day SQLite guide cache
Development only. This folder is not installed by Kodi and has no registry or
service hook. It cannot authorize playback or DVR changes.

Run from the repository root:
```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD/script.channelsdvr.hub/resources/lib:$PWD/tests" \
  python3 -m unittest discover -s tools/guide-cache-prototype -q
```

The in-memory runtime candidate initially reads two hours, stages up to 24
hours in the background, and refreshes daily while Hub is open. This proof of
concept covers the next step: collect normalized wider ranges into a private
file, query only the visible interval, and search the wider dataset without
loading it into memory. It preserves the prior file on an incomplete response,
cancelled fill, or failed identity bookend. Quote-and-bind search; optional
SQLite FTS5 trigram with portable substring fallback. A 21-day, 201,600-row
synthetic run on MS-A2 used 85.1 MiB with FTS and 45.7 MiB without. The same
synthetic query took 1 ms with FTS and 25 ms without; viewport reads were under
1 ms in both cases. These are not Shield or Windows numbers.

Before activation: add a single owner, profile-scoped safe storage/access,
per-generation publication across open Windows handles, priority for UI loads,
live non-authoritative fallbacks, explicit coverage gaps and native acceptance.
Do not read or modify Kodi's own database and do not register a service until
its launch, refresh, resource and permission policy is tested and accepted.
