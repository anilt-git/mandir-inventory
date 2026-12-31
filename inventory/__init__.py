"""Application setup: settings, security headers and database connection."""
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import click
from flask import Flask, render_template
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

from .models import User, db

csrf = CSRFProtect()


def database_url():
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        if os.environ.get("RENDER"):
            # Render wipes local files, so a file database there would lose everything.
            raise RuntimeError("DATABASE_URL is not set. Add your Neon connection string in Render.")
        return "sqlite:///mandir.db"
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def create_app(config=None):
    app = Flask(__name__)
    on_render = bool(os.environ.get("RENDER"))
    secret = os.environ.get("SECRET_KEY")
    if on_render and not secret:
        raise RuntimeError("SECRET_KEY is not set.")
    app.config.update(
        SECRET_KEY=secret or "local-development-only",
        SETUP_CODE=os.environ.get("SETUP_CODE", "" if on_render else "local-setup"),
        MANDIR_NAME=os.environ.get("MANDIR_NAME") or "Mandir",
        TIMEZONE=os.environ.get("APP_TIMEZONE") or "America/Chicago",
        CURRENCY=os.environ.get("CURRENCY") or "$",
        SESSION_COOKIE_SECURE=on_render,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        WTF_CSRF_TIME_LIMIT=None,  # lasts as long as the login, so slow counts still save
        MAX_CONTENT_LENGTH=1024 * 1024,
    )
    app.config.update(config or {})
    if "SQLALCHEMY_DATABASE_URI" not in app.config:
        app.config["SQLALCHEMY_DATABASE_URI"] = database_url()
    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("postgresql"):
        # Neon sleeps when idle, so check a connection is alive before using it.
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 240}
    app.config["TZ"] = ZoneInfo(app.config["TIMEZONE"])
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)
    csrf.init_app(app)

    from . import visitors  # noqa: F401  (adds its pages to bp)
    from .views import bp
    app.register_blueprint(bp)

    @app.template_filter("qty")
    def qty(value):
        return f"{value:,.3f}".rstrip("0").rstrip(".") if value is not None else ""

    @app.template_filter("money")
    def money(value):
        return f"{app.config['CURRENCY']}{value or 0:,.2f}"

    @app.template_filter("day")
    def day(value):
        return f"{value:%b} {value.day}, {value.year}" if value else "Never"

    @app.template_filter("localtime")
    def localtime(value):
        local = value.replace(tzinfo=ZoneInfo("UTC")).astimezone(app.config["TZ"])
        return f"{local:%b} {local.day}, {local.year} {local:%I:%M %p}"

    @app.after_request
    def security_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if on_render:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if response.mimetype in ("text/html", "text/csv"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(CSRFError)
    def csrf_error(_):
        return render_template("error.html", title="Please try again",
                               text="Your sign-in expired. Go back, reload the page and try again."), 400

    @app.errorhandler(403)
    def forbidden(_):
        return render_template("error.html", title="Not allowed",
                               text="Your login doesn't have access to that page. Ask an admin."), 403

    @app.errorhandler(404)
    def missing(_):
        return render_template("error.html", title="Page not found", text="That page doesn't exist."), 404

    @app.errorhandler(500)
    def broken(_):
        db.session.rollback()
        return render_template("error.html", title="Something went wrong",
                               text="Nothing was lost on your screen. Wait a minute, go back and try again."), 500

    @app.cli.command("reset-password")
    @click.argument("username")
    @click.password_option()
    def reset_password(username, password):
        """Recover a login when no admin can sign in."""
        from .views import MIN_PASSWORD, set_password
        user = User.query.filter_by(username=username.lower()).first()
        if not user:
            raise click.ClickException("No such user.")
        if len(password) < MIN_PASSWORD:
            raise click.ClickException(f"Use at least {MIN_PASSWORD} characters.")
        set_password(user, password, temporary=False)
        user.active = True
        db.session.commit()
        click.echo("Password changed.")

    with app.app_context():
        db.create_all()
    return app


def today(app):
    return datetime.now(app.config["TZ"]).date()
