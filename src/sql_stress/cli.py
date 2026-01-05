#!/usr/bin/env python3
"""Run both PostgreSQL and MySQL loaders concurrently with a TUI dashboard."""

import argparse
import threading
from typing import Callable

import readchar
from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.traceback import install

from .base_loader import DatabaseLoader
from .dashboard import LoaderState, render_loader_panel
from .mysql_loader import MySQLLoader
from .postgres_loader import PostgresLoader

install(show_locals=True)
console = Console()


def handle_input(
    pg_state: LoaderState, mysql_state: LoaderState, stop_event: threading.Event
) -> None:
    """Listen for keyboard input in a separate thread."""
    while not stop_event.is_set():
        try:
            key = readchar.readkey().lower()
            if key == "q":
                stop_event.set()
                break
            elif key == "p":
                pg_state.paused = not pg_state.paused
            elif key == "m":
                mysql_state.paused = not mysql_state.paused
        except (KeyboardInterrupt, Exception):
            stop_event.set()
            break


def run_loader(
    loader_factory: Callable[[LoaderState], DatabaseLoader],
    stop_event: threading.Event,
    ops_per_second: int,
    duration: int | None,
    reset: bool,
    state: LoaderState,
) -> None:
    """Run a generic database loader in a thread."""
    loader = loader_factory(state)
    try:
        if loader.create_database_if_not_exists():
            if loader.connect():
                loader.create_schema()

                if reset:
                    loader.reset_tables()

                loader.seed_data(num_users=100)
                loader.continuous_load(
                    stop_event=stop_event,
                    duration=duration,
                    ops_per_second=ops_per_second,
                )
    except Exception as e:
        state.set_error(str(e))
    finally:
        if hasattr(loader, "close"):
            loader.close()
        state.set_status("Stopped")


def make_layout(visible_dbs: list[str]) -> Layout:
    """Define the layout based on visible databases."""
    layout = Layout(name="root")

    if len(visible_dbs) == 2:
        layout.split_row(
            Layout(name="postgres", ratio=1),
            Layout(name="mysql", ratio=1),
        )
    elif "postgres" in visible_dbs:
        layout.add_split(Layout(name="postgres"))
    elif "mysql" in visible_dbs:
        layout.add_split(Layout(name="mysql"))

    return layout


def print_summary(pg_state: LoaderState, mysql_state: LoaderState) -> None:
    """Print a summary of the load test session."""
    from rich import box
    from rich.table import Table

    table = Table(title="Load Test Summary", box=box.ROUNDED)
    table.add_column("Database", style="cyan")
    table.add_column("Total Ops", justify="right", style="green")
    table.add_column("Avg Rate", justify="right", style="magenta")
    table.add_column("Duration", justify="right", style="yellow")
    table.add_column("Status", style="white")

    if pg_state.ops_count > 0 or pg_state.error:
        table.add_row(
            "PostgreSQL",
            f"{pg_state.ops_count:,}",
            f"{pg_state.ops_rate:.1f} ops/s",
            f"{pg_state.elapsed:.1f}s",
            f"[red]{pg_state.error}[/]" if pg_state.error else "[green]OK[/]",
        )

    if mysql_state.ops_count > 0 or mysql_state.error:
        table.add_row(
            "MySQL",
            f"{mysql_state.ops_count:,}",
            f"{mysql_state.ops_rate:.1f} ops/s",
            f"{mysql_state.elapsed:.1f}s",
            f"[red]{mysql_state.error}[/]" if mysql_state.error else "[green]OK[/]",
        )

    if table.rows:
        console.print(table)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run database loaders for PostgreSQL and MySQL"
    )
    parser.add_argument(
        "--ops",
        type=int,
        default=10,
        help="Operations per second for each database (default: 10)",
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=None,
        help="Duration in seconds (default: run indefinitely)",
    )
    parser.add_argument(
        "--db",
        choices=["postgres", "mysql", "both"],
        default="both",
        help="Which database to load (default: both)",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset (truncate) load-test tables before seeding",
    )

    args = parser.parse_args()

    pg_state = LoaderState("PostgreSQL")
    mysql_state = LoaderState("MySQL")

    stop_event = threading.Event()
    threads: list[threading.Thread] = []
    visible_dbs: list[str] = []

    if args.db in ["postgres", "both"]:
        visible_dbs.append("postgres")
        t = threading.Thread(
            target=run_loader,
            args=(
                PostgresLoader,
                stop_event,
                args.ops,
                args.duration,
                args.reset,
                pg_state,
            ),
            daemon=True,
        )
        t.start()
        threads.append(t)
    else:
        pg_state.set_status("Disabled")

    if args.db in ["mysql", "both"]:
        visible_dbs.append("mysql")
        t = threading.Thread(
            target=run_loader,
            args=(
                MySQLLoader,
                stop_event,
                args.ops,
                args.duration,
                args.reset,
                mysql_state,
            ),
            daemon=True,
        )
        t.start()
        threads.append(t)
    else:
        mysql_state.set_status("Disabled")

    input_thread = threading.Thread(
        target=handle_input, args=(pg_state, mysql_state, stop_event), daemon=True
    )
    input_thread.start()

    layout = make_layout(visible_dbs)

    try:
        with Live(layout, refresh_per_second=4, screen=True):
            while not stop_event.is_set():
                if not any(t.is_alive() for t in threads) and len(threads) > 0:
                    break

                controls: list[str] = []
                if "postgres" in visible_dbs:
                    controls.append("[bold]p[/][dim]ostgres[/]")
                if "mysql" in visible_dbs:
                    controls.append("[bold]m[/][dim]ysql[/]")
                controls.append("[bold]q[/][dim]uit[/]")
                subtitle = " ".join(controls) + " "

                if "postgres" in visible_dbs:
                    layout["postgres"].update(
                        render_loader_panel(pg_state, "blue", args.ops, subtitle)
                    )
                if "mysql" in visible_dbs:
                    layout["mysql"].update(
                        render_loader_panel(mysql_state, "green", args.ops, subtitle)
                    )

                if stop_event.wait(0.1):
                    break

    except KeyboardInterrupt:
        stop_event.set()
        console.print("Stopping loaders...")

    for t in threads:
        t.join(timeout=5.0)

    console.print("[bold green]Done![/]")
    print_summary(pg_state, mysql_state)


if __name__ == "__main__":
    main()
