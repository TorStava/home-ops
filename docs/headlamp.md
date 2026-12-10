# Headlamp

Headlamp serves the cluster UI over HTTPS on the internal gateway. Authentik
allows members of `Operators` to sign in with OpenID Connect. The provider
uses a public client with PKCE, so it needs no client secret. Kubernetes
authorizes the signed-in user through its built-in `view` role, which grants
read access to most workload resources and excludes Secrets. The Headlamp
pod's service account has no app-specific RBAC grants. Headlamp stores no
persistent data. Gatus checks the internal landing page.

## First run after merge

1. Wait for Flux to reconcile Authentik and Headlamp. In Authentik, confirm the
   `App - Headlamp` blueprint applied and the intended user is a member of
   `Operators`. If the blueprint is absent, run
   `from authentik.blueprints.tasks import blueprints_discovery; blueprints_discovery.send()`
   in the Authentik shell and rerun the blueprint sync. Verify the issuer's
   discovery endpoint is reachable from the Talos node.
2. Add the following to the controller's private Talos patches and apply it
   through the normal Talos configuration workflow. Replace `example.com`
   with the cluster domain. Keep these settings in the private configuration
   used to regenerate the node config. The change restarts the API server, so
   schedule it for a maintenance window and keep your existing admin access.
   The issuer must match the discovery document, including the trailing slash.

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

3. From the internal network, open `https://headlamp.example.com` and sign in
   through Authentik. Verify an operator can list workloads and gets a
   forbidden response when accessing Secrets or trying a write. Verify a user
   outside `Operators` is denied by Authentik. The Gatus check covers the
   landing page independently of the sign-in flow.

Remove the OIDC flags from the private Talos patches and reapply the controller
configuration to roll back API server trust for this issuer.
