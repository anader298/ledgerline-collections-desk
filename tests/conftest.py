"""v2: the app now asks for a sign-in. Automated tests sign in from ?user= instead (app.py reads DESK_TEST_SIGNIN)."""
import os

os.environ.setdefault("DESK_TEST_SIGNIN", "1")
