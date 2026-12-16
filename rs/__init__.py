"""Retail Sales by Unscatter: password-protected, read-only pages, one set per client.

Served at addon.unscatterllc.com/rs. Data arrives only when the Unscatter platform
publishes a summary (POST /api/<slug>/publish with the client's push token).

Settings live in the instance folder, outside the web root and outside git:
  instance/clients.json   which clients exist and the env var holding each push token
  instance/users.json     who can sign in and which clients they see (hashed passwords)
  instance/sso.json       optional: sign in through portal.unscatterllc.com
Secrets (session key, push tokens) come from environment variables.
"""
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from . import snapshot as S

_lock = threading.Lock()
_DUMMY_HASH = generate_password_hash(secrets.token_hex(16))  # equal timing for unknown users
SSO_AUDIENCE = "rs"


def _read_json(folder, name, default):
    try:
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _write_json(folder, name, data):
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, os.path.join(folder, name))


def create_app(instance_path=None):
    app = Flask(__name__, instance_path=instance_path or os.environ.get("RS_INSTANCE"),
                instance_relative_config=True)
    key = os.environ.get("RS_SECRET_KEY")
    if not key or len(key) < 32:
        raise RuntimeError("Set RS_SECRET_KEY (32+ random characters) in the app's environment variables.")
    base_path = "/" + os.environ.get("RS_BASE_PATH", "/rs").strip("/")
    app.config.update(
        SECRET_KEY=key,
        APPLICATION_ROOT=base_path,
        SESSION_COOKIE_NAME="rs_session",
        SESSION_COOKIE_PATH=base_path,  # other addon apps on the same host never see this cookie
        SESSION_COOKIE_SECURE=os.environ.get("RS_INSECURE_DEV") != "1",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=dt.timedelta(hours=int(os.environ.get("RS_SESSION_HOURS", "8"))),
        RS_TITLE=os.environ.get("RS_TITLE", "Retail Sales by Unscatter"),
        MAX_CONTENT_LENGTH=S.MAX_COMPRESSED + 1024,
    )
    os.makedirs(app.instance_path, exist_ok=True)
    inst = app.instance_path

    def clients():
        return _read_json(inst, "clients.json", {"clients": {}})["clients"]

    def users():
        return _read_json(inst, "users.json", {"users": {}})["users"]

    def log(event, **kw):
        line = json.dumps(dict(t=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                               event=event, ip=request.remote_addr, **kw))
        with _lock, open(os.path.join(inst, "access.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")

    # -------------------------------------------------------------- security plumbing
    @app.before_request
    def _security():
        if app.config["SESSION_COOKIE_SECURE"]:
            proto = request.headers.get("X-Forwarded-Proto", request.scheme)
            if proto != "https" and request.endpoint != "static":
                return redirect(request.url.replace("http://", "https://", 1), code=301)
        g.user = None
        email = session.get("user")
        if email:
            u = users().get(email)
            if u and not u.get("disabled") and session.get("pwv") == u.get("hash", "")[-12:]:
                g.user = dict(u, email=email)
            else:
                session.clear()
        if request.method == "POST" and request.endpoint != "publish":
            sent = request.form.get("csrf_token", "")
            if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
                abort(400)

    @app.after_request
    def _headers(resp):
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "frame-ancestors 'self'; form-action 'self'; base-uri 'none'")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        return resp

    @app.context_processor
    def _ctx():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return dict(csrf_token=session["csrf"], user=g.get("user"), title=app.config["RS_TITLE"],
                    pages=S.PAGES)

    def login_required(view):
        @wraps(view)
        def wrapper(*a, **kw):
            if not g.user:
                return redirect(url_for("login", next=request.script_root + request.full_path.rstrip("?")))
            return view(*a, **kw)
        return wrapper

    def client_or_404(slug):
        c = clients().get(slug)
        allowed = g.user.get("clients", [])
        if not c or not ("*" in allowed or slug in allowed):
            abort(404)  # don't reveal which clients exist
        return dict(c, slug=slug)

    # -------------------------------------------------------------- sign-in throttling
    def _throttle(keys, failed=None):
        """Seconds locked out (0 if fine). failed=True records a failure, False clears."""
        now = time.time()
        with _lock:
            data = _read_json(inst, "throttle.json", {})
            data = {k: [t for t in v if now - t < 900] for k, v in data.items()}
            if failed is True:
                for k in keys:
                    data.setdefault(k, []).append(now)
            elif failed is False:
                for k in keys:
                    data.pop(k, None)
            _write_json(inst, "throttle.json", data)
        worst = max((data.get(k, []) for k in keys), key=len)
        return int(900 - (now - worst[-5])) if len(worst) >= 5 else 0

    def _start_session(email, u):
        session.clear()
        session.permanent = True
        session.update(user=email, pwv=u.get("hash", "")[-12:], csrf=secrets.token_urlsafe(32))

    def _next_url(nxt):
        root = app.config["APPLICATION_ROOT"].rstrip("/")
        ok = nxt and nxt.startswith(root + "/") and not nxt.startswith("//")
        return nxt if ok else url_for("home")

    def sso_cfg():
        """instance/sso.json {portal, key[, codes_dir]}: sign in through the portal gateway."""
        c = _read_json(inst, "sso.json", {})
        return c if c.get("portal") and len(c.get("key", "")) >= 32 else None

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            keys = ["ip:" + (request.remote_addr or "?"), "user:" + email]
            wait = _throttle(keys)
            if wait:
                flash("Too many attempts. Try again in %d minutes." % (wait // 60 + 1))
                return render_template("login.html", sso=bool(sso_cfg())), 429
            u = users().get(email)
            h = (u or {}).get("hash") or _DUMMY_HASH
            ok = check_password_hash(h, request.form.get("password", "")) and bool(u and u.get("hash"))
            if u and ok and not u.get("disabled"):
                _throttle(keys, failed=False)
                _start_session(email, u)
                log("login", user=email, method="password")
                return redirect(_next_url(request.args.get("next")))
            _throttle(keys, failed=True)
            log("login_failed", user=email, method="password")
            flash("Email or password is incorrect.")
            return render_template("login.html", sso=bool(sso_cfg())), 401
        return render_template("login.html", sso=bool(sso_cfg()))

    @app.route("/login/portal")
    def login_portal():
        c = sso_cfg()
        if not c:
            abort(404)
        from urllib.parse import urlencode
        nxt = request.args.get("next", "")
        return redirect(c["portal"] + "/go/" + SSO_AUDIENCE
                        + (("?" + urlencode({"next": nxt})) if nxt.startswith("/") else ""))

    # Single sign-in through portal.unscatterllc.com: the gateway leaves a signed, one-use
    # ticket on the server and sends the browser here with a code that names it.
    def _ticket(t, key):
        try:
            p, sig = t.split(".")
            want = base64.urlsafe_b64encode(
                hmac.new(key.encode(), p.encode(), hashlib.sha256).digest()).decode().rstrip("=")
            if not hmac.compare_digest(sig, want):
                return None
            d = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
        except (ValueError, TypeError):
            return None
        if d.get("aud") != SSO_AUDIENCE or not (time.time() - 5 < d.get("exp", 0) < time.time() + 120):
            return None
        folder = os.path.join(inst, "sso_used")
        os.makedirs(folder, exist_ok=True)
        for f in os.listdir(folder):
            fp = os.path.join(folder, f)
            if time.time() - os.path.getmtime(fp) > 300:
                os.remove(fp)
        jti = "".join(ch for ch in str(d.get("jti")) if ch.isalnum() or ch in "-_")[:40] or "x"
        try:
            os.close(os.open(os.path.join(folder, jti), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            return None
        return d

    def _redeem(c, code):
        if not code or len(code) > 64 or any(not (ch.isalnum() or ch in "-_") for ch in code):
            return ""
        src = os.path.join(c.get("codes_dir", "/home/gibstoli/private/sso_codes"), code)
        mine = src + ".rs-%d" % os.getpid()
        try:
            os.rename(src, mine)
        except OSError:
            return ""
        try:
            if time.time() - os.path.getmtime(mine) > 120:
                return ""
            with open(mine, encoding="utf-8") as f:
                return f.read().strip()
        finally:
            os.remove(mine)

    @app.route("/sso")
    def sso():
        c = sso_cfg()
        d = _ticket(_redeem(c, request.args.get("code", "")), c["key"]) if c else None
        if not d:
            flash("That sign-in link expired. Please sign in again.")
            return redirect(url_for("login"))
        email, uid = str(d.get("email", "")).lower(), str(d.get("uid", ""))
        prov = uid.split(":", 1)[0]
        with _lock:
            allu = _read_json(inst, "users.json", {"users": {}})
            u = allu["users"].get(email)
            ok = bool(u and not u.get("disabled") and prov in ("microsoft", "google"))
            if ok:
                ids = u.setdefault("ids", {})
                if ids.get(prov) and ids[prov] != uid:
                    ok = False
                elif not ids.get(prov):
                    ids[prov] = uid
                    _write_json(inst, "users.json", allu)
        if not ok:
            log("login_denied", user=email, method="portal")
            return render_template("message.html", msg="%s doesn't have access to Retail Sales." % email), 403
        _start_session(email, u)
        log("login", user=email, method="portal:" + prov)
        return redirect(_next_url(request.args.get("next")))

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        c = sso_cfg()
        return redirect(c["portal"] + "/logout" if c else url_for("login"))

    # -------------------------------------------------------------- receiving from the platform
    @app.route("/api/<slug>/publish", methods=["POST"])
    def publish(slug):
        c = clients().get(slug)
        token = os.environ.get((c or {}).get("push_token_env", ""), "")
        sent = request.headers.get("Authorization", "")
        sent = (sent[7:] if sent.startswith("Bearer ") else sent).strip()
        if not c or len(token) < 24 or not hmac.compare_digest(sent, token):
            log("publish_denied", client=slug)
            return jsonify(ok=False, error="unauthorized"), 401
        try:
            snap = S.parse_upload(request.get_data(cache=False), request.headers.get("Content-Encoding"))
        except S.Rejected as e:
            log("publish_rejected", client=slug, reason=str(e))
            return jsonify(ok=False, error=str(e)), e.code
        received = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        with _lock:
            S.store(inst, slug, snap, received)
        log("publish", client=slug, asOf=snap.get("asOf"))
        return jsonify(ok=True, receivedAt=received)

    # -------------------------------------------------------------- pages
    @app.route("/")
    @login_required
    def home():
        allowed = g.user.get("clients", [])
        mine = [dict(c, slug=s, snap=S.load(inst, s)) for s, c in clients().items()
                if "*" in allowed or s in allowed]
        if len(mine) == 1:
            return redirect(url_for("client_page", slug=mine[0]["slug"]))
        return render_template("home.html", clients=mine)

    def _render(c, page):
        snap = S.load(inst, c["slug"])
        table = request.args.get("table")
        if request.args.get("format") == "csv":
            got = S.csv_rows(snap, table or "")
            if got is None:
                abort(404)
            log("csv", user=g.user["email"], client=c["slug"], table=table)
            import csv
            import io
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(got[0])
            w.writerows(got[1])
            name = "%s-%s-%s.csv" % (c["slug"], table, (snap or {}).get("asOf", ""))
            return Response(buf.getvalue(), mimetype="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="%s"' % name})
        chart = S.bars_svg((snap or {}).get("trend") or []) if page in (None, "trend") else ""
        return render_template("client.html", c=c, s=snap, page=page,
                               page_title=S.PAGES.get(page, "Overview"), chart=chart)

    @app.route("/c/<slug>/")
    @login_required
    def client_page(slug):
        return _render(client_or_404(slug), None)

    @app.route("/c/<slug>/<page>")
    @login_required
    def client_section(slug, page):
        c = client_or_404(slug)
        if page not in S.PAGES:
            abort(404)
        return _render(c, page)

    @app.route("/robots.txt")
    def robots():
        return Response("User-agent: *\nDisallow: /\n", mimetype="text/plain")

    # -------------------------------------------------------------- template helpers
    @app.template_filter("money")
    def money(v):
        try:
            return "${:,.2f}".format(float(v or 0))
        except (TypeError, ValueError):
            return ""

    @app.template_filter("num")
    def num(v):
        try:
            return "{:,.0f}".format(float(v or 0))
        except (TypeError, ValueError):
            return ""

    @app.template_filter("longdate")
    def longdate(v):
        try:
            d = dt.date.fromisoformat(str(v)[:10])
            return "%s %d, %d" % (d.strftime("%b"), d.day, d.year)
        except ValueError:
            return v or ""

    @app.template_filter("ym")
    def ym(v):
        try:
            return dt.date(int(str(v)[:4]), int(str(v)[5:7]), 1).strftime("%b %Y")
        except (TypeError, ValueError):
            return v or ""

    @app.errorhandler(400)
    def _400(e):
        msg = "That form expired. Go back, reload the page and try again."
        return render_template("message.html", msg=msg), 400

    @app.errorhandler(404)
    def _404(e):
        return render_template("message.html", msg="Not found."), 404

    return app
