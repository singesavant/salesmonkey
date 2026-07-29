# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import logging
import re
import unicodedata

from werkzeug.exceptions import NotFound

from flask_apispec import MethodResource
from marshmallow import Schema, fields as ms_fields

from ..easybeer import easybeer_client
from ..rest import api_v1

from salesmonkey import cache

LOGGER = logging.getLogger(__name__)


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


def _beer_from_produit(produit, detailed=False):
    nom = produit.get("nom") or produit.get("nomCommercial") or produit.get("libelle")
    beer = {
        "idProduit": produit.get("idProduit"),
        "nom": nom,
        "nomCommercial": produit.get("nomCommercial"),
        "slug": slugify(nom),
        "imageUri": easybeer_client.absolute_image_url(produit.get("imageUri")),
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


def _list_easybeer_beers():
    try:
        produits = easybeer_client.list_brasserie_beers()
    except Exception:
        LOGGER.exception("Could not fetch beers from EasyBeer")
        return []

    beers = [_beer_from_produit(produit) for produit in produits]
    beers.sort(key=lambda beer: (beer.get("nom") or "").lower())
    return beers


@cache.memoize(timeout=60)
def _cached_easybeer_beers():
    return _list_easybeer_beers()


def _find_beer_by_slug(slug):
    beers = _cached_easybeer_beers()
    match = next((beer for beer in beers if beer.get("slug") == slug), None)
    if match:
        return match
    # Retry once without cache in case the first EasyBeer call failed/raced.
    cache.delete_memoized(_cached_easybeer_beers)
    beers = _cached_easybeer_beers()
    return next((beer for beer in beers if beer.get("slug") == slug), None)


class BeerList(MethodResource):
    """
    Return a list of beers
    """

    def get(self):
        return BeerSchema(many=True).dump(_cached_easybeer_beers())


api_v1.register("/beers/", BeerList)


class BeerDetails(MethodResource):
    """
    Return details of a beer
    """

    def get(self, slug):
        match = _find_beer_by_slug(slug)
        if not match:
            raise NotFound

        try:
            produit = easybeer_client.get_produit(match["idProduit"])
        except Exception:
            LOGGER.exception("Could not fetch beer detail from EasyBeer for %s", slug)
            raise NotFound

        return BeerSchema().dump(_beer_from_produit(produit, detailed=True))


api_v1.register("/beers/<slug>", BeerDetails)
