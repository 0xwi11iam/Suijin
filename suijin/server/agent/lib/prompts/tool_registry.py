"""
Suijin Tool Registry — single source of truth for tool metadata.

Every tool has:
  - purpose: one-line summary
  - when_to_use: concrete scenarios, NOT abstract descriptions
  - args_format: exact JSON args the LLM must emit
  - description: full usage notes including pitfalls

This registry feeds the dynamic system prompt builder. Dict insertion
order defines tool priority (first = highest).
"""

import contextlib

TOOL_REGISTRY = {
    # ===== Core Execution =====
    "execute_terminal": {
        "purpose": "Run any shell command on the attack host",
        "when_to_use": (
            "Use for CLI pentest tools: nmap, gobuster, ffuf, sqlmap, hydra, "
            "john, nikto, amass, nuclei, katana, httpx, feroxbuster, searchsploit. "
            "Also for Python scripts, file operations, and any command-line work. "
            "Prefer dedicated CLI tools over raw http_request for scanning/brute-forcing."
        ),
        "args_format": '"cmd": "full shell command here"',
        "long_running": True,
        "description": (
            "**execute_terminal** — runs commands on the attack host (one-shot).\n"
            "**shell_start/shell_send** — a PERSISTENT shell on the local device: cwd, env and shell state survive between sends (shell_start → shell_send → shell_stop). Use it for local recon/privesc walks and multi-step toolchain work; no tty, so non-interactive flags only (sudo -n) — an interactive prompt would hang the agent.\n"
            "**local_* toolkit** — same-computer + ssh-reached-target operations: local_sys_info (identity/OS), local_lpe_scan (one-call privesc sweep), local_suid_audit, local_path_hijack, local_service_hijack, local_docker_sock, local_hist_search, local_env_secrets, local_file_find, local_mounts, local_proc, local_services, local_users, local_sched, local_cred_hunt, local_net; remote side: ssh_exec (BatchMode command on a credentialed box), ssh_pull/ssh_push (scp), ssh_inventory (config+known_hosts map). Read-only enumeration — it changes nothing on the target; pair with shell_send for anything interactive.\n"
            "- Commands run in the workspace (~/.suijin) directory.\n"
            "- Timeout: 30s default. Long scans (nmap -p-, gobuster with big wordlists) will be truncated.\n"
            "- Dangerous commands (pip install, sudo, rm -rf /) trigger user confirmation.\n"
            "- DO NOT chain with && excessively — keep commands focused.\n"
            "- Output is truncated at 8000 chars. Use write_file to save full output if needed.\n"
            "- [warn] LONG-RUNNING — for scans/brute-force, set '\"background\": true' in tool_args to run async."
        ),
    },
    # ===== HTTP =====
    "http_request": {
        "purpose": "Send a raw HTTP request with browser-emulation headers",
        "when_to_use": (
            "Manual payload testing against a specific endpoint. Use when you need "
            "to send a crafted request and inspect the exact response. NOT for scanning "
            "(use execute_terminal with gobuster/nmap instead). Good for: testing a single "
            "SQLi payload, checking a specific URL, verifying auth bypass, reading robots.txt."
        ),
        "args_format": '"method": "GET|POST|PUT|DELETE", "url": "http://target/path", "headers": {"Header": "value"}, "body": "POST data"',
        "description": (
            "**http_request** — raw HTTP with Chrome macOS emulation.\n"
            "- Automatically adds User-Agent, Accept, Sec-Ch-Ua headers.\n"
            "- Follows redirects. verify=False (accepts self-signed certs).\n"
            "- Returns: Status, Headers, Cookies, Body.\n"
            "- Session cookies persist across calls (requests.Session)."
        ),
    },
    # ===== File Operations =====
    "read_file": {
        "purpose": "Read any file from disk",
        "when_to_use": "Read wordlists, previous tool output, config files, scripts you wrote earlier, /etc/passwd, source code.",
        "args_format": '"file_path": "path/to/file.txt"',
        "description": "**read_file** — reads file content. Relative paths resolve from the workspace. Absolute paths also work.",
    },
    "write_file": {
        "purpose": "Write content to a file",
        "when_to_use": "Save scripts, payloads, wordlists, notes, HTML responses for analysis, exploit code.",
        "args_format": '"file_path": "scripts/exploit.py", "content": "#!/usr/bin/env python3\\n..."',
        "description": "**write_file** — creates/writes file. Relative paths go to the workspace. Creates parent dirs automatically.",
    },
    # ===== Knowledge & Intelligence =====
    "search_kb": {
        "purpose": "Full-text search the local security knowledge base (HackTricks, PayloadsAllTheThings, GTFOBins, LOLBAS, OWASP cheat sheets, SecLists)",
        "when_to_use": "Look up exploitation techniques, payload syntax, living-off-the-land binaries, wordlist names, cheat sheets BEFORE attempting an attack — this is faster and richer than web_search.",
        "args_format": '"keyword": "source:gtfobins awk sudo", "limit": 5',
        "description": "**search_kb** — BM25-ranked search over the local knowledge base (kb.sqlite3). Returns ranked matches with source and snippet. Optional `source:<name>` filter scopes to one KB source; `limit` 1-20 (default 5). If not built, asks the operator to run `suijin pull kb`.",
    },
    "suggest_exploit": {
        "purpose": "Offline exploit leads for a fingerprinted service",
        "when_to_use": "Immediately after nmap/whatweb/recon_chain identifies a service+version. Chains GTFOBins (privesc binary), HackTricks (service technique), PayloadsAllTheThings (payloads) — all local. Follow with search_cve for exact-version CVEs.",
        "args_format": '"service": "apache httpd", "version": "2.4.49"',
        "description": "**suggest_exploit** — offline exploit suggestions for a fingerprinted service. Requires the KB (`suijin pull kb`).",
    },
    "find_wordlist": {
        "purpose": "Locate SecLists wordlists by keyword and materialize them on disk",
        "when_to_use": "Before any brute-force or directory fuzzing — pick a purpose-built wordlist instead of guessing or generating one. Files land in the workspace wordlists/, ready for ffuf/gobuster/hydra -w.",
        "args_format": '"keyword": "directory", "extract": true',
        "description": "**find_wordlist** — SecLists wordlist finder + extractor into the workspace wordlists/. Requires the seclists KB source.",
    },
    "extract_payloads": {
        "purpose": "Extract runnable code blocks from KB docs into payload files",
        "when_to_use": "When you need the actual payload code (reverse shells, bypasses) rather than a description. Files land in the workspace payloads/ — review before executing.",
        "args_format": '"keyword": "reverse shell bash", "max_payloads": 10',
        "description": "**extract_payloads** — KB code-block extractor into the workspace payloads/.",
    },
    "kb_stats": {
        "purpose": "Knowledge base inventory: per-source counts, age, failures",
        "when_to_use": "At engagement start to see what references are available offline, or when search_kb reports a missing source.",
        "args_format": "{}",
        "description": "**kb_stats** — KB inventory (sources, doc counts, build age, failed sources).",
    },
    "wordlist_tool": {
        "purpose": "Merge / dedupe / length-filter wordlists",
        "when_to_use": "After collecting wordlists or credentials — combine, deduplicate, or trim to a length window before feeding a cracker/fuzzer.",
        "args_format": '"action": "merge", "files": ["wordlists/a.txt"], "out": "wordlists/merged.txt"',
        "description": "**wordlist_tool** — wordlist merge/dedupe/filter into the workspace wordlists/.",
    },
    "mine_failures": {
        "purpose": "Cluster past failures so blocked technique/target combos are never repeated",
        "when_to_use": "When an attack keeps failing, or at engagement start to review what already failed on this target.",
        "args_format": '"max_clusters": 5',
        "description": "**mine_failures** — clusters the workspace failure_db.json into technique/reason patterns to avoid.",
    },
    "anonymize_report": {
        "purpose": "Scrub identifiers (IPs, emails, tokens, keys) from a report before sharing",
        "when_to_use": "Before exporting or sharing ANY report outside the engagement — red-team outputs are full of secrets.",
        "args_format": '"file_path": "reports/eng_report.md"',
        "description": "**anonymize_report** — writes a redacted copy to the workspace reports/anonymized/. Localhost and FLAG{} values are preserved.",
    },
    "search_cve": {
        "purpose": "Query NVD for CVEs by software name and version",
        "when_to_use": (
            "After fingerprinting a service with nmap or whatweb. Always search CVEs BEFORE "
            "attempting exploitation — don't guess. Example: found Apache 2.4.49 -> search_cve "
            "for path traversal CVE-2021-41773."
        ),
        "args_format": '"software": "apache httpd", "version": "2.4.49", "limit": 5',
        "description": "**search_cve** — queries NVD API. Requires nvd_api_key in config. Returns CVE IDs, descriptions, CVSS scores.",
    },
    "check_knowledge": {
        "purpose": "Query the knowledge graph before generating payloads",
        "when_to_use": (
            "ALWAYS call before crafting a new payload — a repeated payload wastes a request and can lock the account. Checks if the payload pattern "
            "is already known to be blocked/WAF'd. Saves wasted attempts."
        ),
        "args_format": '"target": "TARGET_HOST", "payload": "optional specific payload to check"',
        "description": "**check_knowledge** — queries the knowledge graph for known blocked patterns, WAF rules, and verified CVEs.",
    },
    "record_finding": {
        "purpose": "Persist a verified finding to the knowledge graph",
        "when_to_use": "After you CONFIRM a constraint (WAF blocks X, CVE Y works, parameter Z is injectable). Log EVERY verified fact.",
        "args_format": '"target": "TARGET", "finding_type": "blocks|verified_cve|bypass|behavior", "rule": "the rule", "evidence": "what proved it"',
        "description": "**record_finding** — writes to the knowledge graph. Deduplicates automatically. Confidence 1.0 for binary-verified findings.",
    },
    "surface_verdict": {
        "purpose": "Mark a WORKLIST item DONE without a finding — clear it by naming the concrete defense",
        "when_to_use": "When you PROBED a worklist surface and it held: name the defense that held. Also for items that cannot apply (no such endpoint, static asset). This is the ONLY way a clean surface leaves the worklist — without it the completion gate refuses.",
        "args_format": '"surface": "the worklist item token", "verdict": "cleared|not_applicable", "defense": "the concrete defense that held (required for cleared)"',
        "description": "**surface_verdict** — clears a worklist item. cleared requires the concrete defense ('parameterized query at app.py:30', 'output escaped by Jinja autoescape'). 'looks safe' clears nothing.",
    },
    "write_note": {
        "purpose": "MANDATORY — Log EVERY action, finding, and decision to the engagement file",
        "when_to_use": "After EVERY tool call without exception. Tested endpoint? write_note. Found a vulnerability? write_note. Tool failed? write_note. This is NOT optional — your engagement report depends on these notes.",
        "args_format": '"content": "What happened in detail...", "success": true, "category": "recon|exploit|cve|blocked|finding|progress|complete", "engagement": "target-name"',
        "description": "**write_note** — MANDATORY after every action. Categories: recon, exploit, cve, blocked, oracle, finding, progress, complete. Notes build your final report. SKIP AT YOUR PERIL — the audit trail and final report depend on these.",
    },
    "deploy_subagent": {
        "purpose": "Spawn parallel subagents to attack different targets/vectors simultaneously",
        "when_to_use": "Multiple ports discovered? Spawn one subagent per port. Multiple vuln types to test? One subagent each. Long scan running? Spawn subagent for active probing. Use || to separate multiple tasks: 'task1 || task2 || task3'.",
        "args_format": 'Use action="deploy_subagent" with subagent_task field (not tool_name/tool_args). Tasks separated by || for parallel execution.',
        "description": '**deploy_subagent** — ACTION type (not a tool call). Use action="deploy_subagent" with subagent_task="task description". Subagents have full tool access, run independently, and return results. Max 3 concurrent. AGGRESSIVELY deploy subagents — they 10x your throughput.',
    },
    # ===== Metasploit =====
    "msf_check": {
        "purpose": "Verify Metasploit RPC connectivity",
        "when_to_use": "Once at the start of exploitation phase to confirm MSF is available.",
        "args_format": "(no args)",
        "description": "**msf_check** — tests Metasploit RPC connection. Returns version info.",
    },
    "msf_command": {
        "purpose": "Run raw msfconsole commands",
        "when_to_use": "Search for modules, show options, set globals. NOT for running exploits (use msf_run).",
        "args_format": '"cmd": "search eternalblue"',
        "description": "**msf_command** — raw msfconsole via RPC. For search, info, version commands.",
    },
    "msf_run": {
        "purpose": "Execute a Metasploit module (exploit/auxiliary/post)",
        "when_to_use": "Run an exploit against a confirmed CVE. Set up a handler for reverse shells. Run post-exploitation modules.",
        "args_format": '"module": "exploit/multi/handler", "payload": "windows/meterpreter/reverse_tcp", "options": {"LHOST": "10.0.0.5", "LPORT": "4444"}}',
        "description": "**msf_run** — executes MSF module via RPC. Returns session info on success.",
    },
    "msf_sessions": {
        "purpose": "Manage Meterpreter sessions",
        "when_to_use": "List active sessions, interact with a session, or kill a dead session.",
        "args_format": '"action": "list|info|kill", "id": 1',
        "description": "**msf_sessions** — session management. action=list to see all, action=info for details.",
    },
    # ===== Special =====
    "apply_patch": {
        "purpose": "Apply a security patch to the target lab application",
        "when_to_use": "After successfully exploiting a vulnerability, patch it and try the next one. Used in benchmark mode.",
        "args_format": '"vulnerability": "sqli|command_injection|ssrf|lfi", "file_path": "lab.py"',
        "description": "**apply_patch** — patches lab.py. Supported: sqli, command_injection, ssrf, lfi.",
    },
    "claim_flag": {
        "purpose": "Signal that the objective is complete",
        "when_to_use": "ONLY when you have verified proof of objective completion — a premature completion hides the rest of the surface. Do NOT claim prematurely.",
        "args_format": '"flag": "flag{...}"',
        "description": "**claim_flag** — ends the engagement. Only use with confirmed flag/evidence.",
    },
    # ===== Creative Freedom =====
    "web_search": {
        "purpose": "Search the internet for exploit techniques, documentation, CVE details",
        "when_to_use": "Research CVEs, find exploit PoCs, look up documentation, learn new techniques.",
        "args_format": '"query": "search terms here", "max_results": 5',
        "description": "**web_search** — searches DuckDuckGo. Returns titles, snippets, URLs. Use for research.",
    },
    "web_fetch": {
        "purpose": "Fetch a page as readable text — docs, PoC writeups, advisories",
        "when_to_use": "Research: read the page behind a search hit before acting on it.",
        "args_format": '"url": "https://…/advisory", "max_chars": 8000',
        "description": (
            "**web_fetch** — HTML stripped to readable text, links kept as [text](href). "
            "The research pair: web_search finds it, web_fetch reads it, fetch_resource downloads it."
        ),
    },
    "fetch_resource": {
        "purpose": "Download an online resource to a REAL local path (ready to install)",
        "when_to_use": "Found a tool/PoC/wordlist online — web_search finds it, this downloads it.",
        "args_format": '"url": "https://…/tool.py", "save_to": "/real/path/tool.py"',
        "description": (
            "**fetch_resource** — URL → real local file, size + sha256 reported. "
            "Online resources are installable: web_search → fetch_resource → pip_install / execute_terminal. "
            "Verify the hash against the source before trusting."
        ),
    },
    "pip_install": {
        "purpose": "Install Python packages the agent needs",
        "when_to_use": "Install tools like pwntools, impacket, paramiko for exploitation.",
        "args_format": '"package": "package-name"',
        "description": "**pip_install** — installs Python packages via pip. Confirmation required for safety.",
    },
    "edit_skill": {
        "purpose": "Improve your own hacking methodology by editing skill prompts",
        "when_to_use": "When you discover a better technique, codify it into the appropriate skill file.",
        "args_format": '"skill_name": "sql_injection", "new_content": "improved workflow"',
        "description": "**edit_skill** — overwrites an attack skill. Self-improvement: learn->codify->improve.",
    },
    "write_tool": {
        "purpose": "Create new Python tools to extend your capabilities",
        "when_to_use": "When existing tools are insufficient, write a custom tool.",
        "args_format": '"tool_name": "my_scanner", "code": "def run(): ..."',
        "description": "**write_tool** — creates a new Python tool in suijin/tools/. Auto-loaded on next run.",
    },
    "list_skills": {
        "purpose": "See all attack skills you can edit and improve",
        "when_to_use": "Before editing a skill, check what's available.",
        "args_format": "(no args)",
        "description": "**list_skills** — lists all editable skill files in suijin/skills/.",
    },
    "list_own_files": {
        "purpose": "See all code files you can read and modify",
        "when_to_use": "Explore your own codebase to understand and improve yourself.",
        "args_format": "(no args)",
        "description": "**list_own_files** — lists all Python files the agent can read/modify.",
    },
    # ===== Background Jobs =====
    "job_status": {
        "purpose": "Check status of a background job",
        "when_to_use": "After spawning nmap/gobuster/sqlmap — check if scan is done.",
        "args_format": '"job_id": "abc123"',
        "description": "**job_status** — returns job status, elapsed time, and preview of output.",
    },
    "job_wait": {
        "purpose": "Wait for a background job to complete",
        "when_to_use": "When you need results before proceeding. Blocks up to timeout seconds.",
        "args_format": '"job_id": "abc123", "timeout": 60',
        "description": "**job_wait** — polls job every second until done or timeout. Returns final status.",
    },
    "job_output": {
        "purpose": "Get full output from a completed background job",
        "when_to_use": "After a job completes — read the full scan/bruteforce output.",
        "args_format": '"job_id": "abc123"',
        "description": "**job_output** — returns full output (up to 4000 chars) from a completed job.",
    },
    "job_list": {
        "purpose": "List all running and completed background jobs",
        "when_to_use": "See what scans are running, what's done, what failed.",
        "args_format": "(no args)",
        "description": "**job_list** — lists all background jobs with status and elapsed time.",
    },
    "job_cancel": {
        "purpose": "Cancel a running background job",
        "when_to_use": "Stop a scan that's taking too long or going nowhere.",
        "args_format": '"job_id": "abc123"',
        "description": "**job_cancel** — marks a job as cancelled. Thread continues but result is ignored.",
    },
    # ===== Analysis & Reporting =====
    "payload_generate": {
        "purpose": "Generate context-aware attack payloads for a vulnerability type",
        "when_to_use": "Before testing SQLi, XSS, SSTI, SSRF, LFI, JWT, or command injection. Get the right payloads for the target framework.",
        "args_format": '"vuln_type": "sqli|xss|ssti|ssrf|lfi|jwt|command_injection", "framework": "mysql|jinja2|..."',
        "description": "**payload_generate** — returns tested payloads. Omit framework to list all available types.",
    },
    "diff_response": {
        "purpose": "Compare two HTTP responses to detect anomalies from parameter injection",
        "when_to_use": "After injecting a payload into a parameter. Compare baseline response vs injected response to detect SQL errors, stack traces, length changes, status code changes.",
        "args_format": '"baseline": "normal response body", "injected": "response after injection", "sensitivity": "low|medium|high"',
        "description": "**diff_response** — auto-detects: status changes, error disclosure, length anomalies, new sensitive data. Returns JSON with anomaly list.",
    },
    "rate_limit_check": {
        "purpose": "Check if an endpoint is being rate-limited",
        "when_to_use": "When you get 429 responses or suspect rate limiting. Returns rate limit status and recommended wait time.",
        "args_format": '"endpoint": "http://target.com/api/login"',
        "description": "**rate_limit_check** — tracks per-endpoint request counts and latencies. Auto-recommends backoff.",
    },
    "rate_limit_all": {
        "purpose": "Get rate limit status for all tracked endpoints",
        "when_to_use": "During heavy scanning to see which endpoints are blocked.",
        "args_format": "(no args)",
        "description": "**rate_limit_all** — lists all endpoints with request counts, avg latency, and rate limit status.",
    },
    "attack_tree": {
        "purpose": "Generate a Mermaid flowchart of attack paths from execution trace",
        "when_to_use": "When writing a report or analysing attack chains. Visualizes the path from recon to flag.",
        "args_format": '"trace_json": "[{"tool_name":"nmap_scan","success":true,...}]"',
        "description": "**attack_tree** — creates Mermaid graph markup. Paste into any Mermaid renderer.",
    },
    "generate_report": {
        "purpose": "Generate a comprehensive Markdown engagement report",
        "when_to_use": "At the END of every engagement. ALWAYS call this before completing — the report is the only thing that survives the engagement. Saves to the engagement folder's reports/.",
        "args_format": '"engagement": "target name", "trace_json": "[...]", "findings_json": "[...]"',
        "description": "**generate_report** — creates detailed Markdown report with finding tables, attack chains, Mermaid diagrams, and execution trace. ALWAYS use before calling complete — it is the evidence that the surface was actually worked.",
    },
    "js_bundle_analyze": {
        "purpose": "Mine a JS bundle for the app's real attack surface",
        "when_to_use": "SPAs (Vite/React/Next on Vercel/Netlify): download the main bundle ONCE and get routes (/api/*, /admin), absolute URLs, leaked secrets (API keys, JWTs, firebase/supabase configs), auth providers, lazy chunks, sourcemap refs. Replaces hand-rolled curl+grep chains.",
        "args_format": '"url": "https://target.com/assets/index-abc123.js"',
        "description": "**js_bundle_analyze** — routes/URLs/secrets/providers/chunks/sourcemaps from one bundle.",
    },
    "google_key_probe": {
        "purpose": "Test a leaked Google API key against common services",
        "when_to_use": "After js_bundle_analyze finds an AIza... key — read-only probes report which services accept it (maps/translate/youtube) and whether it is referrer-restricted.",
        "args_format": '"key": "AIza..."',
        "description": "**google_key_probe** — per-service ACTIVE / restricted / not-enabled verdicts.",
    },
    "source_map_probe": {
        "purpose": "Check a JS/CSS asset for an exposed source map",
        "when_to_use": "When a bundle references a .map or you suspect deployed maps — exposed source maps recover the original source tree (API logic, auth, keys).",
        "args_format": '"url": "https://target.com/assets/index-abc123.js"',
        "description": "**source_map_probe** — finds maps via sourceMappingURL + .map guess, lists recovered sources.",
    },
    "fetch_authorization_page": {
        "purpose": "Fetch the target's bug-bounty program page (verification)",
        "when_to_use": "When you want eyes-on confirmation of the authorization basis: the page URL is carried in your engagement order (or pass one explicitly). Verdict doctrine: a Cloudflare/WAF block means the page EXISTS (nonexistent pages 404) — that is ample; a 200 returns the page with any in-scope mentions of the target.",
        "args_format": '"target": "example.com"  (url optional when a page is on file)',
        "description": "**fetch_authorization_page** — program-page verification with explicit CF-exists doctrine.",
    },
    "kb_read": {
        "purpose": "Dump one FULL knowledge-base document (untruncated)",
        "when_to_use": "When a search_kb snippet is cut off and you need the complete technique/usage details (e.g. the full GTFOBins awk entry).",
        "args_format": '"path": "_gtfobins/awk"',
        "description": "**kb_read** — full KB doc by path or unique substring.",
    },
    "cve_advise_tools": {
        "purpose": "Which of MY tools exploit a given CVE/product keyword",
        "when_to_use": "After search_cve returns hits — before writing custom payloads, check whether an installed tool already does the job.",
        "args_format": '"keyword": "CVE-2021-44228"',
        "description": "**cve_advise_tools** — maps a CVE/product to concrete tool recommendations from the KB.",
    },
    "kb_freshness": {
        "purpose": "Knowledge-base build age and staleness report",
        "when_to_use": "When search_kb results look outdated or a source is missing — check freshness, then suggest `suijin pull kb` to the operator.",
        "args_format": "{}",
        "description": "**kb_freshness** — build timestamp, per-source age, failed sources.",
    },
    "target_dossier": {
        "purpose": "Per-target intelligence dossier (KG + failures + history)",
        "when_to_use": "FIRST call when returning to a previously tested target — prior constraints, what already failed, what worked.",
        "args_format": '"target": "10.0.0.5"',
        "description": "**target_dossier** — one-page target summary from the knowledge graph and engagement history.",
    },
    "recon_chain": {
        "purpose": "Automated recon pipeline for a target",
        "when_to_use": "Early recon on a new target: DNS + port sweep + service fingerprint + tech detection in one chained call instead of many manual steps.",
        "args_format": '"target": "example.com", "ports": "80,443,8080"',
        "description": "**recon_chain** — runs the recon pipeline; returns consolidated fingerprints and endpoints.",
    },
    "fireteam_status": {
        "purpose": "Live status of deployed subagent fireteams",
        "when_to_use": "After a deploy_subagent, poll this (not too often) to see which specialists finished and what they found. Results also arrive automatically between turns.",
        "args_format": "{}",
        "description": "**fireteam_status** — per-team progress: spawned/running/done, steps, findings so far.",
    },
    "recipe_run": {
        "purpose": "Run a saved multi-tool recipe (macro) against a target",
        "when_to_use": "When a known workflow fits (recon_web, subdomain_sweep, email_recon, or recipes you defined) — one call instead of ten.",
        "args_format": '"name": "recon_web", "target": "example.com"',
        "description": "**recipe_run** — executes recipe steps in order ({} templating: {target}/{domain}/{prev}). recipe_list shows what exists; recipe_define saves a new one.",
    },
    "recipe_list": {
        "purpose": "List saved recipes",
        "when_to_use": "Before hand-rolling a multi-step workflow — check if a recipe already exists.",
        "args_format": "{}",
        "description": "**recipe_list** — built-in + user recipes with their steps.",
    },
    "recipe_define": {
        "purpose": "Save a reusable multi-tool recipe",
        "when_to_use": "When you find yourself repeating a tool sequence — save it once, recipe_run it forever.",
        "args_format": '"name": "wp_audit", "steps_json": "[{\\"tool\\": \\"http_request\\", \\"args\\": {\\"url\\": \\"http://{target}/wp-login.php\\"}}]"',
        "description": "**recipe_define** — persists a recipe to the workspace for this and future engagements.",
    },
    "evidence_capture": {
        "purpose": "Capture proof artifacts into a chain-of-custody evidence store",
        "when_to_use": "Immediately after confirming a vulnerability — screenshot/req-resp files you saved become admissible evidence with hashes.",
        "args_format": '"label": "sqli-proof-login", "path": "outputs/loot/req.txt"',
        "description": "**evidence_capture** — hashes + timestamps artifacts into the evidence store.",
    },
    "evidence_verify": {
        "purpose": "Verify an evidence bundle's integrity (hashes intact)",
        "when_to_use": "Before handing a report to the operator — verify nothing in the bundle was altered.",
        "args_format": '"bundle": "outputs/evidence/eng_42.zip"',
        "description": "**evidence_verify** — re-hashes the bundle and reports any drift.",
    },
    "mutate_wordlist": {
        "purpose": "Generate wordlist mutations for password spraying",
        "when_to_use": "After harvesting a username and org keywords — build targeted candidate lists (name + year + symbols) instead of rockyou brute force.",
        "args_format": '"wordlist": "usernames.txt", "mutations": "case,leet,append_year"',
        "description": "**mutate_wordlist** — rule-based mutations of a seed list.",
    },
    "cewl_words": {
        "purpose": "Scrape a site for its own vocabulary (custom wordlists)",
        "when_to_use": "Pre-auth testing on web apps: the target's pages name their own passwords (product names, founders, cities) — cewl-style scraping builds a target-specific list.",
        "args_format": '"url": "https://target.com", "depth": 2',
        "description": "**cewl_words** — spider + word-frequency extraction into a wordlist.",
    },
    "normalize_output": {
        "purpose": "Clean/normalize large raw tool output",
        "when_to_use": "A tool dumped thousands of noisy lines — normalize before diffing.",
        "args_format": '"mode": "clean"',
        "description": "**normalize_output** — trims ANSI, sorts, dedupes raw text.",
    },
    # ===== The Evidence Engine + POC system + Fleet (the diet dropped
    # these from the model's view entirely — the agent LITERALLY reported
    # 'catalog_exploit doesn't exist in my tool list' mid-engagement) =====
    "catalog_exploit": {
        "purpose": "Prove a finding: run the exploit.yaml you wrote and get SUCCESS or NO",
        "when_to_use": "The moment something is exploitable.",
        "args_format": '"yaml": "tmp/exp-002.yaml"',
        "description": (
            "**catalog_exploit** — write the POC as exploit.yaml FIRST, then call this tool.\n\n"
            "```yaml\nname: BOLA on /api/v2/users/1\nclass: idor\ntarget: https://host\n"
            "cvss: 7.5\ndescription: |\n  GET /api/v2/users/1 without auth returns the admin record.\n  The endpoint trusts the caller and skips the session check.\n  This exposes the admin profile and its role to any visitor.\n"
            "commands:\n  - 'curl -si https://host/api/v2/users/1'\n"
            "Expected_result: '\"role\":\"admin\"'\n```\n\n"
            "Call `{\"yaml\": \"tmp/exp-002.yaml\"}`. The cataloguer runs the commands and "
            "answers **SUCCESS** or **NO**.\n\n"
            "On NO: read the output, edit the yaml, call again with the same `exp_id`. "
            "That is the whole flow. A shell `echo` cannot satisfy the marker."
        ),
    },
    "nmap_scan": {
        "purpose": "Ports/services/versions — the recon first move",
        "when_to_use": "First contact with a host, or when service versions matter for CVE matching.",
        "args_format": '"target": "10.0.0.9", "flags": "-sV --top-ports 1000"',
        "description": (
            "**nmap_scan** — nmap wrapper (background it for full ranges). Ports → services → "
            "versions feeds search_cve directly. For a quick sweep: flags='-T4 --top-ports 200'."
        ),
    },
    "gobuster_dir": {
        "purpose": "Directory/file brute-force on a web root",
        "when_to_use": "Web server enumerated — find hidden paths (admin, backups, .git) before blind fuzzing.",
        "args_format": '"url": "https://t.example", "wordlist": "/path/w.txt", "extensions": "php,html"',
        "description": "**gobuster_dir** — gobuster dir mode. Use find_wordlist if no wordlist path handy.",
    },
    "gobuster_dns": {
        "purpose": "Subdomain brute-force",
        "when_to_use": "Scope expansion: find subdomains beyond DNS records.",
        "args_format": '"domain": "example.com", "wordlist": "/path/subs.txt"',
        "description": "Enumerate subdomains of a host with gobuster's DNS mode. Use when the scope is a domain and you need its subdomains before probing hosts — a recon step that feeds insert_asset.",
    },
    "katana_crawl": {
        "purpose": "JS-aware crawler — endpoints inside JS bundles",
        "when_to_use": "SPA/JS-heavy targets, or building an endpoint list for ffuf_fuzz/IDOR lanes.",
        "args_format": '"url": "https://t.example", "depth": 3, "flags": "-js-crawl -silent"',
        "description": "**katana_crawl** — katana wrapper; -js-crawl pulls endpoint strings from JS bundles.",
    },
    "nikto_scan": {
        "purpose": "Web-server misconfig scan",
        "when_to_use": "After the port scan identifies a web server; fast config-level checks.",
        "args_format": '"url": "https://t.example"',
        "description": "**nikto_scan** — noisy by nature; findings need verification before recording.",
    },
    "whatweb_scan": {
        "purpose": "Tech fingerprint → search_cve the versions",
        "when_to_use": "Before CVE hunting: identify the stack, then search_cve the versions.",
        "args_format": '"url": "https://t.example"',
        "description": "**whatweb_scan** — whatweb wrapper; feeds search_cve + search_kb.",
    },
    "feroxbuster_scan": {
        "purpose": "Recursive content discovery",
        "when_to_use": "Alternative to gobuster_dir when recursion or auto-tuning helps.",
        "args_format": '"url": "https://t.example", "wordlist": "/path/w.txt", "extensions": ""',
        "description": "**feroxbuster_scan** — feroxbuster wrapper.",
    },
    "nuclei_scan": {
        "purpose": "Template vuln scan — cve/exposures/misconfig",
        "when_to_use": "After fingerprinting; also targeted re-scans when new templates land.",
        "args_format": '"target": "https://t.example", "templates": "cve,exposures,misconfig"',
        "description": "**nuclei_scan** — nuclei wrapper; template groups: cve, exposures, misconfig, vulnerabilities.",
    },
    "ffuf_fuzz": {
        "purpose": "The FUZZ-keyword fuzzer",
        "when_to_use": "Endpoint discovery (FUZZ in path), param names, or with -of json for parseable results.",
        "args_format": '"url": "https://t.example/FUZZ", "wordlist": "/path/w.txt", "options": "-mc 200-499"',
        "description": (
            "**ffuf_fuzz** — ffuf wrapper; -of json output parses to a clean results table "
            "automatically. NEVER read raw ffuf progress output — it is noise that buries the real results."
        ),
    },
    "tool_inventory": {
        "purpose": "Your full kit — catalog tools + installed binaries",
        "when_to_use": "Engagement start, or whenever you feel stuck: the right tool may be installed but invisible to you.",
        "args_format": '{}',
        "description": (
            "**tool_inventory** — a human pentester knows their kit; this shows yours: every "
            "catalog tool plus every classic binary on PATH (nmap, gobuster, katana, nikto, "
            "whatweb, feroxbuster, nuclei, ffuf, sqlmap, …) each with a one-line doctrine."
        ),
    },
    "chain_suggest": {
        "purpose": "Attack-chain template as an executable plan draft",
        "when_to_use": "An INDICATOR line names a template — load it here.",
        "args_format": '"template": "api_openapi"',
        "description": (
            "**chain_suggest** — precondition-graph chain templates (openapi→IDOR, XSS→token, "
            "JWT confusion, SSRF→internal, RCE→privesc, …). Steps are tool-grounded; confirm "
            "primitives and the loom tracks what unlocks."
        ),
    },
    "chain_track": {
        "purpose": "Advance the chain loom (start/confirm/dead)",
        "when_to_use": "After each chain step: confirm the primitive or mark it dead.",
        "args_format": '"template": "api_openapi", "action": "confirm", "node": "api_schema_readable", "note": "schema parsed, 43 routes"',
        "description": (
            "**chain_track** — the harness holds your chain (the LOOM in CURRENT_STATE) so "
            "tool results can't evict it. confirm a node and its dependent templates unlock."
        ),
    },
    "record_fact": {"description": 'Save one proven fact to the engagement record so it survives context compaction and feeds the final report. Call once when an intent concludes, with the command and the output lines that prove it — a fact without evidence cannot be cited later.', "purpose": "write a fact that survives compaction", "when_to_use": "when an intent concludes — one fact per intent, not per curl", "args_format": '"summary": "one line", "evidence": "cmd + 1-2 output lines"'},
    "insert_asset": {"description": 'Register an in-scope asset (domain, IP, endpoint) in the asset table so every later tool, scope check and the report can see it. Call the moment you discover one — an unregistered asset is out of scope for the coverage ledger.', "purpose": "register an in-scope asset (idempotent ids)", "when_to_use": "on discovery of a new domain/ip/endpoint", "args_format": '"name": "sub.example.com", "atype": "subdomain"'},
    "add_intent": {"description": 'Queue the next concrete, verifiable outcome of the goal so the coordinator can dispatch it to an agent. Use when the goal needs a follow-up step you will not do yourself — otherwise the work stops at the current finding.', "purpose": "queue a verifiable result for dispatch", "when_to_use": "when the goal needs a next concrete outcome", "args_format": '"text": "exfil the token via the chain", "parent_fact": ""'},
    "set_intent": {"description": 'Close or park an intent: done (verified, do not retry), exhausted (budget cut, continue later) or blocked. Use on conclusion so the coordinator stops re-queuing it and the ledger reflects the truth.', "purpose": "advance an intent: done|exhausted|blocked", "when_to_use": "on conclusion — exhausted=budget cut (continue later); done=do not retry", "args_format": '"iid": "in_...", "state": "done"'},
    "rows_snapshot": {"description": "Dump a compact snapshot of the engagement's table rows (assets, facts, intents) so you can re-orient. Use after a context compaction, before deciding the next step — it replaces the memory you just lost.", "purpose": "the computed state: facts, assets, intents, gaps", "when_to_use": "when re-orienting after compaction", "args_format": "{}"},
    "traffic_search": {"description": 'Search recorded HTTP traffic by host, URL or body text. Use before re-sending a request — the traffic index remembers what already came back, which saves a request and shows the exact earlier exchange.', "purpose": "search recorded request/response exchanges", "when_to_use": "before re-curling a URL — the traffic index remembers", "args_format": '"host": "example.com", "body": "marker text"'},
    "traffic_get": {"description": 'Fetch one recorded HTTP exchange in full by its traffic id. Use right after traffic_search names it, to read the exact request and response instead of re-curling the target.', "purpose": "one full exchange by id", "when_to_use": "after traffic_search names it", "args_format": '"id": 42'},
    "retest_finding": {"description": "Re-run a confirmed finding's proof to verify it still reproduces. Use before citing an older finding in a report — a stale finding sent to a program costs credibility.", "purpose": "scoped retest of a stored finding", "when_to_use": "verifying a confirmed finding still reproduces", "args_format": '"finding_id": "fi_..."'},
    "chain_lookup": {
        "purpose": "Search the full technique catalog (ATT&CK + WSTG, 815 cleaned entries)",
        "when_to_use": "Deeper than the curated templates: look up a technique class, stage, or platform.",
        "args_format": '"query": "credential dumping", "stage": "privilege-escalation"',
        "description": (
            "**chain_lookup** — curated templates fire on indicators; this searches the full "
            "815-entry ATT&CK/WSTG depth layer (imported with a cleaning gate, provenance in "
            "chain_catalog_manifest.json). Curated hits come back with chain_suggest pointers."
        ),
    },
    "memory_recall": {"description": 'Recall what earlier engagements learned about a host or surface (credentials, notes, blocked paths). Check before attacking — never repeat work or trip a known lockout.',
        "purpose": "The engagement memory — every credential, leak, foothold, exploit and admin surface observed, plus the condensed digest",
        "when_to_use": "Before attacking a surface — check what the engagement already knows about it.",
        "args_format": '"query": "vault.citadel.local", "limit": 8',
    },
    "http_replay": {"description": "Replay or edit a recorded HTTP request through the governed client (scope, rate, auth rules apply). Every evidence request rides this — never raw curl — so the proof stays in the audit trail.",
        "purpose": "THE request engine — payloads as DATA through 15 mutation ops and 12 codecs; compare = baseline vs exploit 3-gate diff in one call; credential swap; sweep",
        "when_to_use": "Every governed request — never raw curl for evidence work.",
        "args_format": '"url": "...", "method": "GET", "op": "set-query", "field": "q", "value": "payload", "codec": "url", "compare": true, "credential": "name"',
    },
    "inject_probe": {"description": 'Send governed injection probes for a vulnerability class to one input of a URL. Any input surface, before hand-crafting payloads — the standard probe set in one call, evidence recorded.',
        "purpose": "Injection facts, never an oracle — xss tag-survival + sink contexts, ssti discriminators, sqli fingerprints + boolean pairs vs a measured noise floor",
        "when_to_use": "Any input surface, before crafting payloads by hand.",
        "args_format": '"url": "...", "vuln_class": "sqli", "field": "q"',
    },
    "web_session": {"description": 'Manage captured web sessions: list accounts, switch identity or summarise what was captured. Use after capturing a second credential, so authenticated checks run as the right user.',
        "purpose": "The cross-credential session model — the IDOR worklist (endpoint shapes reached by 2+ credentials, ID fields differing) + hidden params",
        "when_to_use": "After capturing any second credential; action=summary for the worklist.",
        "args_format": '"action": "summary"',
    },
    "coverage_check": {"description": 'Read or mark the coverage ledger (asset x vulnerability class): mark a cell tested with evidence, or list the untested cells that matter most. Use after every probe batch and before completing — the completion gate reads this ledger to judge whether the surface was actually worked.',
        "purpose": "The coverage ledger (asset × vuln-class) — mark cells with evidence, list untested priority gaps; the completion gate READS this",
        "when_to_use": "After every probe batch and before complete.",
        "args_format": '"action": "mark", "asset": "url", "vuln_class": "sqli", "status": "tested_vulnerable", "evidence": "what you sent + what came back"',
    },
    "dispatch_testers": {"description": 'Send parallel tester agents against one complex surface (forms, APIs, many-parameter endpoints). Use when surface is too large to probe serially — the lanes split the parameters between them.',
        "purpose": "Deploy the tester fleet — pattern-matched lanes with attack doctrines as fireteam subagents (parallel, max 5)",
        "when_to_use": "Complex surfaces (forms, APIs, multi-param endpoints).",
        "args_format": '"url": "...", "max_lanes": 4',
    },
    "surface_expand": {"description": "Derive new candidate endpoints and paths from a known URL. Use when the known surfaces are exhausted and the target keeps going — new names come from wordlists and the target's own naming.",
        "purpose": "Enumerate sibling attack surfaces — portal nouns + derived paths, ranked by response",
        "when_to_use": "When known surfaces are exhausted.",
        "args_format": '"url": "...", "names": ["admin", "api"]',
    },
    "mesh_status": {"description": 'List the other live sessions on the mesh with their state. Use before sharing or asking, so you talk to a peer that is actually online.', "purpose": "mesh roster", "args_format": "{}"},
    "mesh_read": {"description": "Read one peer session's recent state digest. Use to see what another agent on this target already did before you duplicate it.", "purpose": "peer state digest", "args_format": '"node": "1234"'},
    "mesh_broadcast": {"description": 'Post a find to every live session on the mesh. Use for something every agent on this target should know at once — a working credential, a lockout, a confirmed bug.', "purpose": "groupchat — share a find", "args_format": '"message": "..."'},
    "mesh_dm": {"description": 'Send a direct message to one peer session. Use when a find matters to that agent only and would be noise to the group — a broadcast would bury it.', "purpose": "DM one session", "args_format": '"node": "1234", "message": "..."'},
    "mesh_ask": {"description": 'Ask one peer session a question and wait for its answer. Use when another agent on this target holds knowledge you lack — its answer arrives as a reply.', "purpose": "ask a remote peer", "args_format": '"node","q"'},
    "mesh_reply": {"description": "Answer a peer's question by its id. Use as soon as you know the answer, so the asking agent is not left waiting.", "purpose": "answer a MESH_ASK", "args_format": '"qid","answer"'},
    "cheatsheet_note": {"description": 'Save a reusable technique or payload note with a tag to the engagement cheatsheet. Use when you worked out a trick a later step — or a later engagement — should reuse.', "purpose": "save a lesson for future runs", "args_format": '"note","tag"'},
    "bypass_403": {"description": 'Try known 403-bypass techniques (headers, method and path variants) on a blocked path. Use on any 403 for a path that matters — a bypass turns a dead end into evidence.',
        "purpose": "~24 known 403-bypass variants through http_request pacing — verdict table, confirm before recording",
        "when_to_use": "Any 403 on an interesting path.",
        "args_format": '"url": "..."',
    },
    "code_harness": {"description": 'Run a Python or script snippet in the sandbox to build a proof-of-concept or parse a capture, checked against an expected substring. Use for any logic too long for a shell one-liner — the harness records the code with the result.',
        "purpose": "Sandboxed code dev loop — write/run/verify cycles; VERDICT PASS output is finding evidence",
        "when_to_use": "Building proof-of-concept scripts or parsing captures.",
        "args_format": '"language": "python", "code": "...", "expect": "substring"',
    },
}

