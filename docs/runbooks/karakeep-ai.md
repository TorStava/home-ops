# Karakeep AI tagging

Karakeep tags bookmarks through the in-cluster Ollama, using the `gemma3:12b` model for both text and images. Embeddings are not enabled yet.

## Prerequisite

The model must already be pulled into Ollama. Karakeep does not pull it, and tagging jobs fail until it exists.

## Settings (in the Karakeep HelmRelease)

- `INFERENCE_OUTPUT_SCHEMA: structured` asks for structured output. If tags come back empty, set it to `json` and let Flux reconcile.
- `OLLAMA_KEEP_ALIVE` needs a unit. Use `-1m` to keep the model loaded; a bare `-1` is rejected.
- `CRAWLER_NUM_WORKERS` is 1 (Karakeep's default) and `CRAWLER_JOB_TIMEOUT_SEC` is left at its default. Both were raised for the one-off import from Linkwarden, which Karakeep replaced.
- `CRAWLER_PARSER_MEM_LIMIT_MB` is 2048 (Karakeep's default is 512). A large archive (about 19 MB) made the parse subprocess exit with `Parse subprocess OOM killed`; the container limit is 4Gi so the subprocess fits beside the main process.

## Regenerating tags

In the Karakeep web UI go to Admin > Background jobs and regenerate the AI tags. Run it after changing the model or the output schema.

## Alerts

- `KarakeepArchiveDiscarded` (warning) fires when Karakeep logs `Discarding page archive`: a page archive was larger than `CRAWLER_FULL_PAGE_ARCHIVE_MAX_SIZE_MB` and was saved without an offline copy. The HelmRelease does not set this variable, so Karakeep's default applies (0, no limit) and the alert cannot fire until you add it. To use a limit, add `CRAWLER_FULL_PAGE_ARCHIVE_MAX_SIZE_MB` to the karakeep `env` in the HelmRelease; to keep larger pages, raise it, or accept the loss for that page.
- `KarakeepCrawlerOOM` (warning) fires on `Parse subprocess OOM killed`. Fix: raise `CRAWLER_PARSER_MEM_LIMIT_MB` and keep the pod memory limit above it with room for the main process.
