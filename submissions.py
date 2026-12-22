"""
Files that Data Stewards submit for approval.

A Data Steward uploads a file in CLDHIS. It waits here until a Data Owner of the SAME agency
(or an administrator) decides:

    Approve             the file is published to the agency's folder in the PSA drive
    Return for revision the Data Steward sees the comment and uploads a corrected file
    Reject              final; the Data Steward sees the reason

Where things are kept:
    submissions.xlsx        one row per submission (who, which file, status, comments...)
    submissions/<id>/file   the uploaded file itself (the original name is kept in the sheet)

Columns:  ID | Submitted On | Steward | Steward Name | Steward Email | Position | Agency |
          File Name | Size | Status | Reviewer | Reviewed On | Comment | Revision | Published As
Status is one of: pending, approved, returned, rejected.
"""

import os
import re
import secrets
import threading
from datetime import datetime

import xlsx_store
from auth import AccountError, StorageError

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SUBMISSIONS_FILE = os.path.join(BASE_DIR, "submissions.xlsx")
FILES_DIR = os.path.join(BASE_DIR, "submissions")

KEYS = ["id", "submitted_on", "steward", "steward_name", "steward_email", "position", "agency",
        "file_name", "size", "status", "reviewer", "reviewed_on", "comment", "revision", "published_as"]
HEADINGS = ["ID", "Submitted On", "Steward", "Steward Name", "Steward Email", "Position", "Agency",
            "File Name", "Size", "Status", "Reviewer", "Reviewed On", "Comment", "Revision", "Published As"]
WIDTHS = [14, 18, 28, 24, 28, 22, 14, 40, 12, 12, 28, 18, 60, 10, 40]
STATUSES = ("pending", "approved", "returned", "rejected")
MAX_COMMENT = 1000
MAX_NAME = 150

LOCK = threading.RLock()
_ID_PATTERN = re.compile(r"^[0-9a-f]{12}$")
_BAD_NAME_CHARS = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')


def clean_file_name(name):
    """'C:\\docs\\Report: Q3.pdf' -> 'Report_ Q3.pdf'. Returns None if nothing usable is left."""
    name = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _BAD_NAME_CHARS.sub("_", name).strip(" .")
    if not name or len(name) > MAX_NAME:
        return None
    return name


def file_path(submission_id):
    """Where the file of a submission is kept on disk (the id is checked, so no path tricks)."""
    if not _ID_PATTERN.match(str(submission_id)):
        raise AccountError("That submission does not exist.", 404)
    return os.path.join(FILES_DIR, submission_id, "file")


# ---------- reading and writing submissions.xlsx ----------

def _read():
    try:
        rows = xlsx_store.read_rows(SUBMISSIONS_FILE)
    except FileNotFoundError:
        return []
    except xlsx_store.XlsxError as problem:
        raise StorageError(f"{problem}. Fix or rename it and try again.") from problem
    items = []
    for row in rows[1:]:
        row = list(row) + [""] * (len(KEYS) - len(row))
        item = dict(zip(KEYS, row))
        if item["id"]:
            items.append(item)
    return items


def _write(items):
    rows = [HEADINGS] + [[item[key] for key in KEYS] for item in items]
    try:
        xlsx_store.write_rows(SUBMISSIONS_FILE, rows, widths=WIDTHS, sheet_name="Submissions")
    except xlsx_store.XlsxError as problem:
        raise StorageError(f"{problem}. If submissions.xlsx is open in Excel, close it and try again.") from problem


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _store_file(submission_id, temp_path):
    folder = os.path.join(FILES_DIR, submission_id)
    os.makedirs(folder, exist_ok=True)
    try:
        os.replace(temp_path, os.path.join(folder, "file"))
    except OSError as problem:
        raise StorageError(f"Could not save the file ({problem.strerror or problem})") from problem


# ---------- what the website asks for ----------

def list_for_steward(username):
    """A Data Steward's own submissions, newest first."""
    with LOCK:
        items = [i for i in _read() if i["steward"] == username]
    return sorted(items, key=lambda i: i["submitted_on"], reverse=True)


def list_for_reviewer(account):
    """What a reviewer may see: everything from their agency (an administrator sees all agencies).
    Waiting ones first, then the rest, newest first."""
    with LOCK:
        items = _read()
    if account["role"] != "admin":
        items = [i for i in items if i["agency"].lower() == account["agency"].lower()]
    items.sort(key=lambda i: i["submitted_on"], reverse=True)
    items.sort(key=lambda i: i["status"] != "pending")          # pending first (stable)
    return items


