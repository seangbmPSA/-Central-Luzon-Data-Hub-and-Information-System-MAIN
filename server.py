"""
Central Luzon Data Hub and Information System (CLDHIS)

A small website server: login, account approval by an administrator, a dashboard
space, and a "My files" page that lists the shared PSA drive.

Only uses Python's built-in modules, so there is nothing to install.
Run it with:   python3 server.py
Then open:     http://localhost:8000

How it works (the short version):
  - You log in with a username and password. The server gives your browser a
    "session cookie", a random ticket the browser shows on every later request.
  - Without a valid ticket you only get the login page.
  - New accounts must be approved by an administrator before they can log in.
  - Files live on the PSA drive (see DRIVE_URL). The Upload button opens the drive,
    and "My files" lists the drive's shared folder.
"""

import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlparse, parse_qs

import auth
import drive
import inbox
import submissions
import datasets
import dataset_store


PROJECT_NAME = "Central Luzon Data Hub and Information System (CLDHIS)"

# ---- Settings you can change -------------------------------------------------
HOST = "127.0.0.1"          # only this computer can connect. Use "0.0.0.0" to share on your network
PORT = 8000
SESSION_HOURS = 8           # how long a login lasts
MAX_LOGIN_FAILS = 5         # this many wrong passwords in a row...
LOCKOUT_MINUTES = 5         # ...and that computer must wait this long
ALLOW_SIGNUP = True         # False hides "Create account": only you can add people (in Excel or add_user.py)
                            # (with True, new accounts still wait for an administrator to approve them)
MAX_SIGNUPS = 10            # one computer can create this many accounts...
SIGNUP_WINDOW_MINUTES = 10  # ...within this many minutes
MAX_MESSAGES = 5            # one person can send this many contact messages...
MESSAGE_WINDOW_MINUTES = 10 # ...within this many minutes

# Want a live dashboard (Power BI, Looker Studio, Grafana, ...) inside the dashboard
# space? Paste its "embed" link between the quotes. It must start with https://
DASHBOARD_URL = "https://app.powerbi.com/links/dKV2RCeOcK?ctid=ff282960-62fe-432f-af48-0edec69f1b99&pbi_source=linkShare"

MAX_UPLOAD_MB = 50          # biggest file a Data Steward can submit for approval

# The PSA drive. "Upload files" opens this link, and "My files" lists what is inside it.
# The drive needs the PSA VPN: the computer running this server must be connected to it
# (listing happens here, on the server), and so must each visitor's computer to open or
# download a file.
DRIVE_URL = "https://drive.psa.gov.ph/index.php/s/jT6wL226PBwkaWm"
DRIVE_PASSWORD = ""         # only if the share link is password-protected
DRIVE_TIMEOUT_SECONDS = 15
DRIVE_VERIFY_TLS = True     # set False only if the drive's certificate is rejected and IT says it is OK
# ------------------------------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")      # the website (html, css, js)
SHARED_DRIVE = drive.SharedDrive(DRIVE_URL, DRIVE_PASSWORD, DRIVE_TIMEOUT_SECONDS, DRIVE_VERIFY_TLS)

# Pages anyone may load without logging in. Everything else needs a login.
PUBLIC_PAGES = {"/login.html", "/login.js", "/style.css"}

def dashboard_url():
    """The dashboard address, or "" if it is empty or not a plain https:// link."""
    parts = urlparse(DASHBOARD_URL)
    host_is_plain = re.fullmatch(r"[A-Za-z0-9.-]+(:\d{1,5})?", parts.netloc) is not None
    has_spaces = re.search(r"\s", DASHBOARD_URL) is not None
    if parts.scheme == "https" and host_is_plain and not has_spaces:
        return DASHBOARD_URL
    return ""


def build_security_policy():
    """Tells the browser to only load scripts and styles from our own site.
    The one exception: the dashboard address you chose above, which may be shown in a frame."""
    policy = "default-src 'self'; frame-ancestors 'none'"
    url = dashboard_url()
    if url:
        policy += f"; frame-src https://{urlparse(url).netloc}"
    return policy


PAGE_SECURITY_POLICY = build_security_policy()

