# Security policy

## Reporting a vulnerability

Please report security issues privately to **support@empowsec.com** with "Security" in the subject.
Do not open a public issue, discussion or pull request for a security problem.

Include what you found, where (file, function or version), how to reproduce it and what an attacker
could do with it. We confirm receipt within three business days and keep you informed until the
issue is resolved. Please give us reasonable time to release a fix before you disclose the issue.

This covers the code in this repository. For issues in the empowsec service itself, use the same
address.

## How the tool handles credentials and data

- Secrets come only from environment variables or from files named by `<NAME>_FILE` variables
  (`EMPOWSEC_API_KEY`, `EMPOWSEC_CLIENT_SECRET`, `ENTRA_CLIENT_SECRET`, the Google service account
  key). The configuration file refuses keys that look like secrets.
- Secrets and access tokens are never printed or logged; `Authorization` headers are redacted in
  debug output, and HTTP logging (`-vv`) never includes headers or bodies.
- TLS certificate verification is always on, redirects are not followed, every request has a
  timeout, and Microsoft Graph paging links are followed only to the Graph host.
- Directory access is read-only (Microsoft Graph `User.Read.All`, `GroupMember.Read.All`; Google
  `admin.directory.user.readonly`, `admin.directory.group.member.readonly`).
- Reports and the optional state file contain e-mail addresses. Reports are created readable by
  their owner only where the operating system supports it; keep them in a protected location and
  delete old ones.
- The tool sends no telemetry. It talks only to your directory and the empowsec API.

## Supported versions

Only the latest release receives fixes.