def get(submission_id):
    file_path(submission_id)                                    # validates the id
    with LOCK:
        for item in _read():
            if item["id"] == submission_id:
                return item
    raise AccountError("That submission does not exist.", 404)


def can_review(account, submission):
    """An administrator, or a Data Owner of the submission's own agency."""
    if not account or account.get("status") != "approved":
        return False
    if account["role"] == "admin":
        return True
    return (account["role"] == "data_owner"
            and account["agency"].strip().lower() == submission["agency"].strip().lower())


def create(steward, file_name, size, temp_path):
    """Save a new submission from a Data Steward. temp_path is the uploaded file waiting on disk."""
    submission_id = secrets.token_hex(6)
    item = {
        "id": submission_id, "submitted_on": _now(), "steward": steward["username"],
        "steward_name": f"{steward['first_name']} {steward['last_name']}".strip(),
        "steward_email": steward["email"], "position": steward["position"], "agency": steward["agency"],
        "file_name": file_name, "size": str(size), "status": "pending", "reviewer": "",
        "reviewed_on": "", "comment": "", "revision": "1", "published_as": "",
    }
    with LOCK:
        items = _read()
        _store_file(submission_id, temp_path)
        items.append(item)
        _write(items)
    return item


def resubmit(steward, submission_id, file_name, size, temp_path):
    """A Data Steward sends a corrected file for a submission that was returned for revision."""
    file_path(submission_id)
    with LOCK:
        items = _read()
        item = next((i for i in items if i["id"] == submission_id), None)
        if item is None or item["steward"] != steward["username"]:
            raise AccountError("That submission does not exist.", 404)
        if item["status"] != "returned":
            raise AccountError("Only a submission that was returned for revision can be replaced.", 409)
        _store_file(submission_id, temp_path)
        item.update(file_name=file_name, size=str(size), status="pending", submitted_on=_now(),
                    revision=str(int(item["revision"] or 1) + 1))
        _write(items)
    return item


def _clean_comment(comment):
    comment = str(comment or "").strip()
    if len(comment) > MAX_COMMENT:
        raise AccountError(f"The comment is too long (up to {MAX_COMMENT} characters).")
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", comment)


def review(reviewer, submission_id, action, comment, publish=None):
    """Record a decision. action: 'approve', 'return' or 'reject'.
    For 'approve', publish(item, path_on_disk) is called first and must return the name the file
    was saved under in the drive; if it raises, nothing is changed."""
    comment = _clean_comment(comment)
    if action in ("return", "reject") and not comment:
        raise AccountError("Please write a comment so the Data Steward knows why.")
    if action not in ("approve", "return", "reject"):
        raise AccountError("Unknown action.")
    file_path(submission_id)
    with LOCK:
        items = _read()
        item = next((i for i in items if i["id"] == submission_id), None)
        if item is None:
            raise AccountError("That submission does not exist.", 404)
        if not can_review(reviewer, item):
            raise AccountError("Only a Data Owner of the same agency can review this file.", 403)
        if item["status"] != "pending":
            raise AccountError("This submission was already reviewed. Refresh the list.", 409)
        published = ""
        if action == "approve":
            published = publish(item, os.path.join(FILES_DIR, submission_id, "file"))
        item.update(status={"approve": "approved", "return": "returned", "reject": "rejected"}[action],
                    reviewer=reviewer["username"], reviewed_on=_now(), comment=comment,
                    published_as=published)
        _write(items)
    return item


def stats_for(account):
    """Numbers for the dashboard of a Data Owner (their agency) or an administrator (every agency)."""
    items = list_for_reviewer(account)
    waiting_for_resubmission = sum(i["status"] == "returned" for i in items)
    earlier_returns = sum(max(int(i["revision"] or 1) - 1, 0) for i in items)    # returned, then sent again
    return {
        "submitted": len(items),
        "returned": earlier_returns + waiting_for_resubmission,                  # every time a file was returned
        "rejected": sum(i["status"] == "rejected" for i in items),
        "awaitingResubmission": waiting_for_resubmission,                        # returned and not yet sent again
    }


def public_view(item):
    """What is sent to the browser."""
    shown = dict(item)
    shown["size"] = int(item["size"]) if str(item["size"]).isdigit() else 0
    return shown
