# ADR 0014 — Docker runner scratch stays on the data pool, thick-provisioned

**Status** Accepted (home-ops#1795).

## Context

Each Docker runner pod gets an owned 19Gi XFS-on-ZVOL claim (class `openebs-zfs-xfs-16k`). Rebuildable
scratch otherwise belongs on `zfspv-scratch` ([builders](../builders.md#scratch-pool)), and the data pool
`zfspv-pool` holds application and CNPG volumes.

The Docker namespace quota allows 25 ephemeral claims plus the retained 20Gi local claim, so a
thick-provisioned class reserves up to 475Gi. `zfspv-scratch` was verified with about 430 GiB free
(Mon 28 Dec 2026), which is less than that reservation. The data pool had roughly 740Gi recorded free.

## Decision

The class stays on `zfspv-pool` with `thinprovision: "no"`. The scratch pool cannot hold the full
reservation at the current caps. Thick provisioning makes a full data pool refuse new Docker claims (the
pod stays Pending) instead of letting thin volumes consume space that database writes need. The
`DataPool*` alerts watch the data pool, counting reserved ZVOL space as used.

## Consequences

- Docker scratch competes with app volumes for data pool space. Check usable space before rollout or any cap
  raise ([Runner storage](../actions-runners.md#runner-storage)).
- Moving the class to `zfspv-scratch` needs a larger scratch pool or lower Docker caps, then a new class
  (parameters are immutable) and the `ScratchPool*` alerts instead. That is a separate rollout.
- The class's reboot risk is the same on either pool: see
  [Before any node reboot](../actions-runners.md#before-any-node-reboot).
