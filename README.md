# k8s-log-agent

Polls your cluster for unhealthy pods (CrashLoopBackOff, ImagePullBackOff, OOMKilled,
high restart counts), pulls their recent logs, and asks Claude to diagnose the
likely root cause. Prints results to stdout — no extra infra needed.

## Setup

```bash
pip install -r requirements.txt
```

Uses your current kubeconfig context, so make sure `kubectl get pods` already
works against the cluster you want to watch.

### Diagnosis backend

By default the agent uses a **free, local** LLM via [Ollama](https://ollama.com)
— no API key, no cost:

```bash
brew install ollama
ollama serve &              # if not already running
ollama pull llama3.2:1b
```

To use Claude instead (better quality, costs API credits):

```bash
export ANTHROPIC_API_KEY=sk-ant-...
python agent.py --backend claude
```

## Run

```bash
python agent.py                       # watch all namespaces, poll every 30s (local/free)
python agent.py --namespace prod      # watch one namespace
python agent.py --once                # single pass, then exit (good for cron/CI)
python agent.py --interval 60         # custom poll interval
python agent.py --backend claude      # use Claude API instead of local Ollama
```

## How it decides a pod is unhealthy

- Container waiting reason: `CrashLoopBackOff`, `ImagePullBackOff`, `ErrImagePull`
- Container terminated reason: `Error`, `OOMKilled`
- Restart count >= 3

Each unhealthy pod is only reported once per condition (tracked in-memory), so
repeated polls don't spam duplicate diagnoses.

## Extending

- Swap the stdout `print` in `run_once` for a Slack/webhook POST if you want alerts elsewhere.
- Add `--in-cluster` support (`config.load_incluster_config()`) to run this as a Deployment with a ServiceAccount that has pod/log read RBAC.
