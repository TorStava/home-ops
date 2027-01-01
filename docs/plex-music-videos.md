# Music videos for Plex

A nightly CronJob (`downloads/plex-music-videos`, script in `scripts/plex-music-videos`) hardlinks single music
videos into two folders on the data dataset. Originals are never touched, links cost no space.

| Folder | What Plex shows |
| --- | --- |
| `_plex/music-videos` | A TV Shows library: artist = show, release year = season (unknown year = season 9999), video = episode. Titles and season names come from `.nfo` files (Plex NFO Series agent, PMS 1.43.1+). |
| `_plex/music-videos-global` | Flat files `Artist - Title.ext`, named from the matching music-library track (its artist and title). Plex shows them under the artist's **Extras**. |

Sources are `music-videos/*` on the data dataset (concerts, films and disc rips are out of scope).
A video gets a global link only when its artist and title match a track in Plex's music library, and
then exactly one link, even if several albums carry the track. If two videos want the same name the first wins
and the other is listed in the report as a clash.

**Limit:** no video button appears on the song itself. Videos show under the artist's Extras only.

## Modes

`MV_MODE` in the HelmRelease is `dry-run` until the preview is approved.

- `dry-run`: writes the report only.
- `pilot`: links five videos by different artists (one with an unknown year).
- `apply`: links everything and prunes what is no longer planned.

Run now: `task kubernetes:plex-music-videos MODE=dry-run|pilot|apply`.

## Step 1: global folder (done by hand)

Tested on Plex 1.43.6 with a hand-made folder: flat `Artist - Title.mp4` files directly in the global folder
show under the artist's Extras. That test used `/mnt/data/music-videos-global-test`.

To move to the mirror: in Plex, edit the music library, open the music video (extras) local path setting and
replace the test path with `/mnt/data/_plex/music-videos-global`. Remove the test folder when done. Plex menu
wording may differ by version.

## Step 2: TV Shows view

Add a TV Shows library with folder `/mnt/data/_plex/music-videos`, agent **Plex NFO Series**, and scan it.
Artist posters are made by the job's `posters` step once the library exists.

## Report and overrides

`_plex/music-videos-report/` holds `summary.txt`, `proposed.tsv`, `matched.tsv`, `unmatched.tsv` and
`unparsed.tsv`. The override file (created as a template on the first run) has one rule per line:
`<source path glob>` then `artist=`, `title=`, `year=` or `skip`, separated by tabs. No commit is needed.

## Subtitles (`.srt`) in the mirror

`subgen` (`downloads/bazarr/subgen`) writes `.srt` files next to new videos. It is driven by Plex
(`PROCESS_ADDED_MEDIA`, `PLEX_QUEUE_*`) and reads media from the same data mount. Subgen has no setting to
exclude folders here, so the mirror folders cannot be excluded from this repo; a subtitle for a linked video
is created in the mirror, not beside the original. `apply` prunes every file outside the plan, so stray
`.srt` files in both mirror folders are removed on the next run (posters and fanart in the TV Shows mirror stay).
