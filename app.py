"""
Budget App — combined Tracker + Dashboard
Single Flask process, SQLite storage, no pandas dependency.
"""
from flask import Flask, Response, g, render_template, request, redirect, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
import csv
import io
import json
import math
import re
import secrets
import sqlite3
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

app = Flask(__name__)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

DB_PATH         = os.environ.get("DB_PATH", "/data/budget.db")
APP_TITLE       = os.environ.get("APP_TITLE", "Budget Tracker")
# Frankfurter serves European Central Bank reference rates; no API key needed.
RATE_API_URL    = os.environ.get("RATE_API_URL", "https://api.frankfurter.dev/v1").rstrip("/")
RATE_CACHE_TTL  = timedelta(hours=6)
CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}$")

# How each currency is written where it's used: name, symbol, unambiguous symbol
# (used when two currencies on screen share a symbol), pattern, decimals,
# thousands separator, decimal separator. Covers every currency the rate service offers.
NBSP = "\u00a0"
CURRENCY_FORMATS = {
    "AUD": ("Australian Dollar",    "$",    "A$",   "{s}{n}",          2, ",", "."),
    "BRL": ("Brazilian Real",       "R$",   "R$",   "{s}" + NBSP + "{n}", 2, ".", ","),
    "CAD": ("Canadian Dollar",      "$",    "CA$",  "{s}{n}",          2, ",", "."),
    "CHF": ("Swiss Franc",          "CHF",  "CHF",  "{s}" + NBSP + "{n}", 2, "\u2019", "."),
    "CNY": ("Chinese Yuan",         "¥",    "CN¥",  "{s}{n}",          2, ",", "."),
    "CZK": ("Czech Koruna",         "Kč",   "Kč",   "{n}" + NBSP + "{s}", 2, NBSP, ","),
    "DKK": ("Danish Krone",         "kr.",  "DKK",  "{n}" + NBSP + "{s}", 2, ".", ","),
    "EUR": ("Euro",                 "€",    "€",    "{n}" + NBSP + "{s}", 2, ".", ","),
    "GBP": ("British Pound",        "£",    "£",    "{s}{n}",          2, ",", "."),
    "HKD": ("Hong Kong Dollar",     "HK$",  "HK$",  "{s}{n}",          2, ",", "."),
    "HUF": ("Hungarian Forint",     "Ft",   "Ft",   "{n}" + NBSP + "{s}", 0, NBSP, ","),
    "IDR": ("Indonesian Rupiah",    "Rp",   "Rp",   "{s}" + NBSP + "{n}", 0, ".", ","),
    "ILS": ("Israeli New Shekel",   "₪",    "₪",    "{s}{n}",          2, ",", "."),
    "INR": ("Indian Rupee",         "₹",    "₹",    "{s}{n}",          2, ",", "."),
    "ISK": ("Icelandic Króna",      "kr",   "ISK",  "{n}" + NBSP + "{s}", 0, ".", ","),
    "JPY": ("Japanese Yen",         "¥",    "JP¥",  "{s}{n}",          0, ",", "."),
    "KRW": ("South Korean Won",     "₩",    "₩",    "{s}{n}",          0, ",", "."),
    "MXN": ("Mexican Peso",         "$",    "MX$",  "{s}{n}",          2, ",", "."),
    "MYR": ("Malaysian Ringgit",    "RM",   "RM",   "{s}{n}",          2, ",", "."),
    "NOK": ("Norwegian Krone",      "kr",   "NOK",  "{n}" + NBSP + "{s}", 2, NBSP, ","),
    "NZD": ("New Zealand Dollar",   "$",    "NZ$",  "{s}{n}",          2, ",", "."),
    "PHP": ("Philippine Peso",      "₱",    "₱",    "{s}{n}",          2, ",", "."),
    "PLN": ("Polish Złoty",         "zł",   "zł",   "{n}" + NBSP + "{s}", 2, NBSP, ","),
    "RON": ("Romanian Leu",         "lei",  "lei",  "{n}" + NBSP + "{s}", 2, ".", ","),
    "SEK": ("Swedish Krona",        "kr",   "SEK",  "{n}" + NBSP + "{s}", 2, NBSP, ","),
    "SGD": ("Singapore Dollar",     "$",    "S$",   "{s}{n}",          2, ",", "."),
    "THB": ("Thai Baht",            "฿",    "฿",    "{s}{n}",          2, ",", "."),
    "TRY": ("Turkish Lira",         "₺",    "₺",    "{s}{n}",          2, ".", ","),
    "USD": ("US Dollar",            "$",    "US$",  "{s}{n}",          2, ",", "."),
    "ZAR": ("South African Rand",   "R",    "R",    "{s}" + NBSP + "{n}", 2, NBSP, ","),
}
# Used once to pick a budget currency for databases created before currencies existed.
LEGACY_SYMBOL_CURRENCIES = {"£": "GBP", "€": "EUR", "¥": "JPY", "₹": "INR", "Rp": "IDR",
                            "₩": "KRW", "R$": "BRL", "₱": "PHP", "฿": "THB", "₺": "TRY"}


