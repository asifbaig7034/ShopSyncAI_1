"""Remove only a randomly named database created by the UI verification script."""
import re
import sys
from pymongo import MongoClient

if __name__ == "__main__":
    name = sys.argv[1]
    if not re.fullmatch(r"shopsync_ui_verification_[a-f0-9]{32}", name):
        raise SystemExit("Refusing to remove a non-verification database")
    with MongoClient("mongodb://127.0.0.1:27017/?directConnection=true") as client:
        client.drop_database(name)
    print("Removed disposable UI verification database.")
