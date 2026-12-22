"""Reviews of a built asset: evidence, findings and a bounded number of explicit corrections.

Objective findings come from checks. Subjective ones are whatever a person or a vision-capable client writes down
after looking at the sheets; this server never judges a picture and never calls a model.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from blender_mcp_server.pipeline.store import conflict
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from blender_mcp_server.pipeline.store import Registry

SEVERITIES = ("info", "warn", "error")
STATES = ("open", "approved", "rejected", "fixed")
FINDING_KEYS = {"check", "severity", "object", "region", "evidence", "correction", "objective"}
MAX_FINDINGS = 200
OPEN = ("open", "correcting")


def _invalid(message: str) -> protocol.InvalidArgumentsError:
    return protocol.InvalidArgumentsError(message)


def limits(data: dict) -> dict:
    chosen = {"max_attempts": data.get("max_attempts", 3), "max_minutes": data.get("max_minutes", 60)}
    for name, highest in (("max_attempts", 10), ("max_minutes", 24 * 60)):
        value = chosen[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= highest:
            raise _invalid(f"'{name}' must be above 0 and at most {highest}")
    return chosen


def finding(raw: Any, number: int, objective: bool) -> dict:
    """One structured finding. A client's own findings are recorded as subjective unless it measured them."""
    if not isinstance(raw, dict) or set(raw) - FINDING_KEYS:
        raise _invalid(f"A finding takes {', '.join(sorted(FINDING_KEYS))}")
    if not isinstance(raw.get("check"), str) or not raw["check"].strip() or not raw.get("evidence"):
        raise _invalid("A finding needs a 'check' and the 'evidence' for it")
    if raw.get("severity", "warn") not in SEVERITIES:
        raise _invalid(f"'severity' is one of: {', '.join(SEVERITIES)}")
    return {
        "id": f"f{number}",
        "check": raw["check"][:80],
        "severity": raw.get("severity", "warn"),
        **{key: raw[key] for key in ("object", "region", "correction") if raw.get(key) is not None},
        "evidence": raw["evidence"] if not isinstance(raw["evidence"], str) else raw["evidence"][:600],
        "objective": bool(raw.get("objective", objective)),
        "state": "open",
    }


def key(item: dict) -> tuple:
    return item["check"], item.get("object"), item.get("region"), item["objective"]


def start(registry: Registry, asset_id: str, evidence: dict, data: dict) -> dict:
    """Open a review of one build. `evidence` holds the run, its source hash, the sheets and measured findings."""
    if any(item["status"] in OPEN for item in registry.records("review", f"asset:{asset_id}")):
        raise conflict(f"'{asset_id}' already has an open review; finish it or read it with action 'review'")
    findings = [finding(item, number + 1, True) for number, item in enumerate(evidence.pop("findings"))]
    document = {
        "asset": asset_id,
        "limits": limits(data),
        "stop_when": str(data.get("stop_when", "No open error, and the reviewer approves"))[:400],
        "started_at": time.time(),
        "evidence": evidence,
        "findings": findings[:MAX_FINDINGS],
        "iterations": [],
    }
    record_id = registry.add_record("review", f"asset:{asset_id}", document)
    return summary(registry.record(record_id))


def summary(record: dict, *, full: bool = True) -> dict:
    data = record["data"]
    counts: dict[str, int] = {}
    for item in data["findings"]:
        if item["state"] == "open":
            counts[item["severity"]] = counts.get(item["severity"], 0) + 1
    result = {
        "review": record["id"],
        "asset": data["asset"],
        "status": record["status"],
        "open_findings": counts,
        "attempts": f"{len(data['iterations'])}/{data['limits']['max_attempts']}",
    }
    if full:
        result.update(
            {
                name: data[name]
                for name in ("stop_when", "evidence", "findings", "iterations", "decision")
                if name in data
            }
        )
    return result


def update(registry: Registry, record: dict, data: dict) -> dict:
    """Add findings, change the state of some, or close the review with a decision."""
    if set(data) - {"add", "set", "decision", "reviewer", "kind", "notes"}:
        raise _invalid("'data' takes add, set, decision, reviewer, kind and notes")
    if record["status"] not in OPEN:
        raise conflict(f"The review is {record['status']}")
    document = record["data"]
    findings = document["findings"]
    for raw in data.get("add", []):
        if len(findings) >= MAX_FINDINGS:
            raise _invalid(f"A review holds at most {MAX_FINDINGS} findings")
        findings.append(finding(raw, len(findings) + 1, False))
    known = {item["id"]: item for item in findings}
    for finding_id, state in data.get("set", {}).items():
        if finding_id not in known or state not in STATES:
            raise _invalid(f"'set' maps finding IDs ({', '.join(list(known)[:8])}) to {', '.join(STATES)}")
        known[finding_id]["state"] = state
    status = None
    if (decision := data.get("decision")) is not None:
        if decision not in ("approved", "rejected"):
            raise _invalid("'decision' is 'approved' or 'rejected'")
        reviewer, notes = data.get("reviewer"), data.get("notes")
        if data.get("kind") not in ("human", "agent") or not reviewer or not notes:
            raise _invalid("A decision needs 'reviewer', 'kind' (human or agent) and 'notes'")
        blocking = [item["id"] for item in findings if item["state"] == "open" and item["severity"] == "error"]
        if decision == "approved" and blocking:
            raise conflict(f"Open errors remain ({', '.join(blocking[:8])}); fix or explicitly reject them first")
        document["decision"] = {
            "decision": decision,
            "reviewer": str(reviewer)[:100],
            "kind": data["kind"],
            "notes": str(notes)[:2000],
            "at": time.time(),
        }
        status = decision
    return summary(registry.update_record(record, status=status))


def check_budget(record: dict) -> None:
    """Refuse another correction once the attempts or the time given at the start are used up."""
    data = record["data"]
    if record["status"] not in OPEN:
        raise conflict(f"The review is {record['status']}")
    if len(data["iterations"]) >= data["limits"]["max_attempts"]:
        raise conflict(
            f"All {data['limits']['max_attempts']} attempts are used. Decide on what is there, or open a new review"
        )
    spent = (time.time() - data["started_at"]) / 60
    if spent > data["limits"]["max_minutes"]:
        raise conflict(f"The review's {data['limits']['max_minutes']} minutes are over")
    if data["iterations"] and "after" not in data["iterations"][-1]:
        raise conflict("The last correction was not checked yet; use action 'review_check' first")


def merge(document: dict, evidence: dict) -> dict:
    """After a correction: what the checks no longer find is fixed, what they newly find is added."""
    current = [finding(item, 0, True) for item in evidence.pop("findings")]
    present = {key(item) for item in current}
    known = {key(item): item for item in document["findings"]}
    fixed = [
        item["id"]
        for item in document["findings"]
        if item["objective"] and item["state"] == "open" and key(item) not in present
    ]
    for item in document["findings"]:
        if item["id"] in fixed:
            item["state"] = "fixed"
    new = []
    for item in current:
        if (before := known.get(key(item))) is not None:
            if before["state"] == "fixed" and before["id"] not in fixed:
                before["state"] = "open"
                new.append(before["id"])
            before["evidence"] = item["evidence"]
            continue
        if len(document["findings"]) < MAX_FINDINGS:
            item["id"] = f"f{len(document['findings']) + 1}"
            document["findings"].append(item)
            new.append(item["id"])
    document["iterations"][-1].update(after=evidence, fixed=fixed, new=new, checked_at=time.time())
    return document
