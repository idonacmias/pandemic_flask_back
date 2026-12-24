"""What every answer tells the browser, the pages' and the server's:

  * no other website may show ours inside its own page (it could lay something
    over it, and have a player click what they don't see)
  * a file is only what we say it is (nothing we send as text runs as a script)
  * other websites aren't told the address of the page a player came from (the
    links in our emails have a code in theirs)"""
HEADERS = {
    "X-Frame-Options": "DENY",                                       # (older browsers)
    "Content-Security-Policy": "frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


class SafeHeaders:
    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        def start(status, headers, *more):
            ours = {name.lower() for name in HEADERS}
            return start_response(status, [h for h in headers if h[0].lower() not in ours] + list(HEADERS.items()), *more)
        return self.app(environ, start)
