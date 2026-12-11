# Grocy

Grocy tracks consumables, barcodes, quantities, expiry dates and minimum-stock
shopping lists. Keep meal planning in Tandoor and durable assets in Homebox.

Grocy runs as one replica with the `Recreate` strategy to give SQLite a single
writer. The [LinuxServer image](https://docs.linuxserver.io/images/docker-grocy/)
starts s6 as root within the namespace's baseline Pod Security policy and runs
the application as UID and GID 1000. The VolSync PVC mounts all of `/config`,
including the SQLite database, uploads, application settings and web server
configuration. The shared component snapshots that PVC for local and remote
backups.

The internal HTTPS gateway forwards to the Grocy Service and pod on TCP 80.
Gatus checks `/login` through the same gateway and checks public DNS for absence
of the hostname. The pod policy allows Cilium's ingress identity on TCP 80 and
limits egress to CoreDNS on UDP/TCP 53. The VolSync movers have their own pod
identity. External barcode lookups are disabled. Manual barcode entry and browser
camera scanning work locally over HTTPS.

## First run

1. Before the first reconciliation, limit access to the Grocy hostname on the
   internal network to the initializing operator. Open the internal HTTPS page,
   sign in with the image's documented initial account and immediately change its
   password to a unique one. In a private browser window confirm the initial
   password fails and the new one works. Restore normal internal access after
   this check.
2. Under **Master data → Locations**, create `Pantry`. Create a product there
   with a barcode, a stock unit and a minimum stock amount of 2. Add two units
   through **Purchase**, enter a best-before date, and confirm the date in stock
   overview. Consume one unit by barcode and use the shopping list action to
   add products below minimum stock. Verify that it adds one unit.
3. Confirm the internal Gatus check is up. From an unrelated pod, attempt a direct
   HTTP connection to the Grocy ClusterIP on port 80 with a short timeout and
   confirm it fails while the internal route still answers.
4. Restart `deployment/grocy` and verify the product, barcode, date and remaining
   quantity after rollout. After the first scheduled backups, check
   `kubectl -n self-hosted get replicationsources grocy-local grocy-remote` and
   confirm that each reports a successful synchronization after the stock entry
   was created. Check `.status.lastSyncTime` and `.status.latestMoverStatus` on
   each source for completion details.
