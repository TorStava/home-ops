---
paths:
  - ".renovaterc.json5"
  - ".github/**"
---

# Renovate and CI lessons

- Renovate digest PRs on floating tags stick on `renovate/stability-days` (Docker Hub `tag_last_pushed` resets on re-push; GHCR, Quay and `latest` have no timestamp). Fix with a packageRule for `matchUpdateTypes: digest` and `minimumReleaseAge: null`, placed after the 3-day rule. Validate with `renovate-config-validator --strict`.
- The "annotated dependencies" regex takes `tag@sha256:…` as one `currentValue`, so a pinned variable has no Dashboard entry and goes stale: check Renovate sees a pin.
- After a major app bump, read the new defaults: a flag turned on by default can break login while the pod and page look healthy.
- Take an image pin only from the Image job's `Pin as sha-<sha>@sha256:…` line, and check the digest appears on a `pushing manifest` line: a local smoke build is not the pushed image.
- Read every commit body in a PR, not only the PR text: home-ops squash-merges with them, so a fix-up push leaves the old claim in `main`.
- A PR that is part of a bigger issue says "Part of #N", never a close word before `#N`.
