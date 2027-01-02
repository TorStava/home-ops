# Whisparr library

Whisparr keeps its library in a separate NAS dataset, not in the shared data share.

- **Mounts.** `/mnt/whisparr` is the library (an NFS volume at `${NAS_PATH}/whisparr`). `/mnt/data` is the
  shared data share, mounted as Sonarr does so the completed-download path matches qBittorrent's. The library
  is never under `/mnt/data`, and no other app mounts the whisparr path.
- **Who can open it.** Only the owner, through their own login. The protection is the file mode on the
  dataset and a separate, hidden share, not a hard boundary against a pod in the cluster: a workload that
  mounts the export can read it.
- **Copy, not hard link.** Downloads and library are different filesystems, so an import copies the file.
  Without delete-after-import the download stays in the shared downloads folder as well.

## Setup from Git (`whisparr-setup`)

Whisparr and Prowlarr keep their settings in their own databases, so a Job sets up what Whisparr needs. It is
the `whisparr-setup` CronJob in `kubernetes/apps/downloads/whisparr/app/` (script `whisparr-setup.sh` in a
ConfigMap), plus a one-off Job `whisparr-setup-initial` that runs on deploy (it is removed after the 86400 s TTL,
so Flux recreates it and it reruns about daily). The CronJob then repeats every
6 hours (`concurrencyPolicy: Forbid`). It talks to the apps over their Service URLs and, in this order:

1. Waits for Whisparr and Prowlarr to answer (about 5 minutes).
2. Root folders `/mnt/whisparr/Sites` and `/mnt/whisparr/JAV`, each added when no root folder has that path
   (`WHISPARR_ROOT_FOLDERS`, space-separated). The parent `/mnt/whisparr` is not a root folder: it contains the
   other two and the Add New dialog would preselect it. Whisparr refuses a path whose directory does not
   exist, so on a fresh, empty dataset create `Sites` and `JAV` on the NAS first (owner uid 568). Otherwise
   the job fails with `FAILED: cannot add root folder ... the directory must exist`, and
   `KubeJobFailed` fires. The job cannot create them: it only calls the API and does not mount the library.
3. Category `whisparr` in SABnzbd (created through its API when missing; Whisparr tests a client before
   saving it and SABnzbd rejects an unknown category). Then download clients qBittorrent (with its login) and
   SABnzbd, each with category `whisparr` and "remove completed downloads" on, so a copied download does not stay in the shared downloads folder. A client counts as present when one
   has the same type or the same name, so a renamed client is not duplicated.
4. Whisparr in Prowlarr Apps (sync level Full Sync). Only when it was added, one application indexer sync runs.

It **never overwrites or deletes** (it does not remove the old `/mnt/whisparr` root folder either, see below): a setting you changed in the UI (host, category) is left alone. A client you
deleted on purpose counts as missing and is added again on the next run; to stop that,
suspend the CronJob (`spec.suspend`) in Git. qBittorrent and SABnzbd are reached at their Service names
on port 80. The job's keys and the qBittorrent login come from the `whisparr-setup` Secret (an ExternalSecret reading
the `whisparr`, `prowlarr`, `sabnzbd` and `qbittorrent` store items, all but `whisparr` already used by other apps)
and are never logged.

Run it once by hand, and read the result:

```sh
kubectl -n downloads create job --from=cronjob/whisparr-setup whisparr-setup-manual
kubectl -n downloads logs job/whisparr-setup-manual
kubectl -n downloads delete job whisparr-setup-manual
```

A failed run exits non-zero with one line `FAILED: <reason>` (so `KubeJobFailed` fires). Typical reasons:
Whisparr or Prowlarr did not answer, or an API refused the write (HTTP code in the line).

## Moving from the parent root folder (manual, once)

Installs that ran the old job still have `/mnt/whisparr` as a root folder. After merge, delete it in
Whisparr (Settings > Media Management > Root Folders). The job never re-adds it. Deleting a root folder
only removes the list entry, not files or series.

