# Linkwarden AI tagging

Linkwarden adds tags to saved links on its own (no approval step) using the in-cluster Ollama (`ollama` in `self-hosted`, port 11434), so no link content leaves the cluster. The Linkwarden `HelmRelease` sets `NEXT_PUBLIC_OLLAMA_ENDPOINT_URL` and `OLLAMA_MODEL` (`gemma3:12b`).

- Tagging is switched on in Linkwarden's settings, not in Git.
- A different model needs `ollama pull <model>` in the Ollama pod first, then a change to `OLLAMA_MODEL`.
- Ollama keeps a loaded model in RAM (`OLLAMA_KEEP_ALIVE: -1`). The 12b model takes about 8 GB; the node has far more free. Inference runs on CPU only, so the first tags can take a while.

## Prompts, search and limits

- `AI_GENERATE_TAGS_PROMPT`, `AI_EXISTING_TAGS_PROMPT` and `AI_PREDEFINED_TAGS_PROMPT` are set in the `HelmRelease` (Linkwarden v2.17.0 reads them; v2.16.3 does not). All three require the model to output only a JSON array of strings (`["tag1","tag2"]`, `[]` for no match): the parser needs JSON, and a failed attempt is still marked done, so the link is not retried. The existing-tags and predefined-tags prompts require exact, case-sensitive matches from the supplied list; any other tag is discarded. `{{text}}` and `{{tags}}` are Linkwarden placeholders, escaped in the manifest so Helm leaves them alone. `TEXT_CONTENT_LIMIT` is not set: it would truncate the stored searchable text, not only the text sent to the model.
- Search runs on its own Meilisearch (`linkwarden-meilisearch`, port 7700, own `linkwarden-meilisearch` PVC, not backed up: the index is rebuilt from the database). `MEILI_MASTER_KEY` is a field of the Linkwarden item in the secret store, read by both pods through the `linkwarden` ExternalSecret.
- `DISABLE_NEW_SSO_USERS` stops a first SSO login from creating an account. The app container has a 512Mi request and a 2Gi memory limit.

## Reindexing

The indexer skips links whose `Link.indexVersion` is current, so two cases need a manual reset. Run SQL in the Linkwarden Postgres pod (`psql` against the Linkwarden database); `kubectl` needs the cluster context.

- **AI tags are not searchable after tagging.** Tags added after a link was indexed do not change `indexVersion`, so search misses them until the link is reindexed. Targeted workaround: `UPDATE "Link" SET "indexVersion" = NULL WHERE id IN (<ids>);` for the affected links (or add `AND "createdAt" > now() - interval '1 day'` for recent ones). The indexer picks them up on its next run.
- **Meilisearch PVC lost or recreated, or the first deploy on existing links.** The index is empty but the rows still hold the current version, so nothing is rebuilt. Reset all: `UPDATE "Link" SET "indexVersion" = NULL;`. Then compare the counts: `SELECT count(*) FROM "Link";` against the document count in Meilisearch (`GET /indexes/<index>/stats`, field `numberOfDocuments`, with the master key as a bearer token; do not print the key). The counts match once the indexer finishes; if not, check the Linkwarden logs.
