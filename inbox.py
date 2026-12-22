"""
Messages sent from the "Contact us" page. They are saved in messages.xlsx,
one row per message, so an administrator can simply open the file in Excel.

Columns:  Date | Username | Name | Email | Subject | Message
"""

import hashlib
import json
import os
import re
import threading
from datetime import datetime

import xlsx_store
from auth import AccountError, StorageError

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MESSAGES_FILE = os.path.join(BASE_DIR, "messages.xlsx")
SEEN_FILE = os.path.join(BASE_DIR, "messages_seen.json")     # how many messages each administrator has read

HEADINGS = ["Date", "Username", "Name", "Email", "Subject", "Message"]
WIDTHS = [18, 16, 24, 30, 36, 80]
MAX_SUBJECT = 100
MAX_MESSAGE = 2000

LOCK = threading.Lock()
SEEN_LOCK = threading.Lock()
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")     # newlines and tabs are fine in a message


def _message_count():
    with LOCK:
        try:
            rows = xlsx_store.read_rows(MESSAGES_FILE)
        except FileNotFoundError:
            return 0
        except xlsx_store.XlsxError as problem:
            raise StorageError(f"{problem}. Fix or rename it and try again.") from problem
    return max(len(rows) - 1, 0)


def _load_seen():
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_seen(seen):
    temp = SEEN_FILE + ".tmp"
    try:
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(seen, f)
        os.replace(temp, SEEN_FILE)
    except OSError as problem:
        raise StorageError(f"Could not save which messages were read ({problem.strerror or problem})") from problem


def unread_count(username):
    """How many messages this administrator hasn't looked at yet."""
    total = _message_count()
    with SEEN_LOCK:
        seen = _load_seen().get(username, 0)
    seen = seen if isinstance(seen, int) and 0 <= seen <= total else total   # rows were deleted: start again
    return total - seen


def mark_read(username):
    """The administrator has opened the Messages page: everything so far counts as read."""
    total = _message_count()
    with SEEN_LOCK:
        seen = _load_seen()
        seen[username] = total
        _save_seen(seen)


KEYS = ["date", "username", "name", "email", "subject", "message"]
TRASH_FILE = os.path.join(BASE_DIR, "messages_trash.xlsx")       # deleted messages wait here
TRASH_HEADINGS = HEADINGS + ["Deleted On", "Deleted By"]
TRASH_WIDTHS = WIDTHS + [18, 24]


def _row_key(row):
    """A short fingerprint of a message, so a button can't act on the wrong one if the file changed."""
    return hashlib.sha1("\x1f".join(row[:6]).encode("utf-8")).hexdigest()[:12]


def _read(path):
    """The rows of one of the Excel files ([] if it doesn't exist yet)."""
    try:
        return xlsx_store.read_rows(path)
    except FileNotFoundError:
        return []
    except xlsx_store.XlsxError as problem:
        raise StorageError(f"{problem}. Fix or rename it and try again.") from problem


def _write(path, rows, widths, sheet_name):
    try:
        xlsx_store.write_rows(path, rows, widths=widths, sheet_name=sheet_name)
    except xlsx_store.XlsxError as problem:
        raise StorageError(f"{problem}. If {os.path.basename(path)} is open in Excel, close it and try again.") from problem


def _listing(rows, extra_keys=()):
    """Rows (after the heading row) -> dicts, newest first. Each gets an id (its position) and a key."""
    keys = KEYS + list(extra_keys)
    items = []
    for index, row in enumerate(rows[1:]):
        row = list(row) + [""] * (len(keys) - len(row))
        item = dict(zip(keys, row))
        item["id"], item["key"] = index, _row_key(row)
        items.append(item)
    items.reverse()
    items.sort(key=lambda item: item["date"], reverse=True)       # newest first; ties keep file order
    return items


def list_messages():
    """Every saved message, newest first (for the administrators' Messages page)."""
    with LOCK:
        return _listing(_read(MESSAGES_FILE))


def list_trash():
    """Deleted messages, newest first (for the Trash page)."""
    with LOCK:
        return _listing(_read(TRASH_FILE), ["deleted_on", "deleted_by"])


