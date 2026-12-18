"""One address for the game and its server (production, deploy/Dockerfile):
the built frontend (STATIC_DIR) is served at /, and the backend answers under
/api (HTTP and Socket.IO alike), the frontend having been built with
VITE_SERVER_URL=/api. A path that is not a file gets index.html: the page's
own router (React) shows it, e.g. /reset-password from an email."""
import os

from werkzeug.exceptions import NotFound
from werkzeug.utils import send_from_directory

API = "/api"


class FrontAndApi:
    def __init__(self, backend, static_dir):
        self.backend = backend
        self.static_dir = os.path.abspath(static_dir)
        if not os.path.isfile(os.path.join(self.static_dir, "index.html")):
            raise RuntimeError(f"STATIC_DIR={static_dir}: no index.html there (build the frontend first)")

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "") or "/"
        if path == API or path.startswith(API + "/"):
            environ = dict(environ, PATH_INFO=path[len(API):] or "/",
                           SCRIPT_NAME=environ.get("SCRIPT_NAME", "") + API)
            return self.backend(environ, start_response)
        return self.page(path.lstrip("/"), environ)(environ, start_response)

    def page(self, path, environ):
        if path.startswith("assets/"):                  # names carry a hash: they never change
            try:
                return send_from_directory(self.static_dir, path, environ, max_age=365 * 24 * 3600)
            except NotFound:
                return NotFound()
        if path:
            try:
                return send_from_directory(self.static_dir, path, environ, max_age=3600)
            except NotFound:
                pass
        response = send_from_directory(self.static_dir, "index.html", environ, max_age=0)
        response.headers["Cache-Control"] = "no-cache"        # always the newest version's asset names
        return response
