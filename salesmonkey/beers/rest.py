# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import logging
import re
import threading
import time
import unicodedata

from werkzeug.exceptions import NotFound

from flask_apispec import MethodResource
from marshmallow import Schema, fields as ms_fields

from ..easybeer import easybeer_client
from ..product_images import (
    EasyBeerUnavailable,
    LogoCache,
    LookupGate,
    StaleOnErrorCache,
    rate_limit_wait_seconds,
)
from ..rest import api_v1

LOGGER = logging.getLogger(__name__)

# How long the "logo_web" lookup of a beer is kept (each duration gets a random
# extra of up to 50%, see LogoCache). It is short both ways: a logo added in
# EasyBeer must show up quickly, and a beer whose logo was removed must leave
# the website quickly rather than be shown with a broken image. The lookups
# are refreshed in the background, one per second (about 15 calls every
# 5 minutes for 15 beers, far below EasyBeer's limit).
LOGO_CACHE_FOUND_SECONDS = 5 * 60
LOGO_CACHE_MISSING_SECONDS = 5 * 60
LOGO_CACHE_ERROR_RETRY_SECONDS = 30

# EasyBeer bans the API user for several minutes when it receives too many
# requests in a short time. The logos are looked up at most once per second.
LOGO_LOOKUP_MIN_INTERVAL_SECONDS = 1.0

_LOGO_CACHE = LogoCache(
    found_seconds=LOGO_CACHE_FOUND_SECONDS,
    missing_seconds=LOGO_CACHE_MISSING_SECONDS,
    error_retry_seconds=LOGO_CACHE_ERROR_RETRY_SECONDS,
)
_LOGO_LOOKUP_GATE = LookupGate(LOGO_LOOKUP_MIN_INTERVAL_SECONDS)

# The stock list (the beers on sale) is fetched from EasyBeer at most once per
# STOCK_LIST_FRESH_SECONDS, whatever the number of page views. When EasyBeer
# fails, the last known list keeps being served and EasyBeer is left alone for
# STOCK_LIST_ERROR_RETRY_SECONDS, or for the whole ban when it is banning us.
# Flask-Caching is not used for this, as it may not be configured (without
# CACHE_TYPE it caches nothing).
# A ban seen by any EasyBeer call stops all of them (see _block_easybeer).
STOCK_LIST_FRESH_SECONDS = 60
STOCK_LIST_ERROR_RETRY_SECONDS = 30

_STOCK_LIST = StaleOnErrorCache(
    fresh_seconds=STOCK_LIST_FRESH_SECONDS,
    error_retry_seconds=STOCK_LIST_ERROR_RETRY_SECONDS,
    on_rate_limited=lambda seconds: _block_easybeer(seconds),
)

# The packs (gift boxes) are not kept in stock: their list comes from the list
# of all the products, kept the same way as the stock list.
_PACK_LIST = StaleOnErrorCache(
    fresh_seconds=STOCK_LIST_FRESH_SECONDS,
    error_retry_seconds=STOCK_LIST_ERROR_RETRY_SECONDS,
    on_rate_limited=lambda seconds: _block_easybeer(seconds),
)


def _block_easybeer(seconds):
    """Stop every EasyBeer call made for the beers and packs for `seconds` seconds."""
    _LOGO_LOOKUP_GATE.block_for(seconds)
    _STOCK_LIST.block_for(seconds)
    _PACK_LIST.block_for(seconds)


# The logos that are not known yet, or are due for a refresh, are looked up in
# the background, at the same pace, so that the list is complete shortly after
# a start and stays up to date even with little traffic. A beer is waited for at most this many times (one wait per interval).
LOGO_WARMUP_MAX_WAITS = 60

# Products waiting for a background lookup (by idProduit), in order, shared by
# the beers and the packs so that a request for one list does not make the
# other one wait for its next request.
_warmup_lock = threading.Lock()
_warmup_queue = []
_warmup_queued_ids = set()
_warmup_running = False


class LogoLookupDeferred(Exception):
    """The logo of a beer is not known yet and is not looked up right now."""


def slugify(value):
    if not value:
        return ""
    value = unicodedata.normalize("NFKD", value)
    value = value.encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^\w\s-]", "", value).strip().lower()
    return re.sub(r"[-\s]+", "-", value)


class BeerRefSchema(Schema):
    id = ms_fields.Int(allow_none=True)
    libelle = ms_fields.Str(allow_none=True)
    code = ms_fields.Str(allow_none=True)


