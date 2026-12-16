"""Import the product feed from the saved URL or from a local YML file (first test)."""

from django.core.management.base import BaseCommand, CommandError

from apps.catalog.importer import run_feed_import
from apps.catalog.models import CatalogSettings, ImportStatus


class Command(BaseCommand):
    help = "Імпортує каталог із YML-фіду (збережене посилання або --file шлях.xml)."

    def add_arguments(self, parser):
        parser.add_argument("--file", help="Локальний XML-файл замість завантаження за посиланням.")
        parser.add_argument(
            "--no-deactivate",
            action="store_true",
            help="Не вимикати товари, яких немає у фіді.",
        )

    def handle(self, *args, **options):
        file_path = options["file"]
        url = None
        if not file_path:
            url = CatalogSettings.load().feed_url
            if not url:
                raise CommandError(
                    "Посилання на фід не збережено. Збережіть його на сторінці каталогу "
                    "або вкажіть --file."
                )
        run = run_feed_import(
            url=url,
            file_path=file_path,
            trigger="command",
            deactivate=not options["no_deactivate"],
        )
        if run is None:
            raise CommandError("Імпорт уже виконується. Спробуйте пізніше.")
        self.stdout.write(f"{run.get_status_display()}: {run.message}")
        for problem in run.details.get("problems", [])[:10]:
            self.stdout.write(f"  - {problem}")
        if run.status == ImportStatus.ERROR:
            raise CommandError("Імпорт не вдався.")
