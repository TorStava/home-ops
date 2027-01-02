# Music videos for Plex

A nightly CronJob (`downloads/plex-music-videos`, script in `scripts/plex-music-videos`) hardlinks single music
videos into two folders on the data dataset. Originals are never touched, links cost no space.

| Folder | What Plex shows |
| --- | --- |
| `_plex/music-videos` | A TV Shows library: artist = show, release year = season (unknown year = season 9999), video = episode. Titles and season names come from `.nfo` files (Plex NFO Series agent, PMS 1.43.1+). |
| `_plex/music-videos-global` | Flat files `Artist - Title.ext`, named after the real performer (see below). Plex shows them under the artist's **Extras**. |

Sources are Tube Archivist's music videos (see below) and the two folders `music-videos/Music Video Collection` and `music-videos/Music Video Collection 2` on the data
dataset (other folders under `music-videos`, such as concerts, films and disc rips, are out of scope).
A video gets a global link only when its artist and title match a track in Plex's music library, and
then exactly one link, even if several albums carry the track.
The name uses the performer, never another album artist: a matching track whose album artist is the performer wins.
If no track has the performer as album artist, the link is named after the performer's own artist page in the music
library (Plex attaches it there). With neither (a duet or a compilation track with no artist page for the performer),
or when the video's own artist is a compilation name such as "Various Artists", there is no global link. Such videos stay in
`matched.tsv` (column `global_link`: `none: <reason>`) and are counted as `no global link` in `summary.txt`.
Name parsing also reads `Artist-Title` (one hyphen without spaces, or with a space on one side only) when it is not
ambiguous. Both shapes are only a guess, so they are kept only when the left side is an artist Plex knows (a track or
artist page); otherwise the file goes to `unparsed.tsv` ("hyphen split is a guess, artist not in Plex"), e.g. `Olivia Newton-John Physical`
(add an override). `Jay-Z Song`, `A-Ha Song` and `Abba-Waterloo` stay unparsed (use an override). Release junk
(`DD5.1`, `1440x1080i`, `~iLL~`, unclosed brackets) is cut from titles. A square-bracket tag such as `[Live]` is dropped too, so a live version needs an override. If two videos want the same name the first wins
and the other is listed in the report as a clash.

## Tube Archivist videos

Tube Archivist (TA) is a second source: its music videos are hardlinked like the folder sources, and all behaviour
below applies to them too (overrides, global links, hidden videos, prune and deletion guards). TA's files
(`youtube/<channel id>/<video id>.mp4` on the data dataset) are never modified or deleted.

**Which videos.** The job asks TA's HTTP API (in-cluster URL in `TA_URL`, token `TA_TOKEN` from the same store item and
property the homepage uses for its TA token). A TA video is a music video when any of these is true:

- its channel is listed in `_plex/music-videos-tubearchivist.txt` (created as a template on the first run);
- it is in a playlist whose name is listed there, or starts with `MV:`;
- it is in the TA **custom** playlist `Music videos`.

The custom playlist `Not music` always excludes. The YouTube category `Music` never includes by itself: such
videos are only listed as suggestions in the report (`suggestions.tsv`: video id, channel, title). The list file has one
entry per line, `channel: <channel id or name>` or `playlist: <name>`; `#` starts a comment; names ignore case (`Music Videos`, `MUSIC VIDEOS` and `mv:` all match; several playlists of one name all count).

**Artist, title, year.** From the YouTube title: `Artist - Title`, with `(Official Video)`, `[HD]`, `| Official Music Video`
and similar cut away. The channel name is the artist only where that is safe: an auto-generated `<Artist> - Topic` channel
(its titles are bare track names), or a `<Artist> VEVO` channel with a space before `VEVO` (or an artist Plex knows)
when the title has no `Artist - `. Any other video that does not read as `Artist - Title` goes to `unparsed.tsv` with its
YouTube title in the reason; add an override for its path (`youtube/<channel id>/<video id>.mp4`), which works like for the
folders. The year comes from the title (`(1984)`, a trailing year) or is unknown (season 9999); the upload date is never used.

**If TA does not answer** (unreachable, HTTP error, bad reply, token missing, a selected video record without the fields
the job needs, no channels and no playlists at all, a selection whose files are all missing on disk, or, when the state
already holds TA links, a selection under a quarter of those links, or no listed channel found while the selection is
smaller than the links), the **whole run refuses** before changing anything, for every mode, and the job fails. It does not carry on
with the other sources: the mirror is built from all sources together, so a run without the TA videos would prune their
links and `.nfo` files. The next nightly run tries again. An empty selection is normal and does not fail. A selected video whose
file is missing is skipped and listed in the report; a whole-mirror loss is caught by the prune guard. A listed channel TA
does not have is only a note in the report while the selection is not smaller. When you really shrank the selection (emptied
or renamed an `MV:` playlist, narrowed the list file, deleted videos in TA), accept it once with `PRUNE_SHARE=1`
(`--max-prune-share 1`, `MV_MAX_PRUNE_SHARE=1`); the refusal message names it.

To run without TA, remove `TA_URL` from the HelmRelease; the TA links are then pruned by the next `apply` (within the prune
guard: run once with `PRUNE_SHARE=1` if they are more than 25 % of a mirror).

**Limit:** no video button appears on the song itself. Videos show under the artist's Extras only.

## Modes

