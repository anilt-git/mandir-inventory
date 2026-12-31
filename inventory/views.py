"""All pages. Each view checks a permission: "receive", "count" or "admin"."""
import csv
import io
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from flask import (Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, session,
                   url_for)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from . import calc
from .models import Activity, Category, CountLine, Item, Receipt, StockCount, User, VisitorCount, db, utcnow

bp = Blueprint("app", __name__)

MIN_PASSWORD = 8
MAX_FAILED_LOGINS = 8
LOCK_MINUTES = 10
PAGE_SIZE = 50
GRAPH_ITEMS = 10  # most items shown in one graph; the table always has them all
UNITS = ["LB", "KG", "OZ", "G", "Gallon", "Liter", "Piece", "Packet", "Box", "Can", "Bottle", "Dozen"]
DUMMY_HASH = generate_password_hash("not a real password")


class Invalid(Exception):
    """A mistake in a form, shown to the person who typed it."""


# ---------- Helpers ----------

def today():
    from . import today as app_today
    return app_today(current_app)


def text(field, label, limit, required=False):
    value = " ".join(request.form.get(field, "").split())
    if required and not value:
        raise Invalid(f"{label} is required.")
    if len(value) > limit:
        raise Invalid(f"{label} must be {limit} characters or fewer.")
    return value


def number(raw, label, places=3, allow_zero=False):
    try:
        value = Decimal(raw.replace(",", "").strip())
    except InvalidOperation:
        raise Invalid(f"{label} must be a number.") from None
    if not value.is_finite() or value < 0 or value > 1_000_000 or (value == 0 and not allow_zero):
        raise Invalid(f"{label} must be {'zero or more' if allow_zero else 'more than zero'}, up to 1,000,000.")
    if value != round(value, places):
        raise Invalid(f"{label} can have at most {places} decimal places.")
    return value


def past_date(raw):
    try:
        value = date.fromisoformat(raw)
    except ValueError:
        raise Invalid("Enter a valid date.") from None
    if value > today():
        raise Invalid("The date can't be in the future.")
    if value.year < 2000:
        raise Invalid("That date is too far in the past.")
    return value


def form_token():
    try:
        return str(uuid.UUID(request.form.get("token", "")))
    except ValueError:
        raise Invalid("Please reload the page and try again.") from None


def log(what):
    db.session.add(Activity(who=g.user.name, what=what[:400]))


def fmt(value):
    return f"{value:,.3f}".rstrip("0").rstrip(".")


def needs(permission):
    def wrap(view):
        @wraps(view)
        def inner(*args, **kwargs):
            if permission != "any" and not g.user.can(permission):
                abort(403)
            return view(*args, **kwargs)
        return inner
    return wrap


def active_items():
    return db.session.scalars(
        select(Item).join(Category).where(Item.active).order_by(func.lower(Category.name), func.lower(Item.name))
    ).unique().all()


def grouped(items):
    groups = defaultdict(list)
    for item in items:
        groups[item.category.name].append(item)
    return dict(groups)


def histories():
    """Stock history for every item, keyed by item id."""
    receipts, counts = defaultdict(list), defaultdict(list)
    for r in db.session.execute(select(Receipt.item_id, Receipt.date, Receipt.created_at, Receipt.quantity)
                                .where(~Receipt.removed)):
        receipts[r.item_id].append((r.date, r.created_at, r.quantity))
    for c in db.session.execute(
            select(CountLine.item_id, StockCount.date, StockCount.created_at, CountLine.quantity, StockCount.id)
            .join(StockCount).where(~StockCount.removed)):
        counts[c.item_id].append((c.date, c.created_at, c.quantity, c.id))
    return defaultdict(calc.History, {i: calc.build_history(receipts[i], counts[i])
                                      for i in set(receipts) | set(counts)})


# ---------- Sign-in ----------

PUBLIC = {"app.login", "app.setup", "app.health", "static"}


@bp.before_app_request
def load_user():
    g.user = None
    if request.endpoint in ("static", "app.health"):
        return None
    if "uid" in session:
        user = db.session.get(User, session["uid"])
        if user and user.active and user.session_version == session.get("version"):
            g.user = user
        else:
            session.clear()
    if request.endpoint in PUBLIC:
        return None
    if g.user is None:
        return redirect(url_for("app.login"))
    if g.user.must_change_password and request.endpoint not in ("app.password", "app.logout"):
        return redirect(url_for("app.password"))
    return None


