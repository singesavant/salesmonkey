"""
Helpers to pick the right image among the ones linked to an EasyBeer product.

This module has no dependency on the Flask application on purpose, so that it
can be tested without an instance/settings.cfg file.
"""

import logging
import random
import re
import threading
import time

LOGGER = logging.getLogger(__name__)

LOGO_WEB_MARKER = "logo_web"


def _file_name_from_url(url):
    path = url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return path.rsplit("/", 1)[-1]


def is_logo_web_name(name):
    """
    True if a file name is a "logo_web" image. The match is case-insensitive
    and does not depend on the extension (png, jpg, jpeg...).
    """
    return LOGO_WEB_MARKER in (name or "").lower()


def find_logo_web_uri(produit):
    """
    Return the uri of the "logo_web" image linked to an EasyBeer product
    (ModeleProduit), or None if the product does not have one.

    The uri is returned as given by EasyBeer, so it may be relative to the
    EasyBeer host: use EasyBeerClient.absolute_image_url() to make it absolute.
    """
    for image in produit.get("images") or []:
        if not isinstance(image, dict) or not is_logo_web_name(image.get("nom")):
            continue
        uri = image.get("uri") or image.get("urlExterne")
        if uri:
            return uri

    # Fallback: some payloads only carry the list of image URLs.
    for url in produit.get("imagesUrl") or []:
        if isinstance(url, str) and is_logo_web_name(_file_name_from_url(url)):
            return url

    return None


def produits_of_categorie(produits, libelle):
    """
    The products of a category, given by its name (case and surrounding
    spaces ignored), leaving out the products deleted in EasyBeer.

    The products are those of EasyBeer's list of all products, where each one
    carries its category as {"id": ..., "libelle": ...}.
    """
    wanted = (libelle or "").strip().lower()
    selected = []
    for produit in produits or []:
        if not isinstance(produit, dict) or produit.get("supprime"):
            continue
        categorie = produit.get("categorie")
        if not isinstance(categorie, dict):
            continue
        if (categorie.get("libelle") or "").strip().lower() == wanted:
            selected.append(produit)
    return selected


class LogoCache:
    """
    Small in-process cache of the logo_web lookup of each product.

    Finding the logo of a beer costs one EasyBeer call, so the result is kept
    for a while. It does not rely on Flask-Caching, which may not be configured
    (without CACHE_TYPE it caches nothing).

    - Expiry times get a random extra of up to 50% so that the entries filled
      together do not all expire together, which would put a burst of EasyBeer
      calls on a single request.
    - A value that has expired is kept (see get_stale) so that a failing
      EasyBeer call does not make a beer with a known logo disappear.
    - A value of None means "looked up, no logo", and is kept for less time so
      that a logo freshly added in EasyBeer shows up quickly.
    """

    def __init__(
        self,
        found_seconds,
        missing_seconds,
        error_retry_seconds=30,
        clock=time.monotonic,
        jitter=random.random,
    ):
        self._found_seconds = found_seconds
        self._missing_seconds = missing_seconds
        self._error_retry_seconds = error_retry_seconds
        self._clock = clock
        self._jitter = jitter
        self._entries = {}
        self._failed_until = {}
        self._lock = threading.Lock()

    def get(self, key):
        """(True, value) if the entry is still fresh, else (False, None)."""
        with self._lock:
            entry = self._entries.get(key)
        if entry is not None and entry[1] > self._clock():
            return True, entry[0]
        return False, None

    def get_stale(self, key):
        """(True, value) if there is an entry, even an expired one."""
        with self._lock:
            entry = self._entries.get(key)
        if entry is None:
            return False, None
        return True, entry[0]

    def set(self, key, value):
        base = self._found_seconds if value else self._missing_seconds
        ttl = base * (1 + 0.5 * self._jitter())
        with self._lock:
            self._entries[key] = (value, self._clock() + ttl)

    def mark_failed(self, key):
        """Remember that looking this key up failed, to not retry right away."""
        with self._lock:
            self._failed_until[key] = self._clock() + self._error_retry_seconds

    def recently_failed(self, key):
        with self._lock:
            until = self._failed_until.get(key)
        return until is not None and until > self._clock()


