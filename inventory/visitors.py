"""Devotee counts: how many people visited in each session, and the trends over time."""
from collections import defaultdict
from datetime import date, timedelta

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .models import VisitorCount, db, utcnow
from .views import Invalid, bp, log, needs, nice_top, number, past_date, text, today

SESSIONS = {"afternoon": "Afternoon", "evening": "Evening"}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
QUARTERS = ["Jan–Mar", "Apr–Jun", "Jul–Sep", "Oct–Dec"]
MOST_BARS = 62  # beyond this many dates, custom ranges are averaged by month


def find_count(day, session):
    return db.session.scalar(select(VisitorCount).where(VisitorCount.date == day, VisitorCount.session == session))


def describe(entry):
    return f"{entry.date:%A}, {entry.date:%b} {entry.date.day}, {entry.date.year}, {SESSIONS[entry.session]}"


@bp.route("/visitors", methods=["GET", "POST"])
@needs("receive")
def visitors():
    form = {"date": request.args.get("date", today().isoformat()), "session": request.args.get("session", "")}
    existing = None
    if request.method == "POST":
        form = request.form.to_dict()
        try:
            day, session = past_date(form.get("date", "")), form.get("session")
            if session not in SESSIONS:
                raise Invalid("Choose Afternoon or Evening.")
            count, note = int(number(form.get("count", ""), "Devotee count", 0, allow_zero=True)), text("note", "Note", 200)
            existing = find_count(day, session)
            if existing and not existing.can_change(g.user):
                raise Invalid(f"{describe(existing)} already has {existing.count:,}, entered by "
                              f"{existing.entered_by.name}. Only they or an admin can change it.")
            # Replace a saved number only if this person has been shown it.
            if existing and form.get("seen") != str(existing.count):
                form.update(seen=str(existing.count), note=note or existing.note)
                flash(f"{describe(existing)} already has {existing.count:,}. "
                      f"Press Save again to change it to {count:,}.", "error")
            else:
                if existing:
                    log(f"Changed devotee count for {describe(existing)}: {existing.count:,} → {count:,}")
                    existing.count, existing.note, existing.updated_at = count, note, utcnow()
                else:
                    entry = VisitorCount(date=day, session=session, count=count, note=note, entered_by=g.user)
                    db.session.add(entry)
                    log(f"Added devotee count for {describe(entry)}: {count:,}")
                try:
                    db.session.commit()
                except IntegrityError:  # someone else saved the same session a moment ago
                    db.session.rollback()
                    raise Invalid("Someone just saved a count for that session. Check it and save again.") from None
                flash(f"Saved: {count:,} devotees, {SESSIONS[session]} of {day:%A}, {day:%b} {day.day}.")
                return redirect(url_for("app.visitors"))
        except Invalid as e:
            flash(str(e), "error")
    recent = db.session.scalars(select(VisitorCount).order_by(VisitorCount.date.desc(), VisitorCount.session.desc())
                                .limit(14)).unique().all()
    return render_template("visitors.html", form=form, sessions=SESSIONS, latest=today(), recent=recent)


@bp.get("/visitors/saved")
@needs("receive")
def visitors_saved():
    """Lets the form show what is already saved for the chosen date and session."""
    try:
        entry = find_count(past_date(request.args.get("date", "")), request.args.get("session"))
    except Invalid:
        entry = None
    if not entry:
        return jsonify(None)
    return jsonify(count=entry.count, note=entry.note, by=entry.entered_by.name, locked=not entry.can_change(g.user))


@bp.post("/visitors/<int:entry_id>/remove")
@needs("receive")
def visitors_remove(entry_id):
    entry = db.session.get(VisitorCount, entry_id) or abort(404)
    if not entry.can_change(g.user):
        abort(403)
    log(f"Removed devotee count for {describe(entry)}: {entry.count:,}")
    db.session.delete(entry)
    db.session.commit()
    flash("Devotee count removed.")
    return redirect(url_for("app.visitors"))


# ---------- Admin: trends ----------

def summarise(label, entries):
    """One group on the graph. Sessions nobody entered are left out of averages, not treated as zero."""
    group = {"label": label, "total": sum(e.count for e in entries), "days": len({e.date for e in entries}),
             "notes": " · ".join(dict.fromkeys(e.note for e in entries if e.note))}
    for session in SESSIONS:
        counts = [e.count for e in entries if e.session == session]
        group[session] = sum(counts) / len(counts) if counts else None
    return group


def grouped_by(entries, key):
    groups = defaultdict(list)
    for entry in entries:
        groups[key(entry.date)].append(entry)
    return sorted(groups.items())


def date_range():
    end = today()
    start = end - timedelta(days=364)
    if "start" not in request.args and "end" not in request.args:
        return start, end
    try:
        chosen = date.fromisoformat(request.args.get("start", "")), date.fromisoformat(request.args.get("end", ""))
    except ValueError:
        flash("Enter both dates.", "error")
        return start, end
    if chosen[0] > chosen[1]:
        flash("The start date must be before the end date.", "error")
        return start, end
    return chosen


@bp.get("/visitors/trends")
@needs("admin")
def visitor_trends():
    view = request.args.get("view")
    view = view if view in ("quarter", "year") else "custom"
    weekday = request.args.get("weekday", type=int)
    weekday = weekday if weekday in range(7) else None
    start, end = date_range()
    entries = db.session.scalars(select(VisitorCount).order_by(VisitorCount.date)).unique().all()
    years = sorted({e.date.year for e in entries} | {today().year}, reverse=True)
    year = request.args.get("year", type=int)
    year = year if year in years else years[0]
    if weekday is not None:
        entries = [e for e in entries if e.date.weekday() == weekday]

    averaged = True
    if view == "year":
        groups = [summarise(str(y), found) for y, found in grouped_by(entries, lambda d: d.year)]
    elif view == "quarter":
        found = dict(grouped_by([e for e in entries if e.date.year == year], lambda d: (d.month - 1) // 3))
        groups = [summarise(name, found.get(n, [])) for n, name in enumerate(QUARTERS)] if found else []
    else:
        entries = [e for e in entries if start <= e.date <= end]
        averaged = len({e.date for e in entries}) > MOST_BARS
        if averaged:
            groups = [summarise(f"{first:%b %Y}", found)
                      for first, found in grouped_by(entries, lambda d: d.replace(day=1))]
        else:
            groups = [summarise(f"{day:%b} {day.day}" + (f", {day.year}" if start.year != end.year else ""), found)
                      for day, found in grouped_by(entries, lambda d: d)]
    top = nice_top(max((group[s] or 0 for group in groups for s in SESSIONS), default=0))
    return render_template("visitor_trends.html", view=view, weekday=weekday, weekdays=WEEKDAYS, start=start, end=end,
                           year=year, years=years, groups=groups, averaged=averaged, top=top, sessions=SESSIONS,
                           total=sum(group["total"] for group in groups), days=sum(group["days"] for group in groups))
