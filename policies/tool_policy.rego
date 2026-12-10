package agentforge.tools

import rego.v1

# Tool-call authorization and parameter constraints.
#
# Input:  {"tool": "...", "args": {...}, "risk_level": "low|medium|high",
#          "agent_id": "..."|null, "settings": {"http_allowlist": [...]}}
# Output: {"allow": bool, "rule": "...", "reason": "..."}
#
# The in-process Python rules in app/tools/policy/engine.py mirror these constraints and
# remain the fallback when the OPA sidecar is unavailable (see ADR 0010).

default allow := true

# Every denial appends a rule name; the decision reports the first one in sorted order.
reasons contains "sql_read_only" if {
	input.tool == "sql_query"
	is_string(input.args.sql)
	re_match(`(?i)\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|merge|upsert)\b`, input.args.sql)
}

reasons contains "file_path_guard" if {
	input.tool == "file_read"
	is_string(input.args.path)
	re_match(`(^/|\.\.|/etc|/proc|/sys|~)`, input.args.path)
}

reasons contains "http_domain_guard" if {
	input.tool == "http_fetch"
	is_string(input.args.url)
	count(split(input.args.url, "//")) > 1
	authority := split(split(input.args.url, "//")[1], "/")[0]
	host := split(authority, ":")[0]
	not host_allowed(host)
}

reasons contains "high_risk_requires_agent" if {
	input.risk_level == "high"
	object.get(input, "agent_id", null) == null
}

host_allowed(host) if {
	some allowed in input.settings.http_allowlist
	host == allowed
}

host_allowed(host) if {
	some allowed in input.settings.http_allowlist
	endswith(host, concat("", [".", allowed]))
}

allow := false if {
	count(reasons) > 0
}

rule := sort(reasons)[0] if {
	count(reasons) > 0
}

rule := "default_allow" if {
	count(reasons) == 0
}

reason := {
	"sql_read_only": "SQL must not contain DDL/DML",
	"file_path_guard": "path leaves the sandbox",
	"http_domain_guard": "domain not allow-listed",
	"high_risk_requires_agent": "high-risk tool requires an agent identity",
	"default_allow": "no constraint fired",
}[rule]

decision := {"allow": allow, "rule": rule, "reason": reason}