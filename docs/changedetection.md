# changedetection.io

The Playwright fetcher connects to a proxy on the changedetection pod's loopback interface. The proxy reads the shared Browserless credential from `browserless-secret` and adds it as an authorization header when connecting to Browserless. The application receives a tokenless URL, so its fetcher description and logs do not contain that credential. The proxy is not exposed as a Service. Browserless debug logging is disabled because its startup configuration dump includes the credential.

After reconciliation, add a JavaScript-rendered watch, select the Playwright fetcher and recheck it. Confirm that the rendered content appears in the preview. If it fails, check the proxy and Browserless container logs, the Secret and the Browserless service. A Secret change restarts the pod via Reloader; the pod uses the new credential on restart. Keep the proxy and application image versions aligned because the proxy runs with the application's Python runtime.

Enable password protection in Settings before adding watches. Configure ntfy notifications with a dedicated write-only publisher token and verify delivery with Send test notification. Keep notification tokens out of this public repository.
