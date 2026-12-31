"""Command line: skillab-router (Typer). Every command prints suggested next options."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import typer

from . import __version__

app = typer.Typer(add_completion=False, no_args_is_help=True, help="SkilLab-Router: route requests to SkilLab skills, run them, heal failures.")
_opts: dict[str, Any] = {}
_router: list[Any] = []


def router():
    if not _router:
        from .config import RouterConfig
        from .router import Router

        _router.append(Router(RouterConfig.from_env(**_opts)))
    return _router[0]


def out(data: Any, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


def next_opts(opts: list[str]) -> None:
    typer.echo("\nNext options:")
    for i, o in enumerate(opts, 1):
        typer.echo(f"  {i}. {o}")


@app.callback()
def main_options(
    provider: str = typer.Option(None, "--provider", "-p", help="fake (default), openai:<m>, anthropic:<m>, ollama:<m>, xai:<m>, gemini:<m>, emergent:<m>, cloudflare:<m>, ved:<m>"),
    catalog: str = typer.Option(None, "--catalog", help="bundled, a skills.manifest.json path, a SkilLab-SKILLS checkout, a URL or mcp:<cmd>"),
    skills_path: str = typer.Option(None, "--skills-path", help="Local SkilLab-SKILLS checkout for full SKILL.md text"),
    engine: str = typer.Option(None, "--engine", help="builtin, langgraph or auto"),
    classifier: str = typer.Option(None, "--classifier", help="keyword (default) or llm"),
    persist: bool = typer.Option(None, "--persist/--no-persist", help="Keep sessions and checkpoints under ~/.skillab-router"),
    malskill: bool = typer.Option(None, "--malskill/--no-malskill", help="MalSkill pre-execution check (on by default)"),
):
    _opts.update({k: v for k, v in dict(provider=provider, catalog=catalog, skills_path=skills_path, engine=engine,
                                        classifier=classifier, persist_sessions=persist, malskill=malskill).items() if v is not None})


def _show(res, as_json: bool, speech_only: bool = False) -> None:
    if as_json:
        out(res.to_dict(), True)
        return
    if speech_only:
        typer.echo(res.speech)
        return
    typer.echo(f"[{res.status}] session {res.session_id}" + (f" | skill {res.skill['id']} ({res.skill['tier']})" if res.skill else ""))
    for h in res.sentinel.get("heals", []) if res.sentinel else []:
        typer.echo(f"  sentinel: {h['cls']} -> {h['healer']['id']}: {h['strategy']}")
    typer.echo("")
    typer.echo(res.to_text())
    typer.echo(f"\nSpeech: {res.speech}")


def _check_language(value: str | None) -> None:
    from .languaging import check_language

    try:
        check_language(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--language") from exc


@app.command()
def route(request: list[str] = typer.Argument(..., help="The request"),
          session: str = typer.Option(None, "--session", "-s"), context: str = typer.Option("", "--context", "-c"),
          skill: str = typer.Option(None, "--skill", help="Force a skill id"),
          no_clarify: bool = typer.Option(False, "--no-clarify", help="Never stop to ask which skill"),
          as_json: bool = typer.Option(False, "--json"), speech: bool = typer.Option(False, "--speech", help="Print only the speech line"),
          sandbox: bool = typer.Option(False, "--sandbox", help="Run the skill call in a Firecracker microVM (same as --runtime firecracker)"),
          runtime: str = typer.Option(None, "--runtime", help="local (default), firecracker, firebox or fake"),
          delay_ms: float = typer.Option(None, "--delay-ms", help="P-Delay: per-request delay in ms before the skill runs"),
          skim: bool = typer.Option(None, "--skim/--no-skim", help="Skimmer: skim the prompt to your keywords before the skill runs"),
          chain: bool = typer.Option(None, "--chain/--no-chain", help="Run Skimmer then P-Delay before the skill runs"),
          guard: bool = typer.Option(None, "--guard/--no-guard", help="Hallucination Guard: check the output against local facts"),
          polyglot: bool = typer.Option(None, "--polyglot/--no-polyglot", help="Polyglot: write in your own language and get the reply in it"),
          language_engine: bool = typer.Option(None, "--language-engine/--no-language-engine", help="Language Engine: work in your own language, without English in between"),
          polyglot_chain: bool = typer.Option(None, "--polyglot-chain/--no-polyglot-chain", help="Run Polyglot, then Skimmer, then P-Delay"),
          language: str = typer.Option(None, "--language", help="Polyglot: the request's language (code or name) instead of detection"),
          balance: bool = typer.Option(None, "--balance/--no-balance", help="Balance: judge this skill with the session's recent ones before it runs")):
    """Classify, select, run and check one request."""
    _check_language(language)
    res = router().route(" ".join(request), session, context, skill=skill, clarify=not no_clarify,
                         runtime=runtime or ("firecracker" if sandbox else None), delay_ms=delay_ms, skim=skim, chain=chain,
                         guard=guard, polyglot=polyglot, polyglot_chain=polyglot_chain, language=language, balance=balance, language_engine=language_engine)
    _show(res, as_json, speech)


@app.command("p-delay")
def p_delay(action: str = typer.Argument("config", help="config or resolve"), tier: str = typer.Option("handy", "--tier"),
            skill: str = typer.Option(None, "--skill"), request_ms: float = typer.Option(None, "--request-ms"),
            profile: str = typer.Option(None, "--profile", help="Style-twin profile JSON")):
    """P-Delay: show the delay config, or resolve the delay for a tier, skill or request (never waits)."""
    import json as _json
    from pathlib import Path as _Path

    from . import pdelay
    from .styletwin_delay import with_delay_field

    if action == "config":
        out({**pdelay.load_config(), "config_path": str(pdelay.config_path()),
             "next_options": ["Resolve the delay for a tier: p-delay resolve --tier coding", "Turn P-Delay off: SKILLAB_PDELAY=off"]}, True)
        return
    prof = _json.loads(_Path(profile).expanduser().read_text(encoding="utf-8")) if profile else None
    if prof is not None:
        prof = with_delay_field(prof)
    out(pdelay.resolve(tier, skill, request_ms, None, prof, enabled=not pdelay.switched_off()), True)


@app.command("polyglot")
def polyglot_cmd(text: list[str] = typer.Argument(None, help="The request, in your own language"),
                 language: str = typer.Option(None, "--language", help="Language code or name instead of detection"),
                 detect: bool = typer.Option(False, "--detect", help="Only detect the language (no model call)"),
                 show_config: bool = typer.Option(False, "--config", help="Show the Polyglot config instead")):
    """Polyglot: turn a request in your language into a standardized English prompt (standalone; nothing is routed)."""
    from . import polyglot as pg
    from . import polyglotting

    if show_config or not text:
        out({**pg.load_config(), "config_path": str(pg.config_path()), "languages": {c: v[0] for c, v in pg.LANGUAGES.items()},
             "next_options": ["Standardize a request: polyglot 'your request'", "Turn Polyglot on: SKILLAB_POLYGLOT=on"]}, True)
        return
    _check_language(language)
    out(pg.detect(" ".join(text)) if detect else polyglotting.standardize(router().provider, " ".join(text), language), True)


@app.command("balance")
def balance_cmd(skills: list[str] = typer.Argument(None, help="Skill ids to judge together"),
                mix: str = typer.Option(None, "--mix", help="Skills per tier, for example coding=4,handy=1"),
                profile: str = typer.Option(None, "--profile", help="Modulator output or proficiency vector (JSON). Default: the loaded one"),
                settings: list[str] = typer.Option(None, "--set", help="Override a setting: name=value (repeatable)"),
                fail_on_refuse: bool = typer.Option(False, "--fail-on-refuse", help="Exit with code 1 when the verdict is refuse"),
                show_config: bool = typer.Option(False, "--config", help="Show the Balance config instead")):
    """Balance: judge the tier mix of a skill combination (standalone; nothing is routed)."""
    import json as _json
    from pathlib import Path as _Path

    from . import balance
    from .balancing import check
    from .catalog import CatalogError

    try:
        overrides = balance.parse_settings(settings)
        if show_config or not (skills or mix):
            out({**balance.load_config(overrides), "config_path": str(balance.config_path()),
                 "next_options": ["Check a mix: balance --mix coding=4,handy=1", "Turn it on before skills run: SKILLAB_BALANCE=on"]}, True)
            return
        prof = _json.loads(_Path(profile).expanduser().read_text(encoding="utf-8")) if profile else router()._style_profile()
        res = check(router().catalog, skills, balance.parse_mix(mix or ""), prof, overrides)
    except (CatalogError, OSError, ValueError) as exc:
        typer.echo(f"error: {exc}")
        raise typer.Exit(2) from exc
    out(res, True)
    if fail_on_refuse and res["verdict"] == "refuse":
        raise typer.Exit(1)


@app.command("hallucination-guard")
def hallucination_guard(text: list[str] = typer.Argument(None, help="The output to check, or - to read stdin"),
                        file: str = typer.Option(None, "--file", help="Read the output from a file"),
                        strict: bool = typer.Option(None, "--strict/--no-strict", help="Flag unverified claims too"),
                        fail_on_flag: bool = typer.Option(False, "--fail-on-flag", help="Exit with code 1 when the verdict is flag"),
                        show_config: bool = typer.Option(False, "--config", help="Show the guard config instead")):
    """Hallucination Guard: check an output's claims against the local catalog and manifests (standalone; nothing is routed)."""
    import sys as _sys
    from pathlib import Path as _Path

    from . import hallucination_guard as hg
    from .guarding import check_text

    if show_config or not (text or file):
        out({**hg.load_config(), "config_path": str(hg.config_path()),
             "next_options": ["Check an output: hallucination-guard 'the output'", "Turn the guard on: SKILLAB_HALLUCINATION_GUARD=on"]}, True)
        return
    body = _Path(file).expanduser().read_text(encoding="utf-8") if file else (_sys.stdin.read() if text == ["-"] else " ".join(text))
    res = check_text(router().catalog, body, strict)
    out(res, True)
    if fail_on_flag and res["verdict"] == "flag":
        raise typer.Exit(1)


