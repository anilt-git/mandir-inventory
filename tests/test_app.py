"""End-to-end checks through the real pages. Set TEST_DATABASE_URL to run them on PostgreSQL."""
import os
import re
import uuid
from datetime import date, timedelta

import pytest

from werkzeug.security import generate_password_hash

from inventory import create_app, database_url
from inventory.models import Activity, Category, CountLine, Item, Receipt, StockCount, User, VisitorCount, db

PASSWORD = "test-password"
QUICK_HASH = generate_password_hash(PASSWORD, "pbkdf2:sha256:1")  # weak on purpose, to keep tests fast


@pytest.fixture
def app(tmp_path):
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False, "SETUP_CODE": "setup-code-1",
                      "SQLALCHEMY_DATABASE_URI": os.environ.get("TEST_DATABASE_URL", f"sqlite:///{tmp_path}/t.db")})
    with app.app_context():
        db.drop_all()
        db.create_all()
        for username, roles in [("admin", {"is_admin": True}), ("vol", {"can_receive": True}),
                                ("vol2", {"can_receive": True}), ("aud", {"can_count": True}),
                                ("aud2", {"can_count": True}), ("both", {"can_receive": True, "can_count": True})]:
            db.session.add(User(username=username, name=username.title(), password_hash=QUICK_HASH,
                                must_change_password=False, **roles))
        rice = Category(name="Rice")
        db.session.add_all([Item(category=rice, name="Basmati", unit="LB", low_level=20),
                            Item(category=rice, name="Sona Masoori", unit="LB")])
        db.session.commit()
        yield app
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


@pytest.fixture
def login(app):
    def sign_in(username, password=PASSWORD):
        client = app.test_client()
        response = client.post("/login", data={"username": username, "password": password})
        client.status = response.status_code
        return client
    return sign_in


def today():
    from inventory import today as app_today
    from flask import current_app
    return app_today(current_app)


def ago(days):
    return (today() - timedelta(days=days)).isoformat()


def item_id(name="Basmati"):
    return db.session.query(Item.id).filter_by(name=name).scalar()


def receive(client, **changes):
    data = {"token": str(uuid.uuid4()), "kind": "donation", "item": item_id(), "packs": "1", "quantity": "100",
            "date": ago(0), "party": "", "note": ""} | changes
    return client.post("/receive", data=data, follow_redirects=True).get_data(as_text=True)


def count(client, basmati="", sona="", **changes):
    data = {"token": str(uuid.uuid4()), "date": ago(0), "note": "", f"item-{item_id()}": basmati,
            f"item-{item_id('Sona Masoori')}": sona} | changes
    return client.post("/counts/new", data=data, follow_redirects=True).get_data(as_text=True)