# ---------- Can the dashboard be shown inside CLDHIS? ----------
# Many sites (Power BI share links included) forbid being shown inside other websites.
# We ask the dashboard's website once in a while (in the background) and remember the answer:
# True = it refuses to be shown here, False = it allows it, None = we couldn't tell.
DASHBOARD_CHECK = {"blocked": None, "checked": 0.0, "running": False}
DASHBOARD_CHECK_SECONDS = 600


def _check_dashboard():
    url = dashboard_url()
    blocked = None
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (CLDHIS dashboard check)"})
        try:
            reply = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as problem:       # error pages still carry the headers we need
            reply = problem
        with reply:
            frame_options = (reply.headers.get("X-Frame-Options") or "").strip().lower()
            policies = reply.headers.get_all("Content-Security-Policy") or []
        blocked = frame_options in ("deny", "sameorigin") or frame_options.startswith("allow-from")
        for policy in policies:
            found = re.search(r"frame-ancestors([^;]*)", policy, re.IGNORECASE)
            if found and "*" not in found.group(1).split():
                blocked = True                          # only some sites may show it, and we aren't listed
    except (urllib.error.URLError, OSError, ValueError):
        blocked = None
    with LOCK:
        DASHBOARD_CHECK.update(blocked=blocked, checked=time.time(), running=False)


def dashboard_blocked():
    """True / False / None as described above. Never waits: the check runs in the background."""
    if not dashboard_url():
        return None
    with LOCK:
        stale = time.time() - DASHBOARD_CHECK["checked"] > DASHBOARD_CHECK_SECONDS
        if stale and not DASHBOARD_CHECK["running"]:
            DASHBOARD_CHECK["running"] = True
            threading.Thread(target=_check_dashboard, daemon=True).start()
        return DASHBOARD_CHECK["blocked"]

# ---------- Login sessions (kept in memory: restarting the server logs everyone out) ----------
SESSIONS = {}          # ticket -> {"user": "alice", "expires": 1700000000.0, "drive": {...} or None, "flow": {...} or None}
                       # "drive" is that person's drive app password: memory only, gone at log out
FAILED_LOGINS = {}     # computer address -> [times of wrong passwords]
RECENT_SIGNUPS = {}    # computer address -> [times accounts were created]
RECENT_MESSAGES = {}   # username -> [times contact messages were sent]
LOCK = threading.Lock()


def create_session(username):
    ticket = secrets.token_urlsafe(32)         # long random string nobody can guess
    now = time.time()
    with LOCK:
        for old in [t for t, s in SESSIONS.items() if s["expires"] < now]:
            del SESSIONS[old]                  # tidy up expired logins
        SESSIONS[ticket] = {"user": username, "expires": now + SESSION_HOURS * 3600,
                            "drive": None, "flow": None}
    return ticket


def lookup_session(ticket):
    with LOCK:
        session = SESSIONS.get(ticket)
        if session and session["expires"] > time.time():
            return session["user"]
        SESSIONS.pop(ticket, None)
    return None


def end_sessions_of(username, keep_ticket=None):
    """Log a person out everywhere (used after an administrator sets a new password for them)."""
    with LOCK:
        for ticket in [t for t, s in SESSIONS.items() if s["user"] == username and t != keep_ticket]:
            del SESSIONS[ticket]


def session_get(ticket, key):
    with LOCK:
        session = SESSIONS.get(ticket)
        return session.get(key) if session else None


def session_set(ticket, key, value):
    with LOCK:
        if ticket in SESSIONS:
            SESSIONS[ticket][key] = value


def end_session(ticket):
    with LOCK:
        SESSIONS.pop(ticket, None)


def too_many(bucket, address, limit, minutes):
    """Has this computer done something `limit` times in the last `minutes` minutes?"""
    cutoff = time.time() - minutes * 60
    with LOCK:
        recent = [t for t in bucket.get(address, []) if t > cutoff]
        bucket[address] = recent
        return len(recent) >= limit


def record(bucket, address):
    with LOCK:
        bucket.setdefault(address, []).append(time.time())


def too_many_failures(address):
    return too_many(FAILED_LOGINS, address, MAX_LOGIN_FAILS, LOCKOUT_MINUTES)


def record_failure(address):
    record(FAILED_LOGINS, address)


