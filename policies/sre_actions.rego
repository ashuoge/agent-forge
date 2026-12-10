# SRE action authorization (M12). This file is the hard boundary: it decides the action
# level and whether the platform may execute it. The Python approver mirrors these rules
# for local/test runs and as a fallback when OPA is unreachable (see ADR 0011).
#
# The backend POSTs {"input": {...}} to /v1/data/agentforge/sre/decision and expects
#   {"allow": bool, "level": "L0|L1|L2|L3", "execute": bool, "ticket": bool,
#    "rule": str, "reason": str}
package agentforge.sre

import rego.v1

# Read-only diagnostics: run automatically, never mutate state.
read_only_actions := {
	"read_trace",
	"read_logs",
	"read_metrics",
	"read_changes",
	"read_sli",
	"read_incident",
}

# Advice only: the platform may suggest a runbook but must not execute anything.
suggest_actions := {
	"suggest_runbook",
	"propose_ticket",
}

# Low-risk remediation with a single-service blast radius, a rollback point and quota.
low_risk_actions := {
	"restart_pod",
	"scale_replicas",
	"disable_feature_flag",
	"rollback_behavior",
	"shift_traffic",
}

# High-risk changes are never executed by the agent; a ticket is created instead.
high_risk_actions := {
	"update_config",
	"update_schema",
	"update_policy",
	"delete_data",
	"rotate_secret",
	"modify_network_policy",
}

default decision := {
	"allow": false,
	"level": "L3",
	"execute": false,
	"ticket": true,
	"rule": "unknown_action",
	"reason": "action is not in the SRE allow-list; ticket required",
}

decision := {
	"allow": true,
	"level": "L0",
	"execute": true,
	"ticket": false,
	"rule": "read_only_auto",
	"reason": "read-only diagnostics run automatically",
} if input.action in read_only_actions

decision := {
	"allow": true,
	"level": "L1",
	"execute": false,
	"ticket": false,
	"rule": "suggestion_only",
	"reason": "advice is generated automatically but never executed",
} if input.action in suggest_actions

decision := {
	"allow": true,
	"level": "L2",
	"execute": true,
	"ticket": false,
	"rule": "low_risk_auto",
	"reason": sprintf("low-risk action allowed (quota %d/%d)", [input.daily_quota_used, input.daily_quota]),
} if {
	input.action in low_risk_actions
	input.blast_radius == "single_service"
	input.rollback_point == true
	input.daily_quota_used < input.daily_quota
}

decision := {
	"allow": false,
	"level": "L2",
	"execute": false,
	"ticket": true,
	"rule": "blast_radius_guard",
	"reason": "blast radius exceeds a single service",
} if {
	input.action in low_risk_actions
	input.blast_radius != "single_service"
}

decision := {
	"allow": false,
	"level": "L2",
	"execute": false,
	"ticket": true,
	"rule": "rollback_point_required",
	"reason": "no rollback point exists for this action",
} if {
	input.action in low_risk_actions
	input.blast_radius == "single_service"
	input.rollback_point != true
}

decision := {
	"allow": false,
	"level": "L2",
	"execute": false,
	"ticket": true,
	"rule": "daily_quota_exceeded",
	"reason": sprintf("daily automatic-action quota exhausted (%d/%d)", [input.daily_quota_used, input.daily_quota]),
} if {
	input.action in low_risk_actions
	input.blast_radius == "single_service"
	input.rollback_point == true
	input.daily_quota_used >= input.daily_quota
}

decision := {
	"allow": false,
	"level": "L3",
	"execute": false,
	"ticket": true,
	"rule": "l3_high_risk",
	"reason": "L3 action is forbidden for the agent; a human ticket is required",
} if input.action in high_risk_actions