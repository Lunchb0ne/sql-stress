"""Shared base class and types for database loaders."""

from __future__ import annotations

import random
import time
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .dashboard import LoaderState


class StopEvent(Protocol):
    """Protocol for event objects that can be checked and set."""

    def is_set(self) -> bool:
        """Check if the event is set."""
        ...

    def set(self) -> None:
        """Set the event."""
        ...

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the event to be set."""
        ...


class AbstractDatabaseLoader(ABC):
    """Abstract base class for database loaders."""

    def __init__(self, state: LoaderState | None = None) -> None:
        self.state = state

    @abstractmethod
    def create_database_if_not_exists(self) -> bool:
        """Create the target database if it doesn't exist."""
        pass

    @abstractmethod
    def connect(self) -> bool:
        """Connect to the database."""
        pass

    @abstractmethod
    def create_schema(self) -> None:
        """Create the database schema."""
        pass

    @abstractmethod
    def reset_tables(self) -> None:
        """Reset (truncate) the load-test tables."""
        pass

    @abstractmethod
    def seed_data(self, num_users: int = 100) -> None:
        """Seed initial data into the database."""
        pass

    @abstractmethod
    def close(self) -> None:
        """Close database connections."""
        pass

    @abstractmethod
    def _insert_operation(self) -> None:
        """Perform an insert operation."""
        pass

    @abstractmethod
    def _update_operation(self) -> None:
        """Perform an update operation."""
        pass

    @abstractmethod
    def _select_operation(self) -> None:
        """Perform a select operation."""
        pass

    @abstractmethod
    def _delete_operation(self) -> None:
        """Perform a delete operation."""
        pass

    @abstractmethod
    def _rollback(self) -> None:
        """Rollback the current transaction."""
        pass

    def _log(self, message: str, style: str = "cyan") -> None:
        """Log a message to the state or console."""
        if self.state:
            self.state.log(message, style)
        else:
            print(f"[{self.__class__.__name__}] {message}")

    def _set_status(self, status: str) -> None:
        """Update status in state."""
        if self.state:
            self.state.set_status(status)

    def continuous_load(
        self,
        stop_event: StopEvent,
        ops_per_second: int = 10,
        duration: int | None = None,
    ) -> None:
        """Generate continuous load on the database with drift correction."""
        if self.state:
            self.state.stage = "Load"
            self.state.set_status(f"Running load test @ {ops_per_second} ops/sec")

        operations = ["insert", "update", "select", "delete"]
        weights = [0.3, 0.3, 0.35, 0.05]

        start_time = time.time()
        operation_count = 0

        target_interval = 1.0 / ops_per_second
        next_tick = start_time

        try:
            while not stop_event.is_set():
                if self.state and self.state.paused:
                    stop_event.wait(0.1)
                    next_tick = time.time()  # Reset tick to avoid burst after unpause
                    continue

                if duration and (time.time() - start_time) >= duration:
                    break

                operation = random.choices(operations, weights=weights)[0]

                try:
                    if operation == "insert":
                        self._insert_operation()
                    elif operation == "update":
                        self._update_operation()
                    elif operation == "select":
                        self._select_operation()
                    elif operation == "delete":
                        self._delete_operation()

                    operation_count += 1

                    elapsed = time.time() - start_time
                    rate = operation_count / elapsed if elapsed > 0 else 0

                    if self.state:
                        self.state.update_metrics(operation_count, rate, elapsed)

                except Exception as e:
                    self._log(f"Error during {operation}: {e}", "red")
                    self._rollback()

                # Drift correction: Calculate how long to sleep to maintain the target ops/sec.
                # We subtract the time spent executing the operation from the target interval.
                next_tick += target_interval
                now = time.time()
                sleep_time = next_tick - now

                if sleep_time > 0:
                    if stop_event.wait(sleep_time):
                        break
                elif sleep_time < -target_interval * 5:
                    # Burst Prevention: If we fall significantly behind (5+ intervals),
                    # reset the ticker to the current time. This prevents a massive
                    # burst of operations trying to "catch up" which would skew metrics.
                    next_tick = now

        except KeyboardInterrupt:
            stop_event.set()
            self._log("Stopping continuous load...", "yellow")

        elapsed = time.time() - start_time
        rate = operation_count / elapsed if elapsed > 0 else 0
        self._log(
            f"Completed {operation_count} operations in {elapsed:.1f}s ({rate:.2f} ops/sec)",
            "green",
        )
        # Compatibility alias


DatabaseLoader = AbstractDatabaseLoader
