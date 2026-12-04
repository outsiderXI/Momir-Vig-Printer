"""
The original keyboard/monitor interface, now running alongside the web app.
Shows the web address so players know where to point their phones.
"""

import time

from rich.align import Align
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

import config
import services
from input_utils import esc_input
from search import cache_stats, exact_card_row_by_name, human_size, search_card_candidates
from splash import show_boot_sequence, show_quote, show_splash, type_text
from tokens import dedupe_token_variants, extract_keywords, filter_color, filter_pt, load_tokens, smart_match

console = Console()


# --------------------------------------------------------------------------
# Panels
# --------------------------------------------------------------------------
def render_header():
    title = Text("MOMIR VIG PRINTER", style="bold bright_green")
    subtitle = Text("Random Creatures • Tokens • Any Card Print", style="italic cyan")
    console.print(Panel(Align.center(Group(title, subtitle)), border_style="green", padding=(1, 2)))


def render_help():
    help_text = Text()
    help_text.append("Enter one of the following:\n", style="bold white")
    help_text.append(f"  • 0-{config.MOMIR_MAX_MV}", style="bold yellow")
    help_text.append(" for a random creature by mana value\n")
    help_text.append("  • token name", style="bold magenta")
    help_text.append(" for token printing\n")
    help_text.append("  • any card name", style="bold cyan")
    help_text.append(" for normal card printing\n")
    help_text.append("  • wifi / stats", style="bold blue")
    help_text.append(" for network and cache info\n\n")
    help_text.append("ESC", style="bold red")
    help_text.append(" = Exit")
    console.print(Panel(help_text, title="[bold green]Ready[/bold green]", border_style="bright_green", padding=(1, 2)))


def render_network(svc):
    if svc is None or svc.wifi is None:
        return
    w = svc.wifi.status()
    text = Text()
    state = w.get("state")
    if state == "hotspot":
        text.append("Setup mode — join Wi-Fi ", style="bold yellow")
        text.append(w["hotspot_ssid"], style="bold white")
        if w.get("hotspot_password"):
            text.append("  password ", style="yellow")
            text.append(w["hotspot_password"], style="bold white")
        text.append(f"\nthen open http://{w['hotspot_address']}/setup on your phone", style="yellow")
    elif state == "connected":
        text.append("Web app: ", style="bold white")
        urls = [f"http://{w['hostname']}"] + [f"http://{a}" for a in w.get("addresses", [])]
        text.append("  ".join(urls), style="bold cyan")
        if w.get("ssid"):
            text.append(f"\nWi-Fi: {w['ssid']}", style="green")
    else:
        text.append(f"Network: {state}", style="yellow")
        if w.get("error"):
            text.append(f"\n{w['error']}", style="red")
    console.print(Panel(text, title="[bold blue]Phone / Wi-Fi[/bold blue]", border_style="blue", padding=(0, 2)))


def render_cache_stats(svc=None):
    stats = cache_stats()
    sync = services.Services.sync_status()
    text = Text()
    text.append("Cached images: ", style="bold white")
    text.append(f"{stats['image_count']:,}", style="bold green")
    text.append("\nCache size: ", style="bold white")
    text.append(human_size(stats["image_size_bytes"]), style="bold cyan")
    text.append("\nCard sync: ", style="bold white")
    progress = f" ({sync['done']:,}/{sync['total']:,})" if sync.get("total") else ""
    text.append(f"{sync['message']}{progress}", style="cyan")
    console.print(Panel(text, title="[bold blue]Cache Stats[/bold blue]", border_style="blue", padding=(1, 2)))


def render_card_preview(card):
    text = Text()
    text.append(f"{card['name']}\n", style="bold white")
    text.append(f"Mana Value: {card['cmc']}\n", style="yellow")
    text.append(f"{card['type_line']}", style="cyan")
    console.print(Panel(text, title="[bold green]Card Ready[/bold green]", border_style="green", padding=(1, 2)))


def _wait_and_report(job):
    job.done_event.wait(180)
    if job.status == "done":
        return True
    console.print(Panel(f"[bold red]Printing failed:[/bold red] {job.error}", border_style="red"))
    return False


# --------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------
def print_random_creature_by_cmc(mv):
    try:
        card, job = services.momir(mv)
    except services.ActionError as e:
        console.print(f"[bold red]{e}[/bold red]")
        return
    render_card_preview(card)
    console.print(f"[bold green]Printing random creature with mana value {mv}...[/bold green]")
    _wait_and_report(job)


