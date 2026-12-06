"""Route modules. Importing them registers their routes on the shared Flask app."""
from . import public, auth, admin, passkeys  # noqa: F401
