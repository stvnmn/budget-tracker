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


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.old_path = budget.DB_PATH
        self.addCleanup(setattr, budget, "DB_PATH", self.old_path)
        budget.DB_PATH = os.path.join(self.directory.name, "budget.db")
        with patch.dict(os.environ, {
            "WEEKLY_LIMIT": "750",
            "CATEGORIES": "Food, Travel,Food",
            "CURRENCY_SYMBOL": "£",
        }):
            budget.init_db()
        # Keep tests off the network; currency checks are skipped when the rate service is down.
        patcher = patch.object(budget, "http_get_json", side_effect=OSError("offline"))
        patcher.start()
        self.addCleanup(patcher.stop)
        budget._supported_currencies = None
        self.client = budget.app.test_client()
        self.client.post("/register", data={
            "username": "tester", "password": "password123",
            "confirm_password": "password123",
        })

    def test_initialization_and_settings_persist_across_restart(self):
        response = self.client.get("/settings")
        self.assertIn(b"750.0", response.data)
        self.assertIn("Food\nTravel".encode(), response.data)
        self.assertIn('<option value="GBP" data-example="£1,234,567.89" data-limit="£750.00" selected>',
                      response.get_data(as_text=True))
        response = self.client.post("/settings", data={
            "weekly_limit": "1200.50",
            "categories": "Home\nDining",
            "base_currency": "EUR",
            "confirm_base_change": "1",
        })
        self.assertEqual(response.status_code, 302)
        with patch.dict(os.environ, {
            "WEEKLY_LIMIT": "invalid",
            "CATEGORIES": "",
            "CURRENCY_SYMBOL": "",
        }):
            budget.init_db()
        response = self.client.get("/settings")
        self.assertIn(b"1200.5", response.data)
        self.assertIn(b"Home\nDining", response.data)
        self.assertIn('<option value="EUR" data-example="1.234.567,89\u00a0€" data-limit="1.200,50\u00a0€" selected>',
                      response.get_data(as_text=True))

    def test_settings_apply_everywhere_and_preserve_old_categories(self):
        self.client.post("/tracker", data={
            "description": "Lunch", "category": "Food", "amount": "10",
        })
        with budget.get_db() as conn:
            row_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]
        self.client.post("/settings", data={
            "weekly_limit": "100", "categories": "Travel\nHome",
            "base_currency": "EUR", "confirm_base_change": "1",
        })
        for path in ("/dashboard", "/tracker", "/frameo"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn("90,00\u00a0€".encode(), response.data, path)
            self.assertIn(b"Food", response.data, path)
        tracker = self.client.get("/tracker").get_data(as_text=True)
        self.assertIn('<option value="Home">Home</option>', tracker)
        self.assertNotIn('<option value="Food">Food</option>', tracker)
        edit = self.client.get(f"/edit/{row_id}").get_data(as_text=True)
        self.assertIn('<option value="Food" selected>Food</option>', edit)
        self.client.post(f"/edit/{row_id}", data={
            "description": "Updated lunch", "category": "Food", "amount": "10",
        })
        self.assertIn(b"Updated lunch", self.client.get("/tracker").data)

    def test_description_suggestions_use_saved_history_and_allow_new_entries(self):
        with budget.get_db() as conn:
            conn.executemany(
                "INSERT INTO transactions (date, description, category, amount, year_week) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    ("2025-01-01 12:00:00", 'Old "purchase" & more', "Food", 10, "2025-W01"),
                    ("2025-01-02 12:00:00", 'Old "purchase" & more', "Food", 10, "2025-W01"),
                    ("2025-01-03 12:00:00", "   ", "Food", 10, "2025-W01"),
                ],
            )

        page = self.client.get("/tracker").get_data(as_text=True)
        self.assertIn('list="description-suggestions"', page)
        self.assertEqual(page.count('<option value="Old &#34;purchase&#34; &amp; more">'), 1)
        self.assertNotIn('<option value="   ">', page)
        response = self.client.post("/tracker", data={
            "description": "A new description", "category": "Food", "amount": "10",
        })
        self.assertEqual(response.status_code, 302)
        page = self.client.get("/tracker").get_data(as_text=True)
        self.assertIn('<option value="A new description">', page)

    def test_invalid_input_does_not_change_saved_settings(self):
        for limit, categories, base, confirm in [
            ("0", "Home", "GBP", ""),
            ("nan", "Home", "GBP", ""),
            ("0.001", "Home", "GBP", ""),
            ("100", " \n ", "GBP", ""),
            ("100", "Home\nHome", "GBP", ""),
            ("100", "Home", "XYZ", "1"),
            ("100", "Home", "USD", ""),
        ]:
            with self.subTest(limit=limit, categories=categories, base=base):
                response = self.client.post("/settings", data={
                    "weekly_limit": limit, "categories": categories,
                    "base_currency": base, "confirm_base_change": confirm,
                })
                self.assertEqual(response.status_code, 400)
                self.assertIn(b'role="alert"', response.data)
                with budget.app.test_request_context():
                    self.assertEqual(budget.get_settings()["weekly_limit"], 750)
                    self.assertEqual(budget.get_settings()["categories"], ["Food", "Travel"])
                    self.assertEqual(budget.get_settings()["base_currency"], "GBP")

    def test_invalid_settings_preserve_category_edits_for_retry(self):
        response = self.client.post("/settings", data={
            "weekly_limit": "0", "categories": 'Home & Garden\nDining',
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Home &amp; Garden\nDining", response.data)
        self.assertIn(b'id="category-manager" hidden', response.data)
        self.assertIn(b'src="/static/settings.js"', response.data)

    def test_defaults_without_legacy_environment(self):
        budget.DB_PATH = os.path.join(self.directory.name, "defaults.db")
        with patch.dict(os.environ, {}, clear=True):
            budget.init_db()
        with budget.app.test_request_context():
            self.assertEqual(budget.get_settings(), {
                "weekly_limit": 500, "categories": ["Food", "Groceries"],
                "base_currency": "CAD",
                "currencies": ["USD", "JPY", "IDR"], "allow_registration": True,
            })

    def test_existing_database_is_migrated_without_losing_transactions(self):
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
        with patch.dict(os.environ, {"WEEKLY_LIMIT": "900", "CATEGORIES": "Travel",
                                     "CURRENCY_SYMBOL": "€"}):
            budget.init_db()
        self.client.post("/register", data={
            "username": "tester", "password": "password123",
            "confirm_password": "password123",
        })
        response = self.client.get("/dashboard?YearWeek=2025-W01")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Old purchase", response.data)
        self.assertIn("890,00\u00a0€".encode(), response.data)


if __name__ == "__main__":
    unittest.main()
