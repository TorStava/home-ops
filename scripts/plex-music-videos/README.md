# plex-music-videos

Mirrors single music videos into Plex with hardlinks. The operator guide (layout, Plex clicks, report,
override file, run-now command) is [docs/plex-music-videos.md](../../docs/plex-music-videos.md).

The nightly CronJob runs in `apply` mode. Set its HelmRelease's `MV_MODE` back to `dry-run` to return the
schedule to report-only mode. The script still defaults to `dry-run` when run directly without `--mode`.

```sh
plex_music_videos.py run --data /mnt/data --plex http://192.0.2.10:32400 --mode dry-run|pilot|apply
plex_music_videos.py posters --data /mnt/data --plex http://192.0.2.10:32400
```

`PLEX_TOKEN` comes from the environment (the job's secret). With `--tubearchivist URL` (or `TA_URL`) and `TA_TOKEN`,
the music videos of Tube Archivist are a second source; an API error refuses the whole run. Stdlib only; `posters` and the file helpers
come from `../plex-courses/plex_courses.py`, which the CronJob's ConfigMap mounts next to it.

- `SOURCES` lists the source folders and the function that reads artist, title and year from a file.
  Tube Archivist (`ta_collect`, `select_ta`, `parse_ta`) adds a `Source` per run holding only its selected videos.
- `run` always writes the report and creates the override file template; only `pilot` and `apply` link;
  only `apply` prunes. It refuses to run with an unreadable or empty source, no Plex tracks, a second run at the same time, or (for `apply`) a prune of more than 25 % of a mirror. A partial outage that drops only a few videos still prunes their links; originals are never touched.
- A link this tool made earlier (state file, `L` lines) that is missing while its source is the same file is a
  deletion in Plex: `apply` records it in `_plex/music-videos-hidden.tsv` and never links it again (guard:
  `--max-delete-share` / `MV_MAX_DELETE_SHARE`). See the operator guide.
- Tests: `scripts/tests/test_plex_music_videos.py`.