The nightly CronJob uses `MV_MODE: apply` in the HelmRelease. Tor approved the preview on 2027-01-01,
and the first manual apply succeeded that day. To switch the schedule back to report-only mode, set
`MV_MODE: dry-run` in `kubernetes/apps/downloads/plex-music-videos/app/helmrelease.yaml` and let Flux
reconcile the change. Existing links stay in place.

- `dry-run`: writes the report only.
- `pilot`: links five videos by different artists (one with an unknown year).
- `apply`: links everything and prunes what is no longer planned.

Safety checks (nothing is changed when one fails): an unreadable source folder, a source with no videos (for
example an unmounted child dataset), a source on another filesystem than the mirror, or a second run at the same
time (lock file `_plex/.music-videos.lock`, which also covers a manual Job overlapping the nightly run) stops the run.
`apply` also refuses a prune that would remove more than 25 % of a mirror's files (`--max-prune-share`); after you
have checked why so much is going, run once with `task kubernetes:plex-music-videos MODE=apply PRUNE_SHARE=1`
(the task sets `MV_MAX_PRUNE_SHARE` on that one Job; the script flag is `--max-prune-share`). Only video files count, so subgen's `.srt` files never trip it. These checks catch a whole source or a big
part of it going missing; a few videos missing from a partly failing source are pruned like any deleted video.

## Deleting a video in Plex

Plex gets write access to `_plex` only, so deleting a video in Plex removes just the mirror hardlink; the source
file is never deleted, renamed or modified. The next `apply` sees that a link it made earlier (recorded in the state
file) is gone while its source is unchanged, and remembers the video as deleted instead of linking it again:

- Deleted from the TV Shows view (`_plex/music-videos`): the video is hidden from both folders.
- Deleted only from the global folder: only the global link stays away; the TV Shows link stays.
- The list is `_plex/music-videos-hidden.tsv`, next to the overrides file. One line per video:
  `all` or `global`, a TAB, the source path, a TAB, a note. **Delete a line to bring the video back** on the next
  run (same episode number). The report (`summary.txt`) counts and lists the hidden videos.
- Episode numbers of hidden videos stay taken and are never given to another video.
- Plex removing a sidecar `.nfo` alone is not a deletion: the file is written again. A video Plex removed, with or
  without its `.nfo`, season folder or artist folder, counts as deleted; a leftover `.nfo` of a hidden video is pruned.
- `dry-run` and `pilot` only report what would be hidden; only `apply` records. A video deleted in Plex is not
  relinked by `pilot` either.

A link is never taken as deleted when the tool itself removed or moved it (prune, artist folder rename, changed
override or name parsing: the planned target then differs), when its source was replaced (other inode) or renamed,
when the mirror folder is missing, has no marker or holds no video (it is rebuilt as before), or when an earlier
run did not finish (`_plex/.music-videos.running` is left behind by a crash or a refused apply; a run that finds it records nothing;
only a full `apply` removes it at its end, a `pilot` leaves it, because only `apply` refreshes the recorded links). Videos deleted in Plex since the last full `apply`
are not recorded then: the run links them again, so they come back and must be deleted again. An unreadable folder stops the run.

**Guard:** if more than 10 % of a mirror's recorded links (and more than 5) are gone at once, `apply` records
nothing, changes nothing and fails with the list's first examples. That is a sign of a wrong mount or a bulk
delete by mistake. A whole artist in a mirror of up to 40 links is allowed. If the deletion was intended, run once with
`task kubernetes:plex-music-videos MODE=apply DELETE_SHARE=1` (sets `MV_MAX_DELETE_SHARE` on that Job; the script
flag is `--max-delete-share`). The first `apply` after this feature records the baseline only.

Run now: `task kubernetes:plex-music-videos MODE=dry-run|pilot|apply` (defaults to `dry-run` for a manual run).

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

`_plex/music-videos-report/` holds `summary.txt`, `proposed.tsv`, `matched.tsv`, `unmatched.tsv`,
`unparsed.tsv` and, with Tube Archivist, `suggestions.tsv`. The override file (created as a template on the first run) has one rule per line:
`<source path glob>` then `artist=`, `title=`, `year=` or `skip`, separated by tabs. No commit is needed.

Artist names: the folder and the show title come from the artist's name, fixed the first time the artist is seen
(`AC/DC` is the show title, the folder is `AC-DC`). An `artist=` override replaces that name for the artist,
even after a pilot: the next `pilot` or `apply` renames the folder and rewrites `tvshow.nfo`.

## Subgen load on a full `apply`

The live subgen config has `PROCESS_ADDED_MEDIA`, `PLEX_QUEUE_SERIES`/`PLEX_QUEUE_SEASON` and `PROCESS_MEDIA_ON_PLAY`
set, and runs Whisper on CPU. A full rebuild adds every video to Plex at once, so subgen may queue a
transcription of the whole mirror, and the nightly prune deletes the `.srt` files so a later play transcribes again.
Choose before a full rebuild: set `PROCESS_ADDED_MEDIA` to false in the bazarr/subgen config for that apply (and
restore it after), or accept the load knowingly. This repo does not change the subgen config.

## Subtitles (`.srt`) in the mirror

`subgen` (`downloads/bazarr/subgen`) writes `.srt` files next to new videos. It is driven by Plex
(`PROCESS_ADDED_MEDIA`, `PLEX_QUEUE_*`) and reads media from the same data mount. Subgen has no setting to
exclude folders here, so the mirror folders cannot be excluded from this repo; a subtitle for a linked video
is created in the mirror, not beside the original. `apply` prunes every file outside the plan, so stray
`.srt` files in both mirror folders are removed on the next run (posters and fanart in the TV Shows mirror stay).
