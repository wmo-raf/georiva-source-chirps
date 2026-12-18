"""CHIRPS derived-product declarations (ADR-0008).

CHIRPSDataFeed.get_derived_products() declares, per selected resolution, the
anomaly of the raw CHIRPS rainfall, which is published as it arrives. The normal
it reads is a product made from the plugin's templates, not declared here.
"""
from django.test import TestCase

from georiva.core.derived_products import InputRef
from georiva.organisations.testing import make_organisation
from georiva.core.models import Catalog, Collection

from georiva_source_chirps.constants import (
    anomaly_slug,
    climatology_slug,
    relative_anomaly_slug,
    source_slug,
)
from georiva_source_chirps.models import (
    CHIRPSDataFeed,
    CHIRPSDataFeedCollectionLink,
)


def _transient_feed(*selected_keys):
    feed = CHIRPSDataFeed(name="CHIRPS")
    feed._wizard_selected_keys = list(selected_keys)
    return feed


class SlugSchemeTests(TestCase):
    """The canonical CHIRPS collection-slug scheme — the single source the
    declarations (and, via injection, the recipes) build from."""

    def test_slug_helpers_follow_the_chirps_resolution_scheme(self):
        self.assertEqual(source_slug("monthly"), "chirps-monthly")
        self.assertEqual(climatology_slug("monthly"), "chirps-monthly-climatology")
        self.assertEqual(anomaly_slug("dekadal"), "chirps-dekadal-anomaly")
        self.assertEqual(
            relative_anomaly_slug("pentadal"), "chirps-pentadal-relative-anomaly"
        )


class DeclarationTests(TestCase):
    def test_declares_no_product_that_republishes_the_raw_rainfall(self):
        # The raw rainfall is published as it arrives; no product reads it only
        # to serve it again.
        feed = _transient_feed("chirps-monthly", "chirps-dekadal")

        recipes = {p.recipe_type for p in feed.get_derived_products()}

        self.assertEqual(recipes, {"chirps-anomaly"})

    def test_saved_feed_declares_the_same_products_as_the_transient_stash(self):
        catalog = Catalog.objects.create(
            organisation=make_organisation(), name="CHIRPS", slug="chirps", file_format="geotiff"
        )
        feed = CHIRPSDataFeed.objects.create(name="CHIRPS", catalog=catalog)
        collection = Collection.objects.create(
            catalog=catalog, slug="chirps-monthly", name="CHIRPS Monthly"
        )
        CHIRPSDataFeedCollectionLink.objects.create(
            data_feed=feed, collection=collection,
            definition_key="chirps-monthly", period="monthly",
        )

        saved = {(p.key, p.recipe_type) for p in feed.get_derived_products()}
        transient = {
            (p.key, p.recipe_type)
            for p in _transient_feed("chirps-monthly").get_derived_products()
        }

        self.assertEqual(saved, transient)
        self.assertEqual(saved, {("chirps-monthly-anomaly", "chirps-anomaly")})


class AnomalyProductTests(TestCase):
    def _anomaly(self, feed):
        return next(
            p for p in feed.get_derived_products()
            if p.recipe_type == "chirps-anomaly"
        )

    def test_declares_an_event_anomaly_product_per_resolution(self):
        product = self._anomaly(_transient_feed("chirps-monthly"))

        self.assertEqual(product.key, "chirps-monthly-anomaly")
        self.assertEqual(product.recipe_type, "chirps-anomaly")
        self.assertEqual(product.trigger_mode, "event")

    def test_consumes_the_raw_value_and_names_the_normals_collection_in_a_setting(self):
        product = self._anomaly(_transient_feed("chirps-monthly"))

        self.assertEqual(product.inputs, (InputRef(role="value", collection="chirps-monthly"),))
        (normal,) = product.config_schema
        self.assertEqual((normal.key, normal.type, normal.default), ("normal", "str", "chirps-monthly-climatology"))

    def test_emits_absolute_and_relative_anomaly_collections_without_baseline_years(self):
        product = self._anomaly(_transient_feed("chirps-monthly"))

        anomaly, relative = product.outputs
        self.assertEqual(
            (anomaly.role, anomaly.collection),
            ("anomaly", "chirps-monthly-anomaly"),
        )
        self.assertEqual(anomaly.title, "CHIRPS monthly anomaly")
        self.assertEqual(anomaly.visibility, "public")
        self.assertEqual(
            (relative.role, relative.collection),
            ("relative-anomaly", "chirps-monthly-relative-anomaly"),
        )
        self.assertEqual(relative.title, "CHIRPS monthly relative anomaly")
        # Both anomaly outputs carry human descriptions for the catalog.
        self.assertTrue(anomaly.description)
        self.assertTrue(relative.description)


class WizardPathRoutingRegressionTests(TestCase):
    """End-to-end guard: a CHIRPS feed provisioned through the *real* setup
    service (not hand-created collections) must dispatch a raw rainfall arrival
    to its anomaly product. Before the unified slug scheme the service produced
    a catalog-prefixed slug ('chirps-chirps-monthly') that never matched the
    declaration key ('chirps-monthly'), so the whole product chain sat inert —
    invisible to every test that hand-created the collection with the right slug.
    """

    def _monthly_definition(self):
        return next(
            d for d in CHIRPSDataFeed.get_collection_definitions()
            if d.key == "chirps-monthly"
        )

    def _provision(self):
        from georiva.sources.setup_service import SourceSetupService

        catalog = Catalog.objects.create(
            organisation=make_organisation(), name="CHIRPS", slug="chirps", file_format="geotiff"
        )
        service = SourceSetupService()
        feed, collections = service.provision(
            CHIRPSDataFeed,
            catalog=catalog,
            feed_name="CHIRPS Africa",
            selected_definitions=[(self._monthly_definition(), {})],
        )
        service.provision_derived_products(
            feed, [(p, {}, True) for p in feed.get_derived_products()]
        )
        return feed, collections[0]

    def test_provisioned_raw_collection_uses_the_declaration_key_as_its_slug(self):
        _feed, collection = self._provision()
        # The service-derived slug — not a hand-written literal — is the key the
        # products' InputRefs reference.
        self.assertEqual(collection.slug, "chirps-monthly")

    def test_a_raw_arrival_dispatches_to_the_anomaly(self):
        from unittest.mock import patch

        from georiva.sources.derivation_invocation import dispatch_for_input

        _feed, collection = self._provision()
        # A raw rainfall Item published into the raw collection. The trigger
        # carries the collection_id (ADR-0010 §3/§4) that dispatch matches
        # binding rows on. Patch the engine so we assert the routing decision,
        # not a full run.
        trigger = {
            "published_item_id": 4242,
            "collection_id": collection.pk,
            "collection_slug": collection.slug,
        }
        with patch("georiva.processing.engine.run", return_value=[]) as run:
            dispatch_for_input(trigger)

        matched = {c.args[0].type for c in run.call_args_list}
        self.assertIn("chirps-anomaly", matched)