def clear_failures(address):
    with LOCK:
        FAILED_LOGINS.pop(address, None)


class Handler(BaseHTTPRequestHandler):

    # ---------- helpers ----------
    def send_json(self, data, status=200, headers=()):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, status, message):
        self.send_json({"error": message}, status)

    def send_logged_in(self, username, status=200):
        """Give the browser its session cookie."""
        cookie = (f"session={create_session(username)}; Path=/; HttpOnly; "
                  f"SameSite=Strict; Max-Age={SESSION_HOURS * 3600}")
        self.send_json({"username": username}, status, headers=[("Set-Cookie", cookie)])

    def redirect(self, where):
        self.send_response(302)
        self.send_header("Location", where)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def ticket(self):
        """The session ticket from the browser's cookie (or None)."""
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
        except Exception:
            return None
        return cookie["session"].value if "session" in cookie else None

    def current_user(self):
        """Who is logged in? Returns the username, or None."""
        ticket = self.ticket()
        user = lookup_session(ticket) if ticket else None
        if user:
            # Accounts live in users.xlsx. If a row was deleted there, or the account is no
            # longer approved, the person is logged out.
            try:
                account = auth.get_user(user)
                if account is None or account["status"] != "approved":
                    end_session(ticket)
                    return None
            except auth.StorageError:
                pass            # file is busy (e.g. open in Excel): keep the existing login
        return user

    def require_user(self):
        """Use at the top of anything private: stops with an error if not logged in."""
        user = self.current_user()
        if user is None:
            self.send_error_json(401, "Please log in")
        return user

    def read_json_body(self, max_bytes=10_000):
        try:
            size = int(self.headers.get("Content-Length", ""))
            if not 0 < size <= max_bytes:
                return None
            data = json.loads(self.rfile.read(size))
        except (ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def require_admin(self):
        """Use at the top of admin-only things: stops with an error unless an admin is logged in."""
        user = self.require_user()
        if user and not auth.is_admin(user):
            self.send_error_json(403, "Administrators only")
            return None
        return user

    def send_stored_file(self, name, path):
        """Send a file kept on this computer as a download (used for submitted files)."""
        plain = re.sub(r'[^A-Za-z0-9._ -]', "_", name) or "file"
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(os.path.getsize(path)))
        self.send_header("Content-Disposition",
                         f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name)}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        with open(path, "rb") as source:
            try:
                shutil.copyfileobj(source, self.wfile, 64 * 1024)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def send_file(self, path):
        """Send one of the website's own files (html, css, js) to the browser."""
        if not os.path.isfile(path):
            return self.send_error_json(404, "Not found")
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(os.path.getsize(path)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", PAGE_SECURITY_POLICY)
        self.end_headers()
        with open(path, "rb") as f:
            chunk = f.read(64 * 1024)
            while chunk:
                self.wfile.write(chunk)
                chunk = f.read(64 * 1024)

    # ---------- GET: pages, file list, downloads ----------
    def do_GET(self):
        url = urlparse(self.path)
        path = unquote(url.path)

        if path == "/api/me":                         # who am I?
            user = self.require_user()
            if user:
                try:
                    account = auth.get_user(user) or {}
                except auth.StorageError:
                    account = {}                      # file busy: send what we know
                self.send_json({"username": user,
                                "firstName": account.get("first_name", ""),
                                "lastName": account.get("last_name", ""),
                                "email": account.get("email", ""),
                                "phone": account.get("phone", ""),
                                "agency": account.get("agency", ""),
                                "position": account.get("position", ""),
                                "isAdmin": account.get("role") == "admin",
                                "role": account.get("role", ""),
                                "maxUploadMb": MAX_UPLOAD_MB,
                                "agencies": [name for name, _ in auth.load_agencies()],
                                "projectName": PROJECT_NAME,
                                "dashboardUrl": dashboard_url(),
                                "dashboardBlocked": dashboard_blocked(),
                                "driveUrl": SHARED_DRIVE.share_url if SHARED_DRIVE.valid else "",
                                "myFilesUrl": SHARED_DRIVE.agency_folder_link(account.get("folder_code", ""),
                                                                              account.get("agency", ""))})
            return

        if path == "/api/config":                     # what the login page needs to know
            return self.send_json({"allowSignup": ALLOW_SIGNUP,
                                   "agencies": [name for name, _ in auth.load_agencies()],
                                   "loggedIn": self.current_user() is not None})

        if path == "/api/dashboard":                  # the numbers for the Home / Dashboard cards
            user = self.require_user()
            if not user:
                return
            account = auth.get_user(user) or {}
            role = account.get("role")
            if role not in ("admin", "data_owner"):
                return self.send_json({"role": role})
            try:
                stats = submissions.stats_for(account)
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            reply = {"role": role, "submissions": stats}
            if role == "admin":                        # file totals come from the administrator's drive folder
                connection = session_get(self.ticket(), "drive") or {}
                try:
                    reply["drive"] = SHARED_DRIVE.folder_stats(
                        connection.get("login", ""), connection.get("password", ""),
                        account.get("agency", ""), refresh="refresh" in parse_qs(url.query))
                except drive.DriveError as problem:
                    if problem.needs_connect:
                        session_set(self.ticket(), "drive", None)
                    reply["drive"] = {"needsConnect": problem.needs_connect, "error": str(problem)}
            return self.send_json(reply)

        if path == "/api/submissions":                # files waiting for / after approval
            user = self.require_user()
            if not user:
                return
            account = auth.get_user(user) or {}
            view = (parse_qs(url.query).get("view") or ["mine"])[0]
            try:
                if view == "review":
                    if account.get("role") not in ("admin", "data_owner"):
                        return self.send_error_json(403, "Data Owners and administrators only")
                    items = submissions.list_for_reviewer(account)
                else:
                    items = submissions.list_for_steward(user)
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            return self.send_json({"submissions": [submissions.public_view(i) for i in items]})

        found = re.fullmatch(r"/api/submissions/([0-9a-f]{12})/file", path)
        if found:                                     # the file of one submission
            user = self.require_user()
            if not user:
                return
            account = auth.get_user(user) or {}
            try:
                item = submissions.get(found.group(1))
            except auth.AccountError as problem:
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            if item["steward"] != user and not submissions.can_review(account, item):
                return self.send_error_json(403, "You can't open this file")
            stored = submissions.file_path(item["id"])
            if not os.path.isfile(stored):
                return self.send_error_json(404, "The file is missing")
            return self.send_stored_file(item["file_name"], stored)

        if path == "/api/download":                   # a file from the drive, passed on to the browser
            user = self.require_user()
            if not user:
                return
            ticket = self.ticket()
            connection = session_get(ticket, "drive") or {}
            account = auth.get_user(user) or {}
            agency = account.get("agency", "") if account.get("folder_code") else ""
            wanted = (parse_qs(url.query).get("file") or [""])[0]
            try:
                upstream = SHARED_DRIVE.open_file(wanted, connection.get("login", ""),
                                                  connection.get("password", ""), agency)
            except drive.DriveError as problem:
                if problem.needs_connect:
                    session_set(ticket, "drive", None)
                return self.send_error_json(problem.status, str(problem))
            with upstream:
                name = wanted.rstrip("/").rsplit("/", 1)[-1]
                plain = re.sub(r'[^A-Za-z0-9._ -]', "_", name) or "file"
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                length = upstream.headers.get("Content-Length", "")
                if length.isdigit():
                    self.send_header("Content-Length", length)
                self.send_header("Content-Disposition",
                                 f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name)}")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                try:
                    shutil.copyfileobj(upstream, self.wfile, 64 * 1024)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return

        if path == "/api/files":                      # what is in the shared drive folder
            user = self.require_user()
            if not user:
                return
            query = parse_qs(url.query)
            folder = (query.get("path") or [""])[0]
            refresh = "refresh" in query
            ticket = self.ticket()
            connection = session_get(ticket, "drive") or {}
            account = auth.get_user(user) or {}
            # people with an agency folder see their own agency's folder (e.g. /DEPED), others the default
            agency = account.get("agency", "") if account.get("folder_code") else ""
            try:
                listing = SHARED_DRIVE.list_folder(folder, refresh=refresh, username=connection.get("login", ""),
                                                   password=connection.get("password", ""), agency=agency)
            except drive.DriveError as problem:
                if problem.needs_connect:             # not connected yet, or the drive revoked it
                    session_set(ticket, "drive", None)
                    return self.send_json({"needsConnect": True, "message": str(problem),
                                           "path": "", "folders": [], "files": []})
                return self.send_json({"error": str(problem), "driveUrl": SHARED_DRIVE.share_url},
                                      problem.status)
            return self.send_json(dict(listing, driveUrl=SHARED_DRIVE.share_url))

        if path == "/api/admin/messages-status":      # administrators: how many messages are still unread
            admin = self.require_admin()
            if not admin:
                return
            try:
                return self.send_json({"unread": inbox.unread_count(admin)})
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))

        if path == "/api/admin/trash":                # administrators: deleted messages
            if not self.require_admin():
                return
            try:
                return self.send_json({"messages": inbox.list_trash()})
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))

        if path == "/api/admin/messages":             # administrators: messages from the Contact us form
            if not self.require_admin():
                return
            try:
                messages = inbox.list_messages()
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            return self.send_json({"messages": messages})

        if path == "/api/admin/accounts":             # administrators: everyone who has signed up
            if not self.require_admin():
                return
            try:
                accounts = auth.list_accounts()
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            return self.send_json({"accounts": accounts})
    
        if path == "/api/datasets":                   # approved & visualizable datasets
            if not self.require_user():
                return
            agency = (parse_qs(url.query).get("agency") or [""])[0] or None
            include_archived = "archived" in parse_qs(url.query) and auth.is_admin(self.current_user())
            return self.send_json({"datasets": dataset_store.list_datasets(agency=agency, include_archived=include_archived)})

        found = re.fullmatch(r"/api/datasets/([0-9a-f]{12})", path)
        if found:                                     # normalized JSON snapshot for one approved dataset
            if not self.require_user():
                return
            entry = dataset_store.get_dataset(found.group(1))
            if entry is None:
                return self.send_error_json(404, "Dataset not found")
            return self.send_json(entry)

        found = re.fullmatch(r"/api/submissions/([0-9a-f]{12})/preview", path)
        if found:                                     # pre-approval chart preview (steward or reviewer only)
            user = self.require_user()
            if not user:
                return
            try:
                account = auth.get_user(user) or {}
                item = submissions.get(found.group(1))
            except auth.AccountError as problem:
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            if item["steward"] != user and not submissions.can_review(account, item):
                return self.send_error_json(403, "You can't preview this file")
            stored = submissions.file_path(item["id"])
            if not os.path.isfile(stored):
                return self.send_error_json(404, "The file is missing")
            sheet = (parse_qs(url.query).get("sheet") or [None])[0]
            try:
                parsed = dataset_store.preview_submission(
                    item["id"], item.get("revision", 1), stored, item["file_name"], sheet=sheet
                )
            except datasets.DatasetError as problem:
                return self.send_error_json(422, str(problem))
            return self.send_json({"submission": submissions.public_view(item), "data": parsed})


        # Anything else is a page from the "public" folder.
        if path == "/":
            path = "/index.html"
        if path not in PUBLIC_PAGES and not self.current_user():
            return self.redirect("/login.html")       # not logged in: go to the login screen
        full = os.path.normpath(os.path.join(PUBLIC_DIR, path.lstrip("/")))
        if not full.startswith(PUBLIC_DIR + os.sep):   # stop "../" tricks
            return self.send_error_json(403, "Forbidden")
        self.send_file(full)

    # ---------- POST: log in and log out ----------
    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/api/login":
            address = self.client_address[0]
            if too_many_failures(address):
                return self.send_error_json(
                    429, f"Too many wrong attempts. Try again in {LOCKOUT_MINUTES} minutes.")
            data = self.read_json_body()
            if data is None:
                return self.send_error_json(400, "Bad request")
            try:
                username = auth.check_login(data.get("username", ""), data.get("password", ""))
            except auth.AccountError as problem:          # right password, but not approved (yet)
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            if username is None:
                record_failure(address)
                return self.send_error_json(401, "Wrong username or password")
            clear_failures(address)
            return self.send_logged_in(username)

        if path == "/api/signup":
            if not ALLOW_SIGNUP:
                return self.send_error_json(403, "Creating accounts is turned off")
            address = self.client_address[0]
            if too_many(RECENT_SIGNUPS, address, MAX_SIGNUPS, SIGNUP_WINDOW_MINUTES):
                return self.send_error_json(
                    429, f"Too many new accounts from this computer. Try again in {SIGNUP_WINDOW_MINUTES} minutes.")
            data = self.read_json_body()
            if data is None:
                return self.send_error_json(400, "Bad request")
            try:
                account = auth.create_account(data)
            except auth.AccountError as problem:
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            record(RECENT_SIGNUPS, address)      # only accounts that were really created count
            if account["status"] == "approved":  # only the very first account (the admin) gets in straight away
                return self.send_logged_in(account["username"], 201)
            return self.send_json({"pending": True, "username": account["username"]}, 201)

        if path == "/api/password":                   # change my password
            user = self.require_user()
            if not user:
                return
            bucket_key = "pw:" + user                 # stops guessing the current password
            if too_many_failures(bucket_key):
                return self.send_error_json(
                    429, f"Too many wrong attempts. Try again in {LOCKOUT_MINUTES} minutes.")
            data = self.read_json_body()
            if data is None:
                return self.send_error_json(400, "Bad request")
            try:
                auth.change_password(user, data.get("current_password"), data.get("new_password"))
            except auth.AccountError as problem:
                if problem.status == 403:
                    record_failure(bucket_key)
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            clear_failures(bucket_key)
            return self.send_json({"ok": True})

        if path == "/api/contact":                    # "Contact us" form
            user = self.require_user()
            if not user:
                return
            if too_many(RECENT_MESSAGES, user, MAX_MESSAGES, MESSAGE_WINDOW_MINUTES):
                return self.send_error_json(
                    429, f"You have sent several messages already. Try again in {MESSAGE_WINDOW_MINUTES} minutes.")
            data = self.read_json_body(max_bytes=20_000)
            if data is None:
                return self.send_error_json(400, "Bad request")
            try:
                account = auth.get_user(user)
                if account is None:
                    return self.send_error_json(401, "Please log in")
                inbox.save_message(account, data.get("subject"), data.get("message"))
            except auth.AccountError as problem:
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            record(RECENT_MESSAGES, user)
            return self.send_json({"ok": True}, 201)

        if path in ("/api/admin/messages/delete", "/api/admin/trash/restore", "/api/admin/trash/purge"):
            admin = self.require_admin()                  # administrators: move to / back from / out of the trash
            if not admin:
                return
            data = self.read_json_body()
            if data is None or not isinstance(data.get("id"), int) or not isinstance(data.get("key"), str):
                return self.send_error_json(400, "Bad request")
            try:
                if path.endswith("/delete"):
                    inbox.delete_message(admin, data["id"], data["key"])
                elif path.endswith("/restore"):
                    inbox.restore_message(data["id"], data["key"])
                else:
                    inbox.purge_message(data["id"], data["key"])
            except auth.AccountError as problem:
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            return self.send_json({"ok": True})

        if path == "/api/submissions/review":         # a Data Owner decides on a submitted file
            user = self.require_user()
            if not user:
                return
            account = auth.get_user(user) or {}
            data = self.read_json_body()
            if (data is None or not isinstance(data.get("id"), str) or not isinstance(data.get("action"), str)
                    or not isinstance(data.get("comment", ""), str)):
                return self.send_error_json(400, "Bad request")
            ticket = self.ticket()

            def publish(item, source):               # approving = putting the file into the agency's drive folder
                connection = session_get(ticket, "drive") or {}
                try:
                    return SHARED_DRIVE.upload_file(item["file_name"], source, connection.get("login", ""),
                                                    connection.get("password", ""), item["agency"])
                except drive.DriveError as problem:
                    if problem.needs_connect:
                        session_set(ticket, "drive", None)
                    raise auth.AccountError(str(problem), problem.status if problem.status >= 400 else 502)

            try:
                item = submissions.review(account, data["id"], data["action"], data.get("comment", ""), publish)
            except auth.AccountError as problem:
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))

            dataset_entry = None
            dataset_warning = ""
            if data["action"] == "approve":
                stored = submissions.file_path(item["id"])
                ext = os.path.splitext(item["file_name"])[1].lower()
                if ext in datasets.SUPPORTED_EXTENSIONS and os.path.isfile(stored):
                    try:
                        parsed = datasets.parse_file(stored, original_name=item["file_name"])
                        config = data.get("datasetConfig") if isinstance(data.get("datasetConfig"), dict) else {}
                        dataset_entry = dataset_store.save_dataset(item, parsed, user, config=config)
                    except datasets.DatasetError as problem:
                        dataset_warning = f"Published to Drive, but could not generate dashboard chart: {problem}"

            print(f"  '{user}' {data['action']} the file '{item['file_name']}' from {item['agency']}", file=sys.stderr)
            return self.send_json({
                "submission": submissions.public_view(item),
                "dataset": dataset_entry,
                "datasetWarning": dataset_warning,
            })


        if path == "/api/admin/messages/read":        # administrators: they have opened the Messages page
            admin = self.require_admin()
            if not admin:
                return
            try:
                inbox.mark_read(admin)
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            return self.send_json({"ok": True})

        if path == "/api/admin/accounts/update":      # administrators: edit someone's profile
            admin = self.require_admin()
            if not admin:
                return
            data = self.read_json_body()
            if data is None or not isinstance(data.get("username"), str):
                return self.send_error_json(400, "Bad request")
            try:
                updated = auth.update_profile(admin, data["username"], data)
            except auth.AccountError as problem:
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            changed_password = bool(data.get("password"))
            if changed_password:
                end_sessions_of(updated["username"], keep_ticket=self.ticket())
            print(f"  Admin '{admin}' edited the profile of '{updated['username']}'"
                  f"{' and set a new password' if changed_password else ''}", file=sys.stderr)
            return self.send_json({"account": updated, "passwordChanged": changed_password})

        if path == "/api/admin/review":               # administrators: approve or decline an account
            admin = self.require_admin()
            if not admin:
                return
            data = self.read_json_body()
            if data is None:
                return self.send_error_json(400, "Bad request")
            action = data.get("action")
            status = {"approve": "approved", "decline": "declined"}.get(action)
            username = data.get("username")
            if status is None or not isinstance(username, str):
                return self.send_error_json(400, "Bad request")
            if auth.normalize_username(username) == admin:
                return self.send_error_json(403, "You can't change your own account here.")
            try:
                updated = auth.set_status(username, status)
            except auth.AccountError as problem:
                return self.send_error_json(problem.status, str(problem))
            except auth.StorageError as problem:
                return self.send_error_json(503, str(problem))
            print(f"  Admin '{admin}' {action}d the account '{updated['username']}'", file=sys.stderr)
            return self.send_json({"account": updated})

        if path == "/api/drive/connect":              # step 1: get the drive's sign-in page
            if not self.require_user():
                return
            try:
                flow = SHARED_DRIVE.begin_connect()
            except drive.DriveError as problem:
                return self.send_error_json(problem.status, str(problem))
            session_set(self.ticket(), "flow", {"token": flow["token"], "endpoint": flow["endpoint"]})
            return self.send_json({"loginUrl": flow["loginUrl"]})

        if path == "/api/drive/poll":                 # step 2: has the person approved it yet?
            if not self.require_user():
                return
            ticket = self.ticket()
            flow = session_get(ticket, "flow")
            if not flow:
                return self.send_error_json(400, "Press the Connect button first.")
            try:
                login = SHARED_DRIVE.finish_connect(flow["token"], flow["endpoint"])
            except drive.DriveError as problem:
                return self.send_error_json(problem.status, str(problem))
            if login is None:
                return self.send_json({"connected": False})
            session_set(ticket, "drive", login)
            session_set(ticket, "flow", None)
            return self.send_json({"connected": True})
        
        if path == "/api/admin/datasets/status":
            if not self.require_admin():
                return
            data = self.read_json_body()
            if data is None or not isinstance(data.get("id"), str) or data.get("status") not in ("active", "archived"):
                return self.send_error_json(400, "Bad request")
            updated = dataset_store.set_status(data["id"], data["status"])
            if updated is None:
                return self.send_error_json(404, "Dataset not found")
            return self.send_json({"dataset": updated})

        if path == "/api/logout":
            ticket = self.ticket()
            if ticket:
                end_session(ticket)
            cookie = "session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
            return self.send_json({"ok": True}, headers=[("Set-Cookie", cookie)])

        self.send_error_json(404, "Not found")

    # ---------- PUT: a Data Steward submits a file for approval ----------

    def do_PUT(self):
        url = urlparse(self.path)
        if unquote(url.path) != "/api/submissions":
            return self.send_error_json(404, "Not found")
        user = self.require_user()
        if not user:
            return
        account = auth.get_user(user) or {}
        if account.get("role") != "data_steward":
            return self.send_error_json(403, "Only Data Stewards submit files for approval.")
        if not account.get("agency"):
            return self.send_error_json(400, "Your account has no agency.")

        query = parse_qs(url.query)
        name = submissions.clean_file_name((query.get("name") or [""])[0])
        if not name:
            return self.send_error_json(400, "That file name can't be used.")
        length_text = self.headers.get("Content-Length", "")
        if not length_text.isdigit():
            return self.send_error_json(411, "The file size is missing.")
        length = int(length_text)
        if length == 0:
            return self.send_error_json(400, "That file is empty.")
        if length > MAX_UPLOAD_MB * 1024 * 1024:
            return self.send_error_json(413, f"The file is too big (up to {MAX_UPLOAD_MB} MB).")

        os.makedirs(submissions.FILES_DIR, exist_ok=True)
        temp = os.path.join(submissions.FILES_DIR, ".upload-" + secrets.token_hex(8))
        try:
            received = 0
            with open(temp, "wb") as out:               # saved in pieces, so big files don't fill memory
                while received < length:
                    chunk = self.rfile.read(min(64 * 1024, length - received))
                    if not chunk:
                        break
                    out.write(chunk)
                    received += len(chunk)
            if received != length:
                return self.send_error_json(400, "The upload was interrupted. Please try again.")
            resubmit = (query.get("resubmit") or [""])[0]
            if resubmit:
                item = submissions.resubmit(account, resubmit, name, length, temp)
            else:
                item = submissions.create(account, name, length, temp)
        except auth.AccountError as problem:
            return self.send_error_json(problem.status, str(problem))
        except auth.StorageError as problem:
            return self.send_error_json(503, str(problem))
        except OSError as problem:
            return self.send_error_json(500, f"Could not save the file ({problem.strerror or problem})")
        finally:
            try:
                os.remove(temp)                          # only still there if something went wrong
            except OSError:
                pass
        return self.send_json({"submission": submissions.public_view(item)}, 201)

    def log_message(self, fmt, *args):
        sys.stderr.write("  " + fmt % args + "\n")


