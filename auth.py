"""
Accounts and passwords, stored in an Excel file (users.xlsx).

The sheet has these columns:

    First Name | Last Name | Email | Contact Number | Agency | Folder Code | Position | Username | Password | Role | Status

Agency is chosen from agency.xlsx (columns "Agency" and "Folder Code"), and the agency's
Folder Code is saved with the account.

Role is "admin" (Administrator), "data_owner" (Data Owner) or "data_steward" (Data Steward).
Status is "pending", "approved" or "declined":
  - New sign-ups start as "pending" and cannot log in until an admin approves them
    (inside the website, on the "Account requests" page).
  - The very first account ever created becomes an approved admin.
  - Rows without a Role or Status (older files, or rows typed by hand in Excel)
    are treated as an approved Data Steward. To change someone's role by hand, type
    Administrator, Data Owner or Data Steward in their Role cell.

About the Password column: we never keep a person's real password in the file.
We keep a "hash", a scrambled version that can't be turned back into the
password (it looks like  pbkdf2$200000$ab12...$cd34... ). Each one also has a
random "salt" so two people with the same password get different scrambles.

You CAN add a person by hand in Excel: type a normal password in the Password
cell and save. The next time the site reads the file it scrambles that
password for you and rewrites the cell. The same trick resets a forgotten
password: just type a new one over the scrambled text.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading

import xlsx_store

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.path.join(BASE_DIR, "users.xlsx")
AGENCIES_FILE = os.path.join(BASE_DIR, "agency.xlsx")      # the list for the Agency drop-down
OLD_USERS_FILE = os.path.join(BASE_DIR, "users.json")     # from the earlier version of this project

# The columns, in order: (key used in the code, heading shown in Excel, width)
COLUMNS = [
    ("first_name", "First Name", 18),
    ("last_name", "Last Name", 18),
    ("email", "Email", 30),
    ("phone", "Contact Number", 20),
    ("agency", "Agency", 30),
    ("folder_code", "Folder Code", 14),
    ("position", "Position", 26),
    ("username", "Username", 18),
    ("password", "Password", 64),
    ("role", "Role", 10),
    ("status", "Status", 12),
]
KEYS = [key for key, _, _ in COLUMNS]

ITERATIONS = 200_000        # more = slower to crack (and slightly slower to log in)
HASH_PREFIX = "pbkdf2$"
ROLES = ("admin", "data_owner", "data_steward")
ROLE_LABELS = {"admin": "Administrator", "data_owner": "Data Owner", "data_steward": "Data Steward"}


def normalize_role(text):
    """'Data Owner', 'data_owners', 'ADMINISTRATOR' ... -> 'data_owner' / 'admin' / ... (None if unknown).
    The older role 'user' counts as a Data Steward."""
    key = re.sub(r"[^a-z]", "", str(text).lower())
    return {"admin": "admin", "administrator": "admin", "administrators": "admin",
            "dataowner": "data_owner", "dataowners": "data_owner",
            "datasteward": "data_steward", "datastewards": "data_steward",
            "user": "data_steward"}.get(key)
STATUSES = ("pending", "approved", "declined")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256
# A login name is an email address (new accounts) or a short name like "admin" (older accounts).
# (a second account on the same email gets "#2" added to its login name, so up to 123 characters)
USERNAME_PATTERN = re.compile(r"^[a-z0-9._%+@#'-]{3,123}$")
MAX_ACCOUNTS_PER_EMAIL = 2
MAX_ACCOUNTS_PER_PHONE = 2
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_PATTERN = re.compile(r"^[0-9+()\-.\s]{7,20}$")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")

LOCK = threading.RLock()     # so two requests never write the file at the same moment


class AccountError(Exception):
    """Something is wrong with what the person typed (shown to them)."""
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class StorageError(Exception):
    """users.xlsx could not be read or saved (for example: it is open in Excel)."""


# ---------- Passwords ----------

def _hash(password, salt, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)


def make_password_field(password):
    """'hunter2hunter2' -> 'pbkdf2$200000$<salt>$<hash>'"""
    salt = secrets.token_bytes(16)
    return f"{HASH_PREFIX}{ITERATIONS}${salt.hex()}${_hash(password, salt, ITERATIONS).hex()}"


def password_matches(password, field):
    try:
        _, iterations, salt, expected = field.split("$")
        actual = _hash(password, bytes.fromhex(salt), int(iterations))
        return hmac.compare_digest(actual, bytes.fromhex(expected))
    except ValueError:                  # the cell isn't a valid scrambled password
        return False


# ---------- Reading and writing users.xlsx ----------

def normalize_username(username):
    """'  Alice ' -> 'alice'  (usernames are not case sensitive)"""
    return str(username).strip().lower()


def _stamp():
    """A fingerprint of the file, so we only re-read it when it changes."""
    try:
        info = os.stat(USERS_FILE)
        return (info.st_mtime_ns, info.st_size)
    except FileNotFoundError:
        return None


_cache = {"stamp": None, "users": {}}
_agency_cache = {"stamp": None, "list": []}
ADMIN_AGENCY = ("Administrator", "32903")       # always offered (if agency.xlsx has an agency list)


def load_agencies():
    """The agencies from agency.xlsx as [(name, folder_code), ...] (empty if the file is missing).
    The file needs the headings "Agency" and "Folder Code"."""
    with LOCK:
        try:
            info = os.stat(AGENCIES_FILE)
        except FileNotFoundError:
            return []
        stamp = (info.st_mtime_ns, info.st_size)
        if stamp == _agency_cache["stamp"]:
            return _agency_cache["list"]
        try:
            rows = xlsx_store.read_rows(AGENCIES_FILE)
        except xlsx_store.XlsxError as problem:
            print(f"  Warning: agency.xlsx could not be read: {problem}", file=sys.stderr)
            return []
        headings = [re.sub(r"[^a-z]", "", h.lower()) for h in rows[0]] if rows else []
        if "agency" not in headings:
            print("  Warning: agency.xlsx needs the headings 'Agency' and 'Folder Code' in its first row.",
                  file=sys.stderr)
            return []
        name_at = headings.index("agency")
        code_at = headings.index("foldercode") if "foldercode" in headings else None
        agencies, seen = [], set()
        for row in rows[1:]:
            name = row[name_at].strip() if name_at < len(row) else ""
            code = row[code_at].strip() if code_at is not None and code_at < len(row) else ""
            if name and name.lower() not in seen:
                seen.add(name.lower())
                agencies.append((name, code))
        if agencies and not any(name.lower() == ADMIN_AGENCY[0].lower() for name, _ in agencies):
            agencies.append(ADMIN_AGENCY)               # accounts of the administrators' own agency
        _agency_cache.update(stamp=stamp, list=agencies)
        return agencies


def find_agency(name):
    """(name, folder_code) for an agency typed in any capitalisation, or None."""
    wanted = str(name).strip().lower()
    return next((a for a in load_agencies() if a[0].lower() == wanted), None)


def _heading_key(text):
    """'First Name', 'first_name', 'FIRSTNAME' all become 'firstname'."""
    return re.sub(r"[^a-z]", "", text.lower())


def _read_file():
    """Read users.xlsx. Returns (users, needs_rewrite)."""
    try:
        rows = xlsx_store.read_rows(USERS_FILE)
    except xlsx_store.XlsxError as problem:
        raise StorageError(f"{problem}. Fix or rename it and try again.") from problem

    if not rows:
        return {}, False

    # Match columns by their heading, so it doesn't matter if someone reorders them.
    wanted = {_heading_key(heading): key for key, heading, _ in COLUMNS}
    wanted["contactnumber"] = "phone"
    wanted.update({"phonenumber": "phone", "phone": "phone", "mobile": "phone"})
    column_of = {}
    for index, heading in enumerate(rows[0]):
        key = wanted.get(_heading_key(heading))
        if key and key not in column_of:
            column_of[key] = index
    if "username" not in column_of or "password" not in column_of:
        raise StorageError("users.xlsx needs at least the columns 'Username' and 'Password' "
                           "in its first row.")

    users, needs_rewrite = {}, False
    for line_number, row in enumerate(rows[1:], start=2):
        def cell(key):
            index = column_of.get(key)
            return row[index].strip() if index is not None and index < len(row) else ""

        record = {key: cell(key) for key in KEYS}
        if not any(record.values()):
            continue                                    # empty row
        username = normalize_username(record["username"])
        if not USERNAME_PATTERN.match(username):
            print(f"  Warning: users.xlsx row {line_number} skipped: username must be an "
                  f"email address or 3-32 letters, numbers, _ or -", file=sys.stderr)
            continue
        if username in users or not record["password"]:
            if username in users:
                print(f"  Warning: users.xlsx row {line_number} skipped: "
                      f"'{username}' is listed twice", file=sys.stderr)
            continue
        raw_username = row[column_of["username"]]
        record["username"] = username
        role = normalize_role(record["role"])
        status = record["status"].strip().lower()
        if role is None:
            role = "data_steward"
        if status not in STATUSES:
            status = "approved"             # older rows and hand-typed rows count as approved
        if (role, status) != (record["role"], record["status"]):
            needs_rewrite = True
        record["role"], record["status"] = role, status
        match = find_agency(record["agency"])
        if match and not record["folder_code"]:
            record["folder_code"] = match[1]            # fill in the folder code for older accounts
            needs_rewrite = True
        if not record["password"].startswith(HASH_PREFIX):
            # A plain password typed by hand in Excel: scramble it now.
            record["password"] = make_password_field(record["password"])
            needs_rewrite = True
        elif username != raw_username:
            needs_rewrite = True                        # tidy 'Alice ' into 'alice'
        users[username] = record
    return users, needs_rewrite


def save_users(users):
    rows = [[heading for _, heading, _ in COLUMNS]]
    rows += [[user[key] for key in KEYS] for user in users.values()]
    try:
        xlsx_store.write_rows(USERS_FILE, rows, widths=[w for _, _, w in COLUMNS])
    except xlsx_store.XlsxError as problem:
        raise StorageError(f"{problem}. If users.xlsx is open in Excel, close it and try again.") from problem
    _cache["stamp"] = None                              # force a fresh read next time


def _import_old_users():
    """Version 1 kept accounts in users.json. Bring them over once."""
    try:
        with open(OLD_USERS_FILE, "r", encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        return {}
    users = {}
    for name, info in old.items():
        try:
            field = f"{HASH_PREFIX}{info['iterations']}${info['salt']}${info['hash']}"
        except (KeyError, TypeError):
            continue
        users[name] = {"first_name": "", "last_name": "", "email": "", "phone": "",
                       "agency": "", "folder_code": "", "position": "", "username": name, "password": field,
                       "role": "data_steward", "status": "approved"}
    if users:
        save_users(users)
        os.replace(OLD_USERS_FILE, OLD_USERS_FILE + ".imported")
        print(f"  Moved {len(users)} account(s) from users.json into users.xlsx "
              f"(their names and emails are blank; fill them in Excel if you like).")
    return users


def load_users():
    """All accounts, as {username: record}. Don't change the result; use create_account."""
    with LOCK:
        stamp = _stamp()
        if stamp is None:
            return _import_old_users() if os.path.exists(OLD_USERS_FILE) else {}
        if stamp == _cache["stamp"]:
            return _cache["users"]

        users, needs_rewrite = _read_file()
        if needs_rewrite:
            try:
                save_users(users)
                stamp = _stamp()
            except StorageError:
                pass            # still works for now; we'll try to tidy the file next time
        _cache.update(stamp=stamp, users=users)
        return users


