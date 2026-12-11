# Scrutiny disk health

The HPE iLO storage dashboard reads Redfish controller health. That view does not establish coverage of every disk or expose ATA reallocation history. TrueNAS already has a separate SMART exporter and alerts for SMART failure, SAS grown defects and uncorrected errors. The Talos collector reads locally attached devices and cannot read SMART through an NFS mount. See the [TrueNAS exporter configuration](../kubernetes/apps/external-services/truenas/app/scrapeconfig.yaml).

Scrutiny collects on startup and every 15 minutes. Its dashboard is on the internal Gateway at the `scrutiny` subdomain. The dashboard and API share a port, so users with access to the route can also change Scrutiny settings. The web service and its loopback-only InfluxDB share the VolSync-backed PVC. The collector has no Service or persistent data. Its host access is recorded in [ADR 0002](adr/0002-pod-security-and-network-policy.md).

The metrics sidecar exposes the manufacturer's SMART failure bit, the raw reallocated-sector count (ATA attribute 5, where reported), and each known unarchived device's last SMART collection timestamp. A timestamp of zero means no collection date is available. Prometheus alerts when a reading is over one hour old or has never arrived, on SMART failure, or on a count above its minimum in the last 24 hours; each condition must persist for five minutes. A stale alert clears when a fresh reading arrives. Check collector logs, disk connectivity and the Scrutiny dashboard when it fires. The alert covers devices registered with Scrutiny; a disk never discovered by the collector requires the inventory comparison below. A failed metrics scrape is covered by the Prometheus target-down alert. TrueNAS retains its own alerts.

## After the first reconciliation

1. Open Scrutiny on the internal route and compare its device list with the Talos disk inventory. Check the collector logs if a disk is missing. A RAID controller may require a smartctl device-type override or may hide the physical disk. Confirm TrueNAS SMART coverage separately on the existing Prometheus target.
2. Check that the Scrutiny Prometheus target is up, `scrutiny_device_smart_last_collected_timestamp_seconds` and `scrutiny_device_smart_failed` contain the expected devices, and `scrutiny_device_reallocated_sectors` is present for the ATA drives that report it. Check that all three rules are loaded and Gatus reports the UI as healthy.
3. Confirm that the first local and remote VolSync backups succeed.
