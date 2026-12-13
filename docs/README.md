# TerraSync Documentation

Technical documentation for TerraSync, the Gemini-assisted civic complaint and resolution prototype. Start with the [project README](../README.md) for a quick start.

## Documentation map

| Document | Purpose |
|---|---|
| [SETUP.md](SETUP.md) | Local, Docker and environment setup |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Components, transactions, jobs and failure boundaries |
| [CIVIC_OPERATIONS.md](CIVIC_OPERATIONS.md) | Role matrix, workflow, location and SLA rules, upgrade and restore, isolated demo |
| [API.md](API.md) | Endpoint inventory and access rules |
| [AI.md](AI.md) | Gemini validation, confidence gating and fallback behaviour |
| [../GEMINI_SETUP.md](../GEMINI_SETUP.md) | Turning Gemini on and confirming it is running |
| [SECURITY.md](SECURITY.md) | Authentication, secrets, evidence and authorization boundaries |
| [TESTING.md](TESTING.md) | Offline, MySQL and browser tests, plus manual verification |
| [DEPLOYMENT.md](DEPLOYMENT.md) | Docker, Gunicorn, Caddy, operations worker and production checklist |
| [../VERCEL_DEPLOYMENT.md](../VERCEL_DEPLOYMENT.md) | Deploying the Flask app on Vercel |
| [OPERATIONS.md](OPERATIONS.md) | Database, CLI commands, SLA and SMS jobs, incident procedures |
| [DEMO.md](DEMO.md) | Isolated demo walkthrough |
| [MASTER_RELEASE.md](MASTER_RELEASE.md) | Operations-management release report and verification record |
| [../CHANGELOG.md](../CHANGELOG.md) | Release changelog |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Contribution guidelines |

## Core design principle

Gemini is an advisory analysis layer. It never receives a database write capability. Flask validates the model response, applies confidence and duplicate gates, and decides whether the ticket can be auto-routed or must go to a human queue.

## Source-of-truth rule

The implementation and tests are authoritative. Documentation must not claim live Twilio, cloud deployment, Hinglish recognition, distributed agents or production authentication unless those paths have been verified in the current environment.
