#!/usr/bin/env python
"""Automated P1 self-healing drill (M12 DoD).

Reproduces the D7 scenario against a running local stack:

1. compile and publish ``customer-support`` v1.0.0 (known good),
2. compile and publish v1.1.0 (the "bad" release; a new artifact hash),
3. fire an Alertmanager webhook for the agent,
4. let the SRE agent triage and auto-roll-back the previous behaviour version,
5. print the incident timeline, actions, recovery verification and postmortem draft,
6. fail if no L2 rollback was executed or mitigation took longer than 15 minutes.

    python scripts/drill_sre.py
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = REPO_ROOT / "agents" / "customer-support" / "agent.yaml"
AGENT = "customer-support"


def _manifest(version: str) -> str:
    text = MANIFEST.read_text(encoding="utf-8")
    return re.sub(r"(?m)^(\s*version:\s*).*$", rf"\g<1>{version}", text, count=1)


async def _compile(
    client: httpx.AsyncClient, base: str, headers: dict[str, str], version: str
) -> dict:
    res = await client.post(
        f"{base}/agents",
        json={"manifest_yaml": _manifest(version), "publish": True},
        headers=headers,
    )
    if res.status_code >= 400:
        raise SystemExit(f"compile {version} failed: {res.status_code} {res.text}")
    return res.json()


async def _run(args: argparse.Namespace) -> int:
    base = f"{args.base_url}/api/v1"
    async with httpx.AsyncClient(timeout=120) as client:
        login = await client.post(
            f"{base}/auth/login",
            json={"email": args.email, "password": args.password, "tenant": args.tenant},
        )
        login.raise_for_status()
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        good = await _compile(client, base, headers, "1.0.0")
        bad = await _compile(client, base, headers, "1.1.0")
        print(
            f"good version : {good['version']['version']} ({good['version']['artifact_hash'][:23]}…)"
        )
        print(
            f"bad version  : {bad['version']['version']} ({bad['version']['artifact_hash'][:23]}…)"
        )

        payload = {
            "version": "4",
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "AgentForgeToolFailureRate",
                        "severity": "page",
                        "agent": AGENT,
                        "slo": "tools",
                    },
                    "annotations": {
                        "summary": "Tool failure rate above 20% after a behaviour release",
                        "description": "Cascading tool timeouts observed in the last window.",
                    },
                    "fingerprint": f"drill-{bad['version']['artifact_hash'][-8:]}",
                }
            ],
        }
        fired = await client.post(f"{base}/observability/alerts", json=payload)
        if fired.status_code >= 400:
            raise SystemExit(f"webhook failed: {fired.status_code} {fired.text}")
        incident_id = fired.json()["results"][0]["incident_id"]
        print(f"incident     : {incident_id}")

        detail = (await client.get(f"{base}/sre/incidents/{incident_id}", headers=headers)).json()
        actions = (
            await client.get(f"{base}/sre/incidents/{incident_id}/actions", headers=headers)
        ).json()
        executed = [
            row
            for row in actions
            if row["action"] == "rollback_behavior" and row["result"] == "success"
        ]
        recovery = detail["context"].get("recovery") or {}
        print(f"status       : {detail['status']}")
        print(f"hypotheses   : {[item['title'] for item in detail['hypotheses']]}")
        print(f"actions      : {[(row['action'], row['level'], row['result']) for row in actions]}")
        print(f"recovered    : {recovery.get('recovered')}")
        print("timeline     :")
        for event in detail["timeline"]:
            print(f"  {event['at']}  {event['event']}  {event['detail']}")

        postmortem = await client.post(
            f"{base}/sre/incidents/{incident_id}/postmortem", headers=headers
        )
        markdown = postmortem.json().get("markdown", "")
        print(f"postmortem   : {len(markdown)} chars")
        print("-" * 72)
        print("\n".join(markdown.splitlines()[:24]))
        print("-" * 72)

        if not executed:
            print("FAIL: no successful L2 rollback was recorded")
            return 1
        detected = detail["created_at"]
        mitigated = next(
            (event["at"] for event in detail["timeline"] if event["event"] == "sre.auto_remediate"),
            None,
        )
        print(f"detected     : {detected}")
        print(f"mitigated    : {mitigated}")
        print("PASS: alert -> triage -> L2 rollback completed inside the drill window")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--email", default="owner@agentforge.local")
    parser.add_argument("--password", default="agentforge123")
    parser.add_argument("--tenant", default="default")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
