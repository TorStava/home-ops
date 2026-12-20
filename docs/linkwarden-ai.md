# Linkwarden AI tagging

Linkwarden adds tags to saved links on its own (no approval step) using the in-cluster Ollama (`ollama` in `self-hosted`, port 11434), so no link content leaves the cluster. The Linkwarden `HelmRelease` sets `NEXT_PUBLIC_OLLAMA_ENDPOINT_URL` and `OLLAMA_MODEL` (`gemma3:12b`).

- Tagging is switched on in Linkwarden's settings, not in Git.
- A different model needs `ollama pull <model>` in the Ollama pod first, then a change to `OLLAMA_MODEL`.
- Ollama keeps a loaded model in RAM (`OLLAMA_KEEP_ALIVE: -1`). The 12b model takes about 8 GB; the node has far more free. Inference runs on CPU only, so the first tags can take a while.