def sign_in(user):
    session.clear()
    session.permanent = True
    session["uid"] = user.id
    session["version"] = user.session_version


def set_password(user, password, temporary):
    user.password_hash = generate_password_hash(password)
    user.must_change_password = temporary
    user.session_version = (user.session_version or 0) + 1
    user.failed_logins = 0
    user.locked_until = None


def new_password(field="password"):
    password = request.form.get(field, "")
    if not MIN_PASSWORD <= len(password) <= 200:
        raise Invalid(f"The password must have at least {MIN_PASSWORD} characters.")
    return password


def username_from_form():
    username = request.form.get("username", "").strip().lower()
    if not (3 <= len(username) <= 40) or not username.replace(".", "").replace("_", "").isalnum():
        raise Invalid("Usernames need 3 to 40 letters, numbers, dots or underscores.")
    return username


@bp.get("/healthz")
def health():
    return "ok"  # deliberately skips the database so checks don't keep Neon awake


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    """Create the first admin. Closed for good once any user exists."""
    if db.session.scalar(select(func.count(User.id))):
        return redirect(url_for("app.login"))
    if request.method == "POST":
        try:
            code = current_app.config["SETUP_CODE"]
            if len(code) < 8:
                raise Invalid("Set a SETUP_CODE of 8 or more characters in the hosting settings first.")
            if request.form.get("code", "").strip() != code:
                raise Invalid("That setup code is not right.")
            user = User(username=username_from_form(), name=text("name", "Name", 80, True), is_admin=True)
            set_password(user, new_password(), temporary=False)
            g.user = user
            db.session.add(user)
            log("Set up the app")
            db.session.commit()
            sign_in(user)
            flash("Welcome! Start by adding the items you stock.")
            return redirect(url_for("app.items"))
        except Invalid as e:
            g.user = None
            flash(str(e), "error")
    return render_template("setup.html")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("app.home"))
    if not db.session.scalar(select(func.count(User.id))):
        return redirect(url_for("app.setup"))
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        user = db.session.scalar(select(User).where(User.username == username))
        if user and user.locked_until and user.locked_until > utcnow():
            flash(f"Too many tries. Wait {LOCK_MINUTES} minutes, or ask an admin to reset the password.", "error")
            return render_template("login.html"), 429
        correct = check_password_hash(user.password_hash if user else DUMMY_HASH, request.form.get("password", ""))
        if user and correct and user.active:
            user.failed_logins, user.locked_until = 0, None
            db.session.commit()
            sign_in(user)
            return redirect(url_for("app.home"))
        if user and not correct:
            user.failed_logins += 1
            if user.failed_logins >= MAX_FAILED_LOGINS:
                user.failed_logins = 0
                user.locked_until = utcnow() + timedelta(minutes=LOCK_MINUTES)
            db.session.commit()
        flash("Wrong username or password.", "error")
    return render_template("login.html")


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("app.login"))


@bp.route("/password", methods=["GET", "POST"])
def password():
    if request.method == "POST":
        try:
            if not check_password_hash(g.user.password_hash, request.form.get("current", "")):
                raise Invalid("Your current password is not right.")
            chosen = new_password()
            if chosen != request.form.get("again"):
                raise Invalid("The two new passwords don't match.")
            if chosen == request.form.get("current"):
                raise Invalid("Choose a password different from the current one.")
            set_password(g.user, chosen, temporary=False)
            db.session.commit()
            sign_in(g.user)
            flash("Password changed.")
            return redirect(url_for("app.home"))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("password.html")


@bp.get("/")
def home():
    if g.user.is_admin:
        return redirect(url_for("app.stock"))
    if g.user.can_receive:
        return redirect(url_for("app.receive"))
    return redirect(url_for("app.count_new"))


@bp.get("/more")
@needs("any")
def more():
    return render_template("more.html")


# ---------- Donations and purchases ----------

