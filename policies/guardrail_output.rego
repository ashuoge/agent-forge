package agentforge.guardrail.output

import rego.v1

# Default decision is to release the model answer to the caller.
default allow := true

# Hold back answers that look like they leaked a secret.
deny contains reason if {
	contains(input.text, "BEGIN RSA PRIVATE KEY")
	reason := "secret_leak_suspected"
}

deny contains reason if {
	re_match(`(?i)api[_-]?key\s*[:=]\s*[A-Za-z0-9]{16,}`, input.text)
	reason := "credential_leak_suspected"
}