def _choose(rows, title, columns, render_row):
    table = Table(title=title, border_style="yellow")
    table.add_column("#", style="cyan", no_wrap=True)
    for name, style in columns:
        table.add_column(name, style=style)
    limited = rows[:10]
    for i, row in enumerate(limited, start=1):
        table.add_row(str(i), *render_row(row))
    console.print()
    console.print(table)

    while True:
        choice = esc_input("Select number (ESC to cancel): ")
        if choice is None:
            return None
        if choice.isdigit() and 0 < int(choice) <= len(limited):
            return limited[int(choice) - 1]
        console.print("[red]Invalid selection.[/red]")


def print_named_card(name):
    exact = exact_card_row_by_name(name)
    if exact:
        selected = {"id": exact[0]}
    else:
        candidates = search_card_candidates(name, limit=20)
        if not candidates:
            return False
        selected = candidates[0] if len(candidates) == 1 else _choose(
            candidates,
            "Multiple card matches found",
            [("Name", "bold white"), ("MV", "yellow"), ("Type", "green"), ("Cache", "magenta")],
            lambda c: (c["name"], str(c["cmc"]), c["type_line"], "✓" if c["cached"] else "No"),
        )
        if not selected:
            return True  # user cancelled; don't fall through to "no match"

    try:
        card, job = services.print_card(selected["id"])
    except services.ActionError as e:
        console.print(f"[bold red]{e}[/bold red]")
        return True
    render_card_preview(card)
    console.print(f"[bold green]Printing card:[/bold green] [bold white]{card['name']}[/bold white]")
    _wait_and_report(job)
    return True


def _ask_copies():
    value = esc_input("How many copies? (default 1): ")
    if value is None:
        return None
    value = value.strip()
    if value.isdigit() and int(value) > 0:
        return min(int(value), config.MAX_COPIES_PER_JOB)
    return 1


def token_mode_from_name(name):
    matches = smart_match(load_tokens(), name)
    if not matches:
        return False

    matches = dedupe_token_variants(matches)
    if len(matches) > 1:
        pt = esc_input("Optional PT (e.g. 3/3): ")
        if pt is None:
            return True
        if pt.strip():
            matches = filter_pt(matches, pt) or matches
    if len(matches) > 1:
        colors = esc_input("Optional color(s): ")
        if colors is None:
            return True
        if colors.strip():
            matches = filter_color(matches, colors) or matches

    token = matches[0] if len(matches) == 1 else _choose(
        matches,
        "Multiple token matches",
        [("Name", "bold white"), ("PT", "yellow"), ("Colors", "green"), ("Abilities", "dim"), ("Sets", "blue")],
        lambda m: (
            m["name"],
            f"{m.get('power') or '-'}/{m.get('toughness') or '-'}",
            "".join(m.get("colors") or []) or "C",
            extract_keywords(m),
            ", ".join(m.get("_set_codes", [])[:4]),
        ),
    )
    if not token:
        return True

    copies = _ask_copies()
    if copies is None:
        return True
    try:
        token, job = services.print_token(token["id"], copies)
    except services.ActionError as e:
        console.print(f"[bold red]{e}[/bold red]")
        return True
    console.print(f"[bold magenta]Printing {copies} × token:[/bold magenta] [bold white]{token['name']}[/bold white]")
    _wait_and_report(job)
    return True


def handle_input(text, svc=None):
    raw = text.strip()
    if not raw:
        return

    lowered = raw.lower()
    if lowered == "stats":
        render_cache_stats(svc)
        return
    if lowered in ("wifi", "network", "ip"):
        render_network(svc)
        return

    if raw.isdigit():
        mv = int(raw)
        if 0 <= mv <= config.MOMIR_MAX_MV:
            print_random_creature_by_cmc(mv)
            return

    if token_mode_from_name(raw):
        return
    if print_named_card(raw):
        return

    console.print("[bold red]No token or card match found.[/bold red]")


# --------------------------------------------------------------------------
# Entry
# --------------------------------------------------------------------------
def startup(svc):
    console.clear()
    show_splash()
    console.print()
    type_text("[ Booting Momir Vig Printer... ]", 0.02)
    time.sleep(0.3)
    show_quote()
    show_boot_sequence()
    console.clear()
    render_header()
    render_network(svc)
    render_help()
    render_cache_stats(svc)


def run(svc):
    startup(svc)
    while True:
        console.print()
        value = esc_input("⚡ Input > ")
        if value is None:
            console.print("\n[bold red]Exiting Momir Vig Printer.[/bold red]")
            break
        handle_input(value, svc)
