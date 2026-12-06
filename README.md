# Budget Tracker

A self-hosted weekly budget tracker with a transaction list and spending dashboard. It runs in Docker and stores its data in a local SQLite database.

## Features

- User accounts with login, logout, and self-service sign-up that can be turned off in Settings
- CSV export of all transactions
- Weekly spending dashboard with category and per-user breakdowns and transaction history
- Each transaction records the user who added it
- Add, edit, and delete transactions
- Enter spending in other currencies (for example USD, JPY, IDR); it is converted into your budget currency at the day's exchange rate
- Description suggestions based on saved transactions, while still allowing new descriptions
- Configurable weekly budget, categories, budget currency, timezone, and app title
- SQLite database stored separately from the container
- Responsive layout and system-aware dark mode

## Requirements

- Docker Engine
- Docker Compose v2

## Quick start

Clone the repository and start the app:

```sh
git clone https://github.com/stvnmn/budget-tracker.git
cd budget-tracker
docker compose up -d --build
```

Open [http://localhost:3080](http://localhost:3080).

The Compose setup stores the database at `/DATA/AppData/budget_app/data/budget.db` on the host. To use a different location, change the host path in the `volumes` section of `docker-compose.yml`. Back up this directory regularly.

## Configuration

Open **Settings** in the app to change the weekly limit, categories, and currencies. Use the category buttons to add, edit, or delete categories, then select **Save Settings** to apply your changes. Settings are saved in the SQLite database and persist across container restarts and updates. Removing or renaming a category does not change existing transactions. Historical transactions remain visible and retain their original category.

The weekly limit applies to all displayed weeks, including historical weeks.

### Currencies

Settings has a **Budget currency** (default `CAD`) and a list of **Other currencies** (default `USD, JPY, IDR`). Each one shows as its own chip with a remove button. To add one, type a code (`EUR`) or a name (`Euro`) and pick from the suggestions. Unsupported codes, duplicates and your budget currency are flagged as you type, and the server checks the list again when you save.

The budget currency sets how every amount is written: its symbol, where the symbol goes, thousands and decimal separators, and decimal places. For example, CAD shows as `$1,234.56`, IDR as `Rp 1.234.567`, JPY as `¥1,235`, and EUR as `1.234,56 €`. If an amount in another currency uses the same symbol as your budget currency, it gets a distinct one, for example `US$` when your budget is in CAD.

Changing the budget currency does **not** convert anything. Saved transactions and the weekly limit keep their numbers and are only relabelled. Transactions entered in other currencies keep the rate they were converted at. Settings warns you about this and asks you to confirm before saving the change.

On Data Entry, choose a currency next to the amount. The form shows a converted preview, and the transaction is saved in your budget currency, so every total and the weekly limit keep working. The original amount, currency, and exchange rate are stored with it, and the transaction list shows the original amount under the converted one. Each browser remembers the last currency you picked, which helps when you're travelling.

Exchange rates are daily European Central Bank reference rates from [Frankfurter](https://frankfurter.dev). No API key is needed. Rates are cached for 6 hours. If the service can't be reached, the last cached rate is used; if there is none, the form asks you to enter the rate. A transaction keeps its saved rate when you edit the amount. Changing its currency looks up the current rate. To use a different Frankfurter-compatible server, set `RATE_API_URL`. The app needs outbound internet access to fetch rates.

Set the timezone in the `environment` section of `docker-compose.yml`. The app title can also be set in a `.env` file in the project directory:

```dotenv
APP_TITLE=Budget Tracker
```

| Variable | Default | Description |
|---|---|---|
| `DB_PATH` | `/data/budget.db` | SQLite database path inside the container; change in Compose if needed |
| `TZ` | `Etc/UTC` | Timezone used for transaction timestamps and week calculations |
| `APP_TITLE` | `Budget Tracker` | Name shown in the app and browser title |

New databases default to a weekly limit of 500, categories Food and Groceries, and the `$` symbol.

### Upgrading from environment-based settings

On the first start with this version, the app initializes database settings from the existing `WEEKLY_LIMIT`, `CATEGORIES` (comma-separated), and `CURRENCY_SYMBOL` environment variables, if supplied. If replacing your Compose file, keep your old values in its `environment` section for that first start, or enter them on the Settings page afterward. Once initialized, the saved settings take precedence and these variables can be removed; changing them later will not change saved settings. When currencies are first added to an existing database, the budget currency is chosen from `BASE_CURRENCY` if set; otherwise it is inferred from the saved currency symbol (for example `£` becomes GBP), and anything else defaults to CAD. Check it on the Settings page after upgrading.

## ZimaOS / CasaOS

### Publish the image to GitHub Container Registry

The workflow in `.github/workflows/publish-image.yml` automatically builds and publishes multi-architecture images (`linux/amd64` and `linux/arm64`) to `ghcr.io/stvnmn/budget-tracker` when code is pushed to `main` or a version tag such as `v1.0.0` is pushed. It runs the test suite first, on the same Python image as the Dockerfile, and only publishes if the tests pass. Pull requests run the tests without publishing. It also supports manual runs from the repository's **Actions** tab. The `main` branch image is tagged `latest`, which is what the ZimaOS Compose file uses. The workflow uses GitHub's built-in token; no registry credentials need to be added to repository secrets.

After the first successful workflow run, open the container package from the repository's **Packages** section and set its visibility to **Public** in **Package settings** so ZimaOS can pull without registry credentials. This is separate from making the source repository public.

In ZimaOS, open **App Store → Custom Install → Compose**, paste the ZimaOS Compose file, and install. The `pull_policy: always` setting tells Docker Compose to check GHCR for the current image when deploying.

The ZimaOS Compose template supports app title and timezone changes through its environment section. Use the Settings page for the weekly limit, categories, and currencies. Keep its database mount path, `/DATA/AppData/budget_app/data:/data`, unchanged when updating if you want to continue using the same database. Back up the database before replacing an existing deployment. Stop or uninstall a previous deployment first, but do not delete its app data; duplicate deployments can conflict because they use the same container name and port.

For code updates, push to `main`, wait for the **Publish container image** workflow to succeed, then redeploy/update the ZimaOS app so it pulls the new `latest` image. To use this template for a fork, change the image in both the workflow and the Compose file to the fork's GHCR package path.

## Security and privacy

The app stores transactions in its SQLite database on the host; the repository and container image contain the application, not your runtime database. Do not commit `.env` files, database backups, or personal transaction data.

Every page requires a login. Passwords are stored as salted PBKDF2 hashes, and sessions last 30 days. All signed-in users share the same budget data and settings.

While sign-up is on, anyone who can reach the published port (`3080` by default) can create an account from the login page, so a login alone does not keep strangers out. Once everyone has an account, clear **Allow new accounts** in Settings. The sign-up page then refuses new accounts, and existing accounts can still log in. If the database has no accounts at all, sign-up reopens automatically so you can't be locked out. Even with sign-up off, keep the app on a trusted network; do not expose it directly to the public internet. For remote access, use a VPN or an access-controlled HTTPS reverse proxy.

The session signing key is generated on first start and stored in the database. To supply your own, set a `SECRET_KEY` environment variable. Changing the key signs everyone out.

Transactions added before accounts existed are shown as added by "Unknown". The `/frameo` page is the one exception to the login requirement, so that older photo-frame browsers can display it. Anyone who can reach the app can see that week's totals and transactions there without signing in.

Making the source repository or container image public makes the code and image downloadable by anyone; it does not by itself expose your NAS or its database.

## Data backup

The database is stored in `/DATA/AppData/budget_app/data/budget.db` by default. To make a consistent backup, stop the container, copy the file to a safe location outside the repository, then start the container again. The default container name is `budget_app`:

```sh
docker stop budget_app
cp /DATA/AppData/budget_app/data/budget.db "$HOME/budget-backup.db"
docker start budget_app
```

Do not commit the backup file. If you changed the host data path in Compose, use that path instead.

For a readable copy of your transactions, use **Download transactions (CSV)** on the Settings page. It includes every transaction with its amount in the budget currency, plus the original amount, currency and exchange rate for converted ones. The app cannot import this file back, so keep the database copy above as your full backup.

## Tech stack

Python (version specified in `Dockerfile`) · Flask · SQLite · Gunicorn · Jinja templates · Docker
