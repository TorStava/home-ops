# Public WordPress test platform

`wp-public` holds two public WordPress test stacks and their databases. Flux manages the namespace,
quota, defaults, network policies, admission and the namespace-scoped `stack-manager` account; stack
workloads and routes are managed separately. The namespace and platform Kustomization are retained
when removed from Git, and pruning of the platform objects is disabled. Remove stacks first, then
remove the namespace and the two cluster-scoped admission policies and bindings manually.

The quota permits 4 CPU and 8Gi of container limits, eight pods, six PVCs and 40Gi of storage.
Containers receive default requests and limits. LoadBalancer and NodePort Services are forbidden.
The platform stays in `flux-system`, so the shared cluster secret is not copied into the namespace.
The operator's Role follows `wp-test`. Issue a short-lived token with `kubectl -n wp-public create token
stack-manager --duration=1h` and use it in the kubeconfig described in the
[wp-test operator instructions](wp-test.md#using-the-stack-manager), setting `ns=wp-public` and replacing
the token assignment with `token=$(kubectl -n "$ns" create token stack-manager --duration=1h)`; renew it
when it expires. Replace the CA assignment with `ca=$(kubectl config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')`. The cluster-admin kubeconfig must contain embedded CA data. Keep the token
private. No long-lived token Secret is created. The operator can read all Secrets in this namespace and exec
and port-forward into its pods. Do not put shared credentials here.

Workloads label WordPress pods `app.kubernetes.io/component: wordpress` and database pods
`app.kubernetes.io/component: database`. DNS is allowed; WordPress can reach database pods on TCP
3306, and pods can reach IPv4 internet addresses excluding private, CGNAT and link-local ranges.
The current node, pod and service networks fall inside those exclusions. Update the exclusions if
those networks change; IPv6 egress is not allowed. WordPress pods accept port 80 from Cilium's
`ingress` identity. Cilium shares that identity across gateways, so it cannot distinguish the external
gateway from other gateways at the network policy layer. Route admission limits namespace routes to
the external gateway's HTTPS listener; cluster administrators must prevent other gateways or routes
from targeting these services. Host traffic, port-forward and service proxy bypass pod network policy.

The default and operator ServiceAccounts disable automatic token mounting, and admission rejects pod
requests to enable automount or project a token. Operators must not copy credentials into workload
Secrets or mount operator tokens explicitly. Routes to the external gateway also need the repository's
external route allowlist and review before deployment.

After merge, verify the Flux Kustomization is Ready and the namespace has baseline enforcement. From a
labelled WordPress test pod, use `kubectl exec` to verify DNS and HTTPS to a public address succeed,
while connections to the API Service, a service in another namespace and a private address time out.
Also verify database connectivity and the external route. Do not deploy real stacks until these checks
pass. Test from separate pods for ingress; host-originated checks do not prove isolation.
