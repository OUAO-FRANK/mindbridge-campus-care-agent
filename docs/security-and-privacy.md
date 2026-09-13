# Security And Privacy Boundary

## Data classes

| Data | Purpose | Default access | Public response |
| --- | --- | --- | --- |
| Raw chat message | Conversation continuity and counselor workflow | Student owner and authorized admin workflow | Never returned to student observability metadata |
| Sanitized input | Model prompt, short-term memory, trace review | Runtime and admin trace view | Excerpts only |
| Psychological report | Risk workflow and counselor handoff | Admin only | Never exposed to the student |
| Risk case and notes | Human follow-up lifecycle | Admin/counselor only | Status and audit metadata only |
| Tool audit | Explain Excel/case/alert decisions | Admin/operations | Not exposed to the student |

## Current safeguards

- Passwords use salted PBKDF2-HMAC-SHA256; legacy development hashes upgrade after a successful login.
- Demo users are seeded only for `development`, `demo`, or `test` environments.
- Production startup rejects the demo-user flag and the default database credentials.
- Student SSE metadata contains safe step labels and knowledge excerpts, not risk levels, prompts, or private agent payloads.
- Admin conversation and report views sanitize common phone, email, and identity-card identifiers. The public demo does not expose a raw-conversation endpoint; any future raw access must use a separate role, explicit confirmation, and an audit record.
- Knowledge uploads are limited to Markdown, text, and PDF files with byte, page, and extracted-text limits.

## Deployment requirements

This repository does not implement an automatic retention/deletion scheduler. A production deployment must define and enforce retention periods, access reviews, audit export, encryption at rest, TLS termination, incident response, and local crisis-handling obligations. Do not use real student data in the demo environment.

The demo bootstrap uses SQLAlchemy `create_all` for a fresh local schema. Before upgrading an existing production database, add and run a versioned migration (for example, Alembic) for the new foreign keys, turn identifiers, and queue uniqueness constraints.