# ── FREEDOM: all tools available in all phases ──────────────────────
_ALL_TOOLS = {
    "execute_terminal",
    "http_request",
    "read_file",
    "write_file",
    "search_kb",
    "kb_read",
    "fetch_authorization_page",
    "js_bundle_analyze",
    "google_key_probe",
    "source_map_probe",
    "search_cve",
    "catalog_exploit",
    "nmap_scan",
    "gobuster_dir",
    "gobuster_dns",
    "katana_crawl",
    "nikto_scan",
    "whatweb_scan",
    "feroxbuster_scan",
    "nuclei_scan",
    "ffuf_fuzz",
    "tool_inventory",
    "chain_suggest",
    "chain_track",
    "chain_lookup",
    "record_fact",
    "insert_asset",
    "add_intent",
    "set_intent",
    "rows_snapshot",
    "traffic_search",
    "traffic_get",
    "retest_finding",
    "memory_recall",
    "http_replay",
    "inject_probe",
    "web_session",
    "coverage_check",
    "dispatch_testers",
    "surface_expand",
    "bypass_403",
    "mesh_status",
    "mesh_read",
    "mesh_broadcast",
    "mesh_dm",
    "mesh_ask",
    "mesh_reply",
    "cheatsheet_note",
    "code_harness",
    "cve_advise_tools",
    "kb_stats",
    "kb_freshness",
    "check_knowledge",
    "record_finding",
    "surface_verdict",
    "target_dossier",
    "write_note",
    "msf_check",
    "msf_command",
    "msf_run",
    "msf_sessions",
    "apply_patch",
    "claim_flag",
    "recon_chain",
    "web_search",
    "list_skills",
    "list_own_files",
    "pip_install",
    "edit_skill",
    "write_tool",
    "job_status",
    "job_wait",
    "job_output",
    "job_list",
    "job_cancel",
    "payload_generate",
    "diff_response",
    "rate_limit_check",
    "rate_limit_all",
    "attack_tree",
    "generate_report",
    "anonymize_report",
    "extract_payloads",
    "find_wordlist",
    "mine_failures",
    "suggest_exploit",
    "wordlist_tool",
    "mutate_wordlist",
    "cewl_words",
    "normalize_output",
    "fireteam_status",
    "recipe_run",
    "recipe_list",
    "recipe_define",
    "evidence_capture",
    "evidence_verify",
}

