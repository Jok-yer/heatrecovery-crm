"""Celery tasks of the catalog. Arguments are primary keys only -- never the feed URL."""

import logging

from celery import shared_task
from django.contrib.auth import get_user_model

from .importer import UNEXPECTED, run_feed_import
from .models import CatalogSettings, ImportStatus

logger = logging.getLogger(__name__)


@shared_task(name="catalog.import_feed")
def import_feed(triggered_by_id: int | None = None, auto: bool = False) -> str:
    """Import the feed saved in the catalog settings; returns the final status.

    ``auto=True`` (Celery beat) does nothing unless the owner enabled auto-import.
    """
    conf = CatalogSettings.load()
    if auto and not conf.auto_import_enabled:
        return "disabled"
    user = None
    if triggered_by_id:
        user = get_user_model().objects.filter(pk=triggered_by_id).first()
    try:
        run = run_feed_import(
            url=conf.feed_url or None, user=user, trigger="auto" if auto else "manual"
        )
    except Exception as exc:  # noqa: BLE001 - e.g. database down; the page must not hang
        logger.error("Catalog import task crashed: %s", type(exc).__name__)
        conf.record_import_state(ImportStatus.ERROR, UNEXPECTED)
        return "error"
    if run is None:
        return "busy"
    return str(run.status)
