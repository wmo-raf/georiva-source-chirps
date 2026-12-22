"""CHIRPS SPI-3 is two product templates: the distribution fitted once over the calibration years, and
each arriving period's index from it (GeoRiva ADR 0066 §9, §17, §22; wmo-raf/georiva#1028).

The index matches xclim computed directly on the same rainfall.
"""

from datetime import UTC, datetime

import numpy as np

from georiva.core import values
from georiva.core.models import Asset, Item
from georiva.processing import products
from georiva.processing.testing import (
    CALIBRATION,
    JULY,
    JUNE,
    PublishedLongMonthlyRainfall,
    run_units_inline,
    xclim_spi,
)
from georiva.processing.workflows.templates import template_catalogue

from georiva_source_chirps.constants import spi_fit_slug, spi_slug

FIT = "chirps:monthly-spi-3-fit"
SPI = "chirps:monthly-spi-3"


class TemplateTests(PublishedLongMonthlyRainfall):
    def setUp(self):
        super().setUp()
        run_units_inline(self)

    def test_a_fit_and_an_index_for_monthly_and_dekadal_rainfall_the_index_needing_the_fit(self):
        for resolution in ("monthly", "dekadal"):
            fit = template_catalogue.get(f"chirps:{resolution}-spi-3-fit")
            index = template_catalogue.get(f"chirps:{resolution}-spi-3")
            self.assertEqual((fit.run_mode, fit.variants, fit.arguments["lookback"]), ("fixed", {"slot": "items"}, 3))
            # A place wet in fewer than ten calibration years has no distribution (wmo-raf/georiva#1015).
            self.assertEqual(fit.arguments["min_wet"], 10)
            self.assertEqual((index.run_mode, index.arguments), ("per_arrival", {"lookback": 3}))
            self.assertEqual(index.requires, [fit.id])
            self.assertEqual(fit.display["slug"], spi_fit_slug(resolution, 3))
            self.assertEqual(index.display["slug"], spi_slug(resolution, 3))
        self.assertEqual(len(template_catalogue.get("chirps:dekadal-spi-3-fit").arguments["slot"]), 36)

    def test_the_index_matches_xclim_computed_directly(self):
        fit = products.from_template(
            template_catalogue.get(FIT),
            organisation=self.organisation,
            name="CHIRPS monthly SPI-3 fit",
            slug=spi_fit_slug("monthly", 3),
            inputs={"load": self.rain},
            # As few wet totals as xclim fits, the parity reference: ten calibration years here.
            arguments={"range": CALIBRATION, "slot": [JUNE, JULY], "min_wet": 2},
        )
        products.start(fit)
        index = products.from_template(
            template_catalogue.get(SPI),
            organisation=self.organisation,
            name="CHIRPS monthly SPI-3",
            slug=spi_slug("monthly", 3),
            inputs={"value": self.rain, "alpha": fit},
        )
        products.start(index)

        made = Item.objects.get(collection__slug=spi_slug("monthly", 3), time=datetime(2011, 7, 1, tzinfo=UTC))
        expected = xclim_spi(self.data).sel(time="2011-07-01").values
        # Where it never rains, xclim gives the top of the scale; GeoRiva gives no index.
        expected[0, 0] = np.nan
        found = values.field(Asset.objects.get(item=made)).data
        np.testing.assert_allclose(found, expected, rtol=1e-4, atol=1e-4, equal_nan=True)
