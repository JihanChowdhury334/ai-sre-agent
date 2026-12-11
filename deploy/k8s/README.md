# Kubernetes

The same shop as `docker-compose.yml` (users, orders, payments, Postgres, Prometheus with the same scrape
config and alert rules), as plain Kubernetes manifests put together with kustomize (`deploy/kustomization.yaml`).
CI deploys it to a throwaway kind cluster on every push and checks that an order goes through and Prometheus
sees all three services.

Run it locally with [kind](https://kind.sigs.k8s.io/):

```bash
docker compose build users orders payments
kind create cluster --name shop
for s in users orders payments; do kind load docker-image ai-sre-agent-$s:latest --name shop; done
kubectl apply -k deploy/
kubectl -n ai-sre-agent rollout status deploy
kubectl -n ai-sre-agent port-forward svc/prometheus 9090:9090
```

What maps to what:

| compose | Kubernetes |
|---|---|
| `restart: unless-stopped` | Deployment + liveness probe on `/health` (Kubernetes restarts a service that stops answering) |
| `depends_on: postgres healthy` | readiness probes; a service only gets traffic once `/health` answers |
| `state` volume | `emptyDir` at `/state`: survives container restarts, so a restart does not undo a bad release |
| env vars with tokens | a Secret (`shop-secrets`), local defaults from the kustomization |

Not included yet: the agent, Grafana and the model service, and persistent storage (Postgres uses `emptyDir`,
so its data goes when the pod is deleted). The agent's `restart` action still targets Docker
(`REMEDIATION_BACKEND=docker`); a Kubernetes backend would do `kubectl rollout restart` instead.
