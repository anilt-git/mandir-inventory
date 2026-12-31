"""Database tables. Quantities and money use exact decimals, never floats."""
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), unique=True, nullable=False)  # stored lowercase
    name = db.Column(db.String(80), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    # One person may hold several roles. An admin can do everything.
    is_admin = db.Column(db.Boolean, nullable=False, default=False)
    can_receive = db.Column(db.Boolean, nullable=False, default=False)  # volunteer
    can_count = db.Column(db.Boolean, nullable=False, default=False)  # stock auditor
    active = db.Column(db.Boolean, nullable=False, default=True)
    must_change_password = db.Column(db.Boolean, nullable=False, default=True)
    # Raised on password change or deactivation, which signs out old sessions.
    session_version = db.Column(db.Integer, nullable=False, default=1)
    failed_logins = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime)

    def can(self, permission):
        if self.is_admin:
            return True
        return {"receive": self.can_receive, "count": self.can_count}.get(permission, False)

    @property
    def only_volunteer(self):
        return self.can_receive and not self.can_count and not self.is_admin

    @property
    def role_names(self):
        names = [("Admin", self.is_admin), ("Volunteer", self.can_receive), ("Stock auditor", self.can_count)]
        return ", ".join(name for name, held in names if held)


class Category(db.Model):
    __tablename__ = "categories"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(60), unique=True, nullable=False)  # "Rice"
    items = db.relationship("Item", back_populates="category")


class Item(db.Model):
    __tablename__ = "items"
    __table_args__ = (db.UniqueConstraint("category_id", "name"),)
    id = db.Column(db.Integer, primary_key=True)
    category_id = db.Column(db.ForeignKey("categories.id"), nullable=False)
    name = db.Column(db.String(60), nullable=False)  # the type: "Basmati"
    unit = db.Column(db.String(12), nullable=False)
    low_level = db.Column(db.Numeric(12, 3))
    active = db.Column(db.Boolean, nullable=False, default=True)
    category = db.relationship("Category", back_populates="items", lazy="joined")

    @property
    def label(self):
        return f"{self.category.name} – {self.name}"


class Receipt(db.Model):
    """Stock coming in: a donation or a purchase."""
    __tablename__ = "receipts"
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(36), unique=True, nullable=False)  # stops double submits
    kind = db.Column(db.String(10), nullable=False)  # "donation" or "purchase"
    item_id = db.Column(db.ForeignKey("items.id"), nullable=False, index=True)
    quantity = db.Column(db.Numeric(12, 3), nullable=False)
    cost = db.Column(db.Numeric(12, 2))  # purchases only
    party = db.Column(db.String(80), nullable=False, default="")  # donor or store
    note = db.Column(db.String(200), nullable=False, default="")
    date = db.Column(db.Date, nullable=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    created_by_id = db.Column(db.ForeignKey("users.id"), nullable=False)
    removed = db.Column(db.Boolean, nullable=False, default=False)
    item = db.relationship("Item", lazy="joined")
    created_by = db.relationship("User", lazy="joined")


class StockCount(db.Model):
    """One visit by a stock auditor, holding a line per item counted."""
    __tablename__ = "stock_counts"
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(36), unique=True, nullable=False)
    date = db.Column(db.Date, nullable=False, index=True)
    note = db.Column(db.String(200), nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    created_by_id = db.Column(db.ForeignKey("users.id"), nullable=False)
    removed = db.Column(db.Boolean, nullable=False, default=False)
    created_by = db.relationship("User", lazy="joined")
    lines = db.relationship("CountLine", back_populates="count", cascade="all, delete-orphan")


class CountLine(db.Model):
    __tablename__ = "count_lines"
    __table_args__ = (db.UniqueConstraint("count_id", "item_id"),)
    id = db.Column(db.Integer, primary_key=True)
    count_id = db.Column(db.ForeignKey("stock_counts.id"), nullable=False)
    item_id = db.Column(db.ForeignKey("items.id"), nullable=False, index=True)
    quantity = db.Column(db.Numeric(12, 3), nullable=False)
    count = db.relationship("StockCount", back_populates="lines")
    item = db.relationship("Item", lazy="joined")


class VisitorCount(db.Model):
    """How many devotees came in one session. There is one number per date and session."""
    __tablename__ = "visitor_counts"
    __table_args__ = (db.UniqueConstraint("date", "session"),)
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    session = db.Column(db.String(10), nullable=False)  # "afternoon" or "evening"
    count = db.Column(db.Integer, nullable=False)
    note = db.Column(db.String(200), nullable=False, default="")
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    # Whose count this is. An admin's correction leaves it unchanged, so the volunteer can still fix their own entry.
    entered_by_id = db.Column("updated_by_id", db.ForeignKey("users.id"), nullable=False)
    entered_by = db.relationship("User", lazy="joined")

    def can_change(self, user):
        return user.is_admin or self.entered_by_id == user.id


class Activity(db.Model):
    """Who changed what. Rows are only ever added."""
    __tablename__ = "activity"
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, nullable=False, default=utcnow)
    who = db.Column(db.String(80), nullable=False)
    what = db.Column(db.String(400), nullable=False)
