import html
import importlib
import os
import re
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


class DeleteTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(setattr, budget, "DB_PATH", budget.DB_PATH)
        budget.DB_PATH = os.path.join(self.directory.name, "budget.db")
        with patch.dict(os.environ, {"CATEGORIES": "Food"}, clear=True):
            budget.init_db()
        self.client = budget.app.test_client()
        self.client.post("/register", data={
            "username": "tester", "password": "password123",
            "confirm_password": "password123",
        })

    def add(self, description):
        self.client.post("/tracker", data={"description": description,
                                           "category": "Food", "amount": "5"})
        with budget.get_db() as conn:
            return conn.execute("SELECT MAX(id) FROM transactions").fetchone()[0]

    def count(self):
        with budget.get_db() as conn:
            return conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]

    def test_delete_requires_post(self):
        row_id = self.add("Lunch")
        # A plain link (or a browser prefetching one) must not delete anything.
        self.assertEqual(self.client.get(f"/delete/{row_id}").status_code, 405)
        self.assertEqual(self.count(), 1)
        response = self.client.post(f"/delete/{row_id}")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.count(), 0)

    def test_delete_requires_login(self):
        row_id = self.add("Lunch")
        anonymous = budget.app.test_client()
        response = anonymous.post(f"/delete/{row_id}")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        self.assertEqual(self.count(), 1)

    def test_description_cannot_inject_script_into_delete_confirmation(self):
        payload = "x');alert(document.cookie);('\" onmouseover=\"alert(1)"
        row_id = self.add(payload)
        page = self.client.get("/tracker").get_data(as_text=True)
        form = re.search(rf'<form class="delete-form"[^>]*action="/delete/{row_id}"[^>]*>', page).group(0)
        # The script is fixed text; the description only appears in data-confirm.
        self.assertIn('onsubmit="return confirm(this.dataset.confirm)"', form)
        self.assertNotIn("onclick", page)
        attributes = dict(re.findall(r'([\w-]+)="([^"]*)"', form))
        self.assertEqual(set(attributes), {"class", "method", "action", "data-confirm", "onsubmit"})
        self.assertEqual(html.unescape(attributes["data-confirm"]), f'Delete "{payload}"?')


if __name__ == "__main__":
    unittest.main()
