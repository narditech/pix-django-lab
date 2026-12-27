"""
Background outbox publisher.

    python manage.py publish_outbox            # loop forever (compose profile)
    python manage.py publish_outbox --once     # one drain pass, then exit
    OUTBOX_TRANSPORT=azure_service_bus \
    AZURE_SERVICEBUS_CONNECTION_STRING=... \
        python manage.py publish_outbox        # production path

Default transport is the local console/fake one, so the demo needs no Azure.
"""

import time

from django.core.management.base import BaseCommand

from payments.outbox import drain_outbox
from payments.publishers import get_transport


class Command(BaseCommand):
    help = "Drain the transactional outbox to the configured transport."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="One pass, then exit.")
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--interval", type=float, default=2.0, help="Poll seconds.")
        parser.add_argument(
            "--transport",
            default=None,
            help="console | memory | azure_service_bus | oci_queue (default: OUTBOX_TRANSPORT env)",
        )

    def handle(self, *args, **options):
        transport = get_transport(options["transport"])
        self.stdout.write(
            f"outbox publisher: transport={type(transport).__name__} "
            f"limit={options['limit']} once={options['once']}"
        )
        try:
            while True:
                stats = drain_outbox(transport, limit=options["limit"])
                if stats["examined"]:
                    self.stdout.write(f"drained: {stats}")
                if options["once"]:
                    break
                time.sleep(options["interval"])
        except KeyboardInterrupt:
            self.stdout.write("publisher stopped")
        finally:
            close = getattr(transport, "close", None)
            if callable(close):
                close()
