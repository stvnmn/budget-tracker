import importlib
import json
import os
import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

RATES = {"USD": 1.4, "JPY": 0.00886, "IDR": 0.000077521, "EUR": 1.6}
SUPPORTED = {"CAD": "Canadian Dollar", "USD": "US Dollar", "JPY": "Japanese Yen",
             "IDR": "Indonesian Rupiah", "EUR": "Euro"}


def setUpModule():
    global budget, import_dir
    import_dir = tempfile.TemporaryDirectory()
    with patch.dict(os.environ, {"DB_PATH": os.path.join(import_dir.name, "import.db")}):
        budget = importlib.import_module("app")


def tearDownModule():
    import_dir.cleanup()


class FakeRateService:
    def __init__(self):
        self.calls = []
        self.down = False

    def __call__(self, path, params=None):
        self.calls.append((path, params))
        if self.down:
            raise OSError("network unreachable")
        if path == "currencies":
            return SUPPORTED
        return {"amount": 1.0, "base": params["base"], "date": "2026-12-04",
                "rates": {params["symbols"]: RATES[params["base"]]}}


class CurrencyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(setattr, budget, "DB_PATH", budget.DB_PATH)
        budget.DB_PATH = os.path.join(self.directory.name, "budget.db")
        self.service = FakeRateService()
        patcher = patch.object(budget, "http_get_json", self.service)
        patcher.start()
        self.addCleanup(patcher.stop)
        budget._supported_currencies = None
        with patch.dict(os.environ, {"CATEGORIES": "Food,Travel"}, clear=True):
            budget.init_db()
        self.client = budget.app.test_client()
        self.client.post("/register", data={
            "username": "tester", "password": "password123",
            "confirm_password": "password123",
        })

    def add(self, **data):
        form = {"description": "Ramen", "category": "Food", "amount": "1500"}
        form.update(data)
        return self.client.post("/tracker", data=form)

    def transactions(self):
        with budget.get_db() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY id")]

    def test_foreign_amount_is_converted_and_original_kept(self):
        response = self.add(currency="JPY")
        self.assertEqual(response.status_code, 302)
        row = self.transactions()[0]
        self.assertEqual(row["amount"], 13.29)
        self.assertEqual(row["original_amount"], 1500)
        self.assertEqual(row["original_currency"], "JPY")
        self.assertEqual(row["exchange_rate"], 0.00886)
        page = self.client.get("/tracker").get_data(as_text=True)
        self.assertIn("$13.29", page)
        self.assertIn("¥1,500", page)
        self.assertIn("$486.71", page)  # budget remaining of the default 500

    def test_base_currency_entry_needs_no_rate_and_is_default(self):
        self.add(amount="12.5")
        self.add(amount="7", currency="CAD")
        self.assertEqual([r["amount"] for r in self.transactions()], [12.5, 7])
        self.assertEqual({r["original_currency"] for r in self.transactions()}, {None})
        self.assertEqual(self.service.calls, [])

    def test_rates_are_cached_between_entries(self):
        self.add(currency="IDR", amount="150000")
        self.add(currency="IDR", amount="50000")
        self.assertEqual(len(self.service.calls), 1)
        self.assertEqual([r["amount"] for r in self.transactions()], [11.63, 3.88])

    def test_stale_cached_rate_is_used_when_service_is_down(self):
        with budget.get_db() as conn:
            conn.execute("INSERT INTO exchange_rates VALUES ('USD', 'CAD', 1.35, '2026-11-01', ?)",
                         ((datetime.now() - timedelta(days=3)).isoformat(),))
        self.service.down = True
        self.assertEqual(self.add(currency="USD", amount="10").status_code, 302)
        self.assertEqual(self.transactions()[0]["amount"], 13.5)

    def test_manual_rate_when_no_rate_is_available(self):
        self.service.down = True
        response = self.add(currency="USD", amount="10", description="Taxi")
        self.assertEqual(response.status_code, 400)
        page = response.get_data(as_text=True)
        self.assertIn("Couldn&#39;t get the USD → CAD exchange rate", page)
        self.assertIn('value="Taxi"', page)
        self.assertNotIn('id="manual-rate" hidden', page)
        self.assertEqual(self.transactions(), [])
        self.assertEqual(self.add(currency="USD", amount="10", exchange_rate="1.38").status_code, 302)
        self.assertEqual(self.transactions()[0]["amount"], 13.8)

    def test_currency_not_in_settings_is_rejected(self):
        response = self.add(currency="EUR")
        self.assertEqual(response.status_code, 400)
        self.assertIn("EUR is not one of your currencies", response.get_data(as_text=True))

    def test_edit_keeps_saved_rate_until_currency_changes(self):
        self.add(currency="JPY")
        row_id = self.transactions()[0]["id"]
        page = self.client.get(f"/edit/{row_id}").get_data(as_text=True)
        self.assertIn('value="1500"', page)
        self.assertIn('<option value="JPY" selected>', page)

        RATES["JPY"] = 0.009
        self.addCleanup(RATES.__setitem__, "JPY", 0.00886)
        with budget.get_db() as conn:
            conn.execute("DELETE FROM exchange_rates")
        edit = {"description": "Ramen", "category": "Food"}
        self.client.post(f"/edit/{row_id}", data={**edit, "amount": "2000", "currency": "JPY"})
        row = self.transactions()[0]
        self.assertEqual((row["amount"], row["exchange_rate"]), (17.72, 0.00886))

        self.client.post(f"/edit/{row_id}", data={**edit, "amount": "20", "currency": "USD"})
        row = self.transactions()[0]
        self.assertEqual((row["amount"], row["original_currency"]), (28.0, "USD"))

        self.client.post(f"/edit/{row_id}", data={**edit, "amount": "25", "currency": "CAD"})
        row = self.transactions()[0]
        self.assertEqual((row["amount"], row["original_amount"], row["original_currency"],
                          row["exchange_rate"]), (25, None, None, None))

    def test_edit_still_offers_a_currency_removed_from_settings(self):
        self.add(currency="IDR")
        self.client.post("/settings", data={"weekly_limit": "500", "categories": "Food",
                                            "base_currency": "CAD",
                                            "currencies": "USD"})
        row_id = self.transactions()[0]["id"]
        page = self.client.get(f"/edit/{row_id}").get_data(as_text=True)
        self.assertIn('<option value="IDR" selected>', page)
        self.assertNotIn('value="JPY"', page)

    def test_settings_edit_currency_list(self):
        form = {"weekly_limit": "500", "categories": "Food", "base_currency": "cad"}
        response = self.client.post("/settings", data={**form, "currencies": "usd, jpy idr,EUR,USD,CAD"})
        self.assertEqual(response.status_code, 302)
        with budget.app.test_request_context():
            settings = budget.get_settings()
        self.assertEqual(settings["base_currency"], "CAD")
        self.assertEqual(settings["currencies"], ["USD", "JPY", "IDR", "EUR"])
        self.assertIn('value="USD, JPY, IDR, EUR"', self.client.get("/settings").get_data(as_text=True))
        page = self.client.get("/tracker").get_data(as_text=True)
        self.assertIn('<option value="EUR">EUR</option>', page)

        response = self.client.post("/settings", data={**form, "currencies": "USD, VND, US"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("3 letters, such as USD: US.", response.get_data(as_text=True))
        response = self.client.post("/settings", data={**form, "currencies": "USD, VND"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Exchange rates aren&#39;t available for VND", response.get_data(as_text=True))

        self.client.post("/settings", data={**form, "currencies": ""})
        self.assertNotIn('id="currency"', self.client.get("/tracker").get_data(as_text=True))

    def test_settings_currency_list_markup(self):
        page = self.client.get("/settings").get_data(as_text=True)
        # The plain comma-separated box stays as the no-JavaScript fallback and carries the value.
        self.assertIn('name="currencies"\n               value="USD, JPY, IDR"', page)
        self.assertIn('<div id="currency-manager" hidden>', page)
        # Suggestions cover every currency the app can format and convert.
        options = re.findall(r'<option value="([A-Z]{3})" label="([^"]+)"></option>', page)
        self.assertEqual({code for code, _ in options}, set(budget.CURRENCY_FORMATS))
        self.assertIn(("JPY", "Japanese Yen"), options)

    def test_settings_skip_rate_service_for_unchanged_currencies(self):
        self.service.down = True
        response = self.client.post("/settings", data={
            "weekly_limit": "600", "categories": "Food",
            "base_currency": "CAD", "currencies": "IDR, USD"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.service.calls, [])

    def test_money_formats_follow_each_currency(self):
        nb = "\u00a0"
        cases = [
            (1234.5, "CAD", None, "$1,234.50"),
            (1234567.4, "IDR", None, f"Rp{nb}1.234.567"),
            (1234.5, "JPY", None, "¥1,235"),
            (1234.5, "EUR", None, f"1.234,50{nb}€"),
            (1234567.891, "INR", None, "₹12,34,567.89"),
            (1234.5, "CHF", None, f"CHF{nb}1\u2019234.50"),
            (-12.345, "CAD", None, "-$12.35"),
            (-0.001, "CAD", None, "$0.00"),
            (20, "USD", "CAD", "US$20.00"),
            (20, "USD", "USD", "$20.00"),
            (1500, "JPY", "CAD", "¥1,500"),
            (12, "XYZ", None, f"XYZ{nb}12.00"),
        ]
        for value, code, base, expected in cases:
            with self.subTest(code=code, value=value):
                self.assertEqual(budget.format_money(value, code, base=base), expected)
        self.assertEqual(set(budget.CURRENCY_FORMATS), set(SUPPORTED) | {
            "AUD", "BRL", "CHF", "CNY", "CZK", "DKK", "GBP", "HKD", "HUF", "ILS", "INR", "ISK",
            "KRW", "MXN", "MYR", "NOK", "NZD", "PHP", "PLN", "RON", "SEK", "SGD", "THB", "TRY", "ZAR"})

    def test_compact_amounts_for_chart_labels(self):
        nb = "\u00a0"
        for value, code, expected in [
            (9999, "CAD", "$9,999"), (12345, "CAD", "$12.3K"), (999999, "CAD", "$1M"),
            (4963017, "IDR", f"Rp{nb}4,96M"), (1.5e9, "IDR", f"Rp{nb}1,5B"),
        ]:
            with self.subTest(value=value, code=code):
                self.assertEqual(budget.format_money(value, code, whole=True, compact=True), expected)
        self.assertEqual(budget.plain_number(1500.0), "1500")
        self.assertEqual(budget.plain_number(12.5), "12.5")

    def test_mobile_markup(self):
        self.add(amount="12.5")
        page = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn('<table class="stack-table">', page)
        self.assertIn('data-label="Amount" class="amount-cell">$12.50</td>', page)
        self.assertIn('aria-current="page"', page)
        page = self.client.get("/tracker").get_data(as_text=True)
        self.assertIn('inputmode="decimal" id="amount"', page)
        self.assertIn('viewport-fit=cover', page)
        self.client.post("/settings", data={"weekly_limit": "2000000", "categories": "Food",
                                            "base_currency": "IDR", "currencies": "CAD",
                                            "confirm_base_change": "1"})
        self.assertIn('value="2000000"', self.client.get("/settings").get_data(as_text=True))
        page = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("kpi-value-long", page)

    def test_budget_currency_drives_formatting_everywhere(self):
        self.add(amount="1500000", currency="CAD")
        self.client.post("/settings", data={
            "weekly_limit": "2000000", "categories": "Food", "base_currency": "IDR",
            "currencies": "CAD, USD", "confirm_base_change": "1"})
        nb = "\u00a0"
        for path in ("/tracker", "/dashboard", "/frameo"):
            page = self.client.get(path).get_data(as_text=True)
            self.assertIn(f"Rp{nb}500.000", page, path)  # remaining
            self.assertIn(f"Rp{nb}2.000.000", page, path)  # weekly limit
        page = self.client.get("/tracker").get_data(as_text=True)
        self.assertIn('data-format=\'{"decimal": ",", "decimals": 0, "group": ".",', page)
        self.assertIn('<option value="IDR">IDR</option>', page)
        self.assertNotIn('value="JPY"', page)

    def test_changing_budget_currency_requires_confirmation(self):
        self.add(amount="10")
        form = {"weekly_limit": "500", "categories": "Food", "base_currency": "USD",
                "currencies": "JPY"}
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('id="base-warning" role="alert" hidden', page)
        self.assertIn('data-saved="CAD"', page)

        response = self.client.post("/settings", data=form)
        self.assertEqual(response.status_code, 400)
        page = response.get_data(as_text=True)
        self.assertNotIn('id="base-warning" role="alert" hidden', page)
        self.assertIn("Your 1 saved transaction keep", page)
        self.assertIn("weekly limit of $500.00", page)
        self.assertIn('<option value="USD" data-example="$1,234,567.89" data-limit="$500.00" selected>', page)
        with budget.app.test_request_context():
            self.assertEqual(budget.get_settings()["base_currency"], "CAD")

        response = self.client.post("/settings", data={**form, "confirm_base_change": "1"})
        self.assertEqual(response.status_code, 302)
        with budget.app.test_request_context():
            self.assertEqual(budget.get_settings()["base_currency"], "USD")
        self.assertEqual(self.transactions()[0]["amount"], 10)  # not converted

        # Saving other settings without changing the currency needs no confirmation.
        response = self.client.post("/settings", data={**form, "weekly_limit": "600"})
        self.assertEqual(response.status_code, 302)

    def test_legacy_symbol_picks_budget_currency(self):
        for symbol, expected in (("£", "GBP"), ("Rp", "IDR"), ("$", "CAD")):
            with self.subTest(symbol=symbol):
                budget.DB_PATH = os.path.join(self.directory.name, f"legacy-{expected}.db")
                with patch.dict(os.environ, {"CURRENCY_SYMBOL": symbol}, clear=True):
                    budget.init_db()
                with budget.app.test_request_context():
                    self.assertEqual(budget.get_settings()["base_currency"], expected)

    def test_rate_endpoint(self):
        self.assertEqual(self.client.get("/rate?currency=JPY").get_json(),
                         {"currency": "JPY", "base": "CAD", "rate": 0.00886, "date": "2026-12-04"})
        self.assertEqual(self.client.get("/rate?currency=../x").status_code, 400)
        self.service.down = True
        self.assertEqual(self.client.get("/rate?currency=USD").status_code, 503)

    def test_existing_database_gets_currency_settings(self):
        budget.DB_PATH = os.path.join(self.directory.name, "legacy.db")
        with sqlite3.connect(budget.DB_PATH) as conn:
            conn.execute("""CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK (id = 1),
                            weekly_limit REAL NOT NULL, categories TEXT NOT NULL,
                            currency_symbol TEXT NOT NULL)""")
            conn.execute("INSERT INTO settings VALUES (1, 300, ?, '$')", (json.dumps(["Food"]),))
            conn.execute("""CREATE TABLE transactions (id INTEGER PRIMARY KEY AUTOINCREMENT,
                            date TEXT NOT NULL, description TEXT NOT NULL, category TEXT NOT NULL,
                            amount REAL NOT NULL, year_week TEXT NOT NULL, username TEXT)""")
            conn.execute("INSERT INTO transactions (date, description, category, amount, year_week) "
                         "VALUES ('2025-01-01 12:00:00', 'Old', 'Food', 10, '2025-W01')")
        with patch.dict(os.environ, {}, clear=True):
            budget.init_db()
            budget.init_db()  # restarting must not reset anything
        with budget.app.test_request_context():
            settings = budget.get_settings()
        self.assertEqual((settings["weekly_limit"], settings["base_currency"], settings["currencies"]),
                         (300, "CAD", ["USD", "JPY", "IDR"]))
        row = self.transactions()[0]
        self.assertEqual((row["amount"], row["original_currency"]), (10, None))


if __name__ == "__main__":
    unittest.main()
