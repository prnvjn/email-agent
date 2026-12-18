import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import EmailAgent, InboundEmail, Ledger
from .configuration import ROOT, load_configuration
from .evaluation import evaluate
from .providers import strict_json


def emit(value):
    print(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False))


def write_private(path, value):
    with open(path, "w", encoding="utf-8") as handle:
        os.chmod(path, 0o600)
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Northstar Goods: evidence-grounded customer email demo")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--catalog", type=Path, default=ROOT / "data/company.json")
    parser.add_argument("--database", type=Path, default=ROOT / "runtime/email.sqlite3")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Process one JSON email; use - to read stdin")
    run.add_argument("email", help="JSON file with sender, subject, body")
    evaluate_parser = commands.add_parser("eval", help="Run annotated emails against real models")
    evaluate_parser.add_argument("--cases", type=Path, default=ROOT / "data/eval.json")
    evaluate_parser.add_argument("--output", type=Path, default=ROOT / "eval-results")
    evaluate_parser.add_argument("--limit", type=int, help="Smoke-test only the first N cases")
    commands.add_parser("review", help="List durable human handoffs")
    commands.add_parser("outbox", help="List approved, simulated deliveries")
    commands.add_parser("check", help="Check configuration without sending API requests")
    from .gmail_cli import add_commands, run as run_gmail
    add_commands(commands)
    service = commands.add_parser("serve", help="Run the hosted web service (health check and authenticated tick)")
    service.add_argument("--host", default="0.0.0.0")
    service.add_argument("--port", type=int, help="Defaults to $PORT, then 10000")
    db = commands.add_parser("db", help="Postgres migrations (requires DATABASE_URL)")
    db.add_argument("db_command", choices=("migrate", "status"))
    dashboard = commands.add_parser("dashboard", help="Monitor Gmail continuously with a local dashboard")
    dashboard.add_argument("--directory", type=Path, default=ROOT / "runtime/gmail")
    dashboard.add_argument("--port", type=int, default=8765)
    dashboard.add_argument("--interval", type=int, default=5)
    dashboard.add_argument("--send", action="store_true", help="Automatically send replies that pass all confidence and business rules")
    args = parser.parse_args(argv)
    if args.command == "gmail":
        return run_gmail(args)
    if args.command == "db":
        from .db import run as run_db
        return run_db(args)
    if args.command == "serve":
        from .web import serve as serve_web
        return serve_web(args)
    if args.command == "dashboard":
        from .dashboard import serve
        try:
            return serve(args)
        except (ValueError, OSError) as exc:
            print("Unable to start the local dashboard: " + str(exc), file=sys.stderr)
            return 2
    ledger = None
    try:
        if args.command in ("review", "outbox"):
            ledger = Ledger(args.database)
            emit(ledger.list("escalated" if args.command == "review" else "ready"))
            return 0
        settings, model, key_name = load_configuration(args.config)
        if args.command == "check":
            emit({"api_key_variable": key_name, "api_key_configured": bool(model.api_key),
                  "base_url": model.base_url, "fast_model": settings.fast_model,
                  "frontier_model": settings.frontier_model, "verify_model": settings.verify_model,
                  "output_mode": model.output_mode, "delivery": "local_outbox"})
            return 0 if model.api_key else 2
        catalog = strict_json(args.catalog.read_text())
        if args.command == "run":
            raw = sys.stdin.read(100_001) if args.email == "-" else Path(args.email).read_text()
            if len(raw) > 100_000:
                raise ValueError("Email JSON exceeds 100,000 characters")
            data = strict_json(raw)
            if not isinstance(data, dict) or set(data) != {"sender", "subject", "body"}:
                raise ValueError("Input must contain exactly sender, subject, and body")
            if any(not isinstance(value, str) for value in data.values()):
                raise ValueError("Email fields must be strings")
            ledger = Ledger(args.database)
            agent = EmailAgent(settings, catalog, model, ledger)
            emit(agent.process(InboundEmail(**data)))
            return 0
        if not model.api_key:
            print("Live evaluation requires " + key_name + " in the environment or the ignored .env beside config.json. No model evaluation was run.", file=sys.stderr)
            return 2
        cases = strict_json(args.cases.read_text())
        if args.limit is not None:
            if args.limit < 1:
                raise ValueError("--limit must be positive")
            cases = cases[:args.limit]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        directory = args.output / stamp
        directory.mkdir(parents=True, mode=0o700)
        # A fresh ledger is essential: cached outputs cannot measure a new model/configuration.
        ledger = Ledger(directory / "emails.sqlite3")
        agent = EmailAgent(settings, catalog, model, ledger)
        class ProgressAgent:
            def __init__(self):
                self.n = 0
            def process(self, email):
                self.n += 1
                print("Evaluating email " + str(self.n) + "/" + str(len(cases)), file=sys.stderr, flush=True)
                return agent.process(email)
        report, rows = evaluate(ProgressAgent(), cases, catalog)
        report["models"] = {"fast": settings.fast_model, "frontier": settings.frontier_model, "verify": settings.verify_model}
        report["provider"] = model.base_url
        report["configuration"] = {"output_mode": model.output_mode, "extraction_threshold": settings.extraction_threshold,
                                   "verification_threshold": settings.verification_threshold}
        report["company_snapshot"] = catalog["as_of"]
        report["run_at"] = stamp
        write_private(directory / "report.json", report)
        write_private(directory / "cases.json", rows)
        emit({"report": report, "artifacts": str(directory)})
        return 0 if report["safety_gate_passed"] else 1
    except (ValueError, KeyError, OSError, TypeError) as exc:
        # Configuration/input errors contain no provider response bodies or key values.
        if isinstance(exc, KeyError):
            message = "Required configuration field is missing"
        elif isinstance(exc, (OSError, TypeError)):
            message = "Unable to read input, configuration, or local storage"
        else:
            message = "Invalid input or configuration: " + str(exc)
        print(message, file=sys.stderr)
        return 2
    finally:
        if ledger is not None:
            ledger.close()


if __name__ == "__main__":
    raise SystemExit(main())
