import coloredlogs

from flask import Flask
from flask_cors import CORS
from flask_marshmallow import Marshmallow

from .utils import ResourceCache

import sentry_sdk
from sentry_sdk.integrations.flask import FlaskIntegration

app = Flask("salesmonkey", instance_relative_config=True)

app.config.from_pyfile("settings.cfg")

if "SENTRY_DSN" in app.config:
    sentry_sdk.init(dsn=app.config["SENTRY_DSN"], integrations=[FlaskIntegration()])

if app.config["DEBUG"]:
    coloredlogs.install(level="DEBUG")
else:
    coloredlogs.install(level="INFO")

ma = Marshmallow(app)

cache = ResourceCache()

cors = CORS(app, resources={r"/*": {"origins": "*"}}, supports_credentials=True)

from .rest import api_v1, specs as api_specs

from . import (
    beers,
    dealers,
)

api_specs.init_app(app)
api_v1.init_app(app)
cache.init_app(app)
