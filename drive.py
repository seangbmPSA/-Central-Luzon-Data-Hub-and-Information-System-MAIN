"""
The shared PSA drive (a Nextcloud / ownCloud "share link").

CLDHIS does not store files itself any more. Uploading happens on the drive's own
website, and the "My files" page lists whatever is in the shared folder.

How the listing works:
  A share link such as  https://drive.psa.gov.ph/index.php/s/<token>  can also be read
  with WebDAV, the standard "list the files in this folder" protocol. The username is
  the token at the end of the link, and the password is the share's password (empty if
  the link has none). This server asks the drive for a folder listing with a PROPFIND
  request and turns the answer into plain Python lists.

IMPORTANT: that request is made by THIS SERVER, not by the visitor's browser. So the
computer running server.py must be connected to the PSA VPN. If it is not, "My files"
shows a clear message instead of a list.

Uses only Python's built-in modules.
"""

import base64
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse
from xml.etree import ElementTree

CACHE_SECONDS = 30
STATS_CACHE_SECONDS = 300

# Agencies whose drive folder is not simply "/<agency name>".
# The Administrator agency works from the publication folder (folder code 32903):
#   https://drive.psa.gov.ph/index.php/apps/files/files/32903?dir=/CLDHIS - R3/00_Final Data (for publication)
SPECIAL_FOLDERS = {"administrator": "CLDHIS - R3/00_Final Data (for publication)"}

# ---- "My files" source: a folder in the PSA Files app --------------------------------
# This is the address you see in the browser when you open the folder in the drive.
# It is NOT a public share link, so reading it needs a drive login. CLDHIS uses the
# the drive's own "sign in and approve access" page (Nextcloud "Login flow"), so the drive
# can ask for the one-time code (OTP) itself:
#   - On My files, the person presses "Connect to the PSA drive", signs in on the drive
#     page that opens (username, password, OTP) and approves access.
#   - The drive then gives CLDHIS an "app password" for that person. CLDHIS keeps it only
#     in the server's memory for the length of that CLDHIS login (never in a file), and
#     the person can see and revoke it in the drive under Settings > Security.
#   - CLDHIS never sees or stores the person's real drive password or OTP.
# Leave FILES_URL empty ("") to go back to listing the public share link from server.py.
FILES_URL = "https://drive.psa.gov.ph/index.php/apps/files/files/32925?dir=/PSA"


class DriveError(Exception):
    """The drive could not be reached or read (the message is shown to the person)."""
    def __init__(self, message, status=502, needs_connect=False):
        super().__init__(message)
        self.status = status
        self.needs_connect = needs_connect     # True: the person must press "Connect to the PSA drive"


