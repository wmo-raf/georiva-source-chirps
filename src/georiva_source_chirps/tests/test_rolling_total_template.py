"""The CHIRPS 3-dekad total is a product template run per arrival over a lookback window
(GeoRiva ADR 0066 §9, §13; wmo-raf/georiva#1027).

Each dekad, as it arrives, is added up with the two dekads before it, once all three
are there; a dekad corrected later makes the totals it is in again.
"""

from datetime import UTC, datetime
from unittest import mock

import numpy as np

from georiva.core import values
from georiva.core.models import Asset, Item
from georiva.events.context import ensure_context
from georiva.processing import products
from georiva.processing.models import DerivedProduct
from georiva.processing.tests.workflow_data import PublishedDekadalRainfall, arrive
from georiva.processing.workflows.templates import template_catalogue

from georiva_source_chirps.constants import rolling_total_slug

TOTAL = "chirps:3-dekad-total"
#: 21–31 May, 1–10 and 11–20 June 2022.
DEKADS = [datetime(2022, 5, 21, tzinfo=UTC), datetime(2022, 6, 1, tzinfo=UTC), datetime(2022, 6, 11, tzinfo=UTC)]


def _run_inline(**kwargs):
    """A product's unit task, run where it is queued."""
    from georiva.processing.tasks import run_unit_task

    if kwargs["engine_type"].startswith(DerivedProduct.ORIGIN_PREFIX):
        with ensure_context(actor="test"):
            return run_unit_task.apply(kwargs=kwargs)
    return None


class TemplateTests(PublishedDekadalRainfall):
    def test_it_adds_up_three_dekads_of_chirps_dekadal_as_each_arrives(self):
        template = template_catalogue.get(TOTAL)
        self.assertEqual((template.run_mode, template.arguments), ("per_arrival", {"lookback": 3}))
        self.assertEqual(template.display["slug"], "chirps-3-dekad-total")


class ArrivalTests(PublishedDekadalRainfall):
    """``kenya``'s 3-dekad total; three dekads of 2022 arrive one after another."""

    def setUp(self):
        super().setUp()
        dispatching = mock.patch("georiva.processing.tasks.run_unit_task.delay", side_effect=_run_inline)
        dispatching.start()
        self.addCleanup(dispatching.stop)
        self.total = products.from_template(
            template_catalogue.get(TOTAL),
            organisation=self.organisation,
            name="CHIRPS 3-dekad total",
            slug=rolling_total_slug(3),
            inputs={"value": self.precip},
        )
        products.start(self.total)
        self.fields = [np.full((6, 7), float(n), dtype="float32") for n in (1, 2, 4)]
        self.fields[1][0, 0] = np.nan

    def arrive(self, n, data=None):
        with self.captureOnCommitCallbacks(execute=True):
            arrive(self.materializer, self.rainfall, self.precip, DEKADS[n], self.fields[n] if data is None else data)

    def made(self):
        found = Item.objects.filter(collection__slug="chirps-3-dekad-total", time=DEKADS[2]).first()
        return found and values.field(Asset.objects.get(item=found)).data

    def test_the_third_dekad_is_totalled_with_the_two_before_it(self):
        self.arrive(0)
        self.arrive(1)
        self.assertIsNone(self.made())
        self.arrive(2)
        expected = self.fields[0] + self.fields[1] + self.fields[2]
        np.testing.assert_array_equal(self.made(), expected)
        self.assertTrue(np.isnan(self.made()[0, 0]))

    def test_a_dekad_arriving_late_completes_the_total_it_was_missing_from(self):
        self.arrive(0)
        self.arrive(2)
        self.assertIsNone(self.made())
        self.arrive(1)
        self.assertEqual(self.made()[1, 1], 7.0)
