"""
Add an account from the terminal (the website's "Create account" does a similar thing,
but its accounts have to be approved by an administrator first).

    python3 add_user.py                     create an approved account
    python3 add_user.py --admin             create an approved ADMINISTRATOR account
    python3 add_user.py --promote alice     make the existing account 'alice' an administrator

Accounts made here are approved straight away, because you are at the server.
You will be asked for each detail. Everything is saved in users.xlsx.
"""

import getpass
import sys

import auth


def ask(label):
    return input(label + ": ").strip()


def promote(username):
    try:
        record = auth.set_role(username, "admin")
    except auth.AccountError as problem:
        print(f"\n{problem}")
        raise SystemExit(1)
    except auth.StorageError as problem:
        print(f"\n{problem}")
        raise SystemExit(1)
    print(f"\n'{record['username']}' is now an administrator.")


def create(make_admin):
    print("Create a new administrator account." if make_admin else "Create a new account.",
          "Press Ctrl+C to cancel.\n")
    agencies = auth.load_agencies()
    if agencies:
        print("Agencies: " + ", ".join(name for name, _ in agencies) + "\n")
    try:
        while True:
            fields = {
                "first_name": ask("First name"),
                "last_name": ask("Last name"),
                "email": ask("Email"),
                "phone": ask("Contact number"),
                "agency": ask("Agency"),
                "position": ask("Position"),
            }
            if not make_admin:
                choice = ask("Role (1 = Data Steward, 2 = Data Owner, 3 = Administrator)")
                fields["role"] = {"1": "data_steward", "2": "data_owner", "3": "admin"}.get(choice, choice)
            password = getpass.getpass("Password (typing is hidden): ")
            if password != getpass.getpass("Type it again: "):
                print("\nThose passwords didn't match. Let's start again.\n")
                continue
            fields["password"] = password
            try:
                record = auth.create_account(fields, role="admin" if make_admin else None, status="approved")
            except auth.AccountError as problem:
                print(f"\n{problem} Let's start again.\n")
                continue
            except auth.StorageError as problem:
                print(f"\n{problem}")
                raise SystemExit(1)
            print(f"\nAccount '{record['username']}' created ({record['role']}, {record['status']}).")
            break
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")


arguments = sys.argv[1:]
if arguments[:1] == ["--promote"] and len(arguments) == 2:
    promote(arguments[1])
elif arguments in ([], ["--admin"]):
    create(make_admin=bool(arguments))
else:
    print(__doc__)
