"""Create the demo accounts if missing. Never resets existing balances."""

from decimal import Decimal

from django.core.management.base import BaseCommand

from payments.models import Account


class Command(BaseCommand):
    help = "Create alice (100.00) and bob (0.00) if they do not exist yet."

    def handle(self, *args, **options):
        for slug, name, balance in [
            ("alice", "Alice", Decimal("100.00")),
            ("bob", "Bob", Decimal("0.00")),
        ]:
            _, created = Account.objects.get_or_create(
                slug=slug, defaults={"name": name, "balance": balance}
            )
            self.stdout.write(f"{slug}: {'created' if created else 'already exists'}")