# ---------- What the server uses ----------

def get_user(username):
    return load_users().get(normalize_username(username))


# Used so that "unknown user" takes as long as "wrong password".
_DUMMY_FIELD = make_password_field("dummy")


def check_login(username, password):
    """Return the username if the login is correct, otherwise None.
    Raises AccountError (403) if the password is right but the account has not been
    approved yet (or was declined). We only say so after the password is correct,
    so strangers can't use this to find out which usernames exist."""
    password = str(password)
    user = get_user(username)
    if user is None or len(password) > MAX_PASSWORD_LENGTH:
        password_matches("dummy", _DUMMY_FIELD)         # waste the same amount of time
        return None
    if not password_matches(password, user["password"]):
        return None
    if user["status"] == "pending":
        raise AccountError("Your account is waiting for approval by an administrator. "
                           "You will be able to log in once it is approved.", 403)
    if user["status"] == "declined":
        raise AccountError("Your account request was declined. "
                           "Please contact an administrator.", 403)
    return user["username"]


def is_admin(username):
    user = get_user(username)
    return bool(user and user["role"] == "admin" and user["status"] == "approved")


def public_view(user):
    """A user's details without the password (safe to send to an admin's browser)."""
    return {key: user[key] for key in KEYS if key != "password"}


def list_accounts():
    """Every account (no passwords), for the admin's "Account requests" page."""
    return [public_view(u) for u in load_users().values()]


