#!/usr/bin/env python3
"""MySQL database loader for continuous load testing."""

from __future__ import annotations

import os
import random
import time
from typing import cast

import mysql.connector
from dotenv import load_dotenv
from mysql.connector.cursor import MySQLCursor

from .base_loader import AbstractDatabaseLoader
from .dashboard import LoaderState

MAX_RETRIES = 5
RETRY_DELAY = 2
DEFAULT_NUM_USERS = 100
DEFAULT_OPS_PER_SECOND = 10


load_dotenv()


class MySQLLoader(AbstractDatabaseLoader):
    def __init__(self, state: LoaderState | None = None) -> None:
        super().__init__(state)
        self.target_database = os.getenv("MYSQL_DATABASE", "testdb")
        self.conn_params: dict[str, str | int | bool] = {
            "host": os.getenv("MYSQL_HOST", "localhost"),
            "port": int(os.getenv("MYSQL_PORT", 3306)),
            "user": os.getenv("MYSQL_USER", "mysql"),
            "password": os.getenv("MYSQL_PASSWORD", "mysql"),
            "database": self.target_database,
            "autocommit": False,
        }
        self.conn: mysql.connector.MySQLConnection | None = None
        self.cursor: MySQLCursor | None = None

    def _ensure_connected(self) -> None:
        """Ensure database connection is active."""
        if self.conn is None or self.cursor is None:
            raise RuntimeError("Database not connected")

    def create_database_if_not_exists(self) -> bool:
        default_params: dict[str, str | int | bool] = self.conn_params.copy()
        # Remove database from params to connect without specifying one
        # This allows us to connect to the server even if the target DB doesn't exist
        default_params.pop("database", None)

        self._log(f"Ensuring database '{self.target_database}' exists...", "cyan")
        self._set_status(f"Checking/creating database '{self.target_database}'...")
        try:
            conn = mysql.connector.connect(**default_params)
            cursor = conn.cursor()
            cursor.execute(
                "SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA WHERE SCHEMA_NAME = %s",
                (self.target_database,),
            )
            exists = cursor.fetchone()

            if not exists:
                cursor.execute(
                    f"CREATE DATABASE `{self.target_database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
                self._log(f"Created database '{self.target_database}'", "green")
            else:
                self._log(f"Database '{self.target_database}' already exists", "green")

            cursor.close()
            conn.close()
            self._set_status("Database check complete")
            return True
        except mysql.connector.Error as e:
            self._log(f"Error creating database: {e}", "red")
            if self.state:
                self.state.set_error(str(e))
            return False

    def connect(self) -> bool:
        """Establish connection to MySQL database."""
        self._log("Connecting to MySQL...", "cyan")
        self._set_status("Connecting...")

        for attempt in range(MAX_RETRIES):
            try:
                # Type ignore because connect returns various connection types but we treat it as MySQLConnection
                self.conn = mysql.connector.connect(**self.conn_params)  # type: ignore
                if self.conn is None:
                    raise RuntimeError("Failed to obtain connection object")
                self.cursor = self.conn.cursor()
                self._log(
                    f"Connected to MySQL at {self.conn_params['host']}:{self.conn_params['port']}/{self.target_database}",
                    "green",
                )
                return True
            except mysql.connector.Error as e:
                # Linear backoff for connection retries
                if attempt < MAX_RETRIES - 1:
                    self._set_status(f"Retry {attempt + 1}/{MAX_RETRIES}...")
                    time.sleep(RETRY_DELAY)
                else:
                    self._log(f"Failed to connect to MySQL: {e}", "red")
                    if self.state:
                        self.state.set_error(str(e))
                    return False
        return False

    def create_schema(self) -> None:
        self._ensure_connected()
        assert self.conn is not None
        assert self.cursor is not None

        self._log("Ensuring schema exists...", "cyan")
        self._set_status("Creating schema...")

        try:
            self.cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    username VARCHAR(100) NOT NULL UNIQUE,
                    email VARCHAR(255) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                    INDEX idx_email (email)
                ) ENGINE=InnoDB
                """
            )

            self.cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    user_id INT NOT NULL,
                    order_number VARCHAR(50) NOT NULL UNIQUE,
                    total_amount DECIMAL(10, 2) NOT NULL,
                    status VARCHAR(20) DEFAULT 'pending',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                    INDEX idx_user_id (user_id),
                    INDEX idx_status (status)
                ) ENGINE=InnoDB
                """
            )

            self.cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS order_items (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    order_id INT NOT NULL,
                    product_name VARCHAR(255) NOT NULL,
                    quantity INT NOT NULL,
                    price DECIMAL(10, 2) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE,
                    INDEX idx_order_id (order_id)
                ) ENGINE=InnoDB
                """
            )

            self.conn.commit()
            self._log("Schema created/verified successfully", "green")
        except mysql.connector.Error as e:
            self.conn.rollback()
            self._log(f"Error creating schema: {e}", "red")
            if self.state:
                self.state.set_error(str(e))
            raise

    def reset_tables(self) -> None:
        self._ensure_connected()
        assert self.conn is not None
        assert self.cursor is not None

        self._log("Resetting tables...", "yellow")
        self._set_status("Resetting tables...")

        try:
            self.cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            self.cursor.execute("TRUNCATE TABLE order_items")
            self.cursor.execute("TRUNCATE TABLE orders")
            self.cursor.execute("TRUNCATE TABLE users")
            self.cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            self.conn.commit()
            self._log("Tables reset successfully", "green")
        except mysql.connector.Error as e:
            self.conn.rollback()
            self._log(f"Error resetting tables: {e}", "red")
            if self.state:
                self.state.set_error(str(e))
            raise

    def seed_data(self, num_users: int = 100) -> None:
        self._ensure_connected()
        assert self.conn is not None
        assert self.cursor is not None

        if self.state:
            self.state.stage = "Seed"

        try:
            # Idempotency check: Don't re-seed if users already exist
            self.cursor.execute("SELECT COUNT(*) FROM users")
            result = self.cursor.fetchone()
            user_count = cast(int, result[0]) if result else 0

            if user_count > 0:
                self._log(
                    f"Database already seeded ({user_count} users exist)", "green"
                )
                return

            self._log(f"Seeding database with {num_users} users...", "yellow")
            self._set_status("Seeding data...")

            # Insert users
            if self.state:
                self.state.update_seed_progress("Users", 0, num_users, "Inserting...")

            users_data: list[tuple[str, str]] = [
                (f"user_{i}", f"user{i}@example.com") for i in range(1, num_users + 1)
            ]
            self.cursor.executemany(
                "INSERT INTO users (username, email) VALUES (%s, %s)", users_data
            )

            if self.state:
                self.state.update_seed_progress(
                    "Users", len(users_data), num_users, "Complete"
                )

            # Fetch users and create orders
            self.cursor.execute("SELECT id FROM users")
            user_ids: list[int] = [cast(int, row[0]) for row in self.cursor.fetchall()]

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

            self.cursor.executemany(
                "INSERT INTO orders (user_id, order_number, total_amount, status) VALUES (%s, %s, %s, %s)",
                orders_data,
            )

            if self.state:
                self.state.update_seed_progress(
                    "Orders", len(orders_data), len(orders_data), "Complete"
                )

            # Fetch orders and create items
            self.cursor.execute("SELECT id FROM orders")
            order_ids: list[int] = [cast(int, row[0]) for row in self.cursor.fetchall()]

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

            self.cursor.executemany(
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

        except mysql.connector.Error as e:
            self.conn.rollback()
            self._log(f"Error seeding data: {e}", "red")
            if self.state:
                self.state.set_error(str(e))
            raise

    def _insert_operation(self) -> None:
        self._ensure_connected()
        # These asserts help type checkers know these are not None after _ensure_connected
        assert self.cursor is not None
        assert self.conn is not None

        timestamp = int(time.time() * 1000)
        username = f"loadtest_{timestamp}_{random.randint(1000, 9999)}"
        email = f"{username}@loadtest.com"

        self.cursor.execute(
            "INSERT INTO users (username, email) VALUES (%s, %s)", (username, email)
        )
        user_id = self.cursor.lastrowid

        order_number = f"LOAD-{timestamp}-{random.randint(1000, 9999)}"
        self.cursor.execute(
            "INSERT INTO orders (user_id, order_number, total_amount, status) VALUES (%s, %s, %s, %s)",
            (user_id, order_number, round(random.uniform(10, 500), 2), "pending"),
        )

        self.conn.commit()

    def _update_operation(self) -> None:
        self._ensure_connected()
        assert self.cursor is not None
        assert self.conn is not None

        self.cursor.execute("SELECT id FROM orders ORDER BY RAND() LIMIT 1")
        result = self.cursor.fetchone()
        if result:
            order_id = cast(int, result[0])
            new_status = random.choice(["processing", "completed", "cancelled"])
            self.cursor.execute(
                "UPDATE orders SET status = %s WHERE id = %s",
                (new_status, order_id),
            )
            self.conn.commit()

    def _select_operation(self) -> None:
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
                ORDER BY RAND()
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
                ORDER BY RAND()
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
        self._ensure_connected()
        assert self.cursor is not None
        assert self.conn is not None

        self.cursor.execute(
            """
            DELETE FROM users
            WHERE username LIKE 'loadtest_%'
            ORDER BY RAND()
            LIMIT 1
            """
        )
        self.conn.commit()

    def _rollback(self) -> None:
        """Rollback the current transaction."""
        if self.conn:
            self.conn.rollback()

    def close(self) -> None:
        if self.cursor:
            self.cursor.close()
        if self.conn:
            self.conn.close()
        self._log("MySQL connection closed", "cyan")


def main() -> None:
    import threading

    loader = MySQLLoader()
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
