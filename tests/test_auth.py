import importlib
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch


def setUpModule():
    global budget, import_dir
    import_dir = tempfile.TemporaryDirectory()
    with patch.dict(os.environ, {"DB_PATH": os.path.join(import_dir.name, "import.db")}):
        budget = importlib.import_module("app")


def tearDownModule():
    import_dir.cleanup()


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.old_path = budget.DB_PATH
        self.addCleanup(setattr, budget, "DB_PATH", self.old_path)
        budget.DB_PATH = os.path.join(self.directory.name, "budget.db")
        with patch.dict(os.environ, {"CATEGORIES": "Food,Travel"}):
            budget.init_db()
        self.client = budget.app.test_client()

    def register(self, client, username, password="password123", confirm=None):
        return client.post("/register", data={
            "username": username, "password": password,
            "confirm_password": password if confirm is None else confirm,
        })

    def test_pages_require_login(self):
        for path in ("/", "/dashboard", "/tracker", "/settings", "/edit/1"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn("/login", response.headers["Location"], path)
        response = self.client.post("/tracker", data={
            "description": "Sneaky", "category": "Food", "amount": "5",
        })
        self.assertEqual(response.status_code, 302)
        with budget.get_db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 0)
        self.assertEqual(self.client.get("/login").status_code, 200)
        self.assertEqual(self.client.get("/register").status_code, 200)

    def test_frameo_is_public(self):
        response = self.client.get("/frameo")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"Log out", response.data)

    def test_register_login_logout(self):
        response = self.register(self.client, "alice")
        self.assertEqual(response.status_code, 302)
        page = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("alice", page)
        self.assertIn("Log out", page)
        with budget.get_db() as conn:
            stored = conn.execute("SELECT password_hash FROM users").fetchone()[0]
        self.assertNotIn("password123", stored)

        self.client.post("/logout")
        self.assertEqual(self.client.get("/dashboard").status_code, 302)

        response = self.client.post("/login", data={"username": "alice", "password": "wrong-pass"})
        self.assertEqual(response.status_code, 401)
        self.assertIn(b"Incorrect username or password", response.data)

        response = self.client.post("/login", data={
            "username": "ALICE", "password": "password123", "next": "/tracker",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/tracker"))
        self.assertEqual(self.client.get("/tracker").status_code, 200)

    def test_login_rejects_offsite_redirects(self):
        self.register(self.client, "alice")
        self.client.post("/logout")
        for target in ("https://evil.example", "//evil.example", "/\\evil.example"):
            response = self.client.post("/login", data={
                "username": "alice", "password": "password123", "next": target,
            })
            self.assertTrue(response.headers["Location"].endswith("/dashboard"), target)
            self.client.post("/logout")

    def test_registration_validation(self):
        self.register(self.client, "alice")
        other = budget.app.test_client()
        for username, password, confirm, message in [
            ("ab", "password123", None, b"Username must be"),
            ("bad name", "password123", None, b"Username must be"),
            ("bob", "short", None, b"at least 8 characters"),
            ("bob", "password123", "password456", b"do not match"),
            ("Alice", "password123", None, b"already taken"),
        ]:
            with self.subTest(username=username):
                response = self.register(other, username, password, confirm)
                self.assertEqual(response.status_code, 400)
                self.assertIn(message, response.data)
        with budget.get_db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)

    def test_transactions_record_user_and_dashboard_totals_by_user(self):
        alice = self.client
        bob = budget.app.test_client()
        self.register(alice, "alice")
        self.register(bob, "bob")
        alice.post("/tracker", data={"description": "Lunch", "category": "Food", "amount": "10"})
        bob.post("/tracker", data={"description": "Train", "category": "Travel", "amount": "30"})
        bob.post("/tracker", data={"description": "Snack", "category": "Food", "amount": "5"})

        with budget.get_db() as conn:
            rows = {r["description"]: r["username"] for r in conn.execute(
                "SELECT description, username FROM transactions")}
        self.assertEqual(rows, {"Lunch": "alice", "Train": "bob", "Snack": "bob"})

        # Editing by another user keeps the original author.
        with budget.get_db() as conn:
            lunch_id = conn.execute("SELECT id FROM transactions WHERE description='Lunch'").fetchone()[0]
        bob.post(f"/edit/{lunch_id}", data={"description": "Lunch", "category": "Food", "amount": "15"})
        with budget.get_db() as conn:
            self.assertEqual(conn.execute(
                "SELECT username FROM transactions WHERE id=?", (lunch_id,)).fetchone()[0], "alice")

        page = alice.get("/dashboard").get_data(as_text=True)
        self.assertIn("By User", page)
        self.assertLess(page.index("By Category"), page.index("By User"))
        self.assertIn("Added By", page)
        by_user = page[page.index("By User"):page.index("Transactions —")]
        self.assertLess(by_user.index("bob"), by_user.index("alice"))
        self.assertIn("$35.00", by_user)
        self.assertIn("$15.00", by_user)
        self.assertIn("70.0%", by_user)
        self.assertIn('data-label="Added By">alice', alice.get("/tracker").get_data(as_text=True))

    def test_existing_transactions_are_migrated_and_shown_as_unknown(self):
        budget.DB_PATH = os.path.join(self.directory.name, "legacy.db")
        with sqlite3.connect(budget.DB_PATH) as conn:
            conn.execute("""
                CREATE TABLE transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL,
                    description TEXT NOT NULL, category TEXT NOT NULL,
                    amount REAL NOT NULL, year_week TEXT NOT NULL
                )
            """)
            conn.execute(
                "INSERT INTO transactions (date, description, category, amount, year_week) "
                "VALUES (?, ?, ?, ?, ?)",
                ("2025-01-01 12:00:00", "Old purchase", "Food", 10, "2025-W01"),
            )
        budget.init_db()
        budget.init_db()  # idempotent
        self.register(self.client, "alice")
        page = self.client.get("/dashboard?YearWeek=2025-W01").get_data(as_text=True)
        self.assertIn("Old purchase", page)
        self.assertIn("Unknown", page)

    def test_secret_key_persists_across_restarts(self):
        first = budget.app.secret_key
        budget.init_db()
        self.assertEqual(budget.app.secret_key, first)
        self.register(self.client, "alice")
        budget.init_db()
        self.assertEqual(self.client.get("/dashboard").status_code, 200)

    def test_session_cleared_when_user_no_longer_exists(self):
        self.register(self.client, "alice")
        with budget.get_db() as conn:
            conn.execute("DELETE FROM users")
        self.assertEqual(self.client.get("/dashboard").status_code, 302)


if __name__ == "__main__":
    unittest.main()