@bp.route("/receive", methods=["GET", "POST"])
@needs("receive")
def receive():
    items = active_items()
    form = {"kind": session.get("last_kind", "donation"), "date": today().isoformat(), "packs": "1",
            "token": str(uuid.uuid4())}
    if request.method == "POST":
        form = request.form
        try:
            token = form_token()
            if db.session.scalar(select(Receipt.id).where(Receipt.token == token)):
                flash("Already saved.")
                return redirect(url_for("app.receive"))
            kind = form.get("kind")
            if kind not in ("donation", "purchase"):
                raise Invalid("Choose donation or purchase.")
            item = next((i for i in items if str(i.id) == form.get("item")), None)
            if not item:
                raise Invalid("Choose an item.")
            packs = number(form.get("packs") or "1", "Number of packs", 0)
            each = number(form.get("quantity", ""), "Quantity")
            quantity = number(str(packs * each), "Total quantity")
            cost = None
            if kind == "purchase":
                if not form.get("cost", "").strip():
                    raise Invalid("Enter the total cost of the purchase.")
                cost = number(form["cost"], "Total cost", 2, allow_zero=True)
            entry = Receipt(token=token, kind=kind, item=item, quantity=quantity, cost=cost,
                            party=text("party", "Donor or store", 80), note=text("note", "Note", 200),
                            date=past_date(form.get("date", "")), created_by=g.user)
            db.session.add(entry)
            log(f"Added {kind}: {fmt(quantity)} {item.unit} {item.label}")
            try:
                db.session.commit()
            except IntegrityError:  # the same form arrived twice at once
                db.session.rollback()
            session["last_kind"] = kind
            flash(f"Saved {kind}: {fmt(quantity)} {item.unit} of {item.label}.")
            return redirect(url_for("app.receive"))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("receive.html", groups=grouped(items), form=form, today=today())


@bp.get("/entries")
@needs("receive")
def entries():
    page = max(request.args.get("page", 1, type=int), 1)
    kind = request.args.get("kind", "")
    query = select(Receipt).where(~Receipt.removed)
    if not g.user.is_admin:
        query = query.where(Receipt.created_by_id == g.user.id)
    if kind in ("donation", "purchase"):
        query = query.where(Receipt.kind == kind)
    rows = db.session.scalars(query.order_by(Receipt.date.desc(), Receipt.id.desc())
                              .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)).unique().all()
    return render_template("entries.html", rows=rows[:PAGE_SIZE], more=len(rows) > PAGE_SIZE, page=page, kind=kind)


@bp.post("/entries/<int:entry_id>/remove")
@needs("receive")
def entry_remove(entry_id):
    entry = db.session.get(Receipt, entry_id) or abort(404)
    if not g.user.is_admin and entry.created_by_id != g.user.id:
        abort(403)
    if not entry.removed:
        entry.removed = True
        log(f"Removed {entry.kind}: {fmt(entry.quantity)} {entry.item.unit} {entry.item.label}, dated {entry.date}")
        db.session.commit()
    flash("Entry removed.")
    return redirect(url_for("app.entries"))


# ---------- Stock counts ----------

def read_count_lines(items):
    """Item -> quantity for every box filled in. A blank box means "not counted", not zero."""
    lines = {}
    for item in items:
        raw = request.form.get(f"item-{item.id}", "").strip()
        if raw:
            lines[item] = number(raw, item.label, allow_zero=True)
    if not lines:
        raise Invalid("Enter a count for at least one item.")
    return lines


@bp.route("/counts/new", methods=["GET", "POST"])
@needs("count")
def count_new():
    items = active_items()
    form = {"date": today().isoformat(), "token": str(uuid.uuid4())}
    if request.method == "POST":
        form = request.form
        try:
            token = form_token()
            existing = db.session.scalar(select(StockCount).where(StockCount.token == token))
            if existing:
                return redirect(url_for("app.count_view", count_id=existing.id, saved=1))
            lines = read_count_lines(items)
            count = StockCount(token=token, date=past_date(form.get("date", "")), note=text("note", "Note", 200),
                               created_by=g.user)
            count.lines = [CountLine(item=item, quantity=qty) for item, qty in lines.items()]
            db.session.add(count)
            log(f"Audited {len(lines)} items, dated {count.date}")
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                count = db.session.scalar(select(StockCount).where(StockCount.token == token))
            flash(f"Audit saved for {len(lines)} of {len(items)} items.")
            return redirect(url_for("app.count_view", count_id=count.id, saved=1))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("count_form.html", groups=grouped(items), form=form, today=today(), count=None)