def rate_limit_wait_seconds(status_code, text, maximum=600):
    """
    How long to stay away from EasyBeer after a failed call, or 0 if the
    failure is not about rate limiting. EasyBeer answers 429 when it receives
    too many requests, then bans the API user for several minutes (HTTP 400,
    "... You are currently banned. Try again in 298 seconds").
    """
    match = re.search(r"Try again in (\d+) seconds", text or "")
    if match:
        return min(int(match.group(1)), maximum)
    if status_code == 429:
        return 10
    return 0


class LookupGate:
    """
    Spreads out the EasyBeer calls made to look up logos.

    EasyBeer bans an API user for several minutes when it receives too many
    requests in a short time, and the ban also breaks the other calls of the
    backend (stock, dealers). Looking up the logos of all the beers at once on
    a cold cache would trigger it, so at most one lookup is allowed every
    min_interval_seconds (per process), and none while blocked after an error.
    """

    def __init__(self, min_interval_seconds=1.0, clock=time.monotonic):
        self._min_interval_seconds = min_interval_seconds
        self._clock = clock
        self._next_allowed_at = None
        self._blocked_until = None
        self._lock = threading.Lock()

    def blocked(self):
        """True while every lookup is refused after block_for (rate limiting)."""
        with self._lock:
            return self._blocked_until is not None and self._clock() < self._blocked_until

    def acquire(self):
        """True if a lookup can be made now (it is then counted), else False."""
        with self._lock:
            now = self._clock()
            if self._next_allowed_at is not None and now < self._next_allowed_at:
                return False
            self._next_allowed_at = now + self._min_interval_seconds
            return True

    def block_for(self, seconds):
        """Refuse every lookup for the next `seconds` seconds."""
        with self._lock:
            until = self._clock() + seconds
            if self._next_allowed_at is None or until > self._next_allowed_at:
                self._next_allowed_at = until
            if self._blocked_until is None or until > self._blocked_until:
                self._blocked_until = until


class EasyBeerUnavailable(Exception):
    """
    EasyBeer is not called right now (it is rate limiting us, or a call failed
    a moment ago) and there is no previous value to fall back on.
    """


class StaleOnErrorCache:
    """
    Keeps one value fetched from EasyBeer, such as the stock list.

    - The value is fetched again only once it is older than fresh_seconds, so a
      burst of page views makes a single EasyBeer call.
    - Only one fetch runs at a time: the requests that arrive meanwhile wait
      for it and then use its result instead of calling EasyBeer too.
    - When a fetch fails, the last value is returned, so that a failing or
      rate-limiting EasyBeer does not empty the website, and EasyBeer is left
      alone for a while: for the delay of a ban when EasyBeer gives one,
      otherwise for error_retry_seconds. Calling it during a ban could
      make the ban last longer.
    - Without any previous value, the error is raised (EasyBeerUnavailable
      while EasyBeer is being left alone).
    """

    def __init__(
        self,
        fresh_seconds,
        error_retry_seconds=30,
        on_rate_limited=None,
        clock=time.monotonic,
    ):
        self._fresh_seconds = fresh_seconds
        self._error_retry_seconds = error_retry_seconds
        self._on_rate_limited = on_rate_limited
        self._clock = clock
        self._has_value = False
        self._value = None
        self._fresh_until = None
        self._blocked_until = None
        self._lock = threading.RLock()

    def block_for(self, seconds):
        """Do not call EasyBeer for the next `seconds` seconds."""
        with self._lock:
            until = self._clock() + seconds
            if self._blocked_until is None or until > self._blocked_until:
                self._blocked_until = until

    def fetch(self, loader):
        """Return the value, calling loader() to refresh it when needed."""
        with self._lock:
            now = self._clock()
            if self._has_value and now < self._fresh_until:
                return self._value

            if self._blocked_until is not None and now < self._blocked_until:
                if self._has_value:
                    return self._value
                raise EasyBeerUnavailable()

            try:
                value = loader()
            except Exception as exc:
                response = getattr(exc, "response", None)
                wait = rate_limit_wait_seconds(
                    getattr(response, "status_code", None),
                    getattr(response, "text", ""),
                )
                self.block_for(max(wait, self._error_retry_seconds))
                if wait and self._on_rate_limited is not None:
                    self._on_rate_limited(wait)
                if not self._has_value:
                    raise
                LOGGER.warning(
                    "EasyBeer call failed, using the last known value", exc_info=True
                )
                return self._value

            self._value = value
            self._has_value = True
            self._fresh_until = self._clock() + self._fresh_seconds
            return value
