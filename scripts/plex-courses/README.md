# plex-courses

Presents the video courses in `library/courses/video` (English ones in its
`English` subfolder) to Plex as a **TV Shows**
library, so lessons play in order with "next lesson", On Deck and per-course
progress. This replaces an "Other Videos" library, which sorts correctly but
plays every file as a separate movie.

| Course tree      | Plex     |
|------------------|----------|
| course folder    | show     |
| section folder   | season   |
| lesson file      | episode  |

The order comes from a natural sort, so `2.` comes before `10.`. A one-video
folder whose siblings are also one-video folders is a lesson, not a section.

**The originals are never touched.** `apply` builds two mirrors,
`library/_plex/courses-video` (everything but `English`) and
`library/_plex/courses-english`, out of hardlinks, so they use no extra space
and must be on the same dataset as the courses.

Mirror files use bare names: `<Course>/Season 04/s04e12.mp4`. Lesson names
caused three problems when they were in the filename:

- Dates in course names ("Updated 6-2022") turned into episode numbers.
- Plex silently skips files named like "…Sample…".
- Plex also skipped files ending in "-Video1".

Titles come from the metadata files instead:

- `tvshow.nfo` and one `.nfo` per lesson give the course and lesson titles
  for the *Plex NFO Series* agent.
- `.plexmatch` pins the title and the sNNeNN numbering.

Subtitles (`.srt`/`.vtt`) are linked next to their lesson.

`.ts` files count as lessons only when they are MPEG-TS (first byte `0x47`).
Programming courses also ship TypeScript sources (`*.d.ts` etc.), which once
showed up as unplayable episodes named "global.d".

**Show posters.** The NFO agent never fetches artwork, so a show without a
local `poster.*` is a blank tile. `apply` links a cover image from the course
root (`poster|cover|folder|show.jpg|png`) as `poster.<ext>`. That covered 23
of 648 courses on 11 Oct 2026. `posters` makes a `poster.jpg` for every other
show: a lesson frame over a blurred copy, with the course title. If no lesson
in the first three decodes, it makes a title card. `apply --prune` keeps
those generated posters. A cover added to the course later replaces one.

`posters` also writes `fanart.jpg`, the same frame at 1920×1080, which Plex
shows as the course page background. Shows whose lessons don't decode get
none. Show tiles stay portrait: a TV Shows library always uses 2:3 posters,
and only "Other Videos" libraries use landscape tiles (rejected: no play-next).

## Nightly job

`kubernetes/apps/downloads/plex-courses` runs everything at 04:00 as a
CronJob. It runs `apply --prune` for both mirrors (the first with
`--exclude English`), then `posters --plex` for each, which also has Plex
scan the library and force-refresh the shows that got new art. Both `apply`
steps run first, so a poster or Plex failure cannot leave a mirror pruned and
not rebuilt. Nothing needs
to be run by hand after adding a course.

- The script is mounted from this folder through a ConfigMap, so a change
  here ships with the next Flux sync.
- It uses python:alpine plus a static ffmpeg build (with DejaVu fonts)
  mounted as a Kubernetes image volume. That image is not tracked by
  Renovate.
- `library` is mounted over NFS, which squashes every client to `apps`
  (568). The job sets `umask 002` so `tor` can still run it by hand.
- The Plex token comes from the Bitwarden item `plex`.

## Run by hand (on mimir)

```sh
V=/mnt/tank/library/courses/video   # the dataset path on TrueNAS; the pod sees it as /mnt/library
python3 plex_courses.py plan  $V --exclude English --out /tmp/plan-lang     # dry run, language mirror
python3 plex_courses.py plan  $V/English --out /tmp/plan-english            # dry run, English mirror
python3 plex_courses.py apply $V /mnt/tank/library/_plex/courses-video --prune --genre Language --exclude English
python3 plex_courses.py apply $V/English /mnt/tank/library/_plex/courses-english --prune
python3 plex_courses.py apply ... --only 'SOLIDWORKS'   # pilot a few courses (no --prune)
```

`apply` creates `.plex-courses-mirror` once in a new or empty DEST. Older
mirrors with `.plex-courses-manifest.tsv` get the marker on their next run.
An existing marker can be read-only. Before writing anything, `apply` checks
that each of these files, if present, is a regular file and rejects symlinks.
The manifest must have only one hardlink because full runs rewrite it in place.

With or without `--prune`, `apply` refuses a non-empty DEST that has neither
file. To adopt a folder explicitly, run `touch DEST/.plex-courses-mirror`
only after checking that the entire folder is disposable. **`apply --prune`
can delete every file in DEST that the plan does not keep.**

Re-run both `apply --prune` commands after adding, renaming or removing courses. It is
idempotent and only ever deletes inside the mirror.

Then make posters and fanart for new courses. TrueNAS has no ffmpeg, so run this on a
machine that has it; it reads and writes the mirror over ssh/sftp:

```sh
PLEX_TOKEN=$(cat ~/.config/secrets/plex.token) python3 plex_courses.py posters \
  /mnt/tank/library/_plex/courses-video --host mimir --plex http://192.168.1.21:32400   # --force remakes all
```

Run it once per mirror (`courses-video`, `courses-english`).

A plain Plex scan picks up art only for shows it creates. Shows that get new
art later need a forced refresh, which `--plex` does for exactly those shows.

## Plex library

- Type **TV Shows**, scanner **Plex TV Series**, agent **Plex NFO Series**,
  advanced setting **Use season titles** on
- Folders, one per mirror, both added to the same Courses library (the
  nightly CronJob builds them in the `library` dataset):
  - `_plex/courses-video`: language courses, genre `Language`. The run passes
    `--exclude English`, so the English courses never appear here.
  - `_plex/courses-english`: the courses under `courses/video/English`, with
    their own subject folders as genre.
  The Plex app must mount the `library` dataset so both paths exist.
  `apply --exclude DIR` (repeatable) leaves a folder under SRC out; with
  `--prune` its shows are removed from DEST on the next run. The path may be
  written `English`, `./English` or `English/`; one that leaves SRC (`..`) is
  an error. If a show name passes to another course once a folder is excluded,
  its old poster and fanart are dropped and made again by `posters`.
- After the first run with these paths, remove the old Plex library folder
  (the former `tutorials-plex` mirror) from the Courses library in Plex, then
  empty the trash, so shows are not listed twice.

## Known limits

- Section names come from `<namedseason>` in `tvshow.nfo`. They show only
  with the library's advanced setting **Use season titles** on (tested on
  PMS 1.43.4). `season.nfo` is not read.
- `review.tsv` flags courses whose order can't be fully derived from names,
  so check those by hand:
  - `duplicate-lesson-numbers`
  - `mixed-numbered-and-unnumbered`
  - `unnumbered-section-folders`
  - `unnumbered-lesson-folders`
- 0-byte source files (failed downloads; 157 found on 10 Oct 2026) are
  linked, but Plex ignores them.
- Plex's legacy plugin/agent system is being retired, so this deliberately
  uses no plugin.
