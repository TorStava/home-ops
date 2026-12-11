# Scrutiny disk health

The HPE iLO storage dashboard reads Redfish controller health. That view does not establish coverage of every disk or expose ATA reallocation history. TrueNAS already has a separate SMART exporter and alerts for SMART failure, SAS grown defects and uncorrected errors. The Talos collector reads locally attached devices and cannot read SMART through an NFS mount. See the [TrueNAS exporter configuration](../kubernetes/apps/external-services/truenas/app/scrapeconfig.yaml).

Scrutiny collects on startup and every 15 minutes. Its dashboard is on the internal Gateway at the `scrutiny` subdomain. The dashboard and API share a port, so users with access to the route can also change Scrutiny settings. The web service and its loopback-only InfluxDB share the VolSync-backed PVC. The collector has no Service or persistent data. Its host access is recorded in [ADR 0002](adr/0002-pod-security-and-network-policy.md).

The metrics sidecar exposes the manufacturer's SMART failure bit and the raw reallocated-sector count (ATA attribute 5, where reported). Prometheus alerts on SMART failure or a count above its minimum in the last 24 hours, sustained for five minutes. TrueNAS retains its own alerts.

## After the first reconciliation

1. Open Scrutiny on the internal route and compare its device list with the Talos disk inventory. Check the collector logs if a disk is missing. A RAID controller may require a smartctl device-type override or may hide the physical disk. Confirm TrueNAS SMART coverage separately on the existing Prometheus target.
2. Check that the Scrutiny Prometheus target is up, `scrutiny_device_smart_failed` contains the expected devices, and `scrutiny_device_reallocated_sectors` is present for the ATA drives that report it. Check that both rules are loaded and Gatus reports the UI as healthy.
3. Confirm that the first local and remote VolSync backups succeed.