class SharedDrive:
    def __init__(self, share_url, password="", timeout=15, verify_tls=True):
        self.share_url = (share_url or "").strip().rstrip("/")
        self.password = password
        self.timeout = timeout
        self.valid = False
        self._cache = {}                       # folder path -> (time, result)
        self._lock = threading.Lock()
        self._working_root = None              # which WebDAV address worked last time

        match = re.fullmatch(r"(https://[A-Za-z0-9.-]+(?::\d{1,5})?)(/[^?#]*?)?/(?:index\.php/)?s/([A-Za-z0-9]+)",
                             self.share_url)
        if match:
            self.origin = match.group(1)
            self.prefix = match.group(2) or ""
            self.token = match.group(3)
            self.valid = True
            self.host = urlparse(self.origin).netloc

        # Signed-in mode: list a folder of the Files app instead of the public share
        self.files_mode = bool(FILES_URL.strip())
        self.files_valid = False
        if self.files_mode:
            parts = urlparse(FILES_URL.strip())
            base = self.clean_path((parse_qs(parts.query).get("dir") or [""])[0])
            where = parts.path.find("/index.php")
            if parts.scheme == "https" and parts.netloc and base is not None and where >= 0:
                self.files_origin = f"{parts.scheme}://{parts.netloc}"
                self.files_prefix = parts.path[:where]
                self.files_base = base                  # e.g. "PSA"
                self.files_valid = True
                self.host = parts.netloc

        self._ssl = None
        if not verify_tls:
            self._ssl = ssl.create_default_context()
            self._ssl.check_hostname = False
            self._ssl.verify_mode = ssl.CERT_NONE

    # ---------- links the browser can open (these need the visitor's own VPN) ----------

    def _full_dir(self, rel_folder, base=None):
        """'/PSA' + 'sub/folder' -> '/PSA/sub/folder' (for the Files app). base = the agency's folder."""
        return "/" + "/".join(p for p in (base or self.files_base, rel_folder) if p)

    def agency_base(self, agency):
        """The folder of an agency inside the drive, e.g. 'DEPED' (or the publication folder for
        'Administrator'). None if there is none."""
        special = SPECIAL_FOLDERS.get(str(agency or "").strip().lower())
        return self.clean_path(special if special else agency) or None

    def agency_folder_link(self, code, agency):
        """The drive page of one agency's folder, e.g. .../apps/files/files/32925?dir=/PSA
        (code = the agency's Folder Code, agency = its name). '' if either is missing."""
        base = self.agency_base(agency)
        if not (self.files_valid and code and base):
            return ""
        return (f"{self.files_origin}{self.files_prefix}/index.php/apps/files/files/"
                f"{quote(str(code))}?dir=/{quote(base)}")

    def folder_link(self, rel_folder, scroll_to=None, base=None):
        if self.files_mode:
            link = f"{self.files_origin}{self.files_prefix}/index.php/apps/files/?dir={quote(self._full_dir(rel_folder, base))}"
            return link + (f"&scrollto={quote(scroll_to)}" if scroll_to else "")
        link = f"{self.share_url}?path={quote('/' + rel_folder)}"
        if scroll_to:
            link += f"&scrollto={quote(scroll_to)}"
        return link

    def download_link(self, rel_folder, name, username="", base=None):
        if self.files_mode:
            # The drive refuses direct downloads that start from another website ("Strict Cookie
            # has not been found"), so CLDHIS fetches the file itself and hands it to the browser.
            return "/api/download?file=" + quote("/".join(p for p in (rel_folder, name) if p))
        return f"{self.share_url}/download?path={quote('/' + rel_folder)}&files={quote(name)}"

    # ---------- listing ----------

    @staticmethod
    def clean_path(path):
        """'/a//b/' -> 'a/b'. Returns None for anything odd (.., backslashes, control characters)."""
        path = (path or "").strip()
        if re.search(r"[\x00-\x1f\x7f\\]", path):
            return None
        parts = [p for p in path.split("/") if p]
        if any(p in (".", "..") for p in parts):
            return None
        return "/".join(parts)

    def _roots(self, username="", base=None):
        if self.files_mode:
            folder = "".join("/" + quote(p) for p in (base or self.files_base).split("/") if p)
            return [f"{self.files_origin}{self.files_prefix}/remote.php/dav/files/{quote(username)}{folder}"]
        roots = [f"{self.origin}{self.prefix}/public.php/webdav",
                 f"{self.origin}{self.prefix}/public.php/dav/files/{self.token}"]
        if self._working_root in roots:                # try the one that worked before first
            roots.remove(self._working_root)
            roots.insert(0, self._working_root)
        return roots

    def _propfind(self, root, rel_folder, who):
        url = root + "".join("/" + quote(p) for p in rel_folder.split("/") if p)
        body = (b'<?xml version="1.0" encoding="UTF-8"?>'
                b'<d:propfind xmlns:d="DAV:"><d:prop>'
                b'<d:getlastmodified/><d:getcontentlength/><d:resourcetype/>'
                b'</d:prop></d:propfind>')
        login = base64.b64encode(f"{who[0]}:{who[1]}".encode("utf-8")).decode("ascii")
        request = urllib.request.Request(url, data=body, method="PROPFIND", headers={
            "Authorization": "Basic " + login,
            "Depth": "1",
            "Content-Type": "application/xml; charset=utf-8",
            "X-Requested-With": "XMLHttpRequest",
        })
        with urllib.request.urlopen(request, timeout=self.timeout, context=self._ssl) as response:
            return response.read(20_000_000)

    def _parse(self, xml_bytes, root, rel_folder, username="", base=None):
        root_path = unquote(urlparse(root).path).rstrip("/")
        folders, files = [], []
        for response in ElementTree.fromstring(xml_bytes):
            if not response.tag.endswith("}response"):
                continue
            href = next((e.text for e in response if e.tag.endswith("}href")), "") or ""
            href_path = unquote(urlparse(href).path)
            index = href_path.find(root_path)
            rel = (href_path[index + len(root_path):] if index >= 0 else href_path).strip("/")
            if rel == rel_folder:                      # the folder itself, not something inside it
                continue
            name = rel.rsplit("/", 1)[-1]
            if not name or name.startswith("."):
                continue

            is_folder, size, modified = False, 0, 0
            for element in response.iter():
                tag = element.tag.rsplit("}", 1)[-1]
                if tag == "collection":
                    is_folder = True
                elif tag == "getcontentlength" and (element.text or "").isdigit():
                    size = int(element.text)
                elif tag == "getlastmodified" and element.text:
                    try:
                        modified = parsedate_to_datetime(element.text).timestamp()
                    except (TypeError, ValueError):
                        modified = 0

            entry = {"name": name, "size": size, "modified": modified}
            if is_folder:
                entry["path"] = rel
                entry["link"] = self.folder_link(rel, base=base)
                folders.append(entry)
            else:
                entry["link"] = self.folder_link(rel_folder, scroll_to=name, base=base)
                entry["download"] = self.download_link(rel_folder, name, username, base)
                files.append(entry)
        return folders, files

    # ---------- connecting a person's drive account (works with OTP / 2-step login) ----------

    def _post(self, url, fields=None):
        data = urlencode(fields).encode("ascii") if fields else b""
        request = urllib.request.Request(url, data=data, method="POST", headers={
            "User-Agent": "CLDHIS (Central Luzon Data Hub)"})       # shown in the drive as the device name
        with urllib.request.urlopen(request, timeout=self.timeout, context=self._ssl) as response:
            return json.loads(response.read(100_000).decode("utf-8"))

    def begin_connect(self):
        """Start the drive's sign-in. Returns {"loginUrl": page to open, "token", "endpoint"}."""
        if not self.files_valid:
            raise DriveError("FILES_URL in drive.py is not a valid https://.../index.php/apps/files/...?dir=/Folder address.", 500)
        try:
            data = self._post(f"{self.files_origin}{self.files_prefix}/index.php/login/v2")
            login_url, token, endpoint = data["login"], data["poll"]["token"], data["poll"]["endpoint"]
        except urllib.error.HTTPError as problem:
            raise DriveError(f"The drive does not allow this kind of sign-in ({problem.code}). "
                             f"Ask the drive administrator.") from problem
        except (urllib.error.URLError, TimeoutError, OSError) as problem:
            raise DriveError(f"Could not reach {self.host}. The computer running CLDHIS must "
                             f"be connected to the PSA VPN.", 503) from problem
        except (ValueError, KeyError, TypeError) as problem:
            raise DriveError("The drive gave an unexpected reply to the sign-in request.") from problem
        # Only ever talk to / send people to the drive itself
        if not (str(login_url).startswith(self.files_origin + "/") and str(endpoint).startswith(self.files_origin + "/")):
            raise DriveError("The drive sent an unexpected address, so the sign-in was stopped.")
        return {"loginUrl": login_url, "token": token, "endpoint": endpoint}

    def finish_connect(self, token, endpoint):
        """Ask whether the person has approved access yet.
        Returns None while waiting, or {"login": drive username, "password": app password}."""
        if not str(endpoint).startswith(self.files_origin + "/"):
            raise DriveError("Unexpected sign-in address.", 400)
        try:
            data = self._post(endpoint, {"token": token})
            return {"login": data["loginName"], "password": data["appPassword"]}
        except urllib.error.HTTPError as problem:
            if problem.code == 404:                     # not approved yet
                return None
            raise DriveError(f"The drive replied with an error ({problem.code}).") from problem
        except (urllib.error.URLError, TimeoutError, OSError) as problem:
            raise DriveError(f"Could not reach {self.host}. The computer running CLDHIS must "
                             f"be connected to the PSA VPN.", 503) from problem
        except (ValueError, KeyError, TypeError) as problem:
            raise DriveError("The drive gave an unexpected reply.") from problem

    def open_file(self, rel_file, username, password, agency=""):
        """Open one file of the drive for reading. Returns the open reply (use it in a `with`);
        its .headers hold the type and size. Tries the agency's folder first, then the default."""
        if not self.files_mode or not self.files_valid:
            raise DriveError("Downloads from the drive are not set up (FILES_URL in drive.py).", 500)
        rel = self.clean_path(rel_file)
        if not rel:
            raise DriveError("That file name is not valid.", 400)
        if not username or not password:
            raise DriveError("Connect your PSA drive account first.", 409, needs_connect=True)
        login = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")

        bases = [self.agency_base(agency)]
        if bases[0] is not None and str(agency).strip().lower() not in SPECIAL_FOLDERS:
            bases.append(None)                          # fall back to the default folder
        for base in bases:
            root = self._roots(username, base)[0]
            url = root + "".join("/" + quote(p) for p in rel.split("/"))
            request = urllib.request.Request(url, headers={"Authorization": "Basic " + login})
            try:
                return urllib.request.urlopen(request, timeout=self.timeout, context=self._ssl)
            except urllib.error.HTTPError as problem:
                if problem.code in (401, 403):
                    raise DriveError("Your drive connection is no longer valid. Please connect again.",
                                     409, needs_connect=True) from problem
                if problem.code == 404:
                    continue
                raise DriveError(f"The drive replied with an error ({problem.code}).") from problem
            except (urllib.error.URLError, TimeoutError, OSError) as problem:
                raise DriveError(f"Could not reach {self.host}. The computer running CLDHIS must "
                                 f"be connected to the PSA VPN.", 503) from problem
        raise DriveError("That file was not found in the drive.", 404)

    def upload_file(self, name, source_path, username, password, agency):
        """Save a file from disk into the agency's folder of the drive. If a file with that name is
        already there, "name (1).ext", "name (2).ext"... is used. Returns the name it was saved as."""
        if not self.files_mode or not self.files_valid:
            raise DriveError("Publishing to the drive is not set up (FILES_URL in drive.py).", 500)
        base = self.agency_base(agency)
        if not base:
            raise DriveError("This account has no agency folder in the drive.", 400)
        if not username or not password:
            raise DriveError("Connect your PSA drive account first (My files > Connect to the PSA drive).",
                             409, needs_connect=True)
        login = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        root = self._roots(username, base)[0]

        def address(file_name):
            return root + "/" + quote(file_name)

        def send(method, file_name, data=None, size=None):
            headers = {"Authorization": "Basic " + login}
            if data is not None:
                headers["Content-Length"] = str(size)
                headers["Content-Type"] = "application/octet-stream"
            request = urllib.request.Request(address(file_name), data=data, method=method, headers=headers)
            with urllib.request.urlopen(request, timeout=max(self.timeout, 120), context=self._ssl) as reply:
                return reply.status

        stem, dot, extension = name.rpartition(".")
        if not dot or not stem:
            stem, extension = name, ""
        candidates = [name] + [f"{stem} ({n}){'.' + extension if extension else ''}" for n in range(1, 30)]
        try:
            target = None
            for candidate in candidates:                       # find a free name
                try:
                    send("HEAD", candidate)                     # 200 = taken
                except urllib.error.HTTPError as problem:
                    if problem.code == 404:
                        target = candidate
                        break
                    raise
            if target is None:
                raise DriveError("Too many files with that name already exist in the drive folder.", 409)
            size = os.path.getsize(source_path)
            with open(source_path, "rb") as source:
                send("PUT", target, source, size)
            return target
        except urllib.error.HTTPError as problem:
            if problem.code in (401, 403):
                raise DriveError("The drive did not allow this. Connect your PSA drive account again, "
                                 "and check that you may add files to your agency's folder.",
                                 409, needs_connect=problem.code == 401) from problem
            if problem.code == 409:
                raise DriveError(f"The folder /{base} was not found in the drive.", 404) from problem
            if problem.code == 507:
                raise DriveError("The drive is out of storage space.", 507) from problem
            raise DriveError(f"The drive replied with an error ({problem.code}).") from problem
        except (urllib.error.URLError, TimeoutError, OSError) as problem:
            raise DriveError(f"Could not reach {self.host}. The computer running CLDHIS must "
                             f"be connected to the PSA VPN.", 503) from problem

    def folder_stats(self, username, password, agency="", refresh=False):
        """Totals for a whole folder including everything inside its sub-folders: number of files,
        storage used, the largest file and the most recently changed one. Read folder by folder
        (the drive may not allow reading everything at once), so it can take a while: the result
        is remembered for a few minutes, and "partial" is True if a very big folder was cut short."""
        if not self.files_mode:
            raise DriveError("Folder totals need FILES_URL in drive.py to be set.", 500)
        key = ("stats", username, self.agency_base(agency))
        with self._lock:
            cached = self._cache.get(key)
            if cached and not refresh and time.time() - cached[0] < STATS_CACHE_SECONDS:
                return cached[1]

        count, size, largest, newest = 0, 0, None, None
        queue, folders_read, partial = [""], 0, False
        deadline = time.time() + 40
        while queue:
            if folders_read >= 400 or time.time() > deadline:
                partial = True
                break
            folder = queue.pop(0)
            listing = self.list_folder(folder, refresh, username, password, agency)
            folders_read += 1
            queue.extend(entry["path"] for entry in listing["folders"])
            for entry in listing["files"]:
                count += 1
                size += entry["size"]
                if largest is None or entry["size"] > largest["size"]:
                    largest = {"name": entry["name"], "size": entry["size"]}
                if newest is None or entry["modified"] > newest["modified"]:
                    newest = {"name": entry["name"], "modified": entry["modified"]}
        result = {"files": count, "size": size, "largest": largest, "newest": newest,
                  "folders": folders_read, "partial": partial}
        with self._lock:
            self._cache[key] = (time.time(), result)
        return result

    def list_folder(self, path="", refresh=False, username="", password="", agency=""):
        """Returns {"path", "folders", "files"} for one folder ('' = the top).
        agency = the person's agency folder in the drive (e.g. "DEPED"); '' = the default folder of FILES_URL.
        username/password are the person's drive login from begin/finish_connect."""
        if self.files_mode:
            if not self.files_valid:
                raise DriveError("FILES_URL in drive.py is not a valid https://.../index.php/apps/files/...?dir=/Folder address.", 500)
            if not username or not password:
                raise DriveError("Connect your PSA drive account to see the files.", 200, needs_connect=True)
        elif not self.valid:
            raise DriveError("The drive link in server.py (DRIVE_URL) is not a valid "
                             "https://.../index.php/s/<code> address.", 500)
        rel_folder = self.clean_path(path)
        if rel_folder is None:
            raise DriveError("That folder name is not valid.", 400)

        base = self.agency_base(agency) if self.files_mode else None
        cache_key = (username if self.files_mode else "", base, rel_folder)
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and not refresh and time.time() - cached[0] < CACHE_SECONDS:
                return cached[1]

        last_problem = None
        who = (username, password) if self.files_mode else (self.token, self.password)
        for root in self._roots(username, base):
            try:
                xml_bytes = self._propfind(root, rel_folder, who)
                folders, files = self._parse(xml_bytes, root, rel_folder, username, base)
            except urllib.error.HTTPError as problem:
                if problem.code in (401, 403) and self.files_mode:
                    raise DriveError("Your drive connection is no longer valid (it may have been revoked "
                                     "or expired). Please connect again.", 200, needs_connect=True) from problem
                if problem.code in (401, 403):
                    raise DriveError("The drive refused the shared link. If the link has a password, "
                                     "set DRIVE_PASSWORD in server.py.", 502) from problem
                if problem.code in (404, 405):         # wrong address style, or the folder is gone
                    last_problem = DriveError("The folder was not found. Check the dir=... part of "
                                              "FILES_URL (or the share link), or whether it was moved.", 404)
                    continue
                raise DriveError(f"The drive replied with an error ({problem.code}).") from problem
            except (urllib.error.URLError, TimeoutError, OSError) as problem:
                raise DriveError(f"Could not reach {self.host}. The computer running CLDHIS must "
                                 f"be connected to the PSA VPN.", 503) from problem
            except ElementTree.ParseError as problem:
                last_problem = DriveError("The drive sent a reply that could not be read.")
                continue
            self._working_root = root
            result = {"path": rel_folder, "folders": folders, "files": files}
            with self._lock:
                self._cache[cache_key] = (time.time(), result)
            return result
        if (base and last_problem is not None and last_problem.status == 404
                and str(agency).strip().lower() not in SPECIAL_FOLDERS):
            # The agency's own folder isn't visible to this account: fall back to the default folder
            return self.list_folder(path, refresh, username, password, agency="")
        raise last_problem or DriveError("Could not read the shared folder.")
