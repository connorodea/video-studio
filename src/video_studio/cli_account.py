"""`video-studio account` and `video-studio doctor` (CLI-09). `account` shows the plan, limits and usage this billing
period from GET /v1/account. `doctor` runs the same checks as the menu's doctor (menu.logic.run_doctor: /health,
clock, /ready, API key, latency, ffmpeg/ffprobe) and exits 1 when any fails."""

import argparse
import json


def _account(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli

    acct = cli._client().account()
    console = cli._console()
    if args.json:
        console.print_json(json.dumps(acct))
        return 0
    console.print(
        f"[bold]{acct.get('name', '')}[/]  plan [magenta]{acct.get('plan', '')}[/]  ({acct.get('tenant_id', '')})"
    )
    for title, key in (("Limits", "limits"), ("Usage this billing period", "usage")):
        t = Table(title=title)
        t.add_column("name")
        t.add_column("value")
        for name, value in (acct.get(key) or {}).items():
            t.add_row(name, str(value))
        console.print(t)
    return 0


def _doctor(args: argparse.Namespace) -> int:
    from video_studio import cli
    from video_studio.client import ClientError
    from video_studio.menu.logic import run_doctor

    try:
        client = cli._client()
    except ClientError:
        client = None  # run_doctor reports "logged in" as a failed check
    checks = run_doctor(client)
    console = cli._console()
    for c in checks:
        mark = "[green]PASS[/]" if c.ok else "[red]FAIL[/]"
        console.print(f"{mark}  {c.name}  [dim]{c.detail}[/]")
    failed = [c for c in checks if not c.ok]
    console.print(f"{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("account", help="Your plan, limits and usage this billing period")
    p.add_argument("--json", action="store_true", help="print the raw JSON")
    p.set_defaults(func=_account)
    p = sub.add_parser("doctor", help="Check the API, its dependencies and local tools; exit 1 if any fails")
    p.set_defaults(func=_doctor)
