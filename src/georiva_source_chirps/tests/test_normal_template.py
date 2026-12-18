"""The CHIRPS normal is a product template (GeoRiva ADR 0066 §1, §17; wmo-raf/georiva#1021).

A data manager accepts the 'CHIRPS dekadal normal' template from the admin and
gets a normal per dekad over 1991–2020: one Item per dekad, saying its slot and
baseline, that matches what the old climatology recipe made. The anomaly reads it
by slot.
"""

from datetime import UTC, datetime
from unittest import mock

import numpy as np
from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.urls import reverse

from georiva.core import values
from georiva.core.models import Asset, Item
from georiva.organisations.testing import dial_org
from georiva.processing import products
from georiva.processing.models import DerivedProduct
from georiva.processing.tests.workflow_data import (
    CHIRPS_REFERENCE,
    DEKAD_16,
    DEKAD_17,
    PublishedDekadalRainfall,
)
from georiva.processing.workflows.templates import template_catalogue

from georiva_source_chirps.recipes.anomaly import ChirpsAnomalyRecipe

DEKADAL = "chirps:dekadal-normal"


def _run_inline(**kwargs):
    """A product's unit task, run where it is queued; another recipe's is not run."""
    from georiva.processing.tasks import run_unit_task

    if kwargs["recipe_type"].startswith(DerivedProduct.ORIGIN_PREFIX):
        return run_unit_task.apply(kwargs=kwargs)
    return None


class NormalTemplateTestCase(PublishedDekadalRainfall):
    """``kenya`` publishes ``chirps/chirps-dekadal``: 1–10 and 11–20 June of 1991–2021."""

    def normal(self, product, slot):
        item = Item.objects.get(collection=product.output_collection, **{"properties__georiva:slot": slot})
        return item, values.field(Asset.objects.get(item=item)).data

    def expected(self):
        # The one place with 22 years of 30 has no normal at the template's min_count, 25.
        expected = CHIRPS_REFERENCE["normal"].copy()
        expected[1, 2] = np.nan
        return expected


class TemplateTests(NormalTemplateTestCase):
    def test_a_normal_template_for_each_chirps_resolution(self):
        for resolution, count in (("monthly", 12), ("dekadal", 36), ("pentadal", 72)):
            template = template_catalogue.get(f"chirps:{resolution}-normal")
            self.assertEqual(len(template.arguments["slot"]), count)
            self.assertEqual(template.variants, {"slot": "items"})
        self.assertEqual(template_catalogue.get(DEKADAL).name, "CHIRPS dekadal normal")

    def test_accepted_and_run_it_makes_the_old_recipes_normal_per_dekad(self):
        product = products.from_template(
            template_catalogue.get(DEKADAL),
            organisation=self.organisation,
            name="CHIRPS dekadal normal",
            slug="chirps-dekadal-climatology",
            inputs={"load": self.precip},
        )
        products.publish(product)
        products.run(product, dispatch=False)
        product.refresh_from_db()

        # 36 units; only the two June dekads have data.
        self.assertEqual(len(products.units(product)), 36)
        self.assertEqual(Item.objects.filter(collection=product.output_collection).count(), 2)
        item, normal = self.normal(product, DEKAD_17)
        self.assertEqual(
            (item.time, item.properties["georiva:baseline"]), (datetime(1991, 6, 11, tzinfo=UTC), [1991, 2020])
        )
        np.testing.assert_allclose(normal, self.expected(), rtol=1e-5, equal_nan=True)
        np.testing.assert_allclose(self.normal(product, DEKAD_16)[1], self.expected() * 10, rtol=1e-5, equal_nan=True)


class AdminTests(NormalTemplateTestCase):
    def setUp(self):
        super().setUp()
        dial_org(self.client, "kenya")
        admin = get_user_model().objects.create_superuser("admin", "admin@test.com", "pw")
        self.client.force_login(admin)
        dispatching = mock.patch("georiva.processing.tasks.run_unit_task.delay", side_effect=_run_inline)
        dispatching.start()
        self.addCleanup(dispatching.stop)

    def wizard(self, step, data=None):
        url = reverse("products_wizard", args=[step])
        return self.client.post(url, data or {}) if data is not None else self.client.get(url)

    def test_it_is_accepted_and_published_from_the_admin(self):
        self.assertContains(self.client.get(reverse("products_new")), "CHIRPS dekadal normal")
        self.client.post(reverse("products_new"), {"template": DEKADAL})
        self.wizard("inputs", {"load": self.precip.pk})
        self.assertContains(self.wizard("steps"), "each dekad of the year, 36 Items")
        self.wizard("steps", {})
        self.wizard("schedule", {"start": "1991-01-01", "end": "2021-01-01"})
        outputs = BeautifulSoup(self.wizard("outputs").content, "html.parser")
        self.assertEqual(outputs.select_one('input[name="slug"]')["value"], "chirps-dekadal-climatology")
        self.wizard("outputs", {"name": "CHIRPS dekadal normal", "slug": "chirps-dekadal-climatology",
                                "catalog": self.chirps.pk})
        self.wizard("publish", {"action": "publish"})

        product = DerivedProduct.objects.get(organisation=self.organisation, slug="chirps-dekadal-climatology")
        self.assertEqual((product.state, product.template), (DerivedProduct.State.LIVE, DEKADAL))
        self.assertEqual(product.output_collection.catalog, self.chirps)
        np.testing.assert_allclose(self.normal(product, DEKAD_17)[1], self.expected(), rtol=1e-5, equal_nan=True)


class AnomalyReadsTheNormalTests(NormalTemplateTestCase):
    def test_the_anomaly_finds_the_templates_normal_by_the_slices_dekad(self):
        product = products.from_template(
            template_catalogue.get(DEKADAL),
            organisation=self.organisation,
            name="CHIRPS dekadal normal",
            slug="chirps-dekadal-climatology",
            inputs={"load": self.precip},
            arguments={"slot": [DEKAD_16, DEKAD_17]},
        )
        products.publish(product)
        products.run(product, dispatch=False)
        product.refresh_from_db()
        arrival = self.rain_items[datetime(2021, 6, 11, tzinfo=UTC)]
        selector = {
            "normal": "chirps-dekadal-climatology",
            "inputs": [{"role": "value", "collection": "chirps-dekadal", "collection_id": self.rainfall.pk}],
            "outputs": [
                {"role": "anomaly", "collection": "chirps-dekadal-anomaly"},
                {"role": "relative-anomaly", "collection": "chirps-dekadal-relative-anomaly"},
            ],
            "published_item_id": arrival.pk,
            "collection_id": self.rainfall.pk,
        }

        unit, _ = ChirpsAnomalyRecipe().candidate_units(selector)
        resolved = ChirpsAnomalyRecipe().resolve_inputs(unit)

        self.assertEqual([i.pk for i in resolved["baseline"].items], [self.normal(product, DEKAD_17)[0].pk])
