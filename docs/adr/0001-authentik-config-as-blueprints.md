# Authentik configuration as blueprints, not Terraform

Authentik applications, providers, access groups and their bindings are kept in this repo as Authentik blueprints, shipped to Authentik through a Flux-managed ConfigMap. We chose blueprints over the Authentik Terraform/OpenTofu provider because the cluster is already GitOps through Flux, blueprints are applied by Authentik itself with no state file or extra runner, and one blueprint (social login) already works this way. Users and their group memberships stay in the Authentik UI, so no personal details land in this public repo.

## Consequences

Blueprints create and update but do not remove objects that drop out of a file; removal needs an explicit `state: absent` entry.

For Audiobookshelf and Kavita, the provider and Household policy live in
blueprints and a matching credential pair is installed through ExternalSecret.
Each new client has an independent Secret so it can be provisioned after
merge without blocking the existing clients' credentials. The applications
take OIDC configuration in their own admin settings. See the
[route audit and rollout](../authentik-route-audit.md).
