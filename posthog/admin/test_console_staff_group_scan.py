"""The showcase's pytest_console_staff_groups plugin seeds the test database with staff groups it reads from
source. This compares them with the groups the console's real discovery finds."""

from django.test import SimpleTestCase

from pytest_console_staff_groups import Unsupported, scan_staff_groups

from posthog.admin.console.registry import console


class TestConsoleStaffGroupScan(SimpleTestCase):
    def test_the_scan_finds_the_groups_the_console_registers(self) -> None:
        assert "staff_groups" not in vars(console), "The plugin's answer outlived the command it was made for."
        discovered = console.staff_groups()

        assert discovered, "No console owner has a staff group, so this compares nothing."
        try:
            scanned = scan_staff_groups(console.contribution_modules())
        except Unsupported as reason:
            # Allowed: the database setup then runs the real discovery too, only slower.
            print(f"The scan leaves the staff groups to the real discovery: {reason}")
            return
        assert scanned == discovered
