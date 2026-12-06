"""
Budget App — combined Tracker + Dashboard
Single Flask process, SQLite storage, no pandas dependency.
"""
from flask import Flask, g, render_template, request, redirect, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
import json
import math
import re
import secrets
import sqlite3
import os
from datetime import datetime, timedelta

app = Flask(__name__)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

DB_PATH         = os.environ.get("DB_PATH", "/data/budget.db")
APP_TITLE       = os.environ.get("APP_TITLE", "Budget Tracker")


@app.context_processor
def inject_app_settings():
    return {
        "app_title": APP_TITLE,
        "currency_symbol": get_settings()["currency_symbol"],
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
        if "username" not in columns:
            conn.execute("ALTER TABLE transactions ADD COLUMN username TEXT")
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
                "INSERT OR IGNORE INTO settings VALUES (1, ?, ?, ?)",
                (weekly_limit, json.dumps(categories), currency_symbol),
            )
        conn.commit()


def get_settings():
    if "budget_settings" not in g:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
        g.budget_settings = {
            "weekly_limit": row["weekly_limit"],
            "categories": json.loads(row["categories"]),
            "currency_symbol": row["currency_symbol"],
        }
    return g.budget_settings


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
    return render_template("login.html", username=username, error=error,
                           next_url=next_url), 401 if error else 200


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user is not None:
        return redirect(url_for("dashboard"))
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
        "currency_symbol": current["currency_symbol"],
    }
    errors = []
    if request.method == "POST":
        values = {
            "weekly_limit": request.form.get("weekly_limit", "").strip(),
            "categories": request.form.get("categories", ""),
            "currency_symbol": request.form.get("currency_symbol", "").strip(),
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
        if not values["currency_symbol"]:
            errors.append("Enter a currency symbol.")
        elif len(values["currency_symbol"]) > 16:
            errors.append("Currency symbol must be 16 characters or fewer.")
        if not errors:
            with get_db() as conn:
                conn.execute(
                    "UPDATE settings SET weekly_limit=?, categories=?, currency_symbol=? WHERE id=1",
                    (weekly_limit, json.dumps(categories), values["currency_symbol"]),
                )
            return redirect(url_for("settings", saved=1))
    return render_template("settings.html", values=values, errors=errors,
                           saved=request.method == "GET" and request.args.get("saved") == "1"), 400 if errors else 200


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


@app.route("/tracker", methods=["GET", "POST"])
def tracker():
    if request.method == "POST":
        now      = datetime.now()
        date_str = now.strftime("%Y-%m-%d %H:%M:%S")
        yw       = yearweek_for(now)
        with get_db() as conn:
            conn.execute(
                "INSERT INTO transactions (date,description,category,amount,year_week,username) "
                "VALUES (?,?,?,?,?,?)",
                (date_str,
                 request.form["description"],
                 request.form["category"],
                 float(request.form["amount"]),
                 yw,
                 g.user["username"])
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
        budget_available = budget_available,
        days_to_end      = days_to_end,
        weekly_limit     = get_settings()["weekly_limit"],
        last_week_total  = last_week_total,
        last_week_diff   = last_week_diff,
    )


@app.route("/delete/<int:row_id>")
def delete(row_id):
    with get_db() as conn:
        conn.execute("DELETE FROM transactions WHERE id=?", (row_id,))
        conn.commit()
    return redirect(url_for("tracker"))


@app.route("/edit/<int:row_id>", methods=["GET", "POST"])
def edit(row_id):
    with get_db() as conn:
        if request.method == "POST":
            conn.execute(
                "UPDATE transactions SET description=?,category=?,amount=? WHERE id=?",
                (request.form["description"],
                 request.form["category"],
                 float(request.form["amount"]),
                 row_id)
            )
            conn.commit()
            return redirect(url_for("tracker"))
        row = dict(conn.execute(
            "SELECT * FROM transactions WHERE id=?", (row_id,)
        ).fetchone())
    return render_template("edit.html", row=row, categories=get_settings()["categories"])


# ─────────────────────────────────────────────────────────────────
init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=3080, debug=False)
