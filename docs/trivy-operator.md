# Trivy Operator

Trivy scans images and audits workload configurations in `self-hosted`. It stores findings as `VulnerabilityReport` and `ConfigAuditReport` resources in that namespace. The upstream Helm chart manages the operator, its report CRDs and scanner RBAC. Scan jobs run in `security`, one at a time, with CPU, memory and ephemeral-storage limits. For private images, the operator reads existing workload image pull credentials through a Role scoped to `self-hosted`. Trivy downloads its databases on demand and uses temporary storage.

When adding a private app in `self-hosted`, add its image pull Secret name to the [Trivy Role's allowlist](../kubernetes/apps/self-hosted/trivy-image-pull-rbac.yaml).

## First run

1. Wait for the HelmRelease to become ready with `kubectl -n security wait helmrelease/trivy-operator --for=condition=Ready --timeout=10m`.
2. Check for both report kinds with `kubectl -n self-hosted get vulnerabilityreports,configauditreports`. Allow the initial scan queue to drain and verify that vulnerability reports carry the app instance label for Turvis, Slektly and Afterword.
3. Check the `trivy-operator` Prometheus target and open **Kubernetes → Trivy Operator** in Grafana. Gatus checks `/readyz/` through the internal gateway. Report metrics are scraped directly from the in-cluster Service.

If reports are missing, check `kubectl -n security logs deployment/trivy-operator` and `kubectl -n security get jobs` for database download errors, image registry authentication failures or scan timeouts.

## Alert

`TrivyProductionCriticalVulnerability` fires once per production workload instance when at least one reported image has one or more critical findings for 15 minutes. The rule uses the workload's `app.kubernetes.io/instance` label to match `turvis`, instances starting with `turvis-`, `slektly` and `afterword`. A firing alert stays active for one hour after the condition clears, covering temporary gaps while expired reports are rescanned. Grafana shows totals across workload reports, so the same CVE can count more than once when an image is reused. Open the image's vulnerability report to find its CVEs and fixed versions.
