# Linkwarden AI tagging

Linkwarden adds tags to saved links on its own (no approval step) using the in-cluster Ollama (`ollama` in `self-hosted`, port 11434), so no link content leaves the cluster. The Linkwarden `HelmRelease` sets `NEXT_PUBLIC_OLLAMA_ENDPOINT_URL` and `OLLAMA_MODEL` (`gemma3:12b`).

- Tagging is switched on in Linkwarden's settings, not in Git.
- A different model needs `ollama pull <model>` in the Ollama pod first, then a change to `OLLAMA_MODEL`.
- Ollama keeps a loaded model in RAM (`OLLAMA_KEEP_ALIVE: -1`). The 12b model takes about 8 GB; the node has far more free. Inference runs on CPU only, so the first tags can take a while.

## Prompts, search and limits

- `AI_GENERATE_TAGS_PROMPT`, `AI_EXISTING_TAGS_PROMPT` and `AI_PREDEFINED_TAGS_PROMPT` are set in the `HelmRelease` (Linkwarden v2.17.0 reads them; v2.16.3 does not). They ask for 3 to 5 specific tags, ignore cookie, consent and navigation text, avoid generic words and reuse existing tags. `{{text}}` and `{{tags}}` are Linkwarden placeholders, escaped in the manifest so Helm leaves them alone. `TEXT_CONTENT_LIMIT` (6000) caps the page text sent to the model.
- Search runs on its own Meilisearch (`linkwarden-meilisearch`, port 7700, own `linkwarden-meilisearch` PVC, not backed up: the index is rebuilt from the database). `MEILI_MASTER_KEY` is a field of the `linkwarden` Bitwarden item, read by both pods through the `linkwarden` ExternalSecret.
- `DISABLE_NEW_SSO_USERS` stops a first SSO login from creating an account. The app container has a 512Mi request and a 2Gi memory limit.
