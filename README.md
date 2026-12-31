# Mandir Inventory

A small web app for tracking a mandir's stock: donations, purchases, stock counts and consumption. It also records how many devotees visit. It runs in any phone or computer browser, with nothing to install.

| Role | What they do |
|---|---|
| **Volunteer** | Adds donations, purchases and devotee counts. Can change only the devotee counts they entered |
| **Stock auditor** | Enters what is on the shelf, weekly or every two weeks |
| **Admin** | Sees stock, consumption and devotee trends, and manages items and logins. Can also do everything above |

One person can hold more than one role.

## How consumption is worked out

`previous count + donations and purchases since − new count = used`

- Usage is spread evenly over the days between two counts, but stock is never used before the day it arrived. That is how usage is split into weeks, months or custom dates, and how stock on a past date is estimated.
- Usage since the last count isn't known until the next one.
- A blank box in a count means "not counted". Enter 0 when an item has run out.
- Enter the day's deliveries **before** saving that day's count. Entries on the same date are taken in the order they were typed in.

## Put it online (free)

You need free accounts at [GitHub](https://github.com), [Neon](https://neon.com) (keeps the data) and [Render](https://render.com) (runs the app). Use an email address the mandir owns, so access doesn't depend on one volunteer.

1. **Neon:** create a project, press **Connect**, and copy the connection string. It starts with `postgresql://`. Treat it like a password.
2. **Render:** choose **New > Blueprint** and connect this repository.
3. Fill in the values Render asks for:
   - `DATABASE_URL`: the Neon connection string
   - `SETUP_CODE`: any 8 or more characters
   - `MANDIR_NAME`: the name to show in the app
4. When the deploy finishes, open the `onrender.com` address and create the first admin with your setup code.
5. Under **More > Manage Items and Categories**, add your items. Under **More > Manage Users and Logins**, add your volunteers. Make at least two admins.

To keep the app on a phone, open the address and choose **Add to Home Screen** from the browser menu.

Change `APP_TIMEZONE` and `CURRENCY` in Render if you aren't in US Central time or don't use dollars.

**Good to know about the free plans** (checked December 2026)

- The app sleeps after 15 quiet minutes. The next visit takes about a minute to load.
- Neon's free plan holds 1 GB, which is far more than this app is likely to need, but it only keeps a few hours of recovery history. Download the spreadsheets under **More** once a month as a backup.

## Run it on your own computer

Needs Python 3.12 or newer.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/flask --app inventory run --port 8000
```

Open http://localhost:8000. The setup code is `local-setup`, and data goes in a local file under `instance/`.

Run the tests with `.venv/bin/pytest`.

## If every admin is locked out

On a computer with the app installed as above:

```bash
DATABASE_URL='<Neon connection string>' .venv/bin/flask --app inventory reset-password <username>
```

## Finding your way around the code

| File | Purpose |
|---|---|
| `inventory/calc.py` | Stock and consumption maths |
| `inventory/models.py` | Database tables |
| `inventory/views.py` | Every page and its permission checks |
| `inventory/visitors.py` | Devotee counts and their trends |
| `inventory/templates/`, `inventory/static/` | Page layouts, styling and a little JavaScript |
| `tests/` | Automated tests, also run by GitHub on every change |
| `render.yaml` | Hosting settings |

Missing tables are created when the app starts. Adding a column to an **existing** table also needs an `ALTER TABLE`, run in Neon's SQL editor before you deploy.

Built with Flask, SQLAlchemy and PostgreSQL. Released under the [MIT License](LICENSE).
The logo (`inventory/static/logo.png`) belongs to the Mandir and is not covered by that license; replace it if you reuse this app elsewhere.