if __name__ == "__main__":
    try:
        account_count = len(auth.load_users())
    except auth.StorageError as problem:
        print(f"Problem with users.xlsx: {problem}")
        sys.exit(1)

    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(PROJECT_NAME)
    print(f"Running at http://localhost:{PORT}  (Ctrl+C to stop)")
    print(f"Accounts are stored in {auth.USERS_FILE}")
    if DASHBOARD_URL and not dashboard_url():
        print("Note: DASHBOARD_URL is ignored. It must be a plain link starting with https://")
    dashboard_blocked()          # start finding out (in the background) whether the dashboard can be framed
    if not auth.load_agencies():
        print("Note: agency.xlsx was not found (or has no 'Agency' / 'Folder Code' columns), so the "
              "Agency box on Create account will be plain text.")
    if not SHARED_DRIVE.valid:
        print("Note: DRIVE_URL is not a valid https://.../index.php/s/<code> link, so My files will be empty.")
    if account_count == 0:
        if ALLOW_SIGNUP:
            print("There are no accounts yet. Open the site and click 'Create account'.")
            print("The first account you create becomes the administrator.")
        else:
            print("There are no accounts yet. Create an administrator with:  python3 add_user.py --admin")
    elif not auth.admin_exists():
        print("Note: there is no administrator yet, so nobody can approve new accounts.")
        print("      Make an existing account one with:  python3 add_user.py --promote USERNAME")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
