"""Route modules. Importing them registers their routes on the shared Flask app."""
from . import public, auth, admin  # noqa: F401