class BeerSchema(Schema):
    idProduit = ms_fields.Int()
    nom = ms_fields.Str(allow_none=True)
    nomCommercial = ms_fields.Str(allow_none=True)
    slug = ms_fields.Str()
    imageUri = ms_fields.Str(allow_none=True)
    degreAlcool = ms_fields.Float(allow_none=True)
    categorie = ms_fields.Nested(BeerRefSchema, allow_none=True)
    type = ms_fields.Nested(BeerRefSchema, allow_none=True)
    couleur = ms_fields.Nested(BeerRefSchema, allow_none=True)
    description = ms_fields.Str(allow_none=True)
    amertume = ms_fields.Float(allow_none=True)


def _ref_payload(value):
    if not value or not isinstance(value, dict):
        return None
    return {
        "id": value.get("id"),
        "libelle": value.get("libelle"),
        "code": value.get("code"),
    }


def _beer_from_produit(produit, image_uri, detailed=False):
    nom = produit.get("nom") or produit.get("nomCommercial") or produit.get("libelle")
    beer = {
        "idProduit": produit.get("idProduit"),
        "nom": nom,
        "nomCommercial": produit.get("nomCommercial"),
        "slug": slugify(nom),
        "imageUri": image_uri,
        "degreAlcool": produit.get("degreAlcool"),
        "categorie": _ref_payload(produit.get("categorie")),
        "type": _ref_payload(produit.get("type")),
        "couleur": _ref_payload(produit.get("couleur")),
    }
    if detailed:
        description = produit.get("description") or ""
        beer["description"] = description.replace("\xa0", " ").replace("&nbsp;", " ")
        beer["amertume"] = produit.get("amertume")
    return beer


def _logo_web_uri(produit, in_background=False):
    """
    Absolute URL of the "logo_web" image of a beer, or None if it has none.

    The stock list does not carry the images linked to a product, so the
    product sheet is fetched from EasyBeer (one call per beer). To stay under
    EasyBeer's rate limit, the result is kept in an in-process cache and the
    lookups are spread out: when one is not allowed right now, the last known
    value is returned, or LogoLookupDeferred is raised if there is none (the
    beer is then left out until a later request). The same goes after a failed
    call, which also makes every lookup wait if EasyBeer says it is rate
    limiting us.

    With in_background=True (the background refresh), a lookup that is not
    allowed right now raises LogoLookupDeferred even when a value is known, so
    that the caller waits for its turn and the value does get refreshed.
    """
    id_produit = produit["idProduit"]
    fresh, image_uri = _LOGO_CACHE.get(id_produit)
    if fresh:
        return image_uri

    known, stale_image_uri = _LOGO_CACHE.get_stale(id_produit)
    needs_call = not (produit.get("images") or produit.get("imagesUrl"))

    if needs_call and _LOGO_CACHE.recently_failed(id_produit):
        if known:
            return stale_image_uri
        raise LogoLookupDeferred(id_produit)

    if needs_call and not _LOGO_LOOKUP_GATE.acquire():
        # A web request makes do with the last known logo; the background
        # refresh waits for its turn instead, so that it does refresh it.
        if known and not in_background:
            return stale_image_uri
        raise LogoLookupDeferred(id_produit)

    fiche = produit
    if needs_call:
        try:
            fiche = easybeer_client.get_produit(id_produit)
        except Exception as exc:
            _LOGO_CACHE.mark_failed(id_produit)
            response = getattr(exc, "response", None)
            wait = rate_limit_wait_seconds(
                getattr(response, "status_code", None), getattr(response, "text", "")
            )
            if wait:
                _block_easybeer(wait)
            if not known:
                raise
            LOGGER.warning(
                "EasyBeer lookup failed for beer %s, using its last known logo",
                id_produit,
                exc_info=True,
            )
            return stale_image_uri

    image_uri = easybeer_client.logo_web_url(fiche)
    _LOGO_CACHE.set(id_produit, image_uri)
    return image_uri


def _next_warmup_produit():
    """The next product to look up in the background, or None when done."""
    global _warmup_running
    with _warmup_lock:
        if not _warmup_queue:
            _warmup_running = False
            return None
        produit = _warmup_queue.pop(0)
        _warmup_queued_ids.discard(produit["idProduit"])
        return produit


def _warm_logos():
    """
    Look up, one at a time, the logos that are not known yet or are due for a
    refresh (thread body).
    """
    global _warmup_running
    try:
        while True:
            produit = _next_warmup_produit()
            if produit is None:
                return
            for _ in range(LOGO_WARMUP_MAX_WAITS):
                try:
                    _logo_web_uri(produit, in_background=True)
                    break
                except LogoLookupDeferred:
                    time.sleep(LOGO_LOOKUP_MIN_INTERVAL_SECONDS)
                except Exception:
                    LOGGER.exception(
                        "Could not fetch the logo of product %s from EasyBeer",
                        produit.get("idProduit"),
                    )
                    break
    except BaseException:
        with _warmup_lock:
            _warmup_running = False
        raise


