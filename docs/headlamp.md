# Headlamp

Headlamp serves the cluster UI over HTTPS on the internal gateway. Authentik
allows members of `Operators` to sign in with OpenID Connect. The provider
uses a public client with PKCE, so it needs no client secret. Kubernetes
authorizes the signed-in user through its built-in `view` role, which grants
read access to most workload resources and excludes Secrets. The Headlamp
pod's service account has no app-specific RBAC grants. Headlamp stores no
persistent data. Gatus checks the internal landing page. Operators sign in
again when their session expires after about an hour.

## First run after merge

1. Wait for Flux to reconcile Authentik and Headlamp. In Authentik, confirm the
   `App - Headlamp` blueprint applied and the intended user is a member of
   `Operators`. If the blueprint is absent, run
   `from authentik.blueprints.tasks import blueprints_discovery; blueprints_discovery.send()`
   in the Authentik shell and rerun the blueprint sync. Verify the issuer's
   discovery endpoint is reachable from the Talos node.
2. From a checkout with the cluster age key, save the patch below to a temporary
   file outside the repository and replace `example.com` with the cluster
   domain. The issuer must match the discovery document, including the trailing
   slash. From the repository root, encrypt the patch using the Talos SOPS rule
   before adding it to Git. Here, `$patch_file` is the temporary file's path.

   ```yaml
   cluster:
     apiServer:
       extraArgs:
         oidc-issuer-url: https://auth.example.com/application/o/headlamp/
         oidc-client-id: headlamp
         oidc-username-claim: sub
         oidc-username-prefix: 'authentik-headlamp:'
         oidc-groups-claim: groups
         oidc-groups-prefix: 'authentik-headlamp:'
   ```

   ```sh
   sops -e --filename-override talos/patches/controller/apiserver-oidc.sops.yaml \
     --input-type yaml --output-type yaml "$patch_file" \
     > talos/patches/controller/apiserver-oidc.sops.yaml
   ```

   Add `"@./patches/controller/apiserver-oidc.sops.yaml"` to
   `controlPlane.patches` in `talos/talconfig.yaml`. Run
   `task talos:generate-config` and verify locally that the generated controller
   configuration contains all six `oidc-*` values under
   `cluster.apiServer.extraArgs`. Commit the encrypted patch and its
   `talconfig.yaml` reference in a follow-up PR. Once it lands, regenerate
   from the merged revision and use `task talos:apply-node IP=<node-ip>` during
   a maintenance window. Applying the change restarts the API server, so keep
   your existing admin access.

3. From the internal network, open `https://headlamp.example.com` and sign in
   through Authentik. Verify an operator can list workloads and gets a
   forbidden response when accessing Secrets or trying a write. Verify a user
   outside `Operators` is denied by Authentik. The Gatus check covers the
   landing page independently of the sign-in flow.

To roll back API server trust for this issuer, revert the follow-up change
that added the encrypted patch and its `controlPlane.patches` reference.
Regenerate from the reverted revision and reapply the controller configuration.
