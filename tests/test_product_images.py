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
LogoCache = product_images.LogoCache
LookupGate = product_images.LookupGate
rate_limit_wait_seconds = product_images.rate_limit_wait_seconds
StaleOnErrorCache = product_images.StaleOnErrorCache
EasyBeerUnavailable = product_images.EasyBeerUnavailable
produits_of_categorie = product_images.produits_of_categorie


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


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class LogoCacheTest(unittest.TestCase):
    def make_cache(self, jitter=0.0):
        self.clock = FakeClock()
        return LogoCache(
            found_seconds=3600,
            missing_seconds=600,
            error_retry_seconds=30,
            clock=self.clock,
            jitter=lambda: jitter,
        )

    def test_unknown_key(self):
        cache = self.make_cache()
        self.assertEqual(cache.get(1), (False, None))
        self.assertEqual(cache.get_stale(1), (False, None))

    def test_found_logo_is_fresh_then_expires(self):
        cache = self.make_cache()
        cache.set(1, "https://x/logo_web.png")
        self.clock.now += 3599
        self.assertEqual(cache.get(1), (True, "https://x/logo_web.png"))
        self.clock.now += 2
        self.assertEqual(cache.get(1), (False, None))

    def test_missing_logo_is_cached_for_less_time(self):
        cache = self.make_cache()
        cache.set(1, None)
        self.clock.now += 599
        self.assertEqual(cache.get(1), (True, None))
        self.clock.now += 2
        self.assertEqual(cache.get(1), (False, None))

    def test_jitter_adds_up_to_fifty_percent(self):
        cache = self.make_cache(jitter=1.0)
        cache.set(1, None)
        self.clock.now += 899
        self.assertEqual(cache.get(1), (True, None))
        self.clock.now += 2
        self.assertEqual(cache.get(1), (False, None))

    def test_expired_value_is_still_available_as_stale(self):
        cache = self.make_cache()
        cache.set(1, "https://x/logo_web.png")
        self.clock.now += 10000
        self.assertEqual(cache.get(1), (False, None))
        self.assertEqual(cache.get_stale(1), (True, "https://x/logo_web.png"))

    def test_stale_value_can_be_none(self):
        cache = self.make_cache()
        cache.set(1, None)
        self.clock.now += 10000
        self.assertEqual(cache.get_stale(1), (True, None))

    def test_failed_lookup_is_remembered_for_a_short_while(self):
        cache = self.make_cache()
        self.assertFalse(cache.recently_failed(1))
        cache.mark_failed(1)
        self.assertTrue(cache.recently_failed(1))
        self.assertFalse(cache.recently_failed(2))
        self.clock.now += 29
        self.assertTrue(cache.recently_failed(1))
        self.clock.now += 2
        self.assertFalse(cache.recently_failed(1))

    def test_failure_does_not_touch_the_stored_value(self):
        cache = self.make_cache()
        cache.set(1, "https://x/logo_web.png")
        self.clock.now += 10000
        cache.mark_failed(1)
        self.assertEqual(cache.get_stale(1), (True, "https://x/logo_web.png"))

    def test_entries_are_independent(self):
        cache = self.make_cache()
        cache.set(1, "https://x/a.png")
        cache.set(2, None)
        self.assertEqual(cache.get(1), (True, "https://x/a.png"))
        self.assertEqual(cache.get(2), (True, None))


class LookupGateTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.gate = LookupGate(min_interval_seconds=1.0, clock=self.clock)

    def test_first_lookup_is_allowed(self):
        self.assertTrue(self.gate.acquire())

    def test_lookups_are_spread_out(self):
        self.assertTrue(self.gate.acquire())
        self.assertFalse(self.gate.acquire())
        self.clock.now += 0.9
        self.assertFalse(self.gate.acquire())
        self.clock.now += 0.2
        self.assertTrue(self.gate.acquire())

    def test_a_burst_only_lets_one_lookup_through(self):
        allowed = [self.gate.acquire() for _ in range(15)]
        self.assertEqual(allowed.count(True), 1)

    def test_refused_attempts_do_not_push_the_next_one_back(self):
        self.assertTrue(self.gate.acquire())
        for _ in range(10):
            self.clock.now += 0.09
            self.gate.acquire()
        self.clock.now += 0.2
        self.assertTrue(self.gate.acquire())

    def test_block_for_refuses_everything_meanwhile(self):
        self.gate.block_for(300)
        self.clock.now += 299
        self.assertFalse(self.gate.acquire())
        self.clock.now += 2
        self.assertTrue(self.gate.acquire())

    def test_a_short_block_does_not_shorten_a_longer_one(self):
        self.gate.block_for(300)
        self.gate.block_for(10)
        self.clock.now += 100
        self.assertFalse(self.gate.acquire())

    def test_blocked_only_during_a_block(self):
        self.assertFalse(self.gate.blocked())
        self.gate.acquire()
        # The spacing between lookups is not a block.
        self.assertFalse(self.gate.blocked())
        self.gate.block_for(300)
        self.assertTrue(self.gate.blocked())
        self.clock.now += 301
        self.assertFalse(self.gate.blocked())


