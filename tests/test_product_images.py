import importlib.util
import pathlib
import unittest

# The module is loaded by path on purpose: importing it through the
# "salesmonkey" package would start the Flask app, which needs
# instance/settings.cfg (EasyBeer credentials).
_MODULE_PATH = (
    pathlib.Path(__file__).resolve().parent.parent / "salesmonkey" / "product_images.py"
)
_spec = importlib.util.spec_from_file_location("product_images", _MODULE_PATH)
product_images = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(product_images)

find_logo_web_uri = product_images.find_logo_web_uri
is_logo_web_name = product_images.is_logo_web_name


class IsLogoWebNameTest(unittest.TestCase):
    def test_any_extension(self):
        for name in ("logo_web.png", "logo_web.jpg", "logo_web.jpeg", "logo_web"):
            self.assertTrue(is_logo_web_name(name), name)

    def test_case_insensitive(self):
        self.assertTrue(is_logo_web_name("LOGO_WEB.PNG"))
        self.assertTrue(is_logo_web_name("Logo_Web.jpeg"))

    def test_marker_inside_a_longer_name(self):
        self.assertTrue(is_logo_web_name("ipa_logo_web_2024.png"))

    def test_other_names(self):
        for name in ("logo.png", "logo_print.png", "web.png", "", None):
            self.assertFalse(is_logo_web_name(name), name)


class FindLogoWebUriTest(unittest.TestCase):
    def test_no_images(self):
        self.assertIsNone(find_logo_web_uri({}))
        self.assertIsNone(find_logo_web_uri({"images": None}))
        self.assertIsNone(find_logo_web_uri({"images": []}))

    def test_no_logo_web_among_images(self):
        produit = {
            "images": [
                {"nom": "etiquette.png", "uri": "/files/1"},
                {"nom": "logo.jpg", "uri": "/files/2"},
            ]
        }
        self.assertIsNone(find_logo_web_uri(produit))

    def test_png_and_jpeg(self):
        png = {"images": [{"nom": "logo_web.png", "uri": "/files/png"}]}
        jpeg = {"images": [{"nom": "logo_web.jpeg", "uri": "/files/jpeg"}]}
        self.assertEqual(find_logo_web_uri(png), "/files/png")
        self.assertEqual(find_logo_web_uri(jpeg), "/files/jpeg")

    def test_picks_logo_web_among_several_images(self):
        produit = {
            "images": [
                {"nom": "etiquette.png", "uri": "/files/1"},
                {"nom": "Logo_Web.JPG", "uri": "/files/2"},
                {"nom": "photo.jpg", "uri": "/files/3"},
            ]
        }
        self.assertEqual(find_logo_web_uri(produit), "/files/2")

    def test_first_logo_web_wins(self):
        produit = {
            "images": [
                {"nom": "logo_web.png", "uri": "/files/first"},
                {"nom": "logo_web.jpg", "uri": "/files/second"},
            ]
        }
        self.assertEqual(find_logo_web_uri(produit), "/files/first")

    def test_absolute_uri_is_returned_as_is(self):
        produit = {
            "images": [{"nom": "logo_web.png", "uri": "https://cdn.example.com/a.png"}]
        }
        self.assertEqual(find_logo_web_uri(produit), "https://cdn.example.com/a.png")

    def test_falls_back_on_urlexterne_when_no_uri(self):
        produit = {
            "images": [
                {"nom": "logo_web.png", "uri": None, "urlExterne": "https://x.test/l.png"}
            ]
        }
        self.assertEqual(find_logo_web_uri(produit), "https://x.test/l.png")

    def test_skips_logo_web_without_any_uri(self):
        produit = {
            "images": [
                {"nom": "logo_web.png"},
                {"nom": "logo_web.jpg", "uri": "/files/ok"},
            ]
        }
        self.assertEqual(find_logo_web_uri(produit), "/files/ok")

    def test_ignores_malformed_entries(self):
        produit = {"images": [None, "logo_web.png", {"nom": None}, {"uri": "/x"}]}
        self.assertIsNone(find_logo_web_uri(produit))

    def test_images_url_fallback(self):
        produit = {
            "images": [],
            "imagesUrl": [
                "https://api.test/files/etiquette.png",
                "https://api.test/files/logo_web.png?v=3",
            ],
        }
        self.assertEqual(
            find_logo_web_uri(produit), "https://api.test/files/logo_web.png?v=3"
        )

    def test_images_url_without_logo_web(self):
        produit = {"imagesUrl": ["https://api.test/files/etiquette.png"]}
        self.assertIsNone(find_logo_web_uri(produit))

    def test_images_take_precedence_over_images_url(self):
        produit = {
            "images": [{"nom": "logo_web.png", "uri": "/files/from-images"}],
            "imagesUrl": ["https://api.test/files/logo_web.png"],
        }
        self.assertEqual(find_logo_web_uri(produit), "/files/from-images")


if __name__ == "__main__":
    unittest.main()