def _take(rows, index, key):
    """Remove and return one data row, after checking that it is the one the person clicked."""
    data = rows[1:]
    if not isinstance(index, int) or not 0 <= index < len(data):
        raise AccountError("That message no longer exists. Refresh the list.", 404)
    row = list(data[index]) + [""] * (8 - len(data[index]))
    if _row_key(row) != key:
        raise AccountError("The list has changed. Refresh it and try again.", 409)
    return row, [rows[0]] + data[:index] + data[index + 1:]


def _seen_after_removal(index):
    """A message was taken out of messages.xlsx: keep each administrator's read count right."""
    with SEEN_LOCK:
        seen = _load_seen()
        for name, count in list(seen.items()):
            if isinstance(count, int) and index < count:
                seen[name] = count - 1
        _save_seen(seen)


def delete_message(admin, index, key):
    """Move a message from messages.xlsx to the trash."""
    with LOCK:
        rows = _read(MESSAGES_FILE)
        if not rows:
            raise AccountError("That message no longer exists. Refresh the list.", 404)
        row, remaining = _take(rows, index, key)
        trash = _read(TRASH_FILE) or [TRASH_HEADINGS]
        trash.append(row[:6] + [datetime.now().strftime("%Y-%m-%d %H:%M"), admin])
        _write(TRASH_FILE, trash, TRASH_WIDTHS, "Trash")          # into the trash first, so nothing is lost
        _write(MESSAGES_FILE, remaining, WIDTHS, "Messages")
    _seen_after_removal(index)


def restore_message(index, key):
    """Move a message from the trash back to messages.xlsx."""
    with LOCK:
        trash = _read(TRASH_FILE)
        if not trash:
            raise AccountError("That message is no longer in the trash. Refresh the list.", 404)
        row, remaining = _take(trash, index, key)
        messages = _read(MESSAGES_FILE) or [HEADINGS]
        messages.append(row[:6])
        _write(MESSAGES_FILE, messages, WIDTHS, "Messages")
        _write(TRASH_FILE, remaining, TRASH_WIDTHS, "Trash")


def purge_message(index, key):
    """Delete a message from the trash for good."""
    with LOCK:
        trash = _read(TRASH_FILE)
        if not trash:
            raise AccountError("That message is no longer in the trash. Refresh the list.", 404)
        _, remaining = _take(trash, index, key)
        _write(TRASH_FILE, remaining, TRASH_WIDTHS, "Trash")


def save_message(user, subject, message):
    """Add one message to messages.xlsx. `user` is the sender's record from users.xlsx."""
    if not isinstance(subject, str) or not isinstance(message, str):
        raise AccountError("Please fill in both the subject and the message.")
    subject, message = subject.strip(), message.strip()
    if not subject or not message:
        raise AccountError("Please fill in both the subject and the message.")
    if len(subject) > MAX_SUBJECT:
        raise AccountError(f"The subject is too long (up to {MAX_SUBJECT} characters).")
    if len(message) > MAX_MESSAGE:
        raise AccountError(f"The message is too long (up to {MAX_MESSAGE} characters).")
    if CONTROL_CHARACTERS.search(subject) or "\n" in subject or CONTROL_CHARACTERS.search(message):
        raise AccountError("The message contains characters that can't be saved.")

    name = f"{user['first_name']} {user['last_name']}".strip()
    row = [datetime.now().strftime("%Y-%m-%d %H:%M"), user["username"], name,
           user["email"], subject, message]

    with LOCK:
        try:
            rows = xlsx_store.read_rows(MESSAGES_FILE)
        except FileNotFoundError:
            rows = [HEADINGS]
        except xlsx_store.XlsxError as problem:
            raise StorageError(f"{problem}. Fix or rename it and try again.") from problem
        rows.append(row)
        try:
            xlsx_store.write_rows(MESSAGES_FILE, rows, widths=WIDTHS, sheet_name="Messages")
        except xlsx_store.XlsxError as problem:
            raise StorageError(f"{problem}. If messages.xlsx is open in Excel, close it and try again.") from problem
