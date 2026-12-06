import csv
import importlib
import io
import os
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


SETTINGS = {"weekly_limit": "500", "categories": "Food\nTravel", "base_currency": "CAD",
            "currencies": "USD, JPY"}


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(setattr, budget, "DB_PATH", budget.DB_PATH)
        budget.DB_PATH = os.path.join(self.directory.name, "budget.db")
        patcher = patch.object(budget, "http_get_json", side_effect=OSError("offline"))
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch.dict(os.environ, {"CATEGORIES": "Food,Travel"}, clear=True):
            budget.init_db()
        self.client = budget.app.test_client()
        self.register(self.client, "owner")

    def register(self, client, username):
        return client.post("/register", data={"username": username, "password": "password123",
                                              "confirm_password": "password123"})

    def count(self, table):
        with budget.get_db() as conn:
            return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # ── Registration toggle ─────────────────────────────────────
    def test_turning_off_registration_blocks_new_accounts(self):
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('name="allow_registration" value="1"\n                 checked', page)

        # Unchecked box: only the hidden "0" is sent.
        self.client.post("/settings", data={**SETTINGS, "allow_registration": "0"})
        visitor = budget.app.test_client()
        self.assertNotIn("Create one", visitor.get("/login").get_data(as_text=True))
        response = visitor.get("/register")
        self.assertEqual(response.status_code, 403)
        self.assertIn("New accounts are turned off", response.get_data(as_text=True))
        self.assertEqual(self.register(visitor, "intruder").status_code, 403)
        self.assertEqual(self.count("users"), 1)

        # Existing accounts still log in.
        self.client.post("/logout")
        response = self.client.post("/login", data={"username": "owner", "password": "password123"})
        self.assertEqual(response.status_code, 302)

        # Checked box sends "0" then "1"; the last one wins.
        self.client.post("/settings", data={**SETTINGS, "allow_registration": ["0", "1"]})
        self.assertIn("Create one", visitor.get("/login").get_data(as_text=True))
        self.assertEqual(self.register(visitor, "friend").status_code, 302)
        self.assertEqual(self.count("users"), 2)

    def test_settings_saved_without_the_field_keep_registration_setting(self):
        self.client.post("/settings", data={**SETTINGS, "allow_registration": "0"})
        self.client.post("/settings", data=SETTINGS)
        with budget.app.test_request_context():
            self.assertFalse(budget.get_settings()["allow_registration"])

    def test_registration_reopens_if_no_accounts_exist(self):
        self.client.post("/settings", data={**SETTINGS, "allow_registration": "0"})
        with budget.get_db() as conn:
            conn.execute("DELETE FROM users")
        visitor = budget.app.test_client()
        self.assertEqual(visitor.get("/register").status_code, 200)
        self.assertEqual(self.register(visitor, "newowner").status_code, 302)

    def test_existing_database_allows_registration_by_default(self):
        with budget.get_db() as conn:
            conn.execute("ALTER TABLE settings DROP COLUMN allow_registration")
        budget.init_db()
        with budget.app.test_request_context():
            self.assertTrue(budget.get_settings()["allow_registration"])

    # ── Category validation ─────────────────────────────────────
    def test_category_must_be_one_of_the_configured_ones(self):
        response = self.client.post("/tracker", data={"description": "Hack", "category": "<b>Anything</b>",
                                                      "amount": "5"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Choose a category from the list.", response.get_data(as_text=True))
        self.assertEqual(self.count("transactions"), 0)
        self.client.post("/tracker", data={"description": "Lunch", "category": "Food", "amount": "5"})
        self.assertEqual(self.count("transactions"), 1)

    def test_edit_keeps_a_removed_category_but_rejects_unknown_ones(self):
        self.client.post("/tracker", data={"description": "Bus", "category": "Travel", "amount": "3"})
        self.client.post("/settings", data={**SETTINGS, "categories": "Food"})
        form = {"description": "Bus", "amount": "4"}
        self.assertEqual(self.client.post("/edit/1", data={**form, "category": "Other"}).status_code, 400)
        self.assertEqual(self.client.post("/edit/1", data={**form, "category": "Travel"}).status_code, 302)
        self.assertEqual(self.client.post("/edit/1", data={**form, "category": "Food"}).status_code, 302)

    # ── CSV export ──────────────────────────────────────────────
    def test_csv_export(self):
        self.client.post("/tracker", data={"description": "Lunch, with \"quotes\"", "category": "Food",
                                           "amount": "12.5"})
        with budget.get_db() as conn:
            conn.execute("INSERT INTO exchange_rates VALUES ('JPY', 'CAD', 0.00886, '2026-12-04', '2999-01-01T00:00:00')")
        self.client.post("/tracker", data={"description": "=HYPERLINK(\"http://evil\")", "category": "Travel",
                                           "amount": "1500", "currency": "JPY"})
        response = self.client.get("/export.csv")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertRegex(response.headers["Content-Disposition"],
                         r'^attachment; filename="budget-transactions-\d{4}-\d{2}-\d{2}\.csv"$')
        text = response.get_data(as_text=True)
        self.assertTrue(text.startswith("﻿"))
        rows = list(csv.reader(io.StringIO(text[1:])))
        self.assertEqual(rows[0], ["Date", "Week", "Description", "Category", "Added By", "Amount",
                                   "Currency", "Original Amount", "Original Currency", "Exchange Rate"])
        self.assertEqual(rows[1][2:], ['Lunch, with "quotes"', "Food", "owner", "12.5", "CAD", "", "", ""])
        self.assertEqual(rows[2][2:], ["'=HYPERLINK(\"http://evil\")", "Travel", "owner", "13.29", "CAD",
                                       "1500", "JPY", "0.00886"])

    def test_csv_export_requires_login(self):
        response = budget.app.test_client().get("/export.csv")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_settings_links_to_export(self):
        self.assertIn('href="/export.csv" download', self.client.get("/settings").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