def set_status(username, status):
    """Approve or decline an account. Returns the updated record (no password)."""
    if status not in ("approved", "declined"):
        raise AccountError("Unknown action.")
    with LOCK:
        users = dict(load_users())
        user = users.get(normalize_username(username))
        if user is None:
            raise AccountError("That account no longer exists.", 404)
        if user["role"] == "admin" and user["status"] == "approved":
            raise AccountError("An approved administrator can't be declined here.", 403)
        users[user["username"]] = dict(user, status=status)
        save_users(users)
        return public_view(users[user["username"]])


def set_role(username, role):
    """Used by add_user.py --promote. Also approves the account."""
    if role not in ROLES:
        raise AccountError("Unknown role.")
    with LOCK:
        users = dict(load_users())
        user = users.get(normalize_username(username))
        if user is None:
            raise AccountError("There is no account with that username.", 404)
        users[user["username"]] = dict(user, role=role, status="approved")
        save_users(users)
        return public_view(users[user["username"]])


def admin_exists():
    return any(u["role"] == "admin" and u["status"] == "approved" for u in load_users().values())


def _text(fields, key, label, max_length):
    value = fields.get(key, "")
    if not isinstance(value, str):
        raise AccountError(f"{label} is required.")
    value = value.strip()
    if not value:
        raise AccountError(f"{label} is required.")
    if len(value) > max_length or CONTROL_CHARACTERS.search(value):
        raise AccountError(f"{label} is not valid.")
    return value