@app.command("hallucination-fix")
def hallucination_fix(record: str = typer.Argument(..., help="JSON file with answers, questions and seed, or - for stdin")):
    """Hallucination Fix: correct or quarantine invented content in interview questions or a seed profile."""
    import json as _json
    import sys as _sys
    from pathlib import Path as _Path

    from .hallucination_fix import fix

    try:
        res = fix(_json.loads(_sys.stdin.read() if record == "-" else _Path(record).expanduser().read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    out(res, True)
    if res["verdict"] != "clean":
        raise typer.Exit(1)


def _load(path: str | None):
    import json as _json
    import sys as _sys
    from pathlib import Path as _Path

    return None if path is None else _json.loads(_sys.stdin.read() if path == "-" else _Path(path).expanduser().read_text(encoding="utf-8"))


def _judge(fn, bad: str | None = None):
    """Print a watching Sentinel's report. Exit code 1 for the verdict that needs attention, 2 for bad input."""
    try:
        res = fn()
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    out(res, True)
    if bad and res["verdict"] == bad:
        raise typer.Exit(1)


@app.command("rate-limit-guardian")
def rate_limit_guardian(tokens: list[int] = typer.Argument(None, help="Measured tokens per call"),
                        file: str = typer.Option(None, "--file", help="JSON list of calls, or - for stdin (null: no count)"),
                        quota: float = typer.Option(None, "--quota", help="Session quota in tokens (default: the configured one)"),
                        warn: float = typer.Option(None, "--warn", help="Share of the quota where slowing down starts")):
    """Rate-limit Guardian: compare measured tokens with a session quota (standalone; nothing waits)."""
    from . import watching

    _judge(lambda: watching.quota(None, _load(file) if file else tokens, None, quota, warn), "stop")


@app.command("pii-scrubber")
def pii_scrubber(text: list[str] = typer.Argument(None, help="The text, or - to read stdin"),
                 file: str = typer.Option(None, "--file", help="Read the text from a file"),
                 name: list[str] = typer.Option([], "--name", help="A name to replace (repeatable)")):
    """PII Scrubber: replace personal data in a text with placeholders."""
    import sys as _sys
    from pathlib import Path as _Path

    from . import watching

    if not text and not file:
        raise typer.BadParameter("give a text or --file")
    _judge(lambda: watching.scrub_text(_Path(file).expanduser().read_text(encoding="utf-8") if file else _sys.stdin.read() if text == ["-"] else " ".join(text), name))


@app.command("drift-detector")
def drift_detector(runs: list[str] = typer.Argument(..., help="QG result files (qg.json) from different weeks"),
                   baseline: str = typer.Option(None, "--baseline", help="QG baseline file"),
                   tolerance: float = typer.Option(None, "--tolerance", help="Points below the baseline that still count as steady"),
                   skill: str = typer.Option(None, "--skill"),
                   first_run: bool = typer.Option(False, "--first-run", help="Use the first measured run for a skill without a baseline")):
    """Drift Detector: compare weekly QG scores with the QG baseline."""
    from .drift_detector import detect

    _judge(lambda: detect(_load(baseline), [_load(r) for r in runs], tolerance, skill, first_run), "drifting")


@app.command("cost-sentinel")
def cost_sentinel(records: str = typer.Argument(None, help="JSON list of requests, or - for stdin. Default: the local audit log"),
                  prices: str = typer.Option(None, "--prices", help="JSON file: {model: {in, out}} per million tokens (default: the configured ones)"),
                  factor: float = typer.Option(None, "--factor", help="Alert above this many times the usual"),
                  min_history: int = typer.Option(None, "--min-history", help="Earlier requests a skill needs first"),
                  skill: str = typer.Option(None, "--skill")):
    """Cost Sentinel: spend per skill and per request, with alerts on unusual ones."""
    from . import watching

    _judge(lambda: watching.spend(_load(records), _load(prices), factor, min_history, skill), "alert")


@app.command()
def skimmer(text: list[str] = typer.Argument(None, help="The prompt to skim"),
            profile: str = typer.Option(None, "--profile", help="Style-twin profile JSON with personal keyword patterns"),
            show_config: bool = typer.Option(False, "--config", help="Show the Skimmer config instead")):
    """Skimmer: skim a prompt down to the user's own keywords (standalone; routing is not involved)."""
    import json as _json
    from pathlib import Path as _Path

    from . import skimmer as sk

    if show_config or not text:
        out({**sk.load_config(), "config_path": str(sk.config_path()),
             "next_options": ["Skim a prompt: skimmer 'your prompt'", "Turn Skimmer on: SKILLAB_SKIMMER=on"]}, True)
        return
    prof = _json.loads(_Path(profile).expanduser().read_text(encoding="utf-8")) if profile else None
    cfg = sk.load_config()
    out(sk.skim(" ".join(text), prof, personal=list(cfg.get("personal_keywords") or [])), True)


@app.command()
def resume(session: str, answer: list[str], as_json: bool = typer.Option(False, "--json")):
    """Answer a pending question (for example which skill to use)."""
    _show(router().resume(session, " ".join(answer)), as_json)


@app.command()
def chat(session: str = typer.Option(None, "--session", "-s")):
    """Interactive conversation. Type a number to pick a suggested option, 'quit' to leave."""
    r = router()
    typer.echo(f"SkilLab-Router {__version__} ({r.catalog.counts()['total']} skills, provider {r.provider.name}). Type 'quit' to leave.")
    sid, last_opts = session, []
    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in ("quit", "exit", "q"):
            break
        if not text:
            continue
        if text.isdigit() and last_opts and 1 <= int(text) <= len(last_opts) and not (sid and r.pending(sid)):
            text = last_opts[int(text) - 1]
        res = r.resume(sid, text) if sid and r.pending(sid) else r.route(text, sid)
        sid, last_opts = res.session_id, res.next_options
        typer.echo("")
        typer.echo(res.to_text())


@app.command()
def classify(request: list[str], as_json: bool = typer.Option(False, "--json")):
    """Show the intent and skill shortlist without running anything."""
    it = router().classify(" ".join(request))
    if as_json:
        return out(it.to_dict(), True)
    typer.echo(f"intent: {it.kind}/{it.action}  tier: {it.tier}  confidence: {it.confidence:.2f}  ambiguous: {it.ambiguous}")
    typer.echo(f"reason: {it.reason}")
    for h in it.candidates:
        typer.echo(f"  {h.score:6.2f}  {h.skill.id}  ({h.skill.tier}/{h.skill.category})")
    next_opts(["skillab-router route \"...\" to run it", "skillab-router show <skill-id>"])


@app.command()
def skills(query: list[str] = typer.Argument(None), tier: str = typer.Option(None, "--tier", "-t"),
           category: str = typer.Option(None, "--category"), limit: int = typer.Option(15, "--limit", "-n"),
           as_json: bool = typer.Option(False, "--json")):
    """Search the catalog, or list by tier and category."""
    r = router()
    q = " ".join(query or [])
    rows = r.search(q, limit, tier) if q else [s.brief() for s in r.catalog.list(tier, category)][:limit]
    if as_json:
        return out(rows, True)
    if not q:
        typer.echo(json.dumps(r.catalog.counts()))
    for row in rows:
        typer.echo(f"  {row['id']:<44} {row['tier']}/{row['category']}" + (f"  ({row['score']})" if "score" in row else ""))
    next_opts(["skillab-router show <id>", "skillab-router route --skill <id> \"request\""])


@app.command()
def show(skill_id: str, as_json: bool = typer.Option(False, "--json")):
    """One skill's definition (and SKILL.md when a local checkout is configured)."""
    d = router().get_skill(skill_id)
    if as_json:
        return out(d, True)
    typer.echo(f"{d['name']} [{d['id']}] {d['tier']}/{d['category']}  licence {d['license']}")
    typer.echo(d["description"])
    if d.get("source"):
        typer.echo(f"source: {d['source'].get('url') or d['source'].get('repo')}")
    typer.echo("SKILL.md: " + ("loaded" if d.get("skill_md") else "not available offline (set --skills-path)"))
    next_opts([f"skillab-router route --skill {skill_id} \"your request\"", "skillab-router skills <query>"])


@app.command("audit-log")
def audit_log(action: str = typer.Argument("query", help="query, verify, status or export"),
             event: str = typer.Option(None, "--event", help="skill_execution, routing_decision, heal_attempt, heal_outcome, malskill_verdict, quarantine, other"),
             skill: str = typer.Option(None, "--skill"), outcome: str = typer.Option(None, "--outcome"),
             source: str = typer.Option(None, "--source"), since: str = typer.Option(None, "--since"),
             until: str = typer.Option(None, "--until"), text: str = typer.Option(None, "--text"),
             limit: int = typer.Option(100, "--limit"), fmt: str = typer.Option("json", "--format", help="json or csv"),
             out_file: Path = typer.Option(None, "--out", help="Write the export to this file")):
    """Read the local audit log (audit-log Sentinel): query, verify the hash chain, status, or export JSON/CSV."""
    from . import auditlog

    if action == "verify":
        res = auditlog.verify()
        out(res, True)
        if not res["ok"]:
            raise typer.Exit(1)
        return
    if action == "status":
        out(auditlog.status(), True)
        return
    if action not in ("query", "export"):
        typer.echo("action must be query, verify, status or export")
        raise typer.Exit(2)
    rows = auditlog.query(event=event, skill=skill, outcome=outcome, source=source, since=since, until=until, text=text,
                          limit=limit or None)
    if action == "export" or fmt == "csv":
        data = auditlog.export(rows, fmt)
        if out_file:
            Path(out_file).write_text(data, encoding="utf-8", newline="\n")
            typer.echo(json.dumps({"written": str(out_file), "format": fmt, "count": len(rows)}))
        else:
            typer.echo(data, nl=False)
        return
    out({"count": len(rows), "entries": rows, "log_dir": str(auditlog.log_dir()),
         "next_options": ["skillab-router audit-log verify", "skillab-router audit-log export --format csv --out audit.csv"]}, True)


@app.command()
def healers():
    """List the Sentinel healers."""
    for s in router().catalog.healers():
        typer.echo(f"  {s.id:<40} {s.category}")
    next_opts(["skillab-router check \"request\" output.txt", "skillab-router heal <skill-id> \"evidence\""])


@app.command()
def check(request: str, output: str = typer.Argument(..., help="Output text, or a path to a file with it"),
          skill: str = typer.Option(None, "--skill"), as_json: bool = typer.Option(True, "--json/--text")):
    """Run the Sentinel detectors on an output produced elsewhere."""
    p = Path(output)
    text = p.read_text(encoding="utf-8") if len(output) < 260 and p.is_file() else output
    out(router().check_output(request, text, skill), True)


@app.command()
def heal(skill_id: str, failure: list[str], results: str = typer.Option(None, "--results", help="SkilLab-test results JSON"),
         failure_class: str = typer.Option(None, "--class"), as_json: bool = typer.Option(False, "--json")):
    """Ask the matching healer for a diagnosis and a patch proposal (never applied)."""
    _show(router().heal(skill_id, " ".join(failure), results, failure_class), as_json)


@app.command()
def queue(min_size: int = 2):
    """Unclassified failures clustered by the self-expanding healer (use --persist to keep them across runs)."""
    r = router()
    out({"total": len(r.sentinel.queue.items), "clusters": r.sentinel.queue.clusters(min_size)}, True)


@app.command()
def speak(text: list[str], max_words: int = 40):
    """Convert Markdown into speech-ready text."""
    from .speech import to_speech

    typer.echo(to_speech(" ".join(text), max_words))


def ved(text: list[str], session: str = typer.Option(None, "--session", "-s"), as_json: bool = typer.Option(False, "--json")):
    """One Ved voice turn through the adapter (wake word stripped, pending questions answered)."""
    from .ved import VedAdapter

    rep = VedAdapter(router()).handle(" ".join(text), session)
    typer.echo(json.dumps(rep.to_dict(), indent=2, ensure_ascii=False) if as_json else rep.as_text())


def ved_config(mode: str = typer.Option("stdio", help="stdio or http"), url: str = "http://localhost:8788/mcp",
                  token: str = typer.Option(None, help="Bearer token for http mode"), as_json: bool = typer.Option(False, "--json")):
    """Print the [tools.mcp] block to paste into Ved's config.toml (or the JSON for mcp-servers.json)."""
    from .ved import mcp_server_entry, ved_config_toml

    if as_json:
        typer.echo(json.dumps([mcp_server_entry(mode, url, token)], indent=2))
    else:
        typer.echo(ved_config_toml(mode, url, token))


app.command("ved")(ved)
app.command("ved-config")(ved_config)
# Deprecated aliases from when the segment was called Friday.
app.command("friday", hidden=True)(ved)
app.command("friday-config", hidden=True)(ved_config)

@app.command()
def serve(host: str = "127.0.0.1", port: int = 8788):
    """Run the HTTP API (OpenAPI at /docs), the MCP-over-HTTP endpoint (/mcp) and the PWA (/)."""
    import uvicorn

    from .api import create_app

    uvicorn.run(create_app(router()), host=host, port=port)


@app.command()
def mcp(once: str = typer.Option(None, "--once", help="Call one tool and exit"), args: str = typer.Option("{}", "--args")):
    """Run the MCP server on stdio, or call one tool with --once NAME --args JSON."""
    from .mcp_server import Server
    from .mcp_server import serve as serve_stdio

    srv = Server(router())
    if once:
        data = srv.call(once, json.loads(args))
        typer.echo(data if isinstance(data, str) else json.dumps(data, indent=2, ensure_ascii=False))
        return
    serve_stdio(srv)


@app.command()
def harness(paths: list[Path], as_json: bool = typer.Option(False, "--json")):
    """Replay scenario files (YAML or JSON) and check every turn."""
    from .harness import load_scenario, run_scenario

    reports = [run_scenario(load_scenario(p)) for p in paths]
    if as_json:
        out(reports, True)
    else:
        for rep in reports:
            typer.echo(f"{'PASS' if rep['passed'] else 'FAIL'}  {rep['name']}")
            for s in rep["steps"]:
                if not s["ok"]:
                    typer.echo(f"    step {s['step']}: {'; '.join(s['errors'])}")
    if not all(r["passed"] for r in reports):
        raise typer.Exit(1)


@app.command()
def graph():
    """Print the routing graph as Mermaid."""
    r = router()
    typer.echo(r.build_graph().compile().mermaid())


@app.command()
def info():
    """Version, engine, provider and catalog counts."""
    out(router().info(), True)


@app.command()
def demo():
    """A short offline tour: routing, a follow-up, a clarifying question and a Sentinel heal."""
    from .config import RouterConfig
    from .providers import FakeProvider
    from .router import Router

    r = router()
    for text in ("Write a cold email to a new sales lead", "make it shorter", "Review my REST API pull request",
                 "Design a scalable microservice architecture on AWS", "what can you do"):
        res = r.route(text, session_id="demo", clarify=False)
        typer.echo(f"\n> {text}\n[{res.status}] {(res.skill or {}).get('id', '-')}\n  speech: {res.speech}")
    healing = Router(RouterConfig(), catalog=r.catalog, provider=FakeProvider(faults=["drift"]))
    res = healing.route("Write unit tests for my Python payment module", clarify=False)
    typer.echo(f"\n> (fake model drifts on the first try) Write unit tests for my Python payment module\n[{res.status}] "
               f"{(res.skill or {}).get('id')}")
    for h in res.sentinel["heals"]:
        typer.echo(f"  healed {h['cls']} with {h['healer']['id']}: {h['strategy']}")
    next_opts(["skillab-router chat", "skillab-router serve", "skillab-router ved-config"])


providers_app = typer.Typer(no_args_is_help=True, help="Model providers and their locally stored credentials.")
app.add_typer(providers_app, name="providers")


@providers_app.command("list")
def providers_list(as_json: bool = typer.Option(False, "--json")):
    """Registered providers, their capabilities and whether they are configured (secrets masked)."""
    from .providers import CredentialStore, load_providers

    store = CredentialStore()
    rows = []
    for name, cls in sorted(load_providers().items()):
        settings = store.describe(cls)
        ready = all(s["source"] != "missing" for s in settings if s["required"])
        rows.append({"name": name, "aliases": list(cls.aliases), "default_model": cls.default_model, "ready": ready,
                     "description": cls.description, "capabilities": cls.capabilities.to_dict(), "settings": settings})
    if as_json:
        return out(rows, True)
    default = store.default_provider() or "fake"
    typer.echo(f"Default provider: {default}    Config file: {store.path}")
    for r in rows:
        typer.echo(f"\n{'✓' if r['ready'] else '·'} {r['name']:<11} {r['default_model']:<34} {r['description']}")
        for s in r["settings"]:
            typer.echo(f"    {s['setting']:<12} {s['value']:<28} ({s['source']})")
    next_opts(["skillab-router providers set <name> api_key", "skillab-router providers test <name>[:model]"])


@providers_app.command("show")
def providers_show(name: str):
    """One provider's settings, masked, with where each value comes from."""
    from .providers import CredentialStore, get_provider_class

    cls = get_provider_class(name)
    for s in CredentialStore().describe(cls):
        typer.echo(f"{s['setting']:<12} {s['value']:<28} {s['source']}   env: {', '.join(s['env']) or '-'}")


@providers_app.command("set")
def providers_set(name: str, setting: str, value: str = typer.Option(None, "--value", help="Omit to be prompted (hidden for secrets)"),
                  persist: bool = typer.Option(False, "--persist", help="Opt in to saving this setting on disk in your user config file"),
                  use_keyring: bool = typer.Option(False, "--keyring", help="Opt in to storing secrets in the OS keyring"),
                  default: bool = typer.Option(False, "--default", help="Also make this provider the default")):
    """Set a provider setting for this session by default (nothing written to disk unless --persist or --keyring is passed)."""
    import sys

    from .providers import CredentialStore, get_provider_class, mask

    cls = get_provider_class(name)
    s = next((x for x in cls.settings if x.name == setting), None)
    if s is None:
        raise typer.BadParameter(f"{cls.name} settings: {', '.join(x.name for x in cls.settings)}")
    if value is None:
        value = typer.prompt(f"{cls.name}.{setting}", hide_input=s.secret)
    store = CredentialStore()
    where = store.set(cls.name, setting, value, secret=s.secret, prefer_keyring=use_keyring, persist=persist)
    if default:
        store.set_default(cls.name, persist=persist or use_keyring)
    shown = mask(value) if s.secret else value
    if where == "session":
        typer.echo(f"Set {cls.name}.{setting} = {shown} for this session only (nothing written to disk).")
        if s.env:
            var = s.env[0]
            if sys.platform == "win32":
                typer.echo(f"To keep it in your current terminal session: PowerShell: $env:{var}=\"<value>\" | cmd: set {var}=<value>")
            else:
                typer.echo(f"To keep it in your current terminal session: export {var}=\"<value>\"")
        typer.echo(f"To save it on this machine instead, re-run with --persist ({store.path}) or --keyring.")
    else:
        typer.echo(f"Saved {cls.name}.{setting} = {shown} to {where}")
    next_opts([f"skillab-router providers test {cls.name}", "skillab-router providers list",
               f"skillab-router providers set {cls.name} {setting} --persist"])


@providers_app.command("remove")
def providers_remove(name: str, setting: str = typer.Argument(None)):
    """Remove stored settings for a provider (one setting, or all)."""
    from .providers import CredentialStore, get_provider_class

    cls = get_provider_class(name)
    removed = CredentialStore().remove(cls.name, setting)
    typer.echo(f"Removed: {', '.join(removed) or 'nothing stored'}  (environment variables and .env are left alone)")


@providers_app.command("test")
def providers_test(spec: str = typer.Argument("fake"), stream: bool = typer.Option(False, "--stream")):
    """Send one tiny prompt to a provider and report the result (errors are shown with secrets masked)."""
    import time

    from .providers import ProviderError, make_provider

    msgs = [{"role": "system", "content": "Reply with the single word: pong"}, {"role": "user", "content": "Request: ping"}]
    try:
        p = make_provider(spec)
        t0 = time.perf_counter()
        text = "".join(p.stream(msgs, max_tokens=16)) if stream else p.complete(msgs, max_tokens=16).text
    except ProviderError as exc:
        typer.echo(f"FAIL {spec}: {exc}")
        raise typer.Exit(1) from None
    typer.echo(f"OK {p.name}:{p.model} in {int((time.perf_counter() - t0) * 1000)} ms: {text[:120]!r}")


@app.command("style-twin")
def style_twin(action: str = typer.Argument("show", help="show, load, review, package or reset"),
               accept: str = typer.Option(None, "--accept", help="Comma-separated candidate skill ids to accept"),
               reject: str = typer.Option(None, "--reject", help="Comma-separated candidate skill ids to reject"),
               trait: list[str] = typer.Option(None, "--trait", help="Edit a trait: kind=value (repeatable)"),
               policy: str = typer.Option(None, "--policy", help="off, suggest-only, apply-with-confirm, auto-apply-in-scope"),
               confirm: bool = typer.Option(False, "--confirm", help="Confirm the profile as shown"),
               profile: str = typer.Option(None, "--profile", help="Modulator output JSON to load first "
                                           "(python -m styletwin modulate --out profile.json)"),
               delay_ms: float = typer.Option(None, "--delay-ms", help="package: P-Delay value in ms (needed unless one is configured)"),
               add: str = typer.Option(None, "--add", help="package: comma-separated library skill ids to add to the accepted ones"),
               settings: list[str] = typer.Option(None, "--balance", help="package: override a Balance setting, name=value (repeatable)")):
    """Style-twin dashboard step: show the style summary, prompting level and ranked skills; confirm or edit.

    Loads a real modulator profile with `load --profile FILE` (or --profile on show/review)."""
    import json as _json
    from pathlib import Path as _Path

    from .styletwin import REVIEW

    if profile:
        try:
            data = _json.loads(_Path(profile).expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            typer.echo(f"error: cannot read profile {profile}: {exc}")
            raise typer.Exit(2) from exc
        try:
            REVIEW.load_profile(data)
        except ValueError as exc:
            typer.echo(f"error: malformed style-twin profile: {exc}")
            raise typer.Exit(2) from exc
    elif action == "load":
        typer.echo("error: load needs --profile FILE")
        raise typer.Exit(2)
    if action == "load":
        action = "show"

    def split(v):
        return [x.strip() for x in (v or "").split(",") if x.strip()]

    if action == "reset":
        REVIEW.reset()
        res = REVIEW.dashboard()
    elif action == "show":
        res = REVIEW.dashboard()
    elif action == "review":
        edits = dict(t.split("=", 1) for t in (trait or []) if "=" in t)
        try:
            res = REVIEW.review(split(accept), split(reject), edits, policy, confirm)
        except ValueError as exc:
            typer.echo(f"error: {exc}")
            raise typer.Exit(2) from exc
    elif action == "package":
        from .balance import parse_settings

        try:
            res = REVIEW.package_request(delay_ms, split(add), parse_settings(settings), catalog=router().catalog)
        except ValueError as exc:
            typer.echo(f"error: {exc}")
            raise typer.Exit(2) from exc
        if not res["requested"]:
            out(res, True)
            typer.echo(f"error: {res['reason']}")
            next_opts(res["next_options"])
            raise typer.Exit(1)
    else:
        typer.echo("action must be show, load, review, package or reset")
        raise typer.Exit(2)
    if action in ("show", "review", "reset"):
        typer.echo(f"Profile: {res['profile_note']}")
        typer.echo(f"Style summary: {res['style_summary']}")
        typer.echo(f"Prompting level: {res['prompting_level']}   review: {res['review_status']}")
        typer.echo("Ranked candidate skills:")
        for i, c in enumerate(res["ranked_skills"], 1):
            mark = {True: "accepted", False: "rejected"}.get(c["accepted"], "-")
            typer.echo(f"  {i}. {c['skill_id']:<15} {c['score']:.2f}  [{mark}]  {c['rationale']}")
    out(res, True)
    next_opts(res["next_options"])


@app.command()
def backup(action: str = typer.Argument("list", help="create, restore, list or delete"),
           archive: list[str] = typer.Argument(None, help="restore: one archive; delete: archives to remove"),
           out_dir: Path = typer.Option(None, "--out", help="backup folder (default $SKILLAB_BACKUP_DIR or ~/.skillab/backups)"),
           overwrite: bool = typer.Option(False, "--overwrite", help="restore: replace files that already exist"),
           everything: bool = typer.Option(False, "--all", help="delete: remove every archive in the backup folder")):
    """Encrypted backup of the audit logs and ~/.skillab/styletwin (AES-256-GCM, passphrase from SKILLAB_BACKUP_PASSPHRASE[_FILE])."""
    from . import backup as bk

    archive = archive or []
    try:
        if action == "create":
            res = bk.create(out_dir)
        elif action == "restore":
            if len(archive) != 1:
                raise bk.BackupError("restore needs exactly one archive path")
            res = bk.restore(archive[0], overwrite)
        elif action == "list":
            res = {"folder": str(out_dir or bk.backup_dir()), "archives": bk.list_archives(out_dir)}
        elif action == "delete":
            if not everything and not archive:
                raise bk.BackupError("delete needs archive paths or --all")
            res = bk.delete(archive, out_dir, everything)
        else:
            raise bk.BackupError(f"unknown action {action!r}: use create, restore, list or delete")
    except bk.BackupError as exc:
        typer.echo(f"backup: {exc}", err=True)
        raise typer.Exit(2) from None
    res["next_options"] = ["skillab-router backup list", "skillab-router audit-log verify", "skillab-router backup delete --all"]
    out(res, True)


@app.command("tools")
def tools_export(
    as_json: bool = typer.Option(False, "--json", help="Print the live MCP tool registry as JSON"),
    write: Path = typer.Option(None, "--write", help="Write the generated manifest, for example tools.manifest.json"),
    check: Path = typer.Option(None, "--check", help="Fail if a manifest differs from the live MCP tool registry"),
):
    """Export the live MCP tools from the server's tools/list response. Runs no tool."""
    from .tool_export import export_tools, matches, render, write_manifest

    if write and check:
        raise typer.BadParameter("use either --write or --check")
    data = export_tools()
    if write:
        write_manifest(write, data)
        typer.echo(f"Wrote {data['count']} tools to {write}", err=True)
    elif check:
        if not matches(check, data):
            typer.echo(f"{check} differs from the live MCP registry; run: skillab-router tools --write {check}", err=True)
            raise typer.Exit(1)
        typer.echo(f"{check} matches the live MCP registry ({data['count']} tools)")
    elif as_json:
        typer.echo(render(data), nl=False)
    else:
        for t in data["tools"]:
            typer.echo(f"{t['name']}: {t['description']}")
        typer.echo(f"{data['count']} tools")



discovery_app = typer.Typer(add_completion=False, no_args_is_help=True, help="SkilLab V2 Discovery Package: identify -> virtualize -> absorb -> implement.")
app.add_typer(discovery_app, name="discovery")


def _emit_discovery(res: dict[str, Any], as_json: bool) -> None:
    if as_json:
        out(res, True)
    else:
        typer.echo(res.get("summary", json.dumps(res, ensure_ascii=False)))
        if res.get("next_options"):
            next_opts(list(res["next_options"]))


@discovery_app.command("start")
def discovery_start(
    user_id: str = typer.Option(..., "--user-id", help="Pseudonymous user identifier"),
    days: int = typer.Option(7, "--days", help="Study period in days (7 or 14)"),
    consent: bool = typer.Option(False, "--consent", help="Explicit opt-in consent"),
    ack_privacy: bool = typer.Option(False, "--ack-privacy", help="Acknowledge local privacy notice"),
    storage_dir: Path = typer.Option(None, "--storage-dir", help="Local storage folder"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Start a consent-first 7- or 14-day discovery study."""
    from . import discovery as disc

    res = disc.start_study(user_id, period_days=days, consent_granted=consent, privacy_notice_ack=ack_privacy, storage_dir=storage_dir)
    _emit_discovery(res, as_json)


@discovery_app.command("intake")
def discovery_intake(
    study_id: str = typer.Option(..., "--study-id"),
    question_id: str = typer.Option(None, "--question-id", help="Question ID to answer; omit to get next question"),
    answer: str = typer.Option(None, "--answer", help="Answer text (scrubbed locally before storage)"),
    storage_dir: Path = typer.Option(None, "--storage-dir"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Run Ved conversational discovery intake."""
    from . import discovery as disc

    if question_id and answer:
        res = disc.record_intake_answer(study_id, question_id, answer, storage_dir=storage_dir)
    else:
        res = disc.intake_next_question(study_id, storage_dir=storage_dir)
    _emit_discovery(res, as_json)


@discovery_app.command("record")
def discovery_record(
    study_id: str = typer.Option(..., "--study-id"),
    summary: str = typer.Option(..., "--summary", help="Short prompt summary (PII scrubbed before saving)"),
    area: str = typer.Option("general", "--area"),
    language: str = typer.Option("en", "--language"),
    chained_steps: int = typer.Option(1, "--chained-steps"),
    used_tools: bool = typer.Option(False, "--used-tools"),
    used_sandbox: bool = typer.Option(False, "--used-sandbox"),
    storage_dir: Path = typer.Option(None, "--storage-dir"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Record one minimal, PII-scrubbed AI usage event."""
    from . import discovery as disc

    res = disc.record_event(
        study_id,
        prompt_summary=summary,
        capability_area=area,
        language=language,
        chained_steps=chained_steps,
        used_tools=used_tools,
        used_sandbox=used_sandbox,
        storage_dir=storage_dir,
    )
    _emit_discovery(res, as_json)


@discovery_app.command("profile")
def discovery_profile(
    study_id: str = typer.Option(..., "--study-id"),
    storage_dir: Path = typer.Option(None, "--storage-dir"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Build a UsageProfile from a local discovery study."""
    from . import discovery as disc

    _emit_discovery(disc.build_usage_profile(study_id, storage_dir=storage_dir), as_json)


@discovery_app.command("pause")
def discovery_pause(study_id: str = typer.Option(..., "--study-id"), storage_dir: Path = typer.Option(None, "--storage-dir"), as_json: bool = typer.Option(False, "--json")):
    """Pause recording for a discovery study."""
    from . import discovery as disc

    _emit_discovery(disc.pause_study(study_id, storage_dir=storage_dir), as_json)


@discovery_app.command("stop")
def discovery_stop(study_id: str = typer.Option(..., "--study-id"), storage_dir: Path = typer.Option(None, "--storage-dir"), as_json: bool = typer.Option(False, "--json")):
    """Stop a discovery study."""
    from . import discovery as disc

    _emit_discovery(disc.stop_study(study_id, storage_dir=storage_dir), as_json)


@discovery_app.command("delete")
def discovery_delete(study_id: str = typer.Option(..., "--study-id"), storage_dir: Path = typer.Option(None, "--storage-dir"), as_json: bool = typer.Option(False, "--json")):
    """Permanently delete all local data for a discovery study."""
    from . import discovery as disc

    _emit_discovery(disc.delete_study(study_id, storage_dir=storage_dir), as_json)


@discovery_app.command("score")
def discovery_score(
    study_id: str = typer.Option(..., "--study-id"),
    goal: str = typer.Option(None, "--goal", help="Override target goal"),
    storage_dir: Path = typer.Option(None, "--storage-dir"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Run DRAFT proficiency scoring and compute the gap to a complete skill combination."""
    from . import discovery as disc

    prof = disc.build_usage_profile(study_id, storage_dir=storage_dir)
    res = disc.score_proficiency(prof, goal=goal, catalog=router().catalog)
    _emit_discovery(res, as_json)


@discovery_app.command("size-vms")
def discovery_size_vms(
    skills: str = typer.Option(..., "--skills", help="Comma-separated skill IDs"),
    languages: str = typer.Option("en", "--languages", help="Comma-separated language codes"),
    concurrency: int = typer.Option(1, "--concurrency"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Compute deterministic Firebox/Firecracker VM sizing for a skill combination."""
    from . import discovery as disc

    skill_list = [s.strip() for s in skills.split(",") if s.strip()]
    lang_list = [l.strip() for l in languages.split(",") if l.strip()]
    _emit_discovery(disc.size_vms(skill_list, languages=lang_list, concurrency=concurrency), as_json)


@discovery_app.command("quote")
def discovery_quote(
    skills: str = typer.Option(..., "--skills", help="Comma-separated skill IDs"),
    languages: str = typer.Option("en", "--languages"),
    gap_score: int = typer.Option(50, "--gap-score"),
    concurrency: int = typer.Option(1, "--concurrency"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Generate a paid quote (placeholder price table) for a complete skill combination."""
    from . import discovery as disc

    skill_list = [s.strip() for s in skills.split(",") if s.strip()]
    lang_list = [l.strip() for l in languages.split(",") if l.strip()]
    layout = disc.size_vms(skill_list, languages=lang_list, concurrency=concurrency)
    _emit_discovery(disc.quote_combination(skills=skill_list, languages=lang_list, vm_layout=layout, gap_score=gap_score), as_json)


@discovery_app.command("handover")
def discovery_handover(
    customer_id: str = typer.Option(..., "--customer-id"),
    skills: str = typer.Option(..., "--skills"),
    languages: str = typer.Option("en", "--languages"),
    gap_score: int = typer.Option(50, "--gap-score"),
    qg_chained: float = typer.Option(0.0, "--qg-chained"),
    entitlement_file: Path = typer.Option(None, "--entitlement", help="Path to signed paid entitlement JSON"),
    output_dir: Path = typer.Option(None, "--output-dir"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Build a delivery-machine handover bundle (gated by offline paid entitlement + QG=100)."""
    from . import discovery as disc

    skill_list = [s.strip() for s in skills.split(",") if s.strip()]
    lang_list = [l.strip() for l in languages.split(",") if l.strip()]
    layout = disc.size_vms(skill_list, languages=lang_list)
    ent = json.loads(entitlement_file.read_text(encoding="utf-8")) if entitlement_file else None
    res = disc.build_handover(
        customer_id=customer_id,
        skills=skill_list,
        languages=lang_list,
        vm_layout=layout,
        gap_score=gap_score,
        qg_chained_score=qg_chained,
        entitlement=ent,
        output_dir=output_dir,
    )
    _emit_discovery(res, as_json)


@app.command()
def version():
    typer.echo(__version__)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    app()


if __name__ == "__main__":
    main()
