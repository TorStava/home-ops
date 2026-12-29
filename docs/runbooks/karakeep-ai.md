# Karakeep AI tagging

Karakeep tags bookmarks through the in-cluster Ollama, using the `gemma3:12b` model for both text and images. Embeddings use `nomic-embed-text` on the same Ollama.

## Prerequisite

Both models must already be pulled into Ollama. Karakeep does not pull them, and jobs fail with `model not found` until they exist. Ollama's models live on its PVC, not in Git, so a rebuilt volume needs the pulls again:

```sh
kubectl -n self-hosted exec deploy/ollama -- ollama pull gemma3:12b
kubectl -n self-hosted exec deploy/ollama -- ollama pull nomic-embed-text
```

There is no `postStart` pull hook: the Ollama server is not up yet when the hook runs, the pull is large and a failing hook restarts the pod. Pull by hand once.

## Settings (in the Karakeep HelmRelease)

- `INFERENCE_OUTPUT_SCHEMA: structured` asks for structured output. If tags come back empty, set it to `json` and let Flux reconcile.
- `OLLAMA_KEEP_ALIVE` needs a unit. Use `-1m` to keep the model loaded; a bare `-1` is rejected.
- `CRAWLER_NUM_WORKERS` is 1 (Karakeep's default) and `CRAWLER_JOB_TIMEOUT_SEC` is left at its default. Both were raised for the one-off import from Linkwarden, which Karakeep replaced.
- `CRAWLER_PARSER_MEM_LIMIT_MB` is 2048 (Karakeep's default is 512). A large archive (about 19 MB) made the parse subprocess exit with `Parse subprocess OOM killed`; the container limit is 4Gi so the subprocess fits beside the main process.

- Embeddings: `EMBEDDING_TEXT_MODEL: nomic-embed-text`, `EMBEDDING_DIMENSIONS: "768"` (Karakeep's default is 1536, which does not match this model) and `EMBEDDING_ENABLE_AUTO_INDEXING: "true"` (Karakeep only enables it by default with OpenAI). Without `EMBEDDING_TEXT_MODEL` Karakeep asks Ollama for `text-embedding-3-small`, which fails with thousands of `model not found` errors. `EMBEDDING_TEXT_MODEL_DIMENSION_OVERRIDE` is not needed: nomic natively returns 768.
- `CRAWLER_STORE_PDF: "true"` stores a PDF snapshot of each crawled page. It applies to new bookmarks only; existing bookmarks are not re-crawled, so they get no PDF. It raises disk use.
- `MAX_ASSET_SIZE_MB` is 100 (default 50), because archives of 59 and 75 MB were rejected.

## Re-indexing embeddings

Bookmarks saved before embeddings were enabled have no vectors. In the Karakeep web UI go to Admin > Background jobs and start the embeddings re-index. Run it again after changing `EMBEDDING_TEXT_MODEL` or `EMBEDDING_DIMENSIONS` (a different dimension needs a full re-index).

## Sites behind Cloudflare

Pages behind a Cloudflare challenge cannot be crawled by the in-cluster browser. Save them from your own browser with the Karakeep extension, so the page content comes from your session. FlareSolverr in the downloads namespace does not solve this for Karakeep.

## Regenerating tags

In the Karakeep web UI go to Admin > Background jobs and regenerate the AI tags. Run it after changing the model or the output schema.
