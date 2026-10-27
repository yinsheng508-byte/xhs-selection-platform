"""Event-driven diagnosis, never an LLM call inside an account loop."""

from .models import now
from .redaction import clean


def record_failure(run, error):
    # An unresolved stage is one recovery unit. Changing the error text, target
    # or implementation must not grant another attempt before verified success.
    problem = run["stage"]
    count = 1 + sum(not i.get("resolved") and i["stage"] == run["stage"] for i in run["incidents"])
    run["faults"][problem] = count
    incident = {
        "incident_id": len(run["incidents"]) + 1,
        "at": now(),
        "same_problem_id": problem,
        "stage": run["stage"],
        "target": run.get("current_target", {}),
        "error_code": error.code,
        "details": clean(error.details),
        "attempt_count": count,
        "next_action": "human"
        if error.human
        else "escalate_to_claude"
        if count >= 2
        else "agent_correct_once",
        "checkpoint": {"generation": run["generation"], "stage": run["stage"]},
        "evidence_refs": [run["latest_evidence"]] if run.get("latest_evidence") else [],
        "expected": {"stage": run["stage"], "target": run.get("current_target", {})},
        "device": run.get("device"),
        "resolved": False,
        "implementation_history": run.get("implementation_history", []),
        "allowed_next_actions": [
            "inspect_safe_evidence",
            "reanchor_native_controls",
            "fix_compatible_adapter",
            "resume_checkpoint",
        ]
        if not error.human
        else ["human_platform_verification"],
    }
    run["incidents"].append(incident)
    run["run_state"] = "needs_human" if error.human else "needs_agent"
    run["next_action"] = incident["next_action"]


def can_resume(run):
    return not (
        run.get("incidents")
        and not run["incidents"][-1].get("resolved")
        and run["incidents"][-1]["next_action"] == "escalate_to_claude"
    )


def prepare_resume(run, note=None):
    escalated = not can_resume(run)
    if escalated and (not note or run["incidents"][-1].get("escalation_review")):
        from .models import RankingError

        raise RankingError("SAME_PROBLEM_ESCALATION_REQUIRED")
    if run.get("incidents") and not run["incidents"][-1].get("resolved"):
        incident = run["incidents"][-1]
        run["recovering_incident"] = incident["incident_id"]
        incident["repair_note"] = clean(note or "explicit resume after diagnosis")
        if escalated:
            incident["escalation_review"] = {
                "at": now(),
                "note": clean(note),
                "resume_consumed": True,
            }
        incident["resume_at"] = now()


def resolved(run, stage):
    matched = False
    for incident in run["incidents"]:
        if not incident.get("resolved") and incident["stage"] == stage:
            matched = True
            incident.update(resolved=True, resolved_at=now())
            run["faults"][incident["same_problem_id"]] = 0
    if matched:
        run.pop("recovering_incident", None)
        run.pop("next_action", None)
