from datetime import datetime, time
import logging
import re
import time as time_module

import requests
from requests.auth import HTTPBasicAuth

from salesmonkey import app
from salesmonkey.product_images import find_logo_web_uri, produits_of_categorie

LOGGER = logging.getLogger(__name__)

DEALER_CLIENT_TYPE_IDS = [20902, 21688, 21683, 21989, 8167, 21794, 22007, 22010]
ENTREPOT_BRASSERIE_ID = 2770
PRODUIT_CATEGORIE_PERMANENTE_ID = 2981
PRODUIT_CATEGORIE_EPHEMERE_ID = 2982
PRODUIT_CATEGORIE_IDS = [PRODUIT_CATEGORIE_PERMANENTE_ID, PRODUIT_CATEGORIE_EPHEMERE_ID]

# The packs are products of this category. They are not kept in stock, so they
# are taken from the list of all the products rather than from the stock.
PRODUIT_CATEGORIE_PACKS_LIBELLE = "Packs"

# A rate-limited call is retried only if EasyBeer asks to wait at most this
# long. A longer wait (a ban of several minutes) is not slept through inside a
# web request: the error is raised so that the callers stay away from EasyBeer
# meanwhile (see product_images.rate_limit_wait_seconds).
MAX_RETRY_WAIT_SECONDS = 5

# How much of an EasyBeer error answer is written to the logs.
LOGGED_ERROR_BODY_CHARS = 300


class EasyBeerClient:
    def __init__(self, host, username, password):
        self.host = host.rstrip("/")
        self._last_request_at = 0.0
        self._min_interval_seconds = 0.15
        self.session = requests.Session()
        self.session.auth = HTTPBasicAuth(username, password)
        self.session.headers.update(
            {
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            }
        )

    def _request(self, method, path, params=None, json=None):
        for attempt in range(3):
            elapsed = time_module.monotonic() - self._last_request_at
            if elapsed < self._min_interval_seconds:
                time_module.sleep(self._min_interval_seconds - elapsed)

            response = self.session.request(
                method,
                "{0}{1}".format(self.host, path),
                params=params,
                json=json,
            )
            self._last_request_at = time_module.monotonic()
            if response.status_code != 429:
                if response.status_code >= 400:
                    LOGGER.warning(
                        "EasyBeer answered %s to %s %s: %s",
                        response.status_code,
                        method,
                        path,
                        (response.text or "")[:LOGGED_ERROR_BODY_CHARS],
                    )
                response.raise_for_status()
                return response.json()

            wait_seconds = 1 + attempt
            match = re.search(r"Try again in (\d+) seconds", response.text or "")
            if match:
                wait_seconds = int(match.group(1))
            if wait_seconds > MAX_RETRY_WAIT_SECONDS:
                LOGGER.warning(
                    "EasyBeer rate limited request to %s, not retrying (asked to wait %ss): %s",
                    path,
                    wait_seconds,
                    (response.text or "")[:LOGGED_ERROR_BODY_CHARS],
                )
                break
            LOGGER.warning("EasyBeer rate limited request to %s, retrying in %ss", path, wait_seconds)
            time_module.sleep(wait_seconds)

        response.raise_for_status()
        return response.json()

    def _build_client_filter(self, since_date, client_type_ids=None):
        now = datetime.utcnow()
        return {
            "recherche": "",
            "codePostal": "",
            "pays": "",
            "telephone": "",
            "email": "",
            "provenance": "",
            "tags": "",
            "modesPaiement": [],
            "notations": [],
            "idsProduits": [],
            "idsContenants": [],
            "idsClientsTypes": client_type_ids or [],
            "idsClientsTournees": [],
            "idsClientsDistributeurs": [],
            "modesPaiementSpecifiques": False,
            "supprime": False,
            "dateDebutDerniereCommande": datetime.combine(
                since_date, now.time()
            ).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "dateFinDerniereCommande": now.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        }

    def list_clients(self, page, page_size, filters, sort="nom", mode=""):
        params = {
            "numeroPage": page,
            "nombreParPage": page_size,
            "colonneTri": sort,
        }
        if mode:
            params["mode"] = mode

        return self._request(
            "POST",
            "/parametres/client/liste",
            params=params,
            json=filters,
        )

    def list_recent_dealer_clients(self, since_date, client_type_ids=None):
        filters = self._build_client_filter(since_date, client_type_ids=client_type_ids)
        page = 1
        total_pages = 1
        clients = []

        while page <= total_pages:
            data = self.list_clients(page, 30, filters)
            clients.extend(data.get("liste", []))
            total_pages = data.get("totalPages", 0) or 0
            page += 1

        return clients

    def list_stock_produits(self, filters=None):
        body = {
            "idsEntrepots": [ENTREPOT_BRASSERIE_ID],
            "idsProduitsCategories": PRODUIT_CATEGORIE_IDS,
            "statusStock": "actif",
            "masquerStocksVides": False,
            "typeConsolidation": "produit",
        }
        if filters:
            body.update(filters)
        return self._request("POST", "/stock/produits", json=body)

    def get_produit(self, produit_id):
        return self._request("GET", "/parametres/produit/edition/{0}".format(produit_id))

    @staticmethod
    def iter_stock_produits(consolidation):
        for node in consolidation.get("consolidationsFilles") or []:
            yield from EasyBeerClient._walk_stock_produits(node)

    @staticmethod
    def _walk_stock_produits(node):
        produit = node.get("produit") or {}
        if produit.get("idProduit"):
            yield produit
        for child in node.get("consolidationsFilles") or []:
            yield from EasyBeerClient._walk_stock_produits(child)

    @staticmethod
    def unique_stock_produits(consolidation):
        products = {}
        for produit in EasyBeerClient.iter_stock_produits(consolidation):
            products[produit["idProduit"]] = produit
        return list(products.values())

    def absolute_image_url(self, image_uri):
        if not image_uri:
            return None
        if image_uri.startswith("http://") or image_uri.startswith("https://"):
            return image_uri
        return "{0}/{1}".format(self.host, image_uri.lstrip("/"))

    def logo_web_url(self, produit):
        """
        Absolute URL of the "logo_web" image linked to a product, or None.
        """
        return self.absolute_image_url(find_logo_web_uri(produit))

    def is_dealer_type(self, client_type):
        if not client_type:
            return False

        label = (client_type.get("libelle") or "").strip()
        parent = (client_type.get("libelleParent") or "").strip()

        if label in {"Grand public", "Ex Works"}:
            return False

        return parent == "Pro" or label in {
            "Bar",
            "Caviste",
            "Restaurant",
            "Supermarché",
            "Distributeur",
            "Distributeur - sans douane",
            "Brasserie",
            "Torréfacteur",
            "Pro - sans douane",
        }

    def list_brasserie_beers(self):
        consolidation = self.list_stock_produits()
        return self.unique_stock_produits(consolidation)

    def list_all_produits(self):
        """Every product (all categories), without their images."""
        return self._request("GET", "/parametres/produit/liste/all") or []

    def list_packs(self):
        return produits_of_categorie(
            self.list_all_produits(), PRODUIT_CATEGORIE_PACKS_LIBELLE
        )


easybeer_client = EasyBeerClient(
    app.config["EASYBEER_API_HOST"],
    app.config["EASYBEER_API_USERNAME"],
    app.config["EASYBEER_API_PASSWORD"],
)
