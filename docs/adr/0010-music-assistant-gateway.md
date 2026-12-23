# 0010. Route Music Assistant through a pod-network proxy

## Context

The internal HTTPRoute was accepted and Envoy had a ready backend on TCP
8095. Envoy's connection to the node address timed out, while Music
Assistant answered on that port from the host network. Host networking
supports LAN device discovery. Players also rely on the assigned
LoadBalancer address and stream port.

## Decision

Route the UI through the `music-assistant-proxy` Service on TCP 8080.
The reverse proxy runs on the pod network. Cilium's gateway identity can
reach the proxy's HTTP listener, and the proxy opens a normal connection
to the existing `music-assistant` Service on TCP 8095. Forward WebSocket
upgrades on the same path. Keep the Music Assistant Deployment and
LoadBalancer Service in their existing HelmRelease.

Use one nginx worker to fit the proxy's memory budget. Disable request
access logs and limit error logging to critical errors to avoid recording
preview tokens or OAuth callback parameters in Loki. Monitor the route
with the shared internal Gatus component.

This confines the workaround to Music Assistant. The cluster gateway and
host policy require no changes.

## Verification

Follow the [post-merge checks](../music-assistant.md#internal-gateway) for
the HTTPRoute conditions, internal URL, Gatus, WebSocket, player discovery
and playback.