def _start_logo_warmup(produits):
    """Queue products for a background lookup, starting the thread if needed."""
    global _warmup_running
    with _warmup_lock:
        for produit in produits:
            if produit["idProduit"] not in _warmup_queued_ids:
                _warmup_queued_ids.add(produit["idProduit"])
                _warmup_queue.append(produit)
        if _warmup_running or not _warmup_queue:
            return
        _warmup_running = True
    threading.Thread(target=_warm_logos, name="beer-logo-warmup", daemon=True).start()


def _list_easybeer_beers():
    return _list_published_produits(_STOCK_LIST, easybeer_client.list_brasserie_beers, "beer")


def _list_easybeer_packs():
    return _list_published_produits(_PACK_LIST, easybeer_client.list_packs, "pack")


def _list_published_produits(produit_list, loader, kind):
    """
    The products of a list (beers or packs) to show on the website: those with
    a "logo_web" image, sorted by name.
    """
    try:
        produits = produit_list.fetch(loader)
    except EasyBeerUnavailable:
        LOGGER.warning(
            "EasyBeer is not called right now (recent error or rate limiting) "
            "and no %s list is known yet",
            kind,
        )
        return []
    except Exception:
        LOGGER.exception("Could not fetch the %s list from EasyBeer", kind)
        return []

    published = []
    deferred = []
    for produit in produits:
        try:
            image_uri = _logo_web_uri(produit)
        except LogoLookupDeferred:
            LOGGER.debug(
                "Logo of %s %s not looked up yet, leaving it out for now",
                kind,
                produit.get("idProduit"),
            )
            deferred.append(produit)
            continue
        except Exception:
            LOGGER.exception(
                "Could not fetch the logo of %s %s from EasyBeer",
                kind,
                produit.get("idProduit"),
            )
            continue

        # Products without a "logo_web" image are not published on the website.
        if not image_uri:
            LOGGER.debug(
                "%s %s has no logo_web image, skipping", kind, produit.get("idProduit")
            )
            continue

        published.append(_beer_from_produit(produit, image_uri))

    # Products served with a logo that is due for a refresh are refreshed in
    # the background too, so that a removed logo is noticed even with little
    # traffic.
    due = [
        produit
        for produit in produits
        if produit not in deferred and not _LOGO_CACHE.get(produit["idProduit"])[0]
    ]
    if deferred or due:
        _start_logo_warmup(deferred + due)

    published.sort(key=lambda produit: (produit.get("nom") or "").lower())
    return published


def _find_beer_by_slug(slug):
    """A beer, or else a pack, by its slug: both use the same detail page."""
    for list_produits in (_list_easybeer_beers, _list_easybeer_packs):
        produits = list_produits()
        match = next((produit for produit in produits if produit.get("slug") == slug), None)
        if match:
            return match
    return None


class BeerList(MethodResource):
    """
    Return a list of beers
    """

    def get(self):
        return BeerSchema(many=True).dump(_list_easybeer_beers())


api_v1.register("/beers/", BeerList)


class PackList(MethodResource):
    """
    Return the list of packs (gift boxes), in the same format as the beers.
    Their details are given by /beers/<slug>.
    """

    def get(self):
        return BeerSchema(many=True).dump(_list_easybeer_packs())


api_v1.register("/packs/", PackList)


class BeerDetails(MethodResource):
    """
    Return details of a beer
    """

    def get(self, slug):
        match = _find_beer_by_slug(slug)
        if not match:
            raise NotFound

        # While EasyBeer is rate limiting us, or when the product sheet cannot
        # be fetched, the beer is shown with what the list knows (no
        # description) rather than answering 404.
        if _LOGO_LOOKUP_GATE.blocked():
            LOGGER.warning("EasyBeer is rate limiting us, showing %s without details", slug)
            return BeerSchema().dump(match)

        try:
            produit = easybeer_client.get_produit(match["idProduit"])
        except Exception as exc:
            response = getattr(exc, "response", None)
            wait = rate_limit_wait_seconds(
                getattr(response, "status_code", None), getattr(response, "text", "")
            )
            if wait:
                _block_easybeer(wait)
            LOGGER.exception(
                "Could not fetch beer detail from EasyBeer for %s, showing it without details",
                slug,
            )
            return BeerSchema().dump(match)

        image_uri = easybeer_client.logo_web_url(produit)
        # The product sheet was fetched anyway: keep what it says, so that a
        # beer whose logo was removed also leaves the list right away.
        _LOGO_CACHE.set(match["idProduit"], image_uri)
        if not image_uri:
            LOGGER.info("Beer %s has no logo_web image, not found", slug)
            raise NotFound

        return BeerSchema().dump(
            _beer_from_produit(produit, image_uri, detailed=True)
        )


api_v1.register("/beers/<slug>", BeerDetails)
