# ADR 0012 Back up existing application claims in place

FreshRSS feed filters and Immich Pet Tagger store application data on bound ZFS claims.
Attach the shared VolSync sources and repository credentials to the existing claims.
The full VolSync component adds a restore destination and a PVC with a data source reference.
Changing that reference would require replacing a bound claim.

Use the standard nightly local and remote snapshots. Give the feed-filter claim its own Flux
Kustomization so its restic repositories are separate from the primary FreshRSS repositories.
The new sources preserve the existing application manifests and PVC ownership. With no restore
destination, a new claim starts empty, so recovery is an explicit restore: `task volsync:restore` in
place for Immich Pet Tagger, and the manual steps for the feed filters, in place or into a separate
claim. See [Restore one app's volume](../runbooks/restore-volsync.md) for the steps and
[Backups](../backups.md) for the coverage and rollout checks.
