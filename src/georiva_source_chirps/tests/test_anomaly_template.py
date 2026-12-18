"""The CHIRPS anomaly is a product template run per arrival (GeoRiva ADR 0066 §9, §10, §22; wmo-raf/georiva#1025).

Each newly arrived period is compared with the normal of its calendar slot, made by
a product of the normal template, as an absolute anomaly in mm and a relative one
without a unit: two collections. The outputs match what the old anomaly recipe made
(the reference arrays saved in the spike, wmo-raf/georiva#1018).
"""

from unittest import mock

import numpy as np
from django.contrib.auth import get_user_model
from django.urls import reverse

from georiva.core import values
from georiva.core.models import Asset, Collection, Item
from georiva.events.context import ensure_context
from georiva.organisations.testing import dial_org
from georiva.processing import products
from georiva.processing.models import DerivedProduct
from georiva.processing.tests.workflow_data import (
    ARRIVING,
    CHIRPS_REFERENCE,
    DEKAD_16,
    DEKAD_17,
    PublishedDekadalRainfall,
    arrive,
)
from georiva.processing.workflows.templates import template_catalogue

from georiva_source_chirps.constants import anomaly_slug, climatology_slug, source_slug

NORMAL = "chirps:dekadal-normal"
ANOMALY = "chirps:dekadal-anomaly"


def _run_inline(**kwargs):
    """A product's unit task, run where it is queued."""
    from georiva.processing.tasks import run_unit_task

    if kwargs["engine_type"].startswith(DerivedProduct.ORIGIN_PREFIX):
        with ensure_context(actor="test"):
            return run_unit_task.apply(kwargs=kwargs)
    return None


class TemplateTests(PublishedDekadalRainfall):
    def test_an_anomaly_template_for_each_resolution_needs_that_resolutions_normal(self):
        for resolution in ("monthly", "dekadal", "pentadal"):
            template = template_catalogue.get(f"chirps:{resolution}-anomaly")
            self.assertEqual(template.requires, [f"chirps:{resolution}-normal"])
            self.assertEqual((template.run_mode, template.variants), ("per_arrival", {"relative": "collections"}))
            self.assertEqual(template.arguments, {"relative": [False, True]})

    def test_the_slug_scheme(self):
        self.assertEqual(source_slug("monthly"), "chirps-monthly")
        self.assertEqual(climatology_slug("monthly"), "chirps-monthly-climatology")
        self.assertEqual(anomaly_slug("dekadal"), "chirps-dekadal-anomaly")


class ArrivalTests(PublishedDekadalRainfall):
    """``kenya``'s normal of dekads 16 and 17, then the anomaly product; a dekad of 2022 arrives."""

    def setUp(self):
        super().setUp()
        dispatching = mock.patch("georiva.processing.tasks.run_unit_task.delay", side_effect=_run_inline)
        dispatching.start()
        self.addCleanup(dispatching.stop)
        normal = products.from_template(
            template_catalogue.get(NORMAL),
            organisation=self.organisation,
            name="CHIRPS dekadal normal",
            slug=climatology_slug("dekadal"),
            inputs={"load": self.precip},
            # Every year counts, as the old climatology recipe counted them.
            arguments={"slot": [DEKAD_16, DEKAD_17], "min_count": 1},
        )
        products.publish(normal)
        products.run_units(normal, dispatch=False)
        self.anomaly = products.from_template(
            template_catalogue.get(ANOMALY),
            organisation=self.organisation,
            name="CHIRPS dekadal anomaly",
            slug=anomaly_slug("dekadal"),
            inputs={"value": self.precip, "normal": normal},
        )
        products.publish(self.anomaly)
        arrive(self.materializer, self.rainfall, self.precip)

    def output(self, slug):
        collection = Collection.objects.get(catalog=self.chirps, slug=slug)
        (item,) = Item.objects.filter(collection=collection)
        return collection, item, values.field(Asset.objects.get(item=item)).data

    def test_the_arriving_dekads_anomaly_matches_the_old_recipes(self):
        collection, item, anomaly = self.output("chirps-dekadal-anomaly")
        self.assertEqual((item.time, collection.variables.get().unit.symbol), (ARRIVING, "mm"))
        np.testing.assert_allclose(anomaly, CHIRPS_REFERENCE["anomaly"], rtol=1e-5, equal_nan=True)

    def test_and_its_relative_anomaly_too(self):
        collection, item, relative = self.output("chirps-dekadal-anomaly-relative")
        self.assertEqual((item.time, collection.variables.get().unit.symbol), (ARRIVING, "dimensionless"))
        np.testing.assert_allclose(relative, CHIRPS_REFERENCE["relative_anomaly"], rtol=1e-5, equal_nan=True)


class WizardTests(PublishedDekadalRainfall):
    def test_accepting_the_anomaly_offers_to_make_its_normal_first(self):
        dial_org(self.client, "kenya")
        self.client.force_login(get_user_model().objects.create_superuser("admin", "admin@test.com", "pw"))
        self.client.post(reverse("products_new"), {"template": ANOMALY})
        self.assertContains(
            self.client.get(reverse("products_wizard", args=["inputs"])), "Make a new CHIRPS dekadal normal first"
        )
