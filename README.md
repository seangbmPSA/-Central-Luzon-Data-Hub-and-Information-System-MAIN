# Central Luzon Data Hub and Information System (CLDHIS)

A small website with a login screen, admin-approved accounts, a left sidebar, a dashboard space, a file list read from the PSA drive, and the usual website pages (About, Help, Contact, Profile). Built for learning: no frameworks, no installs, just Python and plain HTML/CSS/JavaScript.

## Run it

You need Python 3.6 or newer (check with `python3 --version`; on Windows try `python --version`).

```
cd cldhis
python3 server.py
```

Open http://localhost:8000. The first time there are no accounts, so click **Create account**, fill in your details, and you're in: **the first account becomes the administrator.** Everyone after that must be approved (see below). Press `Ctrl+C` in the terminal to stop the server.

**Already have a `users.xlsx`?** Copy it into this `cldhis` folder. Existing accounts keep working (they count as approved), and the file gains the new columns the next time the site reads it. Nobody is an administrator yet, so make one:

```
python3 add_user.py --promote yourusername
```

(or type `admin` in that person's **Role** cell in Excel). `python3 add_user.py --admin` creates a brand-new administrator instead.

## Accounts need approval

- **Create account** now asks for **Agency** and **Position** too.
- A new account is **pending**. The person can't log in until an administrator approves it, and the login page says so.
- Administrators see an **Account requests** item in the sidebar (with a red count of people waiting). There they can **Approve** or **Decline** each request, and change their mind later in the *All accounts* table. Declining someone who is logged in logs them out.
- Accounts made with `add_user.py` are approved straight away (you are at the server).
- Administrators can't approve or decline themselves or other administrators from the website.

## The PSA drive

Files are no longer stored by CLDHIS.

- **Upload files** (sidebar, top bar, Home) opens the drive link in a new tab: `DRIVE_URL` near the top of `server.py`.
- **My files** lists what is inside that shared folder, including sub-folders (click a folder to go in). Each file has a name link (opens it in the drive) and a **Download** button. Files are added and deleted in the drive itself.
- Everyone with an approved account sees the same shared folder.

**The VPN matters in two places.** The list is fetched by the computer running `server.py`, so *that* computer must be on the PSA VPN. Opening or downloading a file happens in the visitor's browser, so *their* computer needs the VPN too. If the server is off the VPN, My files shows a message and a **Refresh** button instead of a list.

How the list is read: the drive is a Nextcloud-style share link, which can also be read over WebDAV using the code at the end of the link. `drive.py` does that with Python's built-in modules. If the link has a password, set `DRIVE_PASSWORD`. If the drive's certificate is rejected, ask IT; `DRIVE_VERIFY_TLS = False` is a last resort. The list is remembered for 30 seconds (Refresh skips that).

## The sidebar

| Item | What it does |
|---|---|
| **Home** | Welcome banner, your file numbers, and the dashboard space |
| **Dashboard** | A large dashboard space, plus your file-type breakdown and recent uploads |
| **My files** | Search, sort, open and download the files in the shared PSA drive folder |
| **Upload files** | Opens the PSA drive in a new tab (needs the PSA VPN) |
| **About** | What CLDHIS is, and the provinces it covers |
| **Help & FAQ** | Answers to common questions |
| **Contact us** | A message form. Messages are saved in `messages.xlsx` |
| **My profile** | Your details, and a Change password form |
| **Account requests** | Administrators only: approve or decline new accounts |
| **Log out** | At the bottom of the sidebar |

On a phone the sidebar hides; tap the ☰ button to open it.

## The dashboard space

Out of the box the dashboard space is a clearly marked empty area, ready for you. To show a live dashboard in it (Power BI, Looker Studio, Grafana, a Google Sheets chart page…):

1. Get the dashboard's **embed link** from that tool. It must start with `https://`.
2. Open `server.py` and paste it between the quotes near the top: `DASHBOARD_URL = "https://..."`
3. Restart the server.

The dashboard then appears on **Home** and **Dashboard**. Only that one website is allowed to be shown inside CLDHIS, and a link that isn't a plain `https://` address is ignored (the terminal tells you). Some tools block embedding unless you switch on "publish / share / embed" in their own settings.

To build your own charts instead, edit the `<div class="dash-space" data-dash>` blocks in `public/index.html` and the functions in `public/app.js`.

## Accounts live in an Excel file

Every account is a row in **`users.xlsx`** (created after the first sign-up):

| First Name | Last Name | Email | Contact Number | Agency | Position | Username | Password | Role | Status |
|---|---|---|---|---|---|---|---|---|---|

- **Create account** on the login page adds a row with Status `pending`. `python3 add_user.py` adds an approved row.
- **Role** is `user` or `admin`. **Status** is `pending`, `approved` or `declined`. A row with these cells empty (for example one you type by hand) counts as an approved user.
- **Logging in** checks the username and password against this file. The site re-reads the file whenever it changes, so you never need to restart the server after editing it.
- **Add someone by hand:** open `users.xlsx` in Excel, type a new row, put a normal password in the Password cell, save. The site scrambles that password for you the next time it reads the file.
- **Reset a forgotten password:** type a new password over the scrambled text in that person's Password cell and save.
- **Remove someone:** delete their row. If they are logged in, they're logged out on their next click.

Rules and tips:

- **Passwords are not stored as typed.** The Password column holds scrambled text (a salted hash, starting with `pbkdf2$`), so anyone who opens the file can't read people's passwords. The one exception is a password you've just typed in by hand, which is scrambled within a moment.
- **Close `users.xlsx` and `messages.xlsx` in Excel** before the website needs to save to them (a sign-up, a password change, a contact message). While Excel has a file open the site can read it but not save to it, and it will say so.
- Keep to the ten columns. Anything else you add to the sheet will be dropped the next time the site saves the file. The column order doesn't matter, but the headings do.
- Usernames are 3–32 letters, numbers, `_` or `-`, and are not case sensitive. Emails and usernames must be unique.
- Excel files are created and read by `xlsx_store.py` using only Python's built-in modules. They open normally in Excel, LibreOffice and Google Sheets.

## Contact messages

The **Contact us** form saves each message as a row in **`messages.xlsx`**: Date, Username, Name, Email, Subject, Message. Name and email come from the sender's account. Open the file in Excel to read them. One person can send 5 messages per 10 minutes.

## Project layout

```
cldhis/
├── server.py         the server (routes, login sessions, admin approval); settings are at the top
├── auth.py           accounts: reads and writes users.xlsx, checks passwords, approval status
├── drive.py          reads the file list of the shared PSA drive (WebDAV)
├── inbox.py          saves Contact-us messages to messages.xlsx
├── xlsx_store.py     tiny Excel (.xlsx) reader/writer, built-in modules only
├── add_user.py       create an account from the terminal
├── users.xlsx        created for you; one row per account
├── messages.xlsx     created for you; one row per contact message
├── public/           the website the browser loads
│   ├── login.html    login + create-account screen
│   ├── login.js      what those two forms do
│   ├── index.html    the main site: sidebar and every page (Home, About, Help...)
│   ├── style.css     how everything looks
│   └── app.js        what happens when you click things
```

## Editing the text

- **About, Help & FAQ, and the welcome text** are plain HTML in `public/index.html`. Search for `view-about` and `view-help` and change the wording to describe your organisation. (The About text is a general starting point; please review it.)
- **The name** appears in `public/index.html`, `public/login.html`, and `PROJECT_NAME` in `server.py`.
- **Colours** are the variables at the top of `public/style.css` (`--blue`, `--navy`).
- **Adding a sidebar item:** copy a `<a href="#about" data-view="about">…</a>` line in the sidebar, add a matching `<section id="view-NAME" class="view" hidden>…</section>`, and add `NAME: "Title"` to `TITLES` in `public/app.js`.

## How login works

1. You send your username and password to `POST /api/login`. (New people send their details to `POST /api/signup`, which checks them and adds a `pending` row to `users.xlsx`.)
2. `auth.py` reads `users.xlsx`, finds your row and checks the password against the scrambled one. A correct password on a pending or declined account is refused with a message.
3. If they match, the server makes a long random "ticket", remembers it in memory, and sends it to your browser as a cookie.
4. On every later request the browser sends the cookie back. No valid ticket means you only get the login page (or a 401 error from the API).
5. Logging out throws the ticket away. Tickets also expire after 8 hours, and restarting the server logs everyone out.

## How the pieces talk to each other

| What you do        | Request the browser sends         | What the server does                  |
|--------------------|-----------------------------------|---------------------------------------|
| Open the site      | `GET /`                           | sends the page, or redirects to login |
| Create an account  | `POST /api/signup`                | validates, saves a `pending` row (no login yet) |
| Log in / out       | `POST /api/login`, `/api/logout`  | checks password and sets the cookie / forgets your ticket |
| See who you are    | `GET /api/me`                     | replies with your profile             |
| Approve / decline  | `GET /api/admin/accounts`, `POST /api/admin/review` | administrators only         |
| Change password    | `POST /api/password`              | checks the current one, saves the new |
| Send a message     | `POST /api/contact`               | adds a row to `messages.xlsx`         |
| See the file list  | `GET /api/files[?path=folder]`    | asks the PSA drive for that folder and replies with JSON |

## Things to change

Open `server.py` and look at the top:

- `DASHBOARD_URL`: a live dashboard to show in the dashboard space (see above)
- `ALLOW_SIGNUP`: set to `False` to hide "Create account", so only you can add people (in Excel or with `add_user.py`)
- `DRIVE_URL`, `DRIVE_PASSWORD`, `DRIVE_VERIFY_TLS`: the PSA drive share link and how to read it
- `SESSION_HOURS`: how long a login lasts (default 8)
- `MAX_LOGIN_FAILS` and `LOCKOUT_MINUTES`: after 5 wrong passwords in a row, that computer waits 5 minutes
- `MAX_SIGNUPS`, `MAX_MESSAGES` and their windows: limits against spam
- `PORT`: use a different port if 8000 is busy
- `HOST`: set to `"0.0.0.0"` so other devices on your Wi‑Fi can use it

## Before you put this on the internet

This is a learning project. With sign-up turned on, **anyone who can reach the site can create an account**, so keep `HOST` as `127.0.0.1` or set `ALLOW_SIGNUP = False` if that isn't what you want. The site also uses plain `http`, which means passwords and files travel unencrypted. Before using it over the internet, run it behind something that provides HTTPS (such as Caddy or nginx), and add `; Secure` to the cookie in `server.py` (search for `SameSite=Strict`). Treat `users.xlsx` and `messages.xlsx` as private: they hold people's emails and phone numbers.

## Ideas for next steps

1. Email verification or an automatic "forgot password" page
2. Read Contact messages inside the site (administrators)
3. Tell people by email when their account is approved or declined
4. Switch to a framework like Flask once you're comfortable (it handles routing and form uploads for you)
