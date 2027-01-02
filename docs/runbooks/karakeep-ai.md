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
- `CRAWLER_NUM_WORKERS` is 1 (also Karakeep's default). Karakeep runs two independent crawler queues, each with this many workers, so there are 2 crawl slots in total. `CRAWLER_JOB_TIMEOUT_SEC` is left at its default.
- `CRAWLER_PARSER_MEM_LIMIT_MB` is 2048 (Karakeep's default is 512). A large archive (about 19 MB) made the parse subprocess exit with `Parse subprocess OOM killed`.
- Memory: each crawl slot can run its own parser subprocess with a 2048 MB heap. 2 slots x 2 GiB is 4 GiB before the main process, so the container limit is 6Gi (was 4Gi); the request stays 768Mi. Keep slots x `CRAWLER_PARSER_MEM_LIMIT_MB` under the limit when changing either. If the pod is OOM-killed, lower `CRAWLER_PARSER_MEM_LIMIT_MB` or raise the limit.
- `CRAWLER_FULL_PAGE_ARCHIVE` stays `"false"` (the default): automatic HTML archiving adds a full copy of every page (up to 100 MB each), which does not fit the 5 GiB Karakeep volume shared with the database and Meilisearch. Archive single pages by hand in the UI when needed.
- `CRAWLER_ENABLE_AUTOCONSENT: "true"` opts out of cookie consent dialogs during crawls; it is Karakeep's default, set explicitly so it stays on.

- Embeddings: `EMBEDDING_TEXT_MODEL: nomic-embed-text`, `EMBEDDING_DIMENSIONS: "768"` (Karakeep's default is 1536, which does not match this model) and `EMBEDDING_ENABLE_AUTO_INDEXING: "true"` (Karakeep only enables it by default with OpenAI). Without `EMBEDDING_TEXT_MODEL` Karakeep asks Ollama for `text-embedding-3-small`, which fails with thousands of `model not found` errors. `EMBEDDING_TEXT_MODEL_DIMENSION_OVERRIDE` is not needed: nomic natively returns 768.
- `CRAWLER_STORE_PDF: "true"` stores a PDF snapshot of each crawl. No backfill is scheduled, so existing bookmarks get no PDF until they are recrawled; any later recrawl of an existing bookmark applies the setting too. It raises disk use.
- `MAX_ASSET_SIZE_MB` is 100 (default 50), because archives of 59 and 75 MB were rejected.

## Re-indexing embeddings

Bookmarks saved before embeddings were enabled have no vectors. `EMBEDDING_ENABLE_AUTO_INDEXING` only embeds new bookmarks as they are processed (links after their crawl, notes and files when added). Enabling it does not touch existing bookmarks. They stay without vectors until they are recrawled with inference or regenerated. These recrawl paths skip the embedding job and add no vectors:

- the Recrawl All Links (Without Inference) button in Admin > Background jobs;
- the CLI `karakeep admin jobs recrawl-links` without `--run-inference`;
- the API trigger `POST /admin/jobs/trigger/recrawl`, unless the request sets `runInference`.

A recrawl with inference also re-runs AI tagging. Regenerate Embeddings does not.

To embed every bookmark, in the Karakeep web UI go to Admin > Background jobs, find the Embedding Jobs section and click **Regenerate Embeddings for All Bookmarks**. Do not use Reindex All Bookmarks: it only rebuilds the Meilisearch text index and creates no vectors. Run Regenerate Embeddings for All Bookmarks again after changing `EMBEDDING_TEXT_MODEL` or `EMBEDDING_DIMENSIONS` (a different dimension needs a full re-index).

## Sites behind Cloudflare

Client-side crawling is not used in this setup: every bookmark is crawled server-side by the in-cluster browser (`karakeep-chrome`), and the Karakeep extension keeps its default of sending only the URL. The one exception is the opt-in below, set per browser in the extension options.

Pages behind a Cloudflare challenge cannot be crawled by the in-cluster browser. Save them from your own browser with the Karakeep extension. By default the extension sends only the URL, so the server crawler hits the same challenge. In the extension options enable Client-side crawling, grant the host access the browser asks for, and save from the active tab: the extension then uploads the page content from your session. This path skips server-side PDF generation. FlareSolverr in the downloads namespace does not solve this for Karakeep.

## Regenerating tags

In the Karakeep web UI go to Admin > Background jobs and regenerate the AI tags. Run it after changing the model or the output schema.

## Alerts

- `KarakeepArchiveDiscarded` (warning) fires when Karakeep logs `Discarding page archive`: a page archive was larger than `CRAWLER_FULL_PAGE_ARCHIVE_MAX_SIZE_MB` and was saved without an offline copy. To keep larger pages, raise the limit, or accept the loss for that page.
- `KarakeepArchiveDiscarded` is not active yet: it stays silent until `CRAWLER_FULL_PAGE_ARCHIVE_MAX_SIZE_MB` is set in the karakeep `env` of the HelmRelease (default 0, check off).
- `KarakeepCrawlerOOM` (warning) fires on `Parse subprocess OOM killed`. Fix: follow the memory rule in Settings (crawl slots x `CRAWLER_PARSER_MEM_LIMIT_MB` plus the main process stay under the container limit), and raise the container limit if you raise the heap. The generic `AppLogOutOfMemory` always ignores `Parse subprocess OOM killed` and mutes Karakeep's other OOM lines (V8's `JavaScript heap out of memory` from the parser included) only while a parser OOM is logged within 15 minutes. A lone heap OOM in the web or workers process still raises `AppLogOutOfMemory`; s6 restarts it inside the container, so the restart count does not move.