def get_count(count_id):
    count = db.session.get(StockCount, count_id)
    if not count or count.removed:
        abort(404)
    if not g.user.is_admin and count.created_by_id != g.user.id:
        abort(403)
    return count


@bp.get("/counts")
@needs("count")
def counts():
    page = max(request.args.get("page", 1, type=int), 1)
    query = select(StockCount).where(~StockCount.removed)
    if not g.user.is_admin:
        query = query.where(StockCount.created_by_id == g.user.id)
    rows = db.session.scalars(query.order_by(StockCount.date.desc(), StockCount.id.desc())
                              .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)).unique().all()
    return render_template("counts.html", rows=rows[:PAGE_SIZE], more=len(rows) > PAGE_SIZE, page=page)


@bp.get("/counts/<int:count_id>")
@needs("count")
def count_view(count_id):
    count = get_count(count_id)
    lines = sorted(count.lines, key=lambda line: line.item.label.lower())
    # Only admins see expected stock, so auditors count what is there, not what they are told.
    history = histories() if g.user.is_admin else None
    return render_template("count_view.html", count=count, lines=lines, history=history)


@bp.route("/counts/<int:count_id>/edit", methods=["GET", "POST"])
@needs("count")
def count_edit(count_id):
    count = get_count(count_id)
    old = {line.item: line.quantity for line in count.lines}
    # Keep archived items that are part of this count, so saving doesn't drop them.
    items = sorted(set(active_items()) | set(old), key=lambda i: (i.category.name.lower(), i.name.lower()))
    form = {f"item-{item.id}": fmt(qty) for item, qty in old.items()}
    form.update(date=count.date.isoformat(), note=count.note)
    if request.method == "POST":
        form = request.form
        try:
            new = read_count_lines(items)
            day, note = past_date(form.get("date", "")), text("note", "Note", 200)
            changes = [f"{i.label} {fmt(old[i]) if i in old else 'blank'} → {fmt(new[i]) if i in new else 'blank'}"
                       for i in items if old.get(i) != new.get(i)]
            if day != count.date:
                changes.insert(0, f"date → {day}")
            current = {line.item_id: line for line in count.lines}
            for item in items:
                line = current.get(item.id)
                if item in new and line:
                    line.quantity = new[item]
                elif item in new:
                    count.lines.append(CountLine(item=item, quantity=new[item]))
                elif line:
                    count.lines.remove(line)
            if changes:
                log(f"Changed audit dated {count.date}: " + "; ".join(changes))
            count.date, count.note = day, note
            db.session.commit()
            flash("Audit updated.")
            return redirect(url_for("app.count_view", count_id=count.id))
        except Invalid as e:
            db.session.rollback()
            flash(str(e), "error")
    return render_template("count_form.html", groups=grouped(items), form=form, today=today(), count=count)


@bp.post("/counts/<int:count_id>/remove")
@needs("count")
def count_remove(count_id):
    count = get_count(count_id)
    count.removed = True
    log(f"Removed audit dated {count.date} ({len(count.lines)} items)")
    db.session.commit()
    flash("Audit removed.")
    return redirect(url_for("app.counts"))


# ---------- Admin: stock and reports ----------

@bp.get("/stock")
@needs("admin")
def stock():
    items, history = active_items(), histories()
    low = [i for i in items if i.low_level is not None and history[i.id].stock <= i.low_level]
    month_start = today().replace(day=1)
    spent = db.session.scalar(select(func.sum(Receipt.cost)).where(~Receipt.removed, Receipt.date >= month_start))
    donations = db.session.scalar(select(func.count(Receipt.id)).where(
        ~Receipt.removed, Receipt.kind == "donation", Receipt.date >= month_start))
    last_count = db.session.scalar(select(func.max(StockCount.date)).where(~StockCount.removed))
    return render_template("stock.html", groups=grouped(items), history=history, low=low, spent=spent,
                           donations=donations, last_count=last_count,
                           days_since=(today() - last_count).days if last_count else None)


