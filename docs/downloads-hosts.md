# Downloads host allow-lists

Prowlarr, Sonarr, Sonarr 4K, Radarr, Radarr 4K and Whisparr read Allowed Hosts from
`<APP>__SERVER__ALLOWEDHOSTS`. Each HelmRelease allows its own internal gateway
hostname under `${SECRET_DOMAIN}` and its Kubernetes Service DNS names. Homepage,
Unpackerr and Recyclarr use Service DNS. Gatus uses the internal gateway hostname.
The URL base is empty so both paths serve from the root.

The kubelet probes call `/ping` by pod IP, which Allowed Hosts rejects, so each probe sends
`Host: ${APP}` (the short Service name, which is on the list). Without it the new pod never
becomes Ready and Helm rolls the release back after the timeout.

After Flux rolls out the five workloads, check their startup logs for
`Allowed Hosts is not configured`. Open each internal route, check its Gatus
endpoint, and verify that Homepage widgets and the download integrations can
still reach the apps. If an integration gets an invalid-hostname response, check
the configured URL against the app's allow-list.

Prowlarr stores indexer entries in its application database. TheRARBG and
BitSearch have no entries in this repository or in the upstream version 12
definition catalog. In Prowlarr's Indexers page, remove any saved entries for
these two indexers that report a missing definition. Run application indexer
sync and confirm that Prowlarr's health page clears the missing-definition errors.
