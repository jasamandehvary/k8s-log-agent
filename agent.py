#!/usr/bin/env python3
"""
k8s-log-agent: polls the cluster for unhealthy pods, pulls their recent logs,
and asks an LLM to diagnose the likely root cause. Prints findings to stdout.

Usage:
    # free, local (default) — requires `ollama serve` running with a model pulled
    python agent.py [--namespace NAMESPACE] [--interval SECONDS]

    # or use Claude instead
    export ANTHROPIC_API_KEY=sk-ant-...
    python agent.py --backend claude
"""

import argparse
import sys
import time
from datetime import datetime, timezone

import requests
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException

BAD_WAITING_REASONS = {"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull"}
BAD_TERMINATED_REASONS = {"Error", "OOMKilled"}
RESTART_THRESHOLD = 3
LOG_TAIL_LINES = 100
OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "llama3.2:1b"
CLAUDE_MODEL = "claude-sonnet-4-6"


def find_unhealthy_pods(v1, namespace):
    pods = v1.list_namespaced_pod(namespace) if namespace else v1.list_pod_for_all_namespaces()
    unhealthy = []
    for pod in pods.items:
        statuses = pod.status.container_statuses or []
        for cs in statuses:
            reason = None
            if cs.state.waiting and cs.state.waiting.reason in BAD_WAITING_REASONS:
                reason = cs.state.waiting.reason
            elif cs.state.terminated and cs.state.terminated.reason in BAD_TERMINATED_REASONS:
                reason = cs.state.terminated.reason
            elif cs.restart_count >= RESTART_THRESHOLD:
                reason = f"{cs.restart_count} restarts"
            if reason:
                unhealthy.append((pod.metadata.namespace, pod.metadata.name, cs.name, reason))
    return unhealthy


def get_logs(v1, namespace, pod_name, container_name):
    try:
        return v1.read_namespaced_pod_log(
            name=pod_name,
            namespace=namespace,
            container=container_name,
            tail_lines=LOG_TAIL_LINES,
            previous=True,
        )
    except ApiException:
        try:
            return v1.read_namespaced_pod_log(
                name=pod_name,
                namespace=namespace,
                container=container_name,
                tail_lines=LOG_TAIL_LINES,
            )
        except ApiException as e:
            return f"(could not fetch logs: {e.reason})"


def build_prompt(namespace, pod_name, container_name, reason, logs):
    return (
        f"A Kubernetes pod is unhealthy.\n"
        f"Namespace: {namespace}\nPod: {pod_name}\nContainer: {container_name}\n"
        f"Detected condition: {reason}\n\n"
        f"Recent logs (tail):\n{logs}\n\n"
        "In under 100 words: state the likely root cause and one concrete next step "
        "to fix or investigate it. Be specific, no filler."
    )


def diagnose_ollama(namespace, pod_name, container_name, reason, logs):
    prompt = build_prompt(namespace, pod_name, container_name, reason, logs)
    resp = requests.post(
        OLLAMA_URL,
        json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()["response"].strip()


def diagnose_claude(namespace, pod_name, container_name, reason, logs):
    import anthropic

    prompt = build_prompt(namespace, pod_name, container_name, reason, logs)
    response = anthropic.Anthropic().messages.create(
        model=CLAUDE_MODEL,
        max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text.strip()


def run_once(v1, namespace, seen, backend):
    diagnose = diagnose_claude if backend == "claude" else diagnose_ollama
    unhealthy = find_unhealthy_pods(v1, namespace)
    for ns, pod_name, container_name, reason in unhealthy:
        key = (ns, pod_name, container_name, reason)
        if key in seen:
            continue
        seen.add(key)
        logs = get_logs(v1, ns, pod_name, container_name)
        diagnosis = diagnose(ns, pod_name, container_name, reason, logs)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        print(f"\n[{ts}] {ns}/{pod_name} ({container_name}) — {reason}")
        print(f"  {diagnosis}")
        sys.stdout.flush()


def main():
    parser = argparse.ArgumentParser(description="Diagnose unhealthy k8s pods with an LLM")
    parser.add_argument("--namespace", default=None, help="Limit to a namespace (default: all)")
    parser.add_argument("--interval", type=int, default=30, help="Poll interval in seconds")
    parser.add_argument("--once", action="store_true", help="Run a single pass and exit")
    parser.add_argument("--backend", choices=["ollama", "claude"], default="ollama",
                         help="LLM backend for diagnosis (default: ollama, free/local)")
    args = parser.parse_args()

    config.load_kube_config()
    v1 = client.CoreV1Api()
    seen = set()

    print(f"k8s-log-agent watching {'namespace ' + args.namespace if args.namespace else 'all namespaces'} "
          f"(poll every {args.interval}s, backend={args.backend})")

    if args.once:
        run_once(v1, args.namespace, seen, args.backend)
        return

    while True:
        try:
            run_once(v1, args.namespace, seen, args.backend)
        except ApiException as e:
            print(f"k8s API error: {e}", file=sys.stderr)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
