"""Optional local add-ons. A checkout works the same without any installed."""
from importlib import import_module

from lib.storage import ROOT


class Extension:
    """Hooks a local add-on may override. The defaults change nothing."""

    link = None  # {"label": str, "href": str} shown in the header
    home = "/"  # Page printed when the server starts
    files = ()  # Backend modules, relative to ROOT, that restart a stale server
    body_limits = {}  # POST path -> largest accepted body in bytes

    def on_serve(self):
        """Prepare state just before the server starts."""

    def get(self, handler, path):
        """Answer a GET request and return True, or return False to pass."""
        return False

    def post(self, handler, path, value):
        """Answer a validated POST request and return True, or return False to pass."""
        return False

    def add_commands(self, commands, add_debug_flags):
        """Register extra CLI commands."""

    def run_command(self, args, start):
        """Run an extra CLI command and return True. `start` starts the server."""
        return False


def load_extension(root=ROOT):
    """Return the add-on in the first top-level package with a simpflow_extension.py."""
    for hook in sorted(root.glob("*/simpflow_extension.py")):
        return import_module(f"{hook.parent.name}.simpflow_extension").EXTENSION
    return Extension()
