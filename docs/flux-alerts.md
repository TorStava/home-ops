# Flux reconciliation alerts

Kube-state-metrics exposes the Ready conditions of HelmReleases, Kustomizations and
GitRepositories in every namespace. `FluxReconciliationNotReady` fires when a Ready
condition remains False for 15 minutes. Alertmanager groups alerts and routes them
through the existing Pushover receiver. This avoids notifications for brief retries;
it does not report resources without a Ready condition or a failed metrics scrape.
Existing monitoring alerts cover scrape availability.

Run the rule regression test with `task test-flux-alerts` (requires
PyYAML, Docker access and an available Prometheus image). It checks the 15-minute
boundary, a healthy resource and recovery using the committed rule itself.

For an alert, inspect the named resource's Ready condition and the corresponding Flux
controller logs. An alert resolves when the resource becomes ready or is deleted.
Alertmanager also sends a resolved notification. Suspended resources with a False
Ready condition can still alert; resolve or silence those deliberately.

After deployment, verify end to end using a disposable namespace and a HelmRelease
that references a nonexistent chart source. Wait at least 15 minutes plus the
Alertmanager group wait, confirm one firing notification, then delete the test
namespace and confirm resolution. Check Alertmanager for unexpected firing alerts
before and after the test. Never break an existing release for this check.
