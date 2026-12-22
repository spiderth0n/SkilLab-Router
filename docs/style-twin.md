# Style-twin dashboard step

**Status: skeleton, on the SkilLab-Router-V1 branch.** Sample data only; nothing is merged to main.

The Router hosts step 3 of the [style-twin pipeline](https://github.com/spiderth0n/SkilLab/blob/SkilLabV1/docs/style-twin/README.md):
SkilLab-capture and SkilLab-modulator (root SkilLab, branch `SkilLabV1`) build a Style Profile and a
Proficiency Vector, the Router shows them for review, and the hub (branch `SkilLab-hub-V1`) writes a local
draft of the custom skill.

## What the dashboard shows

- the **style summary** (each trait with its confidence);
- the **deciphered prompting level** (beginner, intermediate, advanced);
- the **ranked candidate skills** (prompt cleaner, style coder, style author, style reviewer, style tester);
- **style conflicts**, where signals disagree.

The user can **confirm** the profile as shown or **edit** it: accept or reject candidate skills, change trait
values, and pick a runtime policy (`off`, `suggest-only` (default), `apply-with-confirm`, `auto-apply-in-scope`).

## Doors

| Door | How |
|---|---|
| Dashboard | `/app/style-twin.html` (linked from the `/app/` header) |
| HTTP | `GET /v1/style-twin/dashboard`, `POST /v1/style-twin/review`, `POST /v1/style-twin/consent`, `POST /v1/style-twin/package` |
| CLI | `skillab-router style-twin show`, `skillab-router style-twin review --accept style-coder --trait comments=few-comments`, `skillab-router style-twin package` |
| MCP | `style_twin_dashboard`, `style_twin_review`, `style_twin_package` |
| Python | `from skillab_router.styletwin import REVIEW` |

Every response ends with next options.

## Audit log

Key events go to the existing local audit log (`auditlog.py`), with new event types:
`style_twin_consent_granted`, `style_twin_consent_revoked`, `style_twin_profile_generated`,
`style_twin_reviewed`, `style_twin_package_requested`. `SKILLAB_AUDIT_LOG=off` turns logging off.

## Packaging

`POST /v1/style-twin/package` only records the request and hands off to the hub. The hub writes a local draft;
nothing is published, no pull request is opened and nothing is imported into SkilLab-SKILLS. Real packaging
and release stay paused until the owner says otherwise.

Guardrails: [guardrails.md](https://github.com/spiderth0n/SkilLab/blob/SkilLabV1/docs/style-twin/guardrails.md).
