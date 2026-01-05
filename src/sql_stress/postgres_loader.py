#!/usr/bin/env python3
"""PostgreSQL database loader for continuous load testing."""

from __future__ import annotations

import os
import random
import time
from typing import Any, cast

import psycopg2
from dotenv import load_dotenv
from psycopg2 import extensions
from psycopg2.extras import execute_batch  # type: ignore

from .base_loader import AbstractDatabaseLoader
from .dashboard import LoaderState

MAX_RETRIES = 5
RETRY_DELAY = 2
DEFAULT_NUM_USERS = 100
DEFAULT_OPS_PER_SECOND = 10


load_dotenv()


class PostgresLoader(AbstractDatabaseLoader):
    def __init__(self, state: LoaderState | None = None) -> None:
        super().__init__(state)
        self.target_database = os.getenv("POSTGRES_DB", "testdb")
        self.conn_params: dict[str, str | int] = {
            "host": os.getenv("POSTGRES_HOST", "localhost"),
            "port": int(os.getenv("POSTGRES_PORT", 5432)),
            "database": self.target_database,
            "user": os.getenv("POSTGRES_USER", "postgres"),
            "password": os.getenv("POSTGRES_PASSWORD", "postgres"),
        }
        self.conn: extensions.connection | None = None
        self.cursor: extensions.cursor | None = None

    def _ensure_connected(self) -> None:
        """Ensure database connection is active."""
        if self.conn is None or self.cursor is None:
            raise RuntimeError("Database not connected")

    def create_database_if_not_exists(self) -> bool:
        """Create the target database if it doesn't exist."""
        # Connect to the default 'postgres' database first to issue CREATE DATABASE
        default_conn_params = self.conn_params.copy()
        default_conn_params["database"] = "postgres"  # Connect to default database
        self._log(f"Ensuring database '{self.target_database}' exists...", "cyan")
        self._set_status("Checking database...")

        try:
            conn = psycopg2.connect(**cast(dict[str, Any], default_conn_params))
            conn.autocommit = True
            cursor = conn.cursor()

            cursor.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s",
                (self.target_database,),
            )
            exists = cursor.fetchone()

            if not exists:
                cursor.execute(f'CREATE DATABASE "{self.target_database}"')
                self._log(f"Created database '{self.target_database}'", "green")
            else:
                self._log(f"Database '{self.target_database}' already exists", "green")

            cursor.close()
            conn.close()
            return True

        except psycopg2.Error as e:
            self._log(f"Error creating database: {e}", "red")
            if self.state:
                self.state.set_error(str(e))
            return False

    def connect(self) -> bool:
        """Establish connection to PostgreSQL database."""
        self._log("Connecting to PostgreSQL...", "cyan")
        self._set_status("Connecting...")

        for attempt in range(MAX_RETRIES):
            try:
                self.conn = psycopg2.connect(**cast(dict[str, Any], self.conn_params))
                self.conn.autocommit = False
                self.cursor = self.conn.cursor()
                self._log(
                    f"Connected to PostgreSQL at {self.conn_params['host']}:{self.conn_params['port']}/{self.target_database}",
                    "green",
                )
                return True
            except psycopg2.OperationalError as e:
                # Linear backoff for connection retries
                if attempt < MAX_RETRIES - 1:
                    self._set_status(f"Retry {attempt + 1}/{MAX_RETRIES}...")
                    time.sleep(RETRY_DELAY)
                else:
                    self._log(f"Failed to connect to PostgreSQL: {e}", "red")
                    if self.state:
                        self.state.set_error(str(e))
                    return False
        return False

    def create_schema(self) -> None:
        """Create test tables if they don't exist."""
        self._ensure_connected()
        assert self.conn is not None
        assert self.cursor is not None

        self._log("Ensuring schema exists...", "cyan")
        self._set_status("Creating schema...")

        try:
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    username VARCHAR(100) NOT NULL UNIQUE,
                    email VARCHAR(255) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                    order_number VARCHAR(50) NOT NULL UNIQUE,
                    total_amount DECIMAL(10, 2) NOT NULL,
                    status VARCHAR(20) DEFAULT 'pending',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS order_items (
                    id SERIAL PRIMARY KEY,
                    order_id INTEGER REFERENCES orders(id) ON DELETE CASCADE,
                    product_name VARCHAR(255) NOT NULL,
                    quantity INTEGER NOT NULL,
                    price DECIMAL(10, 2) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            self.cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_users_email ON users(email)
            """)
            self.cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id)
            """)
            self.cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_order_items_order_id ON order_items(order_id)
            """)

            self.conn.commit()
            self._log("Schema created/verified successfully", "green")
        except Exception as e:
            self.conn.rollback()
            self._log(f"Error creating schema: {e}", "red")
            if self.state:
                self.state.set_error(str(e))
            raise

    def reset_tables(self) -> None:
        """Truncate all load-test tables and reset identities."""
        self._ensure_connected()
        assert self.conn is not None
        assert self.cursor is not None

        self._log("Resetting tables...", "yellow")
        self._set_status("Resetting tables...")

        try:
            self.cursor.execute(
                "TRUNCATE TABLE order_items, orders, users RESTART IDENTITY CASCADE"
            )
            self.conn.commit()
            self._log("Tables reset successfully", "green")
        except Exception as e:
            self.conn.rollback()
            self._log(f"Error resetting tables: {e}", "red")
            if self.state:
                self.state.set_error(str(e))
            raise

    def seed_data(self, num_users: int = 100) -> None:
        """Seed initial data if tables are empty."""
        self._ensure_connected()
        assert self.conn is not None
        assert self.cursor is not None

        if self.state:
            self.state.stage = "Seed"

        try:
            # Idempotency check: Don't re-seed if users already exist
            self.cursor.execute("SELECT COUNT(*) FROM users")
            result = self.cursor.fetchone()
            user_count = result[0] if result else 0

            if user_count > 0:
                self._log(
                    f"Database already seeded ({user_count} users exist)", "green"
                )
                return

            self._log(f"Seeding database with {num_users} users...", "yellow")
            self._set_status("Seeding data...")

            if self.state:
                self.state.update_seed_progress("Users", 0, num_users, "Inserting...")

            users_data: list[tuple[str, str]] = [
                (f"user_{i}", f"user{i}@example.com") for i in range(1, num_users + 1)
            ]
            execute_batch(
                self.cursor,
                "INSERT INTO users (username, email) VALUES (%s, %s)",
                users_data,
            )

            if self.state:
                self.state.update_seed_progress(
                    "Users", len(users_data), num_users, "Complete"
                )

            self.cursor.execute("SELECT id FROM users")
            user_ids: list[int] = [row[0] for row in self.cursor.fetchall()]

            if self.state:
                self.state.update_seed_progress("Orders", 0, 0, "Generating...")

            order_counter = 1
            orders_data: list[tuple[int, str, float, str]] = []
            for user_id in user_ids:
                num_orders = random.randint(2, 5)
                for _ in range(num_orders):
                    orders_data.append(
                        (
                            user_id,
                            f"ORD-{order_counter:06d}",
                            round(random.uniform(10, 500), 2),
                            random.choice(
                                ["pending", "processing", "completed", "cancelled"]
                            ),
                        )
                    )
                    order_counter += 1

            execute_batch(
                self.cursor,
                "INSERT INTO orders (user_id, order_number, total_amount, status) VALUES (%s, %s, %s, %s)",
                orders_data,
            )

            if self.state:
                self.state.update_seed_progress(
                    "Orders", len(orders_data), len(orders_data), "Complete"
                )

            self.cursor.execute("SELECT id FROM orders")
            order_ids: list[int] = [row[0] for row in self.cursor.fetchall()]

            if self.state:
                self.state.update_seed_progress("Order Items", 0, 0, "Generating...")

            products = ["Widget", "Gadget", "Doohickey", "Thingamajig", "Gizmo"]
            items_data: list[tuple[int, str, int, float]] = []
            for order_id in order_ids:
                num_items = random.randint(1, 5)
                for _ in range(num_items):
                    items_data.append(
                        (
                            order_id,
                            random.choice(products),
                            random.randint(1, 10),
                            round(random.uniform(5, 100), 2),
                        )
                    )

            execute_batch(
                self.cursor,
                "INSERT INTO order_items (order_id, product_name, quantity, price) VALUES (%s, %s, %s, %s)",
                items_data,
            )

            self.conn.commit()

            if self.state:
                self.state.update_seed_progress(
                    "Order Items", len(items_data), len(items_data), "Complete"
                )

            self._log(
                f"Seeded {len(users_data)} users, {len(orders_data)} orders, {len(items_data)} items",
                "green",
            )
            self._set_status("Seeding complete")

        except Exception as e:
            self.conn.rollback()
            self._log(f"Error seeding data: {e}", "red")
            if self.state:
                self.state.set_error(str(e))
            raise

    def _insert_operation(self) -> None:
        """Insert a new user and order."""
        self._ensure_connected()
        assert self.cursor is not None
        assert self.conn is not None

        timestamp = int(time.time() * 1000)
        username = f"loadtest_{timestamp}_{random.randint(1000, 9999)}"
        email = f"{username}@loadtest.com"

        self.cursor.execute(
            "INSERT INTO users (username, email) VALUES (%s, %s) RETURNING id",
            (username, email),
        )
        result = self.cursor.fetchone()
        if result is None:
            raise RuntimeError("Failed to insert user: no ID returned")
        user_id = cast(int, result[0])

        order_number = f"LOAD-{timestamp}-{random.randint(1000, 9999)}"
        self.cursor.execute(
            "INSERT INTO orders (user_id, order_number, total_amount, status) VALUES (%s, %s, %s, %s)",
            (user_id, order_number, round(random.uniform(10, 500), 2), "pending"),
        )

        self.conn.commit()

    def _update_operation(self) -> None:
        """Update a random order status."""
        self._ensure_connected()
        assert self.cursor is not None
        assert self.conn is not None

        self.cursor.execute("SELECT id FROM orders ORDER BY RANDOM() LIMIT 1")
        result = self.cursor.fetchone()
        if result:
            order_id = result[0]
            new_status = random.choice(["processing", "completed", "cancelled"])
            self.cursor.execute(
                "UPDATE orders SET status = %s WHERE id = %s",
                (new_status, order_id),
            )
            self.conn.commit()

    def _select_operation(self) -> None:
        """Perform various SELECT queries."""
        self._ensure_connected()
        assert self.cursor is not None

        query_type = random.randint(1, 4)

        if query_type == 1:
            self.cursor.execute(
                """
                SELECT u.id, u.username, COUNT(o.id) as order_count
                FROM users u
                LEFT JOIN orders o ON u.id = o.user_id
                GROUP BY u.id, u.username
                ORDER BY RANDOM()
                LIMIT 10
                """
            )
        elif query_type == 2:
            self.cursor.execute(
                """
                SELECT o.order_number, o.total_amount, o.status, u.username
                FROM orders o
                JOIN users u ON o.user_id = u.id
                ORDER BY o.created_at DESC
                LIMIT 20
                """
            )
        elif query_type == 3:
            self.cursor.execute(
                """
                SELECT o.order_number, oi.product_name, oi.quantity, oi.price
                FROM orders o
                JOIN order_items oi ON o.id = oi.order_id
                ORDER BY RANDOM()
                LIMIT 50
                """
            )
        else:
            self.cursor.execute(
                """
                SELECT status, COUNT(*) as count, SUM(total_amount) as total
                FROM orders
                GROUP BY status
                """
            )

        self.cursor.fetchall()

    def _delete_operation(self) -> None:
        """Delete a random user created by load test."""
        self._ensure_connected()
        assert self.cursor is not None
        assert self.conn is not None

        self.cursor.execute(
            """
            DELETE FROM users
            WHERE username LIKE 'loadtest_%'
            AND id IN (
                SELECT id FROM users WHERE username LIKE 'loadtest_%'
                ORDER BY RANDOM() LIMIT 1
            )
            """
        )
        self.conn.commit()

    def _rollback(self) -> None:
        """Rollback the current transaction."""
        if self.conn:
            self.conn.rollback()

    def close(self) -> None:
        """Close database connection."""
        if self.cursor:
            self.cursor.close()
        if self.conn:
            self.conn.close()
        self._log("PostgreSQL connection closed", "cyan")


def main() -> None:
    import threading

    loader = PostgresLoader()
    stop_event = threading.Event()
    try:
        if not loader.create_database_if_not_exists():
            return
        if not loader.connect():
            return
        loader.create_schema()
        loader.seed_data(num_users=DEFAULT_NUM_USERS)
        t = threading.Timer(5.0, stop_event.set)
        t.start()
        loader.continuous_load(
            stop_event=stop_event, ops_per_second=DEFAULT_OPS_PER_SECOND
        )
    finally:
        loader.close()


if __name__ == "__main__":
    main()
