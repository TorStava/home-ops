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

Once enabled, the internal HTTPS gateway forwards to the Grocy Service and pod on
TCP 80. Gatus checks `/login` through the same gateway and checks public DNS for absence
of the hostname. The pod policy allows Cilium's ingress identity on TCP 80 and
limits egress to CoreDNS on UDP/TCP 53. The VolSync movers have their own pod
identity. External barcode lookups are disabled. Manual barcode entry and browser
camera scanning work locally over HTTPS.

## First run

1. After the initial deployment, confirm there is no Grocy HTTPRoute with
   `kubectl -n self-hosted get httproute grocy`. From another internal client,
   request the intended Grocy HTTPS hostname and confirm it does not return the
   Grocy login page. Gatus will report the internal check down until the route
   is enabled. Cluster administrators and users with Kubernetes port-forward or
   proxy access can still reach the Service; restrict those privileges.
2. On a trusted operator machine, run
   `kubectl -n self-hosted port-forward service/grocy 8080:80` and open
   `http://localhost:8080`. Sign in with the image's documented initial account
   and immediately change its password to a unique one. In a private browser
   window confirm the initial password fails and the new password works. Stop the
   port-forward.
3. In a separate Git change, add the following under `spec.values` in
   `kubernetes/apps/self-hosted/grocy/app/helmrelease.yaml`, then merge it and
   wait for Flux and Helm to reconcile:

   ```yaml
   route:
     app:
       hostnames: ["grocy.${SECRET_DOMAIN}"]
       parentRefs:
         - name: internal
           namespace: kube-system
           sectionName: https
       annotations:
         gethomepage.dev/enabled: "true"
         gethomepage.dev/group: Home
         gethomepage.dev/name: Grocy
         gethomepage.dev/icon: grocy.svg
   ```

   From the same internal client, confirm the HTTPS hostname now returns the
   Grocy login page and the new credentials work. Check that the HTTPRoute is
   accepted and its backend references resolve. Never enable the route before
   verifying the password change.
4. If access needs to be withdrawn later, remove the route in Git, merge and
   reconcile, and verify the client can no longer reach the login page. To
   restore access, use the trusted port-forward above to check or reset the
   administrator credentials first, then restore the route in a new Git change
   and repeat the client and route-status checks. Restoring an old backup may
   restore old credentials: keep the route removed until those are secured.

## Acceptance checks

1. Under **Master data → Locations**, create `Pantry`. Create a product there
   with a barcode, a stock unit and a minimum stock amount of 2. Add two units
   through **Purchase**, enter a best-before date, and confirm the date in stock
   overview. Consume one unit by barcode and use the shopping list action to
   add products below minimum stock. Verify that it adds one unit.
2. Confirm the internal Gatus check is up. From an unrelated pod, attempt a direct
   HTTP connection to the Grocy ClusterIP on port 80 with a short timeout and
   confirm it fails while the internal route still answers.
3. Restart `deployment/grocy` and verify the product, barcode, date and remaining
   quantity after rollout. After the first scheduled backups, check
   `kubectl -n self-hosted get replicationsources grocy-local grocy-remote` and
   confirm that each reports a successful synchronization after the stock entry
   was created. Check `.status.lastSyncTime` and `.status.latestMoverStatus` on
   each source for completion details.
