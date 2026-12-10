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
# extra of up to 50%, see LogoCache). A missing logo is kept for less time so
# that a logo freshly added in EasyBeer shows up quickly.
LOGO_CACHE_FOUND_SECONDS = 60 * 60
LOGO_CACHE_MISSING_SECONDS = 10 * 60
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
STOCK_LIST_FRESH_SECONDS = 60
STOCK_LIST_ERROR_RETRY_SECONDS = 30

_STOCK_LIST = StaleOnErrorCache(
    fresh_seconds=STOCK_LIST_FRESH_SECONDS,
    error_retry_seconds=STOCK_LIST_ERROR_RETRY_SECONDS,
    on_rate_limited=_LOGO_LOOKUP_GATE.block_for,
)


def _block_easybeer(seconds):
    """Stop every EasyBeer call made for the beers for `seconds` seconds."""
    _LOGO_LOOKUP_GATE.block_for(seconds)
    _STOCK_LIST.block_for(seconds)


# The logos that are not known yet are looked up in the background, at the same
# pace, so that the list is complete shortly after a start even with little
# traffic. A beer is waited for at most this many times (one wait per interval).
LOGO_WARMUP_MAX_WAITS = 60

_warmup_lock = threading.Lock()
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


def _logo_web_uri(produit):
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
    """
    id_produit = produit["idProduit"]
    fresh, image_uri = _LOGO_CACHE.get(id_produit)
    if fresh:
        return image_uri

    known, stale_image_uri = _LOGO_CACHE.get_stale(id_produit)
    needs_call = not (produit.get("images") or produit.get("imagesUrl"))

    if needs_call and (
        _LOGO_CACHE.recently_failed(id_produit) or not _LOGO_LOOKUP_GATE.acquire()
    ):
        if known:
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


def _warm_logos(produits):
    """Look up, one at a time, the logos that are not known yet (thread body)."""
    global _warmup_running
    try:
        for produit in produits:
            for _ in range(LOGO_WARMUP_MAX_WAITS):
                try:
                    _logo_web_uri(produit)
                    break
                except LogoLookupDeferred:
                    time.sleep(LOGO_LOOKUP_MIN_INTERVAL_SECONDS)
                except Exception:
                    LOGGER.exception(
                        "Could not fetch the logo of beer %s from EasyBeer",
                        produit.get("idProduit"),
                    )
                    break
    finally:
        with _warmup_lock:
            _warmup_running = False


def _start_logo_warmup(produits):
    global _warmup_running
    with _warmup_lock:
        if _warmup_running:
            return
        _warmup_running = True
    threading.Thread(
        target=_warm_logos, args=(produits,), name="beer-logo-warmup", daemon=True
    ).start()


def _list_easybeer_beers():
    try:
        produits = _STOCK_LIST.fetch(easybeer_client.list_brasserie_beers)
    except EasyBeerUnavailable:
        LOGGER.warning(
            "EasyBeer is not called right now (recent error or rate limiting) "
            "and no beer list is known yet"
        )
        return []
    except Exception:
        LOGGER.exception("Could not fetch beers from EasyBeer")
        return []

    beers = []
    deferred = []
    for produit in produits:
        try:
            image_uri = _logo_web_uri(produit)
        except LogoLookupDeferred:
            LOGGER.debug(
                "Logo of beer %s not looked up yet, leaving it out for now",
                produit.get("idProduit"),
            )
            deferred.append(produit)
            continue
        except Exception:
            LOGGER.exception(
                "Could not fetch the logo of beer %s from EasyBeer",
                produit.get("idProduit"),
            )
            continue

        # Beers without a "logo_web" image are not published on the website.
        if not image_uri:
            LOGGER.debug("Beer %s has no logo_web image, skipping", produit.get("idProduit"))
            continue

        beers.append(_beer_from_produit(produit, image_uri))

    if deferred:
        _start_logo_warmup(deferred)

    beers.sort(key=lambda beer: (beer.get("nom") or "").lower())
    return beers


def _find_beer_by_slug(slug):
    beers = _list_easybeer_beers()
    return next((beer for beer in beers if beer.get("slug") == slug), None)


class BeerList(MethodResource):
    """
    Return a list of beers
    """

    def get(self):
        return BeerSchema(many=True).dump(_list_easybeer_beers())


api_v1.register("/beers/", BeerList)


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
        if not image_uri:
            LOGGER.info("Beer %s has no logo_web image, not found", slug)
            raise NotFound

        return BeerSchema().dump(
            _beer_from_produit(produit, image_uri, detailed=True)
        )


api_v1.register("/beers/<slug>", BeerDetails)
