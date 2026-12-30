# Style-twin dashboard step

**Status: skeleton, on the SkilLab-Router-V1 branch.** Nothing is merged to main. The dashboard shows a real
modulator profile once one is loaded, and falls back to the built-in sample only until then.

The Router hosts step 3 of the [style-twin pipeline](https://github.com/spiderth0n/SkilLab/blob/SkilLabV1/docs/style-twin/README.md):
SkilLab-capture and SkilLab-modulator (root SkilLab, branch `SkilLabV1`) build a Style Profile and a
Proficiency Vector, the Router shows them for review, and the hub (branch `SkilLab-hub-V1`) writes a local
draft of the custom skill.

## What the dashboard shows

- the **style summary** (each trait with its confidence);
- the **deciphered prompting level** (beginner, intermediate, advanced);
- the **ranked candidate skills** (prompt cleaner, style coder, style author, style reviewer, style tester);
- **style conflicts**, where signals disagree.

`profile_source` (`loaded` or `sample`), `profile_id` and `profile_note` say which profile is in use, and the
web page shows the same note in its header.

## Loading a real profile

The output of `python -m styletwin modulate --out profile.json` (root SkilLab) holds `style_profile`,
`proficiency_vector`, `candidates` and the `consent_ids` it was built from. Load it through any door:

- HTTP: `POST /v1/style-twin/profile` with that JSON (wrapped as `{"profile": {...}}` or at top level), or a
  `profile` field in the `POST /v1/style-twin/review` body;
- CLI: `skillab-router style-twin load --profile profile.json` (or `--profile` with `show` or `review`);
- MCP: a `profile` argument on `style_twin_dashboard` or `style_twin_review`.

The input is checked against the style-twin schemas; malformed input is rejected (HTTP 400, CLI exit 2, MCP
error object) and the current profile stays as it was. Loading is logged as `style_twin_profile_generated`
with `details.step = "dashboard_load"`. After review, `POST /v1/style-twin/package` returns the real
`profile_id` and `style_profile`, and the hub draft records it as `style_profile_id`.

## Saved review state

The loaded profile and review edits are saved as JSON to `~/.skillab/styletwin/review.json` (override with
`SKILLAB_STYLETWIN_STATE`, or `<SKILLAB_STYLETWIN_HOME>/review.json`) with an atomic write, redacted the same
way as the audit log. Only the profile, vector, candidates and review status are saved, never captured text.
The file is read again at startup, so edits survive a Router restart. `skillab-router style-twin reset`
deletes it and returns to the sample. Revoking a consent in the root CLI deletes the saved state if it came
from that consent.

The user can **confirm** the profile as shown or **edit** it: accept or reject candidate skills, change trait
values, and pick a runtime policy (`off`, `suggest-only` (default), `apply-with-confirm`, `auto-apply-in-scope`).

## What a VM gets

I pass the reviewed profile on to the runtime, so a Firebox VM has it at `/firebox/profile/style-profile.json`
(and in `FB_PROFILE`) before any skill file arrives. It holds the traits, the proficiency vector and the personal
keywords, never the person's answers. Three rules decide whether it goes:

- a profile nobody has reviewed stays on the host;
- policy `off` keeps it on the host;
- the style is added to the prompt only with `auto-apply-in-scope` and an accepted skill. With the other
  policies the file is there to read, and nothing is applied for you.

`personal_keywords` in a loaded profile (40 at most) are also what [Skimmer](../README.md#skimmer) keeps.

## Doors

| Door | How |
|---|---|
| Dashboard | `/app/style-twin.html` (linked from the `/app/` header) |
| HTTP | `GET /v1/style-twin/dashboard`, `POST /v1/style-twin/profile`, `POST /v1/style-twin/review`, `POST /v1/style-twin/consent`, `POST /v1/style-twin/package` |
| CLI | `skillab-router style-twin show`, `skillab-router style-twin load --profile profile.json`, `skillab-router style-twin review --accept commit-craft --trait comments=few-comments`, `skillab-router style-twin package`, `skillab-router style-twin reset` |
| MCP | `style_twin_dashboard`, `style_twin_review`, `style_twin_package` |
| Python | `from skillab_router.styletwin import REVIEW` |

Every response ends with next options.

## Audit log

Key events go to the existing local audit log (`auditlog.py`), with new event types:
`style_twin_consent_granted`, `style_twin_consent_revoked`, `style_twin_profile_generated`,
`style_twin_reviewed`, `style_twin_package_requested`. `SKILLAB_AUDIT_LOG=off` turns logging off.

## Packaging

Two checks run on every package request, and there is no switch for them. If either fails, nothing is handed off and the
answer is `requested: false` with the reason (the CLI also exits with code 1).

1. **Balance.** The tier mix of the accepted skills is judged against the profile's proficiency vector. A `refuse` verdict stops
   the package. Fix the mix by rejecting accepted skills or adding library skills: `add_skills` in the body, `--add` in the CLI.
   To change a limit for one package, use `"balance": {"max_share": 0.9}` or `--balance max_share=0.9`. The settings are
   in the [README](../README.md#balance).
2. **P-Delay.** The package needs a delay above 0 ms: `delay_ms` in the body, `--delay-ms` in the CLI, or a configured one.
   A tier default does not count. The README's [P-Delay section](../README.md#p-delay-professional-delay) says why.

~~~bash
skillab-router style-twin package --delay-ms 800 --add meeting-summarization,architecture-decision-record
~~~

The proficiency scores are still placeholders, so Balance's advice is only as good as that vector. A single accepted skill is not
a mix and is not judged. `POST /v1/style-twin/package` only records the request and hands off to the hub, with the delay, the tier
of each skill and the Balance report. The hub writes a local draft;
nothing is published, no pull request is opened and nothing is imported into SkilLab-SKILLS. Real packaging
and release stay paused until the owner says otherwise.

Guardrails: [guardrails.md](https://github.com/spiderth0n/SkilLab/blob/SkilLabV1/docs/style-twin/guardrails.md).
