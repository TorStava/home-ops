# wp-test: ephemeral WordPress test stacks

`wp-test` is a namespace for short-lived WordPress plugin test stacks (a WordPress pod, a database pod, an
internal route). Flux owns the **platform** only: namespace, quota, LimitRange, network policies, RBAC and an
admission policy. The stacks are created and deleted by an operator tool using the namespace-scoped
`stack-manager` ServiceAccount, outside GitOps.

## What Flux manages

All under `kubernetes/apps/wp-test/`:

| Object | Purpose |
|---|---|
| Namespace `wp-test` | Pod Security `baseline` enforced (cluster-apps patch), warn and audit `baseline`; `prune: disabled`. |
| ResourceQuota, LimitRange | Sized for 3 concurrent stacks (12 pods, 6 PVCs, 30Gi); no LoadBalancer or NodePort Services. |
| NetworkPolicy, CiliumNetworkPolicy | Default deny in both directions, plus the allows below. |
| ServiceAccount, Role, RoleBinding, token Secret `stack-manager-token` | The stack manager. |
| ValidatingAdmissionPolicy and binding `wp-test-routes-internal-only` | HTTPRoutes in `wp-test` may attach only to the internal gateway's `https` listener. |

The Flux Kustomization object `wp-test` lives in `flux-system` (with `targetNamespace: wp-test`), and the namespace
does **not** use the `common` component. Reason: `common` copies the shared `cluster-secrets` Secret into the
namespace so the child Kustomization can substitute from it, and the stack manager can read every Secret in
`wp-test`. In `flux-system` the Kustomization reads `cluster-secrets` in place. Nothing in `wp-test` holds a shared
credential. The only Secrets there are the manager's own token and the stacks' throwaway database passwords.

## Label contract

Every stack workload must carry one of these pod labels; the policies select on them and nothing else is allowed:

| Label | Allowed traffic |
|---|---|
| `app.kubernetes.io/component: wordpress` | In: the gateway (port 80). Out: the database (3306), DNS, and the internet on 80 and 443 (private ranges and link-local excluded). |
| `app.kubernetes.io/component: database` | In: WordPress pods (3306). Out: DNS only. |

A pod without either label gets DNS egress only and no ingress. Routes must use parent `kube-system/internal`,
section `https`; anything else is refused by the admission policy.

## Using the stack manager

Build a kubeconfig from the token Secret. Run this with a cluster-admin kubeconfig, and keep the output private
(it holds a long-lived token; do not paste it anywhere):

```sh
ns=wp-test
token=$(kubectl -n "$ns" get secret stack-manager-token -o jsonpath='{.data.token}' | base64 -d)
ca=$(kubectl -n "$ns" get secret stack-manager-token -o jsonpath='{.data.ca\.crt}')
server=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
cat > stack-manager.kubeconfig <<KC
apiVersion: v1
kind: Config
clusters: [{name: home, cluster: {server: "$server", certificate-authority-data: "$ca"}}]
users: [{name: stack-manager, user: {token: "$token"}}]
contexts: [{name: wp-test, context: {cluster: home, user: stack-manager, namespace: wp-test}}]
current-context: wp-test
KC
chmod 600 stack-manager.kubeconfig
```

The manager can create and delete Services, PVCs, ConfigMaps, Secrets, Deployments, StatefulSets, Jobs and
HTTPRoutes, read pods, and exec and port-forward into them, all inside `wp-test`. It cannot touch the quota,
LimitRange, policies or RBAC, cannot create ExternalSecrets or ServiceAccounts, and has no access outside the
namespace. Clean up a stack by deleting everything carrying its label; Flux never prunes stack objects.

## Checks after merge

With cluster-admin:

```sh
flux get kustomization wp-test -n flux-system              # Ready, applied revision is the merge commit
kubectl get ns wp-test --show-labels                       # enforce, warn, audit = baseline
kubectl -n wp-test get quota,limitrange,networkpolicy,ciliumnetworkpolicy
kubectl get validatingadmissionpolicybinding wp-test-routes-internal-only
kubectl -n wp-test get secret                              # only stack-manager-token: no cluster-secrets
```

Boundary checks, as the stack manager (`--as=system:serviceaccount:wp-test:stack-manager` works with admin):

```sh
SM=--as=system:serviceaccount:wp-test:stack-manager
kubectl $SM -n wp-test auth can-i create deployments            # yes
kubectl $SM -n wp-test auth can-i update resourcequotas         # no
kubectl $SM -n wp-test auth can-i create networkpolicies        # no
kubectl $SM -n wp-test auth can-i create externalsecrets        # no
kubectl $SM -n kube-system auth can-i get secrets               # no
kubectl $SM -n flux-system auth can-i get secrets               # no
kubectl $SM -n wp-test get secret cluster-secrets               # NotFound
```

Network checks: from a labelled WordPress test pod, DNS and `https` to a public host work, while a connection to a
private-range address, the Kubernetes API Service or another namespace fails; a pod without labels reaches nothing.

## Removing the platform

Deleting `kubernetes/apps/wp-test` from git does **not** remove anything from the cluster: the Kustomization has
`prune: false` and the namespace is `prune: disabled`. That is deliberate. Stacks outlive Flux's inventory, and the
network policies and the admission binding are what isolate them; if Flux pruned the policies while the stacks kept
running, those workloads would lose default deny. Teardown order:

1. Delete every stack (`kubectl -n wp-test delete deploy,sts,job,svc,pvc,httproute,cm,secret -l <stack label>`).
2. Confirm `kubectl -n wp-test get pods` is empty.
3. Only then delete the namespace and the leftover platform objects by hand
   (`kubectl delete ns wp-test`; also `kubectl delete validatingadmissionpolicy,validatingadmissionpolicybinding
   wp-test-routes-internal-only`, which are cluster-scoped and outlive the namespace).

For the same reason, deleting a platform file from `platform/app/` leaves the object in place until it is deleted
by hand. Edits to a file still apply.