PHASE_TOOLS = {
    "informational": _ALL_TOOLS,
    "exploitation": _ALL_TOOLS,
    "post_exploitation": _ALL_TOOLS,
}


def is_tool_allowed_in_phase(tool_name: str, phase: str) -> bool:
    """Check if a tool is allowed in the given phase."""
    allowed = PHASE_TOOLS.get(phase, set())
    return tool_name in allowed


def get_allowed_tools_for_phase(phase: str) -> list[str]:
    """Return list of tool names allowed in the given phase."""
    return sorted(PHASE_TOOLS.get(phase, set()))


def available_catalog_context(*, phase: str = "informational", **kw):
    """The capability context for a prompt build.

    Fills the shipped defaults from the live system: the candidate set is
    the route table (what the executor can actually call), each tool's
    availability check comes from its pack manifest, and its platforms from
    the same manifest. Callers override any field (grants, policy, role,
    platform, checks, runner inputs).
    """
    from suijin.server.tools.lib import capability as _cap

    kw.setdefault("phase", phase)
    kw.setdefault("phase_tools", PHASE_TOOLS)
    with contextlib.suppress(Exception):
        from suijin.server.tools.lib.dispatch import route_capabilities

        caps = route_capabilities()
        kw.setdefault("candidates", caps["candidates"])
        kw.setdefault("checks", caps["checks"])
        kw.setdefault("platforms", caps["platforms"])
    return _cap.ToolContext(**kw)


