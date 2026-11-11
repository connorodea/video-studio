"""`video-studio numbers list | assign | code`: phone numbers that receive SMS verification codes, over /v1/numbers
(docs/TELNYX_NUMBERS.md).

The server masks a code unless --reveal is given. A person types the code into the signup page; this CLI never
sends it anywhere."""

import argparse


def _list(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli

    console = cli._console()
    if args.account:
        rows = cli._client().account_numbers()
        table = Table("number", "status", "messaging profile", "channel label")
        for r in rows:
            table.add_row(
                r["phone_number"],
                r.get("status") or "-",
                r.get("messaging_profile_id") or "-",
                r.get("channel_label") or "-",
            )
    else:
        rows = cli._client().numbers()
        table = Table("number", "channel label", "last SMS")
        for r in rows:
            table.add_row(r["phone_number"], r["channel_label"], r.get("last_sms_at") or "-")
    if not rows:
        console.print("no numbers" if args.account else "no numbers in the register; add one with `numbers assign`")
        return 0
    console.print(table)
    return 0


def _assign(args: argparse.Namespace) -> int:
    from video_studio import cli

    n = cli._client().assign_number(args.phone_number, args.channel_label)
    cli._console().print(f"[magenta]{n['phone_number']}[/] is the number for channel label {n['channel_label']!r}")
    return 0


def _code(args: argparse.Namespace) -> int:
    from video_studio import cli

    c = cli._client().number_code(args.phone_number, reveal=args.reveal)
    console = cli._console()
    age = f"{c['age_s']} s ago, from {c['sender'] or 'unknown sender'}"
    if c.get("code"):
        hint = "" if args.reveal else "  (masked; add --reveal to show it)"
        console.print(f"{c['phone_number']} ({c['channel_label']}): code {c['code']}, {age}{hint}", markup=False)
    elif c.get("text"):
        console.print(f"{c['phone_number']} ({c['channel_label']}): no code found, {age}. SMS text:", markup=False)
        console.print(c["text"], markup=False)
    else:
        console.print(
            f"{c['phone_number']} ({c['channel_label']}): the latest SMS has no code, {age}; "
            "add --reveal to show its text",
            markup=False,
        )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    from video_studio.cli import subcommands

    g = subcommands(sub, "numbers", help="Phone numbers that receive SMS codes: list, assign, code")
    p = g.add_parser("list", help="The register: each number and its channel label")
    p.add_argument("--account", action="store_true", help="every number the Telnyx account owns instead")
    p.set_defaults(func=_list)

    p = g.add_parser("assign", help="Bind a number of the Telnyx account to a channel label")
    p.add_argument("phone_number", help="E.164, for example +13125550001")
    p.add_argument("channel_label", help="your name for the channel this number verifies")
    p.set_defaults(func=_assign)

    p = g.add_parser("code", help="The latest SMS code for a number, masked unless --reveal")
    p.add_argument("phone_number", help="E.164, for example +13125550001")
    p.add_argument("--reveal", action="store_true", help="show the whole code (the server records the reveal)")
    p.set_defaults(func=_code)