def currency_format(code):
    fmt = CURRENCY_FORMATS.get(code)
    if fmt is None:
        return {"name": code, "symbol": code, "intl_symbol": code,
                "pattern": "{s}" + NBSP + "{n}", "decimals": 2, "group": ",", "decimal": "."}
    name, symbol, intl_symbol, pattern, decimals, group, decimal = fmt
    return {"name": name, "symbol": symbol, "intl_symbol": intl_symbol, "pattern": pattern,
            "decimals": decimals, "group": group, "decimal": decimal}


def format_money(value, code, base=None, whole=False, compact=False):
    """Write `value` the way `code` is usually written, e.g. $1,234.56 or Rp 1.234.567.

    A currency that isn't `base` but shares its symbol gets an unambiguous one (US$).
    `compact` shortens amounts of 10,000 and up for tight spaces such as chart
    labels: Rp 4,96M, $12.3K.
    """
    fmt = currency_format(code)
    if compact and abs(value) >= 10_000:
        for divisor, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
            if abs(value) >= divisor * 0.9995:  # 999,999 -> 1M, not 1000K
                scaled = Decimal(str(abs(value) / divisor))
                digits = max(0, 2 - scaled.adjusted())  # keep 3 significant digits
                scaled = scaled.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
                number = f"{scaled:f}".rstrip("0").rstrip(".") if digits else f"{scaled:f}"
                number = number.replace(".", fmt["decimal"]) + suffix
                sign = "-" if value < 0 else ""
                return sign + fmt["pattern"].format(s=fmt["symbol"], n=number)
    decimals = 0 if whole else fmt["decimals"]
    value = Decimal(str(value)).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
    sign = "-" if value < 0 else ""
    number = f"{abs(value):,.{decimals}f}"
    if code == "INR":  # Indian grouping: 12,34,567.89
        whole_part, _, fraction = number.replace(",", "").partition(".")
        head, tail = whole_part[:-3], whole_part[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        number = ",".join(([head] if head else []) + groups + [tail]) + ("." + fraction if fraction else "")
    number = number.replace(",", "\0").replace(".", fmt["decimal"]).replace("\0", fmt["group"])
    symbol = fmt["symbol"]
    if base and code != base and symbol == currency_format(base)["symbol"]:
        symbol = fmt["intl_symbol"]
    return sign + fmt["pattern"].format(s=symbol, n=number)


@app.template_filter("money")
def money_filter(value, code=None, whole=False, compact=False):
    base = get_settings()["base_currency"]
    return format_money(value, code or base, base=base, whole=whole, compact=compact)


@app.template_filter("plain")
def plain_number(value):
    """A number for an input's value: 1500.0 -> 1500, 12.5 -> 12.5."""
    return f"{float(value):.10f}".rstrip("0").rstrip(".")


@app.context_processor
def inject_app_settings():
    base = get_settings()["base_currency"]
    return {
        "app_title": APP_TITLE,
        "base_currency": base,
        "base_format": currency_format(base),
        "current_user": g.get("user"),
    }


CATEGORY_PALETTE = [
    ("#e8448c", "#fce7f3", "#be185d", "#4a1535", "#f9a8d4"),
    ("#2d8ff4", "#dbeafe", "#1d4ed8", "#1e3a5f", "#93c5fd"),
    ("#f59e0b", "#fef3c7", "#92400e", "#4a3210", "#fbbf24"),
    ("#22c55e", "#dcfce7", "#166534", "#143d25", "#86efac"),
    ("#8b5cf6", "#ede9fe", "#5b21b6", "#31205f", "#c4b5fd"),
    ("#14b8a6", "#ccfbf1", "#115e59", "#123f3b", "#5eead4"),
    ("#f97316", "#ffedd5", "#9a3412", "#4a2715", "#fdba74"),
    ("#ec4899", "#fce7f3", "#9d174d", "#4a1535", "#f9a8d4"),
]

# ─────────────────────────────────────────────────────────────────
# Database helpers
# ─────────────────────────────────────────────────────────────────

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                date        TEXT    NOT NULL,
                description TEXT    NOT NULL,
                category    TEXT    NOT NULL,
                amount      REAL    NOT NULL,
                year_week   TEXT    NOT NULL,
                username    TEXT
            )
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(transactions)")}
        for name, decl in (("username", "TEXT"), ("original_amount", "REAL"),
                           ("original_currency", "TEXT"), ("exchange_rate", "REAL")):
            if name not in columns:
                conn.execute(f"ALTER TABLE transactions ADD COLUMN {name} {decl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_year_week ON transactions(year_week)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                created_at    TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS app_secret (
                id  INTEGER PRIMARY KEY CHECK (id = 1),
                key TEXT NOT NULL
            )
        """)
        # Shared by all Gunicorn workers and kept across restarts.
        conn.execute("INSERT OR IGNORE INTO app_secret VALUES (1, ?)", (secrets.token_hex(32),))
        app.secret_key = os.environ.get("SECRET_KEY") or conn.execute(
            "SELECT key FROM app_secret WHERE id=1"
        ).fetchone()["key"]
        conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                id              INTEGER PRIMARY KEY CHECK (id = 1),
                weekly_limit    REAL NOT NULL,
                categories      TEXT NOT NULL,
                currency_symbol TEXT NOT NULL
            )
        """)
        if conn.execute("SELECT 1 FROM settings WHERE id=1").fetchone() is None:
            weekly_limit = float(os.environ.get("WEEKLY_LIMIT", "500"))
            categories = list(dict.fromkeys(
                category.strip()
                for category in os.environ.get("CATEGORIES", "Food,Groceries").split(",")
                if category.strip()
            ))
            currency_symbol = os.environ.get("CURRENCY_SYMBOL", "$").strip()
            if not math.isfinite(weekly_limit) or weekly_limit < 0.01:
                raise ValueError("WEEKLY_LIMIT must be a finite number of at least 0.01")
            if not categories:
                raise ValueError("CATEGORIES must contain at least one comma-separated category")
            if not currency_symbol:
                raise ValueError("CURRENCY_SYMBOL must not be empty")
            conn.execute(
                "INSERT OR IGNORE INTO settings (id, weekly_limit, categories, currency_symbol) "
                "VALUES (1, ?, ?, ?)",
                (weekly_limit, json.dumps(categories), currency_symbol),
            )
        settings_columns = {row["name"] for row in conn.execute("PRAGMA table_info(settings)")}
        for name in ("base_currency", "currencies"):
            if name not in settings_columns:
                conn.execute(f"ALTER TABLE settings ADD COLUMN {name} TEXT")
        if "allow_registration" not in settings_columns:
            conn.execute("ALTER TABLE settings ADD COLUMN allow_registration INTEGER NOT NULL DEFAULT 1")
        row = conn.execute(
            "SELECT base_currency, currencies, currency_symbol FROM settings WHERE id=1"
        ).fetchone()
        if row["base_currency"] is None:
            base_currency = os.environ.get("BASE_CURRENCY", "").strip().upper() or \
                LEGACY_SYMBOL_CURRENCIES.get(row["currency_symbol"], "CAD")
            if not CURRENCY_CODE_RE.match(base_currency):
                raise ValueError("BASE_CURRENCY must be a 3-letter currency code such as CAD")
            conn.execute("UPDATE settings SET base_currency=? WHERE id=1", (base_currency,))
        if row["currencies"] is None:
            currencies = parse_currency_codes(os.environ.get("CURRENCIES", "USD,JPY,IDR"))
            if any(not CURRENCY_CODE_RE.match(code) for code in currencies):
                raise ValueError("CURRENCIES must be comma-separated 3-letter currency codes")
            conn.execute("UPDATE settings SET currencies=? WHERE id=1", (json.dumps(currencies),))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS exchange_rates (
                base       TEXT NOT NULL,
                quote      TEXT NOT NULL,
                rate       REAL NOT NULL,
                rate_date  TEXT,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (base, quote)
            )
        """)
        conn.commit()


def get_settings():
    if "budget_settings" not in g:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
        g.budget_settings = {
            "weekly_limit": row["weekly_limit"],
            "categories": json.loads(row["categories"]),
            "base_currency": row["base_currency"],
            "currencies": json.loads(row["currencies"]),
            "allow_registration": bool(row["allow_registration"]),
        }
    return g.budget_settings


def registration_open():
    """New accounts can be created if Settings allows it, or if nobody can log in yet."""
    if get_settings()["allow_registration"]:
        return True
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None


# ─────────────────────────────────────────────────────────────────
# Currency conversion
# ─────────────────────────────────────────────────────────────────

class RateUnavailable(Exception):
    pass


def parse_currency_codes(text):
    """Split 'usd, JPY idr' into ['USD', 'JPY', 'IDR'], dropping duplicates."""
    return list(dict.fromkeys(code for code in re.split(r"[\s,]+", text.upper()) if code))


def http_get_json(path, params=None):
    url = f"{RATE_API_URL}/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "budget-tracker"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.load(resp)


def get_exchange_rate(from_code, to_code):
    """Return (rate, rate_date) to convert one unit of from_code into to_code.

    Rates are cached in the database for RATE_CACHE_TTL. If the rate service
    can't be reached, the last cached rate is used, however old.
    """
    if from_code == to_code:
        return 1.0, None
    with get_db() as conn:
        cached = conn.execute(
            "SELECT rate, rate_date, fetched_at FROM exchange_rates WHERE base=? AND quote=?",
            (from_code, to_code),
        ).fetchone()
    if cached and datetime.now() - datetime.fromisoformat(cached["fetched_at"]) < RATE_CACHE_TTL:
        return cached["rate"], cached["rate_date"]
    try:
        data = http_get_json("latest", {"base": from_code, "symbols": to_code})
        rate = float(data["rates"][to_code])
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError("invalid rate")
        rate_date = str(data.get("date") or "") or None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if cached:
            return cached["rate"], cached["rate_date"]
        raise RateUnavailable(
            f"Couldn't get the {from_code} → {to_code} exchange rate right now."
        ) from exc
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO exchange_rates VALUES (?, ?, ?, ?, ?)",
            (from_code, to_code, rate, rate_date, datetime.now().isoformat(timespec="seconds")),
        )
    return rate, rate_date


_supported_currencies = None


def get_supported_currencies():
    """Currency codes the rate service can convert, or None if it can't be reached."""
    global _supported_currencies
    if _supported_currencies is None:
        try:
            data = http_get_json("currencies")
            if not isinstance(data, dict) or not data:
                raise ValueError("unexpected response")
        except (OSError, ValueError) as exc:
            app.logger.warning("Could not load supported currencies: %s", exc)
            return None
        _supported_currencies = set(data)
    return _supported_currencies