## Add New shows an empty root folder list

Whisparr 2.3.0.453's Add New page never loads the root folder list on a direct load or reload, so the
dropdown is empty and adding fails with `Root Folder Path must not be empty`. Workaround: open Settings >
Media Management, then go to Add New from the sidebar without reloading, and pick the folder. The browser
remembers the choice.

## Check before merge

The NAS dataset behind `${NAS_PATH}/whisparr` must exist, be exported over NFS and be writable by uid 568
(through the export's user mapping). Check it before merge: otherwise the pod hangs on the mount.

## Check after merge

Check that the first import lands in `/mnt/whisparr` and the download is removed. Test the connection of both
download clients in Whisparr (Settings > Download Clients) once.

The script's tests: `sh scripts/tests/whisparr-setup-test.sh` (needs `jq`; a stub `curl` plays the APIs).

## API key does not match the store item (HTTP 401)

Whisparr 2.3 keeps its API key in `config.xml` on the config volume and ignores `WHISPARR__AUTH__APIKEY`. On a fresh volume the generated key then differs from the store item, and the setup Job gets 401. Fix once: write the store key into `<ApiKey>` in `/config/config.xml` (inside the pod, never printing it) and restart the Deployment. The volume is backed up, so the key survives a restore.

## Sign-in with Authentik (OIDC)

Whisparr 2.3 has native OIDC. Authentik lets only the **Operators** group reach the application (blueprint
`app-whisparr`), and Whisparr then admits exactly **one** configured user. It cannot check a group. Whisparr
reads the OIDC settings from `config.xml` on the config volume (set in the UI, kept by the volume backup). It
ignores `WHISPARR__AUTH__*` and any OIDC environment variable, so Git cannot set them.

One-time setup after the blueprint is live (Settings > General > Security):

1. Authentication: `Oidc`. Authentication Required: `Enabled` only. Do not use `Disabled for Local Addresses`: the
   route is internal-only, so every client is on a private address, and with Trusted Networks set (step 2)
   `X-Forwarded-For` carries the client's LAN address, so that option would skip authentication for everyone.
2. Trusted Networks: `10.42.0.0/16` (the cluster pod network, `clusterPodNets` in `talos/talconfig.yaml`) plus the
   node's own address as `/32` (`kubectl get node -o wide`): the gateway proxy runs on the host network, so Whisparr sees
   the node address, not a pod address. Whisparr trusts forwarded headers only from these networks (empty means
   loopback only). The setting needs a restart: choose Restart Now, or `kubectl -n downloads rollout restart deployment/whisparr`. The gateway ends TLS and
   forwards plain http, so without this Whisparr builds an `http://` `redirect_uri` and Authentik's strict https
   match refuses it. After the restart, check that the authorize request carries an `https://` `redirect_uri`.
3. OIDC Authority: `https://<authentik host>/application/o/whisparr/` (the provider's issuer URL, https only).
4. Client ID and Client Secret: the `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET` fields of the `whisparr-oidc` store item.
5. User: the Operator's Authentik **email**. The provider sends the email as `sub` (Authentik reports
   `email_verified` as false, so Whisparr only matches `sub`). A changed email locks that user out.
6. Scopes: `openid profile email`. Save, restart (step 2), sign out, then sign in again with the Authentik button.

Behaviour: an unauthenticated visit lands on Whisparr's login page with the Authentik button, then the
Authentik login. Non-Operators are refused by Authentik. An Operator whose email is not the configured user is
refused by Whisparr (`/login?ssoFailed=true`).

In-cluster clients (Prowlarr, the download clients, the `whisparr-setup` Job) send `X-Api-Key`. That scheme
does not use OIDC, so they keep working. Lockout fix: edit `<AuthenticationMethod>` in `/config/config.xml`
(inside the pod) to `external` and restart.
