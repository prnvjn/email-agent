import json
import sys
from pathlib import Path

from .configuration import ROOT, load_configuration
from .engine import EmailAgent
from .gmail import GmailDemo, GmailError, address
from .gmail_auth import authorize, connect, write_private_json
from .storage import Ledger


DEMO_DIRECTORY = ROOT / "runtime/gmail"


def add_commands(commands):
    gmail = commands.add_parser("gmail", help="Connect a narrowly scoped Gmail demo and create reply drafts")
    gmail.add_argument("--directory", type=Path, default=DEMO_DIRECTORY, help="Private demo configuration and OAuth directory")
    actions = gmail.add_subparsers(dest="gmail_command", required=True)
    setup = actions.add_parser("init", help="Bind the fictional orders to your demo sender")
    senders = setup.add_mutually_exclusive_group(required=True)
    senders.add_argument("--customer-email")
    senders.add_argument("--any-sender", action="store_true", help="Accept any sender using only the fictional demo catalog")
    setup.add_argument("--subject-prefix", default="[Northstar Demo]")
    setup.add_argument("--force", action="store_true", help="Replace an existing local demo configuration")
    auth = actions.add_parser("auth", help="Sign in through Google's browser consent flow")
    auth.add_argument("--client", type=Path, help="Downloaded Desktop OAuth client JSON")
    once = actions.add_parser("once", help="Process one batch of demo-tagged inbox emails into drafts")
    once.add_argument("--message-id", help="Process one specific Gmail message within the demo filters")
    once.add_argument("--limit", type=int, default=2)
    once.add_argument("--json", action="store_true", help="Print the full structured delivery results")
    actions.add_parser("review", help="Show Gmail human handoffs and uncertain draft creation")
    actions.add_parser("deliveries", help="Show saved Gmail draft and handoff states")
    watch = actions.add_parser("watch", help="Continuously monitor Gmail with a local dashboard")
    watch.add_argument("--port", type=int, default=8765)
    watch.add_argument("--interval", type=int, default=5)
    watch.add_argument("--send", action="store_true", help="Send replies only after all confidence and business rules pass")


def show(state, ledger):
    print("\nResult: " + state["status"].upper().replace("_", " "))
    print("Gmail message: " + state["message_id"])
    if state.get("reasons"):
        print("Reasons: " + ", ".join(state["reasons"]))
    result = ledger.get(state["pipeline_email_id"]) if state.get("pipeline_email_id") else None
    if result:
        print("\nCustomer ask:\n" + result.get("cleaned_body", result["email"]["body"]))
        if result["extraction"]:
            print("\nExtracted details:")
            print(json.dumps({k: v for k, v in result["extraction"].items() if k != "evidence"}, indent=2, ensure_ascii=False))
        if state["status"] == "draft_created":
            print("\nReply saved as a Gmail draft:\n" + result["reply"])
        else:
            print("\nHuman next step: " + (state.get("handoff") or {}).get("next_step", "Review the original Gmail thread and available evidence."))
        cost = result["cost_usd"]
        print("\nModel cost: " + ("unknown" if cost is None else "$" + format(cost, ".6f")))
        print("Processing time: " + format(result["latency_ms"] / 1000, ".2f") + " seconds")
    if state.get("draft_id"):
        print("Draft ID: " + state["draft_id"])
        print("Open the original conversation or Drafts in Gmail to inspect it.")


def run(args):
    directory = args.directory
    ledger = api = None
    try:
        if args.gmail_command == "watch":
            from .dashboard import serve
            return serve(args)
        if args.gmail_command == "init":
            customer = None if args.any_sender else address(args.customer_email)
            prefix = args.subject_prefix.strip()
            if not prefix or len(prefix) > 100 or any(c in prefix for c in "\r\n"):
                raise ValueError("A short demo subject prefix is required")
            paths = [directory / "demo.json", directory / "company.json"]
            if not args.force and any(path.exists() for path in paths):
                raise ValueError("Gmail demo already exists; use --force only to replace its local fixture configuration")
            catalog = json.loads((ROOT / "data/company.json").read_text())
            for order in catalog["orders"].values():
                order["sender"] = customer or "demo-customer@example.test"
            if args.any_sender:
                catalog["demo_mode"] = "fictional_any_sender"
            write_private_json(paths[1], catalog)
            write_private_json(paths[0], {"customer_email": customer, "any_sender": args.any_sender,
                                         "subject_prefix": prefix, "catalog": "company.json"})
            print("Fictional demo sender: " + (customer or "any sender") + ".")
            print("Subject prefix: " + prefix)
            print("Local demo configuration: " + str(paths[0]))
            return 0
        if args.gmail_command == "auth":
            client = args.client or directory / "credentials.json"
            if not client.is_file():
                raise GmailError("Desktop OAuth client JSON is missing. Follow GMAIL_DEMO.md and save it as runtime/gmail/credentials.json.")
            authorize(client, directory / "token.json")
            api = connect(directory / "token.json")
            print("Connected Gmail mailbox: " + address(api.profile()["emailAddress"]))
            print("Demo delivery mode: Gmail drafts only")
            return 0
        ledger = Ledger(args.database)
        if args.gmail_command in ("review", "deliveries"):
            states = ledger.deliveries()
            if args.gmail_command == "review":
                states = [s for s in states if not s.get("handled") and s["status"] in ("human_review", "draft_uncertain", "draft_pending", "send_uncertain", "send_pending", "processing")]
                states = [{**s, "pipeline": ledger.get(s["pipeline_email_id"]) if s.get("pipeline_email_id") else None} for s in states]
            print(json.dumps(states, indent=2, ensure_ascii=False))
            return 0
        demo = json.loads((directory / "demo.json").read_text())
        settings, model, key_name = load_configuration(args.config)
        if not model.api_key:
            raise GmailError("Configure " + key_name + " locally before processing real demo emails")
        catalog_path = directory / demo["catalog"]
        catalog = json.loads(catalog_path.read_text())
        any_sender = demo.get("any_sender", False)
        customer = None if any_sender else address(demo["customer_email"])
        if not any_sender and any(address(order["sender"]) != customer for order in catalog["orders"].values()):
            raise ValueError("The local demo catalog does not match the configured demo sender; run gmail init again")
        api = connect(directory / "token.json")
        agent = EmailAgent(settings, catalog, model, ledger)
        processor = GmailDemo(api, agent, ledger, customer_email=customer, any_sender=any_sender, subject_prefix=demo["subject_prefix"])
        print("Northstar Goods · Gmail draft demo", file=sys.stderr)
        print("Reading tagged demo emails and preparing verified drafts…", file=sys.stderr, flush=True)
        states = [processor.process(args.message_id)] if args.message_id else processor.run_once(args.limit)
        if args.json:
            print(json.dumps(states, indent=2, ensure_ascii=False))
        elif not states:
            print("No matching demo emails found. Check the sender, subject prefix, and Inbox.")
        else:
            for state in states:
                show(state, ledger)
        return 1 if any(s["status"] in ("draft_uncertain", "draft_pending", "processing") for s in states) else 0
    except GmailError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ValueError, KeyError, OSError, TypeError):
        print("Unable to load the Gmail demo configuration. Follow GMAIL_DEMO.md; run gmail init before processing.", file=sys.stderr)
        return 2
    finally:
        if api is not None:
            api.close()
        if ledger is not None:
            ledger.close()
