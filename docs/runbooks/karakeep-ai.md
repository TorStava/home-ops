# Karakeep AI tagging

Karakeep tags bookmarks through the in-cluster Ollama, using the `gemma3:12b` model for both text and images. Embeddings are not enabled yet.

## Prerequisite

The model must already be pulled into Ollama. Karakeep does not pull it, and tagging jobs fail until it exists.

## Settings (in the Karakeep HelmRelease)

- `INFERENCE_OUTPUT_SCHEMA: structured` asks for structured output. If tags come back empty, set it to `json` and let Flux reconcile.
- `OLLAMA_KEEP_ALIVE` needs a unit. Use `-1m` to keep the model loaded; a bare `-1` is rejected.
- `CRAWLER_NUM_WORKERS` is 1 (Karakeep's default) and `CRAWLER_JOB_TIMEOUT_SEC` is left at its default. Both were raised for the one-off import from Linkwarden, which Karakeep replaced.

## Regenerating tags

In the Karakeep web UI go to Admin > Background jobs and regenerate the AI tags. Run it after changing the model or the output schema.