def change_password(username, current_password, new_password):
    """Let a logged-in person set a new password (they must know the current one).
    Raises AccountError (status 403 = wrong current password) or StorageError."""
    if not isinstance(new_password, str) or not MIN_PASSWORD_LENGTH <= len(new_password) <= MAX_PASSWORD_LENGTH:
        raise AccountError(f"The new password must be at least {MIN_PASSWORD_LENGTH} characters.")
    with LOCK:
        users = dict(load_users())
        user = users.get(normalize_username(username))
        if (user is None or not isinstance(current_password, str)
                or len(current_password) > MAX_PASSWORD_LENGTH
                or not password_matches(current_password, user["password"])):
            raise AccountError("Your current password is not correct.", 403)
        users[user["username"]] = dict(user, password=make_password_field(new_password))
        save_users(users)


def _phone_key(phone):
    """'+63 917 123 4567' and '0917-123-4567' are the same number: compare the last 10 digits."""
    digits = re.sub(r"\D", "", phone)
    return digits[-10:] if len(digits) >= 10 else digits


def update_profile(actor, username, fields):
    """An administrator edits another person's details: name, email, contact number, agency, position
    and role, and can set a new password (for someone who forgot theirs). The login name does not change.
    Raises AccountError (a problem with the details) or StorageError (file problem)."""
    first = _text(fields, "first_name", "First name", 50)
    last = _text(fields, "last_name", "Last name", 50)
    email = _text(fields, "email", "Email", 120)
    if not EMAIL_PATTERN.match(email) or "#" in email:
        raise AccountError("Please enter a valid email address.")
    phone = _text(fields, "phone", "Contact number", 20)
    if not PHONE_PATTERN.match(phone) or sum(c.isdigit() for c in phone) < 7:
        raise AccountError("Please enter a valid contact number (digits, spaces, + - ( ) only).")
    agency = _text(fields, "agency", "Agency", 120)
    folder_code = None                                  # None = keep what the account has
    if load_agencies():
        match = find_agency(agency)
        if match is None:
            raise AccountError("Please choose the agency from the list.")
        agency, folder_code = match
    position = _text(fields, "position", "Position", 80)
    role = normalize_role(fields.get("role", ""))
    if role not in ROLES:
        raise AccountError("Please choose a role.")
    new_password = fields.get("password") or ""         # empty = keep the current password
    if new_password and (not isinstance(new_password, str)
                         or not MIN_PASSWORD_LENGTH <= len(new_password) <= MAX_PASSWORD_LENGTH):
        raise AccountError(f"The new password must be at least {MIN_PASSWORD_LENGTH} characters.")

    with LOCK:
        users = dict(load_users())
        user = users.get(normalize_username(username))
        if user is None:
            raise AccountError("That account no longer exists.", 404)
        others = [u for u in users.values() if u["username"] != user["username"]]
        if user["username"] == actor and role != user["role"]:
            raise AccountError("You can't change your own role.", 403)
        if (user["role"] == "admin" and role != "admin"
                and not any(u["role"] == "admin" and u["status"] == "approved" for u in others)):
            raise AccountError("There must be at least one administrator.", 403)
        if sum(u["email"].lower() == email.lower() for u in others) >= MAX_ACCOUNTS_PER_EMAIL:
            raise AccountError("Email already in use.", 409)
        if sum(_phone_key(u["phone"]) == _phone_key(phone) for u in others) >= MAX_ACCOUNTS_PER_PHONE:
            raise AccountError("Mobile number already in use.", 409)
        if folder_code is None:
            folder_code = user["folder_code"] if agency.lower() == user["agency"].lower() else ""
        users[user["username"]] = dict(user, first_name=first, last_name=last, email=email, phone=phone,
                                       agency=agency, folder_code=folder_code, position=position, role=role,
                                       password=make_password_field(new_password) if new_password else user["password"])
        save_users(users)
        return public_view(users[user["username"]])