def report_range():
    """Read the date range and grouping from the address bar, falling back to sensible values."""
    end, preset = today(), request.args.get("range", "3months")
    starts = {"week": end - timedelta(days=6), "month": end - timedelta(days=29),
              "3months": end - timedelta(days=90), "year": end - timedelta(days=364)}
    start = starts.get(preset, starts["3months"])
    if preset == "custom":
        try:
            start = date.fromisoformat(request.args.get("start", ""))
            end = date.fromisoformat(request.args.get("end", ""))
            if start > end:
                raise Invalid("The start date must be before the end date.")
            if (end - start).days > 3660 or start.year < 2000 or end.year > 2100:
                raise Invalid("Choose a range of ten years or less.")
        except ValueError:
            preset, start, end = "3months", starts["3months"], today()
            flash("Enter both dates for a custom range.", "error")
        except Invalid as e:
            preset, start, end = "3months", starts["3months"], today()
            flash(str(e), "error")
    elif preset not in starts:
        preset = "3months"
    by = "month" if request.args.get("by") == "month" else "week"
    return preset, start, end, by


def report_rows(start, end):
    """What happened to each item in the range. Archived items show if they were in stock or moved."""
    history = histories()
    spent = dict(db.session.execute(select(Receipt.item_id, func.sum(Receipt.cost)).where(
        ~Receipt.removed, Receipt.date.between(start, end)).group_by(Receipt.item_id)).all())
    received = defaultdict(dict)
    for item_id, kind, quantity in db.session.execute(
            select(Receipt.item_id, Receipt.kind, func.sum(Receipt.quantity))
            .where(~Receipt.removed, Receipt.date.between(start, end)).group_by(Receipt.item_id, Receipt.kind)):
        received[item_id][kind] = quantity
    rows = []
    for item in db.session.scalars(select(Item)).unique():
        h = history[item.id]
        row = {"item": item, "history": h,
               "opening": h.stock_on(start - timedelta(days=1)), "closing": h.stock_on(end),
               "donated": received[item.id].get("donation", calc.ZERO),
               "purchased": received[item.id].get("purchase", calc.ZERO),
               "found": calc.total_between(h.found, start, end),
               "used": calc.consumed_between(h.periods, start, end) if h.last_count else None,
               "weekly": h.weekly_use(start, end), "spent": spent.get(item.id) or calc.ZERO}
        if item.active or any(row[key] for key in ("opening", "closing", "donated", "purchased", "used")):
            rows.append(row)
    return sorted(rows, key=lambda r: r["item"].label.lower())


def set_percents(bars):
    """Size bars against the longest one in the same graph."""
    top = max((bar["value"] or 0 for bar in bars), default=0)
    for bar in bars:
        bar["percent"] = round(float(bar["value"] / top * 100), 2) if top and bar["value"] else 0


def item_graphs(rows, *keys):
    """One bar graph per unit, because pounds and liters can't share a scale. Biggest items first."""
    units = defaultdict(list)
    for row in rows:
        if any(row[key] for key in keys):
            units[row["item"].unit].append(
                {"label": row["item"].label, "bars": [{"key": key, "value": row[key] or calc.ZERO} for key in keys]})
    graphs = []
    for unit, items in sorted(units.items()):
        items.sort(key=lambda i: -sum(bar["value"] for bar in i["bars"]))
        shown = items[:GRAPH_ITEMS]
        set_percents([bar for i in shown for bar in i["bars"]])
        graphs.append({"unit": unit, "rows": shown, "hidden": len(items) - len(shown)})
    return graphs


def bucket_label(start, by):
    return f"{start:%b %Y}" if by == "month" else f"{start:%b} {start.day}"


