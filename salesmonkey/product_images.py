"""
Helpers to pick the right image among the ones linked to an EasyBeer product.

This module has no dependency on the Flask application on purpose, so that it
can be tested without an instance/settings.cfg file.
"""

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