def words(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


# ---------- Permissions ----------

ADMIN_PAGES = ["/stock", "/reports", "/items", "/people", "/activity", "/export/stock.csv", "/export/entries.csv",
               "/export/counts.csv", "/export/report.csv", "/export/visitors.csv", "/visitors/trends"]


@pytest.mark.parametrize("path", ADMIN_PAGES + ["/receive", "/entries", "/counts/new", "/counts", "/more", "/password"])
def test_every_page_needs_a_login(app, path):
    response = app.test_client().get(path)
    assert response.status_code == 302 and response.location == "/login"


@pytest.mark.parametrize("path", ADMIN_PAGES)
def test_admin_pages(login, path):
    assert login("admin").get(path).status_code == 200
    for other in ("vol", "aud", "both"):
        assert login(other).get(path).status_code == 403


def test_volunteer_and_auditor_pages(login):
    vol, aud, both = login("vol"), login("aud"), login("both")
    assert [vol.get(p).status_code for p in ("/receive", "/entries", "/counts/new", "/counts")] == [200, 200, 403, 403]
    assert [aud.get(p).status_code for p in ("/receive", "/entries", "/counts/new", "/counts")] == [403, 403, 200, 200]
    assert [both.get(p).status_code for p in ("/receive", "/counts/new")] == [200, 200]


def test_volunteer_has_no_more_menu_but_keeps_its_links(login):
    page = login("vol").get("/receive").get_data(as_text=True)
    assert 'href="/more"' not in page
    assert "<h1>Add Stock</h1>" in page and "Add New Stock" not in page
    assert "<h1>Add New Stock</h1>" in login("admin").get("/receive").get_data(as_text=True)
    assert 'href="/entries"' in page and 'href="/password"' in page
    for username in ("admin", "aud", "both"):
        assert 'href="/more"' in login(username).get("/password").get_data(as_text=True)


def test_admin_menu_names_and_accordion(login):
    more = login("admin").get("/more").get_data(as_text=True)
    assert "Manage Items and Categories" in more and "Manage Users and Logins" in more
    receive(login("vol"), quantity="5")
    page = login("admin").get("/stock").get_data(as_text=True)
    assert page.count("<details") == 1 and "2 items · ⚠ 1 low" in words(page)


def test_admin_actions_are_blocked_for_others(login):
    vol = login("both")
    assert vol.post("/items", data={"category": "X", "names": "Y", "unit": "LB"}).status_code == 403
    assert vol.post(f"/items/{item_id()}", data={"action": "archive"}).status_code == 403
    assert vol.post("/people", data={}).status_code == 403
    assert vol.post("/people/1", data={"action": "reset", "password": "hacked-it"}).status_code == 403


def test_people_only_reach_their_own_entries(login):
    receive(login("vol"), party="Shah family")
    count(login("aud"), basmati="5")
    entry, counted = Receipt.query.one().id, StockCount.query.one().id
    other_vol, other_aud = login("vol2"), login("aud2")
    assert "Shah family" not in other_vol.get("/entries").get_data(as_text=True)
    assert other_vol.post(f"/entries/{entry}/remove").status_code == 403
    assert other_aud.get(f"/counts/{counted}").status_code == 403
    assert other_aud.post(f"/counts/{counted}/edit", data={}).status_code == 403
    assert other_aud.post(f"/counts/{counted}/remove").status_code == 403


@pytest.mark.parametrize("username, name, access", [
    ("admin", "Admin", "Admin"), ("vol", "Vol", "Volunteer"), ("aud", "Aud", "Stock auditor"),
    ("both", "Both", "Volunteer, Stock auditor")])
def test_header_shows_who_is_signed_in(login, username, name, access):
    client = login(username)
    for path in ("/", "/more", "/password", "/no-such-page"):
        page = client.get(path, follow_redirects=True).get_data(as_text=True)
        assert f"Signed in as {name} {access}" in words(page)


def test_header_shows_nobody_when_signed_out(app):
    page = app.test_client().get("/login").get_data(as_text=True)
    assert "Signed in as" not in page and "Logout" not in page


@pytest.mark.parametrize("username, menu", [
    ("admin", "Current Stock Add New Stock Perform Stock Audit Devotee Count Reports More"), ("vol", "Add Stock Devotee Count"),
    ("aud", "Perform Stock Audit More"), ("both", "Add Stock Perform Stock Audit Devotee Count More")])
def test_menu_and_logout(login, username, menu):
    client = login(username)
    for path in ("/", "/more", "/no-such-page"):
        page = client.get(path, follow_redirects=True).get_data(as_text=True)
        assert menu + " Signed in as" in words(page)
        assert page.count(">Logout</button>") == 1
    assert client.post("/logout").location == "/login"
    assert client.get("/more").location == "/login"


# ---------- Donations and purchases ----------

def test_donation_with_packs(login):
    assert "Saved donation: 100 LB of Rice – Basmati" in receive(login("vol"), packs="5", quantity="20")
    assert Receipt.query.one().quantity == 100


def test_purchase_needs_a_cost(login):
    vol = login("vol")
    assert "Enter the total cost" in receive(vol, kind="purchase")
    receive(vol, kind="purchase", cost="1,049.50")
    assert str(Receipt.query.one().cost) == "1049.50"
    assert "$1,049.50" in login("admin").get("/stock").get_data(as_text=True)


@pytest.mark.parametrize("changes", [
    {"quantity": "0"}, {"quantity": "-5"}, {"quantity": "abc"}, {"quantity": "NaN"}, {"quantity": "Infinity"},
    {"quantity": "1e9"}, {"quantity": "1.23456"}, {"quantity": ""}, {"packs": "1.5"}, {"packs": "0"},
    {"item": "9999"}, {"item": ""}, {"kind": "theft"}, {"date": "nonsense"}, {"date": "2999-01-01"}, {"date": ""},
    {"token": "x"}, {"note": "n" * 201}, {"kind": "purchase", "cost": "1.999"}])
def test_bad_entries_are_refused(login, changes):
    assert "flash error" in receive(login("vol"), **changes)
    assert Receipt.query.count() == 0


def test_submitting_twice_saves_once(login):
    vol, aud, token = login("vol"), login("aud"), str(uuid.uuid4())
    receive(vol, token=token)
    receive(vol, token=token)
    count(aud, basmati="4", token=token)
    count(aud, basmati="4", token=token)
    assert (Receipt.query.count(), StockCount.query.count()) == (1, 1)


def test_removed_entry_no_longer_counts(login):
    vol = login("vol")
    receive(vol)
    vol.post(f"/entries/{Receipt.query.one().id}/remove")
    assert "Basmati 0 LB" in words(login("admin").get("/stock").get_data(as_text=True))
    assert "Removed donation" in login("admin").get("/activity").get_data(as_text=True)


# ---------- Counts ----------

def test_blank_is_not_zero(login):
    count(login("aud"), basmati="0")
    line = CountLine.query.one()
    assert (line.item.name, line.quantity) == ("Basmati", 0)
    assert "at least one item" in count(login("aud"))


def test_auditor_does_not_see_expected_stock(login):
    receive(login("vol"), quantity="100")
    page = count(login("aud"), basmati="70")
    assert "Expected" not in page and "30 used" not in page
    page = login("admin").get(f"/counts/{StockCount.query.one().id}").get_data(as_text=True)
    assert "30 used" in page


def test_editing_a_count(login):
    aud = login("aud")
    count(aud, basmati="10", sona="5")
    path = f"/counts/{StockCount.query.one().id}/edit"
    assert 'value="10"' in aud.get(path).get_data(as_text=True)
    aud.post(path, data={"date": ago(1), f"item-{item_id()}": "12", f"item-{item_id('Sona Masoori')}": ""})
    db.session.expire_all()
    assert [(line.item.name, line.quantity) for line in CountLine.query] == [("Basmati", 12)]
    assert "Basmati 10 → 12" in Activity.query.order_by(Activity.id.desc()).first().what
    # A mistake leaves the saved count as it was.
    assert "flash error" in aud.post(path, data={"date": ago(1), f"item-{item_id()}": "x"}).get_data(as_text=True)
    db.session.expire_all()
    assert CountLine.query.one().quantity == 12


def test_editing_keeps_archived_items(login):
    aud = login("aud")
    count(aud, basmati="10", sona="5")
    login("admin").post(f"/items/{item_id()}", data={"action": "archive"})
    page = aud.get(f"/counts/{StockCount.query.one().id}/edit").get_data(as_text=True)
    assert f'name="item-{item_id()}"' in page
    assert f'name="item-{item_id()}"' not in aud.get("/counts/new").get_data(as_text=True)


# ---------- Stock, reports and downloads ----------

def fill(login):
    receive(login("vol"), quantity="100", date=ago(28), party="=cmd()")
    count(login("aud"), basmati="100", date=ago(28))
    receive(login("vol"), kind="purchase", cost="80", quantity="50", date=ago(20))
    count(login("aud"), basmati="10", date=ago(14))


def test_stock_and_low_alert(login):
    fill(login)
    page = words(login("admin").get("/stock").get_data(as_text=True))
    assert "Running low 1 item Rice Basmati 10 LB left Alert at" in page  # grouped under its category
    receive(login("vol"), quantity="25")
    page = words(login("admin").get("/stock").get_data(as_text=True))
    assert "Basmati 35 LB" in page and "Running low" not in page


def report(login, query):
    response = login("admin").get(f"/reports?{query}")
    assert response.status_code == 200
    return words(response.get_data(as_text=True))


def test_stock_on_a_date(login):
    fill(login)
    assert "Basmati Rice 100 LB" in report(login, f"view=stock&date={ago(28)}")
    assert "Basmati Rice 10 LB" in report(login, f"view=stock&date={ago(14)}")
    assert "Basmati Rice 10 LB" in report(login, "view=stock")
    assert "Basmati Rice No records Never" in report(login, f"view=stock&date={ago(29)}")
    assert "Basmati Rice 90 LB" in report(login, f"view=stock&date={ago(27)}")  # 10 a day between audits
    assert "be in the future" in report(login, "view=stock&date=2999-01-01")


def test_consumption_report(login):
    fill(login)
    assert "Basmati Rice 140 LB 70 LB" in report(login, "view=usage")
    assert "Basmati Rice 70 LB 70 LB" in report(login, f"view=usage&range=custom&start={ago(20)}&end={ago(14)}")
    assert "Sona Masoori Rice Not audited yet" in report(login, "view=usage")


def test_donations_and_purchases_report(login):
    fill(login)
    page = report(login, "view=received")
    assert "Donations 1 Purchases 1 Spent $80.00" in page
    assert "Basmati Rice 100 LB 50 LB $80.00" in page
    assert "Basmati Rice 0 LB 50 LB $80.00" in report(login, f"view=received&range=custom&start={ago(20)}&end={ago(14)}")


@pytest.mark.parametrize("by", ["week", "month"])
def test_one_item_report(login, by):
    fill(login)
    page = report(login, f"item={item_id()}&by={by}&range=month")
    assert ("Stock at start No records Donated 100 LB Purchased 50 LB $80.00 Used 140 LB 70 LB a week "
            "Stock at end 10 LB") in page
    assert "Last audited" in page
    assert "Choose an item to see" in report(login, "view=item")


def test_graphs_keep_units_apart(login):
    login("admin").post("/items", data={"category": "Oil", "names": "Ghee", "unit": "Liter"})
    receive(login("vol"), quantity="500")
    receive(login("vol"), item=item_id("Ghee"), quantity="3")
    page = report(login, "view=received")
    assert "Donated and purchased (LB)" in page and "Donated and purchased (Liter)" in page


@pytest.mark.parametrize("query", ["range=custom", "range=custom&start=x&end=y", "range=nope&by=nope&item=abc",
                                   "range=custom&start=2026-02-01&end=2026-01-01", "item=9999", "view=nope",
                                   "date=x", "range=custom&start=0001-01-01&end=9999-12-31"])
@pytest.mark.parametrize("view", ["", "view=usage&", "view=received&", "view=item&"])
def test_odd_report_addresses(login, view, query):
    assert login("admin").get(f"/reports?{view}{query}").status_code == 200


def test_longest_range_with_an_item(login):
    fill(login)
    page = report(login, f"view=item&item={item_id()}&range=custom&start=2017-01-01&end={ago(0)}&by=month")
    assert "Used 140 LB" in page


def test_downloads(login):
    fill(login)
    admin = login("admin")
    entries = admin.get("/export/entries.csv").get_data(as_text=True)
    assert "'=cmd()" in entries and ",=cmd()" not in entries
    assert "Rice,Basmati" in admin.get("/export/stock.csv").get_data(as_text=True)
    assert "Aud" in admin.get("/export/counts.csv").get_data(as_text=True)
    assert "Rice,Basmati,LB,,100.000,50.000,0.000,140.000,10.000,80.00" in admin.get("/export/report.csv").get_data(as_text=True)
    assert "Rice,Basmati,100.000,LB" in admin.get(f"/export/stock.csv?date={ago(28)}").get_data(as_text=True)
    assert admin.get("/export/stock.csv?date=x").status_code == 404
    assert admin.get("/export/users.csv").status_code == 404


# ---------- Devotee counts ----------

def visit(client, count, day=None, session="evening", **extra):
    data = {"date": day or ago(0), "session": session, "count": count, "note": ""} | extra
    return words(client.post("/visitors", data=data, follow_redirects=True).get_data(as_text=True))


def trends(login, query=""):
    response = login("admin").get(f"/visitors/trends?{query}")
    assert response.status_code == 200
    return words(response.get_data(as_text=True))


def test_who_can_enter_devotee_counts(login):
    for username in ("vol", "both", "admin"):
        assert login(username).get("/visitors").status_code == 200
    assert login("aud").get("/visitors").status_code == 403
    assert login("aud").get("/visitors/saved").status_code == 403
    assert "Trends" not in login("vol").get("/visitors").get_data(as_text=True)


def test_add_devotee_counts_for_today_and_the_past(login):
    vol = login("vol")
    assert "Saved: 1,250 devotees" in visit(vol, "1,250", note="Diwali")
    visit(vol, "80", session="afternoon")
    visit(vol, "0", day=ago(400))
    assert VisitorCount.query.count() == 3


@pytest.mark.parametrize("changes", [{"count": ""}, {"count": "-1"}, {"count": "12.5"}, {"count": "many"},
                                     {"count": "NaN"}, {"session": "morning"}, {"session": ""}, {"date": ""},
                                     {"date": "2999-01-01"}, {"note": "n" * 201}])
def test_bad_devotee_counts_are_refused(login, changes):
    page = login("vol").post("/visitors", data={"date": ago(0), "session": "evening", "count": "5", "note": ""} | changes)
    assert "flash error" in page.get_data(as_text=True)
    assert VisitorCount.query.count() == 0


def test_existing_devotee_count_is_shown_before_it_is_replaced(login):
    visit(login("vol"), "120", note="Diwali")
    other = login("admin")
    saved = other.get(f"/visitors/saved?date={ago(0)}&session=evening").json
    assert saved == {"count": 120, "note": "Diwali", "by": "Vol", "locked": False}
    assert other.get(f"/visitors/saved?date={ago(0)}&session=afternoon").json is None
    assert other.get("/visitors/saved?date=x").json is None
    page = visit(other, "90")
    assert "already has 120. Press Save again to change it to 90." in page
    assert VisitorCount.query.one().count == 120
    visit(other, "90", seen="120", note="Diwali")
    db.session.expire_all()
    entry = VisitorCount.query.one()
    assert (entry.count, entry.note, entry.entered_by.name) == (90, "Diwali", "Vol")
    assert "120 → 90" in Activity.query.order_by(Activity.id.desc()).first().what


def test_volunteers_can_only_change_their_own_devotee_counts(login):
    visit(login("vol"), "120", note="Diwali")
    for username in ("vol2", "both"):
        other = login(username)
        assert other.get(f"/visitors/saved?date={ago(0)}&session=evening").json["locked"] is True
        page = visit(other, "90", seen="120")
        assert "already has 120, entered by Vol. Only they or an admin can change it." in page
        assert "View only" in page and "Change" not in page.split("Recent counts")[1] and "Remove" not in page
        db.session.expire_all()
        assert (VisitorCount.query.one().count, VisitorCount.query.one().note) == (120, "Diwali")
    visit(login("admin"), "130", seen="120")  # an admin can change anyone's, and it stays the volunteer's
    page = visit(login("vol"), "140", seen="130")
    assert "Saved: 140" in page and "Change Remove" in page and "View only" not in page


def test_removing_a_devotee_count(login):
    visit(login("vol"), "120")
    path = f"/visitors/{VisitorCount.query.one().id}/remove"
    assert login("vol2").post(path).status_code == 403
    assert login("aud").post(path).status_code == 403
    login("vol").post(path)
    assert VisitorCount.query.count() == 0


def fill_visits(login):
    vol = login("vol")
    for day, afternoon, evening in [("2024-03-02", 10, 20), ("2025-01-04", 100, 200), ("2025-01-11", 200, None),
                                    ("2025-01-12", 999, 999), ("2025-04-05", 50, 70)]:  # Jan 12 is a Sunday
        visit(vol, str(afternoon), day=day, session="afternoon")
        if evening is not None:
            visit(vol, str(evening), day=day)


def test_saturday_trend_for_custom_dates(login):
    fill_visits(login)
    page = trends(login, "weekday=5&view=custom&start=2025-01-01&end=2025-12-31")
    assert "Saturdays, Jan 1, 2025 to Dec 31, 2025" in page
    assert "Total devotees 620 Average per day 207 Days counted 3" in page
    assert "Date Afternoon Evening Total Jan 4 100 200 300 Jan 11 200 – 200 Apr 5 50 70 120" in page
    assert "Jan 12" not in page
    assert "Jan 12 999 999 1,998" in trends(login, "start=2025-01-01&end=2025-12-31")


def test_quarterly_and_yearly_trends(login):
    fill_visits(login)
    page = trends(login, "weekday=5&view=quarter&year=2025")
    assert "Jan–Mar 150 200 500 2 Apr–Jun 50 70 120 1 Jul–Sep – – 0 0 Oct–Dec – – 0 0" in page
    assert "2024 10 20 30 1 2025 117 135 620 3" in trends(login, "weekday=5&view=year")


def test_long_ranges_are_averaged_by_month(login):
    user = User.query.filter_by(username="vol").one()
    db.session.add_all([VisitorCount(date=date(2025, 1, 1) + timedelta(days=n), session="evening", count=10,
                                     entered_by=user) for n in range(90)])
    db.session.commit()
    page = trends(login, "start=2025-01-01&end=2025-12-31")
    assert "Jan 2025 – 10 310 31" in page and "Long ranges are averaged by month" in page


@pytest.mark.parametrize("query", ["", "weekday=9", "weekday=x&view=nope", "view=quarter&year=1", "view=year",
                                   "start=x&end=y", "start=2026-02-01&end=2026-01-01", "start=2026-01-01"])
def test_trends_with_no_data_or_odd_addresses(login, query):
    assert "No devotee counts" in trends(login, query)


def test_devotee_download(login):
    visit(login("vol"), "120", day="2025-01-04", note="=1+1")
    page = login("admin").get("/export/visitors.csv").get_data(as_text=True)
    assert "2025-01-04,Saturday,Evening,120,'=1+1,Vol" in page


# ---------- Items ----------

def test_add_several_items_and_skip_duplicates(login):
    admin = login("admin")
    page = admin.post("/items", data={"category": "rice", "names": "Brown\n basmati \n\nJasmine", "unit": "KG"},
                      follow_redirects=True).get_data(as_text=True)
    assert "Added to Rice: Brown, Jasmine." in page and "Already in Rice" in page
    assert (Category.query.count(), Item.query.count()) == (1, 4)
    admin.post("/items", data={"category": "Dal", "names": "Toor", "unit": "LB"})
    assert "Toor" in login("vol").get("/receive").get_data(as_text=True)


def test_item_rules(login):
    admin = login("admin")
    sona, basmati = item_id("Sona Masoori"), item_id()
    assert "already exists" in admin.post(f"/items/{sona}", data={"category": "RICE", "name": "BASMATI", "unit": "LB"}
                                          ).get_data(as_text=True)
    receive(login("vol"))
    admin.post(f"/items/{basmati}", data={"category": "Grains", "name": "Basmati", "unit": "KG"})
    assert "archive it instead" in admin.post(f"/items/{basmati}", data={"action": "delete"}).get_data(as_text=True)
    admin.post(f"/items/{sona}", data={"action": "delete"})
    db.session.expire_all()
    item = Item.query.one()
    assert (item.category.name, item.unit) == ("Grains", "LB")  # unit is locked once used
    assert [c.name for c in Category.query] == ["Grains"]  # empty category cleaned up


# ---------- Logins ----------

def test_new_person_must_choose_a_password(login):
    admin = login("admin")
    admin.post("/people", data={"name": "Asha", "username": "Asha", "password": "temporary1", "can_receive": "on"})
    asha = login("asha", "temporary1")
    assert asha.get("/receive").location == "/password"
    assert "Logout" in asha.get("/password").get_data(as_text=True)
    asha.post("/password", data={"current": "temporary1", "password": "my-own-pass", "again": "my-own-pass"})
    assert asha.get("/receive").status_code == 200
    assert login("asha", "temporary1").status == 200  # refused: the sign-in page again


def test_turning_off_or_resetting_signs_out(login):
    vol, aud, admin = login("vol"), login("aud"), login("admin")
    vol_id = User.query.filter_by(username="vol").one().id
    aud_id = User.query.filter_by(username="aud").one().id
    admin.post(f"/people/{vol_id}", data={"name": "Vol", "can_receive": "on"})
    admin.post(f"/people/{aud_id}", data={"action": "reset", "password": "temporary1"})
    assert vol.get("/receive").location == "/login"
    assert aud.get("/counts/new").location == "/login"
    assert login("vol").status == 200


def test_last_admin_is_protected(login):
    admin_id = User.query.filter_by(username="admin").one().id
    page = login("admin").post(f"/people/{admin_id}", data={"name": "A", "can_count": "on", "active": "on"})
    assert "only admin" in page.get_data(as_text=True)
    assert User.query.filter_by(username="admin").one().is_admin


def test_repeated_wrong_passwords_lock_the_login(login):
    for _ in range(8):
        login("vol", "wrong-password")
    assert login("vol").status == 429
    assert login("aud").status == 302


def test_setup_is_closed_once_used(app, login):
    assert app.test_client().get("/setup").location == "/login"
    db.session.query(User).delete()
    db.session.commit()
    client = app.test_client()
    data = {"code": "wrong", "name": "First", "username": "first", "password": PASSWORD}
    client.post("/setup", data=data)
    assert User.query.count() == 0
    assert client.post("/setup", data=data | {"code": "setup-code-1"}).location == "/items"
    client.post("/setup", data=data | {"code": "setup-code-1", "username": "second"})
    assert User.query.one().is_admin


def test_reset_password_command(app, login):
    result = app.test_cli_runner().invoke(args=["reset-password", "admin", "--password", "recovered-1"])
    assert "Password changed" in result.output
    assert login("admin", "recovered-1").status == 302


# ---------- Security and hosting ----------

def test_forms_need_a_csrf_token(app):
    app.config["WTF_CSRF_ENABLED"] = True
    assert app.test_client().post("/login", data={"username": "admin", "password": PASSWORD}).status_code == 400


def test_typed_text_is_escaped(login):
    receive(login("vol"), party="<script>alert(1)</script>")
    page = login("admin").get("/entries").get_data(as_text=True)
    assert "<script>alert" not in page and "&lt;script&gt;" in page


def test_headers_and_health(app):
    client = app.test_client()
    assert client.get("/healthz").data == b"ok"
    response = client.get("/login")
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert not re.search(r"<script>|style=|onclick=", response.get_data(as_text=True))


def test_hosting_refuses_to_run_without_a_real_database(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        database_url()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db?sslmode=require")
    assert database_url() == "postgresql+psycopg://u:p@host/db?sslmode=require"