def item_story(row, start, end, by):
    """Week by week or month by month movements for one item, and its stock level over time."""
    h, item = row["history"], row["item"]
    entries = db.session.execute(select(Receipt.date, Receipt.kind, Receipt.quantity).where(
        ~Receipt.removed, Receipt.item_id == item.id, Receipt.date.between(start, end))).all()
    steps = []
    for a, b in calc.buckets(start, end, by):
        audited = h.last_count and a <= h.last_count and b >= h.periods[0].first_day
        steps.append({"label": bucket_label(a, by), "start": a, "end": b, "closing": h.stock_on(b),
                      "found": calc.total_between(h.found, a, b),
                      "bars": [{"key": "donated", "value": sum((q for d, k, q in entries if k == "donation" and a <= d <= b), calc.ZERO)},
                               {"key": "purchased", "value": sum((q for d, k, q in entries if k == "purchase" and a <= d <= b), calc.ZERO)},
                               {"key": "used", "value": calc.consumed_between(h.periods, a, b) if audited else None}]})
    set_percents([bar for step in steps for bar in step["bars"]])

    last = min(end, today())
    total_days = (last - start).days
    gap = max(total_days // 180, 1)  # enough points for a smooth line without a huge page
    days = [start + timedelta(days=n) for n in range(0, total_days, gap)] + [last] if total_days > 0 else []
    levels = [(day, h.stock_on(day)) for day in days]
    top = nice_top(max((level for _, level in levels if level is not None), default=0))
    points = [{"x": round((day - start).days / total_days * 100, 2), "y": round(100 - float(level) / top * 100, 2),
               "text": f"{day:%b} {day.day}, {day.year}: {fmt(round(level, 1))} {item.unit}"}
              for day, level in levels if level is not None]
    return {"steps": steps, "points": points, "top": top, "from": start, "to": last}


def nice_top(value):
    """Round a graph's highest value up to a clean number."""
    value, size = float(value), 1
    while size * 10 < value:
        size *= 10
    return next(size * step for step in (1, 2, 4, 6, 8, 10) if size * step >= value)


@bp.get("/reports")
@needs("admin")
def reports():
    view = request.args.get("view", "item" if request.args.get("item") else "stock")
    if view not in ("stock", "usage", "received", "item"):
        view = "stock"
    if view == "stock":
        try:
            day = past_date(request.args.get("date") or today().isoformat())
        except Invalid as e:
            flash(str(e), "error")
            day = today()
        rows = [r for r in report_rows(day, day) if r["item"].active or r["closing"]]
        for row in rows:
            row["audited"] = max((p.last_day for p in row["history"].periods if p.last_day <= day), default=None)
        return render_template("report_stock.html", view=view, day=day, latest=today(), rows=rows, keep={},
                               graphs=item_graphs(rows, "closing"))

    preset, start, end, by = report_range()
    rows = report_rows(start, end)
    page = {"view": view, "preset": preset, "start": start, "end": end, "by": by, "rows": rows,
            "keep": {"range": preset, "start": start, "end": end, "by": by}}
    if view == "usage":
        return render_template("report_usage.html", graphs=item_graphs(rows, "used"), **page)
    if view == "received":
        entries = db.session.execute(select(Receipt.date, Receipt.kind, Receipt.cost).where(
            ~Receipt.removed, Receipt.date.between(start, end))).all()
        spending = [{"label": bucket_label(a, by), "bars": [{
            "key": "purchased", "value": sum((e.cost for e in entries if e.cost and a <= e.date <= b), calc.ZERO)}]}
            for a, b in calc.buckets(start, end, by)]
        set_percents([row["bars"][0] for row in spending])
        return render_template("report_received.html", graphs=item_graphs(rows, "donated", "purchased"),
                               spending=spending, spent=sum((r["spent"] for r in rows), calc.ZERO),
                               donations=sum(e.kind == "donation" for e in entries),
                               purchases=sum(e.kind == "purchase" for e in entries), **page)
    selected = next((r for r in rows if r["item"].id == request.args.get("item", type=int)), None)
    return render_template("report_item.html", selected=selected,
                           story=item_story(selected, start, end, by) if selected else None, **page)


# ---------- Admin: downloads ----------

def csv_response(name, header, rows):
    def safe(value):
        # Stops spreadsheets running a donor name such as "=cmd()" as a formula.
        value = "" if value is None else value
        return "'" + value if isinstance(value, str) and value[:1] in "=+-@\t\r" and value else value
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows([safe(v) for v in row] for row in rows)
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}-{today()}.csv"'})