class EntryError(Exception):
    def __init__(self, message, needs_rate=False):
        super().__init__(message)
        self.needs_rate = needs_rate


def check_category(form, allowed_categories):
    if form.get("category", "") not in allowed_categories:
        raise EntryError("Choose a category from the list.")


def amount_fields(form, allowed_currencies, saved_currency=None, saved_rate=None):
    """Turn the posted amount/currency into the transaction's stored amount fields.

    `amount` is always in the base currency so every total keeps working;
    the original amount, currency and frozen rate are kept alongside it.
    An existing transaction keeps its saved rate while its currency is unchanged.
    """
    base = get_settings()["base_currency"]
    currency = form.get("currency", base).strip().upper() or base
    if currency not in allowed_currencies:
        raise EntryError(f"{currency} is not one of your currencies.")
    try:
        entered = float(form.get("amount", ""))
    except ValueError:
        entered = math.nan
    if not math.isfinite(entered) or entered <= 0:
        raise EntryError("Enter an amount greater than 0.")
    if currency == base:
        return {"amount": round(entered, 2), "original_amount": None,
                "original_currency": None, "exchange_rate": None}

    manual_rate = form.get("exchange_rate", "").strip()
    if manual_rate:
        try:
            rate = float(manual_rate)
        except ValueError:
            rate = math.nan
        if not math.isfinite(rate) or rate <= 0:
            raise EntryError("Enter an exchange rate greater than 0.", needs_rate=True)
    elif currency == saved_currency and saved_rate:
        rate = saved_rate
    else:
        try:
            rate, _ = get_exchange_rate(currency, base)
        except RateUnavailable as exc:
            raise EntryError(f"{exc} Enter the rate below to save this transaction.",
                             needs_rate=True) from exc
    return {"amount": round(entered * rate, 2), "original_amount": entered,
            "original_currency": currency, "exchange_rate": rate}


