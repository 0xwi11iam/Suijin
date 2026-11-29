Records a finding to the knowledge graph. Call after EVERY confirmed result — this is how institutional knowledge builds.

**Usage rules:**
- The `evidence` must be actual output (response body, command result), not a description
- Findings are keyed by target — cross-target credentials are auto-rejected
- Call this even for dead ends: "WAF blocks XSS on /search" is valuable knowledge

**`finding_type` is the SORT — it decides where the record lives on the operator's
map (Vulnerabilities vs Info). Choose honestly:**
- `verified_cve` / `bypass` — you DEMONSTRATED it: a payload ran, impact observed,
  a POC produced its expected result. These land under Vulnerabilities.
- `behavior` — observed and tested but HELD: the sink validated, the redirect was
  rejected, escaping was correct. Say the verdict in the rule ("NOT exploitable —
  Auth0 allowlist validated returnTo"). These land under Info, never Vulnerabilities.
- `false_positive` — looked like a bug, wasn't. Info.
- `blocks` / `rate_limit` / `waf` — defense intel. Info.

Never write "vulnerable" in a behavior record: if it held, say it held.
