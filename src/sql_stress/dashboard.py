from datetime import datetime

from rich import box
from rich.align import Align
from rich.console import Group, RenderableType
from rich.layout import Layout
from rich.padding import Padding
from rich.panel import Panel
from rich.rule import Rule
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

# Constants
LOG_BUFFER_SIZE = 50
BAR_WIDTH = 20


def generate_load_bar(
    current: float, target: float, width: int = 20, color: str = "white"
) -> Text:
    """Generate a text-based progress bar for load."""
    if target <= 0:
        return Text(" " * width)

    percent = min(1.0, current / target)
    filled = int(width * percent)
    empty = width - filled

    bar = "█" * filled + "░" * empty
    return Text(bar, style=color)


class LoaderState:
    """Manages state for a database loader, including logs, metrics, and progress."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.status = "Initializing..."
        self.ops_count = 0
        self.ops_rate = 0.0
        self.rate_history: list[float] = []
        self.elapsed = 0.0
        self.logs: list[str] = []
        self.stage = "Init"  # Init, Connect, Seed, Load
        self.seed_progress: dict[str, tuple[int, int, str]] = {}
        self.error: str | None = None
        self.paused = False

    def log(self, message: str, style: str = "white") -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.logs.append(f"[{timestamp}] [{style}]{message}[/]")
        if len(self.logs) > LOG_BUFFER_SIZE:
            self.logs.pop(0)

    def set_status(self, status: str) -> None:
        self.status = status
        self.log(status)

    def set_error(self, error: str) -> None:
        self.error = error
        self.log(f"[red]Error: {error}[/]")

    def update_metrics(self, count: int, rate: float, elapsed: float) -> None:
        self.ops_count = count
        self.ops_rate = rate
        self.rate_history.append(rate)
        if len(self.rate_history) > BAR_WIDTH:
            self.rate_history.pop(0)
        self.elapsed = elapsed

    def update_seed_progress(
        self, stage: str, current: int, total: int, status: str
    ) -> None:
        self.seed_progress[stage] = (current, total, status)


def render_loader_panel(
    state: LoaderState, color: str, target_ops: int = 10, subtitle: str = ""
) -> Panel:
    # --- 1. Status Indicator (Spinner/Icon) ---
    is_active = state.stage in ["Connect", "Seed", "Load"] and not state.error

    status_renderable: RenderableType
    if state.error:
        status_renderable = Text(f"[!] {state.status}", style="bold red")
    elif state.paused:
        status_renderable = Text(f"|| PAUSED ({state.status})", style="bold yellow")
    elif is_active:
        status_renderable = Spinner(
            "dots", text=f" {state.status}", style=f"bold {color}"
        )
    else:
        icon = "•"
        if state.stage == "Init":
            icon = "[ ]"
        status_renderable = Text(f"{icon} {state.status}", style=f"bold {color}")

    top_renderables: list[RenderableType] = [Align.center(status_renderable), Text("")]

    # --- 2. Metrics Visualization (Load Phase) ---
    if state.stage == "Load":
        metrics_table = Table.grid(padding=(0, 4))
        metrics_table.add_column(justify="center")
        metrics_table.add_column(justify="center")
        metrics_table.add_column(justify="center")

        load_bar = generate_load_bar(
            state.ops_rate, target_ops, width=BAR_WIDTH, color=color
        )

        metrics_table.add_row(
            Text(f"{state.ops_rate:.1f}", style=f"bold {color} size=2"),
            Text(f"{state.ops_count:,}", style="bold white"),
            Text(f"{state.elapsed:.0f}s", style="dim white"),
        )
        metrics_table.add_row(
            load_bar,
            Text("total ops", style="dim"),
            Text("elapsed", style="dim"),
        )
        percent = int((state.ops_rate / target_ops) * 100) if target_ops > 0 else 0
        metrics_table.add_row(
            Text(f"Goal: {target_ops} ops/s ({percent}%)", style="dim size=1"),
            Text(""),
            Text(""),
        )

        top_renderables.append(Align.center(metrics_table))

    # --- 3. Progress Visualization (Seed Phase) ---
    elif state.stage == "Seed":
        seed_table = Table(box=None, padding=(0, 2), show_header=False)
        for stage, (current, total, status) in state.seed_progress.items():
            progress_text = f"{current}/{total}" if total > 0 else str(current)
            seed_table.add_row(
                Text(stage, style="bold white"),
                Text(progress_text, style="cyan"),
                Text(status, style="dim"),
            )
        top_renderables.append(Align.center(seed_table))

    # --- 4. Activity Log (Bottom Panel) ---
    activity_content: RenderableType = Text("")
    if state.logs:
        log_lines: list[RenderableType] = [Rule(title="Activity", style="dim")]
        for log in state.logs[-6:]:
            try:
                clean_log = log.split("] ", 1)[1]
            except IndexError:
                clean_log = log
            log_lines.append(Text.from_markup(f" [dim]{clean_log}[/]"))

        activity_content = Group(*log_lines)

    # --- Layout Assembly ---
    layout = Layout()
    layout.split_column(
        Layout(name="top", ratio=1),
        Layout(name="bottom", size=7),
    )

    layout["top"].update(Padding(Group(*top_renderables), (1, 0)))
    layout["bottom"].update(activity_content)

    return Panel(
        layout,
        title=f"[bold {color}]{state.name}[/]",
        subtitle=subtitle,
        subtitle_align="right",
        border_style=f"dim {color}",
        box=box.ROUNDED,
        expand=True,
    )
