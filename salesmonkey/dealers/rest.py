from datetime import date, timedelta
import logging

from flask_apispec import marshal_with, MethodResource
from marshmallow import Schema, fields

from salesmonkey import cache

from ..rest import api_v1
from ..easybeer import DEALER_CLIENT_TYPE_IDS, easybeer_client

LOGGER = logging.getLogger(__name__)


class DealerReferenceSchema(Schema):
    name = fields.Str()
    kind = fields.Str()


class DealerSchema(Schema):
    name = fields.Str()
    address = fields.Str()
    spot_type = fields.Str()
    position_lat = fields.Float()
    position_lng = fields.Float()
    references = fields.Nested(DealerReferenceSchema)


@marshal_with(DealerSchema(many=True))
class DealerList(MethodResource):
    """
    List dealers
    """

    @cache.memoize(timeout=60 * 60 * 12)
    def get(self):
        three_months_ago = date.today() - timedelta(days=90)
        dealer_list = {}
        try:
            client_list = easybeer_client.list_recent_dealer_clients(
                three_months_ago, client_type_ids=DEALER_CLIENT_TYPE_IDS
            )
        except Exception:
            LOGGER.exception("Could not fetch dealers from EasyBeer")
            return []

        for client in client_list:
            client_id = client.get("idClient")
            if not client_id or client_id in dealer_list:
                continue

            client_type = client.get("type") or {}
            if not easybeer_client.is_dealer_type(client_type):
                continue

            dealer = DealerSchema()
            dealer.name = client.get("nom")
            dealer.spot_type = client_type.get("libelle")
            client_address = client.get("adresse") or {}
            dealer.address = client_address.get("complete")
            dealer.position_lat = client_address.get("latitude")
            dealer.position_lng = client_address.get("longitude")

            if dealer.address:
                dealer_list[client_id] = dealer

        return [d for d in dealer_list.values()]


api_v1.register("/dealers/", DealerList)