class FakeResponse:
    def __init__(self, status_code, text):
        self.status_code = status_code
        self.text = text


class FakeHTTPError(Exception):
    def __init__(self, status_code, text):
        super().__init__("{0} Client Error".format(status_code))
        self.response = FakeResponse(status_code, text)


BAN_TEXT = "You are currently banned. Try again in 298 seconds"


class Loader:
    """Stands for an EasyBeer call: returns or raises what it is given."""

    def __init__(self):
        self.calls = 0
        self.result = None
        self.error = None

    def __call__(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class StaleOnErrorCacheTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.rate_limited = []
        self.cache = StaleOnErrorCache(
            fresh_seconds=60,
            error_retry_seconds=30,
            on_rate_limited=self.rate_limited.append,
            clock=self.clock,
        )
        self.loader = Loader()

    def test_first_fetch_calls_easybeer(self):
        self.loader.result = ["a"]
        self.assertEqual(self.cache.fetch(self.loader), ["a"])
        self.assertEqual(self.loader.calls, 1)

    def test_burst_of_page_views_makes_a_single_call(self):
        self.loader.result = ["a"]
        for _ in range(20):
            self.cache.fetch(self.loader)
        self.assertEqual(self.loader.calls, 1)

    def test_value_is_refreshed_once_too_old(self):
        self.loader.result = ["a"]
        self.cache.fetch(self.loader)
        self.clock.now += 59
        self.loader.result = ["b"]
        self.assertEqual(self.cache.fetch(self.loader), ["a"])
        self.clock.now += 2
        self.assertEqual(self.cache.fetch(self.loader), ["b"])
        self.assertEqual(self.loader.calls, 2)

    def test_error_keeps_the_last_value(self):
        self.loader.result = ["a"]
        self.cache.fetch(self.loader)
        self.clock.now += 61
        self.loader.error = FakeHTTPError(500, "Internal error")
        self.assertEqual(self.cache.fetch(self.loader), ["a"])

    def test_error_without_value_is_raised(self):
        self.loader.error = FakeHTTPError(500, "Internal error")
        with self.assertRaises(FakeHTTPError):
            self.cache.fetch(self.loader)

    def test_easybeer_is_left_alone_after_an_error(self):
        self.loader.error = FakeHTTPError(500, "Internal error")
        with self.assertRaises(FakeHTTPError):
            self.cache.fetch(self.loader)
        self.clock.now += 29
        with self.assertRaises(EasyBeerUnavailable):
            self.cache.fetch(self.loader)
        self.assertEqual(self.loader.calls, 1)
        self.clock.now += 2
        self.loader.error = None
        self.loader.result = ["a"]
        self.assertEqual(self.cache.fetch(self.loader), ["a"])
        self.assertEqual(self.loader.calls, 2)

    def test_ban_is_waited_out_with_the_last_value(self):
        self.loader.result = ["a"]
        self.cache.fetch(self.loader)
        self.clock.now += 61
        self.loader.error = FakeHTTPError(400, BAN_TEXT)
        self.assertEqual(self.cache.fetch(self.loader), ["a"])
        # During the whole ban: the last list, and no call to EasyBeer.
        for _ in range(10):
            self.clock.now += 29
            self.assertEqual(self.cache.fetch(self.loader), ["a"])
        self.assertEqual(self.loader.calls, 2)
        self.clock.now += 10
        self.loader.error = None
        self.loader.result = ["b"]
        self.assertEqual(self.cache.fetch(self.loader), ["b"])

    def test_ban_is_reported_to_the_other_callers(self):
        self.loader.error = FakeHTTPError(400, BAN_TEXT)
        with self.assertRaises(FakeHTTPError):
            self.cache.fetch(self.loader)
        self.assertEqual(self.rate_limited, [298])

    def test_ordinary_error_is_not_reported_as_rate_limiting(self):
        self.loader.error = FakeHTTPError(500, "Internal error")
        with self.assertRaises(FakeHTTPError):
            self.cache.fetch(self.loader)
        self.assertEqual(self.rate_limited, [])

    def test_block_for_from_outside(self):
        # A ban seen by another call (a logo lookup) also stops the stock list.
        self.loader.result = ["a"]
        self.cache.fetch(self.loader)
        self.cache.block_for(300)
        self.clock.now += 100
        self.assertEqual(self.cache.fetch(self.loader), ["a"])
        self.assertEqual(self.loader.calls, 1)
        self.clock.now += 201
        self.cache.fetch(self.loader)
        self.assertEqual(self.loader.calls, 2)

    def test_block_without_value_raises_unavailable(self):
        self.cache.block_for(300)
        with self.assertRaises(EasyBeerUnavailable):
            self.cache.fetch(self.loader)
        self.assertEqual(self.loader.calls, 0)

    def test_an_empty_list_is_a_value(self):
        self.loader.result = []
        self.assertEqual(self.cache.fetch(self.loader), [])
        self.cache.fetch(self.loader)
        self.assertEqual(self.loader.calls, 1)


class RateLimitWaitSecondsTest(unittest.TestCase):
    def test_ban_message_gives_the_wait(self):
        text = (
            "Limit of 10 requests per second reached. "
            "You are currently banned. Try again in 298 seconds"
        )
        self.assertEqual(rate_limit_wait_seconds(400, text), 298)

    def test_wait_is_capped(self):
        self.assertEqual(rate_limit_wait_seconds(400, "Try again in 99999 seconds"), 600)

    def test_too_many_requests_without_a_delay(self):
        self.assertEqual(rate_limit_wait_seconds(429, "Too many requests"), 10)

    def test_unrelated_errors_do_not_block(self):
        self.assertEqual(rate_limit_wait_seconds(500, "Internal error"), 0)
        self.assertEqual(rate_limit_wait_seconds(404, ""), 0)
        self.assertEqual(rate_limit_wait_seconds(None, None), 0)


def produit(id_produit, libelle=None, **extra):
    p = {"idProduit": id_produit, "nom": "P%s" % id_produit}
    if libelle is not None:
        p["categorie"] = {"id": 1, "libelle": libelle}
    p.update(extra)
    return p


class ProduitsOfCategorieTest(unittest.TestCase):
    def test_keeps_only_the_category(self):
        produits = [produit(1, "Packs"), produit(2, "Permanente"), produit(3, "Packs")]
        self.assertEqual(
            [p["idProduit"] for p in produits_of_categorie(produits, "Packs")], [1, 3]
        )

    def test_name_ignores_case_and_spaces(self):
        produits = [produit(1, " packs "), produit(2, "PACKS")]
        self.assertEqual(len(produits_of_categorie(produits, "Packs")), 2)

    def test_leaves_out_deleted_products(self):
        produits = [produit(1, "Packs", supprime=True), produit(2, "Packs", supprime=False)]
        self.assertEqual(
            [p["idProduit"] for p in produits_of_categorie(produits, "Packs")], [2]
        )

    def test_products_without_category(self):
        produits = [produit(1), produit(2, None, categorie=None), {"categorie": "Packs"}, None]
        self.assertEqual(produits_of_categorie(produits, "Packs"), [])

    def test_empty_or_missing_list(self):
        self.assertEqual(produits_of_categorie([], "Packs"), [])
        self.assertEqual(produits_of_categorie(None, "Packs"), [])

    def test_other_names_do_not_match(self):
        produits = [produit(1, "Pack"), produit(2, "Packs cadeaux")]
        self.assertEqual(produits_of_categorie(produits, "Packs"), [])


if __name__ == "__main__":
    unittest.main()
