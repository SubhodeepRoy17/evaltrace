# Reporting a security vulnerability

Please report suspected vulnerabilities privately. Examples include a credential
that survives redaction, sensitive data exposed in a report, or an MCP tool call
that reaches a live server during replay.

## Contact the maintainer

Use the **Email** link on [Subhodeep Roy’s portfolio](https://my-portfolio-qyi7.vercel.app/)
to send a private message with the subject `[EvalTrace security] Brief summary`.
Keep the subject free of sensitive details. If you need an encrypted channel,
ask the maintainer to arrange one before sending a reproduction.

Keep vulnerability details out of public issues, pull requests, comments,
and CI logs. If you cannot reach the maintainer by email, open a public issue
asking only for a private security contact.

## What to include

- Affected EvalTrace version or commit, Python version, and operating system.
- The affected path, such as recording, replay, the MCP proxy, or report generation.
- Expected behavior, observed behavior, and who or what could be affected.
- A minimal local reproduction using fake credentials and synthetic data.
  For redaction, identify the field and output where the dummy value appeared.
  For MCP, include the proxy mode and a sanitized request and response from a mock server.
- Any workaround you found and a way to contact you privately.

Never send real tokens, production cassettes, private keys, or personal data.
Review any attachments manually. A clean `evaltrace doctor` result cannot rule
out a redaction bypass.

## If a credential was exposed

Revoke or rotate it with the provider promptly. Restrict access to affected
reports, artifacts, and logs. Tell the maintainer where the exposure occurred
without copying the credential into the report.

Please coordinate disclosure with the maintainer so the issue can be assessed,
fixed, and communicated to affected users before technical details become public.