@app.template_filter("rate")
def format_rate(value):
    return f"{value:.6g}"


# ─────────────────────────────────────────────────────────────────
# Authentication
# ─────────────────────────────────────────────────────────────────

USERNAME_RE         = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
MIN_PASSWORD_LENGTH = 8
# /frameo stays public: it runs on an old photo-frame WebView that can't log in.
PUBLIC_ENDPOINTS    = {"login", "register", "static", "frameo"}


@app.before_request
def load_user():
    g.user = None
    user_id = session.get("user_id")
    if user_id is not None:
        with get_db() as conn:
            row = conn.execute(
                "SELECT id, username FROM users WHERE id=?", (user_id,)
            ).fetchone()
        if row is None:
            session.clear()
        else:
            g.user = dict(row)
    if g.user is None and request.endpoint not in PUBLIC_ENDPOINTS:
        return redirect(url_for("login", next=request.full_path.rstrip("?")))


def safe_next(target):
    """Only allow redirects to paths on this site."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for("dashboard")


def start_session(user_id):
    session.clear()
    session.permanent = True
    session["user_id"] = user_id


# ─────────────────────────────────────────────────────────────────
# Shared helpers
# ─────────────────────────────────────────────────────────────────

def yearweek_for(dt: datetime) -> str:
    y, w, _ = dt.isocalendar()
    return f"{y}-W{w:02d}"


def category_styles(categories):
    configured_categories = get_settings()["categories"]
    names = list(configured_categories)
    names.extend(sorted(set(categories) - set(configured_categories)))
    styles = {}
    for index, name in enumerate(names):
        color, background, text, dark_background, dark_text = CATEGORY_PALETTE[
            index % len(CATEGORY_PALETTE)
        ]
        styles[name] = {
            "category_color": color,
            "category_badge_background": background,
            "category_badge_color": text,
            "category_dark_badge_background": dark_background,
            "category_dark_badge_color": dark_text,
        }
    return styles


# ─────────────────────────────────────────────────────────────────
# Tracker helpers
# ─────────────────────────────────────────────────────────────────

def get_weekly_summary():
    now = datetime.now()
    yw  = yearweek_for(now)
    with get_db() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(amount),0) AS total FROM transactions WHERE year_week=?",
            (yw,)
        ).fetchone()
    budget_available = get_settings()["weekly_limit"] - row["total"]
    days_to_end      = 6 - now.weekday()
    return budget_available, days_to_end


def get_last_week_summary():
    yw = yearweek_for(datetime.now() - timedelta(weeks=1))
    with get_db() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(amount),0) AS total FROM transactions WHERE year_week=?",
            (yw,)
        ).fetchone()
    total = row["total"]
    return total, get_settings()["weekly_limit"] - total


def get_current_week_rows():
    yw = yearweek_for(datetime.now())
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM transactions WHERE year_week=? ORDER BY date ASC",
            (yw,)
        ).fetchall()

    styles = category_styles(r["category"] for r in rows)
    running = 0.0
    enriched = []
    for r in rows:
        running += r["amount"]
        enriched.append({
            **dict(r),
            **styles[r["category"]],
            "weekly_total": round(running, 2),
        })
    enriched.reverse()   # newest first for display
    return enriched


# ─────────────────────────────────────────────────────────────────
# Dashboard helpers
# ─────────────────────────────────────────────────────────────────

DAY_ORDER = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def all_year_weeks():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT DISTINCT year_week FROM transactions ORDER BY year_week"
        ).fetchall()
    weeks = [r["year_week"] for r in rows]
    # Always include current week even if empty
    current = yearweek_for(datetime.now())
    if current not in weeks:
        weeks.append(current)
    return sorted(weeks)


def week_transactions(yw: str):
    with get_db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM transactions WHERE year_week=? ORDER BY date DESC",
            (yw,)
        ).fetchall()]


def build_dashboard_data(yw: str):
    rows = week_transactions(yw)

    # ── parse week date range ──────────────────────────────────
    year, week = yw.split("-W")
    year, week = int(year), int(week)
    monday = datetime.fromisocalendar(year, week, 1).date()
    sunday = datetime.fromisocalendar(year, week, 7).date()
    week_range_label = f"{monday.strftime('%b %d, %Y')} – {sunday.strftime('%b %d, %Y')}"

    today     = datetime.now().date()
    days_left = max((sunday - today).days, 0)

    # ── totals ────────────────────────────────────────────────
    total_spend = round(sum(r["amount"] for r in rows), 2)
    weekly_limit = get_settings()["weekly_limit"]
    remaining   = round(weekly_limit - total_spend, 2)

    # ── category breakdown ────────────────────────────────────
    by_category = {}
    for r in rows:
        by_category[r["category"]] = by_category.get(r["category"], 0) + r["amount"]
    styles = category_styles(by_category)
    category_names = list(styles)
    category_total = sum(by_category.values())

    # ── user breakdown ────────────────────────────────────────
    by_user = {}
    for r in rows:
        name = r["username"] or "Unknown"
        by_user[name] = by_user.get(name, 0) + r["amount"]
    user_data = [
        {
            "name": name,
            "total": round(total, 2),
            "pct": round((total / category_total) * 100, 1) if category_total else 0,
        }
        for name, total in sorted(by_user.items(), key=lambda item: (-item[1], item[0].lower()))
    ]

    # ── highest transaction ────────────────────────────────────
    if rows:
        highest = max(rows, key=lambda r: r["amount"])
    else:
        highest = {"amount": 0, "description": "—"}

    # ── daily pivot (Mon–Sun) ─────────────────────────────────
    pivot = {day: {cat: 0.0 for cat in category_names} for day in DAY_ORDER}
    for r in rows:
        dt       = datetime.strptime(r["date"], "%Y-%m-%d %H:%M:%S")
        day_name = dt.strftime("%A")
        cat      = r["category"]
        if day_name in pivot and cat in pivot[day_name]:
            pivot[day_name][cat] += r["amount"]

    category_data = []
    for category in category_names:
        daily = [round(pivot[day][category], 2) for day in DAY_ORDER]
        total = round(by_category.get(category, 0), 2)
        category_data.append({
            "name": category,
            "total": total,
            "pct": round((total / category_total) * 100, 1) if category_total else 0,
            "daily": daily,
            **styles[category],
        })

    daily_totals = [
        round(sum(pivot[day].values()), 2)
        for day in DAY_ORDER
    ]

    max_val = max(daily_totals) if max(daily_totals) > 0 else 1
    scale   = 180 / max_val

    for category in category_data:
        category["heights"] = [int(value * scale) for value in category["daily"]]

    for transaction in rows:
        transaction.update(styles[transaction["category"]])

    tick_step = max_val / 5
    y_ticks   = [round(tick_step * i, 1) for i in range(6)]

    return dict(
        budget           = weekly_limit,
        total_spend      = total_spend,
        remaining        = remaining,
        days_left        = days_left,
        week_range_label = week_range_label,
        category_data    = category_data,
        user_data        = user_data,
        highest_item     = highest,
        day_order        = DAY_ORDER,
        daily_totals     = daily_totals,
        y_ticks          = y_ticks,
        y_max            = max_val,
        transactions     = rows,
        last_refreshed   = datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


# ─────────────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────────────

@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("dashboard"))
    next_url = request.values.get("next", "")
    username = ""
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        with get_db() as conn:
            row = conn.execute(
                "SELECT id, password_hash FROM users WHERE username=?", (username,)
            ).fetchone()
        if row is not None and check_password_hash(row["password_hash"], password):
            start_session(row["id"])
            return redirect(safe_next(next_url))
        error = "Incorrect username or password."
    return render_template("login.html", username=username, error=error, next_url=next_url,
                           registration_open=registration_open()), 401 if error else 200


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user is not None:
        return redirect(url_for("dashboard"))
    if not registration_open():
        return render_template("register.html", closed=True), 403
    username = ""
    errors = []
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm  = request.form.get("confirm_password", "")
        if not USERNAME_RE.match(username):
            errors.append("Username must be 3–32 characters: letters, numbers, dots, dashes or underscores.")
        if len(password) < MIN_PASSWORD_LENGTH:
            errors.append(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
        elif password != confirm:
            errors.append("Passwords do not match.")
        if not errors:
            try:
                with get_db() as conn:
                    cursor = conn.execute(
                        "INSERT INTO users (username, password_hash, created_at) VALUES (?,?,?)",
                        (username, generate_password_hash(password, method="pbkdf2:sha256"),
                         datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                    )
                start_session(cursor.lastrowid)
                return redirect(url_for("dashboard"))
            except sqlite3.IntegrityError:
                errors.append("That username is already taken.")
    return render_template("register.html", username=username, errors=errors), 400 if errors else 200


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def root():
    return redirect(url_for("dashboard"))


@app.route("/settings", methods=["GET", "POST"])
def settings():
    current = get_settings()
    values = {
        "weekly_limit": current["weekly_limit"],
        "categories": "\n".join(current["categories"]),
        "base_currency": current["base_currency"],
        "currencies": ", ".join(current["currencies"]),
        "allow_registration": current["allow_registration"],
    }
    errors = []
    base_change_needs_confirm = False
    if request.method == "POST":
        values = {
            "weekly_limit": request.form.get("weekly_limit", "").strip(),
            "categories": request.form.get("categories", ""),
            "base_currency": request.form.get("base_currency", values["base_currency"]).strip().upper(),
            "currencies": request.form.get("currencies", values["currencies"]),
            # A hidden "0" comes before the checkbox's "1", so the last value wins;
            # a form without the field at all keeps the current setting.
            "allow_registration": request.form.getlist("allow_registration")[-1:] != ["0"]
                                  if "allow_registration" in request.form
                                  else values["allow_registration"],
        }
        try:
            weekly_limit = float(values["weekly_limit"])
        except ValueError:
            weekly_limit = 0
        if not math.isfinite(weekly_limit) or weekly_limit < 0.01:
            errors.append("Weekly limit must be a number of at least 0.01.")
        categories = [name.strip() for name in values["categories"].splitlines() if name.strip()]
        if not categories:
            errors.append("Enter at least one category.")
        elif len(categories) != len(set(categories)):
            errors.append("Categories must be unique.")
        base_currency = values["base_currency"]
        if base_currency != current["base_currency"]:
            if base_currency not in CURRENCY_FORMATS:
                errors.append("Choose a budget currency from the list.")
            elif request.form.get("confirm_base_change") != "1":
                base_change_needs_confirm = True
                errors.append("Changing the budget currency doesn't convert existing amounts. "
                              "Confirm the change below to save it.")
        currencies = [code for code in parse_currency_codes(values["currencies"])
                      if code != base_currency]
        malformed = [code for code in currencies if not CURRENCY_CODE_RE.match(code)]
        if malformed:
            errors.append("Currency codes must be 3 letters, such as USD: " + ", ".join(malformed) + ".")
        # Only ask the rate service about codes that weren't saved before.
        new_codes = {base_currency, *currencies} - {current["base_currency"], *current["currencies"]}
        if not errors and new_codes:
            supported = get_supported_currencies()
            unsupported = sorted(new_codes - supported) if supported is not None else []
            if unsupported:
                errors.append(
                    "Exchange rates aren't available for " + ", ".join(unsupported)
                    + ". Supported codes: " + ", ".join(sorted(supported)) + "."
                )
        if not errors:
            with get_db() as conn:
                conn.execute(
                    "UPDATE settings SET weekly_limit=?, categories=?, currency_symbol=?, "
                    "base_currency=?, currencies=?, allow_registration=? WHERE id=1",
                    (weekly_limit, json.dumps(categories),
                     currency_format(base_currency)["symbol"], base_currency, json.dumps(currencies),
                     int(values["allow_registration"])),
                )
            return redirect(url_for("settings", saved=1))
    with get_db() as conn:
        transaction_count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    base_options = sorted({*CURRENCY_FORMATS, current["base_currency"]})
    return render_template(
        "settings.html", values=values, errors=errors,
        saved=request.method == "GET" and request.args.get("saved") == "1",
        saved_base=current["base_currency"],
        base_options=[{
            "code": code,
            "name": currency_format(code)["name"],
            "example": format_money(1234567.89, code),
            "limit": format_money(current["weekly_limit"], code),
        } for code in base_options],
        transaction_count=transaction_count,
        base_change_needs_confirm=base_change_needs_confirm,
    ), 400 if errors else 200


def spreadsheet_safe(text):
    """Stop spreadsheet apps from treating text such as '=HYPERLINK(...)' as a formula."""
    text = text or ""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@app.route("/export.csv")
def export_csv():
    base = get_settings()["base_currency"]
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM transactions ORDER BY date, id").fetchall()
    out = io.StringIO()
    out.write("\ufeff")  # lets Excel read the file as UTF-8 (Rp, ¥, accents)
    writer = csv.writer(out)
    writer.writerow(["Date", "Week", "Description", "Category", "Added By", "Amount", "Currency",
                     "Original Amount", "Original Currency", "Exchange Rate"])
    for r in rows:
        foreign = r["original_currency"] is not None
        writer.writerow([
            r["date"], r["year_week"], spreadsheet_safe(r["description"]),
            spreadsheet_safe(r["category"]), spreadsheet_safe(r["username"] or "Unknown"),
            plain_number(r["amount"]), base,
            plain_number(r["original_amount"]) if foreign else "",
            r["original_currency"] or "",
            f"{r['exchange_rate']:.10g}" if foreign else "",
        ])
    filename = f"budget-transactions-{datetime.now():%Y-%m-%d}.csv"
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.route("/dashboard")
def dashboard():
    weeks    = all_year_weeks()
    selected = request.args.get("YearWeek", weeks[-1] if weeks else yearweek_for(datetime.now()))
    if selected not in weeks:
        selected = weeks[-1]

    data = build_dashboard_data(selected)
    return render_template("dashboard.html",
        weeks=weeks, selected_week=selected, **data)


@app.route("/frameo")
def frameo():
    """Lightweight dashboard for low-power displays (Frameo, e-ink, kiosk).
    Pure HTML/CSS — no JavaScript, no web fonts, minimal CPU/GPU load."""
    weeks    = all_year_weeks()
    selected = yearweek_for(datetime.now())
    if selected not in weeks:
        selected = weeks[-1] if weeks else selected
    data = build_dashboard_data(selected)
    return render_template("frameo.html", selected_week=selected, **data)


def entry_currencies(extra=None):
    settings = get_settings()
    codes = [settings["base_currency"], *settings["currencies"]]
    if extra and extra not in codes:
        codes.append(extra)
    return codes


@app.route("/rate")
def rate():
    """Live conversion preview for the entry forms."""
    currency = request.args.get("currency", "").upper()
    base = get_settings()["base_currency"]
    if not CURRENCY_CODE_RE.match(currency):
        return {"error": "Unknown currency."}, 400
    try:
        value, rate_date = get_exchange_rate(currency, base)
    except RateUnavailable as exc:
        return {"error": str(exc)}, 503
    return {"currency": currency, "base": base, "rate": value, "date": rate_date}


@app.route("/tracker", methods=["GET", "POST"])
def tracker():
    error, needs_rate = None, False
    if request.method == "POST":
        try:
            check_category(request.form, get_settings()["categories"])
            fields = amount_fields(request.form, entry_currencies())
        except EntryError as exc:
            error, needs_rate = str(exc), exc.needs_rate
        else:
            now = datetime.now()
            with get_db() as conn:
                conn.execute(
                    "INSERT INTO transactions (date,description,category,amount,year_week,username,"
                    "original_amount,original_currency,exchange_rate) VALUES (?,?,?,?,?,?,?,?,?)",
                    (now.strftime("%Y-%m-%d %H:%M:%S"),
                     request.form["description"],
                     request.form["category"],
                     fields["amount"],
                     yearweek_for(now),
                     g.user["username"],
                     fields["original_amount"],
                     fields["original_currency"],
                     fields["exchange_rate"]),
                )
                conn.commit()
            return redirect(url_for("tracker"))

    budget_available, days_to_end    = get_weekly_summary()
    last_week_total,  last_week_diff = get_last_week_summary()
    rows = get_current_week_rows()
    with get_db() as conn:
        descriptions = [row["description"] for row in conn.execute(
            "SELECT DISTINCT description FROM transactions "
            "WHERE TRIM(description) != '' ORDER BY description COLLATE NOCASE"
        )]

    return render_template("tracker.html",
        data             = rows,
        descriptions     = descriptions,
        categories       = get_settings()["categories"],
        currencies       = entry_currencies(),
        budget_available = budget_available,
        days_to_end      = days_to_end,
        weekly_limit     = get_settings()["weekly_limit"],
        last_week_total  = last_week_total,
        last_week_diff   = last_week_diff,
        error            = error,
        needs_rate       = needs_rate,
        form             = request.form if error else {},
    ), 400 if error else 200


@app.route("/delete/<int:row_id>", methods=["POST"])
def delete(row_id):
    with get_db() as conn:
        conn.execute("DELETE FROM transactions WHERE id=?", (row_id,))
        conn.commit()
    return redirect(url_for("tracker"))


@app.route("/edit/<int:row_id>", methods=["GET", "POST"])
def edit(row_id):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id=?", (row_id,)).fetchone()
    if row is None:
        return redirect(url_for("tracker"))
    row = dict(row)
    currencies = entry_currencies(row["original_currency"])
    error, needs_rate = None, False
    if request.method == "POST":
        try:
            # A category removed from Settings stays valid for the rows that already use it.
            check_category(request.form, [*get_settings()["categories"], row["category"]])
            fields = amount_fields(request.form, currencies,
                                   saved_currency=row["original_currency"],
                                   saved_rate=row["exchange_rate"])
        except EntryError as exc:
            error, needs_rate = str(exc), exc.needs_rate
        else:
            with get_db() as conn:
                conn.execute(
                    "UPDATE transactions SET description=?,category=?,amount=?,"
                    "original_amount=?,original_currency=?,exchange_rate=? WHERE id=?",
                    (request.form["description"],
                     request.form["category"],
                     fields["amount"],
                     fields["original_amount"],
                     fields["original_currency"],
                     fields["exchange_rate"],
                     row_id),
                )
                conn.commit()
            return redirect(url_for("tracker"))
    return render_template("edit.html", row=row, categories=get_settings()["categories"],
                           currencies=currencies, error=error, needs_rate=needs_rate,
                           form=request.form if error else {}), 400 if error else 200


# ─────────────────────────────────────────────────────────────────
init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=3080, debug=False)
