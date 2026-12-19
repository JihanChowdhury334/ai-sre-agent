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
| `state` volume | a PersistentVolumeClaim per service at `/state` (Recreate rollouts): survives new pods, so a restart does not undo a bad release |
| env vars with tokens | a Secret (`shop-secrets`), local defaults from the kustomization |

The agent can restart a service here too: with `REMEDIATION_BACKEND=k8s` its `restart` is a rollout restart
of the service's Deployment (`kubectl rollout restart`: new pods, same image), and it waits until the new
pods are ready. Its identity is the `sre-agent` ServiceAccount in `agent-rbac.yaml`, allowed only get and
patch on the three shop Deployments. `python eval/check_k8s_remediation.py` (run in CI against kind)
checks that RBAC, restarts orders with that account's token, and confirms a memory leak is cleared while a
bad release survives the restart until it is rolled back.

Not included yet: the agent itself as a pod (it runs outside the cluster with a kubeconfig), Grafana, the
model service, and persistent storage for Postgres (`emptyDir`, so its data goes when the pod is deleted).
