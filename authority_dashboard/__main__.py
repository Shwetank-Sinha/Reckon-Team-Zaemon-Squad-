"""Create local accounts without passing a password on the command line."""
import argparse
import getpass
import sqlite3

from . import store

parser = argparse.ArgumentParser()
parser.add_argument("role", choices=("admin", "employee"))
parser.add_argument("name")
args = parser.parse_args()
password = getpass.getpass("Password (12–256 characters): ")
if password != getpass.getpass("Confirm password: "):
    parser.error("Passwords do not match.")
store.initialize()
try:
    store.create_user(args.name, args.role, password)
except sqlite3.IntegrityError:
    parser.error("That account already exists.")
except ValueError as exc:
    parser.error(str(exc))
print(f"Created {args.role} account for {args.name}.")