def create_account(fields, role=None, status="pending"):
    """Check the details and add a new row to users.xlsx. Returns the new record.
    New accounts are "pending" until an admin approves them. The one exception is the
    very first account in an empty system, which becomes the approved admin.
    The role is the one chosen on the sign-up form (fields["role"]); an administrator confirms it
    when approving the account. add_user.py can pass role and status itself.
    Raises AccountError (a problem with the details) or StorageError (file problem)."""
    first = _text(fields, "first_name", "First name", 50)
    last = _text(fields, "last_name", "Last name", 50)

    email = _text(fields, "email", "Email", 120)
    if not EMAIL_PATTERN.match(email) or "#" in email:
        raise AccountError("Please enter a valid email address.")

    phone = _text(fields, "phone", "Contact number", 20)
    if not PHONE_PATTERN.match(phone) or sum(c.isdigit() for c in phone) < 7:
        raise AccountError("Please enter a valid contact number (digits, spaces, + - ( ) only).")

    agency = _text(fields, "agency", "Agency", 120)
    folder_code = ""
    if load_agencies():                                 # the agency must be one from agency.xlsx
        match = find_agency(agency)
        if match is None:
            raise AccountError("Please choose your agency from the list.")
        agency, folder_code = match
    position = _text(fields, "position", "Position", 80)

    username = normalize_username(email)                # the email address is the login name
    if not USERNAME_PATTERN.match(username):
        raise AccountError("Please enter a valid email address.")

    password = fields.get("password", "")
    if not isinstance(password, str) or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise AccountError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")

    role = role or normalize_role(fields.get("role", ""))
    if role not in ROLES:
        raise AccountError("Please choose a role.")

    with LOCK:
        users = dict(load_users())
        # An email address or a mobile number can be used for at most two accounts
        if sum(u["email"].lower() == email.lower() for u in users.values()) >= MAX_ACCOUNTS_PER_EMAIL:
            raise AccountError("Email already in use.", 409)
        if sum(_phone_key(u["phone"]) == _phone_key(phone) for u in users.values()) >= MAX_ACCOUNTS_PER_PHONE:
            raise AccountError("Mobile number already in use.", 409)
        # The login name is the email. A second account on the same email logs in as "email#2".
        login, number = username, 1
        while login in users:
            number += 1
            login = f"{username}#{number}"
        username = login
        if not users:
            role, status = "admin", "approved"          # the first account runs the system
        record = {"first_name": first, "last_name": last, "email": email, "phone": phone,
                  "agency": agency, "folder_code": folder_code, "position": position,
                  "username": username, "password": make_password_field(password),
                  "role": role, "status": status}
        users[username] = record
        save_users(users)
    return record