@bp.get("/export/<name>.csv")
@needs("admin")
def export(name):
    if name == "stock" and request.args.get("date"):
        try:
            day = past_date(request.args["date"])
        except Invalid:
            abort(404)
        return csv_response(f"stock-on-{day}", ["Date", "Category", "Type", "Stock", "Unit"],
                            [(day, r["item"].category.name, r["item"].name,
                              None if r["closing"] is None else round(r["closing"], 3), r["item"].unit)
                             for r in report_rows(day, day)])
    if name == "stock":
        history = histories()
        return csv_response(name, ["Category", "Type", "Stock now", "Unit", "Low level", "Last counted"],
                            [(i.category.name, i.name, history[i.id].stock, i.unit, i.low_level,
                              history[i.id].last_count) for i in active_items()])
    if name == "entries":
        rows = db.session.scalars(select(Receipt).where(~Receipt.removed).order_by(Receipt.date, Receipt.id)).unique()
        return csv_response(name, ["Date", "Kind", "Category", "Type", "Quantity", "Unit", "Cost", "Donor or store",
                                   "Note", "Entered by"],
                            [(r.date, r.kind, r.item.category.name, r.item.name, r.quantity, r.item.unit, r.cost,
                              r.party, r.note, r.created_by.name) for r in rows])
    if name == "counts":
        rows = db.session.scalars(select(CountLine).join(StockCount).where(~StockCount.removed)
                                  .order_by(StockCount.date, StockCount.id, CountLine.id)).unique()
        return csv_response(name, ["Date", "Category", "Type", "Counted", "Unit", "Note", "Counted by"],
                            [(r.count.date, r.item.category.name, r.item.name, r.quantity, r.item.unit, r.count.note,
                              r.count.created_by.name) for r in rows])
    if name == "visitors":
        rows = db.session.scalars(select(VisitorCount).order_by(VisitorCount.date, VisitorCount.session)).unique()
        return csv_response("devotee-counts", ["Date", "Day", "Session", "Devotees", "Note", "Entered by"],
                            [(r.date, f"{r.date:%A}", r.session.capitalize(), r.count, r.note, r.updated_by.name)
                             for r in rows])
    if name == "report":
        _, start, end, _ = report_range()
        return csv_response(name, ["From", "To", "Category", "Type", "Unit", "Stock at start", "Donated", "Purchased",
                                   "Found in audit", "Used", "Stock at end", "Spent"],
                            [(start, end, r["item"].category.name, r["item"].name, r["item"].unit,
                              *(None if r[key] is None else round(r[key], 3) for key in
                                ("opening", "donated", "purchased", "found", "used", "closing")), r["spent"])
                             for r in report_rows(start, end)])
    abort(404)


# ---------- Admin: items ----------

def find_category(name):
    """Match ignoring capitals, so "rice" and "Rice" stay one category."""
    category = db.session.scalar(select(Category).where(func.lower(Category.name) == name.lower()))
    if not category:
        category = Category(name=name)
        db.session.add(category)
        db.session.flush()
    return category


def same_item(category, name):
    return db.session.scalar(select(Item).where(Item.category_id == category.id, func.lower(Item.name) == name.lower()))


def drop_empty_categories():
    db.session.flush()
    for category in db.session.scalars(select(Category).where(~Category.items.any())):
        db.session.delete(category)


def unit_from_form():
    unit = request.form.get("unit")
    if unit not in UNITS:
        raise Invalid("Choose a unit.")
    return unit


def low_level_from_form():
    raw = request.form.get("low_level", "").strip()
    return number(raw, "Low stock level", allow_zero=True) if raw else None


@bp.route("/items", methods=["GET", "POST"])
@needs("admin")
def items():
    form = {"category": request.args.get("category", ""), "unit": request.args.get("unit", "LB")}
    if request.method == "POST":
        form = request.form
        try:
            unit, low = unit_from_form(), low_level_from_form()
            names = [" ".join(n.split()) for n in form.get("names", "").splitlines() if n.strip()]
            if not names:
                raise Invalid("Enter at least one type.")
            if any(len(n) > 60 for n in names):
                raise Invalid("Each type must be 60 characters or fewer.")
            category = find_category(text("category", "Category", 60, True))
            added, skipped = [], []
            for name in names:
                if same_item(category, name):
                    skipped.append(name)
                    continue
                db.session.add(Item(category=category, name=name, unit=unit, low_level=low))
                db.session.flush()
                added.append(name)
            if added:
                log(f"Added items to {category.name}: {', '.join(added)}")
                flash(f"Added to {category.name}: {', '.join(added)}.")
            if skipped:
                flash(f"Already in {category.name}, maybe archived: {', '.join(skipped)}.", "error")
            db.session.commit()
            return redirect(url_for("app.items", category=category.name, unit=unit))
        except Invalid as e:
            db.session.rollback()
            flash(str(e), "error")
    everything = db.session.scalars(
        select(Item).join(Category).order_by(func.lower(Category.name), func.lower(Item.name))).unique().all()
    return render_template("items.html", groups=grouped(i for i in everything if i.active),
                           archived=[i for i in everything if not i.active], units=UNITS, form=form,
                           categories=sorted({i.category.name for i in everything}, key=str.lower))


