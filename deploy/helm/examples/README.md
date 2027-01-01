# RocketRide Helm Chart Examples

This directory contains example value files for common deployment scenarios.

## Examples

This Helm chart does **not** bundle databases or vector stores. Provision them separately (managed services or dedicated Helm charts) and wire them in **Settings > Agent Connections** (or each node's pipeline settings) — no pipeline reads `engine.env` or `engine.secrets`.

| File                    | Description                                 |
| ----------------------- | ------------------------------------------- |
| `gpu-values.yaml`       | Deploy with NVIDIA GPU support              |
| `keda-gpu-scaling.yaml` | KEDA ScaledObject for GPU-aware autoscaling |

## Usage

Combine example files with your own overrides:

```bash
helm install rocketride deploy/helm/rocketride \
  -f deploy/helm/examples/gpu-values.yaml \
  -f my-values.yaml
```

Values in later `-f` files take precedence, so put your overrides last.

## Secrets

Never put real credentials in value files. Use Kubernetes Secrets:

```bash
# Create a secret with the engine's own credentials (database, vector store,
# and model provider credentials belong in Settings > Agent Connections, not here)
kubectl create secret generic rocketride-secrets \
  --from-literal=RR_APIKEY='your-engine-key' \
  --from-literal=RR_STORE_SECRET_KEY='{"access_key_id": "...", "secret_access_key": "..."}'

# Reference it in your values
# engine:
#   existingSecret: 'rocketride-secrets'
```
