from django.apps import AppConfig


class GeorivaSourceChirpsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "georiva_source_chirps"
    verbose_name = "GeoRiva CHIRPS"

    def ready(self):
        # Import the anomaly recipe so it registers on the engine at startup —
        # required in *every* process (web + georiva-processing worker), or units
        # drop with "Unknown recipe". The normal is a product template
        # (product_templates.py), not a recipe.
        from georiva_source_chirps.recipes import anomaly  # noqa: F401