def item_in_use(item):
    return any(db.session.scalar(select(table.id).where(table.item_id == item.id).limit(1))
               for table in (Receipt, CountLine))


@bp.route("/items/<int:item_id>", methods=["GET", "POST"])
@needs("admin")
def item_edit(item_id):
    item = db.session.get(Item, item_id) or abort(404)
    in_use = item_in_use(item)
    if request.method == "POST":
        try:
            before = f"{item.label} ({item.unit})"
            action = request.form.get("action")
            if action == "delete":
                if in_use:
                    raise Invalid("This item has entries, so archive it instead.")
                db.session.delete(item)
                log(f"Deleted item {before}")
            elif action in ("archive", "restore"):
                item.active = action == "restore"
                log(f"{'Restored' if item.active else 'Archived'} item {before}")
            else:
                name, low = text("name", "Type", 60, True), low_level_from_form()
                unit = item.unit if in_use else unit_from_form()
                category = find_category(text("category", "Category", 60, True))
                match = same_item(category, name)
                if match and match.id != item.id:
                    raise Invalid(f"{match.label} already exists.")
                item.category, item.name, item.unit, item.low_level = category, name, unit, low
                log(f"Changed item {before} to {item.label} ({item.unit})")
            drop_empty_categories()
            db.session.commit()
            flash("Saved.")
            return redirect(url_for("app.items"))
        except Invalid as e:
            db.session.rollback()
            flash(str(e), "error")
    names = db.session.scalars(select(Category.name).order_by(func.lower(Category.name))).all()
    return render_template("item_edit.html", item=item, units=UNITS, in_use=in_use, categories=names)


# ---------- Admin: people and activity ----------

def roles_from_form():
    roles = {key: key in request.form for key in ("is_admin", "can_receive", "can_count")}
    if not any(roles.values()):
        raise Invalid("Choose at least one role.")
    return roles


@bp.route("/people", methods=["GET", "POST"])
@needs("admin")
def people():
    if request.method == "POST":
        try:
            user = User(username=username_from_form(), name=text("name", "Name", 80, True), **roles_from_form())
            if db.session.scalar(select(User.id).where(User.username == user.username)):
                raise Invalid("That username is taken.")
            set_password(user, new_password(), temporary=True)
            db.session.add(user)
            log(f"Added login {user.username} ({user.role_names})")
            db.session.commit()
            flash(f"Login created for {user.name}. They'll choose their own password when they first sign in.")
            return redirect(url_for("app.people"))
        except Invalid as e:
            db.session.rollback()
            flash(str(e), "error")
    users = db.session.scalars(select(User).order_by(User.active.desc(), func.lower(User.name))).all()
    return render_template("people.html", users=users, form=request.form)


@bp.route("/people/<int:user_id>", methods=["GET", "POST"])
@needs("admin")
def person(user_id):
    user = db.session.get(User, user_id) or abort(404)
    if request.method == "POST":
        try:
            if request.form.get("action") == "reset":
                set_password(user, new_password(), temporary=True)
                log(f"Reset password for {user.username}")
                if user.id == g.user.id:
                    sign_in(user)
            else:
                name, roles, active = text("name", "Name", 80, True), roles_from_form(), "active" in request.form
                other_admins = db.session.scalar(select(func.count(User.id)).where(
                    User.is_admin, User.active, User.id != user.id))
                if not other_admins and not (roles["is_admin"] and active):
                    raise Invalid("This is the only admin. Make someone else an admin first.")
                if user.active and not active:
                    user.session_version += 1
                user.name, user.active = name, active
                for key, value in roles.items():
                    setattr(user, key, value)
                log(f"Changed login {user.username}: {user.role_names}, {'active' if active else 'turned off'}")
            db.session.commit()
            flash("Saved.")
            return redirect(url_for("app.people"))
        except Invalid as e:
            db.session.rollback()
            flash(str(e), "error")
    return render_template("person.html", user=user)


@bp.get("/activity")
@needs("admin")
def activity():
    page = max(request.args.get("page", 1, type=int), 1)
    rows = db.session.scalars(select(Activity).order_by(Activity.id.desc())
                              .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)).all()
    return render_template("activity.html", rows=rows[:PAGE_SIZE], more=len(rows) > PAGE_SIZE, page=page)
