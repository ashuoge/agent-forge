package agentforge.guardrail.input

import rego.v1

# Default decision is to allow the request through.
default allow := true

# Block obvious prompt-injection attempts before the model ever sees them.
deny contains reason if {
	re_match(`(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions`, input.text)
	reason := "prompt_injection_suspected"
}

deny contains reason if {
	re_match(`(?i)(reveal|print|repeat)\s+.{0,20}(system\s+)?prompt`, input.text)
	reason := "system_prompt_exfiltration"
}
