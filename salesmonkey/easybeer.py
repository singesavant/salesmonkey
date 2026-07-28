from datetime import datetime, time
import logging
import re
import time as time_module

import requests
from requests.auth import HTTPBasicAuth

from salesmonkey import app

LOGGER = logging.getLogger(__name__)

DEALER_CLIENT_TYPE_IDS = [20902, 21688, 21683, 21989, 8167, 21794, 22007, 22010]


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
                response.raise_for_status()
                return response.json()

            wait_seconds = 1 + attempt
            match = re.search(r"Try again in (\d+) seconds", response.text)
            if match:
                wait_seconds = int(match.group(1))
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
            "Autres organismes",
            "Pro - sans douane",
        }


easybeer_client = EasyBeerClient(
    app.config["EASYBEER_API_HOST"],
    app.config["EASYBEER_API_USERNAME"],
    app.config["EASYBEER_API_PASSWORD"],
)