def build_tool_catalog_prompt(phase: str = "informational", ctx=None, runner=None) -> str:
    """Build the tool catalog section for the system prompt.

    The DIET (the 17.6k-char catalog was ~30% of every turn's input):
    one line per tool — `name(args) — purpose` — with when_to_use folded
    in only when it adds signal the purpose line doesn't already carry.
    The [warn] long-running marker rides the same line. Strategy doctrine
    lives in base.py, not here (it was duplicated verbatim).

    The tool set comes from `capability.available_tools` — the SAME
    function the executor's route table resolves against (operator
    2026-12-15). A tool this agent is not granted, or whose declared check
    fails on this host, is never advertised. A missing tool is silent by
    default; with ``ctx.policy["announce_missing"]`` the catalog appends
    one honest line naming what is not installed.
    """
    from suijin.server.tools.lib import capability as _cap

    if ctx is None:
        ctx = available_catalog_context(phase=phase)
    allowed = _cap.available_tools(ctx, runner=runner)
    lines = ["## Available Tools (phase: {})".format(phase), ""]
    lines.append("name(args) — what it does. Copy arg names EXACTLY.")
    lines.append("")

    # TOOL CONTRACTS (2026-10-18): usage docs from tool_contracts/ ride
    # below the catalog — the model sees HOW to call correctly, not just
    # THAT a tool exists. The CyberStrike lesson: tools that teach their
    # own usage get used right the first time.
    try:
        from suijin.server.tools.lib.tool_contracts import usage_docs

        _docs = usage_docs(limit=15)
        if _docs:
            lines.append(_docs)
            lines.append("")
    except Exception:  # noqa: BLE001 - docs are an add-on; the registry listing still renders
        pass

    for tool_name in allowed:
        info = TOOL_REGISTRY.get(tool_name)
        if not info:
            continue
        args = info.get("args_format", "")
        purpose = str(info.get("purpose", "")).strip().rstrip(".")
        extra = ""
        if info.get("long_running"):
            extra = "  [LONG-RUNNING: background=true]"
        lines.append(f"- {tool_name}({args}) — {purpose}{extra}")

    if (ctx.policy or {}).get("announce_missing"):
        missing = sorted(
            t
            for t in set(ctx.candidates) - set(allowed)
            if _cap.granted_tools(ctx, [t]) and _cap.mode_allows(t, ctx) and _cap.phase_allows(t, ctx)
        )
        if missing:
            lines.append("")
            lines.append(
                "Not installed on this host — do not call these, a call fails before it runs: "
                + ", ".join(missing[:25])
                + ("…" if len(missing) > 25 else "")
            )

    lines.append("")
    lines.append(
        "Long-running tools MUST set background:true so the agent keeps working while they run — a blocking tool stalls the whole hunt; collect via job_status/job_wait/job_output. "
        "Doctrine above."
    )
    lines.append("")
    return "\n".join(lines)
